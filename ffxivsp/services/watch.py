"""FFLogs 公开报告监控：按用户 ID 拉最近报告，用通配符/正则匹配标题后自动导入。"""

from __future__ import annotations

import json
import re
import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Project, Report, ReportWatch, now_ms
from .fflogs import FflogsClient, FflogsError
from .importer import import_report
from .lifecycle import is_project_ended

WATCH_QUERY = """
query ($uid: Int!, $limit: Int, $start: Float, $end: Float, $page: Int) {
  reportData {
    reports(userID: $uid, limit: $limit, startTime: $start, endTime: $end, page: $page) {
      data { code title startTime endTime zone { name } }
    }
  }
}"""

# FFLogs 的 reports 单页上限（超过会被 API 拒绝或截断）。
FFLOGS_PAGE_MAX = 100


def fetch_user_reports(client: FflogsClient, user_id: int, limit: int = 30,
                       start_ms: int | None = None, end_ms: int | None = None,
                       page: int | None = None) -> list[dict]:
    """拉某个 FFLogs 用户的公开报告。

    ``end_ms`` / ``page`` 是 0.1.8 为预览日期区间与分页新增的可选参数；
    不传时请求形状与旧版完全一致（监控仍按 4 个位置参数调用）。

    FFLogs 单页最多 100 份；``limit > 100``（预览允许到 200）时按 100 分块抓取，
    再把逻辑页映射到对应的 FFLogs 物理页，避免把 200 当成单页传给 API。
    """
    limit = max(1, min(int(limit), 200))
    logical_page = max(1, int(page or 1))
    if limit <= FFLOGS_PAGE_MAX:
        return _query_user_reports(client, user_id, limit, start_ms, end_ms, logical_page)

    chunk = (limit + FFLOGS_PAGE_MAX - 1) // FFLOGS_PAGE_MAX
    first_page = (logical_page - 1) * chunk + 1
    rows: list[dict] = []
    for offset in range(chunk):
        rows.extend(_query_user_reports(client, user_id, FFLOGS_PAGE_MAX,
                                        start_ms, end_ms, first_page + offset))
    return rows[:limit]


def _query_user_reports(client: FflogsClient, user_id: int, limit: int,
                        start_ms: int | None, end_ms: int | None, page: int) -> list[dict]:
    variables: dict = {
        "uid": user_id,
        "limit": max(1, min(limit, FFLOGS_PAGE_MAX)),
        "start": start_ms or 0,
        # end 给具体值，避免 GraphQL 对 null endTime 的解释差异（不传 ≈ 到当前）。
        "end": end_ms if end_ms is not None else now_ms(),
        "page": max(1, int(page)),
    }
    data = client.query(WATCH_QUERY, variables)
    payload = ((data.get("reportData") or {}).get("reports")) or {}
    return list(payload.get("data") or [])


def report_zone_name(report: dict | None) -> str:
    """从 FFLogs 报告节点取副本名；兼容 zone 为对象或字符串。"""
    if not isinstance(report, dict):
        return ""
    zone = report.get("zone")
    if isinstance(zone, dict):
        zone = zone.get("name")
    return str(zone or "").strip()


def _hit(pattern: str, title: str, mode: str) -> bool:
    if mode == "regex":
        try:
            return re.search(pattern, title, re.IGNORECASE) is not None
        except re.error:
            return False
    regex = "^" + re.escape(pattern).replace(r"\*", ".*").replace(r"\?", ".") + "$"
    return re.match(regex, title, re.IGNORECASE) is not None


def match_title(title: str, patterns: str, mode: str = "wildcard") -> bool:
    """patterns 用换行/逗号分隔；`!` 开头为排除；留空匹配全部。"""
    lines = [p.strip() for p in re.split(r"[\n,]+", patterns or "") if p.strip()]
    if not lines:
        return True
    excludes = [p[1:] for p in lines if p.startswith("!")]
    includes = [p for p in lines if not p.startswith("!")]
    if any(_hit(p, title, mode) for p in excludes):
        return False
    return not includes or any(_hit(p, title, mode) for p in includes)


def check_watch(db: Session, watch: ReportWatch, client: FflogsClient, limit: int = 30) -> dict:
    if not watch.source_value.strip().isdigit():
        raise FflogsError("监控源需要 FFLogs 用户 ID（数字）")
    uid = int(watch.source_value.strip())
    project = db.get(Project, watch.project_id)
    if not project:
        raise FflogsError("项目不存在")
    start = watch.last_checked_at or now_ms() - 30 * 86_400_000
    reports = fetch_user_reports(client, uid, limit, start)

    # 0.2.0-beta2：不再按遗留的 zone 偏好过滤（zone 列 / 偏好保留但不再参与判断）；
    # encounter_id 是唯一有效的副本筛选：勾选后先拉每份报告的战斗列表再判断。
    from .prefs import get_encounter_id

    project_encounter_id = get_encounter_id(db, project.id)
    matched = [
        r for r in reports
        if match_title(str(r.get("title") or ""), watch.patterns, watch.mode)
    ]
    imported = 0
    skipped = 0
    titles: list[str] = []
    errors: list[str] = []
    for report in matched:
        code = str(report.get("code") or "").strip()
        if not code:
            continue
        exists = db.scalar(select(Report).where(
            Report.project_id == project.id, Report.host == client.host_key, Report.code == code))
        if exists:
            continue
        if project_encounter_id is not None:
            try:
                fight_rows = client.fetch_report_fights(code)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{code}: 读取副本失败 {exc}")
                continue
            found = {int(f.get("encounterID") or 0) for f in fight_rows if isinstance(f, dict)}
            if project_encounter_id not in found:
                skipped += 1
                continue
        try:
            import_report(db, project, client.host_key, code, client)
            imported += 1
            titles.append(str(report.get("title") or code))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{code}: {exc}")
    watch.last_checked_at = now_ms()
    watch.last_result = json.dumps({
        "checked": len(reports), "matched": len(matched), "imported": imported,
        "skipped": skipped, "titles": titles[:10], "errors": errors[:5],
    }, ensure_ascii=False)
    db.commit()
    return {"checked": len(reports), "matched": len(matched), "imported": imported,
            "skipped": skipped, "titles": titles, "error": errors[0] if errors else None}


def run_all_watches() -> None:
    """APScheduler 定时调用：检查所有启用的监控。"""
    from ..core.db import SessionLocal
    from .fflogs import make_client

    with SessionLocal() as db:
        watches = list(db.scalars(select(ReportWatch).where(ReportWatch.enabled == 1)))
        if not watches:
            return
        client = make_client(None, db)
        for watch in watches:
            # 0.1.8：已结束的项目只读，定时监控不再自动导入
            if is_project_ended(db, watch.project_id):
                continue
            try:
                check_watch(db, watch, client)
            except Exception as exc:  # noqa: BLE001
                watch.last_checked_at = now_ms()
                watch.last_result = json.dumps({"error": str(exc)}, ensure_ascii=False)
                db.commit()
