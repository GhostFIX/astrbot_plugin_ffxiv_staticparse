"""文本归一化：全角转半角、去首尾空白、统一小写，用于名字/区服匹配。"""

from __future__ import annotations

import unicodedata


def norm_key(value: str | None) -> str:
    if not value:
        return ""
    return unicodedata.normalize("NFKC", value).strip().lower()


def display_text(value: str | None) -> str:
    if not value:
        return ""
    return unicodedata.normalize("NFKC", value).strip()
