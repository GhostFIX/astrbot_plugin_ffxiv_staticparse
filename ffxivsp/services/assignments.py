"""0.5.0 名册安排（``roster_assignment``）：唯一的物理名册成员。

口径：

* 一行 = 一名队员在 ``[starts_on, ends_on]``（本地日期**闭区间**）内以某个
  ``job + position`` 存在于项目；``ends_on`` 为空 = 一直生效；
* **assignment 就是名册**：某天的应到 = 覆盖当天、且 ``kind`` 为任意业务类型的
  assignment（regular / trial / substitute / alt 都算，与旧 P0 口径一致）；
* 同一角色可以有多条 assignment（换职业 / 换位置 / 离队再入队），互不合并；
* ``identity_id`` 是 0.5.0 之前的 ``roster_identity`` 回滚溯源列，新写入可空；
* 旧接口 / 旧数据返回的 ``identity_id`` 与 ``assignment_id`` 同值，便于平滑
  过渡；新客户端应使用 ``assignment_id``。
"""

from __future__ import annotations

from datetime import date
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.timeutil import date_str, parse_date
from ..models import Character, RosterAssignment, now_ms
from .jobs import canonical_job, job_role
from .labels import identity_label
from .members import (
    ASSIGNMENT_KINDS, MemberError, MemberNotFound,
    assignment_character_map, canonical_member_job, effective_assignment_ids,
    exclusive_end, get_assignment as get_member_assignment, inclusive_end,
    member_position, members_by_character, open_assignment_dates, resolve_assignment,
)
from .positions import default_position_for_job, normalize_position

ASSIGNMENT_KIND_LABEL: dict[str, str] = {
    "regular": "常驻",
    "trial": "试用",
    "substitute": "替补",
    "alt": "小号",
}


class AssignmentError(MemberError):
    """assignment 业务错误（接口层默认 422）。"""


class AssignmentNotFound(MemberNotFound):
    """assignment 不存在（接口层 404）。"""


# ---------------------------------------------------------------- 基础校验


def normalize_day(value: str | None, *, field: str = "日期") -> str | None:
    """校验并归一化 ``YYYY-MM-DD``；None / 空串返回 None。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return date_str(parse_date(text))
    except ValueError as exc:
        raise AssignmentError(f"{field} 需要合法的 YYYY-MM-DD 日期") from exc


def normalize_kind(value: str | None) -> str:
    text = (value or "").strip().lower() or "regular"
    if text not in ASSIGNMENT_KINDS:
        raise AssignmentError("名单类型只能是常驻 / 试用 / 替补 / 小号")
    return text


def kind_label(kind: str | None) -> str:
    return ASSIGNMENT_KIND_LABEL.get((kind or "").strip().lower(), kind or "")


def _resolve_position(value: str | None, job: str | None) -> str:
    try:
        explicit = normalize_position(value)
    except ValueError as exc:
        raise AssignmentError(str(exc)) from exc
    position = explicit or default_position_for_job(job)
    if not position:
        raise AssignmentError("位置不能为空（该职业也没有默认位置）")
    return position


def _resolve_job(db: Session, character: Character, job: str | None) -> str:
    """assignment 的规范职业；显式 job > 角色主职业 > 兜底。"""
    return canonical_member_job(canonical_job(job), character)


def _check_owner(db: Session, project_id: int,
                 owner_character_id: int | None) -> int | None:
    if owner_character_id is None:
        return None
    owner = db.get(Character, int(owner_character_id))
    if owner is None or int(owner.project_id or 0) != int(project_id):
        raise AssignmentError("关联主号不存在或不属于当前项目")
    return int(owner.id)


def _validate_dates(starts_on: str | None, ends_on: str | None
                    ) -> tuple[str, str | None]:
    start = normalize_day(starts_on, field="开始日期")
    end = normalize_day(ends_on, field="结束日期")
    if not start:
        raise AssignmentError("开始日期不能为空")
    if end is not None and end < start:
        raise AssignmentError("结束日期不能早于开始日期")
    return start, end


# ---------------------------------------------------------------- 读


def get_assignment(db: Session, assignment_id: int) -> RosterAssignment:
    row = db.get(RosterAssignment, int(assignment_id))
    if row is None:
        raise AssignmentNotFound("安排不存在")
    return row


def _payload_row(db: Session, assignment: RosterAssignment, *,
                 character: Character | None = None,
                 owner: Character | None = None) -> dict:
    if character is None:
        character = db.get(Character, int(assignment.character_id))
    if owner is None and assignment.owner_character_id is not None:
        owner = db.get(Character, int(assignment.owner_character_id))
    job = canonical_member_job(assignment.job, character)
    name = character.name if character is not None else ""
    position = assignment.position or member_position(assignment)
    kind = (assignment.kind or "regular").strip().lower()
    return {
        "id": int(assignment.id),
        "assignment_id": int(assignment.id),
        "project_id": int(assignment.project_id),
        "character_id": int(assignment.character_id),
        "name": name,
        "server": character.server if character is not None else "",
        "job": job,
        "role": job_role(job),
        "identity_id": int(assignment.id),
        "identity_label": identity_label(
            name, job, position, character.server if character is not None else ""),
        "position": position,
        "kind": kind,
        "kind_label": kind_label(kind),
        "starts_on": assignment.starts_on,
        "ends_on": assignment.ends_on,
        "joined_on": assignment.starts_on,
        "left_on": exclusive_end(assignment.ends_on),
        "membership_status": "no_legacy",
        "membership_warning": None,
        "owner_character_id": (int(assignment.owner_character_id)
                               if assignment.owner_character_id is not None else None),
        "owner_name": owner.name if owner is not None else None,
        "note": assignment.note,
        "created_at": assignment.created_at,
        "updated_at": assignment.updated_at,
    }


def assignment_payload(db: Session, assignment_id: int) -> dict:
    return _payload_row(db, get_assignment(db, assignment_id))


def list_assignments(db: Session, project_id: int, *,
                     day: str | None = None) -> list[dict]:
    """项目的全部安排；``day`` 非空时只返回覆盖当天的行（闭区间）。"""
    stmt = select(RosterAssignment).where(
        RosterAssignment.project_id == project_id)
    if day is not None:
        day = normalize_day(day, field="日期")
        stmt = stmt.where(
            RosterAssignment.starts_on <= day,
            (RosterAssignment.ends_on.is_(None)) | (RosterAssignment.ends_on >= day),
        )
    rows = list(db.scalars(stmt.order_by(
        RosterAssignment.starts_on, RosterAssignment.id)))
    if not rows:
        return []
    character_ids = {int(row.character_id) for row in rows}
    character_ids.update(int(row.owner_character_id) for row in rows
                         if row.owner_character_id is not None)
    characters = {
        int(character.id): character
        for character in db.scalars(select(Character).where(
            Character.id.in_(character_ids)))
    } if character_ids else {}
    return [
        _payload_row(
            db, row,
            character=characters.get(int(row.character_id)),
            owner=characters.get(int(row.owner_character_id))
            if row.owner_character_id is not None else None,
        )
        for row in rows
    ]


# ---------------------------------------------------------------- 应到口径


def project_has_assignments(db: Session, project_id: int) -> bool:
    """项目是否有任何 assignment（0.5.0 起名册即 assignment）。"""
    return db.scalar(select(RosterAssignment.id).where(
        RosterAssignment.project_id == project_id).limit(1)) is not None


def _covers(assignment: RosterAssignment, day: str) -> bool:
    if not assignment.starts_on or day < assignment.starts_on:
        return False
    return assignment.ends_on is None or day <= assignment.ends_on


def assignment_expected_ids_map(db: Session, project_id: int,
                                days) -> dict[str, set[int]]:
    """``{日期: 应到 assignment id 集合}``（闭区间；所有 kind 都算）。"""
    wanted = {str(day) for day in days if day}
    if not wanted:
        return {}
    rows = list(db.scalars(select(RosterAssignment).where(
        RosterAssignment.project_id == project_id)))
    return {
        day: {int(row.id) for row in rows if _covers(row, day)}
        for day in wanted
    }


def assignment_positions_map(db: Session, project_id: int,
                             days) -> dict[str, dict[int, str]]:
    """``{日期: {应到 assignment: 有效站位}}``。

    站位取 assignment 自己的 ``position``，缺失时回落到职业默认。同一角色同一天
    有多条 assignment 时分别返回（同一角色可以多位置）。
    """
    wanted = {str(day) for day in days if day}
    if not wanted:
        return {}
    rows = list(db.scalars(select(RosterAssignment).where(
        RosterAssignment.project_id == project_id)))
    result: dict[str, dict[int, str]] = {day: {} for day in wanted}
    for day in wanted:
        for row in rows:
            if not _covers(row, day):
                continue
            position = row.position or member_position(row)
            if position:
                result[day][int(row.id)] = position
    return result


def assignments_by_identity_for_day(db: Session, project_id: int,
                                    day: str) -> dict[int, dict]:
    """``{assignment id: 当天生效的一条安排}``（名册出参用）。

    旧函数名保留；键是 assignment id（= 旧 identity id 的兼容别名）。
    """
    day = normalize_day(day, field="日期") or day
    rows = list(db.scalars(select(RosterAssignment).where(
        RosterAssignment.project_id == project_id,
        RosterAssignment.starts_on <= day,
    ).order_by(RosterAssignment.starts_on, RosterAssignment.id)))
    result: dict[int, dict] = {}
    for row in rows:
        if not _covers(row, day):
            continue
        kind = (row.kind or "regular").strip().lower()
        result[int(row.id)] = {
            "id": int(row.id),
            "assignment_id": int(row.id),
            "kind": kind,
            "kind_label": kind_label(kind),
            "position": row.position,
            "starts_on": row.starts_on,
            "ends_on": row.ends_on,
            "note": row.note,
        }
    return result


def expected_identity_ids(db: Session, project_id: int, day: str,
                          rest_ids=None) -> set[int]:
    """某天的应到 assignment id；显式 ``rest_ids`` 会从应到集合中移除。"""
    ids = assignment_expected_ids_map(db, project_id, [day]).get(day, set())
    if not ids:
        # 兼容尚未跑 0.5.0 迁移的旧库 / 直接构造的旧数据：回落到 tenure。
        ids = effective_assignment_ids(db, project_id, day)
    return set(ids) - {int(value) for value in (rest_ids or [])}


def expected_identity_ids_or_none(db: Session, project_id: int,
                                  day: str) -> set[int] | None:
    """有 assignment 时返回 assignment 应到集合，否则 None（调用方回退 tenure）。"""
    if not project_has_assignments(db, project_id):
        return None
    return assignment_expected_ids_map(db, project_id, [day]).get(day, set())


# ---------------------------------------------------------------- 写


def create_assignment(db: Session, project_id: int, *,
                      character_id: int | None = None,
                      assignment_id: int | None = None,
                      job: str | None = None,
                      position: str | None = None,
                      kind: str = "regular",
                      starts_on: str | None = None,
                      ends_on: str | None = None,
                      owner_character_id: int | None = None,
                      note: str | None = None) -> RosterAssignment:
    """新建一条物理名册安排。

    * ``job`` 必填（``AssignmentIn`` 校验）；服务层仍允许从角色主职业兜底；
    * ``starts_on`` 必填；省略时对 regular 用 Day1、其它 kind 报错；
    * ``assignment_id`` 参数仅用于内部克隆（同一 assign 的新区间），API 不暴露。
    """
    if character_id is None and assignment_id is not None:
        source = get_assignment(db, assignment_id)
        character_id = int(source.character_id)
    if character_id is None:
        raise AssignmentError("请选择角色")
    character = db.get(Character, int(character_id))
    if character is None or int(character.project_id or 0) != int(project_id):
        raise AssignmentError("角色不存在或不属于当前项目")
    if job is None:
        job = character.job
    job_value = _resolve_job(db, character, job)
    position_value = _resolve_position(position, job_value)
    kind_value = normalize_kind(kind)
    start, end = _validate_dates(starts_on, ends_on)
    owner = _check_owner(db, int(project_id), owner_character_id)
    row = RosterAssignment(
        project_id=int(project_id), character_id=int(character_id),
        job=job_value, position=position_value, kind=kind_value,
        starts_on=start, ends_on=end, owner_character_id=owner,
        note=note, created_at=now_ms(), updated_at=now_ms(),
    )
    db.add(row)
    db.flush()
    return row


def update_assignment(db: Session, assignment: RosterAssignment, *,
                      fields: dict) -> RosterAssignment:
    """部分更新；``fields`` 来自 ``model_dump(exclude_unset=True)``。

    ``job`` / ``position`` 会重新校验并派生；``starts_on`` 不能置空，
    ``ends_on`` / ``owner_character_id`` / ``note`` 可以显式置空。
    """
    incoming = set(fields)
    if "character_id" in fields or "assignment_id" in fields:
        character_id = fields.pop("character_id", assignment.character_id)
        assignment.character_id = int(character_id)

    character = db.get(Character, int(assignment.character_id))
    if character is None or int(character.project_id or 0) != int(assignment.project_id):
        raise AssignmentError("角色不存在或不属于当前项目")
    if "job" in fields:
        assignment.job = _resolve_job(db, character, fields.pop("job"))
    if "position" in fields:
        assignment.position = _resolve_position(fields.pop("position"), assignment.job)
    elif "job" in fields and not assignment.position:
        assignment.position = _resolve_position(None, assignment.job)
    if "kind" in fields:
        assignment.kind = normalize_kind(fields.pop("kind"))

    if "starts_on" in fields or "ends_on" in fields:
        start_value = fields.pop("starts_on", assignment.starts_on)
        end_value = fields.pop("ends_on", assignment.ends_on)
        start, end = _validate_dates(start_value, end_value)
        assignment.starts_on, assignment.ends_on = start, end

    if "owner_character_id" in fields:
        assignment.owner_character_id = _check_owner(
            db, int(assignment.project_id), fields.pop("owner_character_id"))
    if "note" in fields:
        assignment.note = fields.pop("note")

    for name in fields:
        # 未识别字段直接拒绝，避免静默丢数据（PATCH 契约严格）。
        raise AssignmentError("提交的数据包含不支持的字段，请刷新页面后重试")

    assignment.updated_at = now_ms()
    db.flush()
    return assignment


def delete_assignment(db: Session, assignment: RosterAssignment) -> None:
    db.delete(assignment)
    db.flush()


__all__ = [
    "ASSIGNMENT_KINDS", "ASSIGNMENT_KIND_LABEL", "AssignmentError",
    "AssignmentNotFound", "assignment_expected_ids_map", "assignment_payload",
    "assignment_positions_map", "assignments_by_identity_for_day",
    "create_assignment", "delete_assignment", "expected_identity_ids",
    "expected_identity_ids_or_none", "get_assignment", "kind_label",
    "list_assignments", "normalize_day", "normalize_kind", "project_has_assignments",
    "update_assignment",
]
