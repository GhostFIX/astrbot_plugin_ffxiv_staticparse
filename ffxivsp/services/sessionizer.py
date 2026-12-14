"""场次聚类：把时间相邻的战斗合成一次活动，并挂到班次上、回填出勤。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.config import settings
from ..models import (
    Attendance, Fight, FightParticipant, RaidSession, ScheduleOccurrence, now_ms,
)
from .schedule import find_matching_occurrence, kind_for_occurrence


def _overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> int:
    return max(0, min(a_end, b_end) - max(a_start, b_start))


def cluster_fights(fights: list[Fight], gap_minutes: int | None = None) -> list[list[Fight]]:
    gap = (gap_minutes or settings.session_gap_minutes) * 60_000
    clusters: list[list[Fight]] = []
    for fight in sorted(fights, key=lambda f: f.start_at):
        if clusters and fight.start_at - clusters[-1][-1].end_at <= gap:
            clusters[-1].append(fight)
        else:
            clusters.append([fight])
    return clusters


def rebuild_sessions(db: Session, project_id: int) -> int:
    """重建项目的场次（保留人工标记），并刷新班次关联与出勤。"""
    fights = list(db.scalars(select(Fight).where(
        Fight.project_id == project_id, Fight.is_trash == 0,
    ).order_by(Fight.start_at)))
    existing = list(db.scalars(select(RaidSession).where(RaidSession.project_id == project_id)))
    reused: set[int] = set()
    created = 0

    for cluster in cluster_fights(fights):
        start_at, end_at = cluster[0].start_at, max(f.end_at for f in cluster)
        best, best_overlap = None, 0
        for sess in existing:
            if sess.id in reused:
                continue
            overlap = _overlap(start_at, end_at, sess.start_at, sess.end_at)
            if overlap > best_overlap:
                best, best_overlap = sess, overlap
        if best and best_overlap > 0:
            best.start_at, best.end_at = start_at, end_at
            best.updated_at = now_ms()
            session = best
        else:
            session = RaidSession(project_id=project_id, start_at=start_at, end_at=end_at,
                                  kind="unknown", kind_source="auto", updated_at=now_ms())
            db.add(session)
            db.flush()
            created += 1
        reused.add(session.id)

        occ = find_matching_occurrence(db, project_id, start_at, end_at)
        session.occurrence_id = occ.id if occ else None
        if session.kind_source != "manual":
            session.kind = kind_for_occurrence(occ)
        for fight in cluster:
            fight.session_id = session.id

    for sess in existing:
        if sess.id not in reused:
            db.delete(sess)

    db.flush()
    _refresh_attendance(db, project_id)
    return created


def _present_character_ids(db: Session, session_id: int) -> set[int]:
    rows = db.scalars(
        select(FightParticipant.character_id)
        .join(Fight, Fight.id == FightParticipant.fight_id)
        .where(Fight.session_id == session_id, FightParticipant.character_id.is_not(None))
    )
    return {int(x) for x in rows if x is not None}


def _refresh_attendance(db: Session, project_id: int) -> None:
    """只自动填/改 source=auto 的行；人工标记（请假/迟到等）一律保留。

    0.2.0：应到 = 该班次日期当天在队的全部队员（不再只看「核心」）。

    一个班次可能匹配到多场 session（例如同一天晚上拆成两段）。这里按
    ``occurrence_id`` 聚合：在场 = 所有匹配 session 参战者的并集，每人只写一行，
    避免同一 ``(occurrence_id, character_id)`` 重复 INSERT 触发唯一约束（500）。
    """
    from .tenure import effective_member_ids

    sessions = list(db.scalars(select(RaidSession).where(
        RaidSession.project_id == project_id, RaidSession.occurrence_id.is_not(None),
    )))
    if not sessions:
        return
    occurrence_ids = {int(sess.occurrence_id) for sess in sessions if sess.occurrence_id is not None}
    if not occurrence_ids:
        return
    occurrence_dates = {
        int(oid): str(occ_date)
        for oid, occ_date in db.execute(
            select(ScheduleOccurrence.id, ScheduleOccurrence.occ_date)
            .where(ScheduleOccurrence.id.in_(occurrence_ids))
        ).all()
    }
    members_by_date = {
        day: effective_member_ids(db, project_id, day) for day in set(occurrence_dates.values())
    }

    sessions_by_occurrence: dict[int, list[RaidSession]] = {}
    for sess in sessions:
        sessions_by_occurrence.setdefault(int(sess.occurrence_id), []).append(sess)

    existing = {
        (int(row.occurrence_id), int(row.character_id)): row
        for row in db.scalars(select(Attendance).where(
            Attendance.occurrence_id.in_(occurrence_ids),
        ))
    }

    for occurrence_id in occurrence_ids:
        members = members_by_date.get(occurrence_dates.get(occurrence_id, ""), set())
        if not members:
            continue
        present: set[int] = set()
        for sess in sessions_by_occurrence.get(occurrence_id, []):
            present.update(_present_character_ids(db, sess.id))
        for cid in members:
            row = existing.get((occurrence_id, cid))
            if row and row.source == "manual":
                continue
            status = "present" if cid in present else "absent"
            if row:
                row.status, row.source, row.updated_at = status, "auto", now_ms()
            else:
                row = Attendance(occurrence_id=occurrence_id, character_id=cid,
                                 status=status, source="auto", updated_at=now_ms())
                db.add(row)
                existing[(occurrence_id, cid)] = row
