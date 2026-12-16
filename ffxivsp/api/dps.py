"""0.2.0 DPS 视图 API。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.db import get_db
from ..models import Fight, FightPhaseDps, Report
from ..schemas import DpsCastsIn, DpsSyncIn
from ..services.dps import (
    METRICS, aggregate, group_cast_rows_by_fight, group_missing_by_fight,
    missing_cast_rows, missing_windows, usable_windows,
)
from ..services.encounters import project_encounter_fields
from ..services.fflogs import make_client
from ..services.phase import phase_stats
from ..services.prefs import get_dps_metric
from ..services.tasks import (
    get_job, list_jobs, start_dps_casts_job, start_dps_sync_job,
)
from .deps import (
    current_admin, ensure_project_access, ensure_project_writable, project_or_404,
)

router = APIRouter(tags=["dps"])


def _running_job(project_id: int, *kinds: str) -> dict | None:
    wanted = set(kinds)
    return next((job for job in list_jobs()
                 if job.get("kind") in wanted
                 and int(job.get("project_id") or 0) == project_id
                 and job.get("status") == "running"), None)


def _points_precheck(db: Session, planned_calls: int,
                     points_per_call: float = 1.5) -> None:
    """开任务前检查账户点数；拿不到 rateLimit 时不阻塞（后台仍会处理 429）。"""
    if planned_calls <= 0:
        return
    try:
        client = make_client(None, db)
        info = client.rate_limit()
    except Exception:
        return
    try:
        limit = int(info.get("limitPerHour") or 3600)
        spent = float(info.get("pointsSpentThisHour") or 0)
    except (TypeError, ValueError):
        return
    needed = planned_calls * points_per_call
    if limit > 0 and spent + needed > limit * 0.8:
        raise HTTPException(
            status_code=409,
            detail=(f"本小时已用 {spent:.0f}/{limit} 点，本次预计 {needed:.1f} 点；"
                    "剩余额度不足（保留 20% 给导入/预览），请稍后再试"),
        )


def _phase_entries(db: Session, project_id: int) -> list[dict]:
    """canonical 阶段（和进度页 /phases 同口径），不显示 Boss 名。"""
    stats = phase_stats(db, project_id)
    if not stats:
        return [{"phase": i, "phase_label": f"P{i}", "phase_name": None}
                for i in range(1, 8)]
    return [{"phase": int(item["phase"]), "phase_label": f"P{int(item['phase'])}",
             "phase_name": None} for item in stats]


@router.get("/projects/{project_id}/dps")
def get_dps(project_id: int, request: Request, phase: int = Query(1, ge=1, le=50),
            metric: str = Query(""), actor_id: int | None = None,
            identity: str | None = None, range: str = Query("all"),
            db: Session = Depends(get_db)) -> dict:
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    if not metric:
        # 未显式指定：回落到项目默认口径（未设置 = ndps）。
        metric = get_dps_metric(db, project_id)
    if metric not in METRICS:
        raise HTTPException(status_code=422, detail="口径不合法")
    range_code = str(range or "all")
    if range_code not in ("all", "week", "2weeks", "30d"):
        raise HTTPException(status_code=422,
                            detail="时间范围必须是：all / week / 2weeks / 30d")
    phases = _phase_entries(db, project_id)
    if not any(item["phase"] == phase for item in phases):
        phase = phases[0]["phase"]
    data = aggregate(project_id, phase, metric=metric, actor_id=actor_id,
                     identity=identity, db=db, range_code=range_code)
    fights = list(db.scalars(
        select(Fight).where(Fight.project_id == project_id, Fight.is_trash == 0)
        .order_by(Fight.start_at.desc(), Fight.id.desc())
    ))
    cached_rows = list(db.scalars(
        select(FightPhaseDps).where(FightPhaseDps.fight_id.in_(
            [int(f.id) for f in fights] or [-1]))
    ))
    reports = {int(report.id): report for report in db.scalars(
        select(Report).where(Report.project_id == project_id)
    )}
    fight_report = {int(fight.id): int(fight.report_id) for fight in fights}
    cached = set()
    for row in cached_rows:
        revision = reports.get(fight_report.get(int(row.fight_id), 0))
        if (revision is None or row.report_revision is None
                or int(row.report_revision) == int(revision.revision or 0)):
            cached.add((int(row.fight_id), int(row.phase)))
    phase_stats = []
    for item in phases:
        completed = sum(1 for fight in fights
                        for window in usable_windows(fight)
                        if window.phase == item["phase"])
        hit = sum(1 for fight in fights if (int(fight.id), item["phase"]) in cached)
        phase_stats.append({**item, "completed": completed, "cached": hit,
                            "missing": max(0, completed - hit)})
    current = next((item for item in phase_stats if item["phase"] == phase), phase_stats[0])
    encounter = project_encounter_fields(db, project)
    running = _running_job(project_id, "dps_sync", "dps_casts")
    return {
        **data,
        "project_name": project.name,
        # 生效的项目默认口径，供前端初始化口径选择器。
        "dps_metric": get_dps_metric(db, project_id),
        "phase_label": current.get("phase_label"),
        "phase_name": current.get("phase_name"),
        "phases": phase_stats,
        "phase_completed": current.get("completed", 0),
        "phase_cached": current.get("cached", 0),
        "phase_missing": current.get("missing", 0),
        "duty_level": encounter.get("duty_level"),
        "duty_level_auto": encounter.get("duty_level_auto"),
        "duty_level_custom": encounter.get("duty_level_custom"),
        "encounter_display": encounter.get("encounter_display"),
        "job": running,
    }


@router.post("/projects/{project_id}/dps/sync")
def sync_dps(project_id: int, body: DpsSyncIn,
             _: bool = Depends(current_admin), db: Session = Depends(get_db)) -> dict:
    project = project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    running = _running_job(project_id, "dps_sync")
    if running:
        raise HTTPException(status_code=409, detail="该项目已有 DPS 补缺任务在运行")
    missing = missing_windows(db, project_id, phase=body.phase)
    if not missing:
        return {"ok": True, "filled": 0, "rest": 0, "job": None,
                "message": "没有缺失的 DPS 缓存"}
    groups = group_missing_by_fight(missing)
    take = groups[:max(1, min(200, int(body.limit or 50)))]
    planned_calls = sum(len(windows) for _, windows in take)
    # DPS 表 ~1.5 点/窗口；include_casts 另拉 events 流，约 +3 点/窗口。
    per_call = 1.5 + (3.0 if body.include_casts else 0.0)
    _points_precheck(db, planned_calls, points_per_call=per_call)
    job = start_dps_sync_job(project_id, phase=body.phase, limit=body.limit,
                             include_casts=body.include_casts)
    return {"ok": True, "job": job, "missing": len(missing), "pulls": len(groups),
            "planned_calls": planned_calls}


@router.post("/projects/{project_id}/dps/casts")
def sync_dps_casts(project_id: int, body: DpsCastsIn,
                   _: bool = Depends(current_admin),
                   db: Session = Depends(get_db)) -> dict:
    project = project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    if _running_job(project_id, "dps_casts"):
        raise HTTPException(status_code=409, detail="该项目已有施法数据任务在运行")
    missing = missing_cast_rows(db, project_id, phase=body.phase)
    if not missing:
        return {"ok": True, "filled": 0, "rest": 0, "job": None,
                "message": "没有需要补拉的施法数据"}
    groups = group_cast_rows_by_fight(missing)
    take = groups[:max(1, min(200, int(body.limit or 50)))]
    planned_calls = sum(len(rows) for _, rows in take)
    # events 流比 tables 贵：约 3 点/阶段行（分页另计）。
    _points_precheck(db, planned_calls, points_per_call=3.0)
    job = start_dps_casts_job(project_id, phase=body.phase, limit=body.limit)
    return {"ok": True, "job": job, "missing": len(missing), "pulls": len(groups),
            "planned_calls": planned_calls}


@router.get("/projects/{project_id}/dps/jobs/{job_id}")
def dps_job(project_id: int, job_id: str,
            _: bool = Depends(current_admin), db: Session = Depends(get_db)) -> dict:
    project_or_404(db, project_id)
    job = get_job(job_id)
    if not job or int(job.get("project_id") or 0) != project_id:
        raise HTTPException(status_code=404, detail="任务不存在")
    return job
