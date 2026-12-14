"""本地时区（默认 Asia/Shanghai）与 UTC 毫秒互转。"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")


def to_local(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, TZ)


def to_ms(dt: datetime) -> int:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return int(dt.timestamp() * 1000)


def local_date(ms: int) -> str:
    return to_local(ms).strftime("%Y-%m-%d")


def combine(day: str, minute: int, day_offset: int = 0) -> int:
    base = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=TZ)
    return to_ms(base + timedelta(days=day_offset, minutes=minute))


def parse_date(value: str) -> date:
    return datetime.strptime(value, "%Y-%m-%d").date()


def date_str(value: date) -> str:
    return value.strftime("%Y-%m-%d")
