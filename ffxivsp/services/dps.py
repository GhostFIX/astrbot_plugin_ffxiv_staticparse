"""DPS 视图数据层：阶段窗口、FFLogs 分阶段缓存与聚合。

0.2.0 起 DPS 数据按 ``(fight, phase)`` 缓存：一次 DamageDone 调用拿全队
个人 n/r/aDPS 与 activeTime；可选 Casts 调用拿技能次数。页面只读缓存，
补缺任务复用 ``services.tasks`` 的任务队列。

口径（与本地设计文档一致，见 docs/design/）：
- nDPS / rDPS 分母 = window_ms - downtime_ms
- aDPS 分母 = active_ms（active_ms >= 30s）
- 活跃率 = active_ms / (window_ms - downtime_ms) * 100
- 团伤 = 同一 pull 内全队个人值之和；活跃率下固定用 nDPS 合计
"""

from __future__ import annotations

import json
import logging
import re
import statistics
from dataclasses import dataclass
from typing import Iterable

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..core.timeutil import local_date
from ..models import (
    Character, Fight, FightParticipant, FightPhaseDps, Project, Report,
    RosterAssignment, now_ms,
)
from . import skilldb
from .jobs import canonical_job
from .phase import fight_phase_entries, phase_layout

logger = logging.getLogger(__name__)

METRICS = {
    "ndps": ("n", "nDPS"),
    "rdps": ("r", "rDPS"),
    "adps": ("a", "aDPS"),
    "active": ("active", "活跃率"),
}

# FFLogs table 的 totalNDPS / totalRDPS / totalADPS 是窗口内累计值，
# 不是每秒值；这里保留原始累计值，再做窗口折算。
TABLE_QUERY = """
query ($code: String!, $fightIDs: [Int], $start: Float!, $end: Float!, $dataType: TableDataType!) {
  reportData {
    report(code: $code) {
      table(dataType: $dataType, fightIDs: $fightIDs, startTime: $start, endTime: $end,
            hostilityType: Friendlies, viewBy: Source)
    }
  }
}"""

# v4 起施法数据改走 events（dataType: Casts, type=="cast"）：技能计数形状与
# v3 一致（每 actor 一个 abilities 列表），另加 "__log"：每 actor 的
# (fight 相对毫秒, ability_id) 时间戳对，供 GCD 利用率 / 断档 / 爆发药窗分析。
# 只拉 Casts 一个 dataType；P1 窗口前探 12 秒抓倒数喝药（允许负时间戳，只保留道具）。
CASTS_VERSION = 5
P1_PREFETCH_MS = 12_000
# 点数保险丝：补缺前查询 rateLimit，剩余点数低于该值即暂停（记录日志）。
POINTS_FLOOR = 300


class PointsGuard:
    """每把拉取前后记录 pointsSpentThisHour 差值写日志；剩余点数 < 保险丝则暂停补缺。

    rateLimit 查询本身消耗 1 点，按把计（一把内含多个阶段窗口也只查一次）。
    """

    def __init__(self, client) -> None:
        self.client = client
        self.last_spent: float | None = None
        self.stopped = False
        self.reason = ""

    def before_pull(self, label: str) -> bool:
        if self.stopped:
            return False
        try:
            info = self.client.rate_limit()
            limit = float(info.get("limitPerHour") or 0)
            spent = float(info.get("pointsSpentThisHour") or 0)
        except Exception as exc:  # noqa: BLE001
            logger.warning("FFLogs 点数查询失败（%s），按无保险丝继续补缺", exc)
            return True
        if self.last_spent is None:
            logger.info("FFLogs 点数[%s]：起点已用 %.0f", label, spent)
        else:
            logger.info("FFLogs 点数[%s]：上一把消耗 %.1f，累计已用 %.0f",
                        label, spent - self.last_spent, spent)
        self.last_spent = spent
        if limit > 0 and limit - spent < POINTS_FLOOR:
            self.stopped = True
            self.reason = (f"FFLogs 剩余点数 {limit - spent:.0f} 低于保险丝 "
                           f"{POINTS_FLOOR}，暂停补缺")
            logger.warning("FFLogs 点数保险丝触发：%s", self.reason)
            return False
        return True
_CONSUMABLE_RE = re.compile(
    r"(?:Grade\s+\d+.*\[HQ\])|(?:Gemdraught)|(?:Tincture)|(?:爆发药)"
    r"|(?:之(?:宝药|幻药|灵药|秘药|妙药|仙药|龙药|药)(?:汤)?)"
    r"|(?:强化仙药)",
    re.IGNORECASE,
)


def is_consumable_cast(name: str) -> bool:
    """爆发药/药水不是技能循环的一部分，不计入施法列表与占比。"""
    return bool(_CONSUMABLE_RE.search(str(name or "")))


def is_auto_attack(name: str, action_id=None) -> bool:
    """FFLogs 的 Attack / 攻击 不是可靠的自动攻击次数，不进入施法统计。"""
    text = str(name or "").strip().lower()
    return str(action_id) == "7" or text in {"attack", "攻击", "射击", "普通攻击"}


def normalize_cast_name(name: str, action_id=None) -> str:
    """FFLogs 的 Attack / 攻击 统一显示为普通攻击（仅用于兼容旧缓存）。"""
    text = str(name or "")
    if str(action_id) == "7" or text.lower() in {"attack", "攻击", "射击"}:
        return "普通攻击"
    return text


class ShortWindowError(ValueError):
    """窗口（扣除 downtime）不足 30s，按方案跳过。"""


@dataclass
class PhaseWindow:
    phase: int
    start_ms: int
    end_ms: int
    window_ms: int
    completed: bool
    reason: str = "ok"
    canonical: bool = False


def _transitions(fight: Fight) -> list[dict]:
    try:
        raw = json.loads(fight.phase_json or "[]")
    except Exception:
        return []
    out = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        try:
            start = int(item.get("startTime") or 0)
        except (TypeError, ValueError):
            continue
        out.append({"id": item.get("id"), "start": max(0, start)})
    return sorted(out, key=lambda x: x["start"])


def phase_windows(fight: Fight) -> list[PhaseWindow]:
    """canonical 阶段窗口：P1 开始 → 下一阶段开始；最后一阶段右边界为击杀/结束。"""
    layout = phase_layout(fight)
    bounds = layout.get("bounds") or []
    canonical = bool(layout.get("canonical"))
    if canonical and bounds:
        windows: list[PhaseWindow] = []
        for index, (start, end) in enumerate(bounds):
            last = index == len(bounds) - 1
            # 非最后阶段必须真的有下一阶段开始；零长度窗口（transition 缺失、
            # last_phase 补齐）不算完成。最后阶段只有击杀且窗口非零才算完成。
            positive = int(end) > int(start)
            completed = positive and (bool(fight.is_kill) if last else True)
            windows.append(PhaseWindow(
                phase=index + 1,
                start_ms=int(start),
                end_ms=int(end),
                window_ms=max(0, int(end) - int(start)),
                completed=completed,
                reason=("kill" if last and fight.is_kill
                        else ("incomplete" if not completed else "ok")),
                canonical=True,
            ))
        return windows

    entries = fight_phase_entries(fight)
    if not entries:
        last = int(fight.last_phase or 0)
        entries = [{"id": i + 1, "name": f"P{i + 1}"} for i in range(last)]
    if not entries:
        return []
    transitions = _transitions(fight)
    by_id = {str(t["id"]): t["start"] for t in transitions if t["id"] is not None}
    starts = [0]
    for index, entry in enumerate(entries[1:], start=1):
        start = by_id.get(str(entry.get("id")))
        if start is None and index < len(transitions):
            start = transitions[index]["start"]
        starts.append(max(starts[-1], int(start or 0)))
    end_total = max(0, int(fight.dur_ms or (fight.end_at - fight.start_at)))

    windows = []
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else end_total
        last = index == len(entries) - 1
        positive = end > start
        completed = positive and (bool(fight.is_kill) if last else True)
        windows.append(PhaseWindow(
            phase=index + 1,
            start_ms=start,
            end_ms=end,
            window_ms=max(0, end - start),
            completed=completed,
            reason=("kill" if last and fight.is_kill
                    else ("incomplete" if not completed else "ok")),
            canonical=False,
        ))
    return windows


def usable_windows(fight: Fight) -> list[PhaseWindow]:
    """参与统计的窗口：已完成、窗口 >= 30s。

    旧报告没有 ``phase_meta`` 时 ``phase_windows`` 会用 ``phase_json`` +
    ``last_phase`` 兜底（``canonical=False``）。这批历史数据仍要能看，
    因此这里不强制 canonical；是否 canonical 由 API 透出供前端解释。
    """
    return [
        window for window in phase_windows(fight)
        if window.completed and window.window_ms >= 30_000
    ]


def _report_for(db: Session, fight: Fight) -> Report | None:
    return db.get(Report, int(fight.report_id))


def _table(client, code: str, fight_id: int | None, start: float, end: float,
           data_type: str) -> dict:
    data = client.query(TABLE_QUERY, {
        "code": code, "fightIDs": [int(fight_id)] if fight_id is not None else None,
        "start": float(start), "end": float(end), "dataType": data_type,
    })
    report = ((data.get("reportData") or {}).get("report")) or {}
    table = report.get("table")
    if isinstance(table, dict) and isinstance(table.get("data"), dict):
        table = table["data"]
    return table if isinstance(table, dict) else {}


def _raw_number(value) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _raw_optional(value):
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_players(table: dict) -> list[dict]:
    """把 table.entries 解析为原始累计值，折算在 fetch_phase 里做。"""
    players = []
    for entry in table.get("entries") or []:
        if not isinstance(entry, dict):
            continue
        players.append({
            "actor_id": entry.get("id"),
            "name": entry.get("name") or "",
            "server": entry.get("server") or "",
            "job": entry.get("type") or "",
            "total": _raw_number(entry.get("total")),
            "n_raw": _raw_optional(entry.get("totalNDPS")),
            "r_raw": _raw_optional(entry.get("totalRDPS")),
            "a_raw": _raw_optional(entry.get("totalADPS")),
            "active_ms": _raw_number(entry.get("activeTime")),
        })
    return players


def _parse_cast_events(events: list[dict], actor_ids: set[int], fight: Fight,
                       window: PhaseWindow, base_ms: int, level: int | None) -> dict:
    """把 events cast 事件流整理成 v4 缓存。

    返回 ``{"__v": 5, "<actor>": [abilities...], "__log": {...}, "__down": [...], "__uta": {...}}``：
    - abilities 形状与 v3 一致（id / name / casts / consumable），前端无需改动；
    - ``__log`` 的时间戳为 fight 相对毫秒（绝对时间 - fight.start_at）；
    - P1 前探窗口（ms < 0）只保留爆发药等道具 cast，其余战前事件不进日志；
    - 道具 cast（含倒数喝药）计入 P1 的 abilities 计数，保证「每把喝了几瓶」可用。
    - ``__down``（v5 新增）：全体敌人不可选中时段 [[start_ms, end_ms], ...]（fight 相对毫秒）；
    - ``__uta``（v5 新增）：各玩家无法行动窗口 {"<actor>": [[start_ms, end_ms], ...]}。
    """
    from . import skilldb

    counts: dict[str, dict[int, int]] = {}
    logs: dict[str, list[list[int]]] = {}
    start_ms = int(window.start_ms)
    end_ms = int(window.end_ms)
    for event in events:
        try:
            ts = int(event.get("timestamp") or 0)
            source = int(event.get("sourceID") or 0)
            # 道具 cast（如爆发药）在部分日志里顶层 abilityGameID 缺失，
            # 实际 guid 在 ability.guid 上（xivanalysis 读的就是这个字段）。
            ability = int(event.get("abilityGameID")
                          or (event.get("ability") or {}).get("guid") or 0)
        except (TypeError, ValueError):
            continue
        if ability <= 0 or source not in actor_ids:
            continue
        ms = ts - int(base_ms)
        potion = skilldb.is_potion(ability)
        if ms < 0 and not potion:
            continue
        akey = str(source)
        logs.setdefault(akey, []).append([ms, ability])
        if potion or (start_ms <= ms <= end_ms):
            bucket = counts.setdefault(akey, {})
            bucket[ability] = bucket.get(ability, 0) + 1

    casts: dict[str, object] = {"__v": CASTS_VERSION}
    for akey, bucket in counts.items():
        abilities = [{
            "id": ability,
            "name": skilldb.skill_name(ability, level),
            "casts": count,
            "consumable": skilldb.is_potion(ability),
        } for ability, count in bucket.items()]
        casts[akey] = sorted(abilities, key=lambda item: (-int(item["casts"]), str(item["name"])))
    casts["__log"] = {akey: sorted(entries, key=lambda e: e[0])
                      for akey, entries in logs.items()}
    return casts


def _clamp_windows(windows: list[list[int]], start_ms: int,
                   end_ms: int) -> list[list[int]]:
    """窗口裁剪到 [start_ms, end_ms]、排序、合并重叠，丢弃零/负长度。"""
    clipped = sorted(
        [max(start_ms, int(s)), min(end_ms, int(e))]
        for s, e in windows if int(e) > start_ms and int(s) < end_ms
    )
    merged: list[list[int]] = []
    for s, e in clipped:
        if e <= s:
            continue
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return merged


def _parse_targetability_windows(events: list[dict], actor_ids: set[int],
                                 window: PhaseWindow, base_ms: int) -> list[list[int]]:
    """targetabilityupdate 事件 → 全体敌人不可选中时段（fight 相对毫秒）。

    对齐 xivanalysis Downtime 的 invulnerability(untargetable) 口径，多目标泛化：
    只要还有任一敌人可选中就不算 downtime；全部不可选中才计入。
    事件乱序时按 (timestamp, actor) 排序后折叠；初始状态假设为可选中。
    """
    edges: dict[int, list[tuple[int, int]]] = {}
    for event in events:
        try:
            ts = int(event.get("timestamp") or 0)
            actor = int(event.get("targetID") or 0)
            flag = int(event.get("targetable"))
        except (TypeError, ValueError):
            continue
        if actor <= 0 or actor in actor_ids:
            continue  # 只关心敌人 actor
        edges.setdefault(actor, []).append((ts - base_ms, flag))
    if not edges:
        return []
    # 每 actor 折叠成不可选中区间
    unavailable: list[list[int]] = []
    for actor, seq in edges.items():
        seq.sort(key=lambda item: item[0])
        down_from: int | None = None
        state = 1  # 假设窗口起点可选中
        for ms, flag in seq:
            if flag == 0 and state == 1:
                down_from = ms
            elif flag == 1 and state == 0 and down_from is not None:
                unavailable.append([down_from, ms])
                down_from = None
            state = flag
        if state == 0 and down_from is not None:
            unavailable.append([down_from, down_from])  # 窗口末尾仍不可选中：裁剪时丢弃
    if not unavailable:
        return []
    # 全部敌人同时不可选中 = 所有 actor 区间的交集
    unavailable.sort()
    merged: list[list[int]] = []
    for s, e in unavailable:
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    overlap_count = len(edges)
    # 扫描线：在合并区间上数同时覆盖的 actor 数
    points: list[tuple[int, int]] = []
    for s, e in unavailable:
        points.append((s, 1))
        points.append((e, -1))
    points.sort()
    out: list[list[int]] = []
    depth = 0
    seg_start: int | None = None
    for t, delta in points:
        depth += delta
        if depth == overlap_count and seg_start is None:
            seg_start = t
        elif depth < overlap_count and seg_start is not None:
            out.append([seg_start, t])
            seg_start = None
    return _clamp_windows(out, int(window.start_ms), int(window.end_ms))


def _parse_unable_to_act_windows(events: list[dict], actor_ids: set[int],
                                 window: PhaseWindow,
                                 base_ms: int) -> dict[str, list[list[int]]]:
    """玩家无法行动窗口（fight 相对毫秒）。

    对齐 xivanalysis UnableToAct：apply*/remove* 做 depth 计数（多个状态叠加
    不重复计窗），refresh*/stack 事件忽略；窗口关闭于阶段末尾。
    """
    deltas: dict[int, list[tuple[int, int]]] = {}
    for event in events:
        etype = str(event.get("type") or "")
        if etype in ("applybuff", "applydebuff"):
            delta = 1
        elif etype in ("removebuff", "removedebuff"):
            delta = -1
        else:
            continue
        try:
            ts = int(event.get("timestamp") or 0)
            actor = int(event.get("targetID") or 0)
        except (TypeError, ValueError):
            continue
        if actor not in actor_ids:
            continue
        deltas.setdefault(actor, []).append((ts - base_ms, delta))
    out: dict[str, list[list[int]]] = {}
    for actor, seq in deltas.items():
        seq.sort(key=lambda item: item[0])
        windows: list[list[int]] = []
        depth = 0
        seg_start: int | None = None
        for ms, delta in seq:
            depth += delta
            if depth == 1 and delta > 0:
                seg_start = ms
            elif depth <= 0 and seg_start is not None:
                windows.append([seg_start, ms])
                seg_start = None
                depth = 0
        if seg_start is not None:
            windows.append([seg_start, int(window.end_ms)])
        clamped = _clamp_windows(windows, int(window.start_ms), int(window.end_ms))
        if clamped:
            out[str(actor)] = clamped
    return out


def fetch_phase_events(db: Session, client, fight: Fight, window: PhaseWindow) -> dict:
    """按阶段窗口拉取 cast 事件流并整理为 v4 施法缓存（内部做 P1 前探）。"""
    from .encounters import project_encounter_fields
    from .fflogs import fetch_cast_events
    from .skilldb import pick_level

    report = _report_for(db, fight)
    if report is None or not report.code or report.start_at is None:
        raise ValueError("报告缺少 code / start_at，无法拉取施法事件")
    base = int(fight.start_at) - int(report.start_at)
    prefetch = P1_PREFETCH_MS if int(window.phase) == 1 else 0
    start = base + int(window.start_ms) - prefetch
    end = base + int(window.end_ms)
    census: dict = {}
    events = fetch_cast_events(client, report.code, start, end, census=census)
    types = census.get("types") or {}
    big = census.get("ge1e6") or {}
    missing = census.get("missing_guid") or {}
    logger.info(
        "施法事件普查 fight=%s P%s：原始 %s 条，type=%s，缺 abilityGameID=%s，"
        "≥1e6 编号=%s",
        fight.fight_id, window.phase, census.get("total"), types,
        dict(sorted(missing.items(), key=lambda kv: -kv[1])[:10]) or 0,
        dict(sorted(big.items(), key=lambda kv: -kv[1])[:10]) or 0,
    )
    actor_ids = {int(actor) for (_, actor) in _participants(db, [fight])}
    project = db.get(Project, int(fight.project_id))
    level = None
    if project is not None:
        level = pick_level(project_encounter_fields(db, project).get("duty_level"))
    casts = _parse_cast_events(events, actor_ids, fight, window, base, level)
    # v5：downtime 数据流（targetabilityupdate + 无法行动状态事件）。
    # 失败不能让整段缓存作废（旧缓存仍有 GCD 数据），记警告并留空——
    # 留空时分母回退 active_ms 口径，见 analysis.gcd_analysis。
    try:
        from .fflogs import fetch_targetability_events, fetch_unable_to_act_events
        down_events = fetch_targetability_events(client, report.code, start, end)
        casts["__down"] = _parse_targetability_windows(
            down_events, actor_ids, window, base)
        uta_events = fetch_unable_to_act_events(client, report.code, start, end)
        casts["__uta"] = _parse_unable_to_act_windows(
            uta_events, actor_ids, window, base)
    except Exception as exc:  # noqa: BLE001
        logger.warning("downtime 事件拉取失败 fight=%s P%s：%s",
                       fight.fight_id, window.phase, exc)
        casts.setdefault("__down", [])
        casts.setdefault("__uta", {})
    return casts


def _completed_windows(fight: Fight) -> list[PhaseWindow]:
    return usable_windows(fight)


def _participants(db: Session, fights: list[Fight]) -> dict[tuple[int, int], dict]:
    fight_ids = [int(fight.id) for fight in fights]
    out: dict[tuple[int, int], dict] = {}
    if not fight_ids:
        return out
    for part in db.scalars(
        select(FightParticipant).where(FightParticipant.fight_id.in_(fight_ids))
    ):
        out[(int(part.fight_id), int(part.actor_id))] = {
            "character_id": part.character_id,
            "name": part.name_snapshot or "",
            "server": part.server_snapshot or "",
            "job": part.job or "",
            "is_guest": bool(part.is_guest),
        }
    return out


def fetch_phase(db: Session, client, fight: Fight, window: PhaseWindow,
                include_casts: bool = True) -> FightPhaseDps:
    report = _report_for(db, fight)
    if report is None or not report.code or report.start_at is None:
        raise ValueError("报告缺少 code / start_at，无法按阶段拉取")
    base = int(fight.start_at) - int(report.start_at)
    start = base + window.start_ms
    end = base + window.end_ms
    table = _table(client, report.code, fight.fight_id, start, end, "DamageDone")
    players = _parse_players(table)
    try:
        downtime = int(float(table.get("damageDowntime") or 0))
    except (TypeError, ValueError):
        downtime = 0
    effective = max(0, int(window.window_ms) - downtime)
    if effective < 30_000:
        raise ShortWindowError(
            f"{fight.id}/P{window.phase} 窗口仅 {effective}ms（已扣 downtime），跳过")

    participants = _participants(db, [fight])
    for player in players:
        actor_id = player.get("actor_id")
        meta = participants.get((int(fight.id), int(actor_id or 0))) or {}
        if meta:
            player["character_id"] = meta.get("character_id")
            player["name"] = player.get("name") or meta.get("name") or ""
            player["server"] = player.get("server") or meta.get("server") or ""
            player["job"] = player.get("job") or meta.get("job") or ""
            player["is_guest"] = meta.get("is_guest", False)
        active = float(player.get("active_ms") or 0)

        # totalNDPS 等是累计值；字段缺失时退回 total，避免 0。
        total_raw = float(player.get("total") or 0)
        n_raw = player.get("n_raw")
        r_raw = player.get("r_raw")
        a_raw = player.get("a_raw")
        n_raw = total_raw if n_raw is None else float(n_raw)
        r_raw = total_raw if r_raw is None else float(r_raw)
        a_raw = total_raw if a_raw is None else float(a_raw)
        player["n"] = n_raw * 1000.0 / effective
        player["r"] = r_raw * 1000.0 / effective
        player["a"] = (a_raw * 1000.0 / active) if active >= 30_000 else None
        player["active_pct"] = (
            max(0.0, min(100.0, active * 100.0 / effective)) if effective else None
        )
        for key in ("n_raw", "r_raw", "a_raw"):
            player.pop(key, None)

    team_damage = sum(float(player.get("n") or 0) for player in players)
    casts = {}
    if include_casts:
        casts = fetch_phase_events(db, client, fight, window)
    return FightPhaseDps(
        fight_id=int(fight.id), phase=window.phase,
        window_ms=window.window_ms, downtime_ms=downtime,
        team_damage=team_damage,
        players_json=json.dumps(players, ensure_ascii=False, separators=(",", ":")),
        # 未拉 Casts 时存空串，供后续懒加载识别；已拉但确实为空时存 {}。
        casts_json=(json.dumps(casts, ensure_ascii=False, separators=(",", ":"))
                    if include_casts else ""),
        report_revision=report.revision,
        fetched_at=now_ms(),
    )


def missing_windows(db: Session, project_id: int, phase: int | None = None) -> list[tuple[Fight, PhaseWindow]]:
    """缺失窗口：已完成 + >=30s；按最新战斗优先。旧报告走 phase_json 兜底。"""
    fights = list(db.scalars(
        select(Fight).where(Fight.project_id == project_id, Fight.is_trash == 0)
        .order_by(Fight.start_at.desc(), Fight.id.desc())
    ))
    reports = {int(report.id): report for report in db.scalars(
        select(Report).where(Report.project_id == project_id)
    )}
    existing = {}
    if fights:
        for row in db.scalars(
            select(FightPhaseDps).where(FightPhaseDps.fight_id.in_(
                [int(fight.id) for fight in fights]))
        ):
            existing[(int(row.fight_id), int(row.phase))] = row
    out: list[tuple[Fight, PhaseWindow]] = []
    for fight in fights:
        report = reports.get(int(fight.report_id))
        for window in usable_windows(fight):
            if phase is not None and int(window.phase) != int(phase):
                continue
            row = existing.get((int(fight.id), int(window.phase)))
            if row is not None:
                revision_ok = (
                    report is None
                    or row.report_revision is None
                    or int(row.report_revision) == int(report.revision or 0)
                )
                if revision_ok and int(row.window_ms or 0) == int(window.window_ms):
                    continue
            out.append((fight, window))
    return out


def group_missing_by_fight(
        missing: Iterable[tuple[Fight, PhaseWindow]]) -> list[tuple[Fight, list[PhaseWindow]]]:
    """把缺失窗口按 pull 归组，保持传入顺序（最新 pull 在前）。

    完成一个较晚阶段必然也完成了它之前的阶段，所以同一把的所有缺失阶段
    一次补完；单次上限按 **pull（把）** 计，而不是按 ``(fight, phase)`` 计。
    这样 P1 的候选 pull 全部拉完后，后续阶段不会还留着同一批 pull 的缺口。
    """
    grouped: dict[int, tuple[Fight, list[PhaseWindow]]] = {}
    order: list[int] = []
    for fight, window in missing:
        key = int(fight.id)
        if key not in grouped:
            grouped[key] = (fight, [])
            order.append(key)
        grouped[key][1].append(window)
    return [grouped[key] for key in order]


def sync_project_dps(db: Session, project_id: int, client, limit: int = 50,
                     include_casts: bool = False,
                     progress=None, phase: int | None = None) -> dict:
    """从最新 pull 往回补缺；每一把一次补齐它所有已完成阶段的窗口。

    ``limit`` 是本次最多补多少 **把**（1–200），不再按阶段窗口数截断。
    ``phase`` 仅保留给显式只补某一阶段的旧调用；正常补缺不传，覆盖全部阶段。
    """
    missing = missing_windows(db, project_id, phase=phase)
    groups = group_missing_by_fight(missing)
    take = groups[:max(1, min(200, int(limit or 50)))]
    planned_calls = sum(len(windows) for _, windows in take)
    filled = 0
    failed = 0
    processed = 0
    errors: list[str] = []
    stop = False
    guard = PointsGuard(client)
    for fight, windows in take:
        processed += 1
        if not guard.before_pull(f"pull {fight.id}"):
            stop = True
            errors.append(guard.reason)
            break
        for window in windows:
            try:
                # 先成功拉到新数据，再替换旧行；避免拉取失败时把可用缓存删掉。
                row = fetch_phase(db, client, fight, window, include_casts=include_casts)
                old = db.scalar(select(FightPhaseDps).where(
                    FightPhaseDps.fight_id == int(fight.id),
                    FightPhaseDps.phase == int(window.phase),
                ))
                if old is not None:
                    db.delete(old)
                    db.commit()
                db.add(row)
                db.commit()
                filled += 1
            except ShortWindowError as exc:
                failed += 1
                errors.append(str(exc))
                db.rollback()
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                failed += 1
                message = str(exc)
                errors.append(f"{fight.id}/P{window.phase}: {message}")
                if "429" in message or "点数超限" in message:
                    stop = True
                    break
        if progress:
            progress(processed, len(take))
        if stop:
            break
    return {
        "filled": filled,
        "failed": failed,
        "processed": processed,
        "pulls": processed,
        "planned_calls": planned_calls,
        "rest": max(0, len(missing) - filled),
        "total_missing": len(missing),
        "total_pulls": len(groups),
        "points_used": round(filled * 1.5, 1),
        "points_guard": guard.reason or ("触发，已暂停" if guard.stopped else ""),
        "errors": errors[-20:],
    }


def missing_cast_rows(db: Session, project_id: int, phase: int | None = None) -> list[tuple[Fight, FightPhaseDps]]:
    """已有 DamageDone、但尚未拉 Casts 的缓存行（casts_json 为空串）。"""
    query = (
        select(FightPhaseDps, Fight)
        .join(Fight, Fight.id == FightPhaseDps.fight_id)
        .where(
            Fight.project_id == project_id,
            Fight.is_trash == 0,
            or_(
                FightPhaseDps.casts_json == "",
                func.instr(FightPhaseDps.casts_json, f'"__v":{CASTS_VERSION}') == 0,
            ),
        )
        .order_by(Fight.start_at.desc(), Fight.id.desc(), FightPhaseDps.phase)
    )
    if phase is not None:
        query = query.where(FightPhaseDps.phase == int(phase))
    rows = db.execute(query).all()
    return [(fight, row) for row, fight in rows]


def fetch_casts_for_row(db: Session, client, fight: Fight,
                        row: FightPhaseDps) -> bool:
    windows = [w for w in usable_windows(fight) if int(w.phase) == int(row.phase)]
    if not windows:
        return False
    window = windows[0]
    casts = fetch_phase_events(db, client, fight, window)
    row.casts_json = json.dumps(casts, ensure_ascii=False, separators=(",", ":"))
    row.fetched_at = now_ms()
    db.add(row)
    db.commit()
    return True


def group_cast_rows_by_fight(
        missing: Iterable[tuple[Fight, FightPhaseDps]]) -> list[tuple[Fight, list[FightPhaseDps]]]:
    """把缺失 Casts 的行按 pull 归组，保持传入顺序（最新 pull 在前）。

    与 DamageDone 补缺同口径：单次上限按把计，每一把一次补齐它所有缺失阶段的 Casts。
    """
    grouped: dict[int, tuple[Fight, list[FightPhaseDps]]] = {}
    order: list[int] = []
    for fight, row in missing:
        key = int(fight.id)
        if key not in grouped:
            grouped[key] = (fight, [])
            order.append(key)
        grouped[key][1].append(row)
    return [grouped[key] for key in order]


def sync_project_casts(db: Session, project_id: int, client, phase: int | None = None,
                       limit: int = 50, progress=None) -> dict:
    """从最新 pull 往回补 Casts；每一把一次补齐它所有缺失阶段的施法数据。

    ``limit`` 是本次最多补多少 **把**（1–200），不再按 ``(fight, phase)`` 行数截断。
    """
    missing = missing_cast_rows(db, project_id, phase=phase)
    groups = group_cast_rows_by_fight(missing)
    take = groups[:max(1, min(200, int(limit or 50)))]
    planned_calls = sum(len(rows) for _, rows in take)
    filled = 0
    failed = 0
    processed = 0
    errors: list[str] = []
    stop = False
    guard = PointsGuard(client)
    for fight, rows in take:
        processed += 1
        if not guard.before_pull(f"pull {fight.id}"):
            stop = True
            errors.append(guard.reason)
            break
        for row in rows:
            try:
                if fetch_casts_for_row(db, client, fight, row):
                    filled += 1
                else:
                    failed += 1
                    errors.append(f"{fight.id}/P{row.phase}: 阶段窗口不可用")
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                failed += 1
                message = str(exc)
                errors.append(f"{fight.id}/P{row.phase}: {message}")
                if "429" in message or "点数超限" in message:
                    stop = True
                    break
        if progress:
            progress(processed, len(take))
        if stop:
            break
    return {
        "filled": filled,
        "failed": failed,
        "processed": processed,
        "pulls": processed,
        "planned_calls": planned_calls,
        "rest": max(0, len(missing) - filled),
        "total_missing": len(missing),
        "total_pulls": len(groups),
        "points_used": round(filled * 1.5, 1),
        "points_guard": guard.reason or ("触发，已暂停" if guard.stopped else ""),
        "errors": errors[-20:],
    }


def _median(values: Iterable[float]) -> float | None:
    vals = [float(v) for v in values if v is not None]
    return statistics.median(vals) if vals else None


def normalize_cached_player(player: dict, window_ms: int, downtime_ms: int) -> dict:
    """兼容 0.2.0 早期缓存：当时 n/r/a 都用 activeTime 做分母。

    新缓存有 ``active_pct``；旧缓存没有。旧缓存可精确还原：
    ``old_n = totalNDPS*1000/active``，所以
    ``new_n = old_n * active / (window-downtime)``；r 同理，a 保持不变。
    """
    if not isinstance(player, dict) or player.get("active_pct") is not None:
        return player
    active = float(player.get("active_ms") or 0)
    effective = max(1, int(window_ms or 0) - int(downtime_ms or 0))
    if active <= 0:
        return player
    factor = active / effective
    for key in ("n", "r"):
        try:
            value = player.get(key)
            if value is not None:
                player[key] = float(value) * factor
        except (TypeError, ValueError):
            pass
    player["active_pct"] = max(0.0, min(100.0, active * 100.0 / effective))
    return player


def _legacy_identity_key(character_id, name: str, server: str) -> str:
    """无名册项目的兜底身份键（有名册时一律走 i:<assignment_id>）。"""
    if character_id is not None:
        try:
            return f"c:{int(character_id)}"
        except (TypeError, ValueError):
            pass
    return f"n:{name}|{server}"


def aggregate(project_id: int, phase: int, metric: str = "ndps",
              actor_id: int | None = None, identity: str | None = None,
              db: Session | None = None, range_code: str = "all") -> dict:
    """聚合某项目某阶段缓存；不做 FFLogs 调用。

    ``identity`` 是前端使用的稳定身份键（``c:<character_id>`` 或
    ``n:<name>|<server>``）。``actor_id`` 仅为兼容旧调用保留。
    """
    db = db
    key, label = METRICS.get(metric, METRICS["ndps"])
    team_metric = "ndps" if metric == "active" else metric
    fights = list(db.scalars(
        select(Fight).where(Fight.project_id == project_id, Fight.is_trash == 0)
        .order_by(Fight.start_at, Fight.id)
    ))
    if range_code and str(range_code) != "all" and fights:
        # 与施法分析同口径：以最后一场战斗为基准往前推（局部导入避免循环依赖）。
        from .analysis import RANGE_DAYS
        days = RANGE_DAYS.get(str(range_code))
        if days:
            latest = max(int(f.start_at) for f in fights)
            cutoff = latest - days * 86_400_000
            fights = [f for f in fights if int(f.start_at) >= cutoff]
    rows = []
    if fights:
        rows = list(db.scalars(
            select(FightPhaseDps).where(
                FightPhaseDps.fight_id.in_([int(fight.id) for fight in fights]),
                FightPhaseDps.phase == int(phase),
            )
        ))
    by_fight = {int(row.fight_id): row for row in rows}
    report_revisions = {
        int(report.id): report.revision
        for report in db.scalars(select(Report).where(Report.project_id == project_id))
    }
    # 「覆盖身份」只看当前名册安排，不能拿 character 全表：
    # character 里可能有导入日志时留下、但从未加入名册的角色。
    roster_assignments = list(db.scalars(
        select(RosterAssignment).where(RosterAssignment.project_id == project_id)
    ))
    active_assignments = [row for row in roster_assignments if row.ends_on is None]
    active_ids = {int(row.character_id) for row in active_assignments}
    valid_ids = active_ids or {int(row.character_id) for row in roster_assignments}
    char_rows = list(db.scalars(
        select(Character).where(Character.project_id == project_id)
    ))
    char_by_id = {int(row.id): row for row in char_rows}
    valid_names = {
        (str(char_by_id[cid].name or ""), str(char_by_id[cid].server or ""))
        for cid in valid_ids if cid in char_by_id
    }
    participants = _participants(db, fights)
    # 身份路由（与名册 / 出勤同口径）：每场战斗按「当天在队 + 职业一致」严格
    # 匹配到 assignment，身份键 = i:<assignment_id>，职业 / 位置直接来自
    # 身份本身。落不到任何身份的战斗 = 未登记，不计入对比（见 unregistered）。
    # 项目完全没有名册时退回旧的 c:/n: 键，保证 DPS 页仍可用。
    from .fight_identity import IdentityDirectory

    directory = IdentityDirectory(db, project_id)
    char_by_name_server = {
        (str(row.name or ""), str(row.server or "")): int(row.id) for row in char_rows
    }
    unregistered_fights: dict[int, dict] = {}

    pulls: list[dict] = []
    identities: dict[str, dict] = {}
    for fight in fights:
        windows = [w for w in usable_windows(fight) if int(w.phase) == int(phase)]
        if not windows:
            continue
        window = windows[0]
        row = by_fight.get(int(fight.id))
        revision = report_revisions.get(int(fight.report_id))
        if (row is not None and revision is not None
                and row.report_revision is not None
                and int(row.report_revision) != int(revision)):
            # 报告重传后旧缓存不再参与统计；补缺任务会重新拉取。
            row = None
        pull = {
            "fight_id": int(fight.id),
            "date": int(fight.start_at),
            "is_kill": bool(fight.is_kill),
            "dur_ms": int(fight.dur_ms or 0),
            "window_ms": int(window.window_ms),
            "effective_ms": max(1, int(window.window_ms) - (int(row.downtime_ms) if row is not None else 0)),
            "downtime_ms": int(row.downtime_ms) if row is not None else 0,
            "cached": row is not None,
            "team": {"ndps": 0.0, "rdps": 0.0, "adps": 0.0},
            "team_damage": 0.0,
            "values": {},
            "active_values": {},
            "entries": [],
        }
        if row is not None:
            try:
                players = json.loads(row.players_json or "[]")
            except Exception:
                players = []
            if not isinstance(players, list):
                players = []
            seen_identities: set[str] = set()
            for player in players:
                if not isinstance(player, dict):
                    continue
                actor = player.get("actor_id")
                try:
                    actor_int = int(actor or 0)
                except (TypeError, ValueError):
                    actor_int = 0
                meta = participants.get((int(fight.id), actor_int)) or {}
                cid = player.get("character_id")
                if cid is None:
                    cid = meta.get("character_id")
                name = str(player.get("name") or meta.get("name") or "")
                server = str(player.get("server") or meta.get("server") or "")
                job = str(player.get("job") or meta.get("job") or "")
                # 名册过滤：有角色 ID 用 ID；否则用名字+服务器。野人不进对比。
                if valid_ids:
                    if cid is None and (name, server) in valid_names:
                        cid = char_by_name_server.get((name, server))
                    if cid is not None and int(cid) in valid_ids:
                        pass
                    elif (name, server) in valid_names:
                        pass
                    else:
                        continue
                if directory.members:
                    day = local_date(int(fight.start_at))
                    assignment_id = (directory.strict_match(
                        int(cid), job, day) if cid is not None else None)
                    if assignment_id is None:
                        # 未登记身份（当天不在队 / 职业不一致）：不计入任何身份。
                        if cid is not None and int(cid) in valid_ids:
                            bucket = unregistered_fights.setdefault(int(cid), {
                                "character_id": int(cid), "name": name, "fights": set(),
                            })
                            bucket["name"] = bucket["name"] or name
                            bucket["fights"].add(int(fight.id))
                        continue
                    member = directory.get(assignment_id)
                    identity_key = f"i:{int(assignment_id)}"
                    name = (member.name if member else "") or name
                    server = (member.server if member else "") or server
                    job = (member.job if member else "") or job
                    position = (member.effective_position if member else None) or ""
                else:
                    identity_key = _legacy_identity_key(cid, name, server)
                    position = ""
                normalize_cached_player(player, row.window_ms, row.downtime_ms)
                n_value = float(player.get("n") or 0)
                r_value = float(player.get("r") or 0)
                a_value = player.get("a")
                active_value = player.get("active_pct")
                if active_value is None and player.get("active_ms") is not None:
                    # 兼容 0.2.0 早期缓存：当时只存了 active_ms。
                    active_value = max(
                        0.0, min(100.0, float(player.get("active_ms") or 0) * 100.0 / pull["effective_ms"]))
                if metric == "active":
                    value = active_value
                elif metric == "rdps":
                    value = r_value
                elif metric == "adps":
                    value = a_value
                else:
                    value = n_value
                player["identity_key"] = identity_key
                player["character_id"] = cid
                player["name"] = name
                player["server"] = server
                player["job"] = job
                player["position"] = position
                player["value"] = value
                pull["values"][identity_key] = value
                pull["active_values"][identity_key] = active_value
                pull["entries"].append({
                    "identity_key": identity_key,
                    "actor_id": actor_int,
                    "name": name,
                    "server": server,
                    "job": job,
                    "value": value,
                })
                pull["team"]["ndps"] += n_value
                pull["team"]["rdps"] += r_value
                pull["team"]["adps"] += float(a_value or 0)
                item = identities.setdefault(identity_key, {
                    "key": identity_key,
                    "character_id": cid,
                    "assignment_id": (int(assignment_id)
                                    if identity_key.startswith("i:") else None),
                    "actor_id": actor_int,
                    "name": name,
                    "server": server,
                    "job": job,
                    "position": position,
                    "jobs": set(),
                    "samples": 0,
                    "values": [],
                    "actor_ids": set(),
                })
                if identity_key not in seen_identities:
                    item["samples"] += 1
                    seen_identities.add(identity_key)
                item["values"].append(value)
                item["actor_ids"].add(actor_int)
                if job:
                    item["job"] = job
                    item["jobs"].add(canonical_job(job) or job)
                if position:
                    item["position"] = position
        pull["team_damage"] = float(pull["team"].get(team_metric) or 0)
        pulls.append(pull)

    # 身份中位
    players_out = []
    for item in identities.values():
        item.pop("actor_ids", None)
        item["median"] = _median(item.pop("values"))
        if item["median"] is not None:
            players_out.append(item)
    players_out.sort(key=lambda p: (-(p.get("median") or 0), p.get("name") or ""))
    # 覆盖身份：分母 = 当前名册身份（roster_identity），不是 character 全表。
    # 分母只算未离队的身份；分子要求该身份的角色 + 职业在缓存里真的出现过。
    if active_assignments:
        jobs_by_char: dict[int, set[str]] = {}
        for item in identities.values():
            cid = item.get("character_id")
            if cid is None:
                continue
            jobs_by_char.setdefault(int(cid), set()).update(item.get("jobs") or set())
        roster_count = len(active_assignments)
        covered_count = sum(
            1 for row in active_assignments
            if (canonical_job(row.job) or row.job) in jobs_by_char.get(int(row.character_id), set())
        )
    else:
        roster_count = len(valid_ids)
        covered_count = len(players_out)
    for item in players_out:
        item.pop("jobs", None)
    medians = [p["median"] for p in players_out if p.get("median") is not None]
    team_values = [float(p["team"].get(team_metric) or 0) for p in pulls if p["cached"]]
    team_median = _median(team_values)
    personal_median = _median(medians)

    # 百分比：DPS 口径 = 个人中位 ÷ 团队中位团伤；活跃率 = 个人中位 ÷ 团队个人中位。
    for player in players_out:
        denom = personal_median if metric == "active" else team_median
        player["share"] = (
            (player["median"] / denom * 100.0)
            if denom and player.get("median") is not None else None
        )

    selected_key = identity
    if not selected_key and actor_id is not None:
        for item in players_out:
            if int(item.get("actor_id") or -1) == int(actor_id):
                selected_key = item["key"]
                break
    if not selected_key and players_out:
        selected_key = players_out[0]["key"]

    abilities: list[dict] = []
    cast_series: list[dict] = []
    potion_items: dict[int, int] = {}
    hidden_unknown: dict[int, int] = {}
    if selected_key:
        counts: dict[str, list[int]] = {}
        shares: dict[str, list[float]] = {}
        ids: dict[str, int | None] = {}
        names: dict[str, str] = {}
        for pull in pulls:
            entry = next(
                (item for item in pull["entries"] if item["identity_key"] == selected_key),
                None,
            )
            if entry is None:
                cast_series.append({
                    "fight_id": pull["fight_id"], "date": pull["date"], "values": {},
                    "potions": None,
                })
                continue
            casts = _casts_for_row(db, pull["fight_id"], phase)
            raw_items = casts.get(str(entry["actor_id"])) or []
            potions = 0
            for item in raw_items:
                # is_potion 按 id 现算（guid=item_id+1e6）：旧缓存里 consumable
                # 标记是错的，不能只看标记。
                if (item.get("consumable") or is_consumable_cast(item.get("name") or "")
                        or skilldb.is_potion(item.get("id"))):
                    potions += max(0, int(item.get("casts") or 0))
                    item_id = item.get("id")
                    if item_id is not None:
                        try:
                            # 统一归一为原始 item_id（缓存里可能是 guid=item_id+1e6），
                            # 前端拿它查 items.json 与拼爆发药图标。
                            info = skilldb.potion_info(item_id)
                            key = int(info["item_id"]) if info else int(item_id)
                            potion_items[key] = potion_items.get(key, 0) \
                                + max(0, int(item.get("casts") or 0))
                        except (TypeError, ValueError):
                            pass
            items = [
                item for item in raw_items
                if not item.get("consumable")
                and not is_consumable_cast(item.get("name") or "")
                and not skilldb.is_potion(item.get("id"))
                and not is_auto_attack(item.get("name") or "", item.get("id"))
                # 解析不到且非道具的 id（小众技能 / 新版本动作）：不进施法列表，
                # 避免 #<id> 噪音；保留在 __log，不丢原始数据。
                and (item.get("id") is None
                     or skilldb.skill_info(item.get("id")) is not None)
            ]
            for item in raw_items:
                if (item.get("id") is not None
                        and skilldb.skill_info(item.get("id")) is None
                        and not skilldb.is_potion(item.get("id"))
                        and not item.get("consumable")
                        and not is_consumable_cast(item.get("name") or "")):
                    try:
                        aid = int(item["id"])
                    except (TypeError, ValueError):
                        continue
                    hidden_unknown[aid] = hidden_unknown.get(aid, 0) \
                        + max(0, int(item.get("casts") or 0))
            total = sum(max(0, int(item.get("casts") or 0)) for item in items)
            series_values: dict[str, int] = {}
            for item in items:
                action_id = item.get("id")
                cast_name = normalize_cast_name(
                    str(item.get("name") or "").strip(), action_id)
                count = max(0, int(item.get("casts") or 0))
                if not count:
                    continue
                ability_key = (str(int(action_id)) if action_id is not None
                               else f"name:{cast_name}")
                series_values[ability_key] = count
                if ability_key not in ids:
                    ids[ability_key] = int(action_id) if action_id is not None else None
                    names[ability_key] = cast_name or f"#{action_id}"
                counts.setdefault(ability_key, []).append(count)
                shares.setdefault(ability_key, []).append(
                    (count / total * 100.0) if total else 0.0)
            cast_series.append({
                "fight_id": pull["fight_id"], "date": pull["date"],
                "values": series_values,
                "potions": potions,
            })
        for ability_key, values in counts.items():
            abilities.append({
                "key": ability_key,
                "name": names.get(ability_key) or ability_key,
                "action_id": ids.get(ability_key),
                "median_casts": _median(values),
                "median_share": _median(shares.get(ability_key) or []),
            })
        abilities.sort(key=lambda x: (-(x["median_casts"] or 0), x["name"]))

    # 爆发药汇总：每把数量序列 + 道具明细（item_id -> 总次数），供前端单独成行展示。
    potion_pulls = [int(row.get("potions") or 0)
                  for row in cast_series if row.get("potions") is not None]
    potions_out = None
    if potion_pulls:
        potions_out = {
            "median": _median(potion_pulls),
            "total": sum(potion_pulls),
            "pulls": len(potion_pulls),
            "items": [{"item_id": item_id, "casts": count}
                      for item_id, count in sorted(
                          potion_items.items(), key=lambda kv: -kv[1])],
        }

    return {
        "project_id": project_id,
        "phase": phase,
        "metric": metric,
        "metric_label": label,
        "identity": selected_key,
        "completed": len(pulls),
        "cached": sum(1 for pull in pulls if pull["cached"]),
        "players": players_out,
        "pulls": pulls,
        "median": personal_median,
        "team_median": team_median,
        "team_damage_median": team_median,
        "roster_count": roster_count,
        "covered_count": covered_count,
        # 施法缺口 = 未拉取 或 缓存版本旧（如 v3 → v4 需重拉 events）。
        "casts_missing": sum(
            1 for row in rows
            if not row.casts_json or f'"__v":{CASTS_VERSION}' not in row.casts_json),
        "abilities": abilities,
        "cast_series": cast_series,
        # 已隐藏的小众/未识别技能（id -> 总次数），前端在施法卡片脚标注。
        "hidden_unknown": {str(k): v for k, v in sorted(hidden_unknown.items())},
        "potions": potions_out,
        # 有角色但落不到任何身份的战斗（当天不在队 / 职业不一致），不计入对比。
        "unregistered": [
            {"character_id": bucket["character_id"], "name": bucket["name"],
             "fights": len(bucket["fights"])}
            for bucket in sorted(unregistered_fights.values(),
                                 key=lambda b: (b["name"] or "", b["character_id"]))
        ],
    }


def _casts_for_row(db: Session, fight_id: int, phase: int) -> dict:
    row = db.scalar(select(FightPhaseDps).where(
        FightPhaseDps.fight_id == int(fight_id), FightPhaseDps.phase == int(phase)))
    if row is None or not row.casts_json:
        return {}
    try:
        value = json.loads(row.casts_json or "{}")
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}
