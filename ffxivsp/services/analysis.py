"""施法分析引擎：GCD 利用率 / 断档定位与对比 / 单技能趋势 / 爆发药窗口。

数据源是 dps.py 的 v4 施法缓存（casts_json["__log"]：fight 相对毫秒时间戳流）。
口径（与 docs/design 二期定稿一致）：
- GCD 判定：本地技能包 action_category 2=魔法 / 3=战技；4=能力 为 oGCD；未知 id 不进 GCD。
- GCD 利用率（xivanalysis AlwaysBeCasting 思路）：相邻 GCD cast 事件间隔，
  每段最多计 1 个 GCD 周期（周期 = 本窗口 ≤6s 间隔的中位数，回退 2.5s），
  覆盖率 ÷ 个人 activeTime。不做「理论 cast 数」估算。
- 断档：连续时间轴上相邻 GCD 间隔 ≥6s；断档时长 = 间隔 - 周期（浪费部分）。
  15s 桶只做跨人对比归因，判定不受桶边界影响。
- 断档对比提醒：本人在某桶 ≥3 把断档，且同桶有出勤队友的中位数 ≤1。
- 爆发药：战斗级分析（跨 P）。窗口 = 喝药起 30s；窗口右界超出战斗结束 = 截断，
  截断把不参与最好/最坏排名。按喝药时刻聚类（间隔 >20s 切组，组内 ≥3 把才排名）。
  威力 = 基准威力合计（不含暴击/直击/连击/团辅修正，已决定不做必直爆修正）。
- 众数轴 = 完整施法序列（技能顺序一致才算同一轴）出现次数最多的药窗轴；
  卡片数量统计仍按技能次数。
"""

from __future__ import annotations

import json
import statistics
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Character, Fight, FightParticipant, FightPhaseDps, Report, RosterAssignment
from . import skilldb
from .dps import (
    CASTS_VERSION, _participants, normalize_cached_player,
    phase_windows, usable_windows,
)

GAP_THRESHOLD_MS = 6_000
GAP_CYCLE_MAX_MS = 6_000
DEFAULT_CYCLE_MS = 2_500
BUCKET_MS = 15_000
POTION_WINDOW_MS = 30_000
GROUP_SPLIT_MS = 20_000
MIN_GROUP_WINDOWS = 3
MIN_ALERT_PULLS = 3
MIN_PHASE_PULLS = 5
# 机制行：出勤身份中 ≥60% 在同桶有断档 → 全团集体断档（机制/转阶段），只参考不提醒。
MECHANISM_RATIO = 0.6


@dataclass
class PullCasts:
    """一把战斗一个阶段的 v4 施法数据（含身份映射）。"""

    fight: Fight
    window: "object"  # PhaseWindow
    row: FightPhaseDps
    level: int
    # identity_key -> {actor_id, name, server, job, position, active_ms}
    identities: dict = field(default_factory=dict)
    # actor_id -> [[ms, ability_id], ...]（fight 相对毫秒）
    logs: dict = field(default_factory=dict)
    # actor_id -> [{id, name, casts, consumable}, ...]
    abilities: dict = field(default_factory=dict)

    def log_for(self, identity_key: str) -> list | None:
        meta = self.identities.get(identity_key)
        if not meta:
            return None
        return self.logs.get(int(meta["actor_id"]))

    def active_ms_for(self, identity_key: str) -> float:
        meta = self.identities.get(identity_key) or {}
        return float(meta.get("active_ms") or 0)


def _valid_identity_filter(db: Session, project_id: int):
    """名册过滤（与 dps.aggregate 同口径）：有角色 ID 用 ID，否则用名字+服务器。"""
    assignments = list(db.scalars(
        select(RosterAssignment).where(RosterAssignment.project_id == project_id)
    ))
    active = [row for row in assignments if row.ends_on is None]
    valid_ids = {int(row.character_id) for row in (active or assignments)}
    char_rows = {int(c.id): c for c in db.scalars(
        select(Character).where(Character.project_id == project_id))}
    valid_names = {
        (str(char_rows[cid].name or ""), str(char_rows[cid].server or ""))
        for cid in valid_ids if cid in char_rows
    }
    return valid_ids, valid_names


DAY_MS = 86_400_000
# 与进度命令同口径的时间范围（以最后一场战斗为基准往前推，不是自然周/月）。
RANGE_DAYS = {"week": 7, "2weeks": 14, "30d": 30}


def range_cutoff_ms(fights: list, range_code: str) -> int | None:
    """范围 → 起始 cutoff（fight.start_at 毫秒）。全部/未知返回 None。

    以 fights 里最后一场为基准，与看板/进度的 recent_days 口径一致。
    """
    days = RANGE_DAYS.get(str(range_code or "all"))
    if not days or not fights:
        return None
    latest = max(int(f.start_at) for f in fights)
    return latest - days * DAY_MS


def collect_pull_casts(db: Session, project_id: int, phase: int | None = None,
                       range_code: str = "all") -> list[PullCasts]:
    """收集项目缓存里的 v4 施法数据；phase=None 时收集全部阶段（爆发药用）。

    ``range_code``：all/week/2weeks/30d，先按「最后一场战斗」基准滤把数再计算。
    """
    from .encounters import project_encounter_fields

    fights = list(db.scalars(
        select(Fight).where(Fight.project_id == project_id, Fight.is_trash == 0)
        .order_by(Fight.start_at, Fight.id)
    ))
    if not fights:
        return []
    cutoff = range_cutoff_ms(fights, range_code)
    if cutoff is not None:
        fights = [f for f in fights if int(f.start_at) >= cutoff]
        if not fights:
            return []
    reports = {int(r.id): r for r in db.scalars(
        select(Report).where(Report.project_id == project_id))}
    query = select(FightPhaseDps).where(
        FightPhaseDps.fight_id.in_([int(f.id) for f in fights]))
    if phase is not None:
        query = query.where(FightPhaseDps.phase == int(phase))
    rows = {(int(r.fight_id), int(r.phase)): r for r in db.scalars(query)}
    participants = _participants(db, fights)
    valid_ids, valid_names = _valid_identity_filter(db, project_id)
    # 身份路由与 dps.aggregate 同口径：每场按「当天在队 + 职业一致」严格匹配到
    # assignment（身份键 i:<assignment_id>，职业 / 位置来自身份本身）；落不到
    # 任何身份的战斗不参与施法分析。
    from ..core.timeutil import local_date
    from .fight_identity import IdentityDirectory

    directory = IdentityDirectory(db, project_id)
    char_rows = {int(c.id): c for c in db.scalars(
        select(Character).where(Character.project_id == project_id))}
    char_by_name_server = {
        (str(c.name or ""), str(c.server or "")): int(c.id) for c in char_rows.values()
    }
    from ..models import Project
    project = db.get(Project, project_id)
    level = skilldb.pick_level(
        project_encounter_fields(db, project).get("duty_level")) if project else 100

    out: list[PullCasts] = []
    for fight in fights:
        report = reports.get(int(fight.report_id))
        revision = int(report.revision or 0) if report else None
        for window in usable_windows(fight):
            if phase is not None and int(window.phase) != int(phase):
                continue
            row = rows.get((int(fight.id), int(window.phase)))
            if row is None or not row.casts_json:
                continue
            if revision is not None and row.report_revision is not None \
                    and int(row.report_revision) != revision:
                continue
            try:
                casts = json.loads(row.casts_json or "{}")
            except Exception:  # noqa: BLE001
                continue
            if int(casts.get("__v") or 0) < CASTS_VERSION or "__log" not in casts:
                continue  # 旧版缓存靠补缺任务升级，不参与分析
            logs = {int(a): [list(e) for e in entries]
                    for a, entries in (casts.get("__log") or {}).items()
                    if str(a).lstrip("-").isdigit()}
            abilities = {int(a): items for a, items in casts.items()
                         if str(a).lstrip("-").isdigit() and isinstance(items, list)}
            try:
                players = json.loads(row.players_json or "[]")
            except Exception:  # noqa: BLE001
                players = []
            identities: dict = {}
            day = local_date(int(fight.start_at))
            for player in players if isinstance(players, list) else []:
                if not isinstance(player, dict):
                    continue
                try:
                    actor_id = int(player.get("actor_id") or 0)
                except (TypeError, ValueError):
                    continue
                meta = participants.get((int(fight.id), actor_id)) or {}
                cid = player.get("character_id")
                if cid is None:
                    cid = meta.get("character_id")
                name = str(player.get("name") or meta.get("name") or "")
                server = str(player.get("server") or meta.get("server") or "")
                if valid_ids:
                    if cid is None and (name, server) in valid_names:
                        cid = char_by_name_server.get((name, server))
                    if cid is not None and int(cid) in valid_ids:
                        pass
                    elif (name, server) in valid_names:
                        pass
                    else:
                        continue
                job = str(player.get("job") or meta.get("job") or "")
                assignment_id = (directory.strict_match(
                    int(cid), job, day) if cid is not None else None)
                if assignment_id is None:
                    continue  # 未登记身份不参与施法分析
                key = f"i:{int(assignment_id)}"
                if key in identities:
                    continue
                member = directory.get(assignment_id)
                normalize_cached_player(player, row.window_ms, row.downtime_ms)
                identities[key] = {
                    "actor_id": actor_id,
                    "character_id": (int(member.character_id) if member else None),
                    "name": (member.name if member else "") or name,
                    "server": (member.server if member else "") or server,
                    "job": (member.job if member else "") or job,
                    "position": (member.effective_position if member else None) or "",
                    "active_ms": float(player.get("active_ms") or 0),
                }
            out.append(PullCasts(fight=fight, window=window, row=row, level=level,
                                 identities=identities, logs=logs, abilities=abilities))
    return out


# ---------------------------------------------------------------------------
# GCD 利用率 / 断档
# ---------------------------------------------------------------------------

def gcd_cycle(gcd_ts: list[int]) -> float:
    """GCD 周期：相邻间隔 ≤6s 的中位数；样本不足回退 2.5s。"""
    gaps = [b - a for a, b in zip(gcd_ts, gcd_ts[1:]) if b - a <= GAP_CYCLE_MAX_MS]
    if len(gaps) >= 3:
        try:
            return float(statistics.median(gaps))
        except statistics.StatisticsError:
            pass
    return float(DEFAULT_CYCLE_MS)


def gcd_analysis(log: list | None, window, active_ms: float, level: int) -> dict | None:
    """单把 GCD 利用率 + 断档段。log 为 None（该把无此身份）返回 None。"""
    if log is None:
        return None
    start_ms = int(window.start_ms)
    end_ms = int(window.end_ms)
    events = [(int(ms), int(aid)) for ms, aid in log
              if start_ms <= int(ms) <= end_ms]
    events.sort(key=lambda e: e[0])
    gcd_ts = [ms for ms, aid in events if skilldb.gcd_category(aid, level) == "gcd"]
    if len(gcd_ts) < 2:
        return {"gcd_count": len(gcd_ts), "cycle_ms": DEFAULT_CYCLE_MS,
                "coverage_ms": 0, "util_pct": None, "gaps": []}
    cycle = gcd_cycle(gcd_ts)
    gaps_raw = [b - a for a, b in zip(gcd_ts, gcd_ts[1:])]
    coverage = sum(min(g, cycle) for g in gaps_raw)
    coverage += min(cycle, max(0, end_ms - gcd_ts[-1]))
    util = (coverage / active_ms * 100.0) if active_ms > 0 else None
    if util is not None:
        util = max(0.0, min(100.0, util))
    segments = [{
        "start_ms": a, "start_rel_ms": a - start_ms,
        "dur_ms": int(g - cycle),
    } for a, g in zip(gcd_ts, gaps_raw) if g >= GAP_THRESHOLD_MS]
    return {
        "gcd_count": len(gcd_ts), "cycle_ms": round(cycle, 1),
        "coverage_ms": int(coverage), "util_pct": round(util, 2) if util is not None else None,
        "gaps": segments,
    }


def phase_gcd_overview(pulls: list[PullCasts], identity: str) -> dict:
    """GCD 利用率命令/面板视图：每把序列 + 汇总。"""
    series = []
    for pull in pulls:
        analysis = gcd_analysis(pull.log_for(identity), pull.window,
                                pull.active_ms_for(identity), pull.level)
        entry = {
            "fight_id": int(pull.fight.id),
            "date": int(pull.fight.start_at),
            "is_kill": bool(pull.fight.is_kill),
            "label": fight_label(pull.fight),
            "util_pct": None, "gaps": [],
        }
        if analysis is not None:
            entry["util_pct"] = analysis["util_pct"]
            entry["gaps"] = analysis["gaps"]
        series.append(entry)
    values = [s["util_pct"] for s in series if s["util_pct"] is not None]
    gap_pulls = sum(1 for s in series if s["gaps"])
    gap_total_ms = sum(g["dur_ms"] for s in series for g in s["gaps"])
    attended = sum(1 for p in pulls if p.log_for(identity) is not None)
    lowest = None
    if values:
        lowest_val = min(values)
        lowest = next((s for s in series if s["util_pct"] == lowest_val), None)
    return {
        "identity": identity,
        "series": series,
        "median": round(statistics.median(values), 2) if values else None,
        "lowest": lowest,
        "gap_pulls": gap_pulls,
        "gap_total_ms": gap_total_ms,
        "loss_per_pull_ms": round(gap_total_ms / attended) if attended else None,
        "attended": attended,
        "threshold_ms": GAP_THRESHOLD_MS,
    }


def fight_label(fight: Fight) -> str:
    from ..core.timeutil import to_local
    dt = to_local(int(fight.start_at))
    return f"{dt.month:02d}-{dt.day:02d} 第{int(fight.id)}把"


# ---------------------------------------------------------------------------
# 单技能趋势
# ---------------------------------------------------------------------------

def phase_skill_overview(pulls: list[PullCasts], identity: str, action_id: int) -> dict:
    """单技能：每把施法次数（中位/最大/最小 + 散点序列）、占全部施法比例。"""
    action_id = int(action_id)
    series = []
    counts_all: list[float] = []
    shares: list[float] = []
    for pull in pulls:
        log = pull.log_for(identity)
        count = None
        share = None
        if log is not None:
            start_ms, end_ms = int(pull.window.start_ms), int(pull.window.end_ms)
            count = sum(1 for ms, aid in log
                      if int(aid) == action_id and start_ms <= int(ms) <= end_ms)
            total = sum(1 for ms, _aid in log if start_ms <= int(ms) <= end_ms)
            share = (count / total * 100.0) if total else None
        series.append({
            "fight_id": int(pull.fight.id), "date": int(pull.fight.start_at),
            "is_kill": bool(pull.fight.is_kill), "label": fight_label(pull.fight),
            "count": count,
        })
        if count is not None:
            counts_all.append(float(count))
            if share is not None:
                shares.append(share)
    values = [s["count"] for s in series if s["count"] is not None]
    max_entry = next((s for s in series if s["count"] == max(values)), None) if values else None
    min_entry = next((s for s in series if s["count"] == min(values)), None) if values else None
    info = skilldb.skill_info(action_id) or {}
    return {
        "identity": identity, "action_id": action_id,
        "name": skilldb.skill_name(action_id),
        "info": {
            "kind": skilldb.gcd_category(action_id),
            "icon_id": info.get("icon_id") or 0,
            "class_job": info.get("class_job_name") or info.get("class_job") or "",
            "learned_level": info.get("learned_level"),
            "recast_text": info.get("recast_text") or "",
            "range_text": info.get("range_text") or "",
            "cast_text": info.get("cast_text") or "",
            "description": info.get("description") or "",
            "level_pack": info.get("level_cap"),
        },
        "series": series,
        "median": statistics.median(values) if values else None,
        "max": {"count": max(values), "label": max_entry["label"],
                "is_kill": max_entry["is_kill"]} if values else None,
        "min": {"count": min(values), "label": min_entry["label"],
                "is_kill": min_entry["is_kill"]} if values else None,
        "share_median": round(statistics.median(shares), 2) if shares else None,
        "attended": len(values),
    }


# ---------------------------------------------------------------------------
# 断档对比（15s 桶热图）
# ---------------------------------------------------------------------------

def gaps_heatmap(pulls: list[PullCasts]) -> dict | None:
    """跨人断档对比。阶段出勤把数 <5 不出分析。"""
    if len(pulls) < MIN_PHASE_PULLS:
        return None
    identities: dict[str, dict] = {}
    for pull in pulls:
        for key, meta in pull.identities.items():
            bucket = identities.setdefault(key, {
                "identity_key": key, "name": meta["name"], "job": meta["job"],
                "position": meta["position"], "buckets": {}, "attended": 0,
            })
            analysis = gcd_analysis(pull.log_for(key), pull.window,
                                    pull.active_ms_for(key), pull.level)
            if analysis is None:
                continue
            bucket["attended"] += 1
            for seg in analysis["gaps"]:
                idx = int(seg["start_rel_ms"] // BUCKET_MS)
                bucket["buckets"].setdefault(idx, set()).add(int(pull.fight.id))
    # 出勤 <3 的身份不参与（样本太少，避免误报）
    active_ids = {k: v for k, v in identities.items() if v["attended"] >= 3}
    if len(active_ids) < 2:
        return None
    # 桶集合 = 所有身份断档桶的并集，只展示有内容的行（机制行除外）
    all_buckets = sorted({idx for v in active_ids.values() for idx in v["buckets"]})
    if not all_buckets:
        return None
    # 阶段起点（战斗相对）：同阶段各把窗口起点一致，取中位数兜底异常把。
    phase_starts = sorted(int(p.window.start_ms) for p in pulls if p.window is not None)
    phase_start_ms = statistics.median(phase_starts) if phase_starts else 0

    def _abs_label(idx: int) -> str:
        total = int(phase_start_ms + idx * BUCKET_MS) // 1000
        return f"{total // 60}:{total % 60:02d}"

    rows = []
    for idx in all_buckets:
        counts = {k: len(v["buckets"].get(idx, set())) for k, v in active_ids.items()}
        attending = [v["attended"] for v in active_ids.values()]
        mech_hits = sum(1 for k in active_ids if counts[k] >= 1)
        is_mechanism = mech_hits >= max(2, len(active_ids) * MECHANISM_RATIO)
        rows.append({
            "bucket": idx,
            "label": f"+{idx * (BUCKET_MS // 1000) // 60}:{idx * (BUCKET_MS // 1000) % 60:02d}",
            "abs_label": _abs_label(idx),
            "counts": counts,
            "is_mechanism": is_mechanism,
        })
    # 提醒：本人 ≥3 把且同桶队友中位 ≤1（排除机制行）
    alerts = []
    for idx in all_buckets:
        for key, v in active_ids.items():
            own = len(v["buckets"].get(idx, set()))
            if own < MIN_ALERT_PULLS:
                continue
            mates = [len(other["buckets"].get(idx, set()))
                     for k, other in active_ids.items() if k != key]
            if mates and statistics.median(mates) <= 1:
                row = next((r for r in rows if r["bucket"] == idx), None)
                if row is None or row["is_mechanism"]:
                    continue
                alerts.append({
                    "identity_key": key, "name": v["name"], "position": v["position"],
                    "bucket": idx, "label": rows[[r["bucket"] for r in rows].index(idx)]["label"],
                    "abs_label": _abs_label(idx),
                    "own": own, "attended": v["attended"],
                    "mates_median": statistics.median(mates),
                })
    players = [{
        "identity_key": v["identity_key"], "name": v["name"], "job": v["job"],
        "position": v["position"], "attended": v["attended"],
    } for v in active_ids.values()]
    players.sort(key=lambda p: (position_sort(p["position"]), p["name"]))
    return {
        "pulls": len(pulls), "bucket_ms": BUCKET_MS,
        "threshold_ms": GAP_THRESHOLD_MS, "players": players, "rows": rows,
        "alerts": alerts,
    }


def position_sort(position: str) -> int:
    order = ("MT", "ST", "H1", "H2", "D1", "D2", "D3", "D4")
    try:
        return order.index(str(position or "").upper())
    except ValueError:
        return len(order)


# ---------------------------------------------------------------------------
# 爆发药窗口（战斗级）
# ---------------------------------------------------------------------------

def _potion_windows_for_pull(pull: PullCasts) -> list[dict]:
    """从一把（单阶段窗口）的日志里切爆发药窗口。返回带 phase 标注的窗口列表。"""
    start_ms, end_ms = int(pull.window.start_ms), int(pull.window.end_ms)
    fight_end = int(pull.fight.dur_ms or 0)
    windows = []
    for actor_id, entries in pull.logs.items():
        meta = next((m for m in pull.identities.values()
                     if int(m["actor_id"]) == int(actor_id)), None)
        if meta is None:
            continue
        identity_key = next((k for k, m in pull.identities.items()
                             if int(m["actor_id"]) == int(actor_id)), "")
        for ms, aid in entries:
            if not skilldb.is_potion(aid):
                continue
            t = int(ms)
            if t < 0:
                # 倒数喝药：归入 P1 起始
                pass
            w_end = min(t + POTION_WINDOW_MS, fight_end)
            trunc_ms = max(0, t + POTION_WINDOW_MS - fight_end)
            in_window = [(int(e_ms), int(e_aid)) for e_ms, e_aid in entries
                         if t <= int(e_ms) < min(t + POTION_WINDOW_MS, fight_end + 1)]
            in_window.sort(key=lambda e: e[0])
            sequence = [aid for _ms, aid in in_window]
            windows.append({
                "identity_key": next((k for k, m in pull.identities.items()
                                      if int(m["actor_id"]) == int(actor_id)), ""),
                "fight_id": int(pull.fight.id),
                "date": int(pull.fight.start_at),
                "is_kill": bool(pull.fight.is_kill),
                "label": fight_label(pull.fight),
                "t_ms": t,
                "phase": int(pull.window.phase),
                "trunc_ms": int(trunc_ms),
                "gcd": sum(1 for _ms, aid in in_window
                           if skilldb.gcd_category(aid, pull.level) == "gcd"),
                "ogcd": sum(1 for _ms, aid in in_window
                            if skilldb.gcd_category(aid, pull.level) == "ogcd"),
                "potency": sum(skilldb.base_potency(aid, pull.level)
                               for _ms, aid in in_window),
                "sequence": sequence,
                "potion_id": int(aid),
                "level": pull.level,
            })
    return windows


def _phase_bounds(fight: Fight) -> list[tuple[int, int, int]]:
    """[(phase, start_ms, end_ms)]（含未完成最后阶段，供瓶落 P 标注）。"""
    return [(int(w.phase), int(w.start_ms), int(w.end_ms))
            for w in phase_windows(fight)]


def potion_overview(pulls: list[PullCasts]) -> dict:
    """爆发药战斗级分析。``pulls`` 须为 collect_pull_casts(db, pid) 的全阶段数据。

    只统计阶段缓存齐全的把：缺任一已完成阶段的 v4 缓存会漏喝药事件，干脆整体跳过。
    """
    by_fight: dict[int, list[PullCasts]] = {}
    for pull in pulls:
        by_fight.setdefault(int(pull.fight.id), []).append(pull)
    usable_fights = []
    for fight_id, group in by_fight.items():
        fight = group[0].fight
        needed = {int(w.phase) for w in usable_windows(fight)}
        have = {int(p.window.phase) for p in group}
        if needed and needed.issubset(have):
            usable_fights.append((fight, group))
    identities: dict[str, dict] = {}
    for fight, group in usable_fights:
        fight_keys: set[str] = set()
        # 同一喝药事件可能出现在相邻两个阶段的日志里（窗口交界），按
        # (喝药时刻, 身份) 去重，并保留序列更长（截断更少）的那一份。
        by_key: dict[tuple[int, str], dict] = {}
        for pull in group:
            fight_keys.update(pull.identities.keys())
            for window in _potion_windows_for_pull(pull):
                key = str(window["identity_key"] or "")
                if not key:
                    continue
                dup_key = (int(window["t_ms"]), key)
                if dup_key not in by_key \
                        or len(window["sequence"]) > len(by_key[dup_key]["sequence"]):
                    by_key[dup_key] = window
        bounds = _phase_bounds(fight)
        for key in fight_keys:
            bucket = identities.setdefault(
                key, {"windows": [], "pulls": set(), "fights": set()})
            bucket["fights"].add(int(fight.id))
        for (t_ms, key), window in by_key.items():
            phase = next((int(p) for p, s, e in bounds if int(s) <= t_ms < int(e)),
                         int(bounds[0][0]) if bounds else 1)
            bucket = identities.setdefault(
                key, {"windows": [], "pulls": set(), "fights": set()})
            bucket["windows"].append(dict(window, phase=phase))
            bucket["pulls"].add(int(fight.id))
    meta_by_key: dict[str, dict] = {}
    for pull in pulls:
        for key, meta in pull.identities.items():
            meta_by_key.setdefault(key, meta)
    out = []
    for key, bucket in identities.items():
        meta = meta_by_key.get(key) or {}
        windows = sorted(bucket["windows"], key=lambda w: w["t_ms"])
        groups, ungrouped = _cluster_windows(windows)
        bottles = len(windows)
        potion_pulls = len(bucket["pulls"])
        out.append({
            "identity_key": key,
            "name": meta.get("name") or key,
            "job": meta.get("job") or "",
            "position": meta.get("position") or "",
            "attended": len(bucket["fights"]),
            "potion_pulls": potion_pulls,
            "bottles": bottles,
            "avg_bottles": round(bottles / potion_pulls, 2) if potion_pulls else None,
            "phase_counts": _phase_counts(windows),
            "groups": groups,
            "ungrouped": ungrouped,
        })
    out.sort(key=lambda item: (position_sort(item["position"]), item["name"]))
    return {"pulls": len(usable_fights), "identities": out,
            "window_ms": POTION_WINDOW_MS}


def _phase_counts(windows: list[dict]) -> dict:
    counts: dict[str, int] = {}
    for w in windows:
        label = f"P{int(w['phase'])}"
        counts[label] = counts.get(label, 0) + 1
    return counts


def _cluster_windows(windows: list[dict]) -> tuple[list[dict], list[dict]]:
    """按喝药时刻聚类：相邻（按 t 排序）间隔 >20s 切组；组内 <3 把归未分组。"""
    groups: list[list[dict]] = []
    current: list[dict] = []
    for window in windows:
        if current and window["t_ms"] - current[-1]["t_ms"] > GROUP_SPLIT_MS:
            groups.append(current)
            current = []
        current.append(window)
    if current:
        groups.append(current)
    ranked, ungrouped = [], []
    for group in groups:
        if len(group) < MIN_GROUP_WINDOWS:
            ungrouped.extend(group)
            continue
        ranked.append(_summarize_group(group))
    return ranked, ungrouped


def skill_map_for(ids, level: int) -> dict:
    """序列里的技能元数据：{id: {name, kind, icon_id}}（kind = gcd/ogcd/None）。"""
    out: dict[int, dict] = {}
    for aid in dict.fromkeys(int(a) for a in ids):
        row = skilldb.skill_info(aid, level) or {}
        item = skilldb.potion_info(aid) or {}
        out[aid] = {
            "name": str(row.get("name") or item.get("name") or f"#{aid}"),
            "kind": skilldb.gcd_category(aid, level),
            "icon_id": int(row.get("icon_id") or item.get("icon_id") or 0),
        }
    return out


def _summarize_group(group: list[dict]) -> dict:
    clean = [w for w in group if int(w.get("trunc_ms") or 0) <= 0]
    pool = clean or list(group)
    level = group[0].get("level") if group else None
    gcd_values = sorted(int(w["gcd"]) for w in pool)
    ogcd_values = sorted(int(w["ogcd"]) for w in pool)
    # 众数轴：完整施法序列口径（顺序一致才算同一轴）
    freq: dict[tuple, int] = {}
    for w in pool:
        seq = tuple(int(a) for a in w["sequence"])
        freq[seq] = freq.get(seq, 0) + 1
    modal_seq, modal_n = max(freq.items(), key=lambda kv: (kv[1], len(kv[0])))
    best = max(pool, key=lambda w: int(w["potency"]))
    worst = min(pool, key=lambda w: int(w["potency"]))
    label = _group_label(group)
    all_ids = [a for w in group for a in w["sequence"]]
    all_ids += [int(w["potion_id"]) for w in group if w.get("potion_id")]
    return {
        "label": label,
        "windows": len(group),
        "truncated": len(group) - len(clean),
        "median_gcd": _median(gcd_values),
        "median_ogcd": _median(ogcd_values),
        "skill_map": skill_map_for(all_ids, level),
        "modal": {
            "sequence": list(modal_seq), "agree": modal_n, "of": len(pool),
            "potency": next(int(w["potency"]) for w in pool
                            if tuple(int(a) for a in w["sequence"]) == modal_seq),
        },
        "best": {"fight_id": best["fight_id"], "label": best["label"],
                 "potency": int(best["potency"]), "sequence": best["sequence"],
                 "is_kill": best["is_kill"]},
        "worst": {"fight_id": worst["fight_id"], "label": worst["label"],
                  "potency": int(worst["potency"]), "sequence": worst["sequence"],
                  "is_kill": worst["is_kill"]},
        "detail": [{
            "fight_id": w["fight_id"], "label": w["label"],
            "date": w["date"], "is_kill": w["is_kill"], "t_ms": w["t_ms"],
            "phase": w["phase"], "trunc_ms": int(w.get("trunc_ms") or 0),
            "gcd": w["gcd"], "ogcd": w["ogcd"], "potency": w["potency"],
            "sequence": w["sequence"], "modal_match": tuple(int(a) for a in w["sequence"]) == modal_seq,
            "potion_id": w["potion_id"],
        } for w in group],
    }


def _group_label(group: list[dict]) -> str:
    phases = sorted({int(w["phase"]) for w in group})
    base = f"P{phases[0]}" if len(phases) == 1 else f"P{'/'.join(str(p) for p in phases)}"
    ts = sorted(int(w["t_ms"]) for w in group)

    def fmt(t: int) -> str:
        return f"+{t // 60000}:{(t % 60000) // 1000:02d}"

    return f"{base} {fmt(ts[0])}~{fmt(ts[-1])}"


def _median(values: list) -> float | None:
    vals = [float(v) for v in values if v is not None]
    return round(statistics.median(vals), 1) if vals else None
