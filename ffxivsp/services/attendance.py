"""出勤调整（应到/实到/请假/缺席）与排班日历状态判定。

0.2.0-beta4-B2-B 口径（身份级出勤 + 八位置覆盖）：

* 应到 E = **班次日期当天在队的名册身份**（``roster_identity`` 的 tenure 区间，
  见 services/tenure.py）；同一角色可以有多条身份，互不去重合并。
* 实到 A = 匹配场次里的 ``fight_participant`` 先映射到身份（当天在队 + 职业匹配，
  见 services/fight_identity.py）；路人 / 外援不计入覆盖。
* 覆盖按 8 个位置（MT/ST/H1/H2/D1–D4）判定：每个位置至少 1 名在场身份
  → ``full``（全员）；缺任意位置 → ``short``（缺员）+ 缺失位置列表。
  身份位置优先，逐场 / 单场覆盖优先于名册位置。
* 请假 L / 缺席 B = 显式调整里勾选的身份（必须在应到里）。
* 过期、没有任何实际场次、也没有显式请假/缺席/取消 → ``no_record``
  （完整标签「未出勤 / 无记录」，日历缩写「未出」，灰色；不再是红色缺勤）。
* 只有显式调整出缺席（写了 absent 行）才 ``no_show`` 缺勤。
* Day1 之前的班次一律 ``before_start``（中性）。

已删除的状态：``partial_sub``（部分替补）、``surprise_short``（意外缺员）、
``over``（超编）、以及「替补」这一独立状态——多出来的人不再产生新状态。

0.2.0-beta4-B1 四态：显式传 ``rest`` 时启用 ``expected/leave/absent/rest``；
``present`` / ``substitute`` 只保留历史行读取兼容。实到以匹配场次为准，
``rest`` 的身份从应到与满编检查中移除，多出来的实到身份计入 ``extra``。

0.2.0-beta4-B2-B：``occurrence_attendance`` 按名册安排（assignment）记录身份；
调整入参接受 assignment id / ``"identity:N"``，旧角色 id / ``"character:N"``
回落到主身份；``expected`` 等出参的兼容字段仍是角色 id，``*_assignments`` /
``AttendanceOut.identity_id`` 给 assignment 级客户端。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..core.config import settings
from ..core.timeutil import combine, local_date, to_local
from ..models import (
    Attendance, Character, Fight, FightParticipant, OccurrenceAttendance,
    OccurrenceMeta, RaidSession, RosterAssignment, ScheduleOccurrence, now_ms,
)
from .assignments import (
    assignment_expected_ids_map, assignment_positions_map, project_has_assignments,
)
from .coverage import coverage_counts
from .fight_identity import (
    fight_position_overrides, session_identity_participants,
    session_position_overrides,
)
from .members import (
    MemberError, assignment_character_map, canonical_member_job,
    members_by_character, primary_assignment_map, resolve_assignment,
)
from .jobs import canonical_job, job_role
from .labels import (
    attendance_status_label, cover_label, identity_label, kind_label,
    occurrence_status_label,
)
from .lifecycle import get_ended_on, hidden_occurrence_ids
from .positions import POSITION_ORDER, default_position_for_job
from .tenure import (
    effective_identity_ids, effective_identity_ids_map, effective_identity_positions,
)

# 满编人数：8 人副本 = 8 个位置。
FULL_SIZE = len(POSITION_ORDER)

PRESENT = "present"
LEAVE = "leave"
ABSENT = "absent"
# 0.2.0-beta4-B1 四态：应到 / 请假 / 缺席 / 休息。
# ``present`` / ``substitute`` 仅保留历史行读取兼容（实际出勤改由日志场次判定）。
EXPECTED = "expected"
REST = "rest"
SUBSTITUTE = "substitute"   # 仅保留历史行的读取兼容（多出来的人现在记 present）
BEFORE_START = "before_start"
NO_RECORD = "no_record"
LEGACY_STATUSES = (PRESENT, SUBSTITUTE)
FOUR_STATE_STATUSES = (EXPECTED, LEAVE, ABSENT, REST)

# 日历状态：数字越小优先级越高（高→低）。0.2.0 只保留这些。
STATE_PRIORITY: dict[str, int] = {
    "before_start": 0,      # Day1 之前（中性，不算缺勤）
    "canceled": 1,          # 取消
    "rescheduled": 2,       # 调班
    "all_leave": 3,         # 全员请假
    "no_show": 4,           # 缺勤（仅显式调整）
    "full": 5,              # 全员（8 位置全到）
    "short": 6,             # 缺员（有位置没人）
    "practice_done": 7,     # 计划加练完成
    "extra_actual": 8,      # 临时加练
    "practice_missed": 9,   # 计划加练未进行
    "practice_planned": 10, # 计划加练（未到时间）
    "confirmed": 11,        # 已确认
    "no_record": 12,        # 未出勤 / 无记录（灰色）
    "scheduled": 13,        # 计划
}

STATE_LABEL: dict[str, str] = {
    "before_start": "未开始",
    "canceled": "取消",
    "rescheduled": "调班",
    "all_leave": "全员请假",
    "no_show": "缺勤",
    "full": "全员",
    "short": "缺员",
    "practice_done": "计划加练完成",
    "extra_actual": "临时加练",
    "practice_missed": "计划加练未进行",
    "practice_planned": "计划加练",
    "confirmed": "已确认",
    "no_record": "未出勤 / 无记录",
    "scheduled": "待开始",
    # 结束态别名：仅用于展示层兼容，不参与 occurrence_state 判定。
    "ended": "已结束",
    "completed": "已结束",
}

# 日历格子只放两个字。
STATE_SHORT: dict[str, str] = {
    "before_start": "未开",
    "canceled": "取消",
    "rescheduled": "调班",
    "all_leave": "请假",
    "no_show": "缺勤",
    "full": "全员",
    "short": "缺员",
    "practice_done": "加练",
    "extra_actual": "临时",
    "practice_missed": "未出",
    "practice_planned": "加练",
    "confirmed": "确认",
    "no_record": "未出",
    "scheduled": "待开",
    "ended": "结束",
    "completed": "结束",
}

# 上班类班次（其余如 extra 视为加练）
RAID_KINDS = ("scheduled", "confirmed", "rescheduled", "canceled")

# 「调整」支持的四种模式
ADJUST_MODES = ("normal", "extra", "cancel", "reschedule")


def state_meta(code: str) -> tuple[str, int]:
    return STATE_LABEL.get(code, code), STATE_PRIORITY.get(code, 99)


def state_short(code: str) -> str:
    return STATE_SHORT.get(code) or STATE_LABEL.get(code, code)[:2]


def plan_kind(raw_kind: str) -> str:
    """班次计划类型：raid=上班，practice=加练。"""
    return "raid" if raw_kind in RAID_KINDS else "practice"


def occurrence_status(raw_kind: str) -> str:
    if raw_kind == "canceled":
        return "canceled"
    if raw_kind == "confirmed":
        return "confirmed"
    if raw_kind == "rescheduled":
        return "rescheduled"
    return "scheduled"


@dataclass
class Counts:
    expected: int = 0
    actual: int = 0
    leave: int = 0
    absent: int = 0
    rest: int = 0
    extra: int = 0
    recorded: bool = False
    explicit_absent: bool = False
    canonical: bool = False
    covered_positions: list[str] = field(default_factory=list)
    missing_positions: list[str] = field(default_factory=list)
    full: bool = False
    present_members: set[int] = field(default_factory=set)
    guests: set[int] = field(default_factory=set)


# ---------------------------------------------------------------- 名册 / 计数

def identity_position_map(db: Session, project_id: int, day: str) -> dict[int, str]:
    """{identity_id: 名册身份位置}（不含单场 / 逐场覆盖）。"""
    return effective_identity_positions(
        db, project_id, as_of=day).get(day, {})


def primary_identity_map(db: Session, project_id: int) -> dict[int, int]:
    """{character_id: 代表 assignment id}（旧函数名，值为 assignment id）。"""
    return primary_assignment_map(db, project_id)


def identity_character_map(db: Session, project_id: int) -> dict[int, int]:
    """{assignment_id: character_id}（旧函数名兼容）。"""
    return assignment_character_map(db, project_id)


def session_participants(db: Session, session_ids: list[int]) -> dict[int, set[int]]:
    """场次 -> 该场所有战斗里出现过的去重**身份** id。"""
    if not session_ids:
        return {}
    return {int(session_id): set(bucket.identities)
            for session_id, bucket in session_identity_participants(
                db, session_ids).items()}


def session_guest_characters(db: Session, session_ids: list[int]) -> dict[int, set[int]]:
    """场次 -> 未匹配到身份、但有角色 id 的参战者（路人 / 名册外）。"""
    if not session_ids:
        return {}
    return {int(session_id): set(bucket.guest_characters)
            for session_id, bucket in session_identity_participants(
                db, session_ids).items()}


def participants_by_occurrence(db: Session, matches: dict[int, int]) -> dict[int, set[int]]:
    """match_sessions 的 {session_id: occurrence_id} -> {occurrence_id: 去重身份 id}。"""
    if not matches:
        return {}
    per_session = session_participants(db, list(matches))
    result: dict[int, set[int]] = {}
    for session_id, occurrence_id in matches.items():
        found = per_session.get(int(session_id))
        if found:
            result.setdefault(int(occurrence_id), set()).update(found)
    return result


def guests_by_occurrence(db: Session, matches: dict[int, int]) -> dict[int, set[int]]:
    """{occurrence_id: 未匹配到身份的路人角色 id}。"""
    if not matches:
        return {}
    per_session = session_guest_characters(db, list(matches))
    result: dict[int, set[int]] = {}
    for session_id, occurrence_id in matches.items():
        found = per_session.get(int(session_id))
        if found:
            result.setdefault(int(occurrence_id), set()).update(found)
    return result


def overrides_by_occurrence(db: Session, matches: dict[int, int]) -> dict[int, dict]:
    """{occurrence_id: {"identity": {iid: pos}, "character": {cid: pos}}}。

    同一班次多场以最后一场（开始时间最晚）为准；身份级覆盖优先于角色级。
    位置应用顺序：逐场身份覆盖 > 单场角色覆盖 > 身份名册位置。
    """
    if not matches:
        return {}
    session_overrides = session_position_overrides(db, list(matches))
    fights = list(db.scalars(
        select(Fight).where(Fight.session_id.in_(list(matches)))
        .order_by(Fight.start_at, Fight.id)))
    fight_overrides = fight_position_overrides(db, [int(fight.id) for fight in fights])
    result: dict[int, dict] = {}
    for fight in fights:
        occurrence_id = matches.get(int(fight.session_id or 0))
        if occurrence_id is None:
            continue
        bucket = result.setdefault(int(occurrence_id),
                                   {"identity": {}, "character": {}})
        bucket["character"].update(session_overrides.get(int(fight.session_id), {}))
        bucket["identity"].update(fight_overrides.get(int(fight.id), {}))
    for session_id, occurrence_id in matches.items():
        if int(occurrence_id) not in result and session_overrides.get(int(session_id)):
            result[int(occurrence_id)] = {
                "identity": {},
                "character": dict(session_overrides.get(int(session_id), {})),
            }
    return result


def _coverage_for(positions: dict[int, str], present_ids: set[int]) -> dict:
    """身份站位 + 在场身份集合 → 覆盖结果。"""
    present_members = {identity_id for identity_id in present_ids
                       if identity_id in positions}
    counts = coverage_counts(positions[identity_id] for identity_id in present_members)
    return {
        "expected": len(positions),
        "present_members": present_members,
        "guests": present_ids - set(positions),
        **counts,
    }


def load_counts(db: Session, project_id: int, occurrence_ids: list[int],
                actual_map: dict[int, set[int]] | None = None,
                overrides: dict[int, dict] | None = None,
                guests_map: dict[int, set[int]] | None = None) -> dict[int, Counts]:
    """按班次读取出勤计数与八位置覆盖（0.2.0-beta4-B2-B：身份口径）。

    两套口径并存，避免旧客户端行为变化：

    * **四态（canonical）**：出现 ``expected`` / ``rest`` 行时启用。应到 = 非休息的
      应到**身份**；实到 = 匹配场次参战者映射到的身份 ∪ 手工实到；休息身份从应到
      与满编检查中移除；缺席只数显式缺席行；多出来的身份计入 ``extra``。
    * **旧口径（legacy）**：没有 ``expected`` / ``rest`` 行时保持 0.2.0 行为——
      应到 = 班次当天在队身份，期望但未实到的人按缺席计，实到只认手工记录。

    同一角色可以有两条身份，因此 ``expected`` / ``actual`` / ``rest`` 都是身份集合，
    互不去重合并。``identity_id`` 为空的老行按主身份解释（迁移 / 兼容）。
    实到永远以匹配场次为准；手工 ``actual`` 只作为补充（四态下两取并集）。
    """
    result = {oid: Counts() for oid in occurrence_ids}
    if not occurrence_ids:
        return result

    date_by_occurrence = {
        int(oid): str(occ_date)
        for oid, occ_date in db.execute(
            select(ScheduleOccurrence.id, ScheduleOccurrence.occ_date)
            .where(ScheduleOccurrence.id.in_(occurrence_ids))
        ).all()
    }
    days = set(date_by_occurrence.values())
    member_rows = list(db.scalars(select(RosterAssignment).where(
        RosterAssignment.project_id == project_id)))
    identity_by_id = {int(row.id): row for row in member_rows}
    identity_by_date = effective_identity_ids_map(db, project_id, days)
    active_positions = effective_identity_positions(db, project_id, dates=days)
    # P0/0.5.0：名册即 assignment；某天的应到 / 站位由覆盖当天的 assignment 决定。
    has_assignments = project_has_assignments(db, project_id)
    assignment_days: dict[str, set[int]] = {}
    assignment_positions: dict[str, dict[int, str]] = {}
    if has_assignments:
        assignment_days = assignment_expected_ids_map(db, project_id, days)
        assignment_positions = assignment_positions_map(db, project_id, days)
    primary_by_character = primary_identity_map(db, project_id)
    all_positions: dict[int, str] = {}
    for identity in member_rows:
        position = identity.position or default_position_for_job(identity.job)
        if position:
            all_positions[int(identity.id)] = position
    overrides = overrides or {}
    guests_map = guests_map or {}

    def positions_on(occurrence_id: int) -> dict[int, str]:
        day = date_by_occurrence.get(int(occurrence_id), "")
        if has_assignments:
            positions = dict(assignment_positions.get(day, {}))
        else:
            positions = dict(active_positions.get(day, {}))
        bucket = overrides.get(int(occurrence_id)) or {}
        identity_override = bucket.get("identity", {}) if isinstance(bucket, dict) else {}
        character_override = bucket.get("character", {}) if isinstance(bucket, dict) else {}
        for identity_id, position in identity_override.items():
            if position:
                positions[int(identity_id)] = position
        for identity_id, position in list(positions.items()):
            identity = identity_by_id.get(identity_id)
            if identity is not None:
                override = character_override.get(int(identity.character_id))
                if override:
                    positions[identity_id] = override
        return positions

    recorded: set[int] = set()
    canonical_by_occurrence: set[int] = set()
    expected_ids: dict[int, set[int]] = {}
    leave_ids: dict[int, set[int]] = {}
    absent_ids: dict[int, set[int]] = {}
    rest_ids: dict[int, set[int]] = {}
    manual_actual: dict[int, set[int]] = {}
    rows = db.execute(
        select(OccurrenceAttendance.occurrence_id, OccurrenceAttendance.character_id,
               OccurrenceAttendance.assignment_id,
               OccurrenceAttendance.is_expected, OccurrenceAttendance.status)
        .where(OccurrenceAttendance.occurrence_id.in_(occurrence_ids))
    ).all()
    for occurrence_id, character_id, assignment_id, is_expected, status in rows:
        occurrence_id = int(occurrence_id)
        identity_key = (int(assignment_id) if assignment_id is not None
                        else primary_by_character.get(int(character_id)))
        if identity_key is None:
            continue
        recorded.add(occurrence_id)
        if status in (EXPECTED, REST):
            canonical_by_occurrence.add(occurrence_id)
        if is_expected:
            expected_ids.setdefault(occurrence_id, set()).add(identity_key)
            if status == LEAVE:
                leave_ids.setdefault(occurrence_id, set()).add(identity_key)
            elif status == ABSENT:
                absent_ids.setdefault(occurrence_id, set()).add(identity_key)
        elif status == REST:
            rest_ids.setdefault(occurrence_id, set()).add(identity_key)
        # 实际出勤（兼容行）：expected/rest 之外仍可能有 present / substitute。
        if status in LEGACY_STATUSES:
            manual_actual.setdefault(occurrence_id, set()).add(identity_key)

    for occurrence_id in recorded:
        result[occurrence_id].recorded = True
        result[occurrence_id].explicit_absent = bool(absent_ids.get(occurrence_id))

    # 旧 attendance 表：只看人工请假；角色先解析为主身份，再确认当天在队。
    manual_leave: dict[int, set[int]] = {}
    legacy_ids = [oid for oid in occurrence_ids if oid not in recorded]
    if legacy_ids:
        for occurrence_id, character_id, status in db.execute(
            select(Attendance.occurrence_id, Attendance.character_id, Attendance.status)
            .where(Attendance.occurrence_id.in_(legacy_ids), Attendance.source == "manual")
        ).all():
            identity_key = primary_by_character.get(int(character_id))
            day = date_by_occurrence.get(int(occurrence_id), "")
            if status == LEAVE and identity_key is not None \
                    and identity_key in identity_by_date.get(day, set()):
                manual_leave.setdefault(int(occurrence_id), set()).add(identity_key)

    for occurrence_id in occurrence_ids:
        occurrence_id = int(occurrence_id)
        item = result[occurrence_id]
        positions = positions_on(occurrence_id)
        day = date_by_occurrence.get(occurrence_id, "")
        day_members = (assignment_days.get(day, set()) if has_assignments
                       else identity_by_date.get(day, set()))
        canonical = occurrence_id in canonical_by_occurrence
        rest = set(rest_ids.get(occurrence_id, set())) if canonical else set()
        exp_ids = set(expected_ids.get(occurrence_id, set()))
        # 直接写库只写了 rest 行时，应到 = 当天应到（assignment 或 tenure）- 休息。
        if canonical and not exp_ids and not leave_ids.get(occurrence_id) \
                and not absent_ids.get(occurrence_id):
            exp_ids = set(day_members) - rest
        item.canonical = canonical
        item.rest = len(rest) if canonical else 0

        if canonical:
            present = set(actual_map.get(occurrence_id, set()) if actual_map else set())
            present |= manual_actual.get(occurrence_id, set())
        elif occurrence_id in recorded:
            present = set(manual_actual.get(occurrence_id, set()))
        else:
            present = set(actual_map.get(occurrence_id, set())) if actual_map else set()
            item.leave = len(manual_leave.get(occurrence_id, set()))

        # 参战身份即使当天不在队（历史身份 / 手工数据）也保留其名册位置。
        for identity_id in present:
            if identity_id not in positions and identity_id in all_positions:
                positions[identity_id] = all_positions[identity_id]

        present_members = {identity_id for identity_id in present
                           if identity_id in positions}
        # 四态：休息的身份不参与应到 / 满编检查；但他们真的上场时仍然覆盖位置。
        coverage_positions = dict(positions)
        if canonical:
            coverage_positions = {identity_id: position
                                  for identity_id, position in positions.items()
                                  if identity_id not in rest}
            for identity_id in present_members:
                if identity_id in positions and identity_id not in coverage_positions:
                    coverage_positions[identity_id] = positions[identity_id]
        cover = coverage_counts(coverage_positions[identity_id]
                                for identity_id in present_members
                                if identity_id in coverage_positions)
        if canonical:
            item.expected = len(exp_ids)
        elif occurrence_id in recorded:
            item.expected = len(positions)
        elif has_assignments:
            # P0：应到 = 覆盖当天的 assignment（所有 kind），不是 tenure。
            exp_ids = set(day_members) - rest
            item.expected = len(exp_ids)
        else:
            exp_ids = set(positions)
            item.expected = len(positions)
        item.actual = len(present_members)
        item.extra = len(present_members - exp_ids - rest)
        if not canonical and occurrence_id in recorded:
            # 旧口径的“多出来的人”= 手工实到但不在应到行里的身份。
            item.extra = len(present_members - exp_ids)
        if canonical:
            item.leave = len(leave_ids.get(occurrence_id, set()))
            item.absent = len(absent_ids.get(occurrence_id, set()))
        else:
            if occurrence_id in recorded:
                item.leave = len(leave_ids.get(occurrence_id, set()))
            item.absent = len(absent_ids.get(occurrence_id, set()))
        item.present_members = present_members
        item.guests = set(guests_map.get(occurrence_id, set()))
        item.covered_positions = cover["covered_positions"]
        item.missing_positions = cover["missing_positions"]
        item.full = cover["full"]
    return result


def attendance_items(db: Session, occurrence_id: int,
                     actual_ids: set[int] | None = None,
                     project_id: int | None = None) -> list[dict]:
    """班次出勤行（一行 = 一条 assignment）；``actual_ids`` 是 assignment id 集合。"""
    stmt = (
        select(OccurrenceAttendance, Character, RosterAssignment)
        .join(Character, Character.id == OccurrenceAttendance.character_id)
        .outerjoin(RosterAssignment, RosterAssignment.id == OccurrenceAttendance.assignment_id)
        .where(OccurrenceAttendance.occurrence_id == occurrence_id)
        .order_by(OccurrenceAttendance.is_expected.desc(), Character.name)
    )
    if project_id is not None:
        # 0.6.0：出勤行只允许出现本项目角色。
        stmt = stmt.where(Character.project_id == int(project_id))
    rows = db.execute(stmt).all()
    primary_by_character = primary_identity_map(db, project_id) if project_id is not None \
        else {}
    items: list[dict] = []
    for attendance, character, assignment in rows:
        character_id = int(character.id)
        identity_id = (int(attendance.assignment_id)
                       if attendance.assignment_id is not None
                       else primary_by_character.get(character_id))
        is_rest = attendance.status == REST
        actual = (identity_id in actual_ids) if actual_ids is not None \
            else attendance.status in LEGACY_STATUSES
        job = canonical_member_job(
            assignment.job if assignment is not None else None, character)
        position = assignment.position if assignment is not None else None
        items.append({
            "identity_id": identity_id,
            "assignment_id": identity_id,
            "identity_label": identity_label(character.name, job, position, character.server),
            "character_id": character_id, "name": character.name,
            "server": character.server,
            "job": job, "role": job_role(job), "position": position,
            "status": attendance.status,
            "status_label": attendance_status_label(attendance.status),
            "is_expected": bool(attendance.is_expected),
            "in_expected": bool(attendance.is_expected),
            "is_rest": is_rest,
            "actual": bool(actual and not is_rest),
            "is_actual": bool(actual and not is_rest),
        })
    return items


# ---------------------------------------------------------------- 宽限与匹配

def grace_maps(db: Session, project_id: int) -> tuple[dict[int, int], dict[tuple[int, int], int]]:
    """宽限的唯一来源：**项目级** ``schedule_grace_minutes``（0.5.0）。

    * 返回 ``({}, {(-1, -1): 项目宽限})``：``by_id`` 恒为空，哨兵槽位让所有班次
      都拿到项目值；保留旧签名，调用方无需改动。
    """
    from .prefs import get_schedule_grace_minutes

    project_grace = max(0, int(get_schedule_grace_minutes(db, project_id)))
    return {}, {(-1, -1): project_grace}


def occurrence_grace(occ: ScheduleOccurrence, by_id: dict[int, int],
                     by_slot: dict[tuple[int, int], int]) -> int:
    del by_id
    local = to_local(occ.start_at)
    slot = (local.isoweekday(), local.hour * 60 + local.minute)
    if slot in by_slot:
        return by_slot[slot]
    if (-1, -1) in by_slot:
        return max(0, int(by_slot[(-1, -1)]))
    return max(0, int(settings.schedule_grace_minutes))


def grace_ms(occ: ScheduleOccurrence, by_id: dict[int, int],
             by_slot: dict[tuple[int, int], int]) -> int:
    return occurrence_grace(occ, by_id, by_slot) * 60_000


def overlap_ms(a_start: int, a_end: int, b_start: int, b_end: int) -> int:
    return min(a_end, b_end) - max(a_start, b_start)


def match_sessions(occurrences: list[ScheduleOccurrence], sessions: list[RaidSession],
                   by_id: dict[int, int], by_slot: dict[tuple[int, int], int]) -> dict[int, int]:
    matches: dict[int, int] = {}
    for session in sessions:
        best: ScheduleOccurrence | None = None
        best_overlap = -1
        for occ in occurrences:
            if occ.kind == "canceled":
                continue
            grace = grace_ms(occ, by_id, by_slot)
            if session.start_at <= occ.end_at + grace and session.end_at >= occ.start_at - grace:
                value = overlap_ms(session.start_at, session.end_at, occ.start_at, occ.end_at)
                if value > best_overlap:
                    best, best_overlap = occ, value
        if best is not None:
            matches[session.id] = best.id
    return matches


def matching_sessions(db: Session, occ: ScheduleOccurrence,
                      by_id: dict[int, int] | None = None,
                      by_slot: dict[tuple[int, int], int] | None = None) -> list[dict]:
    if by_id is None or by_slot is None:
        by_id, by_slot = grace_maps(db, occ.project_id)
    grace = grace_ms(occ, by_id, by_slot)
    sessions = list(db.scalars(select(RaidSession).where(
        RaidSession.project_id == occ.project_id,
        RaidSession.start_at <= occ.end_at + grace,
        RaidSession.end_at >= occ.start_at - grace,
    ).order_by(RaidSession.start_at)))
    ids = [s.id for s in sessions]
    counts = dict(db.execute(
        select(Fight.session_id, func.count()).where(Fight.session_id.in_(ids or [0]))
        .group_by(Fight.session_id)
    ).all()) if ids else {}
    return [
        {
            "id": s.id, "start_at": s.start_at, "end_at": s.end_at, "kind": s.kind,
            "fights": int(counts.get(s.id, 0)),
            "overlap_ms": max(0, overlap_ms(s.start_at, s.end_at, occ.start_at, occ.end_at)),
        }
        for s in sessions
    ]


def occurrence_matches(db: Session, occ: ScheduleOccurrence,
                       by_id: dict[int, int] | None = None,
                       by_slot: dict[tuple[int, int], int] | None = None) -> dict[int, int]:
    """本班次绑定到的场次 {session_id: occurrence_id}（与日历同一套匹配）。"""
    if by_id is None or by_slot is None:
        by_id, by_slot = grace_maps(db, occ.project_id)
    grace = grace_ms(occ, by_id, by_slot)
    sessions = list(db.scalars(select(RaidSession).where(
        RaidSession.project_id == occ.project_id,
        RaidSession.start_at <= occ.end_at + grace,
        RaidSession.end_at >= occ.start_at - grace,
    )))
    if not sessions:
        return {}
    near = list(db.scalars(select(ScheduleOccurrence).where(
        ScheduleOccurrence.project_id == occ.project_id,
        ScheduleOccurrence.start_at <= occ.end_at + grace + 86_400_000,
        ScheduleOccurrence.end_at >= occ.start_at - grace - 86_400_000,
    )))
    return {session_id: occurrence_id
            for session_id, occurrence_id in match_sessions(near, sessions, by_id, by_slot).items()
            if occurrence_id == occ.id}


def occurrence_participant_ids(db: Session, occ: ScheduleOccurrence) -> set[int]:
    """单个班次匹配场次里的去重**身份** id（调整弹窗的实到预填）。"""
    session_ids = list(occurrence_matches(db, occ))
    result: set[int] = set()
    for chars in session_participants(db, session_ids).values():
        result.update(chars)
    return result


def protected_occurrence_ids(db: Session, project_id: int,
                             occurrences: list[ScheduleOccurrence]) -> set[int]:
    """不能当作「未执行计划」删除 / 隐藏的班次 id。

    包括：有匹配实际场次（session/fight）的、有出勤或调整记录的、调过班的、
    有备注的、以及状态不是 ``scheduled`` 的（confirmed / rescheduled /
    extra / canceled）。归档隐藏与按周重建共用这一口径。

    0.5.0 起班次锁定已移除：遗留 ``occurrence_lock`` 行不再参与保护 / 拦截。
    """
    ids = [int(occ.id) for occ in occurrences]
    protected: set[int] = {
        int(occ.id) for occ in occurrences
        if occ.kind != "scheduled"
        or occ.moved_from_start is not None
        or (occ.note or "").strip()
    }
    if not ids:
        return protected
    for model in (OccurrenceAttendance, OccurrenceMeta):
        protected.update(int(value) for value in db.scalars(
            select(model.occurrence_id).where(model.occurrence_id.in_(ids))))
    lo = min(int(occ.start_at) for occ in occurrences)
    hi = max(int(occ.end_at) for occ in occurrences)
    sessions = list(db.scalars(select(RaidSession).where(
        RaidSession.project_id == project_id,
        RaidSession.start_at <= hi + 86_400_000,
        RaidSession.end_at >= lo - 86_400_000,
    )))
    if sessions:
        by_id, by_slot = grace_maps(db, project_id)
        protected.update(int(value) for value in
                         match_sessions(occurrences, sessions, by_id, by_slot).values())
    return protected


# ---------------------------------------------------------------- 状态判定

def occurrence_state(occ: ScheduleOccurrence, counts: Counts, has_actual: bool,
                     now: int | None = None, grace_ms_value: int = 0) -> str:
    now = now or now_ms()
    raw = occ.kind
    if raw == "canceled":
        return "canceled"
    if raw == "rescheduled":
        return "rescheduled"

    kind = plan_kind(raw)
    past = occ.end_at + grace_ms_value <= now
    confirmed = raw == "confirmed" or counts.recorded

    if kind == "practice":
        if has_actual:
            return "practice_done"
        if past:
            return "practice_missed"
        if confirmed:
            return "confirmed"
        return "practice_planned"

    expected, actual, leave = counts.expected, counts.actual, counts.leave
    if expected > 0 and actual == 0 and leave >= expected:
        return "all_leave"
    if not confirmed and not past:
        return "scheduled"
    if expected <= 0:
        return "confirmed" if confirmed else "scheduled"
    if actual == 0:
        if counts.recorded:
            if past and counts.explicit_absent:
                return "no_show"
            return "confirmed"
        if past:
            return NO_RECORD
        return "confirmed" if confirmed else "scheduled"
    # 0.2.0：覆盖只看 8 位置，满编 = 全员，缺任意位置 = 缺员；多出来的人不影响。
    return "full" if counts.full else "short"


def session_state(session: RaidSession, matched_state: str | None) -> str:
    if matched_state:
        return matched_state
    return "extra_actual"


def occurrence_entry(occ: ScheduleOccurrence, counts: Counts, has_actual: bool,
                     now: int | None = None, grace_ms_value: int = 0,
                     lock=None) -> dict:
    has_actual = bool(has_actual or counts.actual > 0)
    state = occurrence_state(occ, counts, has_actual, now, grace_ms_value)
    label, priority = state_meta(state)
    status = occurrence_status(occ.kind)
    if status == "scheduled" and counts.recorded:
        status = "confirmed"
    # 覆盖展示键仍用 full / short / none；cover_label 额外带已覆盖位置数。
    if counts.actual <= 0:
        cover, covered = "none", 0
    elif counts.missing_positions:
        cover, covered = "short", len(counts.covered_positions)
    else:
        cover, covered = "full", len(POSITION_ORDER)
    return {
        "id": occ.id, "occ_date": occ.occ_date,
        "start_at": occ.start_at, "end_at": occ.end_at, "kind": occ.kind,
        "plan_kind": plan_kind(occ.kind), "status": status,
        "status_label": occurrence_status_label(status),
        "moved_from_start": occ.moved_from_start, "moved_from_end": occ.moved_from_end,
        "note": occ.note, "expected": counts.expected, "actual": counts.actual,
        "leave": counts.leave, "absent": counts.absent,
        "rest": counts.rest, "extra": counts.extra, "sub": counts.extra,
        "present": counts.actual, "recorded": counts.recorded,
        "has_actual": has_actual, "state": state, "state_label": label,
        "short_label": state_short(state), "priority": priority,
        # 0.2.0-beta4-B1 清理：展示类型 / 覆盖标签。
        "kind_label": kind_label(occ.kind),
        "cover_label": cover_label(cover, covered, len(POSITION_ORDER)),
        # 0.2.0 八位置覆盖
        "full": counts.full,
        "covered_positions": list(counts.covered_positions),
        "missing_positions": list(counts.missing_positions),
        "guests": len(counts.guests),
        # B2-B：临时加练只统计实际参战的固定队身份，不含路人/缺席。
        "fixed_member_count": len(counts.present_members),
        # P0 交接班标记；0.5.0 起锁定已移除，兼容字段恒为 False / None。
        "handover": bool(getattr(occ, "handover", False)),
        "locked": False,
        "lock_note": None,
    }


def occurrence_views(db: Session, project_id: int, occurrences: list[ScheduleOccurrence],
                     now: int | None = None) -> list[dict]:
    """批量算班次的出勤计数与状态（列表 / 详情共用）。"""
    now = now or now_ms()
    if not occurrences:
        return []
    ids = [o.id for o in occurrences]
    by_id, by_slot = grace_maps(db, project_id)
    lo = min(o.start_at for o in occurrences)
    hi = max(o.end_at for o in occurrences)
    sessions = list(db.scalars(select(RaidSession).where(
        RaidSession.project_id == project_id,
        RaidSession.start_at <= hi + 86_400_000,
        RaidSession.end_at >= lo - 86_400_000,
    )))
    matches = match_sessions(occurrences, sessions, by_id, by_slot)
    actual_map = participants_by_occurrence(db, matches)
    counts = load_counts(db, project_id, ids, actual_map,
                         overrides_by_occurrence(db, matches),
                         guests_by_occurrence(db, matches))
    with_actual = set(matches.values())
    grace_by_occ = {o.id: grace_ms(o, by_id, by_slot) for o in occurrences}
    entries = [
        occurrence_entry(occ, counts.get(occ.id, Counts()), occ.id in with_actual, now,
                         grace_by_occ.get(occ.id, 0))
        for occ in occurrences
    ]
    day_one = project_day_one(db, project_id)
    if day_one:
        for entry in entries:
            if entry["occ_date"] < day_one:
                entry["state"] = BEFORE_START
                entry["state_label"] = STATE_LABEL[BEFORE_START]
                entry["short_label"] = state_short(BEFORE_START)
                entry["priority"] = STATE_PRIORITY[BEFORE_START]
    return entries


# ---------------------------------------------------------------- 日历

def project_day_one(db: Session, project_id: int) -> str | None:
    """Project Day 1：优先 prefs，缺省回退到最早一场战斗的本地日期。"""
    from .prefs import get_day_one

    value = get_day_one(db, project_id)
    if value:
        return value
    earliest = db.scalar(select(func.min(Fight.start_at)).where(Fight.project_id == project_id))
    return local_date(int(earliest)) if earliest else None


def build_calendar(db: Session, project_id: int, start_iso: str, end_iso: str,
                   now: int | None = None) -> dict:
    """按天返回班次 / 场次 / 状态；没有数据的日子不返回，前端自己补空格。"""
    now = now or now_ms()
    day_one = project_day_one(db, project_id)
    lo = combine(start_iso, 0)
    hi = combine(end_iso, 1440) - 1

    occurrences = list(db.scalars(select(ScheduleOccurrence).where(
        ScheduleOccurrence.project_id == project_id,
        ScheduleOccurrence.start_at >= lo,
        ScheduleOccurrence.start_at <= hi,
    ).order_by(ScheduleOccurrence.start_at)))
    near = list(db.scalars(select(ScheduleOccurrence).where(
        ScheduleOccurrence.project_id == project_id,
        ScheduleOccurrence.start_at <= hi + 86_400_000,
        ScheduleOccurrence.end_at >= lo - 86_400_000,
    ).order_by(ScheduleOccurrence.start_at)))
    # 归档后：只隐藏「未执行的未来计划」，有日志 / 调整的班次照常可见。
    hidden = hidden_occurrence_ids(db, project_id, near)
    if hidden:
        occurrences = [occ for occ in occurrences if int(occ.id) not in hidden]
        near = [occ for occ in near if int(occ.id) not in hidden]
    sessions = list(db.scalars(select(RaidSession).where(
        RaidSession.project_id == project_id,
        RaidSession.start_at >= lo,
        RaidSession.start_at <= hi,
    ).order_by(RaidSession.start_at)))

    ids = [s.id for s in sessions]
    fight_counts = dict(db.execute(
        select(Fight.session_id, func.count())
        .where(Fight.session_id.in_(ids or [0]))
        .group_by(Fight.session_id)
    ).all()) if ids else {}
    # 临时加练（无对应计划）需要显示实际参战的固定队人数，而不是只显示场次。
    # 临时加练（无对应计划）需要显示实际参战的固定队成员身份/角色。
    member_rows = db.execute(
        select(Fight.session_id, FightParticipant.character_id)
        .join(FightParticipant, FightParticipant.fight_id == Fight.id)
        .where(Fight.session_id.in_(ids or [0]),
               FightParticipant.character_id.is_not(None),
               FightParticipant.is_guest == 0,
               FightParticipant.character_id.in_(
                   select(RosterAssignment.character_id).where(
                       RosterAssignment.project_id == project_id)))
        .distinct()
    ).all() if ids else []
    member_ids: dict[int, list[int]] = {}
    for session_id, character_id in member_rows:
        member_ids.setdefault(int(session_id), []).append(int(character_id))
    member_counts = {sid: len(set(cids)) for sid, cids in member_ids.items()}

    by_id, by_slot = grace_maps(db, project_id)
    matches = match_sessions(near, sessions, by_id, by_slot)
    actual_map = participants_by_occurrence(db, matches)
    counts = load_counts(db, project_id, [o.id for o in near], actual_map,
                         overrides_by_occurrence(db, matches),
                         guests_by_occurrence(db, matches))
    with_actual = set(matches.values())
    grace_by_occ = {o.id: grace_ms(o, by_id, by_slot) for o in near}
    window_ids = {o.id for o in occurrences}

    occ_entries: dict[int, dict] = {
        occ.id: occurrence_entry(occ, counts.get(occ.id, Counts()), occ.id in with_actual, now,
                                 grace_by_occ.get(occ.id, 0))
        for occ in near
    }

    session_entries: dict[int, dict] = {}
    for session in sessions:
        matched_id = matches.get(session.id)
        matched_entry = occ_entries.get(matched_id) if matched_id is not None else None
        state = session_state(session, matched_entry["state"] if matched_entry else None)
        label, priority = state_meta(state)
        session_entries[session.id] = {
            "type": "session", "id": session.id, "start_at": session.start_at,
            "end_at": session.end_at, "kind": session.kind,
            "kind_label": kind_label(session.kind),
            "fights": int(fight_counts.get(session.id, 0)),
            "fixed_member_count": int(member_counts.get(session.id, 0)) if session.id in member_counts else None,
            "fixed_member_ids": sorted(member_ids.get(session.id, [])),
            "matched_occurrence_id": matched_id,
            "state": state, "state_label": label, "short_label": state_short(state),
            "priority": priority,
        }

    days: dict[str, dict] = {}

    def bucket(day: str) -> dict:
        return days.setdefault(day, {
            "date": day, "occurrences": [], "sessions": [], "entries": [],
        })

    for occ in occurrences:
        entry = {"type": "occurrence", **occ_entries[occ.id]}
        bucket(local_date(occ.start_at))["occurrences"].append(entry)
    for session in sessions:
        entry = {"type": "session", **session_entries[session.id]}
        bucket(local_date(session.start_at))["sessions"].append(entry)

    for day in days.values():
        entries = list(day["occurrences"])
        for session in day["sessions"]:
            if session.get("matched_occurrence_id") not in window_ids:
                entries.append(session)
        entries.sort(key=lambda item: (item["priority"], item["start_at"]))
        day["entries"] = entries
        if entries:
            primary = entries[0]
            day["state"] = primary["state"]
            day["state_label"] = primary["state_label"]
            day["short_label"] = primary.get("short_label") or state_short(primary["state"])
            day["priority"] = primary["priority"]
        else:
            day["state"] = "scheduled"
            day["state_label"] = STATE_LABEL["scheduled"]
            day["short_label"] = state_short("scheduled")
            day["priority"] = STATE_PRIORITY["scheduled"]
        if day_one and day["date"] < day_one:
            for item in day["entries"]:
                item["state"] = BEFORE_START
                item["state_label"] = STATE_LABEL[BEFORE_START]
                item["short_label"] = state_short(BEFORE_START)
                item["priority"] = STATE_PRIORITY[BEFORE_START]
            day["state"] = BEFORE_START
            day["state_label"] = STATE_LABEL[BEFORE_START]
            day["short_label"] = state_short(BEFORE_START)
            day["priority"] = STATE_PRIORITY[BEFORE_START]

    ended_on = get_ended_on(db, project_id)
    from .day_notes import list_notes

    notes = {row["date"]: row["text"] for row in
             list_notes(db, project_id, start=start_iso, end=end_iso)
             if row.get("text")}
    # 只有日备注、没有班次 / 场次的日子也要出现在日历里。
    for day_text in notes:
        bucket(day_text)
    for day in days.values():
        day["note"] = notes.get(day["date"], "")
        if "state" not in day:
            day["state"] = "scheduled"
            day["state_label"] = STATE_LABEL["scheduled"]
            day["short_label"] = state_short("scheduled")
            day["priority"] = STATE_PRIORITY["scheduled"]
    return {
        "start": start_iso,
        "end": end_iso,
        "day_one": day_one,
        # 0.2.0-beta4-B1：归档标记（隐藏的未来计划不出现在 days 里）。
        "archived": ended_on is not None,
        "ended_on": ended_on,
        "days": [days[key] for key in sorted(days)],
    }


# ---------------------------------------------------------------- 调整 / 恢复默认

class AttendanceError(ValueError):
    """出勤参数不合法（接口层转 422）。"""


def _selection_ref(value) -> tuple[str | None, int]:
    """解析单个选择项 → ``("identity"|"character"|None, id)``。

    * 显式前缀：``identity:12`` / ``i:12`` / ``character:12`` / ``c:12``；
    * 纯数字 / 数字字符串：``None`` = 先按本项目身份解释，找不到再按旧角色口径；
    * 其他写法直接 422。
    """
    if isinstance(value, bool) or value is None:
        raise AttendanceError("人员选择里有无法识别的值，请重新选择")
    if isinstance(value, int):
        return None, value
    text = str(value).strip()
    if not text:
        raise AttendanceError("人员选择里有空值，请重新选择")
    lowered = text.lower()
    for prefix in ("identity:", "identity#", "identity=", "i:", "i#", "id:"):
        if lowered.startswith(prefix):
            ref = text[len(prefix):].strip()
            if not ref.isdigit():
                raise AttendanceError("人员选择里有无法识别的值，请重新选择")
            return "identity", int(ref)
    for prefix in ("character:", "character#", "character=", "char:", "c:"):
        if lowered.startswith(prefix):
            ref = text[len(prefix):].strip()
            if not ref.isdigit():
                raise AttendanceError("人员选择里有无法识别的值，请重新选择")
            return "character", int(ref)
    if lowered.isdigit():
        return None, int(lowered)
    raise AttendanceError("人员选择里有无法识别的值，请重新选择")


def _unique_ids(values: list[int], field: str) -> list[int]:
    seen: set[int] = set()
    for value in values:
        if value in seen:
            raise AttendanceError(f"{field}里有重复成员，请重新选择")
        seen.add(value)
    return values


def _roster_ids(db: Session, project_id: int) -> set[int]:
    return {int(cid) for cid in db.scalars(
        select(RosterAssignment.character_id).where(
            RosterAssignment.project_id == project_id))}


def _resolve_selection(db: Session, project_id: int, values,
                       field: str, *, day: str | None = None) -> list[int]:
    """把调整入参解析成 **assignment id**。

    兼容：
    * 新客户端传 assignment id / ``"assignment:N"``；
    * 旧客户端传身份 id / ``"identity:N"``（0.5.0 迁移后与 assignment id 同值）；
    * 更旧客户端传角色 id / ``"character:N"``：落到该角色覆盖当天的 assignment。
    """
    from .assignments import AssignmentError
    from .members import resolve_member_selection

    try:
        return resolve_member_selection(db, project_id, values, field, day=day)
    except AssignmentError as exc:
        raise AttendanceError(str(exc)) from exc


def _validate_selection(db: Session, occ: ScheduleOccurrence, expected: list[int],
                        actual: list[int], leave: list[int], absent: list[int],
                        rest: list[int] | None = None) -> None:
    for field_name, values in (("应到名单", expected), ("实到名单", actual),
                               ("请假名单", leave), ("缺席名单", absent),
                               ("休息名单", list(rest or []))):
        _unique_ids(values, field_name)

    expected_set, actual_set = set(expected), set(actual)
    leave_set, absent_set = set(leave), set(absent)
    rest_set = set(rest or [])

    unknown_leave = leave_set - expected_set
    if unknown_leave:
        raise AttendanceError(f"请假的人必须在应到名单里: {sorted(unknown_leave)}")
    unknown_absent = absent_set - expected_set
    if unknown_absent:
        raise AttendanceError(f"缺席的人必须在应到名单里: {sorted(unknown_absent)}")
    both = leave_set & absent_set
    if both:
        raise AttendanceError(f"同一个人不能既请假又缺席: {sorted(both)}")
    clash = actual_set & (leave_set | absent_set)
    if clash:
        raise AttendanceError(f"实到的人不能同时请假/缺席: {sorted(clash)}")
    if rest_set:
        rest_clash = rest_set & (expected_set | actual_set | leave_set | absent_set)
        if rest_clash:
            raise AttendanceError(f"休息的人不能同时应到/实到/请假/缺席: {sorted(rest_clash)}")

    roster = {
        int(row.id): int(row.character_id)
        for row in db.scalars(select(RosterAssignment).where(
            RosterAssignment.project_id == occ.project_id))
    }
    outside = (expected_set | actual_set | leave_set | absent_set | rest_set) - set(roster)
    if outside:
        raise AttendanceError(f"名册安排不在项目里: {sorted(outside)}")


def save_attendance(db: Session, occ: ScheduleOccurrence, expected,
                    actual, leave=None, absent=None,
                    rest=None) -> list[dict]:
    """写入一次「调整」的人员：应到/实到/请假/缺席（+ 四态休息）。

    入参可以是身份 id / ``"identity:N"`` / 旧角色 id / ``"character:N"``；
    纯数字先按本项目身份解释，找不到再按角色落到主身份（向后兼容）。

    * ``rest is None``：保持旧口径——期望但未实到的人写 ``absent``，
      多出来的人写 ``present`` 且 ``is_expected=0``。
    * ``rest`` 为列表（哪怕是 ``[]``）：四态口径——应到写 ``expected``，
      休息写 ``rest`` 且 ``is_expected=0``，并把休息身份从应到集合里移除。
    """
    canonical = rest is not None or bool(getattr(occ, "handover", False))
    day = occ.occ_date
    expected_ids = _resolve_selection(db, occ.project_id, expected, "expected", day=day)
    actual_ids = _resolve_selection(db, occ.project_id, actual or [], "actual", day=day)
    leave_ids = _resolve_selection(db, occ.project_id, leave or [], "leave", day=day)
    absent_ids = _resolve_selection(db, occ.project_id, absent or [], "absent", day=day)
    rest_ids = _resolve_selection(db, occ.project_id, rest or [], "rest", day=day) \
        if canonical else []
    rest_set = set(rest_ids)
    if canonical and rest_set:
        expected_ids = [identity_id for identity_id in expected_ids
                        if identity_id not in rest_set]
    _validate_selection(db, occ, expected_ids, actual_ids, leave_ids, absent_ids,
                        rest_ids if canonical else None)

    expected_set, actual_set = set(expected_ids), set(actual_ids)
    leave_set, absent_set = set(leave_ids), set(absent_ids)
    identities = {
        int(row.id): row
        for row in db.scalars(select(RosterAssignment).where(
            RosterAssignment.project_id == occ.project_id))
    }

    rows: list[OccurrenceAttendance] = []
    legacy_status: dict[int, str] = {}
    legacy_rank: dict[int, int] = {}

    def _rank(status: str) -> int:
        # 旧 attendance 表一行 = 一个角色；同角色多身份时取「信息量最大」的状态。
        return {"leave": 5, "absent": 4, "present": 3, "rest": 2,
                "expected": 1, "substitute": 0}.get(status, 0)

    for identity_id in sorted(expected_set | actual_set | rest_set):
        if identity_id in rest_set:
            status, is_expected = REST, 0
        elif identity_id in expected_set:
            if identity_id in leave_set:
                status, is_expected = LEAVE, 1
            elif identity_id in absent_set:
                status, is_expected = ABSENT, 1
            elif canonical:
                status, is_expected = EXPECTED, 1
            elif identity_id in actual_set:
                status, is_expected = PRESENT, 1
            else:
                status, is_expected = ABSENT, 1
        else:
            status, is_expected = PRESENT, 0
        identity = identities[identity_id]
        rows.append(OccurrenceAttendance(
            occurrence_id=occ.id, character_id=int(identity.character_id),
            assignment_id=identity_id, status=status,
            is_expected=is_expected, created_at=now_ms(),
        ))
        character_id = int(identity.character_id)
        if _rank(status) >= legacy_rank.get(character_id, -1):
            legacy_status[character_id] = status
            legacy_rank[character_id] = _rank(status)

    db.execute(delete(OccurrenceAttendance).where(OccurrenceAttendance.occurrence_id == occ.id))
    db.execute(delete(Attendance).where(Attendance.occurrence_id == occ.id))
    for row in rows:
        db.add(row)
    for character_id, status in legacy_status.items():
        db.add(Attendance(occurrence_id=occ.id, character_id=character_id, status=status,
                          source="manual", updated_at=now_ms()))
    occ.updated_at = now_ms()
    db.flush()
    return attendance_items(db, occ.id,
                            actual_ids=set(actual_ids) if canonical else None,
                            project_id=occ.project_id)


def confirm_occurrence(db: Session, occ: ScheduleOccurrence, expected: list[int],
                       actual: list[int], leave: list[int]) -> list[dict]:
    return save_attendance(db, occ, expected, actual, leave, [])


def cancel_confirmation(db: Session, occ: ScheduleOccurrence) -> None:
    db.execute(delete(OccurrenceAttendance).where(OccurrenceAttendance.occurrence_id == occ.id))
    db.execute(delete(Attendance).where(Attendance.occurrence_id == occ.id))
    if occ.kind == "confirmed":
        occ.kind = "scheduled"
    occ.updated_at = now_ms()
    db.flush()


def remember_original_times(db: Session, occ: ScheduleOccurrence) -> OccurrenceMeta:
    meta = db.get(OccurrenceMeta, occ.id)
    if meta is None:
        meta = OccurrenceMeta(occurrence_id=occ.id, original_start_at=occ.start_at,
                              original_end_at=occ.end_at, updated_at=now_ms())
        db.add(meta)
        db.flush()
    return meta


def _default_expected(db: Session, occ: ScheduleOccurrence) -> list[int]:
    """默认应到身份（P0）：有 assignment 用覆盖当天的 assignment，否则用当天在队身份。

    交接班 / 休息场景下，已显式记为 ``rest`` 的身份不再出现在默认应到里；
    交接班的应到候选允许超过 8 人（不会因为 8 人满编而被截断）。
    """
    from .assignments import expected_identity_ids_or_none

    assigned = expected_identity_ids_or_none(db, occ.project_id, occ.occ_date)
    base = (set(assigned) if assigned is not None
            else effective_identity_ids(db, occ.project_id, occ.occ_date))
    rest_ids = {int(value) for value in db.scalars(select(OccurrenceAttendance.assignment_id).where(
        OccurrenceAttendance.occurrence_id == occ.id,
        OccurrenceAttendance.status == REST,
        OccurrenceAttendance.assignment_id.is_not(None),
    ))}
    return sorted(set(base) - rest_ids)


def adjust_occurrence(db: Session, occ: ScheduleOccurrence, *, mode: str,
                      start_at: int | None = None, end_at: int | None = None,
                      expected=None, actual=None,
                      leave=None, absent=None,
                      rest=None,
                      handover: bool | None = None,
                      note: str | None = None) -> list[dict]:
    """统一「调整」：正常上班 / 加练 / 调班 / 取消本次，同一入口写人员与状态。

    人员列表接受身份 id / ``"identity:N"``，旧角色 id 仍然回落到主身份；
    显式传 ``rest``（哪怕是 ``[]``）启用四态口径；省略则保持旧口径。
    P0：``handover`` 非空时改写交接班标记；交接班的应到不自动记缺席。
    """
    if mode not in ADJUST_MODES:
        raise AttendanceError("无法识别的调整方式")
    if handover is not None:
        occ.handover = bool(handover)

    saved: list[dict] | None = None
    if mode == "cancel":
        occ.kind = "canceled"
    elif mode == "reschedule":
        if start_at is None or end_at is None:
            raise AttendanceError("调班需要新的开始时间和结束时间")
        if end_at <= start_at:
            raise AttendanceError("调班的结束时间必须晚于开始时间")
        remember_original_times(db, occ)
        if occ.moved_from_start is None:
            occ.moved_from_start, occ.moved_from_end = occ.start_at, occ.end_at
        occ.start_at, occ.end_at = start_at, end_at
        occ.occ_date = local_date(start_at)
        occ.kind = "rescheduled"
        if any(value is not None for value in (expected, actual, leave, absent, rest)):
            exp = expected if expected is not None else _default_expected(db, occ)
            saved = save_attendance(db, occ, exp, actual or [], leave or [],
                                    absent or [], rest=rest)
    elif mode == "extra":
        occ.kind = "extra"
        exp = expected if expected is not None else _default_expected(db, occ)
        saved = save_attendance(db, occ, exp, actual or [], leave or [],
                                absent or [], rest=rest)
    else:  # normal
        occ.kind = "extra" if plan_kind(occ.kind) == "practice" else "scheduled"
        exp = expected if expected is not None else _default_expected(db, occ)
        saved = save_attendance(db, occ, exp, actual or [], leave or [],
                                absent or [], rest=rest)

    if note is not None:
        # 0.5.0：备注是**日历日**级，不再写 schedule_occurrence.note。
        from .day_notes import put_note

        put_note(db, int(occ.project_id), occ.occ_date, note)
        occ.note = None
    occ.updated_at = now_ms()
    db.flush()
    if saved is not None:
        return saved
    return attendance_items(db, occ.id, project_id=occ.project_id)


def reset_occurrence(db: Session, occ: ScheduleOccurrence, *,
                     original_start_at: int | None = None,
                     original_end_at: int | None = None) -> None:
    db.execute(delete(OccurrenceAttendance).where(OccurrenceAttendance.occurrence_id == occ.id))
    db.execute(delete(Attendance).where(Attendance.occurrence_id == occ.id))
    meta = db.get(OccurrenceMeta, occ.id)
    start = original_start_at if original_start_at is not None else (
        meta.original_start_at if meta else None)
    end = original_end_at if original_end_at is not None else (
        meta.original_end_at if meta else None)
    if start and end and end > start:
        occ.start_at, occ.end_at = start, end
        occ.occ_date = local_date(start)
    if meta is not None:
        db.delete(meta)
    occ.kind = "scheduled"
    occ.moved_from_start = None
    occ.moved_from_end = None
    occ.updated_at = now_ms()
    db.flush()


def default_selection(db: Session, occ: ScheduleOccurrence
                      ) -> tuple[list[int], list[int], list[int], list[int], list[int]]:
    """调整弹窗默认勾选（身份 id）：已有人工记录沿用；否则应到 = 当天在队身份，
    实到 = 匹配场次参与者映射到的身份。

    返回 ``(expected, actual, leave, absent, rest)``；``rest`` 为 0.2.0-beta4-B1
    新增的四态休息名单（旧记录没有时为 ``[]``）。
    """
    recorded = attendance_items(db, occ.id, project_id=occ.project_id)
    if recorded:
        expected = [row["identity_id"] for row in recorded
                    if row["is_expected"] and row["identity_id"] is not None]
        actual = [row["identity_id"] for row in recorded
                  if row["status"] in LEGACY_STATUSES and row["identity_id"] is not None]
        leave = [row["identity_id"] for row in recorded
                 if row["status"] == LEAVE and row["identity_id"] is not None]
        absent = [row["identity_id"] for row in recorded
                  if row["status"] == ABSENT and row["is_expected"]
                  and row["identity_id"] is not None]
        rest = [row["identity_id"] for row in recorded
                if row["status"] == REST and row["identity_id"] is not None]
        return expected, actual, leave, absent, rest

    members = _default_expected(db, occ)
    member_set = set(members)
    actual = sorted(occurrence_participant_ids(db, occ) & member_set)
    leave: list[int] = []
    primary_by_character = primary_identity_map(db, occ.project_id)
    for character_id, status in db.execute(
        select(Attendance.character_id, Attendance.status)
        .where(Attendance.occurrence_id == occ.id, Attendance.source == "manual")
    ).all():
        identity_id = primary_by_character.get(int(character_id))
        if status == LEAVE and identity_id is not None and identity_id in member_set:
            leave.append(int(identity_id))
    return members, actual, sorted(set(leave)), [], []


def member_position_map(db: Session, project_id: int, day: str) -> dict[int, str]:
    """兼容旧调用名：返回当天在队身份的 {identity_id: position}。"""
    return identity_position_map(db, project_id, day)
