from __future__ import annotations

import re
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..core.db import get_db
from ..core.timeutil import TZ, combine, local_date, parse_date, to_ms
from ..models import Attendance, ScheduleOccurrence
from ..models import now_ms
from ..schemas import (
    AttendanceOut, OccurrenceActionIn, OccurrenceAdjustIn, OccurrenceBackfillIn,
    OccurrenceBackfillOut, OccurrenceConfirmIn, OccurrenceConfirmOut, OccurrenceCreateIn,
    OccurrenceDetailOut, OccurrenceMatchOut, OccurrenceOut, OccurrenceResetIn, RuleOut,
    RosterItemOut, RulesPutIn, WeekRegenerateIn, WeekRegenerateOut,
)
from ..services import attendance as att
from ..services.coverage import position_table
from ..services.lifecycle import hidden_occurrence_ids
from ..services.roster import roster_payload
from ..services.schedule import (
    delete_unexecuted_plans, generate_historical, normalize_week_start, regenerate_week,
)
from ..services.schedule_versions import (
    effective_rules_payload, set_effective_rules,
)
from ..services.sessionizer import rebuild_sessions
from ..services.tenure import effective_identity_ids
from .deps import (
    audit, current_admin, ensure_project_access, ensure_project_writable, project_or_404,
)

router = APIRouter(tags=["schedule"])


def _normalize_week(value: str | None) -> str | None:
    """查询参数 / 请求体里的 week 归一化到周一；非法日期 422。"""
    if value is None or not str(value).strip():
        return None
    try:
        return normalize_week_start(str(value).strip())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="周起始日期需要合法的 YYYY-MM-DD 日期") from exc


def _resolve_week(query_week: str | None, body_week: str | None) -> str | None:
    """``?week=`` 与请求体 ``week_start`` 只允许出现一种或两者一致。"""
    from_query = _normalize_week(query_week)
    from_body = _normalize_week(body_week)
    if from_query and from_body and from_query != from_body:
        raise HTTPException(status_code=422, detail="两处填写的周起始日期不一致")
    return from_query or from_body


def _ensure_unlocked(db: Session, occ: ScheduleOccurrence) -> None:
    """0.5.0：班次锁定已移除，写入口不再被锁定拦截（保留空函数减少改动）。"""
    return None


@router.get("/projects/{project_id}/schedule/rules", response_model=list[RuleOut])
def list_rules(project_id: int, request: Request, week: str | None = None,
               db: Session = Depends(get_db)) -> list[RuleOut]:
    """规则列表（0.5.0：只读兼容接口，数据来自排班版本）。

    * 不带 ``week``：返回项目**基线版本**的规则（旧的「全局默认」语义）。
    * 带 ``week=YYYY-MM-DD``：返回该周界版本规则；没有周界版本时返回空列表
      （前端应改用 ``GET /schedule-versions``）。
    * 旧 ``schedule_rule`` 表保留为只读历史，不再参与生成。
    """
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    week_start = _normalize_week(week)
    return [RuleOut(**row) for row in
            effective_rules_payload(db, project_id, week_start)]


@router.put("/projects/{project_id}/schedule/rules", response_model=list[RuleOut])
def put_rules(project_id: int, body: RulesPutIn, week: str | None = None,
              _: bool = Depends(current_admin), db: Session = Depends(get_db)) -> list[RuleOut]:
    """兼容写入口：把规则写进排班版本（不写旧 ``schedule_rule``）。

    0.5.0 起排班只由版本生成；本接口保留给旧客户端：

    * ``?week=`` / ``body.week_start``：写该周的周界版本（周一 .. 周日）；
      空数组 = 删除该周界版本，回落到基线 / 其它覆盖版本；
    * 都不传：写项目基线版本（Day1 .. open）；规则变化后按受影响区间重建
      未执行的计划班次。
    """
    project = project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    target_week = _resolve_week(week, body.week_start)
    try:
        set_effective_rules(db, project_id, body.rules, week_start=target_week)
        db.flush()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if target_week is None:
        removed = delete_unexecuted_plans(db, project_id, start_at=now_ms())
        added = int(generate_historical(db, project_id).get("added") or 0)
    else:
        result = regenerate_week(db, project_id, target_week)
        removed = int(result["removed"])
        added = int(result["added"])
    audit(db, "schedule.rules", "project", project_id,
          detail=f"week={target_week or 'baseline'} rules={len(body.rules)} "
                 f"added={added} removed={removed}")
    db.commit()
    return [RuleOut(**row) for row in effective_rules_payload(db, project_id, target_week)]


@router.post("/projects/{project_id}/schedule/regenerate", response_model=WeekRegenerateOut)
def regenerate_schedule_week(project_id: int, week: str | None = None,
                             body: WeekRegenerateIn | None = None,
                             _: bool = Depends(current_admin),
                             db: Session = Depends(get_db)) -> WeekRegenerateOut:
    """按周重建：只更新 / 删除该周未执行的计划，实际班次与其他周不动。"""
    project = project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    target_week = _resolve_week(week, body.week_start if body else None)
    if target_week is None:
        raise HTTPException(status_code=422, detail="请指定要重建的周")
    result = regenerate_week(db, project_id, target_week)
    audit(db, "schedule.regenerate", "project", project_id,
          detail=f"week={target_week} added={result['added']} removed={result['removed']}")
    db.commit()
    return WeekRegenerateOut(**result)



@router.post("/projects/{project_id}/backfill", response_model=OccurrenceBackfillOut)
def backfill_occurrences(project_id: int, body: OccurrenceBackfillIn | None = None,
                         _: bool = Depends(current_admin),
                         db: Session = Depends(get_db)) -> OccurrenceBackfillOut:
    """0.1.8 手动补齐历史班次；``dry_run=true`` 只预览不写库，结束后只读拦截。"""
    project = project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    body = body or OccurrenceBackfillIn()
    try:
        start = parse_date(body.from_) if body.from_ else None
        end = parse_date(body.to) if body.to else None
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="开始 / 结束日期需要合法的 YYYY-MM-DD 日期") from exc
    if start and end and start > end:
        raise HTTPException(status_code=422, detail="开始日期不能晚于结束日期")
    result = generate_historical(db, project_id, start_day=start, end_day=end,
                                 dry_run=body.dry_run)
    if not body.dry_run:
        audit(db, "occurrence.backfill", "project", project_id, detail=str(result["added"]))
        db.commit()
    return OccurrenceBackfillOut(
        added=result["added"], dates=result["dates"], dry_run=result["dry_run"],
        from_=result["from"], to=result["to"],
    )


@router.get("/projects/{project_id}/occurrences", response_model=list[OccurrenceOut])
def list_occurrences(project_id: int, request: Request, start: int | None = None, end: int | None = None,
                     db: Session = Depends(get_db)) -> list[OccurrenceOut]:
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    return _occurrences(db, project_id, start, end)


_TIME_ONLY = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")


def _coerce_ms(value, day_hint: str | None, *, label: str) -> int | None:
    """把毫秒时间戳 / HH:MM / ISO 时间统一成 UTC 毫秒；空值返回 None。"""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{label}需要毫秒时间戳、HH:MM 或 ISO 时间")
    if isinstance(value, int):
        if value <= 0:
            raise ValueError(f"{label}必须是正数毫秒时间戳")
        return value
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    match = _TIME_ONLY.fullmatch(text)
    if match:
        hour = int(match.group(1))
        minute = int(match.group(2))
        second = int(match.group(3) or 0)
        if hour > 23 or minute > 59 or second > 59:
            raise ValueError(f"{label}的时分秒不合法")
        day = day_hint or local_date(now_ms())
        return combine(day, hour * 60 + minute) + second * 1000
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{label}需要毫秒时间戳、HH:MM 或 ISO 时间") from exc
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=TZ)
    return to_ms(moment)


def _date_hint(body: OccurrenceCreateIn) -> str | None:
    text = body.date or body.occ_date
    if not text:
        return None
    try:
        parse_date(text)
    except ValueError as exc:
        raise ValueError("日期需要合法的 YYYY-MM-DD 格式") from exc
    return text


def _extra_input(body: OccurrenceActionIn | OccurrenceCreateIn) -> tuple[int, int, str | None]:
    """解析「临时加练」的两种载荷，返回 (start_at, end_at, note)。"""
    if isinstance(body, OccurrenceActionIn):
        if body.action != "extra":
            raise ValueError("该接口只用于创建加练")
        if body.start_at is None or body.end_at is None:
            raise ValueError("请填写加练的开始时间和结束时间")
        if body.end_at <= body.start_at:
            raise ValueError("加练的结束时间必须晚于开始时间")
        return body.start_at, body.end_at, body.note

    day_hint = _date_hint(body)
    start_at = body.start_at if body.start_at is not None else _coerce_ms(
        body.start, day_hint, label="开始时间")
    if start_at is None:
        raise ValueError("请填写加练的开始时间")
    if body.end_at is not None:
        end_at = body.end_at
    elif body.end is not None:
        end_at = _coerce_ms(body.end, day_hint or local_date(start_at), label="结束时间")
    elif body.duration_minutes:
        end_at = start_at + body.duration_minutes * 60_000
    else:
        raise ValueError("请填写结束时间或时长")
    if end_at is None or end_at <= start_at:
        raise ValueError("加练的结束时间必须晚于开始时间")
    return start_at, end_at, body.note


@router.post("/projects/{project_id}/occurrences", response_model=OccurrenceOut, status_code=201)
def create_extra_occurrence(project_id: int, body: OccurrenceActionIn | OccurrenceCreateIn,
                            _: bool = Depends(current_admin), db: Session = Depends(get_db)) -> OccurrenceOut:
    """创建临时加练。

    兼容两种载荷（0.2.0-beta4）：

    * 旧：``{"action": "extra", "start_at": <毫秒>, "end_at": <毫秒>}``
    * 新：``{"date": "YYYY-MM-DD", "start": "21:00", "end": "22:00", "kind": "extra"}``
      （``start`` / ``end`` 也可以是毫秒或 ISO；也支持 ``duration_minutes``）
    """
    project = project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    try:
        start_at, end_at, note = _extra_input(body)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    occ = ScheduleOccurrence(project_id=project.id, occ_date=local_date(start_at),
                             start_at=start_at, end_at=end_at, kind="extra",
                             note=None, updated_at=now_ms())
    db.add(occ)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409,
                            detail="该时间已有其他班次：请先调整/取消冲突班次，或换一个时间") from exc
    if note:
        from ..services.day_notes import put_note

        put_note(db, project.id, occ.occ_date, note)
    rebuild_sessions(db, project.id)
    audit(db, "occurrence.extra", "occurrence", occ.id)
    db.commit()
    return _occurrence_out(db, occ)


@router.post("/occurrences/{occurrence_id}/actions", response_model=OccurrenceOut)
def occurrence_action(occurrence_id: int, body: OccurrenceActionIn,
                      _: bool = Depends(current_admin), db: Session = Depends(get_db)) -> OccurrenceOut:
    occ = db.get(ScheduleOccurrence, occurrence_id)
    if not occ:
        raise HTTPException(status_code=404, detail="班次不存在")
    ensure_project_writable(db, occ.project_id)
    _ensure_unlocked(db, occ)

    if body.action == "confirm":
        occ.kind = "confirmed"
    elif body.action == "cancel":
        occ.kind = "canceled"
    elif body.action == "reschedule":
        if body.start_at is None or body.end_at is None:
            raise HTTPException(status_code=422, detail="调班需要新的开始时间和结束时间")
        att.remember_original_times(db, occ)
        if occ.moved_from_start is None:
            occ.moved_from_start, occ.moved_from_end = occ.start_at, occ.end_at
        occ.start_at, occ.end_at = body.start_at, body.end_at
        occ.occ_date = local_date(body.start_at)
        occ.kind = "rescheduled"
    elif body.action == "extra":
        if body.start_at is None or body.end_at is None:
            raise HTTPException(status_code=422, detail="加练需要开始时间和结束时间")
        occ = ScheduleOccurrence(project_id=occ.project_id, occ_date=local_date(body.start_at),
                                 start_at=body.start_at, end_at=body.end_at, kind="extra",
                                 note=None, updated_at=now_ms())
        db.add(occ)
    elif body.action == "leave":
        if body.character_id is None:
            raise HTTPException(status_code=422, detail="请假需要选择角色")
        row = db.scalar(select(Attendance).where(
            Attendance.occurrence_id == occ.id, Attendance.character_id == body.character_id))
        if row:
            row.status, row.source, row.note, row.updated_at = "leave", "manual", body.note, now_ms()
        else:
            db.add(Attendance(occurrence_id=occ.id, character_id=body.character_id,
                              status="leave", source="manual", note=body.note, updated_at=now_ms()))

    if body.note and body.action not in ("leave",):
        # 0.5.0：备注写日历日备注，不写 schedule_occurrence.note。
        from ..services.day_notes import put_note

        put_note(db, occ.project_id, occ.occ_date, body.note)
    occ.updated_at = now_ms()
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409,
                            detail="该时间已有其他班次：请先调整/取消冲突班次，或换一个时间") from exc
    rebuild_sessions(db, occ.project_id)
    audit(db, f"occurrence.{body.action}", "occurrence", occ.id)
    db.commit()
    return _occurrence_out(db, occ)


# ---------------------------------------------------------------- 0.1.4 出勤确认

@router.get("/occurrences/{occurrence_id}", response_model=OccurrenceDetailOut)
def get_occurrence(occurrence_id: int, request: Request, db: Session = Depends(get_db)) -> OccurrenceDetailOut:
    """班次详情：出勤计数 + 名册 + 已确认出勤 + 匹配到的实际场次。"""
    occ = _occurrence_or_404(db, occurrence_id)
    project = project_or_404(db, occ.project_id)
    ensure_project_access(request, db, project)
    return _occurrence_detail(db, occ)


@router.delete("/occurrences/{occurrence_id}", status_code=204)
def delete_occurrence(occurrence_id: int, _: bool = Depends(current_admin),
                      db: Session = Depends(get_db)) -> Response:
    """删除临时加练（kind=extra）。

    0.2.0-beta4-A：加练是手动创建的临时班次，允许整条删除；周规则生成的
    计划班次 / 已确认 / 调班仍只能调整或取消，不能删除。
    """
    occ = _occurrence_or_404(db, occurrence_id)
    ensure_project_writable(db, occ.project_id)
    _ensure_unlocked(db, occ)
    if occ.kind != "extra":
        raise HTTPException(status_code=422, detail="只有临时加练可以删除")
    project_id = int(occ.project_id)
    db.delete(occ)
    db.flush()
    rebuild_sessions(db, project_id)
    audit(db, "occurrence.delete", "occurrence", occurrence_id)
    db.commit()
    return Response(status_code=204)


@router.post("/occurrences/{occurrence_id}/confirm", response_model=OccurrenceConfirmOut)
def confirm_occurrence(occurrence_id: int, body: OccurrenceConfirmIn,
                       _: bool = Depends(current_admin),
                       db: Session = Depends(get_db)) -> OccurrenceConfirmOut:
    """确认出勤：填写应到、实到、请假人员（请假的人必须同时是应到）。"""
    occ = _occurrence_or_404(db, occurrence_id)
    ensure_project_writable(db, occ.project_id)
    _ensure_unlocked(db, occ)
    if occ.kind == "canceled":
        raise HTTPException(status_code=422, detail="已取消的班次不能确认出勤")
    try:
        rows = att.confirm_occurrence(db, occ, body.expected, body.actual, body.leave)
    except att.AttendanceError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit(db, "occurrence.confirm", "occurrence", occ.id,
          detail=f"E{len(body.expected)} A{len(body.actual)} L{len(body.leave)}")
    db.commit()
    return OccurrenceConfirmOut(
        occurrence=_occurrence_out(db, occ),
        attendance=[AttendanceOut(**row) for row in rows],
    )


@router.post("/occurrences/{occurrence_id}/cancel-confirm", response_model=OccurrenceConfirmOut)
def cancel_occurrence_confirmation(occurrence_id: int, _: bool = Depends(current_admin),
                                   db: Session = Depends(get_db)) -> OccurrenceConfirmOut:
    """取消确认：删除该班次全部出勤记录，状态回到 scheduled。"""
    occ = _occurrence_or_404(db, occurrence_id)
    ensure_project_writable(db, occ.project_id)
    _ensure_unlocked(db, occ)
    att.cancel_confirmation(db, occ)
    audit(db, "occurrence.cancel_confirm", "occurrence", occ.id)
    db.commit()
    return OccurrenceConfirmOut(occurrence=_occurrence_out(db, occ), attendance=[])


@router.post("/occurrences/{occurrence_id}/adjust", response_model=OccurrenceConfirmOut)
def adjust_occurrence(occurrence_id: int, body: OccurrenceAdjustIn,
                      _: bool = Depends(current_admin),
                      db: Session = Depends(get_db)) -> OccurrenceConfirmOut:
    """0.1.6 统一「调整」：正常上班 / 加练 / 调班 / 取消本次 + 人员（应到/实到/请假/缺席）。"""
    occ = _occurrence_or_404(db, occurrence_id)
    ensure_project_writable(db, occ.project_id)
    _ensure_unlocked(db, occ)
    try:
        rows = att.adjust_occurrence(
            db, occ, mode=body.mode, start_at=body.start_at, end_at=body.end_at,
            expected=body.expected, actual=body.actual, leave=body.leave,
            absent=body.absent, rest=body.rest, handover=body.handover, note=body.note,
        )
        db.flush()
    except att.AttendanceError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409,
                            detail="该时间已有其他班次：请先调整/取消冲突班次，或换一个时间") from exc
    rebuild_sessions(db, occ.project_id)
    audit(db, f"occurrence.adjust.{body.mode}", "occurrence", occ.id,
          detail=f"E{len(body.expected or [])} A{len(body.actual or [])} "
                 f"L{len(body.leave or [])} B{len(body.absent or [])} "
                 f"R{len(body.rest or [])}")
    db.commit()
    return OccurrenceConfirmOut(
        occurrence=_occurrence_out(db, occ),
        attendance=[AttendanceOut(**row) for row in rows],
    )


@router.post("/occurrences/{occurrence_id}/reset", response_model=OccurrenceConfirmOut)
def reset_occurrence(occurrence_id: int, body: OccurrenceResetIn | None = None,
                     _: bool = Depends(current_admin),
                     db: Session = Depends(get_db)) -> OccurrenceConfirmOut:
    """0.1.6 恢复默认：清空人员调整、状态回到 scheduled，调班改过的时间还原。"""
    occ = _occurrence_or_404(db, occurrence_id)
    ensure_project_writable(db, occ.project_id)
    _ensure_unlocked(db, occ)
    try:
        att.reset_occurrence(
            db, occ,
            original_start_at=body.original_start_at if body else None,
            original_end_at=body.original_end_at if body else None,
        )
        db.flush()
        rebuild_sessions(db, occ.project_id)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="该时间已有班次，无法还原原始时间") from exc
    audit(db, "occurrence.reset", "occurrence", occ.id)
    db.commit()
    return OccurrenceConfirmOut(occurrence=_occurrence_out(db, occ), attendance=[])


@router.get("/projects/{project_id}/calendar")
def project_calendar(project_id: int, start: str, end: str, request: Request,
                     db: Session = Depends(get_db)) -> dict:
    """按天返回班次 / 场次 / 出勤计数 / 状态码；没有数据的日期不出现，前端自行补空格。"""
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    try:
        start_day, end_day = parse_date(start), parse_date(end)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="开始 / 结束日期需要 YYYY-MM-DD 格式") from exc
    if start_day > end_day:
        raise HTTPException(status_code=422, detail="开始日期不能晚于结束日期")
    return att.build_calendar(db, project_id, start, end)


def _occurrence_or_404(db: Session, occurrence_id: int) -> ScheduleOccurrence:
    occ = db.get(ScheduleOccurrence, occurrence_id)
    if not occ:
        raise HTTPException(status_code=404, detail="班次不存在")
    return occ


def _occurrence_detail(db: Session, occ: ScheduleOccurrence) -> OccurrenceDetailOut:
    from ..services.assignments import assignment_positions_map, project_has_assignments

    view = att.occurrence_views(db, occ.project_id, [occ])[0]
    expected_ids, actual_identities, leave_ids, absent_ids, rest_ids = \
        att.default_selection(db, occ)
    identity_character = att.identity_character_map(db, occ.project_id)

    def characters(identity_ids: list[int]) -> list[int]:
        return sorted({identity_character[identity_id]
                       for identity_id in identity_ids
                       if identity_id in identity_character})

    members = effective_identity_ids(db, occ.project_id, occ.occ_date)
    matches = att.occurrence_matches(db, occ)
    participant_identities = att.participants_by_occurrence(db, matches).get(occ.id, set())
    # 在场 = 日志场次参战者映射到的身份 ∪ 人工调整里记的实到；路人不参与覆盖。
    present = set(actual_identities) | participant_identities
    # P0：项目有手动安排时，assignment 里的身份即使不在 tenure 内也算项目成员。
    has_assignments = project_has_assignments(db, occ.project_id)
    member_pool = set(members) | set(expected_ids)
    actual_ids = sorted(present & member_pool)
    extra_ids = sorted(present & (member_pool - set(expected_ids) - set(rest_ids)))
    overrides = att.overrides_by_occurrence(db, matches).get(occ.id, {})
    exclude_ids = set(rest_ids)
    if has_assignments:
        assigned_positions = assignment_positions_map(
            db, occ.project_id, [occ.occ_date]).get(occ.occ_date, {})
        merged_identity = dict(assigned_positions)
        merged_identity.update((overrides or {}).get("identity", {}))
        overrides = {"identity": merged_identity,
                     "character": (overrides or {}).get("character", {})}
        # 应到只认 assignment：未被安排的在队身份不再出现在「应到」列（真上场仍算实到）。
        exclude_ids |= set(members) - set(expected_ids)
    table = position_table(db, occ.project_id, occ.occ_date, present, overrides,
                           exclude_ids=exclude_ids)
    guests = att.guests_by_occurrence(db, matches).get(occ.id, set())
    return OccurrenceDetailOut(
        occurrence=OccurrenceOut(**view),
        roster=[RosterItemOut(**item) for item in roster_payload(db, occ.project_id)],
        expected=characters(expected_ids), actual=characters(actual_ids),
        leave=characters(leave_ids), absent=characters(absent_ids),
        rest=characters(rest_ids), extra=characters(extra_ids),
        expected_identities=expected_ids, actual_identities=actual_ids,
        leave_identities=leave_ids, absent_identities=absent_ids,
        rest_identities=rest_ids, extra_identities=extra_ids,
        expected_assignments=expected_ids, actual_assignments=actual_ids,
        leave_assignments=leave_ids, absent_assignments=absent_ids,
        rest_assignments=rest_ids, extra_assignments=extra_ids,
        attendance=[AttendanceOut(**row)
                    for row in att.attendance_items(db, occ.id, actual_ids=present,
                                                    project_id=occ.project_id)],
        sessions=[OccurrenceMatchOut(**row) for row in att.matching_sessions(db, occ)],
        positions=table,
        missing_positions=[row["position"] for row in table if row["missing"]],
        guests=[{"character_id": cid} for cid in sorted(guests)],
    )



def _occurrences(db: Session, project_id: int, start: int | None, end: int | None) -> list[OccurrenceOut]:
    lo = start if start is not None else now_ms() - 4 * 7 * 86400_000
    hi = end if end is not None else now_ms() + 8 * 7 * 86400_000
    rows = list(db.scalars(select(ScheduleOccurrence).where(
        ScheduleOccurrence.project_id == project_id,
        ScheduleOccurrence.start_at <= hi,
        ScheduleOccurrence.end_at >= lo,
    ).order_by(ScheduleOccurrence.start_at)))
    # 归档后：只隐藏未执行的未来计划；有日志 / 调整的班次照常返回（只读）。
    hidden = hidden_occurrence_ids(db, project_id, rows)
    if hidden:
        rows = [occ for occ in rows if int(occ.id) not in hidden]
    return [OccurrenceOut(**view)
            for view in att.occurrence_views(db, project_id, rows)]


def _occurrence_out(db: Session, occ: ScheduleOccurrence) -> OccurrenceOut:
    view = att.occurrence_views(db, occ.project_id, [occ])[0]
    return OccurrenceOut(**view)
