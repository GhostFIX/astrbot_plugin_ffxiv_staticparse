from __future__ import annotations

from math import ceil

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..core.db import get_db
from ..core.timeutil import combine, local_date
from ..models import (
    Character, Fight, FightParticipant, RaidSession, Report, RosterAssignment,
    SessionPosition, now_ms,
)
from ..schemas import (
    FightOut, FightPositionOut, FightPositionsOut, ParticipantOut, SessionOut,
    SessionPageOut, SessionParticipantOut, SessionPatch, SessionPositionOut,
    SessionPositionsIn, SessionPositionsOut,
)
from ..services.fight_identity import (
    IdentityDirectory, build_fight_views, fight_position_overrides,
    session_identity_participants, session_position_overrides,
)
from ..services.jobs import job_display, job_role
from ..services.jobicons import icon_for_identity
from ..services.labels import cover_label, identity_label, kind_label
from ..services.phase import fight_phase_labels, phase_layout
from ..services.positions import POSITION_ORDER, normalize_position, position_sort_key
from ..services.progress import best_progress, total_progress
from ..services.tenure import effective_identity_ids
from ..services.coverage import fight_views
from .deps import audit, current_admin, ensure_project_access, ensure_project_writable, project_or_404

router = APIRouter(tags=["fights"])

SESSION_PAGE_SIZE_DEFAULT = 20
SESSION_PAGE_SIZE_MAX = 100
ROLE_ORDER = {"tank": 0, "healer": 1, "dps": 2}


@router.get("/projects/{project_id}/sessions", response_model=SessionPageOut | list[SessionOut])
def list_sessions(project_id: int, request: Request, start: int | None = None, end: int | None = None,
                  page: int = 1, page_size: int = SESSION_PAGE_SIZE_DEFAULT, legacy: bool = False,
                  db: Session = Depends(get_db)) -> SessionPageOut | list[SessionOut]:
    """场次列表（0.1.4 起分页）。

    默认返回 ``{items,total,page,pages,page_size}``；只有显式 ``legacy=1`` 才返回旧数组
    （完整列表、从早到晚，忽略 page/page_size）。`start`/`end` 保留给旧调用方做时间过滤，
    不传则不再套默认 8 周窗口。
    """
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)

    conds = [RaidSession.project_id == project_id]
    if start is not None:
        conds.append(RaidSession.end_at >= start)
    if end is not None:
        conds.append(RaidSession.start_at <= end)

    if legacy:
        # 旧调用方拿到的仍是完整数组（旧顺序：从早到晚），不做分页截断。
        sessions = list(db.scalars(
            select(RaidSession).where(*conds).order_by(RaidSession.start_at, RaidSession.id)
        ))
        return _sessions_out(db, sessions, project_id)

    size = max(1, min(SESSION_PAGE_SIZE_MAX, int(page_size)))
    total = int(db.scalar(select(func.count()).select_from(RaidSession).where(*conds)) or 0)
    pages = max(1, ceil(total / size))
    current = max(1, min(int(page), pages))
    sessions = list(db.scalars(
        select(RaidSession).where(*conds)
        .order_by(RaidSession.start_at.desc(), RaidSession.id.desc())
        .offset((current - 1) * size).limit(size)
    ))
    items = _sessions_out(db, sessions, project_id)
    return SessionPageOut(items=items, total=total, page=current, pages=pages, page_size=size)


@router.patch("/sessions/{session_id}", response_model=SessionOut)
def patch_session(session_id: int, body: SessionPatch,
                  _: bool = Depends(current_admin), db: Session = Depends(get_db)) -> SessionOut:
    session = db.get(RaidSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="场次不存在")
    ensure_project_writable(db, session.project_id)
    session.kind = body.kind
    session.kind_source = "manual"
    session.updated_at = now_ms()
    audit(db, "session.label", "session", session.id, detail=body.kind)
    db.commit()
    return _sessions_out(db, [session], session.project_id)[0]


@router.get("/sessions/{session_id}/positions", response_model=SessionPositionsOut)
def get_session_positions(session_id: int, request: Request,
                          db: Session = Depends(get_db)) -> SessionPositionsOut:
    """0.1.8 单场位置：返回名册全体成员在该场次的有效位置。

    有效位置 = session_position 覆盖 ?? project_roster.position；未分配为 None。
    """
    session = _session_or_404(db, session_id)
    project = project_or_404(db, session.project_id)
    ensure_project_access(request, db, project)
    return _session_positions_out(db, session)


@router.put("/sessions/{session_id}/positions", response_model=SessionPositionsOut)
def put_session_positions(session_id: int, body: SessionPositionsIn,
                          _: bool = Depends(current_admin),
                          db: Session = Depends(get_db)) -> SessionPositionsOut:
    """整体替换该场次的位置覆盖；position 为空 = 清除覆盖（回到名册默认）。"""
    session = _session_or_404(db, session_id)
    ensure_project_writable(db, session.project_id)
    ids = [item.character_id for item in body.items]
    if len(set(ids)) != len(ids):
        raise HTTPException(status_code=422, detail="场次位置里有重复角色")
    roster_ids = set(db.scalars(select(RosterAssignment.character_id).where(
        RosterAssignment.project_id == session.project_id)))
    missing = set(ids) - roster_ids
    if missing:
        raise HTTPException(status_code=422, detail="有角色不在该项目名册里，请刷新后重试")

    values: list[tuple[int, str | None]] = []
    try:
        for item in body.items:
            values.append((item.character_id, normalize_position(item.position)))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    db.execute(delete(SessionPosition).where(SessionPosition.session_id == session.id))
    for character_id, position in values:
        if position:
            db.add(SessionPosition(session_id=session.id, character_id=character_id,
                                   position=position))
    audit(db, "session.positions", "session", session.id,
          detail=",".join(f"{cid}:{pos}" for cid, pos in values if pos))
    db.commit()
    return _session_positions_out(db, session)


# ---------------------------------------------------------------- 0.2.0-beta4-B2-B 逐场位置


@router.get("/fights/{fight_id}/positions", response_model=FightPositionsOut)
def get_fight_positions(fight_id: int, request: Request,
                        db: Session = Depends(get_db)) -> FightPositionsOut:
    """单场身份位置：有效位置 = 逐场覆盖 ?? 单场角色覆盖 ?? 身份名册位置。"""
    fight = _fight_or_404(db, fight_id)
    project = project_or_404(db, fight.project_id)
    ensure_project_access(request, db, project)
    return _fight_positions_out(db, fight)


@router.put("/fights/{fight_id}/positions", include_in_schema=False)
def put_fight_positions_disabled(fight_id: int) -> None:
    """0.5.0：逐场位置写入已下线（只读）。

    位置唯一口径是名册 assignment；单场差异只作为读取结果（GET 保留）。
    这里显式返回 **405**，避免旧客户端误以为写入成功。
    """
    raise HTTPException(
        status_code=405,
        detail="逐场位置写入已下线（只读）；请通过名册安排调整位置。")


def _fight_or_404(db: Session, fight_id: int) -> Fight:
    fight = db.get(Fight, fight_id)
    if not fight:
        raise HTTPException(status_code=404, detail="战斗不存在")
    return fight


def _fight_positions_out(db: Session, fight: Fight) -> FightPositionsOut:
    directory = IdentityDirectory(db, int(fight.project_id))
    day = local_date(int(fight.start_at))
    session_id = int(fight.session_id) if fight.session_id is not None else None
    session_override = (session_position_overrides(db, [session_id]).get(session_id, {})
                        if session_id is not None else {})
    fight_override = fight_position_overrides(db, [int(fight.id)]).get(int(fight.id), {})
    view = build_fight_views(db, int(fight.project_id), [fight]).get(int(fight.id)) or {}
    participant_ids = set(view.get("present_members") or set())
    items: list[FightPositionOut] = []
    for identity_id, member in directory.members.items():
        identity_position = member.effective_position
        session_position = session_override.get(member.character_id)
        override = fight_override.get(identity_id)
        display = job_display(member.job)
        items.append(FightPositionOut(
            identity_id=identity_id,
            assignment_id=identity_id,
            identity_label=identity_label(member.name, member.job, identity_position, member.server),
            character_id=member.character_id,
            name=member.name,
            job=display["job"],
            job_label=display["label"],
            role=member.role or display["role"] or job_role(member.job),
            is_primary=bool(member.is_primary),
            in_team=directory.active(identity_id, day),
            is_participant=identity_id in participant_ids,
            position=override or session_position or identity_position,
            identity_position=identity_position,
            session_position=session_position,
            override=override,
        ))
    items.sort(key=lambda item: (position_sort_key(item.position), item.name,
                                 item.identity_id))
    return FightPositionsOut(fight_id=int(fight.id), session_id=session_id,
                             date=day, items=items)


def _session_or_404(db: Session, session_id: int) -> RaidSession:
    session = db.get(RaidSession, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="场次不存在")
    return session


def _session_positions_out(db: Session, session: RaidSession) -> SessionPositionsOut:
    rows = db.execute(
        select(RosterAssignment, Character)
        .join(Character, Character.id == RosterAssignment.character_id)
        .where(RosterAssignment.project_id == session.project_id)
        .order_by(RosterAssignment.starts_on, RosterAssignment.id)
    ).all()
    overrides = {
        int(character_id): position
        for character_id, position in db.execute(
            select(SessionPosition.character_id, SessionPosition.position)
            .where(SessionPosition.session_id == session.id)).all()
    }
    items: list[SessionPositionOut] = []
    seen: set[int] = set()
    for roster, character in rows:
        if int(character.id) in seen:
            continue
        seen.add(int(character.id))
        override = overrides.get(int(character.id))
        display = job_display(roster.job or character.job)
        items.append(SessionPositionOut(
            character_id=int(character.id),
            name=character.name,
            job=display["job"],
            job_label=display["label"],
            role=display["role"],
            position=override or roster.position,
            roster_position=roster.position,
            override=override,
            is_member=True,
            is_guest=False,
        ))
    items.sort(key=lambda item: (position_sort_key(item.position), item.name))
    return SessionPositionsOut(session_id=session.id, items=items)


@router.get("/projects/{project_id}/fights", response_model=list[FightOut])
def list_fights(project_id: int, request: Request, session_id: int | None = None,
                since: int | None = Query(default=None, ge=0),
                recent_days: int | None = Query(default=None, ge=1, le=365),
                limit: int = Query(default=200, ge=1, le=500), offset: int = Query(default=0, ge=0),
                db: Session = Depends(get_db)) -> list[FightOut]:
    """战斗列表：默认按开始时间升序（limit/offset 默认 200）。

    ``since`` 为 UTC 毫秒时间戳；非空时只返回 ``start_at >= since`` 的战斗。
    ``recent_days`` = 以项目**最后一场战斗**为基准的最近 N 天（本地自然日，含当天）；
    看板「最近两周」用它，团队暂停一段时间后仍能看到最后一段活动。
    ``since`` 与 ``recent_days`` 同时给出时以 ``since`` 为准。
    """
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    stmt = select(Fight).where(Fight.project_id == project_id, Fight.is_trash == 0)
    if session_id is not None:
        stmt = stmt.where(Fight.session_id == session_id)
    if since is not None:
        stmt = stmt.where(Fight.start_at >= since)
    elif recent_days is not None:
        latest = db.scalar(select(func.max(Fight.start_at)).where(
            Fight.project_id == project_id, Fight.is_trash == 0))
        if latest is not None:
            latest_day_start = combine(local_date(int(latest)), 0)
            cutoff = latest_day_start - (int(recent_days) - 1) * 86_400_000
            stmt = stmt.where(Fight.start_at >= cutoff)
    rows = list(db.scalars(stmt.order_by(Fight.start_at).offset(offset).limit(limit)))
    payloads = _fight_payloads(db, project_id, rows)
    return [_fight_out(f, payloads.get(int(f.id))) for f in rows]


@router.get("/fights/{fight_id}", response_model=FightOut)
def get_fight(fight_id: int, request: Request, db: Session = Depends(get_db)) -> FightOut:
    fight = db.get(Fight, fight_id)
    if not fight:
        raise HTTPException(status_code=404, detail="战斗不存在")
    project = project_or_404(db, fight.project_id)
    ensure_project_access(request, db, project)
    payload = _fight_payloads(db, fight.project_id, [fight]).get(int(fight.id))
    return _fight_out(fight, payload)


def _sessions_out(db: Session, sessions: list[RaidSession], project_id: int) -> list[SessionOut]:
    """一次性组装场次的计数 / 八位置覆盖 / 参战名单，避免逐场查询。"""
    ids = [s.id for s in sessions]
    counts = _group_counts(db, ids, only_kills=False)
    kills = _group_counts(db, ids, only_kills=True)
    covers = _session_cover(db, sessions, project_id)
    members = len(effective_identity_ids(db, project_id))
    participants = _session_participants(db, ids, project_id)
    progress = _session_progress(db, ids, project_id)
    first_reports: dict[int, tuple[str, str]] = {}
    if ids:
        for session_id, code, host in db.execute(
            select(Fight.session_id, Report.code, Report.host)
            .join(Report, Report.id == Fight.report_id)
            .where(Fight.session_id.in_(ids))
            .order_by(Fight.session_id, Fight.start_at)
        ).all():
            if session_id is not None and int(session_id) not in first_reports:
                first_reports[int(session_id)] = (str(code), str(host or "cn"))
    out: list[SessionOut] = []
    for s in sessions:
        cover, participant_count, missing = covers.get(s.id, ("none", 0, []))
        covered = 0 if cover == "none" else max(0, len(POSITION_ORDER) - len(missing))
        item = progress.get(s.id) or {}
        out.append(SessionOut(
            id=s.id, start_at=s.start_at, end_at=s.end_at, kind=s.kind,
            kind_label=kind_label(s.kind),
            kind_source=s.kind_source, occurrence_id=s.occurrence_id,
            fight_count=int(counts.get(s.id, 0)), kill_count=int(kills.get(s.id, 0)),
            cover=cover, cover_label=cover_label(cover, covered, len(POSITION_ORDER)),
            missing_positions=missing,
            member_count=members, participant_count=participant_count,
            participants=participants.get(s.id, []),
            best_total_progress=item.get("best_total_progress"),
            total_progress=item.get("best_total_progress"),
            furthest_phase=item.get("furthest_phase"),
            boss_remaining=item.get("boss_remaining"),
            report_code=first_reports.get(int(s.id), (None, None))[0],
            report_host=first_reports.get(int(s.id), (None, None))[1],
        ))
    return out


def _session_progress(db: Session, session_ids: list[int],
                      project_id: int) -> dict[int, dict]:
    """按场次聚合战斗进度：最佳总进度、最远阶段、该阶段 boss 剩余。"""
    if not session_ids:
        return {}
    rows = db.scalars(select(Fight).where(
        Fight.project_id == project_id,
        Fight.session_id.in_(session_ids),
        Fight.is_trash == 0,
    ))
    grouped: dict[int, list[Fight]] = {}
    for fight in rows:
        if fight.session_id is not None:
            grouped.setdefault(int(fight.session_id), []).append(fight)
    return {session_id: best_progress(fights) for session_id, fights in grouped.items()}


def _session_participants(db: Session, session_ids: list[int],
                          project_id: int) -> dict[int, list[SessionParticipantOut]]:
    """一个查询取回整页场次的参战者，按场次 + 身份去重后组装姓名/职业/职责/身份。

    0.2.0-beta4-B2-B：同一角色跨战斗换职业会映射到不同身份，因此去重键从
    ``character_id`` 改为 ``identity_id``；有效位置按逐场覆盖 > 单场覆盖 > 身份位置。
    0.5.0：``assignment_id`` / ``assignment_status`` / ``assignment_label`` 使用
    **严格匹配**（战斗当天在队 + 职业一致）；``identity_id`` 仍是旧的宽松映射。
    """
    if not session_ids:
        return {}
    roster = {}
    for character_id, job, position in db.execute(
            select(RosterAssignment.character_id, RosterAssignment.job,
                   RosterAssignment.position)
            .where(RosterAssignment.project_id == project_id)
            .order_by(RosterAssignment.starts_on, RosterAssignment.id)).all():
        roster.setdefault(int(character_id),
                          (True, job_role(job), position))
    buckets = session_identity_participants(db, session_ids)
    rows = db.execute(
        select(Fight.session_id, FightParticipant.character_id, FightParticipant.actor_id,
               FightParticipant.name_snapshot, FightParticipant.server_snapshot,
               FightParticipant.job, FightParticipant.role,
               FightParticipant.is_guest)
        .join(FightParticipant, FightParticipant.fight_id == Fight.id)
        .where(Fight.session_id.in_(session_ids), Fight.is_trash == 0)
        .order_by(Fight.start_at, FightParticipant.id)
    ).all()

    directory = IdentityDirectory(db, project_id)
    grouped: dict[int, dict[str, dict]] = {}
    for session_id, character_id, actor_id, name, server, job, role, is_guest in rows:
        if session_id is None:
            continue
        bucket = buckets.get(int(session_id))
        identity_id = (bucket.identity_by_actor.get(int(actor_id))
                       if bucket is not None else None)
        # 0.5.0：严格匹配 = 战斗当天在队 + 职业一致；没有时不会回落到别的安排。
        strict_id = (bucket.matched_by_actor.get(int(actor_id))
                     if bucket is not None else None)
        if identity_id is not None:
            key = f"i:{identity_id}"
        elif character_id is not None:
            key = f"c:{character_id}"
        else:
            key = f"a:{actor_id}"
        position = None
        if bucket is not None:
            position = (bucket.position_by_actor.get(int(actor_id))
                        or bucket.position_by_identity.get(identity_id))
        item = grouped.setdefault(int(session_id), {}).get(key)
        if item is None:
            grouped[int(session_id)][key] = {
                "character_id": character_id, "identity_id": identity_id,
                "server": server,
                "strict_id": strict_id,
                "name": name or "未知", "job": job, "role": role,
                "is_guest": bool(is_guest), "position": position,
            }
            continue
        # 同一个身份跨战斗可能出现多次：保留最近一次的非空姓名 / 职业 / 职责。
        if name:
            item["name"] = name
        if character_id is not None:
            item["character_id"] = character_id
        if job:
            item["job"] = job
        if role:
            item["role"] = role
        if position:
            item["position"] = position
        if strict_id is not None:
            item["strict_id"] = strict_id
        item["is_guest"] = item["is_guest"] or bool(is_guest)

    result: dict[int, list[SessionParticipantOut]] = {}
    for session_id, bucket in grouped.items():
        participants: list[SessionParticipantOut] = []
        for item in bucket.values():
            character_id = item["character_id"]
            identity_id = item["identity_id"]
            strict_id = item["strict_id"]
            member = directory.get(identity_id)
            strict_member = directory.get(strict_id)
            roster_item = roster.get(character_id) if character_id is not None else None
            position = item["position"] or (member.effective_position
                                            if member is not None else None)
            display = job_display(item["job"])
            icon = icon_for_identity(item["job"])
            if character_id is None:
                assignment_status = "no_roster"
            elif strict_id is not None:
                assignment_status = "matched"
            elif roster_item is not None:
                assignment_status = "unassigned"
            else:
                assignment_status = "no_roster"
            assignment_label = (
                identity_label(strict_member.name, strict_member.job,
                               strict_member.effective_position, strict_member.server)
                if strict_member is not None else "")
            participants.append(SessionParticipantOut(
                character_id=character_id,
                assignment_id=strict_id,
                assignment_status=assignment_status,
                assignment_label=assignment_label,
                identity_id=identity_id,
                identity_label=identity_label(item["name"], item["job"] or
                                              (member.job if member else None), position,
                                              member.server if member is not None else None),
                name=item["name"] or "未知",
                server=item.get("server") or (member.server if member is not None else None),
                job=display["job"],
                job_label=display["label"],
                role=(item["role"] or display["role"]
                      or (member.role if member is not None else None)
                      or (roster_item[1] if roster_item else None)
                      or job_role(item["job"])),
                position=position,
                is_member=identity_id is not None or roster_item is not None,
                is_guest=bool(item["is_guest"]) or (
                    character_id is not None and identity_id is None
                    and roster_item is None),
                icon=icon["file"],
                icon_kind=icon["kind"],
            ))
        participants.sort(key=_participant_sort_key)
        result[session_id] = participants
    return result


def _participant_sort_key(p: SessionParticipantOut) -> tuple[int, int, int, str]:
    """路人排最后；队员优先，再按 坦克 / 治疗 / 输出 / 未知 排序。"""
    return (1 if p.is_guest else 0, 0 if p.is_member else 1,
            ROLE_ORDER.get(p.role or "", 3), p.name)


def _group_counts(db: Session, session_ids: list[int], only_kills: bool) -> dict[int, int]:
    if not session_ids:
        return {}
    stmt = select(Fight.session_id, func.count()).where(Fight.session_id.in_(session_ids))
    if only_kills:
        stmt = stmt.where(Fight.is_kill == 1)
    return dict(db.execute(stmt.group_by(Fight.session_id)).all())


def _session_cover(db: Session, sessions: list[RaidSession],
                   project_id: int) -> dict[int, tuple[str, int, list[str]]]:
    """按场次的八位置覆盖：full / short / none，并给出缺失位置与参战人数。

    0.2.0-beta4-B2-B：参战者先映射到身份；有效位置按
    ``fight_position_override > session_position > identity.position``。
    同一身份跨多场时取最后一场的位置（与 /fights/{id}/positions 一致）。
    """
    from ..services.coverage import coverage_counts

    if not sessions:
        return {}
    ids = [int(s.id) for s in sessions]
    buckets = session_identity_participants(db, ids)
    # 每个班次参战者（去重 actor，用于人数；覆盖只用身份）
    rows = db.execute(
        select(Fight.session_id, FightParticipant.actor_id, Fight.id)
        .join(FightParticipant, FightParticipant.fight_id == Fight.id)
        .where(Fight.session_id.in_(ids))
    ).all()
    per_fight: dict[tuple[int, int], set[int]] = {}
    for session_id, actor_id, fight_id in rows:
        if session_id is None:
            continue
        per_fight.setdefault((int(session_id), int(fight_id)), set()).add(int(actor_id))
    participant_counts: dict[int, int] = {}
    for (session_id, _fight_id), actors in per_fight.items():
        participant_counts[session_id] = max(participant_counts.get(session_id, 0),
                                             len(actors))
    result: dict[int, tuple[str, int, list[str]]] = {}
    for session in sessions:
        sid = int(session.id)
        bucket = buckets.get(sid)
        positions = bucket.position_by_identity if bucket is not None else {}
        identities = bucket.identities if bucket is not None else set()
        cover = coverage_counts(positions[identity_id] for identity_id in identities
                                if identity_id in positions)
        state = "none" if not identities else ("full" if cover["full"] else "short")
        result[sid] = (state, participant_counts.get(sid, 0), cover["missing_positions"])
    return result


def _fight_payloads(db: Session, project_id: int,
                    fights: list[Fight]) -> dict[int, dict]:
    """批量组装单场覆盖 + 参战名单（列表 / 详情共用，避免逐场查询）。

    覆盖按「该场日期当天的在队队员位置 + 单场位置覆盖」计算，参战者来自
    ``fight_participant``；9 人名册只有 8 人上场时仍是 full（不是缺员）。
    """
    if not fights:
        return {}
    views = fight_views(db, project_id, fights)
    fight_ids = [int(fight.id) for fight in fights]
    directory = IdentityDirectory(db, project_id)
    roster = {}
    for character_id, job, position in db.execute(
            select(RosterAssignment.character_id, RosterAssignment.job,
                   RosterAssignment.position)
            .where(RosterAssignment.project_id == project_id)
            .order_by(RosterAssignment.starts_on, RosterAssignment.id)).all():
        roster.setdefault(int(character_id), (job_role(job), position))
    rows = db.execute(
        select(FightParticipant.fight_id, FightParticipant.actor_id,
               FightParticipant.character_id, FightParticipant.name_snapshot,
               FightParticipant.server_snapshot, FightParticipant.job,
               FightParticipant.role, FightParticipant.matched_by,
               FightParticipant.is_guest)
        .where(FightParticipant.fight_id.in_(fight_ids))
        .order_by(FightParticipant.id)
    ).all()
    grouped: dict[int, list] = {}
    for row in rows:
        grouped.setdefault(int(row.fight_id), []).append(row)

    result: dict[int, dict] = {}
    for fight in fights:
        view = views.get(int(fight.id)) or {
            "cover": "none", "missing_positions": [], "positions": {},
            "identity_by_actor": {}, "position_by_actor": {},
        }
        positions = view.get("positions") or {}
        identity_by_actor = view.get("identity_by_actor") or {}
        matched_by_actor = view.get("matched_by_actor") or {}
        position_by_actor = view.get("position_by_actor") or {}
        participants: list[ParticipantOut] = []
        for row in grouped.get(int(fight.id), []):
            character_id = int(row.character_id) if row.character_id is not None else None
            identity_id = identity_by_actor.get(int(row.actor_id))
            member = directory.get(identity_id)
            roster_item = roster.get(character_id) if character_id is not None else None
            position = position_by_actor.get(int(row.actor_id)) \
                or positions.get(identity_id) \
                or (member.effective_position if member is not None else None)
            display = job_display(row.job)
            icon = icon_for_identity(row.job)
            is_member = identity_id is not None
            # 0.5.0：matched / unassigned / no_roster（严格匹配，不做职业回落）。
            strict_id = matched_by_actor.get(int(row.actor_id))
            if character_id is None:
                assignment_status = "no_roster"
            elif strict_id is not None:
                assignment_status = "matched"
            elif character_id in roster:
                assignment_status = "unassigned"
            else:
                assignment_status = "no_roster"
            strict_member = directory.get(strict_id)
            assignment_label = (
                identity_label(strict_member.name, strict_member.job,
                               strict_member.effective_position, strict_member.server)
                if strict_member is not None else "")
            participants.append(ParticipantOut(
                actor_id=int(row.actor_id),
                character_id=character_id,
                assignment_id=strict_id,
                assignment_status=assignment_status,
                assignment_label=assignment_label,
                identity_id=identity_id,
                identity_label=identity_label(
                    row.name_snapshot or (member.name if member is not None else None),
                    row.job or (member.job if member is not None else None), position,
                    row.server_snapshot or (member.server if member is not None else None)),
                name=row.name_snapshot or "未知",
                server=row.server_snapshot,
                job=row.job,
                job_label=display["label"],
                role=row.role or display["role"]
                or (member.role if member is not None else None)
                or (roster_item[0] if roster_item else None)
                or job_role(row.job),
                position=position,
                matched_by=row.matched_by or "none",
                is_member=is_member,
                is_guest=bool(row.is_guest) or (character_id is not None and not is_member),
                icon=icon["file"],
                icon_kind=icon["kind"],
            ))
        participants.sort(key=_participant_sort_key)
        result[int(fight.id)] = {
            "cover": view["cover"],
            "missing_positions": view["missing_positions"],
            "participants": participants,
        }
    return result


def _fight_out(fight: Fight, payload: dict | None = None) -> FightOut:
    if fight.is_kill:
        phase = "KILL"
    elif fight.last_phase:
        phase = f"P{fight.last_phase}"
    else:
        phase = "全程"
    # 0.1.9：canonical 阶段名（过滤 intermission）。旧报告没有元数据时保持 None，
    # 前端回退到 P{last_phase}；阶段号本身仍来自 FFLogs 的 lastPhase。
    labels = fight_phase_labels(fight)
    index = fight.last_phase
    if index is None:
        index = len(phase_layout(fight)["bounds"]) or None
    display = labels[index - 1] if index and 1 <= index <= len(labels) else None
    payload = payload or {}
    cover = payload.get("cover") or fight.roster_cover
    missing = list(payload.get("missing_positions") or [])
    covered = 0 if not cover or cover == "none" else max(
        0, len(POSITION_ORDER) - len(missing))
    return FightOut(
        id=fight.id, fight_id=fight.fight_id, session_id=fight.session_id,
        zone_name=fight.zone_name, start_at=fight.start_at, end_at=fight.end_at,
        dur_ms=fight.dur_ms, is_kill=bool(fight.is_kill), phase=phase, boss_pct=fight.boss_pct,
        fight_pct=fight.fight_pct, total_progress=total_progress(fight),
        last_phase=fight.last_phase,
        phase_label=display["phase_label"] if display else None,
        phase_name=display["phase_name"] if display else None,
        cover=cover, roster_cover=cover,
        cover_label=cover_label(cover, covered, len(POSITION_ORDER)),
        missing_positions=missing,
        participants=list(payload.get("participants") or []),
        comp_hash=fight.comp_hash,
    )
