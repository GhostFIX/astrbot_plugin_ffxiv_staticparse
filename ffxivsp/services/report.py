"""项目导出报告数据（只读，供网页 PDF / PNG / JSON 导出）。

本模块只做查询与聚合，不写库、不调用 FFLogs。日期区间按本地时区
（``Asia/Shanghai``）的自然日解释：战斗 / 报告 / 场次用 ``start_at``，
考勤用班次的 ``occ_date``（本地日期字符串）。默认区间只取最早 / 最晚一场
实际战斗的日期，不会把未来计划班次算进来；``scope=calendar`` 时由前端传入
日历选中的日期区间。

0.2.0 起报告重新加入 DPS 章节：只读本地 ``fight_phase_dps`` 缓存，
不调用 FFLogs；没有缓存时省略 ``dps`` 字段。历史 DPS 指标表仍不读取。
"""

from __future__ import annotations

import json
import statistics
from collections import Counter, defaultdict
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..core.timeutil import combine, local_date, parse_date
from ..models import (
    Character, Fight, FightParticipant, FightPhaseDps, OccurrenceAttendance,
    Project, RosterAssignment, RaidSession, Report, ScheduleOccurrence, now_ms,
)
from . import attendance as att
from .assignments import list_assignments
from .dps import normalize_cached_player
from .fight_identity import IdentityDirectory, session_identity_participants
from .jobs import canonical_job, job_display, job_role
from .members import exclusive_end
from .phase import phase_display_labels, phase_layout, round_to_15
from .prefs import get_zone
from .progress import best_progress, total_progress
from .roster import roster_jobs
from .tenure import effective_identity_ids, effective_member_ids

DAY_MS = 86_400_000
ROLE_ORDER = {"tank": 0, "healer": 1, "dps": 2}
SCOPES = ("all", "range", "calendar")


class ReportRangeError(ValueError):
    """日期区间 / phases 参数不合法（API 层转 422）。"""


def _float_or_none(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None  # NaN 兜底


# ---------------------------------------------------------------- 日期区间


def project_date_bounds(db: Session, project_id: int) -> tuple[str, str]:
    """项目默认日期区间：最早 / 最晚一场战斗的本地日期。

    0.1.9 起不再把报告 / 场次 / 未来计划班次算进来，避免默认导出包含还没发生
    的日期；小怪战斗也是战斗，仍参与边界计算（但不会出现在报告正文里）。
    完全没有战斗时退化为今天。
    """
    row = db.execute(
        select(func.min(Fight.start_at), func.max(Fight.start_at)).where(
            Fight.project_id == project_id,
        )
    ).one()
    if row[0] is None or row[1] is None:
        today = local_date(now_ms())
        return today, today
    return local_date(int(row[0])), local_date(int(row[1]))


def resolve_range(db: Session, project_id: int, start: str | None,
                  end: str | None, scope: str | None = None) -> tuple[str, str, str]:
    """解析导出范围，返回 ``(from, to, scope)``。

    * ``all``：全部非小怪战斗（默认）；忽略传入的 from / to。
    * ``range``：显式日期区间，缺省端点回退到战斗边界。
    * ``calendar``：前端排班日历选中的范围，必须同时给 from / to。

    不传 ``scope`` 时保持 0.1.7 的兼容行为：带 from / to 视为 ``range``，
    否则视为 ``all``。
    """
    default_start, default_end = project_date_bounds(db, project_id)
    if scope is None:
        scope = "range" if (start or end) else "all"
    if scope not in SCOPES:
        raise ReportRangeError("scope 只能是 all / range / calendar")
    if scope == "all":
        return default_start, default_end, "all"
    if scope == "calendar":
        if not start or not end:
            raise ReportRangeError("scope=calendar 需要 from 与 to")
        start_iso = _validate_date(start)
        end_iso = _validate_date(end)
    else:
        start_iso = _validate_date(start) if start else default_start
        end_iso = _validate_date(end) if end else default_end
    if start_iso > end_iso:
        raise ReportRangeError("from 不能晚于 to")
    return start_iso, end_iso, scope


def _validate_date(value: str) -> str:
    try:
        return parse_date(value).strftime("%Y-%m-%d")
    except (TypeError, ValueError) as exc:
        raise ReportRangeError("日期需要 YYYY-MM-DD 格式") from exc


# ---------------------------------------------------------------- 考勤


def _attendance_block(db: Session, project_id: int, start_iso: str, end_iso: str,
                      lo: int, hi: int) -> tuple[list[dict], float, dict[int, list[int]], dict]:
    """返回 (按天汇总的考勤, 出勤率, {character_id: [应到次数, 实到次数]}, 天数统计)。

    0.1.9：只有「有实际场次」或「有人工调整」的班次才计入考勤。未来计划 /
    无记录日期不进入分母；``attendance_rate = sum(actual) / sum(expected)``
    只统计这些已记录的上班班次。
    """
    occurrences = list(db.scalars(
        select(ScheduleOccurrence)
        .where(
            ScheduleOccurrence.project_id == project_id,
            ScheduleOccurrence.occ_date >= start_iso,
            ScheduleOccurrence.occ_date <= end_iso,
        )
        .order_by(ScheduleOccurrence.start_at, ScheduleOccurrence.id)
    ))
    if not occurrences:
        return [], 0.0, {}, {"recorded_days": 0, "no_record_days": 0}

    views = att.occurrence_views(db, project_id, occurrences)
    pairs = list(zip(occurrences, views))
    # 已记录 = 有人工调整记录（含 0.1.5 之前只写 attendance 的手工请假），
    # 或匹配到了实际场次。
    recorded_pairs = [
        (occ, view) for occ, view in pairs
        if view.get("recorded") or view.get("has_actual")
        or int(view.get("leave") or 0) > 0
    ]
    by_date: dict[str, list[dict]] = defaultdict(list)
    for _occ, view in recorded_pairs:
        by_date[view["occ_date"]].append(view)

    # 导出考勤子行需要的请假 / 缺席名单。只查本地 OccurrenceAttendance，
    # 不改变上面的出勤率口径。
    day_people: dict[str, dict[str, list[str]]] = defaultdict(
        lambda: {"leave": [], "absent": []})
    day_by_occ = {int(occ.id): view["occ_date"] for occ, view in recorded_pairs}
    if day_by_occ:
        name_rows = db.execute(
            select(OccurrenceAttendance.occurrence_id,
                   OccurrenceAttendance.character_id,
                   OccurrenceAttendance.status)
            .where(
                OccurrenceAttendance.occurrence_id.in_(list(day_by_occ)),
                OccurrenceAttendance.status.in_((att.LEAVE, att.ABSENT)),
            )
        ).all()
        character_ids = {int(cid) for _oid, cid, _status in name_rows if cid is not None}
        names = {}
        if character_ids:
            names = {
                int(cid): (name, server)
                for cid, name, server in db.execute(
                    select(Character.id, Character.name, Character.server)
                    .where(Character.id.in_(character_ids))
                ).all()
            }
        for occurrence_id, character_id, status in name_rows:
            day = day_by_occ.get(int(occurrence_id))
            if not day or character_id is None:
                continue
            person = names.get(int(character_id))
            if not person:
                continue
            label = f"{person[0]}@{person[1]}" if person[1] else str(person[0])
            bucket = day_people[day]["leave" if status == att.LEAVE else "absent"]
            if label not in bucket:
                bucket.append(label)

    attendance: list[dict] = []
    for day in sorted(by_date):
        rows = by_date[day]
        primary = min(rows, key=lambda item: item["priority"])
        attendance.append({
            "date": day,
            "state": primary["state"],
            "state_label": primary["state_label"],
            "expected": sum(int(row["expected"]) for row in rows),
            "actual": sum(int(row["actual"]) for row in rows),
            "leave": sum(int(row["leave"]) for row in rows),
            "absent": sum(int(row["absent"]) for row in rows),
            "sub": sum(int(row.get("sub") or 0) for row in rows),
            "occurrences": len(rows),
            "leave_people": sorted(day_people[day]["leave"]),
            "absent_people": sorted(day_people[day]["absent"]),
        })

    # 只统计「上班类（raid）」且未取消的已记录班次；加练不计入出勤率。
    eligible = [
        (occ, view) for occ, view in recorded_pairs
        if occ.kind != "canceled" and view.get("plan_kind") == "raid"
    ]
    expected_total = sum(int(view["expected"]) for _occ, view in eligible if view["expected"] > 0)
    actual_total = sum(int(view["actual"]) for _occ, view in eligible)
    rate = round(min(100.0, actual_total * 100.0 / expected_total), 1) if expected_total else 0.0

    per_character = _per_character_attendance(db, project_id, eligible, lo, hi)

    # no_record_days 只数「过期且完全没有任何记录」的日期；未来计划（scheduled /
    # confirmed）不算 no_record，但也同样不进入分母。
    all_by_date: dict[str, list[dict]] = defaultdict(list)
    for _occ, view in pairs:
        all_by_date[view["occ_date"]].append(view)
    no_record_days = sum(
        1 for day, rows in all_by_date.items()
        if day not in by_date and all(row.get("state") == att.NO_RECORD for row in rows)
    )
    days = {"recorded_days": len(by_date), "no_record_days": no_record_days}
    return attendance, rate, per_character, days


def _per_character_attendance(db: Session, project_id: int,
                              eligible: list[tuple[ScheduleOccurrence, dict]],
                              lo: int, hi: int) -> dict[int, list[int]]:
    """每个角色的应到 / 实到次数。

    有人工「调整」记录的班次以记录为准；没有记录的班次沿用 0.1.6 默认口径：
    应到 = 当前核心名册，实到 = 匹配场次里的去重角色。
    """
    if not eligible:
        return {}
    totals: dict[int, list[int]] = defaultdict(lambda: [0, 0])
    occurrence_ids = [occ.id for occ, _view in eligible]

    recorded: dict[int, list[tuple[int, str, int]]] = defaultdict(list)
    for occurrence_id, character_id, status, is_expected in db.execute(
        select(OccurrenceAttendance.occurrence_id, OccurrenceAttendance.character_id,
               OccurrenceAttendance.status, OccurrenceAttendance.is_expected)
        .where(OccurrenceAttendance.occurrence_id.in_(occurrence_ids))
    ).all():
        recorded[int(occurrence_id)].append((int(character_id), str(status), int(is_expected)))
    recorded_ids = set(recorded)

    # 0.2.0-beta4-B1：实到以日志场次为准（含已有人工调整的班次）；手工 present
    # 仅作补充。这样四态里 status=expected 的人只要日志出现就算实到。
    by_id, by_slot = att.grace_maps(db, project_id)
    near_occurrences = list(db.scalars(
        select(ScheduleOccurrence).where(
            ScheduleOccurrence.project_id == project_id,
            ScheduleOccurrence.start_at <= hi + DAY_MS,
            ScheduleOccurrence.end_at >= lo - DAY_MS,
        )
    ))
    near_sessions = list(db.scalars(
        select(RaidSession).where(
            RaidSession.project_id == project_id,
            RaidSession.start_at <= hi + DAY_MS,
            RaidSession.end_at >= lo - DAY_MS,
        )
    ))
    matches = att.match_sessions(near_occurrences, near_sessions, by_id, by_slot)
    actual_map = att.participants_by_occurrence(db, matches)
    # 身份 → 角色：报表的每人出勤率仍以角色为一行（身份只影响应到 / 实到计数）。
    directory = IdentityDirectory(db, project_id)
    actual_characters = {
        occurrence_id: {directory.get(identity_id).character_id
                        for identity_id in identity_ids
                        if directory.get(identity_id) is not None}
        for occurrence_id, identity_ids in actual_map.items()
    }

    for occ, _view in eligible:
        if occ.id in recorded_ids:
            rows = recorded.get(occ.id, [])
            expected_ids = {cid for cid, _status, is_expected in rows if is_expected}
            present_ids = {cid for cid, status, _is_expected in rows
                           if status in att.LEGACY_STATUSES}
            present_ids |= actual_characters.get(occ.id, set())
        else:
            # 0.2.0：应到 = 该班次日期当天在队队员
            expected_ids = effective_member_ids(db, project_id, occ.occ_date)
            present_ids = actual_characters.get(occ.id, set())
        for character_id in expected_ids:
            totals[character_id][0] += 1
            if character_id in present_ids:
                totals[character_id][1] += 1
    return dict(totals)


# ---------------------------------------------------------------- 名册


def _roster_block(db: Session, project_id: int,
                  per_character: dict[int, list[int]]) -> list[dict]:
    rows = db.execute(
        select(RosterAssignment, Character)
        .join(Character, Character.id == RosterAssignment.character_id)
        .where(RosterAssignment.project_id == project_id)
        .order_by(Character.name, RosterAssignment.id)
    ).all()
    jobs_map = roster_jobs(db, project_id)
    today = local_date(now_ms())
    roster: list[dict] = []
    for member, character in rows:
        jobs = list(jobs_map.get(character.id, []))
        fallback = canonical_job(member.job or character.job)
        if not jobs and fallback:
            jobs = [fallback]
        counters = per_character.get(character.id, [0, 0])
        expected, attended = counters[0], counters[1]
        rate = round(min(100.0, attended * 100.0 / expected), 1) if expected else 0.0
        starts_on = member.starts_on
        ends_on = member.ends_on
        roster.append({
            # 0.5.0：一行 = 一条 assignment；前端名册表 / 时间线按这些字段分组。
            "id": int(member.id),
            "assignment_id": int(member.id),
            "identity_id": int(member.id),
            "character_id": character.id,
            "name": character.name,
            "server": character.server,
            "job": member.job or character.job or (jobs[0] if jobs else None),
            "jobs": jobs,
            "job_labels": [job_display(job)["label"] for job in jobs],
            "role": job_role(member.job or character.job),
            # 0.2.0：名册里每个人都是队员。
            "position": member.position,
            "position_inferred": False,
            "is_member": True,
            "in_team": bool(starts_on and starts_on <= today
                            and (ends_on is None or ends_on >= today)),
            "kind": (member.kind or "regular"),
            "starts_on": starts_on,
            "ends_on": ends_on,
            "joined_on": starts_on,
            "left_on": exclusive_end(ends_on),
            "attendance_rate": rate,
        })
    return roster


def build_attendance_summary(db: Session, project: Project) -> dict:
    """看板底部「考勤名单」：按角色汇总应到/实到/请假/缺席及日期。

    只统计已经发生的班次；未来计划不进分母。请假/缺席日期来自人工确认行，
    实到仍以日志匹配为准（与考勤弹窗同口径）。
    """
    now = now_ms()
    occurrences = list(db.scalars(
        select(ScheduleOccurrence)
        .where(ScheduleOccurrence.project_id == project.id,
               ScheduleOccurrence.start_at <= now)
        .order_by(ScheduleOccurrence.start_at, ScheduleOccurrence.id)
    ))
    if not occurrences:
        return {"characters": [], "occurrences": 0}
    entries = att.occurrence_views(db, project.id, occurrences, now=now)
    by_id = {int(entry["id"]): (occ, entry) for occ, entry in zip(occurrences, entries)}
    eligible = [(occ, entry) for occ, entry in zip(occurrences, entries)
                if entry.get("state") != "canceled"]
    if not eligible:
        return {"characters": [], "occurrences": 0}
    lo = min(occ.start_at for occ, _entry in eligible)
    hi = max(occ.end_at for occ, _entry in eligible)
    per_character = _per_character_attendance(db, project.id, eligible, lo, hi)
    roster = _roster_block(db, project.id, per_character)

    dates: dict[int, dict[str, list[str]]] = defaultdict(lambda: {"leave": [], "absent": []})
    for occurrence_id, character_id, status, is_expected in db.execute(
        select(OccurrenceAttendance.occurrence_id, OccurrenceAttendance.character_id,
               OccurrenceAttendance.status, OccurrenceAttendance.is_expected)
        .where(OccurrenceAttendance.occurrence_id.in_([occ.id for occ, _e in eligible]))
    ).all():
        if not is_expected or status not in {"leave", "absent"}:
            continue
        pair = by_id.get(int(occurrence_id))
        if not pair:
            continue
        day = str(pair[0].occ_date)
        bucket = dates[int(character_id)][str(status)]
        if day not in bucket:
            bucket.append(day)

    for row in roster:
        cid = int(row["character_id"])
        totals = per_character.get(cid, [0, 0])
        row["expected"] = int(totals[0])
        row["actual"] = int(totals[1])
        row["leave_dates"] = sorted(dates[cid]["leave"])
        row["absent_dates"] = sorted(dates[cid]["absent"])
        row["leave"] = len(row["leave_dates"])
        row["absent"] = len(row["absent_dates"])
    # 同一角色可能有多条 assignment（副职）；考勤名单按角色只保留一行。
    unique: dict[int, dict] = {}
    for row in roster:
        unique.setdefault(int(row["character_id"]), row)
    return {"characters": list(unique.values()), "occurrences": len(eligible)}



def _participant_sort_key(item: dict) -> tuple[int, int, int, str]:
    return (1 if item["is_guest"] else 0, 0 if item.get("is_member") else 1,
            ROLE_ORDER.get(item.get("role") or "", 3), item["name"])


def _sessions_block(db: Session, project_id: int, fights: list[Fight],
                    sessions: list[RaidSession], member_count: int,
                    roster_map: dict[int, tuple[bool, str | None]],
                    lo: int, hi: int) -> list[dict]:
    by_session: dict[int, list[Fight]] = defaultdict(list)
    for fight in fights:
        if fight.session_id is not None:
            by_session[int(fight.session_id)].append(fight)

    all_fight_ids = [fight.id for fight in fights if fight.session_id is not None]
    participants: dict[int, list[dict]] = defaultdict(list)
    participant_counts: dict[int, int] = defaultdict(int)
    session_present: dict[int, set[int]] = defaultdict(set)
    identity_buckets = session_identity_participants(db, list(by_session))
    fight_session = {fight.id: int(fight.session_id) for fight in fights
                     if fight.session_id is not None}
    if all_fight_ids:
        rows = db.execute(
            select(FightParticipant.fight_id, FightParticipant.character_id,
                   FightParticipant.actor_id, FightParticipant.name_snapshot,
                   FightParticipant.job, FightParticipant.role, FightParticipant.is_guest)
            .where(FightParticipant.fight_id.in_(all_fight_ids))
            .order_by(FightParticipant.id)
        ).all()
        per_fight_count: dict[int, int] = defaultdict(int)
        buckets: dict[int, dict[str, dict]] = defaultdict(dict)
        for fight_id, character_id, actor_id, name, job, role, is_guest in rows:
            session_id = fight_session.get(int(fight_id))
            if session_id is None:
                continue
            per_fight_count[int(fight_id)] += 1
            identity_bucket = identity_buckets.get(session_id)
            identity_id = (identity_bucket.identity_by_actor.get(int(actor_id))
                           if identity_bucket is not None else None)
            position = None
            if identity_bucket is not None:
                position = (identity_bucket.position_by_actor.get(int(actor_id))
                            or identity_bucket.position_by_identity.get(identity_id))
            if identity_id is not None:
                session_present[session_id].add(identity_id)
                key = f"i:{identity_id}"
            elif character_id is not None:
                key = f"c:{character_id}"
            else:
                key = f"a:{actor_id}"
            bucket = buckets[session_id]
            item = bucket.get(key)
            if item is None:
                item = {
                    "character_id": character_id, "identity_id": identity_id,
                    "name": name or "未知", "job": job, "role": role,
                    "is_guest": bool(is_guest), "position": position,
                }
                bucket[key] = item
            else:
                if name:
                    item["name"] = name
                if character_id is not None:
                    item["character_id"] = character_id
                if job:
                    item["job"] = job
                if role:
                    item["role"] = role
                if position:
                    item["position"] = position
                item["is_guest"] = item["is_guest"] or bool(is_guest)
        for session_id, bucket in buckets.items():
            out: list[dict] = []
            for item in bucket.values():
                character_id = item["character_id"]
                roster_item = roster_map.get(character_id) if character_id is not None else None
                display = job_display(item["job"])
                out.append({
                    "name": item["name"] or "未知",
                    "job_label": display["label"],
                    "role": item["role"] or display["role"]
                    or (roster_item[1] if roster_item else None)
                    or job_role(item["job"]),
                    "is_member": item["identity_id"] is not None
                    or roster_item is not None,
                    "is_guest": bool(item["is_guest"])
                    or (character_id is not None and item["identity_id"] is None
                        and roster_item is None),
                })
            out.sort(key=_participant_sort_key)
            participants[session_id] = out
        for fight_id, count in per_fight_count.items():
            session_id = fight_session[int(fight_id)]
            participant_counts[session_id] = max(participant_counts[session_id], count)

    out_sessions: list[dict] = []
    for session in sessions:
        group = by_session.get(session.id, [])
        progress = best_progress(group) if group else {}
        count = participant_counts.get(session.id, 0)
        # 0.2.0：场次覆盖按 8 个位置判定（与 /sessions 接口同一口径）
        from .coverage import session_coverage

        cover_info = session_coverage(
            db, project_id, session.id, local_date(int(session.start_at)),
            session_present.get(session.id, set()))
        if cover_info["present"] <= 0:
            cover = "none"
        elif cover_info["full"]:
            cover = "full"
        else:
            cover = "short"
        out_sessions.append({
            "id": session.id,
            "start_at": session.start_at,
            "end_at": session.end_at,
            "kind": session.kind,
            "fights": len(group),
            "kills": sum(1 for fight in group if fight.is_kill),
            "cover": cover,
            "member_count": member_count,
            "participant_count": count,
            "best_total_progress": progress.get("best_total_progress"),
            "furthest_phase": progress.get("furthest_phase"),
            "boss_remaining": progress.get("boss_remaining"),
            "participants": participants.get(session.id, []),
        })
    return out_sessions


# ---------------------------------------------------------------- 阶段


def _phase_rows(fights: list[Fight]) -> list[dict]:
    """按区间内战斗重算 canonical 阶段表。

    0.1.9 起只使用 ``phase_layout`` 的 canonical 边界（过滤 FFLogs
    intermission，旧报告按 transition 兜底并受 ``last_phase`` 限制），不会
    再用原始 ``last_phase`` 扩出 P5–P7 之类的假阶段。阶段显示名取区间内出现
    最多的 canonical 标签（例如 ``P1: Living Liquid``），无元数据时回退 ``P{n}``。
    """
    if not fights:
        return []
    layouts: dict[int, dict] = {}
    label_votes: dict[int, Counter] = {}
    name_votes: dict[int, Counter] = {}
    max_phase = 0
    for fight in fights:
        layout = phase_layout(fight)
        layouts[fight.id] = layout
        max_phase = max(max_phase, len(layout["bounds"]))
        for item in phase_display_labels(layout["entries"]):
            index = int(item["phase"])
            label_votes.setdefault(index, Counter())[item["phase_label"]] += 1
            if item["phase_name"]:
                name_votes.setdefault(index, Counter())[item["phase_name"]] += 1

    def _majority(votes: dict[int, Counter], index: int) -> str | None:
        bucket = votes.get(index)
        return bucket.most_common(1)[0][0] if bucket else None

    rows: list[dict] = []
    for phase in range(1, max_phase + 1):
        reached = completed = 0
        wipes: list[float] = []
        staying: list[Fight] = []
        for fight in fights:
            bounds = layouts[fight.id]["bounds"]
            if phase > len(bounds):
                continue
            reached += 1
            has_next = phase < len(bounds)
            is_last = phase == len(bounds)
            if has_next or (is_last and fight.is_kill):
                completed += 1
            if is_last:
                staying.append(fight)
                if not fight.is_kill:
                    start = bounds[phase - 1][0]
                    wipes.append(max(0.0, (fight.dur_ms - start) / 1000.0))
        best_total = [total_progress(fight) for fight in staying]
        best_total = [value for value in best_total if value is not None]
        boss_values = [_float_or_none(fight.boss_pct) for fight in staying]
        boss_values = [value for value in boss_values if value is not None]
        rows.append({
            "phase": phase,
            "phase_label": _majority(label_votes, phase) or f"P{phase}",
            "phase_name": _majority(name_votes, phase),
            "reached": reached,
            "completed": completed,
            "completion_rate": round(completed * 100.0 / reached, 1) if reached else 0.0,
            "median_wipe_seconds": round_to_15(statistics.median(wipes)) if wipes else None,
            "best_total_progress": max(best_total) if best_total else None,
            "boss_remaining": round(min(boss_values), 2) if boss_values else None,
            "completed_flag": completed > 0,
        })
    return rows


# ---------------------------------------------------------------- 数据质量


def _quality_block(db: Session, project_id: int, fights: list[Fight]) -> dict:
    missing_progress = sum(
        1 for fight in fights if not fight.is_kill and fight.fight_pct is None
    )

    # 报告是否同步是项目级数据健康度，不按导出区间裁剪；缺进度才按区间。
    unsynced = int(db.scalar(
        select(func.count()).select_from(Report).where(
            Report.project_id == project_id,
            or_(Report.sync_status != "ok", Report.sync_status.is_(None)),
        )
    ) or 0)

    return {
        "fights_missing_progress": missing_progress,
        "unsynced_reports": unsynced,
    }


# ---------------------------------------------------------------- 入口


def _median(values: list[float]) -> float | None:
    numbers = [float(value) for value in values if value is not None]
    return round(statistics.median(numbers), 1) if numbers else None


def _dps_block(db: Session, fights: list[Fight], roster: list[dict]) -> dict:
    """从本地 fight_phase_dps 缓存组装角色 DPS 报告。

    不调用 FFLogs；没有缓存时返回空 players。数据口径与 DPS 页一致：
    n/r/aDPS 来自 players_json，活跃率按该阶段窗口的 activeTime 计算。
    """
    fight_ids = [int(fight.id) for fight in fights]
    if not fight_ids:
        return {"players": []}
    rows = list(db.scalars(
        select(FightPhaseDps)
        .where(FightPhaseDps.fight_id.in_(fight_ids))
        .order_by(FightPhaseDps.fight_id, FightPhaseDps.phase)
    ))
    if not rows:
        return {"players": []}

    fight_map = {int(fight.id): fight for fight in fights}
    roster_by_name = {str(row.get("name") or ""): row for row in roster}
    roster_ids = {int(row["character_id"]) for row in roster
                  if row.get("character_id") is not None}
    roster_names = set(roster_by_name)
    roster_pairs = {(str(row.get("name") or ""), str(row.get("server") or ""))
                    for row in roster}
    players: dict[str, dict] = {}

    for row in rows:
        fight = fight_map.get(int(row.fight_id))
        if fight is None:
            continue
        try:
            cached_players = json.loads(row.players_json or "[]")
        except (TypeError, ValueError):
            cached_players = []
        if not isinstance(cached_players, list):
            cached_players = []
        try:
            casts_by_actor = json.loads(row.casts_json or "{}")
        except (TypeError, ValueError):
            casts_by_actor = {}
        if not isinstance(casts_by_actor, dict):
            casts_by_actor = {}

        for item in cached_players:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            server = str(item.get("server") or "").strip()
            cid = item.get("character_id")
            if roster_ids:
                if cid is not None and int(cid) in roster_ids:
                    pass
                elif (name, server) in roster_pairs:
                    pass
                elif not server and name in roster_names:
                    pass
                else:
                    continue
            key = f"c:{cid}" if cid is not None else f"n:{name}|{server}"
            entry = players.setdefault(key, {
                "key": key,
                "name": name,
                "server": str(item.get("server") or ""),
                "job": str(item.get("job") or ""),
                "phase_values": defaultdict(lambda: {"n": [], "r": [], "a": [], "active": []}),
                "cast_values": defaultdict(lambda: defaultdict(lambda: {"casts": [], "shares": []})),
                "trend": [],
            })
            if not entry["server"]:
                entry["server"] = str(item.get("server") or "")
            if not entry["job"]:
                entry["job"] = str(item.get("job") or "")
            roster_row = roster_by_name.get(name)
            if roster_row:
                entry["server"] = entry["server"] or str(roster_row.get("server") or "")
                if not entry["job"]:
                    labels = roster_row.get("job_labels") or []
                    entry["job"] = str(labels[0]) if labels else entry["job"]

            normalize_cached_player(item, row.window_ms, row.downtime_ms)
            phase_bucket = entry["phase_values"][int(row.phase)]
            n_value = item.get("n")
            r_value = item.get("r")
            a_value = item.get("a")
            if n_value is not None:
                phase_bucket["n"].append(float(n_value))
            if r_value is not None:
                phase_bucket["r"].append(float(r_value))
            if a_value is not None:
                phase_bucket["a"].append(float(a_value))
            active_ms = item.get("active_ms")
            active_pct = None
            effective_ms = max(1, int(row.window_ms or 0) - int(row.downtime_ms or 0))
            if active_ms is not None and effective_ms:
                active_pct = max(0.0, min(
                    100.0, float(active_ms) * 100.0 / effective_ms))
                phase_bucket["active"].append(active_pct)

            actor_casts = casts_by_actor.get(str(item.get("actor_id")))
            if not isinstance(actor_casts, list):
                actor_casts = []
            total_casts = sum(max(0, int(cast.get("casts") or 0))
                              for cast in actor_casts if isinstance(cast, dict))
            for cast in actor_casts:
                if not isinstance(cast, dict):
                    continue
                action_id = cast.get("id")
                cast_name = str(cast.get("name") or "").strip()
                count = max(0, int(cast.get("casts") or 0))
                if not count or (not cast_name and action_id is None):
                    continue
                skill = entry["cast_values"][int(row.phase)].setdefault(
                    str(action_id if action_id is not None else cast_name), {
                        "name": cast_name or f"#{action_id}",
                        "action_id": action_id,
                        "casts": [],
                        "shares": [],
                    })
                if not skill["name"] and cast_name:
                    skill["name"] = cast_name
                skill["casts"].append(float(count))
                if total_casts:
                    skill["shares"].append(count * 100.0 / total_casts)

            entry["trend"].append({
                "fight_id": int(fight.id),
                "start_at": int(fight.start_at),
                "phase": int(row.phase),
                "ndps": round(float(n_value), 1) if n_value is not None else None,
                "rdps": round(float(r_value), 1) if r_value is not None else None,
                "adps": round(float(a_value), 1) if a_value is not None else None,
                "active_pct": round(active_pct, 1) if active_pct is not None else None,
            })

    out_players = []
    for entry in players.values():
        phases = []
        for phase, values in sorted(entry["phase_values"].items()):
            if not values["n"] and not values["r"] and not values["a"]:
                continue
            phases.append({
                "phase": phase,
                "phase_label": f"P{phase}",
                "samples": len(values["n"]),
                "ndps": _median(values["n"]),
                "max_ndps": round(max(values["n"]), 1) if values["n"] else None,
                "rdps": _median(values["r"]),
                "max_rdps": round(max(values["r"]), 1) if values["r"] else None,
                "adps": _median(values["a"]),
                "max_adps": round(max(values["a"]), 1) if values["a"] else None,
                "active_pct": _median(values["active"]),
                "max_active_pct": (round(max(values["active"]), 1)
                                   if values["active"] else None),
            })
        if not phases:
            continue
        casts = []
        for phase, skills in sorted(entry["cast_values"].items()):
            for skill in skills.values():
                casts.append({
                    "phase": phase,
                    "name": skill["name"],
                    "action_id": skill["action_id"],
                    "median_casts": _median(skill["casts"]),
                    "median_share": _median(skill["shares"]),
                })
        casts.sort(key=lambda item: (item["phase"], -(item["median_casts"] or 0),
                                     -(item["median_share"] or 0)))
        trend = sorted(entry["trend"], key=lambda item: (item["start_at"], item["phase"]))
        out_players.append({
            "key": entry["key"],
            "name": entry["name"],
            "server": entry["server"],
            "job": entry["job"],
            "phases": phases,
            "casts": casts,
            "trend": trend,
        })
    out_players.sort(key=lambda item: (-(item["phases"][-1]["ndps"] or 0), item["name"]))
    return {"players": out_players}


def build_report_data(db: Session, project: Project, start: str | None = None,
                      end: str | None = None, phases: str = "all",
                      scope: str | None = None) -> dict:
    """组装 ``GET /projects/{id}/report-data`` 的完整响应。

    ``scope`` 支持 ``all`` / ``range`` / ``calendar``；缺省时保留 0.1.7 兼容：
    带 from / to 视为 ``range``，否则为 ``all``（只覆盖实际战斗日期）。
    ``phases`` 只接受 ``all`` / ``current``；``current`` 时 phase 表只保留
    区间内最远阶段的一行。
    """
    if phases not in ("all", "current"):
        raise ReportRangeError("phases 只能是 all / current")
    start_iso, end_iso, scope = resolve_range(db, project.id, start, end, scope)
    lo = combine(start_iso, 0)
    hi = combine(end_iso, 1440) - 1

    fights = list(db.scalars(
        select(Fight).where(
            Fight.project_id == project.id,
            Fight.is_trash == 0,
            Fight.start_at >= lo,
            Fight.start_at <= hi,
        ).order_by(Fight.start_at, Fight.id)
    ))

    fight_session_ids = {int(fight.session_id) for fight in fights
                         if fight.session_id is not None}
    session_conds = [RaidSession.project_id == project.id]
    if fight_session_ids:
        session_conds.append(
            (RaidSession.id.in_(fight_session_ids))
            | ((RaidSession.start_at >= lo) & (RaidSession.start_at <= hi))
        )
    else:
        session_conds.append(RaidSession.start_at.between(lo, hi))
    sessions = list(db.scalars(
        select(RaidSession).where(*session_conds)
        .order_by(RaidSession.start_at, RaidSession.id)
    ))

    roster_rows = db.execute(
        select(RosterAssignment.character_id, RosterAssignment.job)
        .where(RosterAssignment.project_id == project.id)
    ).all()
    roster_map = {int(cid): (True, job_role(job)) for cid, job in roster_rows}
    members = len(effective_identity_ids(db, project.id))

    attendance, attendance_rate, per_character, attendance_days = _attendance_block(
        db, project.id, start_iso, end_iso, lo, hi)
    roster = _roster_block(db, project.id, per_character)
    session_items = _sessions_block(
        db, project.id, fights, sessions, members, roster_map, lo, hi)
    phase_items = _phase_rows(fights)
    quality = _quality_block(db, project.id, fights)
    dps = _dps_block(db, fights, roster)
    # 名册页名单与项目页同口径：分配记录是权威数据（时间轴已从报告移除）。
    assignments = list_assignments(db, project.id)
    fight_items = [{
        "id": fight.id,
        "start_at": int(fight.start_at),
        "dur_ms": int(fight.dur_ms or 0),
        "is_kill": bool(fight.is_kill),
        "last_phase": int(fight.last_phase) if fight.last_phase else None,
        "phase_label": f"P{int(fight.last_phase)}" if fight.last_phase else None,
        "boss_pct": fight.boss_pct,
        "fight_pct": fight.fight_pct,
    } for fight in fights]

    progress = best_progress(fights)
    furthest_phase = progress["furthest_phase"]
    boss_remaining = progress["boss_remaining"]
    if phase_items:
        # 阶段表使用 canonical P1..Pn；summary 的最远阶段 / boss 剩余与之一致，
        # 避免旧 last_phase 让摘要出现表里没有的阶段号。
        table_furthest = max(int(row["phase"]) for row in phase_items)
        furthest_phase = table_furthest
        boss_remaining = next(
            (row["boss_remaining"] for row in phase_items
             if int(row["phase"]) == table_furthest), None)
    if phases == "current":
        phase_items = [row for row in phase_items
                       if int(row["phase"]) == int(furthest_phase)] if furthest_phase else []

    kills = [fight for fight in fights if fight.is_kill]
    summary = {
        "days": len({local_date(int(fight.start_at)) for fight in fights}),
        "pulls": len(fights),
        "kills": len(kills),
        "first_kill_at": min((int(fight.start_at) for fight in kills), default=None),
        "best_total_progress": progress["best_total_progress"],
        "furthest_phase": furthest_phase,
        "boss_remaining": boss_remaining,
        "attendance_rate": attendance_rate,
        "recorded_days": attendance_days["recorded_days"],
        "no_record_days": attendance_days["no_record_days"],
    }

    return {
        "project": {
            "id": project.id,
            "name": project.name,
            "note": project.note,
            "zone": get_zone(db, project.id) or None,
            "day_one": att.project_day_one(db, project.id),
        },
        "range": {"from": start_iso, "to": end_iso, "scope": scope},
        "summary": summary,
        "roster": roster,
        "assignments": assignments,
        "attendance": attendance,
        "phases": phase_items,
        "fights": fight_items,
        "sessions": session_items,
        **({"dps": dps} if dps.get("players") else {}),
        "quality": quality,
        "generated_at": now_ms(),
    }
