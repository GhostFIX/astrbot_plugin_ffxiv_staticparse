"""0.5.0 名册成员（``roster_assignment``）= 唯一物理名册口径。

本模块把 assignment 行解释成「某天在队、在哪个位置、什么职业」的成员，
并保留旧 ``roster_identity`` API 的函数名 / 返回形状，方便出勤、覆盖、
时间线、报表等既有代码平滑迁移：

* ``start_on <= day <= end_on``（闭区间）→ :class:`app.services.tenure.Span`
  内部仍使用「结束日不含」的 ``end_on``，所以这里把 ``assignment.ends_on``
  换算成「次日」；
* 返回的成员 id 一律是 **assignment id**；旧 payload 里的 ``identity_id``
  是同值的兼容别名，新客户端应使用 ``assignment_id``；
* 同一角色的多条 assignment 互相独立（不同 job / position / 日期）。

遗留表 ``roster_identity`` / ``roster_tenure`` / ``project_roster`` 只读；
本模块不写它们。
"""

from __future__ import annotations

import weakref
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ..core.timeutil import date_str, local_date, parse_date
from ..models import Character, RosterAssignment, now_ms
from .jobs import canonical_job, job_key, job_role
from .positions import default_position_for_job, normalize_position
from .tenure import Span, in_team

ASSIGNMENT_KINDS: tuple[str, ...] = ("regular", "trial", "substitute", "alt")
_DEFAULT_JOB = "Adventurer"
# 没有 Day1 / 最早战斗 / 创建日期时，老名册「不限起点」的落库表示。
EARLIEST_DAY = "1970-01-01"


class MemberError(ValueError):
    """名册成员业务错误（API 422）。"""


class MemberNotFound(MemberError):
    """名册成员不存在（API 404）。"""


# ---------------------------------------------------------------- 基础


def canonical_member_job(job: str | None, character: Character | None = None) -> str:
    """assignment 的规范职业：显式 job > 角色主职业 > 占位职业（老数据兜底）。"""
    return (canonical_job(job) or canonical_job(character.job if character else None)
            or _DEFAULT_JOB)


def member_position(assignment: RosterAssignment) -> str | None:
    """assignment 的有效位置：自身位置 > 职业默认映射。"""
    try:
        position = normalize_position(assignment.position)
    except ValueError:
        position = (assignment.position or "").strip().upper() or None
    return position or default_position_for_job(assignment.job)


def assignment_character_map(db: Session, project_id: int) -> dict[int, int]:
    """{assignment_id: character_id}。"""
    return {
        int(row.id): int(row.character_id)
        for row in db.scalars(select(RosterAssignment).where(
            RosterAssignment.project_id == project_id))
    }


def assignment_rows(db: Session, project_id: int) -> list[RosterAssignment]:
    return list(db.scalars(select(RosterAssignment).where(
        RosterAssignment.project_id == project_id).order_by(
        RosterAssignment.starts_on, RosterAssignment.id)))


def get_assignment(db: Session, project_id: int, assignment_id: int) -> RosterAssignment:
    row = db.get(RosterAssignment, int(assignment_id))
    if row is None or int(row.project_id) != int(project_id):
        raise MemberNotFound("名册安排不存在")
    return row


def member_character_ids(db: Session, project_id: int) -> set[int]:
    """项目里出现过（任意日期）的成员角色 id。"""
    return {int(value) for value in db.scalars(select(RosterAssignment.character_id).where(
        RosterAssignment.project_id == project_id))}


def members_by_character(db: Session, project_id: int) -> dict[int, list[RosterAssignment]]:
    grouped: dict[int, list[RosterAssignment]] = {}
    for row in assignment_rows(db, project_id):
        grouped.setdefault(int(row.character_id), []).append(row)
    return grouped


# ---------------------------------------------------------------- 日期 / 区间


def exclusive_end(ends_on: str | None) -> str | None:
    """assignment 闭区间结束日 → Span 用的「不含」结束日（次日）。"""
    if not ends_on:
        return None
    return date_str(parse_date(ends_on) + timedelta(days=1))


def inclusive_end(end_on: str | None) -> str | None:
    """Span 的「不含」结束日 → assignment 闭区间结束日（前一日）。"""
    if not end_on:
        return None
    return date_str(parse_date(end_on) - timedelta(days=1))


def assignment_span(row: RosterAssignment) -> Span:
    return Span(
        row.starts_on, exclusive_end(row.ends_on),
        (row.kind or "regular").strip().lower() or "regular",
        span_id=int(row.id), note=row.note, identity_id=int(row.id),
    )


def assignment_spans(db: Session, project_id: int) -> dict[int, list[Span]]:
    """{assignment_id: [区间]}（当前一行一段；保留列表形状兼容旧调用）。"""
    return {int(row.id): [assignment_span(row)] for row in assignment_rows(db, project_id)}


def covers(row: RosterAssignment, day: str) -> bool:
    if row.starts_on and day < row.starts_on:
        return False
    return row.ends_on is None or day <= row.ends_on


def active_assignments(db: Session, project_id: int,
                       day: str | None = None) -> list[RosterAssignment]:
    target = day or local_date(now_ms())
    return [row for row in assignment_rows(db, project_id) if covers(row, target)]


def effective_assignment_ids(db: Session, project_id: int,
                             as_of: str | None = None) -> set[int]:
    day = as_of or local_date(now_ms())
    return {int(row.id) for row in assignment_rows(db, project_id) if covers(row, day)}


def effective_assignment_ids_map(db: Session, project_id: int,
                                 dates: Iterable[str | None]) -> dict[str, set[int]]:
    wanted = {day or local_date(now_ms()) for day in dates}
    if not wanted:
        return {}
    rows = assignment_rows(db, project_id)
    return {day: {int(row.id) for row in rows if covers(row, day)} for day in wanted}


def effective_assignment_positions(db: Session, project_id: int,
                                   as_of: str | None = None,
                                   overrides: dict[int, str] | None = None,
                                   dates: Iterable[str | None] | None = None
                                   ) -> dict[str, dict[int, str]]:
    wanted = {day or local_date(now_ms())
              for day in (dates if dates is not None else [as_of])}
    if not wanted:
        return {}
    rows = assignment_rows(db, project_id)
    positions = {int(row.id): member_position(row) for row in rows}
    result: dict[str, dict[int, str]] = {}
    for day in wanted:
        bucket: dict[int, str] = {}
        for row in rows:
            if not covers(row, day):
                continue
            position = (overrides or {}).get(int(row.id)) or positions.get(int(row.id))
            if position:
                bucket[int(row.id)] = position
        result[day] = bucket
    return result


def primary_assignment_map(db: Session, project_id: int) -> dict[int, int]:
    """{character_id: 代表 assignment id}。

    代表 = 最早开始的 regular（再按 id 最小）；没有 regular 时取最早 assignment。
    """
    grouped = members_by_character(db, project_id)
    result: dict[int, int] = {}
    for character_id, rows in grouped.items():
        regular = [row for row in rows if (row.kind or "regular") == "regular"]
        pool = regular or rows
        if pool:
            result[character_id] = int(
                min(pool, key=lambda row: (row.starts_on or "", int(row.id))).id)
    return result


def resolve_assignment(db: Session, project_id: int, *,
                       assignment_id: int | None = None,
                       character_id: int | None = None,
                       job: str | None = None,
                       day: str | None = None) -> RosterAssignment:
    """解析写入 / 日志映射用的 assignment。

    * ``assignment_id`` 优先，必须属于该项目；
    * 否则按 ``character_id`` 找覆盖 ``day`` 的 assignment，优先职业匹配，
      其次 regular，再按开始日期 / id 稳定选择；
    * 都没有时回落到该角色最早的 assignment；角色没有 assignment 抛错。
    """
    if assignment_id is not None:
        return get_assignment(db, project_id, assignment_id)
    if character_id is None:
        raise MemberError("请选择角色或名册安排")
    rows = members_by_character(db, project_id).get(int(character_id), [])
    if not rows:
        raise MemberError("角色不在项目名册里")
    pool = [row for row in rows if day is None or covers(row, day)] or rows
    if job:
        matched = [row for row in pool if job_key(row.job) == job_key(job)]
        if matched:
            pool = matched
    regular = [row for row in pool if (row.kind or "regular") == "regular"]
    if regular:
        pool = regular
    return min(pool, key=lambda row: (row.starts_on or "", int(row.id)))


def resolve_member_selection(db: Session, project_id: int, values,
                             field: str, *, day: str | None = None) -> list[int]:
    """把旧 ``identity`` / ``character`` / 新 ``assignment`` 选择项解析成 assignment id。

    纯数字可能同时命中「角色 id」和「assignment id」：沿用 0.2.0 的整组判断，
    全部是名册角色 → 角色口径；全部是 assignment → assignment 口径；两边都
    成立时优先角色口径（若角色口径产生重复而 assignment 口径唯一则反过来）。
    显式前缀 ``assignment:`` / ``identity:`` / ``character:`` 优先。
    """
    from .assignments import AssignmentError

    field_labels = {
        "expected": "应到名单", "actual": "实到名单", "leave": "请假名单",
        "absent": "缺席名单", "rest": "休息名单",
    }
    label = field_labels.get(str(field or ""), "人员名单")

    raw_values = list(values or [])
    if not raw_values:
        return []
    rows = assignment_rows(db, project_id)
    by_id = {int(row.id): row for row in rows}
    by_character = members_by_character(db, project_id)
    roster_ids = set(by_character)

    def as_assignment(ref: int) -> int:
        if ref in by_id:
            return ref
        if ref in by_character:
            return int(resolve_assignment(db, project_id, character_id=ref, day=day).id)
        raise AssignmentError(f"{label}里的人员不在项目名册里")

    def as_character(ref: int) -> int:
        if ref in by_character:
            return int(resolve_assignment(db, project_id, character_id=ref, day=day).id)
        if ref in by_id:
            return ref
        raise AssignmentError(f"{label}里的人员不在项目名册里")

    explicit: list[int | None] = [None] * len(raw_values)
    plain_refs: list[int] = []
    plain_indexes: list[int] = []
    for index, value in enumerate(raw_values):
        if isinstance(value, bool) or value is None:
            raise AssignmentError("人员选择里有无法识别的值，请重新选择")
        if isinstance(value, int):
            plain_refs.append(int(value))
            plain_indexes.append(index)
            continue
        text = str(value).strip()
        if not text:
            raise AssignmentError("人员选择里有空值，请重新选择")
        lowered = text.lower()
        kind = None
        for prefix, prefix_kind in (
                ("assignment:", "assignment"), ("assignment#", "assignment"),
                ("assignment=", "assignment"), ("a:", "assignment"),
                ("identity:", "assignment"), ("identity#", "assignment"),
                ("identity=", "assignment"), ("i:", "assignment"),
                ("character:", "character"), ("character#", "character"),
                ("character=", "character"), ("char:", "character"),
                ("c:", "character")):
            if lowered.startswith(prefix):
                kind = prefix_kind
                text = text[len(prefix):].strip()
                break
        if not text.isdigit():
            raise AssignmentError("人员选择里有无法识别的值，请重新选择")
        ref = int(text)
        if kind == "character":
            explicit[index] = as_character(ref)
        elif kind == "assignment":
            explicit[index] = as_assignment(ref)
        else:
            plain_refs.append(ref)
            plain_indexes.append(index)

    if plain_refs:
        all_roster = all(ref in roster_ids for ref in plain_refs)
        all_assignment = all(ref in by_id for ref in plain_refs)
        if all_roster and not all_assignment:
            chosen = [as_character(ref) for ref in plain_refs]
        elif all_assignment and not all_roster:
            chosen = [as_assignment(ref) for ref in plain_refs]
        elif all_roster and all_assignment:
            character_mode = [as_character(ref) for ref in plain_refs]
            assignment_mode = [as_assignment(ref) for ref in plain_refs]
            if len(set(character_mode)) != len(character_mode) \
                    and len(set(assignment_mode)) == len(assignment_mode):
                chosen = assignment_mode
            else:
                chosen = character_mode
        else:
            chosen = [as_character(ref) for ref in plain_refs]
        for index, assignment_id in zip(plain_indexes, chosen):
            explicit[index] = assignment_id

    resolved = [int(value) for value in explicit if value is not None]
    seen: set[int] = set()
    for value in resolved:
        if value in seen:
            raise AssignmentError(f"{label}里有重复成员，请重新选择")
        seen.add(value)
    return resolved


def open_assignment_dates(db: Session, project_id: int,
                          day_one: str | None = None) -> tuple[str, None]:
    """常规 active 成员的默认区间：Day1 .. open（无 Day1 时用最早可确定日期）。"""
    from .prefs import get_day_one

    if day_one is None:
        day_one = get_day_one(db, project_id)
    if day_one:
        return day_one, None
    from sqlalchemy import func

    from ..models import Fight, Project

    earliest = db.scalar(select(func.min(Fight.start_at)).where(
        Fight.project_id == project_id))
    if earliest is not None:
        return local_date(int(earliest)), None
    project = db.get(Project, project_id)
    if project is not None and project.created_at:
        return local_date(int(project.created_at)), None
    return local_date(now_ms()), None
