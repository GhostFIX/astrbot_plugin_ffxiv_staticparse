"""P0/0.5.0 计划核心接口：名册安排 / 排班版本 / 交接班。

路由约定（全部挂在 ``/api/v1``）：

* ``GET|POST /projects/{id}/assignments``、``PATCH|DELETE /assignments/{id}``
* ``GET|POST /projects/{id}/schedule-versions``、
  ``PATCH|DELETE /schedule-versions/{id}``
* ``PUT /occurrences/{id}/handover``

0.5.0：班次锁定已移除（``/occurrences/{id}/lock`` 与
``/projects/{id}/weeks/{week_start}/lock`` 不再注册）；名册身份 CRUD 也不再暴露，
assignment 是唯一物理名册。

写操作只允许管理员；读操作沿用项目访问权限（public / 口令 / 仅管理员）。
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from ..core.db import get_db
from ..core.timeutil import parse_date
from ..models import ScheduleOccurrence, ScheduleVersion, now_ms
from ..schemas import (
    AssignmentCleanupIn, AssignmentCleanupOut, AssignmentDuplicatePreviewOut,
    AssignmentIn, AssignmentOut, AssignmentPatch, HandoverIn,
    OccurrenceOut, ScheduleVersionIn, ScheduleVersionOut,
    ScheduleVersionPatch,
)
from ..services import attendance as att
from ..services.assignment_cleanup import cleanup_disabled, preview_duplicates
from ..services.assignments import (
    AssignmentError, AssignmentNotFound, assignment_payload, create_assignment,
    delete_assignment, get_assignment, list_assignments, normalize_day,
    update_assignment,
)
from ..services.members import MemberError, MemberNotFound
from ..services.schedule import regenerate_range
from ..services.schedule_versions import (
    VersionError, create_version, delete_version, list_versions, update_version,
    version_payload,
)
from .deps import (
    audit, current_admin, ensure_project_access, ensure_project_writable, project_or_404,
)

router = APIRouter(tags=["planning"])


def _occurrence_or_404(db: Session, occurrence_id: int) -> ScheduleOccurrence:
    occ = db.get(ScheduleOccurrence, int(occurrence_id))
    if not occ:
        raise HTTPException(status_code=404, detail="班次不存在")
    return occ


def _occurrence_out(db: Session, occ: ScheduleOccurrence) -> OccurrenceOut:
    view = att.occurrence_views(db, occ.project_id, [occ])[0]
    return OccurrenceOut(**view)


# ---------------------------------------------------------------- 手动名册安排


@router.get("/projects/{project_id}/assignments", response_model=list[AssignmentOut])
def list_project_assignments(project_id: int, request: Request,
                             day: str | None = None,
                             db: Session = Depends(get_db)) -> list[AssignmentOut]:
    """项目的手动安排；``?day=YYYY-MM-DD`` 只返回覆盖当天的行（闭区间）。"""
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    if day is not None:
        try:
            day = normalize_day(day, field="日期")
        except AssignmentError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    return [AssignmentOut(**row)
            for row in list_assignments(db, project_id, day=day)]


@router.post("/projects/{project_id}/assignments", response_model=AssignmentOut,
             status_code=201)
def create_project_assignment(project_id: int, body: AssignmentIn,
                              _: bool = Depends(current_admin),
                              db: Session = Depends(get_db)) -> AssignmentOut:
    """新建名册安排；``job`` 必填，来源成员（assignment / 旧 identity）必须一致。"""
    project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    try:
        row = create_assignment(
            db, project_id, character_id=body.character_id,
            assignment_id=body.assignment_id,
            job=body.job, position=body.position, kind=body.kind,
            starts_on=body.starts_on, ends_on=body.ends_on,
            owner_character_id=body.owner_character_id, note=body.note,
        )
        payload = assignment_payload(db, int(row.id))
    except MemberNotFound as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (AssignmentError, MemberError) as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit(db, "roster.assignment.create", "project", project_id,
          detail=f"assignment={row.id} kinds={row.kind}")
    db.commit()
    return AssignmentOut(**payload)


@router.patch("/assignments/{assignment_id}", response_model=AssignmentOut)
def patch_assignment(assignment_id: int, body: AssignmentPatch,
                     _: bool = Depends(current_admin),
                     db: Session = Depends(get_db)) -> AssignmentOut:
    """部分更新安排；``ends_on`` / ``owner_character_id`` / ``note`` 可显式清空。"""
    try:
        assignment = get_assignment(db, assignment_id)
    except AssignmentNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    ensure_project_writable(db, int(assignment.project_id))
    try:
        update_assignment(db, assignment, fields=body.model_dump(exclude_unset=True))
        payload = assignment_payload(db, int(assignment.id))
    except MemberNotFound as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (AssignmentError, MemberError) as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit(db, "roster.assignment.update", "project", int(assignment.project_id),
          detail=f"assignment={assignment.id}")
    db.commit()
    return AssignmentOut(**payload)


@router.delete("/assignments/{assignment_id}", status_code=204)
def delete_project_assignment(assignment_id: int,
                              _: bool = Depends(current_admin),
                              db: Session = Depends(get_db)) -> Response:
    try:
        assignment = get_assignment(db, assignment_id)
    except AssignmentNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    project_id = int(assignment.project_id)
    ensure_project_writable(db, project_id)
    delete_assignment(db, assignment)
    audit(db, "roster.assignment.delete", "project", project_id,
          detail=str(assignment_id))
    db.commit()
    return Response(status_code=204)


# ---------------------------------------------------------------- 数据质量：重复安排


@router.get("/projects/{project_id}/data-quality/assignments",
            response_model=AssignmentDuplicatePreviewOut)
def preview_assignment_duplicates(project_id: int,
                                  _: bool = Depends(current_admin),
                                  db: Session = Depends(get_db)
                                  ) -> AssignmentDuplicatePreviewOut:
    """数据质量预览：返回完全重复与同位置开放安排的候选，只读。

    * 完全重复：角色、职业、位置、起止日期与安排类型都相同；
    * 同位置开放安排：同角色、同位置的未结束常规安排。同职业只是建议人工核对，
      不同职业属于正常换职业，都不会被自动处理；
    * 本接口不写库，不会删除、关闭或合并任何安排；返回结果里的清理开关始终为
      关闭状态，并带中文提示。
    """
    project_or_404(db, project_id)
    return AssignmentDuplicatePreviewOut(**preview_duplicates(db, project_id))


@router.post("/projects/{project_id}/data-quality/assignments/cleanup",
             response_model=AssignmentCleanupOut)
def cleanup_assignment_duplicates(project_id: int,
                                  body: AssignmentCleanupIn | None = None,
                                  _: bool = Depends(current_admin),
                                  db: Session = Depends(get_db)
                                  ) -> AssignmentCleanupOut:
    """数据质量清理入口：**只返回提示，不执行任何写操作**。

    重复安排现在只做提示：本接口不会合并、关闭或删除任何安排，已有重复记录
    保持原样。请求体保留兼容旧客户端，但内容会被忽略；响应里清理开关为关闭
    状态并带中文提示。项目已结束时仍按统一规则返回 409。
    """
    project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    # 0.5.0：清理动作下线（只读）。不写库、不提交事务。
    return AssignmentCleanupOut(**cleanup_disabled(db, project_id))


# ---------------------------------------------------------------- 排班版本


def _range_end(value: str | None) -> date:
    return parse_date(value) if value else date.max


def _resync_versions(db: Session, project_id: int, start: date, end: date) -> None:
    """版本规则变化后重建受影响区间内未执行的计划班次。"""
    if start > end:
        return
    regenerate_range(db, project_id, start, end)


@router.get("/projects/{project_id}/schedule-versions",
            response_model=list[ScheduleVersionOut])
def list_schedule_versions(project_id: int, request: Request,
                           db: Session = Depends(get_db)) -> list[ScheduleVersionOut]:
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    return [ScheduleVersionOut(**row) for row in list_versions(db, project_id)]


@router.post("/projects/{project_id}/schedule-versions",
             response_model=ScheduleVersionOut, status_code=201)
def create_schedule_version(project_id: int, body: ScheduleVersionIn,
                            _: bool = Depends(current_admin),
                            db: Session = Depends(get_db)) -> ScheduleVersionOut:
    """新建排班版本；规则变化后按受影响区间重建未执行的计划班次。"""
    project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    try:
        version = create_version(
            db, project_id, label=body.label, starts_on=body.starts_on,
            ends_on=body.ends_on, rules=body.rules,
        )
        _resync_versions(db, project_id, parse_date(version.starts_on),
                         _range_end(version.ends_on))
        payload = version_payload(db, version)
    except VersionError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit(db, "schedule.version.create", "project", project_id,
          detail=f"version={version.id} {version.starts_on}~{version.ends_on or '-'}")
    db.commit()
    return ScheduleVersionOut(**payload)


@router.patch("/schedule-versions/{version_id}", response_model=ScheduleVersionOut)
def patch_schedule_version(version_id: int, body: ScheduleVersionPatch,
                           _: bool = Depends(current_admin),
                           db: Session = Depends(get_db)) -> ScheduleVersionOut:
    """部分更新版本；``rules`` 出现即整体替换。规则变化后重建受影响区间。"""
    version = db.get(ScheduleVersion, int(version_id))
    if version is None:
        raise HTTPException(status_code=404, detail="排班版本不存在")
    project_id = int(version.project_id)
    ensure_project_writable(db, project_id)
    old_start = parse_date(version.starts_on)
    old_end = _range_end(version.ends_on)
    try:
        update_version(db, version, fields=body.model_dump(exclude_unset=True))
        new_start = parse_date(version.starts_on)
        new_end = _range_end(version.ends_on)
        _resync_versions(db, project_id, min(old_start, new_start),
                         max(old_end, new_end))
        payload = version_payload(db, version)
    except VersionError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit(db, "schedule.version.update", "project", project_id,
          detail=f"version={version.id}")
    db.commit()
    return ScheduleVersionOut(**payload)


@router.delete("/schedule-versions/{version_id}", status_code=204)
def delete_schedule_version(version_id: int, _: bool = Depends(current_admin),
                            db: Session = Depends(get_db)) -> Response:
    version = db.get(ScheduleVersion, int(version_id))
    if version is None:
        raise HTTPException(status_code=404, detail="排班版本不存在")
    project_id = int(version.project_id)
    ensure_project_writable(db, project_id)
    start, end = parse_date(version.starts_on), _range_end(version.ends_on)
    delete_version(db, version)
    _resync_versions(db, project_id, start, end)
    audit(db, "schedule.version.delete", "project", project_id,
          detail=str(version_id))
    db.commit()
    return Response(status_code=204)


# ---------------------------------------------------------------- 交接班 / 锁定


@router.put("/occurrences/{occurrence_id}/handover", response_model=OccurrenceOut)
def set_occurrence_handover(occurrence_id: int, body: HandoverIn,
                            _: bool = Depends(current_admin),
                            db: Session = Depends(get_db)) -> OccurrenceOut:
    """设置 / 取消交接班标记；只影响候选与自动缺席口径，不改变满编 8 人。"""
    occ = _occurrence_or_404(db, occurrence_id)
    ensure_project_writable(db, int(occ.project_id))
    occ.handover = bool(body.handover)
    occ.updated_at = now_ms()
    db.flush()
    audit(db, "occurrence.handover", "occurrence", int(occ.id),
          detail="1" if occ.handover else "0")
    db.commit()
    return _occurrence_out(db, occ)


