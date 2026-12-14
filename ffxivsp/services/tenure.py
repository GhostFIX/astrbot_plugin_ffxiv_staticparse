"""0.5.0 队员在队区间：直接来自 ``roster_assignment`` 的日期闭区间。

旧版（0.2.0）用 ``project_roster.joined_on/left_on`` + ``roster_tenure`` 表达
「第一段 + 额外段」；0.5.0 身份与安排合并后，assignment 自己就带
``starts_on`` / ``ends_on``，一行一段，同一角色可以有多行。本模块保留旧函数名
（``identity_spans`` / ``effective_identity_ids`` ...）作为**兼容别名**，返回的 id
一律是 assignment id；旧表只在启动迁移时读取，不再写入。

区间口径：

* assignment 的 ``starts_on`` / ``ends_on`` 是本地日期**闭区间**，``ends_on``
  为空 = 一直生效；
* :class:`Span` 沿用「结束日不含」的内部表示（``end_on`` 次日），
  ``in_team`` / ``span_blocks`` 等纯函数不需要改；
* ``start_on`` 为空 = 从最初起；``end_on`` 为空 = 一直生效。
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.timeutil import date_str, local_date, parse_date
from ..models import Character, RosterAssignment, now_ms as _now_ms
from .positions import default_position_for_job, normalize_position

DATE_FIELD_HINT = "需要合法的 YYYY-MM-DD 日期"


def normalize_date(value: str | None, *, field: str = "日期") -> str | None:
    """校验并归一化 ISO 日期；None / 空字符串都表示不限制该端。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return date_str(parse_date(text))
    except ValueError as exc:
        raise ValueError(f"{field} {DATE_FIELD_HINT}") from exc


class Span:
    """一段在队区间；``end_on`` 为 None 表示一直生效（结束日不含）。

    ``identity_id`` 是 0.5.0 的兼容字段名，值 = assignment id；新代码应读
    ``assignment_id``（同值）。
    """

    __slots__ = ("start_on", "end_on", "source", "id", "note", "identity_id")

    def __init__(self, start_on: str | None, end_on: str | None, source: str,
                 span_id: int | None = None, note: str | None = None,
                 identity_id: int | None = None) -> None:
        self.start_on = start_on
        self.end_on = end_on
        self.source = source
        self.id = span_id
        self.note = note
        self.identity_id = identity_id

    @property
    def assignment_id(self) -> int | None:
        return self.identity_id

    def covers(self, day: str) -> bool:
        if self.start_on and day < self.start_on:
            return False
        if self.end_on and day >= self.end_on:
            return False
        return True

    def as_dict(self) -> dict:
        return {
            "id": self.id, "source": self.source,
            "identity_id": self.identity_id, "assignment_id": self.identity_id,
            "start_on": self.start_on, "end_on": self.end_on, "note": self.note,
        }

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"Span({self.start_on!r}~{self.end_on!r},{self.source})"


def _exclusive_end(ends_on: str | None) -> str | None:
    if not ends_on:
        return None
    return date_str(parse_date(ends_on) + timedelta(days=1))


def _inclusive_end(end_on: str | None) -> str | None:
    if not end_on:
        return None
    return date_str(parse_date(end_on) - timedelta(days=1))


def _assignment_span(row: RosterAssignment) -> Span:
    return Span(row.starts_on, _exclusive_end(row.ends_on),
                (row.kind or "regular").strip().lower() or "regular",
                span_id=int(row.id), note=row.note, identity_id=int(row.id))


def _assignment_rows(db: Session, project_id: int) -> list[RosterAssignment]:
    return list(db.scalars(select(RosterAssignment).where(
        RosterAssignment.project_id == project_id).order_by(
        RosterAssignment.starts_on, RosterAssignment.id)))


def member_spans(db: Session, project_id: int) -> dict[int, list[Span]]:
    """{character_id: [区间...]}：同一角色的所有 assignment 合并成角色口径。"""
    spans: dict[int, list[Span]] = {}
    for row in _assignment_rows(db, project_id):
        spans.setdefault(int(row.character_id), []).append(_assignment_span(row))
    for bucket in spans.values():
        bucket.sort(key=lambda span: (span.start_on or "", span.id or 0))
    return spans


def identity_spans(db: Session, project_id: int) -> dict[int, list[Span]]:
    """{assignment_id: [区间]}（旧名，时间线 / 名册 / 出勤使用）。"""
    return {int(row.id): [_assignment_span(row)]
            for row in _assignment_rows(db, project_id)}


def in_team(spans: Iterable[Span], day: str) -> bool:
    return any(span.covers(day) for span in spans)


def effective_member_ids(db: Session, project_id: int, as_of: str | None = None) -> set[int]:
    """某天在队的**角色** id（同一角色多 assignment 去重）。"""
    day = normalize_date(as_of) or local_date(_now_ms())
    return {character_id for character_id, spans in member_spans(db, project_id).items()
            if in_team(spans, day)}


def effective_member_ids_map(db: Session, project_id: int,
                             dates: Iterable[str | None]) -> dict[str, set[int]]:
    normalized = {normalize_date(day) or local_date(_now_ms()) for day in dates}
    if not normalized:
        return {}
    spans = member_spans(db, project_id)
    return {day: {cid for cid, bucket in spans.items() if in_team(bucket, day)}
            for day in normalized}


def member_count(db: Session, project_id: int, as_of: str | None = None) -> int:
    return len(effective_member_ids(db, project_id, as_of))


def effective_identity_ids(db: Session, project_id: int,
                           as_of: str | None = None) -> set[int]:
    """某天在队的 assignment id 集合（旧名，0.5.0 起就是 assignment id）。"""
    day = normalize_date(as_of) or local_date(_now_ms())
    return {identity_id for identity_id, spans in identity_spans(db, project_id).items()
            if in_team(spans, day)}


def effective_identity_ids_map(db: Session, project_id: int,
                               dates: Iterable[str | None]) -> dict[str, set[int]]:
    normalized = {normalize_date(day) or local_date(_now_ms()) for day in dates}
    if not normalized:
        return {}
    spans = identity_spans(db, project_id)
    return {day: {identity_id for identity_id, bucket in spans.items()
                  if in_team(bucket, day)}
            for day in normalized}


def _position(value: str | None) -> str | None:
    try:
        return normalize_position(value)
    except ValueError:
        return (value or "").strip().upper() or None


def effective_identity_positions(db: Session, project_id: int,
                                 as_of: str | None = None,
                                 overrides: dict[int, str] | None = None,
                                 dates: Iterable[str | None] | None = None
                                 ) -> dict[str, dict[int, str]]:
    """{日期: {assignment_id: 有效位置}}（旧名兼容）。"""
    wanted = {normalize_date(day) or local_date(_now_ms())
              for day in (dates if dates is not None else [as_of])}
    if not wanted:
        return {}
    day_spans = effective_identity_ids_map(db, project_id, wanted)
    positions: dict[int, str] = {}
    for row in _assignment_rows(db, project_id):
        position = _position(row.position) or default_position_for_job(row.job)
        if position:
            positions[int(row.id)] = position
    return {
        day: {identity_id: (overrides or {}).get(identity_id) or positions[identity_id]
              for identity_id in day_spans.get(day, set()) if identity_id in positions}
        for day in wanted
    }


def roster_rows(db: Session, project_id: int) -> list[tuple[RosterAssignment, Character]]:
    return list(db.execute(
        select(RosterAssignment, Character)
        .join(Character, Character.id == RosterAssignment.character_id)
        .where(RosterAssignment.project_id == project_id)
        .order_by(Character.name, RosterAssignment.id)
    ).all())


def effective_positions(db: Session, project_id: int, as_of: str | None = None,
                        overrides: dict[int, str] | None = None) -> dict[int, str]:
    """某天在队角色的站位（角色口径，旧调用兼容）。"""
    day = normalize_date(as_of) or local_date(_now_ms())
    spans = member_spans(db, project_id)
    positions: dict[int, str] = {}
    for row in _assignment_rows(db, project_id):
        character_id = int(row.character_id)
        if not in_team(spans.get(character_id, []), day):
            continue
        override = (overrides or {}).get(character_id)
        position = override or _position(row.position)
        if position:
            positions[character_id] = position
    return positions


def effective_positions_map(db: Session, project_id: int,
                            dates: Iterable[str | None]) -> dict[str, dict[int, str]]:
    normalized = {normalize_date(day) or local_date(_now_ms()) for day in dates}
    if not normalized:
        return {}
    spans = member_spans(db, project_id)
    positions = {int(row.character_id): _position(row.position)
                 for row in _assignment_rows(db, project_id) if row.position}
    return {
        day: {cid: position for cid, position in positions.items()
              if in_team(spans.get(cid, []), day)}
        for day in normalized
    }


# ---------------------------------------------------------------- 写操作（assignment）


def list_spans(db: Session, project_id: int) -> list[dict]:
    """全部 assignment 的区间（供名册页 / 时间线使用）。

    ``source``：同一角色最早的 assignment 为 ``primary``，其余为 ``extra``；
    ``id`` 为 assignment id（旧接口的 span id 语义）。
    """
    rows = _assignment_rows(db, project_id)
    characters = {
        int(row.id): row for row in db.scalars(select(Character).where(
            Character.id.in_({int(row.character_id) for row in rows})))
    } if rows else {}
    first_by_character: dict[int, int] = {}
    for row in rows:
        first_by_character.setdefault(int(row.character_id), int(row.id))
    items: list[dict] = []
    for row in rows:
        character = characters.get(int(row.character_id))
        span = _assignment_span(row)
        items.append({
            "character_id": int(row.character_id),
            "identity_id": int(row.id), "assignment_id": int(row.id),
            "name": character.name if character else "",
            "server": character.server if character else "",
            "source": "primary" if first_by_character[int(row.character_id)] == int(row.id)
            else "extra",
            "id": int(row.id), "start_on": row.starts_on,
            "end_on": _exclusive_end(row.ends_on), "note": row.note,
            "span": span.as_dict(),
        })
    items.sort(key=lambda item: (item["name"], item["start_on"] or "", item["id"] or 0))
    return items


def _target_assignment(db: Session, project_id: int, character_id: int | None,
                       assignment_id: int | None = None) -> RosterAssignment:
    rows = _assignment_rows(db, project_id)
    if assignment_id is not None:
        row = db.get(RosterAssignment, int(assignment_id))
        if row is None or int(row.project_id) != int(project_id):
            raise ValueError("名册安排不存在")
        return row
    if character_id is None:
        raise ValueError("请选择角色或名册安排")
    rows = [row for row in rows if int(row.character_id) == int(character_id)]
    if not rows:
        raise ValueError("角色不在项目名册里")
    return rows[0]


def close_open_assignments(db: Session, project_id: int, character_id: int,
                           last_day: str | None) -> int:
    """把某角色在项目里**所有未结束**的安排统一关在 ``last_day``（闭区间）。

    口径（0.5.0）：

    * 只在「队员离队 / 结束在队」时调用；``last_day`` 是安排结束的**最后一天**
      （闭区间），旧接口的 ``left_on`` / ``roster_tenure.end_on`` 是「结束日
      不含」口径，调用方需先换算成前一天；
    * 只改 ``ends_on`` 为空（仍开放）的安排，**已结束的历史安排保持原样**；
    * 开始日晚于 ``last_day`` 的安排无法合法关闭（结束日不能早于开始日），
      保持原样；
    * 幂等：已经关闭的安排不会被再次修改，重复调用不会改变任何数据。

    返回本次实际关闭的安排数量。
    """
    day = normalize_date(last_day, field="离队日期")
    if not day:
        return 0
    rows = list(db.scalars(select(RosterAssignment).where(
        RosterAssignment.project_id == int(project_id),
        RosterAssignment.character_id == int(character_id),
        RosterAssignment.ends_on.is_(None),
    ).order_by(RosterAssignment.id)))
    closed = 0
    for row in rows:
        if row.starts_on and day < row.starts_on:
            continue
        row.ends_on = day
        row.updated_at = _now_ms()
        closed += 1
    if closed:
        db.flush()
    return closed


def set_primary_span(db: Session, project_id: int, character_id: int | None,
                     joined_on: str | None, left_on: str | None,
                     identity_id: int | None = None) -> RosterAssignment:
    """改写某角色最早 assignment 的第一段区间（旧的 identity_id 参数 = assignment id）。

    ``left_on`` 非空表示该队员从此离队：写入本段结束日后，同一角色其它仍然开放
    的安排也统一关在同一天（闭区间），已结束的历史安排不动。
    """
    row = _target_assignment(db, project_id, character_id,
                             assignment_id=identity_id)
    start = normalize_date(joined_on, field="入队日期")
    end = normalize_date(left_on, field="离队日期")
    if start and end and start >= end:
        raise ValueError("入队时间不能晚于离队时间")
    was_open = row.ends_on is None
    old_start, old_end = row.starts_on, row.ends_on
    if start:
        row.starts_on = start
    row.ends_on = _inclusive_end(end)
    if row.starts_on != old_start or row.ends_on != old_end:
        row.updated_at = _now_ms()
    db.flush()
    # 只有「开放 → 结束」才视为本次离队；修改已结束的历史行不连带关闭现役安排。
    if end is not None and was_open:
        close_open_assignments(db, project_id, int(row.character_id), _inclusive_end(end))
    return row


def add_span(db: Session, project_id: int, character_id: int | None,
             start_on: str | None, end_on: str | None,
             note: str | None = None,
             identity_id: int | None = None) -> RosterAssignment:
    """给某角色追加一段额外在队区间（= 新建一条同 job/position 的 assignment）。"""
    base = _target_assignment(db, project_id, character_id,
                              assignment_id=identity_id)
    start = normalize_date(start_on, field="开始日期")
    end = normalize_date(end_on, field="结束日期")
    if start and end and start >= end:
        raise ValueError("区间开始不能晚于结束")
    row = RosterAssignment(
        project_id=int(project_id), character_id=int(base.character_id),
        job=base.job, position=base.position,
        kind="regular", starts_on=start or base.starts_on,
        ends_on=_inclusive_end(end), owner_character_id=None,
        note=note, created_at=_now_ms(), updated_at=_now_ms(),
    )
    db.add(row)
    db.flush()
    return row


def update_span(db: Session, project_id: int, span_id: int,
                start_on: str | None = None, end_on: str | None = None,
                *, touch_start: bool = False,
                identity_id: int | None = None) -> RosterAssignment:
    """关闭 / 调整一段在队区间；``end_on`` 非空 = 该队员离队。

    离队时同一角色其它仍然开放的安排也会统一关在同一天（闭区间），已结束的
    历史安排保持原样；重复调用幂等。
    """
    row = db.get(RosterAssignment, int(span_id))
    if row is None or int(row.project_id) != int(project_id):
        raise ValueError("在队区间不存在")
    if identity_id is not None and int(identity_id) != int(row.id):
        raise ValueError("所选区间与提交的队员不一致")
    was_open = row.ends_on is None
    old_start, old_end = row.starts_on, row.ends_on
    if touch_start:
        row.starts_on = normalize_date(start_on, field="开始日期") or row.starts_on
    end = normalize_date(end_on, field="结束日期")
    row.ends_on = _inclusive_end(end)
    if row.starts_on and row.ends_on and row.starts_on > row.ends_on:
        raise ValueError("区间开始不能晚于结束")
    if row.starts_on != old_start or row.ends_on != old_end:
        row.updated_at = _now_ms()
    db.flush()
    # 只有「开放 → 结束」才视为本次离队；修改已结束的历史行不连带关闭现役安排。
    if end is not None and was_open:
        close_open_assignments(db, project_id, int(row.character_id), _inclusive_end(end))
    return row


def delete_span(db: Session, project_id: int, span_id: int) -> None:
    row = db.get(RosterAssignment, int(span_id))
    if row is None or int(row.project_id) != int(project_id):
        raise ValueError("在队区间不存在")
    db.delete(row)
    db.flush()


def leave_member(db: Session, project_id: int, character_id: int | None,
                 left_on: str | None, identity_id: int | None = None
                 ) -> RosterAssignment:
    """让某队员离队：把结束日关在 ``left_on``（本地日期不含；默认今天）。

    只关闭该角色在项目里**仍然开放**的安排，已结束的历史安排保持原样（即使
    它是最早的一段）；没有任何开放安排时是幂等空操作。重复调用不会改写数据。
    """
    target = _target_assignment(db, project_id, character_id,
                                assignment_id=identity_id)
    day = normalize_date(left_on, field="离队日期") or local_date(_now_ms())
    rows = [row for row in _assignment_rows(db, project_id)
            if int(row.character_id) == int(target.character_id)]
    open_rows = [row for row in rows if row.ends_on is None]
    if not open_rows:
        return target
    if all(row.starts_on and day <= row.starts_on for row in open_rows):
        raise ValueError("离队时间不能早于入队时间")
    end_value = _inclusive_end(day)
    close_open_assignments(db, project_id, int(target.character_id), end_value)
    return target


def span_blocks(spans: list[Span], day_one: str | None, today: str) -> list[dict]:
    """把区间裁到 [Day1, today] 并合并重叠，供时间线直接画线段。

    每个 block 带 ``identity_id`` / ``assignment_id``（同值）与**原始**（未按
    显示窗口 / 一日重叠裁切）的 ``start_on`` / ``end_on``（inclusive；开放端 =
    None），供前端 tooltip 使用。
    """
    lo = day_one or today
    blocks: list[dict] = []
    for span in spans:
        start = span.start_on or lo
        end = (date_str(parse_date(span.end_on) - timedelta(days=1)) if span.end_on else today)
        if start < lo:
            start = lo
        if end > today:
            end = today
        if start > end:
            continue
        raw_end = (date_str(parse_date(span.end_on) - timedelta(days=1))
                   if span.end_on else None)
        blocks.append({"start": start, "end": end, "source": span.source,
                       "id": span.id, "open": span.end_on is None,
                       "identity_id": span.identity_id,
                       "assignment_id": span.identity_id,
                       "start_on": span.start_on, "end_on": raw_end})
    blocks.sort(key=lambda item: (item["start"], item["end"]))
    merged: list[dict] = []
    for block in blocks:
        if merged and block["start"] <= merged[-1]["end"]:
            previous = merged[-1]
            previous["end"] = max(previous["end"], block["end"])
            previous["open"] = previous["open"] or block["open"]
            if previous["start_on"] is None or block["start_on"] is None:
                previous["start_on"] = None
            else:
                previous["start_on"] = min(previous["start_on"], block["start_on"])
            if previous["end_on"] is None or block["end_on"] is None:
                previous["end_on"] = None
            else:
                previous["end_on"] = max(previous["end_on"], block["end_on"])
            continue
        merged.append(dict(block))
    return merged


def default_join_date(db: Session, project_id: int, day_one: str | None) -> str | None:
    """新增成员的默认入队时间：现役 0–7 人 → Day1；满 8 人 → 今天。"""
    today = local_date(_now_ms())
    current = member_count(db, project_id, today)
    if current >= 8:
        return today
    return day_one or None


def clear_primary_span(db: Session, project_id: int, character_id: int,
                       identity_id: int | None = None) -> None:
    """清空第一段：assignment 从 Day1 起、无结束日（全时段在队）。"""
    from .members import open_assignment_dates

    row = _target_assignment(db, project_id, character_id,
                             assignment_id=identity_id)
    start, _ = open_assignment_dates(db, project_id)
    row.starts_on = start
    row.ends_on = None
    row.updated_at = _now_ms()
    db.flush()
