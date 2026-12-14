from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ..services.tasks import get_job, list_jobs
from .deps import current_admin

router = APIRouter(tags=["jobs"])


@router.get("/jobs")
def jobs(_: bool = Depends(current_admin)) -> list[dict]:
    return list_jobs()


@router.get("/jobs/{job_id}")
def job(job_id: str, _: bool = Depends(current_admin)) -> dict:
    data = get_job(job_id)
    if not data:
        raise HTTPException(status_code=404, detail="任务不存在")
    return data
