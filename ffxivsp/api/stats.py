from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..core.db import get_db
from ..models import Fight, RaidSession, Report, RosterAssignment, ScheduleOccurrence
from ..models import now_ms
from ..services.progress import best_progress
from ..services.tenure import member_count
from .deps import ensure_project_access, project_or_404

router = APIRouter(tags=["stats"])


@router.get("/projects/{project_id}/summary")
def project_summary(project_id: int, request: Request, db: Session = Depends(get_db)) -> dict:
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)

    fights = list(db.scalars(select(Fight).where(
        Fight.project_id == project_id, Fight.is_trash == 0,
    )))
    kills = [f for f in fights if f.is_kill]
    # 0.1.5：fightPercentage 是“剩余 HP %”，最佳进度必须换算成 100 - fight_pct，
    # 并单独给出最远阶段与该阶段 boss 剩余。fight_pct 缺失时为 None（不会退回 boss_pct）。
    progress = best_progress(fights)

    report_count = db.scalar(select(func.count()).select_from(Report).where(Report.project_id == project_id)) or 0
    roster_count = db.scalar(select(func.count(func.distinct(RosterAssignment.character_id)))
                             .where(RosterAssignment.project_id == project_id)) or 0
    # 0.2.0：不再有「核心」，给出今天的在队人数（字段名保留 core_count 以兼容旧前端）。
    members = member_count(db, project_id)
    last_session = db.scalar(select(func.max(RaidSession.end_at))
                             .where(RaidSession.project_id == project_id))
    next_occ = db.scalar(select(ScheduleOccurrence).where(
        ScheduleOccurrence.project_id == project_id,
        ScheduleOccurrence.kind != "canceled",
        ScheduleOccurrence.end_at >= now_ms(),
    ).order_by(ScheduleOccurrence.start_at).limit(1))

    return {
        "project_id": project_id,
        "fight_count": len(fights),
        "kill_count": len(kills),
        "report_count": report_count,
        # 旧字段保留为“最远总进度”的别名，避免旧前端把 fight_pct 当成进度百分比。
        "best_fight_pct": progress["best_total_progress"],
        "best_total_progress": progress["best_total_progress"],
        "furthest_total_progress": progress["best_total_progress"],
        "best_fight_at": progress["best_fight_at"],
        "furthest_phase": progress["furthest_phase"],
        "boss_remaining": progress["boss_remaining"],
        "first_kill_at": min((f.start_at for f in kills), default=None),
        "fastest_kill_ms": min((int(f.dur_ms) for f in kills if f.dur_ms is not None), default=None),
        "last_session_at": last_session,
        "roster_count": roster_count,
        "member_count": members,
        "core_count": members,
        "next_occurrence_at": next_occ.start_at if next_occ else None,
        "next_occurrence_kind": next_occ.kind if next_occ else None,
    }
