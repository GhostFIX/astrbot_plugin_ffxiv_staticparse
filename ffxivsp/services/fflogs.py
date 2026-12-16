"""FFLogs V2 客户端：OAuth、GraphQL、报告导入。凭证只从服务端配置读取。

0.2.0-beta3 起后端不再拉取 DPS / 伤害表；只保留导入报告、预览副本与点数查询。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

import httpx

from ..core.config import settings

HOSTS = {"cn": "https://cn.fflogs.com", "global": "https://www.fflogs.com"}
# 技术包名只用于 HTTP 客户端标识；对用户展示的名称由 settings.app_name 提供。
USER_AGENT = f"{settings.package_name}/{settings.version}"


class FflogsError(RuntimeError):
    pass


@dataclass
class Actor:
    id: int
    name: str
    server: str
    job: str | None = None


@dataclass
class ReportPayload:
    code: str
    title: str = ""
    start_time: int | None = None
    end_time: int | None = None
    revision: int | None = None
    visibility: str | None = None
    zone_name: str | None = None
    fights: list[dict] = field(default_factory=list)
    actors: dict[int, Actor] = field(default_factory=dict)
    # 0.1.9：FFLogs report.phases 原始列表（按 encounterID 分组，含 isIntermission）。
    phases: list[dict] = field(default_factory=list)


_token_lock = threading.Lock()
_token_cache: dict[tuple[str, str], tuple[str, float]] = {}


REPORT_QUERY = """
query ($code: String!) {
  reportData {
    report(code: $code) {
      code title startTime endTime revision visibility
      zone { id name }
      fights(killType: Encounters) {
        id kill name startTime endTime encounterID originalEncounterID
        bossPercentage fightPercentage lastPhase lastPhaseIsIntermission
        phaseTransitions { id startTime }
        friendlyPlayers
      }
      phases {
        encounterID
        separatesWipes
        phases { id name isIntermission }
      }
      masterData {
        actors(type: "player") { id name server subType }
      }
    }
  }
}"""

REPORT_FIGHTS_QUERY = """
query ($code: String!) {
  reportData {
    report(code: $code) {
      fights(killType: Encounters) { encounterID name }
    }
  }
}"""

RATE_LIMIT_QUERY = """
query { rateLimitData { limitPerHour pointsSpentThisHour pointsResetIn } }"""

# events（dataType: Casts）只取 type=="cast"：即时技能单次 cast 事件；
# 读条技能 cast 事件 = 读条完成时刻，即 GCD 循环起点（xivanalysis 同口径）。
# 注意：events.data 的类型是标量 JSON，GraphQL 里不能写子选择，整段原样取回后本地过滤字段。
CAST_EVENTS_QUERY = """
query ($code: String!, $start: Float!, $end: Float!, $filter: String!) {
  reportData {
    report(code: $code) {
      events(startTime: $start, endTime: $end, dataType: Casts,
             filterExpression: $filter) {
        data
        nextPageTimestamp
      }
    }
  }
}"""

# 通用事件流查询（targetabilityupdate / Buffs / Debuffs 等小众数据流复用），
# dataType 走变量；部分镜像 schema 不支持变量枚举，失败时调用方回退字符串拼接。
FILTERED_EVENTS_QUERY = """
query ($code: String!, $start: Float!, $end: Float!, $filter: String!, $dataType: EventDataType!) {
  reportData {
    report(code: $code) {
      events(startTime: $start, endTime: $end, dataType: $dataType,
             filterExpression: $filter) {
        data
        nextPageTimestamp
      }
    }
  }
}"""

# 镜像 schema 较旧时的回退：dataType 内联的固定查询（与 FILTERED_EVENTS_QUERY 等价）。
_FILTERED_EVENTS_FIXED = """
query ($code: String!, $start: Float!, $end: Float!, $filter: String!) {
  reportData {
    report(code: $code) {
      events(startTime: $start, endTime: $end, dataType: %s,
             filterExpression: $filter) {
        data
        nextPageTimestamp
      }
    }
  }
}"""


def _filtered_events_query_fixed(data_type: str) -> str:
    return _FILTERED_EVENTS_FIXED % data_type


# 单页事件上限保护：正常情况下 FFLogs 每页数千条，分页直到 nextPageTimestamp 为空。
_CAST_EVENTS_MAX_PAGES = 100


def fetch_cast_events(client: "FflogsClient", code: str, start: float, end: float,
                      filter_expression: str = 'type="cast"',
                      census: dict | None = None) -> list[dict]:
    """拉取 [start, end]（报告绝对时间，毫秒）内的 cast 事件流，自动分页。

    返回原始事件字典列表（timestamp / sourceID / abilityGameID 等）。
    ``census`` 可选：传入 dict 时会在其中累计原始批次的普查统计
    （type 分布 / abilityGameID 缺失数 / ≥1e6 大编号直方图），用于诊断。
    """
    events: list[dict] = []
    cursor = float(start)
    for _ in range(_CAST_EVENTS_MAX_PAGES):
        data = client.query(CAST_EVENTS_QUERY, {
            "code": code, "start": cursor, "end": float(end),
            "filter": filter_expression,
        })
        report = ((data.get("reportData") or {}).get("report")) or {}
        page = report.get("events") or {}
        batch = page.get("data") or []
        if census is not None:
            _tally_cast_census(batch, census)
        # data 是 JSON 标量整段返回：本地再做一层 type=="cast" 过滤，
        # 不依赖 filterExpression 的服务端行为。
        events.extend(item for item in batch
                      if isinstance(item, dict) and item.get("type") == "cast")
        nxt = page.get("nextPageTimestamp")
        if not nxt or not batch:
            break
        cursor = float(nxt)
    return events


def fetch_filtered_events(client: "FflogsClient", code: str, start: float, end: float,
                          data_type: str, filter_expression: str,
                          census: dict | None = None) -> list[dict]:
    """通用事件流拉取：指定 dataType + filterExpression，自动分页，本地不过滤。

    用于 targetabilityupdate（无敌窗）与无法行动状态事件等小众事件流。
    CAST_EVENTS_QUERY 的 $filter 原样传给 filterExpression。
    """
    events: list[dict] = []
    cursor = float(start)
    for _ in range(_CAST_EVENTS_MAX_PAGES):
        try:
            data = client.query(FILTERED_EVENTS_QUERY, {
                "code": code, "start": cursor, "end": float(end),
                "filter": filter_expression, "dataType": data_type,
            })
        except FflogsError as exc:
            # 部分镜像（如国服）的 schema 较旧，不接受变量形式的枚举参数：
            # 回退到字符串拼接的固定查询（filter 内容不变，仅 dataType 内联）。
            if "dataType" not in str(exc) and "Variable" not in str(exc) \
                    and "variable" not in str(exc):
                raise
            data = client.query(_filtered_events_query_fixed(data_type), {
                "code": code, "start": cursor, "end": float(end),
                "filter": filter_expression,
            })
        report = ((data.get("reportData") or {}).get("report")) or {}
        page = report.get("events") or {}
        batch = page.get("data") or []
        if census is not None:
            _tally_cast_census(batch, census)
        events.extend(item for item in batch if isinstance(item, dict))
        nxt = page.get("nextPageTimestamp")
        if not nxt or not batch:
            break
        cursor = float(nxt)
    return events


def fetch_targetability_events(client: "FflogsClient", code: str, start: float,
                               end: float) -> list[dict]:
    """targetabilityupdate 事件流（actor 可/不可选中翻转，带 targetable 0/1）。"""
    return fetch_filtered_events(client, code, start, end, "All",
                                 "type='targetabilityupdate'")


def fetch_unable_to_act_events(client: "FflogsClient", code: str, start: float,
                               end: float) -> list[dict]:
    """玩家无法行动状态事件流（apply*/remove*，depth 计数由调用方做）。

    filterExpression 的 ability.id 是 FFLogs 事件口径（status_id + 1e6），
    与 xivanalysis STATUS_ID_OFFSET 一致；279 个 ID 的 in 列表实测可用。
    """
    from . import skilldb
    ids = sorted(skilldb._unable_to_act_ids())  # noqa: SLF001
    if not ids:
        return []
    in_list = ",".join(str(i + skilldb.STATUS_ID_OFFSET) for i in ids)
    events: list[dict] = []
    for data_type in ("Buffs", "Debuffs"):
        events.extend(fetch_filtered_events(
            client, code, start, end, data_type,
            f"ability.id in ({in_list})"))
    return events


def _tally_cast_census(batch: list, census: dict) -> None:
    """对原始事件批次做诊断统计（在 type 过滤之前，回答"数据到底在不在"）。"""
    types = census.setdefault("types", {})
    big = census.setdefault("ge1e6", {})
    census["total"] = int(census.get("total") or 0) + len(batch)
    for item in batch:
        if not isinstance(item, dict):
            census["non_dict"] = int(census.get("non_dict") or 0) + 1
            continue
        etype = str(item.get("type") or "?")
        types[etype] = types.get(etype, 0) + 1
        guid = item.get("abilityGameID")
        if not guid:
            # 事件里没有顶层 abilityGameID：记录 ability.guid 样本
            alt = (item.get("ability") or {}).get("guid")
            missing = census.setdefault("missing_guid", {})
            key = str(alt) if alt else "none"
            missing[key] = missing.get(key, 0) + 1
            continue
        try:
            guid = int(guid)
        except (TypeError, ValueError):
            continue
        if guid >= 1_000_000:
            big[str(guid)] = big.get(str(guid), 0) + 1


class FflogsClient:
    def __init__(self, host: str = "cn", client_id: str | None = None,
                 client_secret: str | None = None, timeout: int | None = None) -> None:
        self.host_key = "global" if host in ("global", "www", "intl") else "cn"
        self.base = HOSTS[self.host_key]
        self.client_id = client_id or settings.fflogs_client_id
        self.client_secret = client_secret or settings.fflogs_client_secret
        self.timeout = timeout or settings.http_timeout

    # ---- 认证 -------------------------------------------------
    def token(self) -> str:
        key = (self.base, self.client_id)
        now = time.time()
        with _token_lock:
            cached = _token_cache.get(key)
            if cached and cached[1] - now > 60:
                return cached[0]
        if not self.client_id or not self.client_secret:
            raise FflogsError("尚未配置 FFLogs 客户端凭证，请先在设置页填写 Client ID 与 Client Secret")
        resp = httpx.post(
            f"{self.base}/oauth/token",
            data={"grant_type": "client_credentials"},
            auth=(self.client_id, self.client_secret),
            timeout=self.timeout,
            headers={"User-Agent": USER_AGENT},
        )
        if resp.status_code != 200:
            raise FflogsError(f"获取 Token 失败：HTTP {resp.status_code}")
        data = resp.json()
        token = data.get("access_token")
        if not token:
            raise FflogsError(f"获取 Token 失败：{data}")
        expires = now + int(data.get("expires_in") or 3600)
        with _token_lock:
            _token_cache[key] = (token, expires)
        return token

    def query(self, query: str, variables: dict) -> dict:
        resp = httpx.post(
            f"{self.base}/api/v2/client",
            json={"query": query, "variables": variables},
            headers={"Authorization": f"Bearer {self.token()}", "User-Agent": USER_AGENT},
            timeout=self.timeout,
        )
        if resp.status_code == 429:
            raise FflogsError("FFLogs 点数超限（HTTP 429），请稍后再试")
        if resp.status_code != 200:
            raise FflogsError(f"FFLogs 请求失败：HTTP {resp.status_code}")
        data = resp.json()
        if data.get("errors"):
            raise FflogsError("；".join(str(e.get("message")) for e in data["errors"])[:500])
        return data.get("data") or {}

    def rate_limit(self) -> dict:
        data = self.query(RATE_LIMIT_QUERY, {})
        return data.get("rateLimitData") or {}

    # ---- 业务 -------------------------------------------------
    def fetch_report(self, code: str) -> ReportPayload:
        data = self.query(REPORT_QUERY, {"code": code})
        report = ((data.get("reportData") or {}).get("report")) or {}
        if not report:
            raise FflogsError("报告不存在、为私有或没有访问权限")
        actors: dict[int, Actor] = {}
        for a in (report.get("masterData") or {}).get("actors") or []:
            if a.get("id") is None:
                continue
            actors[int(a["id"])] = Actor(
                id=int(a["id"]), name=a.get("name") or "", server=a.get("server") or "",
                job=a.get("subType") or None,
            )
        return ReportPayload(
            code=report.get("code") or code,
            title=report.get("title") or "",
            start_time=_int_or_none(report.get("startTime")),
            end_time=_int_or_none(report.get("endTime")),
            revision=_int_or_none(report.get("revision")),
            visibility=report.get("visibility"),
            zone_name=((report.get("zone") or {}).get("name")),
            fights=report.get("fights") or [],
            actors=actors,
            phases=report.get("phases") or [],
        )

    def fetch_report_fights(self, code: str) -> list[dict]:
        """只拉战斗的 ``encounterID`` / ``name``。

        预览、批量导入校验、日志监控只关心副本，不必拉整份报告（伤害表/actors）。
        返回原始 fight 字典列表；报告不存在或没有战斗时返回空列表。
        """
        data = self.query(REPORT_FIGHTS_QUERY, {"code": code})
        report = ((data.get("reportData") or {}).get("report")) or {}
        fights = report.get("fights") or []
        return [fight for fight in fights if isinstance(fight, dict)]


def _int_or_none(value) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def make_client(host: str | None = None, db=None) -> FflogsClient:
    """优先用数据库里的 FFLogs 设置，其次用环境变量。"""
    client_id, client_secret, configured_host = None, None, None
    if db is not None:
        try:
            from ..models import AppSetting

            row = db.get(AppSetting, "fflogs_client_id")
            client_id = row.value if row else None
            row = db.get(AppSetting, "fflogs_client_secret")
            client_secret = row.value if row else None
            row = db.get(AppSetting, "fflogs_host")
            configured_host = row.value if row else None
        except Exception:
            pass
    return FflogsClient(
        host or configured_host or settings.fflogs_host,
        client_id=client_id or settings.fflogs_client_id,
        client_secret=client_secret or settings.fflogs_client_secret,
    )
