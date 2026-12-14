"""参战角色匹配：名字+区服 > 同名唯一 > 未匹配（野人）。

0.2.0：去掉「核心 / 替补」，名册成员 = 队员；`roster_cover` 改为
「8 位置覆盖」口径（full = 全员到齐，short = 有位置没人，none = 没有队员参战）。
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.text import norm_key
from ..models import Character


@dataclass
class MatchResult:
    character_id: int | None
    matched_by: str  # name_server | name | none
    is_guest: bool


def build_index(db: Session, project_id: int) -> tuple[
        dict[tuple[str, str], int], dict[str, list[int]]]:
    """只索引**本项目**的角色；同名同服在其它项目是不同 Character 行。"""
    by_key: dict[tuple[str, str], int] = {}
    by_name: dict[str, list[int]] = {}
    for c in db.scalars(select(Character).where(
            Character.project_id == int(project_id))):
        by_key[(c.name_norm, c.server_norm)] = c.id
        by_name.setdefault(c.name_norm, []).append(c.id)
    return by_key, by_name


class Matcher:
    def __init__(self, db: Session, project_id: int) -> None:
        self.by_key, self.by_name = build_index(db, project_id)

    def match(self, name: str, server: str) -> MatchResult:
        nn, sn = norm_key(name), norm_key(server)
        if nn and sn and (nn, sn) in self.by_key:
            return MatchResult(self.by_key[(nn, sn)], "name_server", False)
        if nn:
            ids = self.by_name.get(nn) or []
            if len(ids) == 1:
                return MatchResult(ids[0], "name", False)
        return MatchResult(None, "none", True)
