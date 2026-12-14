from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ..core.db import get_db
from ..services.backup import dump_full, dump_project, restore
from .deps import audit, current_admin

router = APIRouter(tags=["backup"])


def _json_response(data: dict, filename: str) -> JSONResponse:
    return JSONResponse(
        content=data,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/admin/backup/full")
def backup_full(_: bool = Depends(current_admin), db: Session = Depends(get_db)) -> JSONResponse:
    """全量备份：全部项目 + 系统设置（不含管理员口令）。"""
    data = dump_full(db)
    return _json_response(data, "ffxivstaticparse-full-backup.json")


@router.get("/projects/{project_id}/backup")
def backup_project(project_id: int, _: bool = Depends(current_admin),
                   db: Session = Depends(get_db)) -> JSONResponse:
    """分项目备份：单个项目的数据（不含全局系统设置）。"""
    try:
        data = dump_project(db, project_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _json_response(data, f"ffxivstaticparse-project-{project_id}-backup.json")


@router.post("/admin/backup/restore")
def restore_backup(payload: dict, _: bool = Depends(current_admin),
                   db: Session = Depends(get_db)) -> Response:
    """从备份恢复：全量备份清空重灌；分项目备份作为新项目插入。"""
    try:
        result = restore(db, payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit(db, "backup.restore", "system", detail=result.get("kind"))
    return JSONResponse(content={"ok": True, **result})
