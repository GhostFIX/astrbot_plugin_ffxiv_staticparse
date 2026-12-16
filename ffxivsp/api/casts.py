"""二期施法分析 API：GCD 利用率 / 单技能趋势 / 断档对比 / 爆发药窗口。

全部只读本地 v4 缓存，不做 FFLogs 调用；缓存缺口由补缺任务补齐。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from ..core.db import get_db
from ..services.analysis import (
    collect_pull_casts, gaps_heatmap, phase_gcd_overview, phase_skill_overview,
    potion_overview,
)
from ..services.phase import phase_stats
from .deps import ensure_project_access, project_or_404

router = APIRouter(tags=["casts"])


def _require_phase(db: Session, project_id: int, phase: int) -> int:
    stats = phase_stats(db, project_id)
    if not stats:
        raise HTTPException(status_code=404, detail="该项目还没有阶段数据")
    if not any(int(item["phase"]) == int(phase) for item in stats):
        raise HTTPException(status_code=422, detail="阶段不存在")
    return int(phase)


def _identity_meta(pulls, identity: str) -> dict:
    for pull in pulls:
        meta = pull.identities.get(identity)
        if meta:
            return {
                "name": meta.get("name") or "",
                "job": meta.get("job") or "",
                "position": meta.get("position") or "",
            }
    return {}


@router.get("/projects/{project_id}/casts/gcd")
def get_casts_gcd(project_id: int, request: Request,
                  phase: int = Query(1, ge=1, le=50),
                  identity: str = Query(""),
                  db: Session = Depends(get_db)) -> dict:
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    _require_phase(db, project_id, phase)
    if not identity:
        raise HTTPException(status_code=422, detail="缺少 identity")
    pulls = collect_pull_casts(db, project_id, phase=phase)
    data = phase_gcd_overview(pulls, identity)
    data["player"] = _identity_meta(pulls, identity)
    data["project_name"] = project.name
    data["project_id"] = project_id
    data["phase"] = phase
    return data


@router.get("/projects/{project_id}/casts/skill")
def get_casts_skill(project_id: int, request: Request,
                    phase: int = Query(1, ge=1, le=50),
                    identity: str = Query(""),
                    action_id: int = Query(0),
                    db: Session = Depends(get_db)) -> dict:
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    _require_phase(db, project_id, phase)
    if not identity or not action_id:
        raise HTTPException(status_code=422, detail="缺少 identity / action_id")
    pulls = collect_pull_casts(db, project_id, phase=phase)
    data = phase_skill_overview(pulls, identity, action_id)
    data["player"] = _identity_meta(pulls, identity)
    data["project_name"] = project.name
    data["project_id"] = project_id
    data["phase"] = phase
    return data


@router.get("/projects/{project_id}/casts/gaps")
def get_casts_gaps(project_id: int, request: Request,
                   phase: int = Query(1, ge=1, le=50),
                   db: Session = Depends(get_db)) -> dict:
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    _require_phase(db, project_id, phase)
    pulls = collect_pull_casts(db, project_id, phase=phase)
    data = gaps_heatmap(pulls)
    return {"project_id": project_id, "phase": phase, "data": data}


@router.get("/projects/{project_id}/potions")
def get_potions(project_id: int, request: Request,
                identity: str = Query(""),
                db: Session = Depends(get_db)) -> dict:
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    pulls = collect_pull_casts(db, project_id, phase=None)
    data = potion_overview(pulls)
    if identity:
        data["identities"] = [item for item in data["identities"]
                              if item["identity_key"] == identity]
    return data
