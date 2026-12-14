"""0.2.0 项目状态指标与卡片八坑位。

状态指标从 ``fight`` 派生，显式的 ``ended_on`` 仍由 lifecycle 单独表示；其中
``clear_*`` 优先读取 ``project.clear_snapshot_*`` 上冻结的首杀快照（0.2.0-beta4），
其余 active / 进度指标实时计算：

* ``kill_count``            击杀次数（is_kill=1，排除小怪）
* ``first_fight_at``        首次战斗时间（最早非小怪战斗的 start_at）
* ``first_kill_at``         首杀时间（最早击杀战斗的 start_at）
* ``fastest_kill_ms``       最快击杀时长（击杀战斗里最短 dur_ms）
* ``furthest_total_progress`` 最远总进度（100 - fight_pct，击杀按 100）
* ``furthest_phase``        最远阶段
* ``boss_remaining``        最远阶段内最小的 boss 剩余 HP%
* ``clear_span_days``       开荒跨度：首杀日 - 首次战斗日（本地自然日，>=0；无击杀为空），
                            优先读取 ``project.clear_snapshot_*`` 冻结快照
* ``clear_effective_ms``    过本有效时长：首次战斗 → 首杀（含首杀那场）所有非小怪
                            ``dur_ms`` 之和；无击杀 = 空（0.2.0-beta4 起为 NULL）
* ``active_span_days``      全部非小怪战斗：最早一场 → 最晚一场的本地自然日差；
                            没有战斗 = 0
* ``active_effective_ms``   项目累计有效时长：全部非小怪战斗 ``dur_ms`` 之和
                            （无击杀时与 clear_effective_ms 相同口径）

卡片八坑位（需求 §3）：取**今天在队**的队员，按位置 MT/ST/H1/H2/D1–D4 归位；
同一位置多人时取**最早入队**的一个（入队时间为空视为最早，其次按角色名稳定排序）；
没人 / 没位置的位置显示 ``—``。职位缩写按 坦克 | 治疗 | 输出 三组分隔渲染。
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..core.timeutil import local_date
from ..models import Character, Fight, FightParticipant, Project, RosterAssignment, now_ms
from .jobs import canonical_job, job_display, job_role
from .jobicons import icon_for_identity
from .positions import POSITION_ORDER
from .progress import best_progress
from .tenure import effective_member_ids, member_spans, in_team


def status_metrics_for(db: Session, project_ids: Iterable[int]) -> dict[int, dict]:
    """批量计算项目状态指标；一次查询取回所有项目的有效战斗与快照列。"""
    ids = sorted({int(pid) for pid in project_ids})
    if not ids:
        return {}
    grouped: dict[int, list[Fight]] = {pid: [] for pid in ids}
    rows = db.scalars(select(Fight).where(
        Fight.project_id.in_(ids), Fight.is_trash == 0,
    ))
    for fight in rows:
        grouped.setdefault(int(fight.project_id), []).append(fight)
    projects = {int(project.id): project for project in db.scalars(
        select(Project).where(Project.id.in_(ids)))}
    return {pid: _metrics(fights, projects.get(pid)) for pid, fights in grouped.items()}


def status_metrics(db: Session, project_id: int) -> dict:
    return status_metrics_for(db, [project_id]).get(int(project_id), _metrics([]))


def _metrics(fights: list[Fight], project: Project | None = None) -> dict:
    from .clear_snapshot import times_from_fights

    kills = [fight for fight in fights if fight.is_kill]
    progress = best_progress(fights)
    durations = [int(fight.dur_ms) for fight in kills if fight.dur_ms is not None]
    times = times_from_fights(fights)

    # 过本口径优先用项目上冻结的快照；快照不存在 / 首杀已变化 / 首杀前战斗
    # 被直接改写（未走导入的极端情况）时回落实时计算，保证出参永远自洽。
    live_span_days = times["clear_span_days"]
    live_effective_ms = times["clear_effective_ms"]
    if (project is not None and project.clear_snapshot_at is not None
            and project.clear_first_kill_at == times["first_kill_at"]
            and project.clear_span_days == live_span_days
            and project.clear_effective_ms == live_effective_ms):
        clear_span_days = project.clear_span_days
        clear_effective_ms = project.clear_effective_ms
    else:
        clear_span_days = live_span_days
        clear_effective_ms = live_effective_ms

    return {
        "kill_count": len(kills),
        "first_fight_at": times["first_fight_at"],
        "first_kill_at": times["first_kill_at"],
        "clear_span_days": clear_span_days,
        "clear_effective_ms": clear_effective_ms,
        "active_span_days": times["active_span_days"],
        "active_effective_ms": times["active_effective_ms"],
        "fastest_kill_ms": min(durations) if durations else None,
        "furthest_total_progress": progress["best_total_progress"],
        "furthest_phase": progress["furthest_phase"],
        "boss_remaining": progress["boss_remaining"],
    }


def card_jobs_for(db: Session, project_ids: Iterable[int]) -> dict[int, list[dict]]:
    """批量组装项目卡片的 8 个坑位（固定顺序，缺人为 None）。"""
    ids = sorted({int(pid) for pid in project_ids})
    if not ids:
        return {}
    today = local_date(now_ms())
    roster_rows = db.execute(
        select(RosterAssignment, Character)
        .join(Character, Character.id == RosterAssignment.character_id)
        .where(RosterAssignment.project_id.in_(ids))
        .order_by(RosterAssignment.project_id, Character.name)
    ).all()

    spans_by_project = {pid: member_spans(db, pid) for pid in ids}
    today_members = {pid: effective_member_ids(db, pid, today) for pid in ids}

    grouped: dict[int, list[tuple[RosterAssignment, Character]]] = {pid: [] for pid in ids}
    for roster, character in roster_rows:
        pid = int(roster.project_id)
        if int(character.id) in today_members.get(pid, set()):
            grouped.setdefault(pid, []).append((roster, character))

    member_ids = {int(character.id) for rows in grouped.values() for _, character in rows}
    usage = _job_usage(db, ids, member_ids)
    return {
        pid: _card_jobs(rows, usage.get(pid, {}), spans_by_project.get(pid, {}))
        for pid, rows in grouped.items()
    }


def _job_usage(db: Session, project_ids: list[int], character_ids: set[int]) -> dict[int, dict[int, dict]]:
    """{project_id: {character_id: {"job": 职业, "count": 参战次数}}}。"""
    if not character_ids:
        return {}
    rows = db.execute(
        select(
            Fight.project_id,
            FightParticipant.character_id,
            FightParticipant.job,
            func.count().label("uses"),
            func.max(Fight.start_at).label("last_seen"),
        )
        .join(Fight, Fight.id == FightParticipant.fight_id)
        .where(
            Fight.project_id.in_(project_ids),
            Fight.is_trash == 0,
            FightParticipant.character_id.in_(character_ids),
            FightParticipant.job.is_not(None),
            FightParticipant.job != "",
        )
        .group_by(Fight.project_id, FightParticipant.character_id, FightParticipant.job)
    ).all()

    result: dict[int, dict[int, dict]] = {}
    for project_id, character_id, job, uses, last_seen in rows:
        if character_id is None:
            continue
        canonical = canonical_job(job)
        if not canonical:
            continue
        bucket = result.setdefault(int(project_id), {}).setdefault(int(character_id), {})
        item = bucket.get(canonical)
        if item is None or (int(uses), int(last_seen or 0)) > (item["count"], item["last_seen"]):
            bucket[canonical] = {"job": canonical, "count": int(uses), "last_seen": int(last_seen or 0)}
    return result


def _earliest_join(spans: list) -> str:
    """最早入队日；入队时间为空 = 从最初起（排在最前）。"""
    starts = [span.start_on for span in spans if span.start_on]
    return min(starts) if starts else ""


def _card_jobs(rows: list[tuple[RosterAssignment, Character]], usage: dict[int, dict],
               spans: dict[int, list]) -> list[dict]:
    slots: dict[str, dict] = {}
    for roster, character in rows:
        position = roster.position
        if position not in POSITION_ORDER:
            continue
        info = _member_job(roster, character, usage.get(int(character.id), {}))
        candidate = {
            "position": position,
            "character_id": int(character.id),
            "name": character.name,
            "server": character.server,
            "job": info["job"],
            "job_label": info["label"],
            "job_abbr": info["abbr"],
            "job_short": info.get("short"),
            **_thumb(info),
            "_key": (_earliest_join(spans.get(int(character.id), [])),
                     character.name, int(character.id)),
        }
        current = slots.get(position)
        # 同位置多人：取最早入队者（入队时间为空视为最早），其次按角色名 / id。
        if current is None or candidate["_key"] < current["_key"]:
            slots[position] = candidate

    return [_slot(position, slots.get(position)) for position in POSITION_ORDER]


def _thumb(info: dict) -> dict:
    icon = icon_for_identity(info.get("job"))
    return {"icon": icon["file"], "icon_kind": icon["kind"]}


def _slot(position: str, candidate: dict | None) -> dict:
    if candidate is None:
        return {
            "position": position, "character_id": None, "name": None, "server": None,
            "job": None, "job_label": None, "job_abbr": None, "job_short": None,
            "icon": "三色.png", "icon_kind": "multi", "missing": True,
        }
    return {
        "position": position,
        "character_id": candidate["character_id"],
        "name": candidate["name"],
        "server": candidate.get("server"),
        "job": candidate["job"],
        "job_label": candidate["job_label"],
        "job_abbr": candidate["job_abbr"],
        "job_short": candidate["job_short"],
        "icon": candidate["icon"],
        "icon_kind": candidate["icon_kind"],
        "missing": False,
    }


def _member_job(roster: RosterAssignment, character: Character, usage: dict[str, dict]) -> dict:
    """最常用职业（次数、最近使用）-> roster.job -> character.job。"""
    if usage:
        best = sorted(usage.values(), key=lambda item: (-item["count"], -item["last_seen"]))[0]
        display = job_display(best["job"])
        return {**display, "activity": best["count"]}
    fallback = roster.job or character.job
    if fallback:
        display = job_display(fallback)
        return {**display, "activity": 0}
    return {"job": None, "label": None, "abbr": None, "short": None,
            "role": job_role(fallback), "activity": 0}
