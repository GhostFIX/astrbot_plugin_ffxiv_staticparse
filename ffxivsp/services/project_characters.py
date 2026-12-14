"""项目作用域角色：读取与删除。

0.6.0 起 ``Character`` 属于且只属于一个项目；删除项目角色时必须只清理**该
项目内**的名册 / 排班 / 出勤 / 位置覆盖，绝不动其它项目的同名角色。
"""

from __future__ import annotations

from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session

from ..models import (
    Attendance, Character, Fight, FightParticipant, FightPositionOverride,
    OccurrenceAttendance, RaidSession, RosterAssignment,
    ScheduleOccurrence, SessionPosition,
)


class ProjectCharacterNotFound(Exception):
    """角色不存在，或不属于指定项目。"""


class ProjectCharacterShared(Exception):
    """角色仍被其它项目引用（数据异常），拒绝跨项目级联删除。"""


def get_project_character(db: Session, project_id: int,
                          character_id: int) -> Character:
    character = db.get(Character, int(character_id))
    if character is None or int(character.project_id or 0) != int(project_id):
        raise ProjectCharacterNotFound
    return character


def find_project_character(db: Session, project_id: int, name_norm: str,
                           server_norm: str) -> Character | None:
    """项目内按规范化名字 / 区服查重。"""
    return db.scalar(select(Character).where(
        Character.project_id == int(project_id),
        Character.name_norm == name_norm,
        Character.server_norm == server_norm,
    ))


def _has_other_project_refs(db: Session, project_id: int,
                            character_id: int) -> bool:
    """角色是否仍被其它项目引用（迁移正确时应始终为 False）。"""
    pid = int(project_id)
    cid = int(character_id)
    found = db.scalar(select(RosterAssignment.id).where(
        or_(RosterAssignment.character_id == cid,
            RosterAssignment.owner_character_id == cid),
        RosterAssignment.project_id != pid).limit(1))
    if found is not None:
        return True
    found = db.scalar(
        select(OccurrenceAttendance.id)
        .join(ScheduleOccurrence,
              ScheduleOccurrence.id == OccurrenceAttendance.occurrence_id)
        .where(OccurrenceAttendance.character_id == cid,
               ScheduleOccurrence.project_id != pid).limit(1))
    if found is not None:
        return True
    found = db.scalar(
        select(Attendance.id)
        .join(ScheduleOccurrence, ScheduleOccurrence.id == Attendance.occurrence_id)
        .where(Attendance.character_id == cid,
               ScheduleOccurrence.project_id != pid).limit(1))
    if found is not None:
        return True
    found = db.scalar(
        select(SessionPosition.id)
        .join(RaidSession, RaidSession.id == SessionPosition.session_id)
        .where(SessionPosition.character_id == cid,
               RaidSession.project_id != pid).limit(1))
    if found is not None:
        return True
    found = db.scalar(
        select(FightParticipant.id)
        .join(Fight, Fight.id == FightParticipant.fight_id)
        .where(FightParticipant.character_id == cid,
               Fight.project_id != pid).limit(1))
    return found is not None


def delete_project_character(db: Session, project_id: int,
                             character_id: int) -> Character:
    """删除项目内一个角色及其本项目数据；不提交事务。

    清理顺序：位置覆盖 → 出勤 → 排班 → 遗留名册（tenure / identity /
    roster）→ 参战行解绑 → Character 行。其它项目的数据一律不碰。
    """
    character = get_project_character(db, project_id, character_id)
    pid, cid = int(project_id), int(character_id)
    if _has_other_project_refs(db, pid, cid):
        raise ProjectCharacterShared

    assignment_ids = list(db.scalars(select(RosterAssignment.id).where(
        RosterAssignment.project_id == pid,
        RosterAssignment.character_id == cid,
    )))
    occurrence_ids = select(ScheduleOccurrence.id).where(
        ScheduleOccurrence.project_id == pid)
    session_ids = select(RaidSession.id).where(RaidSession.project_id == pid)
    fight_ids = select(Fight.id).where(Fight.project_id == pid)

    override_filters = [FightPositionOverride.assignment_id.in_(assignment_ids)]
    db.execute(delete(FightPositionOverride).where(or_(*override_filters)))

    attendance_filters = [OccurrenceAttendance.character_id == cid]
    if assignment_ids:
        attendance_filters.append(OccurrenceAttendance.assignment_id.in_(assignment_ids))
    db.execute(delete(OccurrenceAttendance).where(
        OccurrenceAttendance.occurrence_id.in_(occurrence_ids),
        or_(*attendance_filters),
    ))
    db.execute(delete(Attendance).where(
        Attendance.occurrence_id.in_(occurrence_ids),
        Attendance.character_id == cid,
    ))
    db.execute(delete(SessionPosition).where(
        SessionPosition.session_id.in_(session_ids),
        SessionPosition.character_id == cid,
    ))

    # 该角色作为「归属主号」的其它安排：只在本项目内解绑。
    db.execute(update(RosterAssignment).where(
        RosterAssignment.project_id == pid,
        RosterAssignment.owner_character_id == cid,
        RosterAssignment.character_id != cid,
    ).values(owner_character_id=None))
    db.execute(delete(RosterAssignment).where(
        RosterAssignment.project_id == pid,
        RosterAssignment.character_id == cid,
    ))

    # 历史参战行保留名字快照，仅解绑本项目内的角色 id。
    db.execute(update(FightParticipant).where(
        FightParticipant.fight_id.in_(fight_ids),
        FightParticipant.character_id == cid,
    ).values(character_id=None, matched_by="none", is_guest=1))

    db.delete(character)
    db.flush()
    return character
