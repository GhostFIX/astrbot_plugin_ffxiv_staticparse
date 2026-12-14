"""0.2.0 八位置覆盖判定（出勤 / 场次 / 卡片 / 时间线共用）。

口径（需求 §2）：

* 只看**队员身份**：身份在某天是否在队由 tenure 决定（同一角色可多条身份）；
* 8 个位置（MT/ST/H1/H2/D1–D4）每个都要至少有 1 名在场身份，
  全部有 → ``full``（全员）；缺任意一个 → ``short``（缺员）并给出缺失位置；
* 多出来的人（同位置第 2、第 3 人）不影响判定；
* 路人 / 外援（guest）**永远不算覆盖**，也不计入队员数；
* 有效位置优先级：逐场身份覆盖（``fight_position_override``）> 单场角色覆盖
  （``session_position``）> 名册身份位置（``roster_identity.position``）。
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy.orm import Session

from ..models import Fight
from .fight_identity import (
    IdentityDirectory, build_fight_views, fight_position_overrides,
    session_position_overrides,
)
from .positions import POSITION_ORDER, POSITION_SET, missing_positions
from .tenure import effective_identity_ids, effective_identity_positions

FULL_SIZE = len(POSITION_ORDER)


def coverage_counts(present_positions: Iterable[str | None]) -> dict:
    """把在场队员的站位折成覆盖结果。"""
    covered = [position for position in present_positions if position in POSITION_SET]
    unique = {position for position in covered}
    missing = missing_positions(unique)
    return {
        "covered_positions": [position for position in POSITION_ORDER if position in unique],
        "missing_positions": missing,
        "covered": len(unique),
        "full": not missing,
    }


def occurrence_coverage(db: Session, project_id: int, day: str,
                        present_ids: Iterable[int],
                        overrides: dict[int, str] | None = None) -> dict:
    """某天的覆盖判定：应到 = 当天在队身份；实到 = ``present_ids`` ∩ 身份。"""
    positions = effective_identity_positions(
        db, project_id, as_of=day, overrides=overrides).get(day, {})
    present = {int(identity_id) for identity_id in present_ids
               if identity_id is not None}
    present_members = present & set(positions)
    counts = coverage_counts(positions[identity_id] for identity_id in present_members)
    return {
        "date": day,
        "expected": len(positions),
        "present": len(present_members),
        "present_members": sorted(present_members),
        "guests": sorted(present - set(positions)),
        "positions": positions,
        **counts,
    }


def session_coverage(db: Session, project_id: int, session_id: int, day: str,
                     present_ids: Iterable[int],
                     overrides: dict[int, str] | None = None) -> dict:
    """场次覆盖：``present_ids`` 是身份 id；可显式传身份级覆盖。"""
    if overrides is None:
        overrides = {}
        session_override = session_position_overrides(db, [session_id]).get(int(session_id), {})
        if session_override:
            directory = IdentityDirectory(db, project_id)
            overrides = {
                identity_id: session_override[member.character_id]
                for identity_id in directory.active_ids(day)
                for member in [directory.get(identity_id)]
                if member is not None and member.character_id in session_override
            }
    return occurrence_coverage(db, project_id, day, present_ids, overrides)


def fight_views(db: Session, project_id: int, fights: Iterable[Fight]) -> dict[int, dict]:
    """批量算单场八位置覆盖（参战名单 / 战斗记录表共用）。

    映射 / 覆盖细节见 :func:`app.services.fight_identity.build_fight_views`：
    参战角色优先匹配当天在队且职业一致的身份，位置按
    ``fight_position_override > session_position > identity.position``。
    """
    return build_fight_views(db, project_id, fights)


def refresh_fight_covers(db: Session, project_id: int, fights: Iterable[Fight]) -> dict[int, dict]:
    """按新口径重算并写回 ``fight.roster_cover``；返回 :func:`fight_views` 的结果。"""
    rows = [fight for fight in fights if fight is not None]
    views = fight_views(db, project_id, rows)
    for fight in rows:
        view = views.get(int(fight.id))
        if view is not None:
            fight.roster_cover = view["cover"]
    db.flush()
    return views


def position_table(db: Session, project_id: int, day: str,
                   present_ids: Iterable[int],
                   overrides: dict[int, str] | None = None,
                   names: dict[int, str] | None = None,
                   exclude_ids: Iterable[int] | None = None) -> list[dict]:
    """逐位置的「应到是谁 / 实际是谁 / 是否缺人」，供班次详情与场次浮层。

    0.2.0-beta4-B2-B：``present_ids`` / ``overrides`` / ``names`` / ``exclude_ids``
    都是**身份 id**。``exclude_ids`` 里的人（休息）从应到名单里移除，不参与
    「本位置有没有人」的满编检查；但他们若真的上场，仍按实到显示。
    """
    directory = IdentityDirectory(db, project_id)
    positions = directory.active_positions(day)
    bucket = overrides or {}
    if isinstance(bucket, dict) and ("identity" in bucket or "character" in bucket):
        identity_override = bucket.get("identity", {})
        character_override = bucket.get("character", {})
    else:
        identity_override = bucket
        character_override = {}
    for identity_id, position in identity_override.items():
        if position:
            positions[int(identity_id)] = position
    for identity_id, position in list(positions.items()):
        member = directory.get(identity_id)
        if member is not None and character_override.get(member.character_id):
            positions[identity_id] = character_override[member.character_id]
    present = {int(identity_id) for identity_id in present_ids
               if identity_id is not None}
    excluded = {int(identity_id) for identity_id in (exclude_ids or [])}
    name_map = dict(names or {})
    if not name_map:
        name_map = {member.id: member.name for member in directory.members.values()}
    expected_by_position: dict[str, list[int]] = {position: [] for position in POSITION_ORDER}
    for identity_id, position in positions.items():
        if identity_id in excluded and identity_id not in present:
            continue
        expected_by_position.setdefault(position, []).append(identity_id)
    rows: list[dict] = []
    for position in POSITION_ORDER:
        expected_ids = sorted(expected_by_position.get(position, []))
        actual_ids = [identity_id for identity_id in expected_ids if identity_id in present]
        member = directory.get
        rows.append({
            "position": position,
            "present": bool(actual_ids),
            "missing": not actual_ids,
            "expected": [{
                "identity_id": identity_id,
                "character_id": member(identity_id).character_id if member(identity_id) else None,
                "name": name_map.get(identity_id) or f"#{identity_id}",
            } for identity_id in expected_ids],
            "actual": [{
                "identity_id": identity_id,
                "character_id": member(identity_id).character_id if member(identity_id) else None,
                "name": name_map.get(identity_id) or f"#{identity_id}",
            } for identity_id in actual_ids],
            "expected_names": [name_map.get(identity_id) or f"#{identity_id}"
                               for identity_id in expected_ids],
            "actual_names": [name_map.get(identity_id) or f"#{identity_id}"
                             for identity_id in actual_ids],
        })
    return rows
