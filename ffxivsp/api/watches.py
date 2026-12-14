from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.db import get_db
from ..models import ReportWatch
from ..schemas import WatchBulkIn, WatchIn, WatchOut, WatchPatch
from .deps import audit, current_admin, ensure_project_writable, project_or_404

router = APIRouter(tags=["watches"])


@router.get("/projects/{project_id}/watches", response_model=list[WatchOut])
def list_watches(project_id: int, _: bool = Depends(current_admin),
                 db: Session = Depends(get_db)) -> list[ReportWatch]:
    project_or_404(db, project_id)
    return list(db.scalars(select(ReportWatch).where(ReportWatch.project_id == project_id)
                           .order_by(ReportWatch.id)))


@router.post("/projects/{project_id}/watches", response_model=WatchOut, status_code=201)
def create_watch(project_id: int, body: WatchIn, _: bool = Depends(current_admin),
                 db: Session = Depends(get_db)) -> ReportWatch:
    project = project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    if not body.source_value.strip().isdigit():
        raise HTTPException(status_code=422, detail="目前只支持 FFLogs 用户 ID（数字）")
    row = ReportWatch(project_id=project.id, source_type="user",
                      source_value=body.source_value.strip(), patterns=body.patterns,
                      mode=body.mode, enabled=1 if body.enabled else 0)
    db.add(row)
    db.flush()
    audit(db, "watch.create", "watch", row.id, detail=row.source_value)
    db.commit()
    db.refresh(row)
    return row


@router.post("/projects/{project_id}/watches/bulk", response_model=list[WatchOut],
             status_code=201)
def create_watches_bulk(project_id: int, body: WatchBulkIn, _: bool = Depends(current_admin),
                        db: Session = Depends(get_db)) -> list[ReportWatch]:
    """0.2.0-beta4-B1：一次为项目添加多个 FFLogs 用户监控（每个用户一行）。

    重复的用户 ID 只保留一行；返回按用户顺序排列的监控行。现有单行 CRUD
    （``POST/PATCH/DELETE /watches...``）保持不变，因此一个项目可以同时监控多个用户。
    """
    project = project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    seen: set[str] = set()
    values: list[str] = []
    for raw in body.user_ids:
        value = str(raw).strip()
        if not value.isdigit():
            raise HTTPException(status_code=422, detail="目前只支持 FFLogs 用户 ID（数字）")
        if value in seen:
            continue
        seen.add(value)
        values.append(value)
    rows: list[ReportWatch] = []
    for value in values:
        row = ReportWatch(project_id=project.id, source_type="user", source_value=value,
                          patterns=body.patterns, mode=body.mode,
                          enabled=1 if body.enabled else 0)
        db.add(row)
        rows.append(row)
    db.flush()
    audit(db, "watch.bulk_create", "project", project.id, detail=",".join(values))
    db.commit()
    for row in rows:
        db.refresh(row)
    return rows


@router.patch("/watches/{watch_id}", response_model=WatchOut)
def patch_watch(watch_id: int, body: WatchPatch, _: bool = Depends(current_admin),
                db: Session = Depends(get_db)) -> ReportWatch:
    row = db.get(ReportWatch, watch_id)
    if not row:
        raise HTTPException(status_code=404, detail="监控不存在")
    ensure_project_writable(db, row.project_id)
    if body.patterns is not None:
        row.patterns = body.patterns
    if body.mode is not None:
        row.mode = body.mode
    if body.enabled is not None:
        row.enabled = 1 if body.enabled else 0
    audit(db, "watch.update", "watch", row.id)
    db.commit()
    db.refresh(row)
    return row


@router.delete("/watches/{watch_id}", status_code=204)
def delete_watch(watch_id: int, _: bool = Depends(current_admin), db: Session = Depends(get_db)) -> None:
    row = db.get(ReportWatch, watch_id)
    if not row:
        raise HTTPException(status_code=404, detail="监控不存在")
    ensure_project_writable(db, row.project_id)
    audit(db, "watch.delete", "watch", row.id)
    db.delete(row)
    db.commit()
