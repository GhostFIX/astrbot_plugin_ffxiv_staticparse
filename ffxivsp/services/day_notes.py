"""0.5.0 日历日备注（``calendar_day_note``）。

一个项目的一天最多一条自由文本；``(project_id, day)`` 唯一。日期是本地
``YYYY-MM-DD``。旧 ``schedule_occurrence.note`` / ``schedule_rule.note`` 由启动
迁移搬到这里，迁移后旧字段清空；``project.note`` 不受影响。
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.timeutil import date_str, parse_date
from ..models import CalendarDayNote, now_ms


class DayNoteError(ValueError):
    """日备注参数错误（API 422）。"""


def normalize_day(value: str | None) -> str:
    text = str(value or "").strip()
    try:
        return date_str(parse_date(text))
    except ValueError as exc:
        raise DayNoteError("日期需要合法的 YYYY-MM-DD 格式") from exc


def get_note(db: Session, project_id: int, day: str) -> CalendarDayNote | None:
    return db.scalar(select(CalendarDayNote).where(
        CalendarDayNote.project_id == int(project_id),
        CalendarDayNote.day == normalize_day(day),
    ))


def note_payload(note: CalendarDayNote | None, project_id: int, day: str) -> dict:
    if note is None:
        return {"project_id": int(project_id), "date": day, "day": day,
                "text": "", "exists": False, "updated_at": None}
    return {"project_id": int(note.project_id), "date": note.day, "day": note.day,
            "text": note.text or "", "exists": bool((note.text or "").strip()),
            "updated_at": note.updated_at}


def list_notes(db: Session, project_id: int, *, start: str | None = None,
               end: str | None = None) -> list[dict]:
    stmt = select(CalendarDayNote).where(
        CalendarDayNote.project_id == int(project_id))
    if start:
        stmt = stmt.where(CalendarDayNote.day >= normalize_day(start))
    if end:
        stmt = stmt.where(CalendarDayNote.day <= normalize_day(end))
    rows = list(db.scalars(stmt.order_by(CalendarDayNote.day)))
    return [note_payload(row, project_id, row.day) for row in rows]


def put_note(db: Session, project_id: int, day: str, text: str) -> dict:
    day = normalize_day(day)
    value = (text or "").strip()
    note = get_note(db, project_id, day)
    if not value:
        if note is not None:
            db.delete(note)
            db.flush()
        return note_payload(None, project_id, day)
    if note is None:
        note = CalendarDayNote(project_id=int(project_id), day=day, text=value,
                               created_at=now_ms(), updated_at=now_ms())
        db.add(note)
    else:
        note.text = value
        note.updated_at = now_ms()
    db.flush()
    return note_payload(note, project_id, day)


def delete_note(db: Session, project_id: int, day: str) -> bool:
    note = get_note(db, project_id, day)
    if note is None:
        return False
    db.delete(note)
    db.flush()
    return True
