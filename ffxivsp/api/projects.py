from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.db import get_db
from ..core.timeutil import local_date
from ..models import Character, Project, RosterAssignment
from ..models import now_ms
from ..schemas import (
    AddRosterFromLogsIn, CandidatePageOut, EncounterOut, ProjectAccessIn, ProjectAccessOut,
    ProjectCardJobOut, ProjectEndIn, ProjectIn, ProjectLinkIn, ProjectLinkOut, ProjectOut,
    ProjectPatch, ProjectPrefsIn, ProjectPrefsOut, RosterItemIn, RosterItemOut, RosterPutIn,
    TenureIn, TenureOut,
)
from ..services.assignments import (
    AssignmentError, AssignmentNotFound, create_assignment, get_assignment,
    normalize_day, normalize_kind, update_assignment,
)
from ..services.members import (
    EARLIEST_DAY, MemberError, canonical_member_job, exclusive_end,
    inclusive_end, members_by_character, resolve_assignment,
)
from ..services.encounters import (
    encounter_label_cn, project_encounter_fields, project_encounter_fields_for,
    project_encounter_options, restrict_project_fights,
)
from ..services.attendance import project_day_one
from ..services.jobs import job_role
from ..services.labels import project_access_label
from ..services.lifecycle import (
    end_project as lifecycle_end_project, get_ended_on,
    reopen_project as lifecycle_reopen_project,
)
from ..services.pidgen import generate_unique_pid
from ..services.positions import normalize_position
from ..services.project_links import create_link, delete_link, list_links
from ..services.prefs import (
    get_day_one, get_duty_level, get_encounter_display_name, get_encounter_id, get_encounter_name,
    get_dps_metric, normalize_dps_metric, get_phase_threshold, get_reminder_at_all,
    get_reminder_enabled,
    get_reminder_hours_before,
    get_schedule_grace_minutes, get_timeline_overlap_days, get_zone,
    normalize_day_one, normalize_phase_threshold, normalize_zone, set_day_one, set_dps_metric,
    set_duty_level,
    set_encounter, set_encounter_display_name, set_phase_threshold, set_reminder_at_all,
    set_reminder_enabled, set_reminder_hours_before, set_schedule_grace_minutes,
    set_timeline_overlap_days, set_zone,
)
from ..services.project_status import card_jobs_for, status_metrics, status_metrics_for
from ..services.roster import (
    add_roster_from_logs, backfill_added_roster, resolved_position,
    roster_candidates_page, roster_payload,
)
from ..services.schedule import generate_historical
from ..services.schedule_versions import (
    VersionError, create_default_schedule_version,
)
from ..services.tasks import start_roster_pull_job
from ..services.tenure import (
    add_span, clear_primary_span, close_open_assignments, default_join_date,
    delete_span, effective_member_ids, leave_member, list_spans, normalize_date,
    set_primary_span, update_span,
)
from ..services.timeline import build_timeline
from .deps import (
    audit, current_admin, ensure_project_access, ensure_project_or_admin, ensure_project_writable,
    project_or_404,
)

router = APIRouter(prefix="/projects", tags=["projects"])


@router.get("", response_model=list[ProjectOut])
def list_projects(_: bool = Depends(current_admin), db: Session = Depends(get_db)) -> list[ProjectOut]:
    """项目清单仅管理员可见；访客拿不到公开/已解锁项目列表。"""
    projects = list(db.scalars(select(Project).order_by(Project.created_at)))
    ids = [project.id for project in projects]
    metrics = status_metrics_for(db, ids)
    cards = card_jobs_for(db, ids)
    encounters = project_encounter_fields_for(db, projects)
    return [
        _project_out(db, project, metrics=metrics.get(project.id),
                     card_jobs=cards.get(project.id), encounter=encounters.get(project.id))
        for project in projects
    ]


@router.get("/public", response_model=list[ProjectOut])
def list_public_projects(db: Session = Depends(get_db)) -> list[ProjectOut]:
    """0.2.0 桌面版网页服务器：游客可见的公开项目清单。

    只返回 ``access_mode=public`` 的项目；口令 / 仅管理员项目不会出现在这里。
    """
    projects = list(db.scalars(
        select(Project).where(Project.access_mode == "public").order_by(Project.created_at)))
    ids = [project.id for project in projects]
    metrics = status_metrics_for(db, ids)
    cards = card_jobs_for(db, ids)
    encounters = project_encounter_fields_for(db, projects)
    return [
        _project_out(db, project, metrics=metrics.get(project.id),
                     card_jobs=cards.get(project.id), encounter=encounters.get(project.id))
        for project in projects
    ]


@router.post("", response_model=ProjectOut, status_code=201)
def create_project(body: ProjectIn, _: bool = Depends(current_admin), db: Session = Depends(get_db)) -> ProjectOut:
    if body.content_type not in ("savage", "ultimate", "criterion", "other"):
        raise HTTPException(status_code=422, detail="内容类型不合法")
    day_one = None
    if body.day_one:
        try:
            day_one = normalize_day_one(body.day_one)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="首日日期需要合法的 YYYY-MM-DD 日期") from exc
    row = Project(
        name=body.name.strip(), content_type=body.content_type,
        zone_id=body.zone_id, note=body.note,
    )
    db.add(row)
    db.flush()
    row.pid = generate_unique_pid(db)
    if day_one:
        set_day_one(db, row.id, day_one)
    set_phase_threshold(db, row.id, body.phase_threshold)
    if body.encounter_id:
        set_encounter(db, row.id, body.encounter_id, body.encounter_name)
    if body.default_schedule and body.default_schedule.weekdays:
        # 0.5.1：选了星期就创建「默认上班方案」版本并补齐班次；没有实际场次也
        # 不影响创建（generate_historical 本身允许空历史）。
        try:
            create_default_schedule_version(
                db, row.id,
                weekdays=body.default_schedule.weekdays,
                start_minute=body.default_schedule.start_minute,
                end_minute=body.default_schedule.end_minute,
            )
            generate_historical(db, row.id)
        except VersionError as exc:
            db.rollback()
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit(db, "project.create", "project", row.id)
    db.commit()
    db.refresh(row)
    return _project_out(db, row)


@router.get("/{project_id}", response_model=ProjectOut)
def get_project(project_id: int, request: Request, db: Session = Depends(get_db)) -> ProjectOut:
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    return _project_out(db, project)


@router.patch("/{project_id}", response_model=ProjectOut)
def patch_project(project_id: int, body: ProjectPatch,
                  _: bool = Depends(current_admin), db: Session = Depends(get_db)) -> ProjectOut:
    project = project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    for field in ("name", "content_type", "zone_id", "status", "day_offset", "note"):
        value = getattr(body, field)
        if value is not None:
            setattr(project, field, value)
    project.updated_at = now_ms()
    audit(db, "project.update", "project", project.id)
    db.commit()
    db.refresh(project)
    return _project_out(db, project)


@router.post("/{project_id}/end")
def end_project(project_id: int, body: ProjectEndIn | None = None,
                _: bool = Depends(current_admin), db: Session = Depends(get_db)) -> dict:
    """0.2.0-beta4-B1 归档：写结束日期并切只读，不删除任何班次 / 出勤 / 场次。"""
    project = project_or_404(db, project_id)
    try:
        result = lifecycle_end_project(db, project.id, body.ended_on if body else None)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="结束日期需要合法的 YYYY-MM-DD 日期") from exc
    # 归档 / 重新开启不写审计日志（按产品要求）。
    db.commit()
    db.refresh(project)
    out = _project_out(db, project).model_dump()
    out["archived"] = True
    out["deleted_occurrences"] = 0
    out["hidden_occurrences"] = result["hidden_occurrences"]
    return out


@router.post("/{project_id}/reopen")
def reopen_project(project_id: int, _: bool = Depends(current_admin),
                   db: Session = Depends(get_db)) -> dict:
    """0.2.0-beta4-B1 重新开启：清除归档标记，幂等补齐未来计划（不删不重建已有班次）。"""
    project = project_or_404(db, project_id)
    result = lifecycle_reopen_project(db, project.id)
    db.commit()
    db.refresh(project)
    out = _project_out(db, project).model_dump()
    out["archived"] = False
    out["regenerated"] = result.get("regenerated", 0)
    return out


@router.delete("/{project_id}", status_code=204)
def delete_project(project_id: int, _: bool = Depends(current_admin), db: Session = Depends(get_db)) -> None:
    project = project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    audit(db, "project.delete", "project", project.id)
    db.delete(project)
    db.commit()


@router.get("/{project_id}/candidates", response_model=CandidatePageOut)
def get_roster_candidates(project_id: int, request: Request, q: str | None = None,
                          page: int = 1, page_size: int = 50,
                          db: Session = Depends(get_db)) -> CandidatePageOut:
    """0.2.0-beta4-B1：日志里出现但不在名册的人（搜索 + 分页，稳定排序）。

    响应固定为 ``{items, total, page, page_size, pages, has_more}``；旧版裸列表
    已废弃（前端同步改为读 ``items``）。
    """
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    return CandidatePageOut(**roster_candidates_page(
        db, project_id, q=q, page=page, page_size=page_size))


@router.post("/{project_id}/roster/from-logs")
def add_roster_from_logs_endpoint(project_id: int, body: AddRosterFromLogsIn,
                                  _: bool = Depends(current_admin),
                                  db: Session = Depends(get_db)) -> dict:
    project = project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    result = add_roster_from_logs(db, project_id, body.items)
    audit(db, "roster.from_logs", "project", project_id, detail=str(result["added"]))
    db.commit()
    return {"added": result["added"], "backfilled": result["backfilled"]}


@router.post("/{project_id}/roster/from-logs/async")
def add_roster_from_logs_async(project_id: int, body: AddRosterFromLogsIn,
                               _: bool = Depends(current_admin),
                               db: Session = Depends(get_db)) -> dict:
    """0.2.0-beta4-B1：后台把日志里的人加入名册，立即返回 ``roster_pull`` 任务。

    任务字段：``done`` / ``total``（按人数推进）、``added`` / ``backfilled``、
    ``errors``（逐条失败原因）。通过 ``GET /jobs`` 或 ``GET /jobs/{id}`` 轮询。
    """
    project = project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    # 先提交请求事务，再启动后台线程：SQLite 同一时间只允许一个写者，
    # 否则后台插入 character/roster 会和本请求的审计事务互相锁住。
    audit(db, "roster.from_logs.async", "project", project_id,
          detail=f"items={len(body.items)}")
    db.commit()
    job = start_roster_pull_job(project_id, body.items)
    return job


@router.get("/{project_id}/roster/defaults")
def get_roster_defaults(project_id: int, request: Request, db: Session = Depends(get_db)) -> dict:
    """新增成员的默认入队时间：现役 0–7 人 → Day1；满 8 人 → 今天。"""
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    day_one = get_day_one(db, project_id)
    return {
        "joined_on": default_join_date(db, project_id, project_day_one(db, project_id)),
        "day_one": day_one,
        "current_members": len(effective_member_ids(db, project_id)),
    }


@router.get("/{project_id}/roster", response_model=list[RosterItemOut])
def get_roster(project_id: int, request: Request, db: Session = Depends(get_db)) -> list[RosterItemOut]:
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    return [RosterItemOut(**row) for row in roster_payload(db, project_id)]


@router.put("/{project_id}/roster", response_model=list[RosterItemOut])
def put_roster(project_id: int, body: RosterPutIn,
               _: bool = Depends(current_admin), db: Session = Depends(get_db)) -> list[RosterItemOut]:
    """整体替换名册（0.5.0：**直接写 assignment**，不再写遗留 identity 表）。

    * item 带 ``assignment_id``（或旧字段 ``identity_id``，同值别名）：更新该
      assignment；不带 id 时按角色创建新 assignment；
    * 同一 ``character_id`` 可出现多次，但每次必须带不同 assignment id；
    * 位置缺省时按职责自动补；``job`` 缺省回落到角色主职业；
    * 未出现在请求里的角色：删除其全部 assignment；请求里出现的角色若还有
      未被点名的 assignment（历史换职业 / 换位置），保留不动；
    * ``joined_on`` / ``left_on`` 是旧口径（``left_on`` 结束日不含），内部换算成
      assignment 的 ``starts_on`` / ``ends_on``（闭区间）。新客户端应直接传
      assignment 的 ``starts_on`` / ``ends_on``。
    """
    project = project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    items = list(body.items)
    existing = {
        int(row.id): row for row in db.scalars(select(RosterAssignment).where(
            RosterAssignment.project_id == project_id))
    }
    grouped = members_by_character(db, project_id)
    resolved_targets: dict[int, int] = {}

    def _target_id(item: RosterItemIn) -> int | None:
        raw = getattr(item, "assignment_id", None)
        if raw is None:
            raw = item.identity_id
        if raw is None:
            return None
        value = int(raw)
        resolved_targets[int(raw)] = value
        return value

    seen_assignments: set[int] = set()
    for item in items:
        target_id = _target_id(item)
        if target_id is None:
            continue
        target = existing.get(int(target_id))
        if target is None or int(target.project_id) != int(project_id):
            raise HTTPException(status_code=422,
                                detail="名册安排不存在")
        if int(target.character_id) != int(item.character_id):
            raise HTTPException(status_code=422,
                                detail="所选名册安排与提交的角色不一致")
        if int(target_id) in seen_assignments:
            raise HTTPException(status_code=422, detail="名册里有重复安排")
        seen_assignments.add(int(target_id))

    plain = [item for item in items
             if getattr(item, "assignment_id", None) is None and item.identity_id is None]
    plain_ids = [int(item.character_id) for item in plain]
    if len(set(plain_ids)) != len(plain_ids):
        raise HTTPException(status_code=422, detail="名册里有重复角色")

    ids = {int(item.character_id) for item in items}
    # 0.6.0：只接受属于本项目的角色；其它项目的同名角色 id 一律视为不存在。
    project_characters = select(Character).where(
        Character.id.in_(ids), Character.project_id == int(project_id))
    known = set(db.scalars(select(Character.id).where(
        Character.id.in_(ids), Character.project_id == int(project_id)))) if ids else set()
    missing = ids - known
    if missing:
        raise HTTPException(status_code=422, detail="角色不存在或不属于当前项目，请刷新后重试")
    characters = {int(character.id): character
                  for character in db.scalars(project_characters)}
    # 整批新成员共用同一个默认入队日（空项目 → Day1，满 8 人 → 今天）。
    join_default = default_join_date(db, project_id, project_day_one(db, project_id))

    explicit: dict[int | str, str | None] = {}
    try:
        for item in items:
            target_id = getattr(item, "assignment_id", None) or item.identity_id
            if "position" in item.model_fields_set:
                explicit[target_id or int(item.character_id)] = normalize_position(item.position)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    used = {row.position for rows in grouped.values() for row in rows if row.position}
    used.update(position for position in explicit.values() if position)

    def role_of(item: RosterItemIn) -> str | None:
        character = characters.get(int(item.character_id))
        role = item.role if item.role in ("tank", "healer", "dps") else None
        return role or job_role(item.job) or job_role(character.job if character else None)

    created_ids: set[int] = set()
    # 0.5.0：本批请求里设置了结束日（离队）的队员 → 最后一天（闭区间）。
    # 处理完所有行后再统一关闭其仍然开放的安排，避免刚关掉又被同一批请求打开。
    leave_days: dict[int, str] = {}
    try:
        for item in items:
            raw_target = getattr(item, "assignment_id", None)
            if raw_target is None:
                raw_target = item.identity_id
            plain_item = raw_target is None
            target_id = (resolved_targets.get(int(raw_target), int(raw_target))
                         if raw_target is not None else None)
            character = characters[int(item.character_id)]
            key = target_id or int(item.character_id)
            if target_id is None:
                # 旧 PUT 语义：不带 id 的 item 更新该角色的主 assignment
                # （最早一条），不会为同一角色重复建行。
                bucket = grouped.get(int(item.character_id)) or []
                if bucket:
                    target_id = int(min(
                        bucket, key=lambda row: (row.starts_on or "", int(row.id))).id)
            if target_id is not None:
                row = existing[int(target_id)]
                # 只有「开放 → 结束」才视为本次离队；修改已结束的历史行不算离队。
                was_open = row.ends_on is None
                if "position" in item.model_fields_set:
                    if explicit.get(key):
                        row.position = explicit[key]  # type: ignore[assignment]
                    else:
                        row.position = resolved_position(role_of(item), item.job, None, used)
                        used.add(row.position)
                elif not row.position:
                    row.position = resolved_position(role_of(item), item.job, None, used)
                    used.add(row.position)
                if item.job or not row.job:
                    row.job = canonical_member_job(item.job, character)
                if "starts_on" in item.model_fields_set:
                    row.starts_on = normalize_day(item.starts_on, field="开始日期") \
                        or row.starts_on
                elif "joined_on" in item.model_fields_set:
                    row.starts_on = item.joined_on or join_default or row.starts_on
                if "ends_on" in item.model_fields_set:
                    row.ends_on = normalize_day(item.ends_on, field="结束日期")
                    if (was_open or plain_item) and row.ends_on is not None:
                        leave_days[int(item.character_id)] = row.ends_on
                elif "left_on" in item.model_fields_set:
                    row.ends_on = inclusive_end(
                        normalize_date(item.left_on, field="离队日期"))
                    if (was_open or plain_item) and row.ends_on is not None:
                        leave_days[int(item.character_id)] = row.ends_on
                if "kind" in item.model_fields_set and item.kind:
                    row.kind = normalize_kind(item.kind)
                if "note" in item.model_fields_set:
                    row.note = item.note
                if row.ends_on is not None and row.ends_on < row.starts_on:
                    raise HTTPException(status_code=422,
                                        detail="结束日期不能早于开始日期")
                row.updated_at = now_ms()
                continue

            position = explicit.get(key)
            if not position:
                position = resolved_position(role_of(item), item.job, None, used)
            used.add(position)
            job = canonical_member_job(item.job, character)
            if "starts_on" in item.model_fields_set:
                starts_on = normalize_day(item.starts_on, field="开始日期")
            else:
                starts_on = (item.joined_on if "joined_on" in item.model_fields_set
                             else join_default) or project_day_one(db, project_id) \
                    or EARLIEST_DAY
            if "ends_on" in item.model_fields_set:
                ends_on = normalize_day(item.ends_on, field="结束日期")
            else:
                ends_on = inclusive_end(normalize_date(item.left_on, field="离队日期")) \
                    if "left_on" in item.model_fields_set else None
            created = create_assignment(
                db, project_id, character_id=int(item.character_id),
                job=job, position=position, kind=item.kind or "regular",
                starts_on=starts_on, ends_on=ends_on, note=item.note,
            )
            if created.ends_on is not None and (
                    "ends_on" in item.model_fields_set
                    or "left_on" in item.model_fields_set):
                leave_days[int(item.character_id)] = created.ends_on
            created_ids.add(int(created.id))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # 0.5.0：名册里显式结束在队（离队）时，该队员所有仍开放的安排统一关在
    # 同一天（闭区间）。已结束的历史安排不动；重复提交幂等。
    for character_id, last_day in leave_days.items():
        close_open_assignments(db, project_id, character_id, last_day)

    # 未出现在请求里的角色：删除其全部 assignment（旧 PUT 的「退出名册」语义）。
    for character_id, rows in grouped.items():
        if character_id in ids:
            continue
        for row in rows:
            db.delete(row)
    db.flush()

    backfilled = backfill_added_roster(db, project_id, {int(item.character_id) for item in items
                                                        if getattr(item, "assignment_id", None) is None
                                                        and item.identity_id is None})
    audit(db, "roster.replace", "project", project_id,
          detail=f"{len(body.items)} backfill={backfilled.get('participants', 0)}")
    db.commit()
    return [RosterItemOut(**row) for row in roster_payload(db, project_id)]


# ---------------------------------------------------------------- 0.2.0 在队区间（tenure）
# 0.5.0：名册身份 CRUD 已移除（assignment 是唯一物理名册）；tenure 接口保留为
# assignment 日期区间的新增 / 关闭入口，返回的 identity_id 是 assignment id 别名。

@router.get("/{project_id}/tenure", response_model=list[TenureOut])
def get_roster_tenure(project_id: int, request: Request,
                      db: Session = Depends(get_db)) -> list[TenureOut]:
    """全部队员的全部在队区间（第一段 + 再次入队段）。"""
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    return [TenureOut(**row) for row in list_spans(db, project_id)]


@router.put("/{project_id}/tenure", response_model=list[TenureOut])
def put_roster_tenure(project_id: int, body: TenureIn,
                      _: bool = Depends(current_admin),
                      db: Session = Depends(get_db)) -> list[TenureOut]:
    """新增 / 关闭一段在队区间；``primary=true`` 时改写第一段（入队 / 离队时间）。

    B2-A：可传 ``identity_id`` 指定身份；省略时旧 ``character_id`` 落到主身份，
    行为与旧版一致。``close_id`` 仍按 roster_tenure 行 id 关闭。
    """
    project = project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    try:
        if body.close_id is not None:
            update_span(db, project_id, body.close_id, body.start_on, body.end_on,
                        touch_start=body.start_on is not None,
                        identity_id=body.identity_id)
        elif body.primary:
            if body.character_id is None and body.identity_id is None:
                raise ValueError("请选择角色或名册安排")
            set_primary_span(db, project_id, body.character_id, body.start_on, body.end_on,
                             identity_id=body.identity_id)
        else:
            if body.character_id is None and body.identity_id is None:
                raise ValueError("请选择角色或名册安排")
            add_span(db, project_id, body.character_id, body.start_on, body.end_on,
                     body.note, identity_id=body.identity_id)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit(db, "roster.tenure", "project", project_id,
          detail=(f"close={body.close_id}" if body.close_id is not None
                  else f"character={body.character_id} identity={body.identity_id} "
                       f"{body.start_on or '-'}~{body.end_on or '-'}"))
    db.commit()
    return [TenureOut(**row) for row in list_spans(db, project_id)]


@router.post("/{project_id}/tenure/leave", response_model=list[TenureOut])
def leave_roster_member(project_id: int, body: TenureIn,
                        _: bool = Depends(current_admin),
                        db: Session = Depends(get_db)) -> list[TenureOut]:
    """把某条身份的最后一段区间关在 ``end_on``（默认今天）。"""
    project = project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    if body.character_id is None and body.identity_id is None:
        raise HTTPException(status_code=422, detail="请选择角色或名册安排")
    try:
        leave_member(db, project_id, body.character_id, body.end_on,
                     identity_id=body.identity_id)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit(db, "roster.leave", "project", project_id,
          detail=(f"character={body.character_id} identity={body.identity_id} "
                  f"on={body.end_on or '-'}"))
    db.commit()
    return [TenureOut(**row) for row in list_spans(db, project_id)]


@router.delete("/{project_id}/tenure/{span_id}", status_code=204)
def delete_roster_tenure(project_id: int, span_id: int,
                         _: bool = Depends(current_admin),
                         db: Session = Depends(get_db)) -> None:
    project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    try:
        delete_span(db, project_id, span_id)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    audit(db, "roster.tenure.delete", "project", project_id, detail=str(span_id))
    db.commit()


@router.delete("/{project_id}/tenure/primary/{character_id}", status_code=204)
def clear_primary_tenure(project_id: int, character_id: int, identity_id: int | None = None,
                         _: bool = Depends(current_admin), db: Session = Depends(get_db)) -> None:
    """清空第一段区间（恢复全时段在队）。路径保留 character_id；可选 ?identity_id=。"""
    project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    try:
        clear_primary_span(db, project_id, character_id, identity_id=identity_id)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    audit(db, "roster.tenure.clear_primary", "project", project_id,
          detail=f"character={character_id} identity={identity_id}")
    db.commit()


@router.get("/{project_id}/timeline")
def get_roster_timeline(project_id: int, request: Request, start: str | None = None,
                        end: str | None = None, db: Session = Depends(get_db)) -> dict:
    """名册页顶部时间线：8 条固定位置行，x = Day1 → 今天。"""
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    for value, field_name in ((start, "开始日期"), (end, "结束日期")):
        if value:
            try:
                normalize_day_one(value)
            except ValueError as exc:
                raise HTTPException(
                    status_code=422, detail=f"{field_name}需要合法的 YYYY-MM-DD 日期") from exc
    return build_timeline(db, project_id, get_day_one(db, project_id), end, start, end)


@router.get("/{project_id}/encounters", response_model=list[EncounterOut])
def get_project_encounters(project_id: int, request: Request,
                           db: Session = Depends(get_db)) -> list[EncounterOut]:
    """0.1.9 项目已导入报告里出现过的副本，供设置页「副本」下拉框使用。"""
    project = project_or_404(db, project_id)
    ensure_project_or_admin(request, db, project)
    return [EncounterOut(**row) for row in project_encounter_options(db, project_id)]


@router.post("/{project_id}/access", response_model=ProjectAccessOut)
def unlock_project(project_id: int, body: dict, db: Session = Depends(get_db)) -> ProjectAccessOut:
    """插件形态：鉴权已移除，口令解锁为空操作，仅返回当前访问模式。"""
    project = project_or_404(db, project_id)
    return ProjectAccessOut(access_mode=project.access_mode,
                            access_label=project_access_label(project.access_mode))


@router.put("/{project_id}/access", response_model=ProjectAccessOut)
def set_project_access(project_id: int, body: ProjectAccessIn,
                       _: bool = Depends(current_admin), db: Session = Depends(get_db)) -> ProjectAccessOut:
    """插件形态：保留接口兼容前端设置页，但不再校验 / 存储任何访问口令。"""
    project = project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    project.access_mode = body.access_mode
    project.access_password_hash = None
    project.updated_at = now_ms()
    audit(db, "project.access", "project", project.id, detail=body.access_mode)
    db.commit()
    return ProjectAccessOut(access_mode=project.access_mode,
                            access_label=project_access_label(project.access_mode))


@router.get("/{project_id}/prefs", response_model=ProjectPrefsOut)
def get_project_prefs(project_id: int, request: Request, db: Session = Depends(get_db)) -> ProjectPrefsOut:
    project = project_or_404(db, project_id)
    ensure_project_or_admin(request, db, project)
    return _prefs_out(db, project_id)


@router.put("/{project_id}/prefs", response_model=ProjectPrefsOut)
def put_project_prefs(project_id: int, body: ProjectPrefsIn,
                      _: bool = Depends(current_admin), db: Session = Depends(get_db)) -> ProjectPrefsOut:
    project = project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    fields = body.model_fields_set
    day_one_changed = False
    if "day_one" in fields:
        try:
            set_day_one(db, project_id, body.day_one)
            db.flush()
            day_one_changed = True
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="首日日期需要合法的 YYYY-MM-DD 日期") from exc
    if "phase_threshold" in fields:
        try:
            new_threshold = normalize_phase_threshold(body.phase_threshold)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        set_phase_threshold(db, project_id, new_threshold)
    if "zone" in fields:
        set_zone(db, project_id, normalize_zone(body.zone))
    if "encounter_id" in fields or "encounter_name" in fields:
        try:
            set_encounter(
                db, project_id,
                body.encounter_id if "encounter_id" in fields else get_encounter_id(db, project_id),
                body.encounter_name if "encounter_name" in fields else None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if "encounter_id" in fields and body.encounter_id is not None:
            # 战斗级生效：保存副本限制时软删除存量中其他副本的战斗（is_trash=1），
            # 进度 / DPS 统计立即排除；取消限制后重导相关报告即可恢复。
            restrict_project_fights(db, project_id, int(body.encounter_id))
    if "encounter_display_name" in fields:
        # 0.2.0-beta2：自定义副本显示名；与副本筛选相互独立（空字符串 = 清除）
        set_encounter_display_name(db, project_id, body.encounter_display_name)
    if "duty_level" in fields:
        try:
            set_duty_level(db, project_id, body.duty_level)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    if "schedule_grace_minutes" in fields:
        set_schedule_grace_minutes(db, project_id, body.schedule_grace_minutes)
    if "timeline_overlap_days" in fields:
        set_timeline_overlap_days(db, project_id, body.timeline_overlap_days)
    if "reminder_enabled" in fields:
        set_reminder_enabled(db, project_id, body.reminder_enabled)
    if "reminder_hours_before" in fields:
        set_reminder_hours_before(db, project_id, body.reminder_hours_before)
    if "reminder_at_all" in fields:
        set_reminder_at_all(db, project_id, body.reminder_at_all)
    if "dps_metric" in fields:
        # 0.2.0：项目默认 DPS 口径；显式非法值 422，null = 清除回落 ndps。
        if body.dps_metric is not None and normalize_dps_metric(body.dps_metric) is None:
            raise HTTPException(status_code=422, detail="口径只支持 ndps/rdps/adps")
        set_dps_metric(db, project_id, body.dps_metric)
    if day_one_changed:
        generate_historical(db, project_id)
    audit(db, "project.prefs", "project", project_id,
          detail=(f"day_one={get_day_one(db, project_id)} "
                  f"phase_threshold={get_phase_threshold(db, project_id)} "
                  f"zone={get_zone(db, project_id)!r} "
                  f"encounter={get_encounter_id(db, project_id)} "
                  f"encounter_display={get_encounter_display_name(db, project_id)!r} "
                  f"dps_metric={get_dps_metric(db, project_id)}"))
    db.commit()
    return _prefs_out(db, project_id)


# ---------------------------------------------------------------- 0.6.0 看板：自定义链接


@router.get("/{project_id}/links", response_model=list[ProjectLinkOut])
def get_project_links(project_id: int, request: Request,
                      db: Session = Depends(get_db)) -> list[ProjectLinkOut]:
    """项目自定义链接（看板上展示的攻略 / 视频 / 文档）；访客可读。"""
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    return [ProjectLinkOut.model_validate(row) for row in list_links(db, project_id)]


@router.post("/{project_id}/links", response_model=ProjectLinkOut, status_code=201)
def create_project_link(project_id: int, body: ProjectLinkIn,
                        _: bool = Depends(current_admin),
                        db: Session = Depends(get_db)) -> ProjectLinkOut:
    """管理员新增链接；单项目最多 30 条，地址只允许 http(s)。"""
    project = project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    try:
        row = create_link(db, project.id, body.label, body.url)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit(db, "project.link.create", "project", project_id)
    db.commit()
    db.refresh(row)
    return ProjectLinkOut.model_validate(row)


@router.delete("/{project_id}/links/{link_id}", status_code=204)
def delete_project_link(project_id: int, link_id: int,
                        _: bool = Depends(current_admin),
                        db: Session = Depends(get_db)) -> None:
    """管理员删除本项目链接；不存在 / 不属于该项目返回 404。"""
    project = project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    try:
        delete_link(db, project.id, link_id)
    except LookupError as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    audit(db, "project.link.delete", "project", project_id)
    db.commit()


def _project_out(db: Session, project: Project, *, metrics: dict | None = None,
                 card_jobs: list[dict] | None = None,
                 encounter: dict | None = None) -> ProjectOut:
    """项目出参：生命周期 + 从战斗派生的状态指标 + 卡片坑位 + 副本显示。"""
    ended_on = get_ended_on(db, project.id)
    if metrics is None:
        metrics = status_metrics(db, project.id)
    if card_jobs is None:
        card_jobs = card_jobs_for(db, [project.id]).get(project.id, [])
    if encounter is None:
        encounter = project_encounter_fields(db, project)
    out = ProjectOut.model_validate(project)
    return out.model_copy(update={
        "ended_on": ended_on,
        "read_only": ended_on is not None,
        "archived": ended_on is not None,
        "access_label": project_access_label(project.access_mode),
        **metrics,
        **encounter,
        "card_jobs": [ProjectCardJobOut(**item) if isinstance(item, dict) else item
                      for item in card_jobs],
    })


def _prefs_out(db: Session, project_id: int) -> ProjectPrefsOut:
    encounter_id = get_encounter_id(db, project_id)
    encounter_name = get_encounter_name(db, project_id)
    auto_level = project_encounter_fields(
        db, project_or_404(db, project_id)).get("duty_level_auto")
    return ProjectPrefsOut(
        day_one=get_day_one(db, project_id),
        phase_threshold=get_phase_threshold(db, project_id),
        zone=get_zone(db, project_id),
        encounter_id=encounter_id,
        encounter_name=encounter_name,
        encounter_name_cn=encounter_label_cn(encounter_id, encounter_name),
        encounter_display_name=get_encounter_display_name(db, project_id),
        duty_level=auto_level or get_duty_level(db, project_id),
        duty_level_auto=auto_level,
        duty_level_custom=get_duty_level(db, project_id),
        schedule_grace_minutes=get_schedule_grace_minutes(db, project_id),
        timeline_overlap_days=get_timeline_overlap_days(db, project_id),
        reminder_enabled=get_reminder_enabled(db, project_id),
        reminder_hours_before=get_reminder_hours_before(db, project_id),
        reminder_at_all=get_reminder_at_all(db, project_id),
        dps_metric=get_dps_metric(db, project_id),
    )
