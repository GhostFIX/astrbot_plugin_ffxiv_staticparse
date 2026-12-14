"""0.5.0 日历日备注接口。

* ``GET /projects/{id}/day-notes?start=&end=``：区间内非空备注列表
* ``GET /projects/{id}/day-notes/{day}``：单日备注（不存在时返回空文本 200）
* ``PUT /projects/{id}/day-notes/{day}``：upsert；空文本 = 删除
* ``DELETE /projects/{id}/day-notes/{day}``：删除（幂等，恒 204）

读操作沿用项目访问权限；写操作要求管理员且项目未归档。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from ..core.db import get_db
from ..schemas import DayNoteIn, DayNoteOut
from ..services import day_notes as service
from .deps import (
    audit, current_admin, ensure_project_access, ensure_project_writable, project_or_404,
)

router = APIRouter(tags=["planning"])


def _day_or_422(value: str) -> str:
    try:
        return service.normalize_day(value)
    except service.DayNoteError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/projects/{project_id}/day-notes", response_model=list[DayNoteOut])
def list_project_day_notes(project_id: int, request: Request,
                           start: str | None = None, end: str | None = None,
                           from_: str | None = Query(default=None, alias="from"),
                           to: str | None = Query(default=None),
                           db: Session = Depends(get_db)) -> list[DayNoteOut]:
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    try:
        rows = service.list_notes(
            db, project_id, start=start or from_, end=end or to)
    except service.DayNoteError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return [DayNoteOut(**row) for row in rows]


@router.get("/projects/{project_id}/day-notes/{day}", response_model=DayNoteOut)
def get_project_day_note(project_id: int, day: str, request: Request,
                         db: Session = Depends(get_db)) -> DayNoteOut:
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    value = _day_or_422(day)
    return DayNoteOut(**service.note_payload(
        service.get_note(db, project_id, value), project_id, value))


@router.put("/projects/{project_id}/day-notes/{day}", response_model=DayNoteOut)
def put_project_day_note(project_id: int, day: str, body: DayNoteIn,
                         _: bool = Depends(current_admin),
                         db: Session = Depends(get_db)) -> DayNoteOut:
    project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    value = _day_or_422(day)
    payload = service.put_note(db, project_id, value, body.text)
    audit(db, "calendar.day_note.put", "project", project_id,
          detail=f"{value} len={len(body.text or '')}")
    db.commit()
    return DayNoteOut(**payload)


@router.delete("/projects/{project_id}/day-notes/{day}", status_code=204)
def delete_project_day_note(project_id: int, day: str,
                            _: bool = Depends(current_admin),
                            db: Session = Depends(get_db)) -> Response:
    project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    value = _day_or_422(day)
    service.delete_note(db, project_id, value)
    audit(db, "calendar.day_note.delete", "project", project_id, detail=value)
    db.commit()
    return Response(status_code=204)
