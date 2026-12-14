"""对外随机项目 ID 生成：8 位 Crockford Base32（去掉 0/O/1/I，大小写不敏感）。

形如 ``K7Q2-MX4T``；存储时保留连字符（与展示一致），比较时忽略大小写。
"""

from __future__ import annotations

import secrets

_ALPHABET = "23456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford Base32 去掉 0/O/1/I 后的 28 字符


def _raw8() -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(8))


def generate_pid() -> str:
    """生成带连字符分隔的 8 位 ID（4+4），如 K7Q2-MX4T。"""
    raw = _raw8()
    return f"{raw[:4]}-{raw[4:]}"


def pid_exists(db, pid: str) -> bool:
    from sqlalchemy import func, select

    from ..models import Project

    normalized = str(pid or "").strip().upper()
    if not normalized:
        return False
    return db.scalar(select(Project.id).where(func.upper(Project.pid) == normalized)) is not None


def generate_unique_pid(db) -> str:
    for _ in range(50):
        pid = generate_pid()
        if not pid_exists(db, pid):
            return pid
    raise RuntimeError("无法生成唯一项目 ID")
