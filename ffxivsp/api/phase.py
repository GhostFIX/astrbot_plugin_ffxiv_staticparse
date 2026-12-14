from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from ..core.db import get_db
from ..services.phase import chosen_summary, phase_stats
from ..services.prefs import get_phase_threshold
from .deps import ensure_project_access, project_or_404

router = APIRouter(tags=["phase"])


@router.get("/projects/{project_id}/phases")
def project_phases(project_id: int, request: Request, db: Session = Depends(get_db)) -> dict:
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    threshold = get_phase_threshold(db, project_id)
    stats = phase_stats(db, project_id, threshold)
    return {
        "phases": stats,
        # 0.1.9：canonical 阶段数（过滤 intermission），绝亚 = 4。
        "phase_count": len(stats),
        "threshold": threshold,
        "phase_threshold": threshold,
        "chosen": chosen_summary(stats, threshold),
    }
