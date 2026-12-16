"""名册辅助：本项目每人的职业集合、名册出参组装，以及后补名册时回填历史参战行。"""

from __future__ import annotations

import hashlib

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.text import display_text, norm_key
from ..core.timeutil import local_date
from ..models import (
    Character, Fight, FightParticipant, RosterAssignment, now_ms,
)
from .assignments import assignments_by_identity_for_day, create_assignment
from .fight_identity import build_fight_views
from .jobs import canonical_job, job_display, job_role, job_sort_key
from .jobicons import icon_for_identity
from .labels import identity_label as identity_display_label
from .members import (
    EARLIEST_DAY, assignment_rows, canonical_member_job, exclusive_end,
    member_character_ids, member_position,
)
from .positions import auto_position, normalize_position
from .tenure import Span, default_join_date, identity_spans, in_team


def roster_jobs(db: Session, project_id: int) -> dict[int, list[str]]:
    """返回 {character_id: [英文职业全名]}；只统计本项目参战记录。

    同一角色多职业时按坦克/治疗/输出标准顺序去重排序。
    """
    rows = db.execute(
        select(FightParticipant.character_id, FightParticipant.job)
        .join(Fight, Fight.id == FightParticipant.fight_id)
        .where(
            Fight.project_id == project_id,
            Fight.is_trash == 0,
            FightParticipant.character_id.is_not(None),
            FightParticipant.job.is_not(None),
            FightParticipant.job != "",
        )
        .distinct()
    ).all()
    grouped: dict[int, set[str]] = {}
    for character_id, job in rows:
        canonical = canonical_job(job)
        if not character_id or not canonical:
            continue
        grouped.setdefault(int(character_id), set()).add(canonical)
    return {
        character_id: sorted(jobs, key=job_sort_key)
        for character_id, jobs in grouped.items()
    }


def _candidate_rows(db: Session, project_id: int) -> list[dict]:
    """日志里出现、但当前不在名册里的参战者（未过滤、未分页）。"""
    roster_rows = db.execute(
        select(RosterAssignment.character_id, Character.name_norm,
               Character.server_norm)
        .join(Character, Character.id == RosterAssignment.character_id)
        .where(RosterAssignment.project_id == project_id)
    ).all()
    roster_ids = {int(row[0]) for row in roster_rows}
    roster_keys = {(row[1], row[2]) for row in roster_rows if row[1] and row[2]}

    rows = db.execute(
        select(FightParticipant.character_id, FightParticipant.name_snapshot,
               FightParticipant.server_snapshot, FightParticipant.job, Fight.start_at)
        .join(Fight, Fight.id == FightParticipant.fight_id)
        .where(Fight.project_id == project_id)
    ).all()

    merged: dict[tuple[str, str], dict] = {}
    for character_id, raw_name, raw_server, job, start_at in rows:
        name, server = display_text(raw_name), display_text(raw_server)
        name_norm, server_norm = norm_key(name), norm_key(server)
        if not name_norm or not server_norm:
            continue
        if (character_id is not None and int(character_id) in roster_ids) \
                or (name_norm, server_norm) in roster_keys:
            continue
        key = (name_norm, server_norm)
        item = merged.get(key)
        if item is None:
            merged[key] = {
                "character_id": int(character_id) if character_id is not None else None,
                "name": name, "server": server, "job": job or None,
                "count": 1, "last_seen": start_at,
            }
            continue
        item["count"] += 1
        if start_at is not None and (item["last_seen"] is None or start_at >= item["last_seen"]):
            item["last_seen"] = start_at
            item["name"] = name
            item["server"] = server
            item["job"] = job or item["job"]
        if item["character_id"] is None and character_id is not None:
            item["character_id"] = int(character_id)

    candidates = sorted(
        merged.values(),
        key=lambda row: (-row["count"], -(row["last_seen"] or 0),
                         row["name"].lower(), row["server"].lower(),
                         row["character_id"] or 0),
    )
    for row in candidates:
        display = job_display(row.get("job"))
        icon = icon_for_identity(row.get("job"))
        row["job_label"] = display.get("label")
        row["job_short"] = display.get("short")
        row["icon"] = icon["file"]
        row["icon_kind"] = icon["kind"]
    return candidates


def _candidate_haystack(row: dict) -> str:
    display = job_display(row.get("job"))
    canonical = canonical_job(row.get("job")) or ""
    parts = [
        row.get("name") or "", row.get("server") or "", row.get("job") or "",
        canonical, canonical.replace(" ", ""),
        display.get("label") or "", display.get("short") or "", display.get("abbr") or "",
    ]
    return " ".join(str(part).lower() for part in parts if part)


def filter_candidates(rows: list[dict], q: str | None) -> list[dict]:
    """按名字 / 区服 / 职业（英文、中文全名、短名、缩写）搜索；大小写不敏感。"""
    text = (q or "").strip().lower()
    if not text:
        return rows
    return [row for row in rows if text in _candidate_haystack(row)]


def roster_candidates(db: Session, project_id: int, limit: int = 200,
                      q: str | None = None) -> list[dict]:
    """日志里出现、但当前不在名册里的参战者（兼容旧调用：返回裸列表）。"""
    rows = filter_candidates(_candidate_rows(db, project_id), q)
    return rows[:max(1, min(int(limit), 500))]


def roster_candidates_page(db: Session, project_id: int, q: str | None = None,
                           page: int = 1, page_size: int = 50) -> dict:
    """0.2.0-beta4-B1 候选分页：稳定排序 + 搜索 + items/total/pages。"""
    page = max(1, int(page))
    page_size = max(1, min(int(page_size), 200))
    rows = filter_candidates(_candidate_rows(db, project_id), q)
    total = len(rows)
    pages = max(1, (total + page_size - 1) // page_size) if total else 1
    start = (page - 1) * page_size
    items = rows[start:start + page_size]
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": pages,
        "has_more": page < pages,
    }


def backfill_character(db: Session, project_id: int, character: Character) -> dict:
    """按名字+区服把历史参战者挂到刚加入名册的角色上。

    - 不删除任何已有行，只补参战者 character_id；
    - 重算受影响战斗的 comp_hash / roster_cover；
    - 不触发任何 FFLogs 抓取，缺的场次留给之后的同步任务补。
    """
    if int(character.project_id or 0) != int(project_id):
        return {"participants": 0, "fights": 0}
    name_norm = character.name_norm or norm_key(character.name)
    server_norm = character.server_norm or norm_key(character.server)
    if not name_norm or not server_norm:
        return {"participants": 0, "fights": 0}

    participants = list(db.scalars(
        select(FightParticipant)
        .join(Fight, Fight.id == FightParticipant.fight_id)
        .where(Fight.project_id == project_id)
    ))
    matched = [
        p for p in participants
        if (norm_key(p.name_snapshot) == name_norm
            and norm_key(p.server_snapshot or "") == server_norm)
    ]
    if not matched:
        return {"participants": 0, "fights": 0}

    fight_ids = {p.fight_id for p in matched}
    for participant in matched:
        participant.character_id = character.id
        participant.matched_by = "name_server"
        participant.is_guest = 0

    db.flush()
    _refresh_fight_cover(db, project_id, fight_ids)
    return {
        "participants": len(matched),
        "fights": len(fight_ids),
    }


def backfill_added_roster(db: Session, project_id: int, character_ids: set[int]) -> dict:
    """批量回填；用于 PUT 名册时只处理新加入的角色。"""
    if not character_ids:
        return {"characters": 0, "participants": 0, "fights": 0}
    characters = list(db.scalars(select(Character).where(
        Character.id.in_(character_ids),
        Character.project_id == int(project_id),
    )))
    total = {"characters": 0, "participants": 0, "fights": 0}
    for character in characters:
        result = backfill_character(db, project_id, character)
        total["characters"] += 1
        for key in ("participants", "fights"):
            total[key] += int(result.get(key) or 0)
    return total


def _refresh_fight_cover(db: Session, project_id: int, fight_ids: set[int]) -> None:
    from .coverage import refresh_fight_covers

    fights: list[Fight] = []
    for fight_id in fight_ids:
        fight = db.get(Fight, fight_id)
        if not fight or fight.project_id != project_id:
            continue
        ids = set(db.scalars(select(FightParticipant.character_id).where(
            FightParticipant.fight_id == fight_id,
            FightParticipant.character_id.is_not(None),
        )))
        fight.comp_hash = _comp_hash(ids)
        fights.append(fight)
    # 0.2.0-beta4-A：覆盖 = 当天有效名册位置 + 本场参战者（多余人 / 路人按规则处理）。
    refresh_fight_covers(db, project_id, fights)
    db.flush()


def _comp_hash(ids: set[int]) -> str | None:
    if not ids:
        return None
    raw = ",".join(str(i) for i in sorted(ids)).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:16]


def unregistered_detail_by_character(db: Session, project_id: int) -> dict[int, list[dict]]:
    """{character_id: 未登记身份明细}（与场次页 assignment_status 同口径）。

    「未登记身份」= 该角色的参战行按严格匹配（战斗当天在队 + 职业一致）
    落不到任何名册 assignment：当天不在队 / 职业对不上（换职业、改名期、
    补录遗漏）。路人（character_id 为空）不在此统计，他们走候选补录流程。
    每条明细：fight_id（内部 id）、ext_id（FFLogs 场次号）、date（开始毫秒）、
    label（展示用「MM-DD 第N把」）、job（该场参战职业）。按时间从最早开始排列。
    """
    fights = list(db.scalars(
        select(Fight).where(Fight.project_id == project_id, Fight.is_trash == 0)
    ))
    if not fights:
        return {}
    views = build_fight_views(db, project_id, fights)
    fight_by_id = {int(f.id): f for f in fights}
    rows = db.execute(
        select(FightParticipant.fight_id, FightParticipant.actor_id,
               FightParticipant.character_id, FightParticipant.job)
        .where(FightParticipant.fight_id.in_([int(fight.id) for fight in fights]))
    ).all()
    out: dict[int, list[dict]] = {}
    for fight_id, actor_id, character_id, job in rows:
        if character_id is None:
            continue
        view = views.get(int(fight_id))
        if view is None or int(actor_id) in (view.get("matched_by_actor") or {}):
            continue
        fight = fight_by_id.get(int(fight_id))
        if fight is None:
            continue
        from ..core.timeutil import to_local
        dt = to_local(int(fight.start_at))
        out.setdefault(int(character_id), []).append({
            "fight_id": int(fight.id),
            "ext_id": int(fight.fight_id or 0),
            "date": int(fight.start_at),
            "label": f"{dt.month:02d}-{dt.day:02d} 第{int(fight.fight_id or 0)}把",
            "job": str(job or ""),
        })
    for items in out.values():
        items.sort(key=lambda item: int(item["date"]))
    return out


# ---------------------------------------------------------------- 名册出参（0.2.0）

def add_roster_from_logs(db: Session, project_id: int, items: list,
                         progress=None, ignore_errors: bool = False) -> dict:
    """把「日志里出现的人」加入名册并回填历史参战。

    同步接口与异步任务（``roster_pull``）共用同一实现：

    * ``progress(done, total, added, backfilled, errors)`` 每处理完一个人调用一次；
    * ``ignore_errors=True`` 时单个人失败只记入 ``errors``，继续处理后续；
      否则第一个异常直接抛出（同步接口保持原行为）。
    """
    from .attendance import project_day_one

    items = list(items or [])
    total = len(items)
    used_positions = {row for row in db.scalars(select(RosterAssignment.position).where(
        RosterAssignment.project_id == project_id)) if row}
    join_default = default_join_date(db, project_id, project_day_one(db, project_id))
    added = 0
    backfilled = {"characters": 0, "participants": 0, "fights": 0}
    errors: list[str] = []

    def field(item, name: str, default=None):
        if isinstance(item, dict):
            return item.get(name, default)
        return getattr(item, name, default)

    for index, item in enumerate(items, start=1):
        name = display_text(field(item, "name"))
        server = display_text(field(item, "server"))
        job = field(item, "job")
        try:
            if not name or not server:
                raise ValueError("名字与区服不能为空")
            nn, sn = norm_key(name), norm_key(server)
            with db.begin_nested():
                character = db.scalar(select(Character).where(
                    Character.project_id == int(project_id),
                    Character.name_norm == nn,
                    Character.server_norm == sn,
                ))
                if not character:
                    # 0.6.0：角色属于项目；其它项目里的同名角色绝不会被复用。
                    character = Character(project_id=int(project_id),
                                          name=name, name_norm=nn, server=server,
                                          server_norm=sn, job=job,
                                          created_at=now_ms())
                    db.add(character)
                    db.flush()
                existing = db.scalar(select(RosterAssignment.id).where(
                    RosterAssignment.project_id == project_id,
                    RosterAssignment.character_id == character.id).limit(1))
                if existing is None:
                    role = job_role(job or character.job)
                    position = resolved_position(role, job or character.job, None,
                                                 used_positions)
                    used_positions.add(position)
                    # 0.5.0：从日志补人时按「现役不满 8 人 → Day1，否则今天」入队。
                    create_assignment(
                        db, project_id, character_id=int(character.id),
                        job=job or character.job, position=position,
                        kind="regular",
                        starts_on=join_default or project_day_one(db, project_id)
                        or EARLIEST_DAY,
                    )
                    added += 1
                db.flush()
                result = backfill_character(db, project_id, character)
            backfilled["characters"] += 1
            for key in ("participants", "fights"):
                backfilled[key] += int(result.get(key) or 0)
        except Exception as exc:  # noqa: BLE001
            if not ignore_errors:
                raise
            errors.append(f"{name or f'#{index}'}: {exc}")
        if progress is not None:
            progress(index, total, added, backfilled, list(errors))

    return {"added": added, "backfilled": backfilled, "errors": errors}


def roster_payload(db: Session, project_id: int, day: str | None = None) -> list[dict]:
    """名册接口的完整出参：**一行 = 一条 assignment**（0.5.0）。

    * ``assignment_id`` 是新的主键；``identity_id`` 为同值兼容别名；
    * ``job`` / ``position`` / ``kind`` / ``starts_on`` / ``ends_on`` 是该成员
      在这个坑位上的字段；``joined_on`` / ``left_on`` 是旧口径别名
      （``left_on`` = ``ends_on`` 次日，结束日不含）；
    * ``in_team`` / ``tenure`` 由 assignment 日期计算；
    * ``jobs`` 仍按角色在项目里的历史参战职业，同角色多 assignment 共享。
    """
    today = day or local_date(now_ms())
    jobs_map = roster_jobs(db, project_id)
    spans = identity_spans(db, project_id)
    unregistered = unregistered_detail_by_character(db, project_id)
    # 当前（today / 指定日期）生效的手动安排，随名册一起返回给前端。
    current_assignments = assignments_by_identity_for_day(db, project_id, today)
    rows = db.execute(
        select(RosterAssignment, Character)
        .join(Character, Character.id == RosterAssignment.character_id)
        .where(RosterAssignment.project_id == project_id)
        .order_by(Character.name, RosterAssignment.starts_on, RosterAssignment.id)
    ).all()
    first_by_character: dict[int, int] = {}
    for assignment, _character in rows:
        first_by_character.setdefault(int(assignment.character_id), int(assignment.id))
    items: list[dict] = []
    for assignment, character in rows:
        identity_id = int(assignment.id)
        character_id = int(character.id)
        own_job = canonical_member_job(assignment.job, character)
        historical = list(jobs_map.get(character_id, []))
        jobs = [own_job] if own_job else (historical[:1] or [])
        icon = icon_for_identity(own_job)
        display = job_display(own_job)
        bucket = spans.get(identity_id, [])
        assignment_bucket = current_assignments.get(identity_id) or {}
        position = assignment.position or member_position(assignment)
        kind = (assignment.kind or "regular").strip().lower()
        tenure_rows = []
        for span in bucket:
            item = span.as_dict()
            item["source"] = ("primary" if first_by_character.get(character_id) == identity_id
                              else "extra")
            tenure_rows.append(item)
        items.append({
            # 旧字段：id = assignment id（0.5.0 起不再有 project_roster 行 id）。
            "id": identity_id,
            "identity_id": identity_id,
            "assignment_id": identity_id,
            "identity_label": identity_display_label(character.name, own_job, position),
            "is_primary": first_by_character.get(character_id) == identity_id,
            "character_id": character_id,
            "name": character.name,
            "server": character.server,
            "job": own_job,
            "jobs": jobs,
            "job_short": display.get("short"),
            "role": job_role(own_job) or "unknown",
            "position": position,
            "position_inferred": False,
            "kind": kind,
            "in_team": in_team(bucket, today),
            "starts_on": assignment.starts_on,
            "ends_on": assignment.ends_on,
            "joined_on": assignment.starts_on,
            "left_on": exclusive_end(assignment.ends_on),
            "note": assignment.note,
            "icon": icon["file"],
            "icon_kind": icon["kind"],
            "icon_label": icon["label"],
            "tenure": tenure_rows,
            # 该角色以未登记身份出现的战斗场数（0 = 不显示徽标）。
            "unregistered_fights": len(unregistered.get(character_id) or []),
            # 未登记明细（旧→新，最多 30 条；前端点徽标展开）。
            "unregistered_detail": (unregistered.get(character_id) or [])[:30],
            # 当天生效的手动安排（没有时全部为 None）。
            "assignment_id_current": assignment_bucket.get("id"),
            "assignment_kind": assignment_bucket.get("kind") or kind,
            "assignment_kind_label": assignment_bucket.get("kind_label"),
            "assignment_position": assignment_bucket.get("position") or position,
            "assignment_starts_on": assignment_bucket.get("starts_on"),
            "assignment_ends_on": assignment_bucket.get("ends_on"),
            "assignment": dict(assignment_bucket) if assignment_bucket else {
                "id": identity_id, "assignment_id": identity_id, "kind": kind,
                "position": position, "starts_on": assignment.starts_on,
                "ends_on": assignment.ends_on, "note": assignment.note,
            },
        })
    return items


def resolved_position(role: str | None, job: str | None, explicit: str | None,
                      used: set[str]) -> str:
    """写名的位置：显式值优先（校验），否则按职责自动补一个。"""
    if explicit:
        value = normalize_position(explicit)
        if value:
            return value
    return auto_position(role or job_role(job), used)
