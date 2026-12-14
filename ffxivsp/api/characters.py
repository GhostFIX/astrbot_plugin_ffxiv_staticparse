"""角色 API：0.6.0 起全部按项目作用域。

主接口：``/projects/{project_id}/characters``（GET / POST / PATCH / DELETE）。
兼容接口：``/characters`` 保留一个过渡期，但**必须**显式提供 ``project_id``，
永远不返回跨项目角色；没有 project_id 的旧调用会得到 422。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..core.db import get_db
from ..core.text import display_text, norm_key
from ..models import Character, Project
from ..schemas import CharacterIn, CharacterOut, CharacterPatch
from ..services.project_characters import (
    ProjectCharacterNotFound, ProjectCharacterShared, delete_project_character,
    find_project_character, get_project_character,
)
from .deps import (
    audit, current_admin, ensure_project_writable, project_or_404,
)

router = APIRouter(tags=["characters"])


def _project(db: Session, project_id: int) -> Project:
    return project_or_404(db, int(project_id))


def _create(db: Session, project_id: int, body: CharacterIn) -> Character:
    if body.project_id is not None and int(body.project_id) != int(project_id):
        raise HTTPException(status_code=422, detail="请求项目与角色项目不一致")
    name, server = display_text(body.name), display_text(body.server)
    nn, sn = norm_key(name), norm_key(server)
    if not nn or not sn:
        raise HTTPException(status_code=422, detail="名字与区服不能为空")
    if find_project_character(db, project_id, nn, sn) is not None:
        raise HTTPException(status_code=409, detail="该项目内已存在同名同区服角色")
    row = Character(project_id=int(project_id), name=name, name_norm=nn,
                    server=server, server_norm=sn,
                    job=body.job or None, note=body.note)
    db.add(row)
    db.flush()
    audit(db, "character.create", "character", row.id)
    db.commit()
    db.refresh(row)
    return row


def _patch(db: Session, project_id: int, character_id: int,
           body: CharacterPatch) -> Character:
    try:
        row = get_project_character(db, project_id, character_id)
    except ProjectCharacterNotFound as exc:
        raise HTTPException(status_code=404, detail="角色不存在") from exc
    if body.name is not None:
        row.name = display_text(body.name)
        row.name_norm = norm_key(row.name)
    if body.server is not None:
        row.server = display_text(body.server)
        row.server_norm = norm_key(row.server)
    if body.job is not None:
        row.job = body.job or None
    if body.note is not None:
        row.note = body.note
    dup = db.scalar(select(Character).where(
        Character.project_id == int(project_id),
        Character.name_norm == row.name_norm,
        Character.server_norm == row.server_norm,
        Character.id != row.id,
    ))
    if dup:
        raise HTTPException(status_code=409, detail="该项目内同名同区服的角色已存在")
    audit(db, "character.update", "character", row.id)
    db.commit()
    db.refresh(row)
    return row


def _delete(db: Session, project_id: int, character_id: int) -> None:
    try:
        row = delete_project_character(db, project_id, character_id)
    except ProjectCharacterNotFound as exc:
        raise HTTPException(status_code=404, detail="角色不存在") from exc
    except ProjectCharacterShared as exc:
        raise HTTPException(
            status_code=409,
            detail="该角色仍被其它项目引用，已拒绝跨项目删除") from exc
    audit(db, "character.delete", "character", row.id)
    db.commit()


# ---------------------------------------------------------------- 项目作用域


@router.get("/projects/{project_id}/characters", response_model=list[CharacterOut])
def list_project_characters(
    project_id: int,
    q: str | None = Query(default=None, max_length=80),
    _: bool = Depends(current_admin),
    db: Session = Depends(get_db),
) -> list[Character]:
    _project(db, project_id)
    stmt = (select(Character)
            .where(Character.project_id == int(project_id))
            .order_by(Character.name))
    if q:
        key = norm_key(q)
        stmt = stmt.where(or_(Character.name_norm.contains(key),
                              Character.server_norm.contains(key)))
    return list(db.scalars(stmt))


@router.post("/projects/{project_id}/characters", response_model=CharacterOut,
             status_code=201)
def create_project_character(
    project_id: int,
    body: CharacterIn,
    _: bool = Depends(current_admin),
    db: Session = Depends(get_db),
) -> Character:
    _project(db, project_id)
    ensure_project_writable(db, project_id)
    return _create(db, project_id, body)


@router.patch("/projects/{project_id}/characters/{character_id}",
              response_model=CharacterOut)
def patch_project_character(
    project_id: int,
    character_id: int,
    body: CharacterPatch,
    _: bool = Depends(current_admin),
    db: Session = Depends(get_db),
) -> Character:
    _project(db, project_id)
    ensure_project_writable(db, project_id)
    return _patch(db, project_id, character_id, body)


@router.delete("/projects/{project_id}/characters/{character_id}", status_code=204)
def delete_character(
    project_id: int,
    character_id: int,
    _: bool = Depends(current_admin),
    db: Session = Depends(get_db),
) -> None:
    _project(db, project_id)
    ensure_project_writable(db, project_id)
    _delete(db, project_id, character_id)


# ---------------------------------------------------------------- 过渡期兼容
# 旧客户端仍调用 /characters；这里强制 project_id，且所有查询都带项目过滤。


@router.get("/characters", response_model=list[CharacterOut], deprecated=True)
def list_characters(
    project_id: int = Query(...),
    q: str | None = Query(default=None, max_length=80),
    _: bool = Depends(current_admin),
    db: Session = Depends(get_db),
) -> list[Character]:
    and_project = _project(db, project_id)
    stmt = (select(Character)
            .where(Character.project_id == and_project.id)
            .order_by(Character.name))
    if q:
        key = norm_key(q)
        stmt = stmt.where(or_(Character.name_norm.contains(key),
                              Character.server_norm.contains(key)))
    return list(db.scalars(stmt))


@router.post("/characters", response_model=CharacterOut, status_code=201,
             deprecated=True)
def create_character(
    body: CharacterIn,
    _: bool = Depends(current_admin),
    db: Session = Depends(get_db),
) -> Character:
    if body.project_id is None:
        raise HTTPException(status_code=422,
                            detail="旧接口需要 project_id，请改用项目作用域接口")
    _project(db, body.project_id)
    ensure_project_writable(db, body.project_id)
    return _create(db, body.project_id, body)


@router.patch("/characters/{character_id}", response_model=CharacterOut,
              deprecated=True)
def patch_character(
    character_id: int,
    body: CharacterPatch,
    project_id: int = Query(...),
    _: bool = Depends(current_admin),
    db: Session = Depends(get_db),
) -> Character:
    _project(db, project_id)
    ensure_project_writable(db, project_id)
    return _patch(db, project_id, character_id, body)


@router.delete("/characters/{character_id}", status_code=204, deprecated=True)
def delete_legacy_character(
    character_id: int,
    project_id: int = Query(...),
    _: bool = Depends(current_admin),
    db: Session = Depends(get_db),
) -> None:
    _project(db, project_id)
    ensure_project_writable(db, project_id)
    _delete(db, project_id, character_id)
