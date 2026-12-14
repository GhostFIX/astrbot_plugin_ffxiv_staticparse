"""0.5.0 逐场名册成员映射与位置覆盖（assignment 口径）。

本模块是「日志参战者 → 名册 assignment」的唯一解析口径，出勤 / 场次 / 战斗 /
报表共用：

* 一个 ``fight_participant``（角色 + 日志职业）优先映射到**战斗当天在队且职业
  匹配**的 assignment；同角色多 assignment 时 ``regular`` 优先，仍有多条时按
  id 最小稳定选择；
* 职业不匹配时退回当天在队 assignment，其次该角色任意 assignment；角色不在
  名册 → ``None``（路人），**绝不抛异常**；
* 有效位置优先级：``fight_position_override``（assignment 级）> ``session_position``
  （角色级，旧数据兼容）> ``roster_assignment.position``；
* 覆盖仍按 8 位置判定，guest / 未匹配参与者永远不算覆盖。

输出里的 ``identity_id`` 是 0.5.0 兼容别名，值 = assignment id；新代码读
``assignment_id``。旧 ``identity_id`` 列只用于回滚 / 旧行。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from ..core.timeutil import local_date
from ..models import (
    Character, Fight, FightParticipant, FightPositionOverride,
    RosterAssignment, SessionPosition,
)
from .jobs import canonical_job, job_key, job_role
from .members import (
    assignment_character_map, assignment_rows, canonical_member_job, member_position,
)
from .positions import (
    POSITION_ORDER, POSITION_SET, default_position_for_job, missing_positions,
)
from .tenure import Span, in_team, identity_spans


def position_key(value: str | None) -> str | None:
    text = (value or "").strip().upper()
    return text or None


def same_job(left: str | None, right: str | None) -> bool:
    return job_key(left) == job_key(right)


@dataclass
class IdentityMember:
    """一条 assignment + 它自己的在队区间（旧类名保留，id = assignment id）。"""

    id: int
    character_id: int
    name: str
    server: str
    job: str | None
    role: str | None
    position: str | None
    is_primary: bool = False
    roster_position: str | None = None
    spans: list[Span] = field(default_factory=list)
    kind: str = "regular"

    @property
    def assignment_id(self) -> int:
        return self.id

    @property
    def effective_position(self) -> str | None:
        return self.position or default_position_for_job(self.job) or self.roster_position


class IdentityDirectory:
    """项目内全部 assignment 的批量索引：按角色 / 日期解析，避免逐条查库。"""

    def __init__(self, db: Session, project_id: int) -> None:
        self.project_id = int(project_id)
        rows = assignment_rows(db, project_id)
        # 0.6.0：只加载本项目 assignment 引用的角色，避免读到其它项目的同名角色。
        character_ids = {int(row.character_id) for row in rows}
        characters = ({
            int(row.id): row for row in db.scalars(select(Character).where(
                Character.id.in_(character_ids)))
        } if character_ids else {})
        spans = identity_spans(db, project_id)
        regular_by_character: dict[int, int] = {}
        for row in rows:
            if (row.kind or "regular") == "regular":
                regular_by_character.setdefault(int(row.character_id), int(row.id))
        self.members: dict[int, IdentityMember] = {}
        self.by_character: dict[int, list[IdentityMember]] = {}
        self.primary_by_character: dict[int, int] = {}
        for row in rows:
            character = characters.get(int(row.character_id))
            job = canonical_member_job(row.job, character)
            member = IdentityMember(
                id=int(row.id),
                character_id=int(row.character_id),
                name=character.name if character is not None else "",
                server=character.server if character is not None else "",
                job=job,
                role=job_role(job) or "unknown",
                position=position_key(row.position) or default_position_for_job(job),
                is_primary=regular_by_character.get(int(row.character_id)) == int(row.id),
                roster_position=position_key(row.position),
                spans=list(spans.get(int(row.id), [])),
                kind=(row.kind or "regular").strip().lower(),
            )
            self.members[member.id] = member
            self.by_character.setdefault(member.character_id, []).append(member)
            if member.is_primary:
                self.primary_by_character[member.character_id] = member.id

    # ------------------------------------------------------------ 查询
    def get(self, assignment_id: int | None) -> IdentityMember | None:
        return self.members.get(int(assignment_id)) if assignment_id is not None else None

    def active(self, assignment_id: int, day: str) -> bool:
        member = self.get(assignment_id)
        return member is not None and in_team(member.spans, day)

    def position(self, assignment_id: int | None) -> str | None:
        member = self.get(assignment_id)
        return member.effective_position if member is not None else None

    def active_ids(self, day: str) -> set[int]:
        return {member.id for member in self.members.values()
                if in_team(member.spans, day)}

    def active_positions(self, day: str) -> dict[int, str]:
        return {assignment_id: position for assignment_id in self.active_ids(day)
                for position in [self.position(assignment_id)] if position}

    def resolve(self, character_id: int | None, job: str | None,
                day: str) -> int | None:
        """角色 + 日志职业 + 日期 → assignment id；解析不到返回 None（不抛异常）。"""
        if character_id is None:
            return None
        candidates = self.by_character.get(int(character_id)) or []
        if not candidates:
            return None
        active = [member for member in candidates if in_team(member.spans, day)]
        pool = active or candidates
        job_matched = [member for member in pool if same_job(member.job, job)]
        if job_matched:
            return self._pick(job_matched)
        primary = [member for member in pool if member.is_primary]
        if primary:
            return self._pick(primary)
        if active:
            return self._pick(active)
        return self._pick(candidates)

    def strict_match(self, character_id: int | None, job: str | None,
                     day: str) -> int | None:
        """严格匹配：当天在队**且**职业一致的 assignment；没有则 None。

        与 :meth:`resolve` 的区别：**不做任何回落**，专门用于判定参战者的
        ``assignment_status``（matched / unassigned / no_roster）。
        """
        if character_id is None:
            return None
        matched = [member for member in self.by_character.get(int(character_id)) or []
                   if in_team(member.spans, day) and same_job(member.job, job)]
        return self._pick(matched) if matched else None

    @staticmethod
    def _pick(candidates: list[IdentityMember]) -> int:
        """同角色多 assignment：regular 优先，其次 id 最小（确定性）。"""
        regular = [member for member in candidates if member.kind == "regular"]
        pool = regular or candidates
        return min(pool, key=lambda member: member.id).id


# ---------------------------------------------------------------- 覆盖 / 位置


def _coverage(present_positions: Iterable[str | None]) -> dict:
    covered = [position for position in present_positions if position in POSITION_SET]
    unique = {position for position in covered}
    missing = missing_positions(unique)
    return {
        "covered_positions": [position for position in POSITION_ORDER if position in unique],
        "missing_positions": missing,
        "covered": len(unique),
        "full": not missing,
    }


def session_position_overrides(db: Session,
                               session_ids: Iterable[int]) -> dict[int, dict[int, str]]:
    """{session_id: {character_id: 覆盖位置}}（旧的角色级单场覆盖）。"""
    ids = [int(session_id) for session_id in session_ids if session_id is not None]
    if not ids:
        return {}
    rows = db.execute(
        select(SessionPosition.session_id, SessionPosition.character_id,
               SessionPosition.position)
        .where(SessionPosition.session_id.in_(ids))
    ).all()
    result: dict[int, dict[int, str]] = {}
    for session_id, character_id, position in rows:
        result.setdefault(int(session_id), {})[int(character_id)] = position
    return result


def fight_position_overrides(db: Session,
                             fight_ids: Iterable[int]) -> dict[int, dict[int, str]]:
    """{fight_id: {assignment_id: 覆盖位置}}（旧 identity 行会换算成 assignment）。"""
    ids = [int(fight_id) for fight_id in fight_ids if fight_id is not None]
    if not ids:
        return {}
    # 直接打开未跑启动迁移的旧库 / 测试夹具时表可能还不存在。
    bind = db.get_bind()
    if not inspect(bind).has_table("fight_position_override"):
        return {}
    columns = {column["name"]
               for column in inspect(bind).get_columns("fight_position_override")}
    if "assignment_id" not in columns:
        return {}
    project_ids = {int(value) for value in db.scalars(
        select(Fight.project_id).where(Fight.id.in_(ids)))}
    del project_ids
    rows = db.execute(
        select(FightPositionOverride.fight_id, FightPositionOverride.assignment_id,
               FightPositionOverride.position)
        .where(FightPositionOverride.fight_id.in_(ids))
    ).all()
    result: dict[int, dict[int, str]] = {}
    for fight_id, assignment_id, position in rows:
        if assignment_id is None:
            continue
        result.setdefault(int(fight_id), {})[int(assignment_id)] = position
    return result


def effective_position(member: IdentityMember | None, *, character_id: int | None,
                       session_override: str | None = None,
                       fight_override: str | None = None) -> str | None:
    """override > session override > assignment position。"""
    base = member.effective_position if member is not None else None
    return fight_override or session_override or base


def build_fight_views(db: Session, project_id: int,
                      fights: Iterable[Fight]) -> dict[int, dict]:
    """批量计算单场 assignment 映射 / 位置覆盖。

    返回 ``{fight_id: {cover, covered_positions, missing_positions, positions,
    present_members, guests, identity_by_actor, assignment_by_actor,
    position_by_actor}}``；``identity_by_actor`` 的值与 ``assignment_by_actor``
    相同（兼容旧键名）。
    """
    rows = [fight for fight in fights if fight is not None]
    if not rows:
        return {}
    directory = IdentityDirectory(db, project_id)
    session_ids = [fight.session_id for fight in rows if fight.session_id is not None]
    session_overrides = session_position_overrides(db, session_ids)
    fight_overrides = fight_position_overrides(db, [int(fight.id) for fight in rows])
    participant_rows = db.execute(
        select(FightParticipant.fight_id, FightParticipant.actor_id,
               FightParticipant.character_id, FightParticipant.job)
        .where(FightParticipant.fight_id.in_([int(fight.id) for fight in rows]))
        .order_by(FightParticipant.id)
    ).all()
    grouped: dict[int, list[tuple[int, int | None, str | None]]] = {}
    for fight_id, actor_id, character_id, job in participant_rows:
        grouped.setdefault(int(fight_id), []).append(
            (int(actor_id), int(character_id) if character_id is not None else None, job))

    result: dict[int, dict] = {}
    for fight in rows:
        fight_id = int(fight.id)
        day = local_date(int(fight.start_at))
        session_override = session_overrides.get(int(fight.session_id or 0), {})
        fight_override = fight_overrides.get(fight_id, {})
        positions = directory.active_positions(day)
        for assignment_id in list(positions):
            member = directory.get(assignment_id)
            character_id = member.character_id if member is not None else None
            positions[assignment_id] = effective_position(
                member, character_id=character_id,
                session_override=session_override.get(character_id),
                fight_override=fight_override.get(assignment_id),
            ) or positions[assignment_id]

        present: set[int] = set()
        guests: set[int] = set()
        guest_characters: set[int] = set()
        identity_by_actor: dict[int, int] = {}
        matched_by_actor: dict[int, int] = {}
        position_by_actor: dict[int, str] = {}
        for actor_id, character_id, job in grouped.get(fight_id, []):
            assignment_id = directory.resolve(character_id, job, day)
            strict_id = directory.strict_match(character_id, job, day)
            if strict_id is not None:
                matched_by_actor[actor_id] = strict_id
            if assignment_id is None:
                guests.add(actor_id)
                if character_id is not None:
                    guest_characters.add(int(character_id))
                continue
            member = directory.get(assignment_id)
            position = effective_position(
                member, character_id=character_id,
                session_override=session_override.get(character_id),
                fight_override=fight_override.get(assignment_id),
            )
            if position:
                positions[assignment_id] = position
                position_by_actor[actor_id] = position
            present.add(assignment_id)
            identity_by_actor[actor_id] = assignment_id

        counts = _coverage(positions[assignment_id] for assignment_id in present
                           if assignment_id in positions)
        if not present:
            cover = "none"
        else:
            cover = "full" if counts["full"] else "short"
        result[fight_id] = {
            "cover": cover,
            "covered_positions": counts["covered_positions"],
            "missing_positions": counts["missing_positions"],
            "positions": positions,
            "present_members": present,
            "guests": guests,
            "guest_characters": guest_characters,
            "identity_by_actor": identity_by_actor,
            "assignment_by_actor": dict(identity_by_actor),
            # 0.5.0：严格匹配 = 当天在队且职业一致（无回落）；未匹配的 actor 不出现。
            "matched_by_actor": matched_by_actor,
            "position_by_actor": position_by_actor,
        }
    return result


@dataclass
class SessionIdentityParticipants:
    identities: set[int] = field(default_factory=set)
    guests: set[int] = field(default_factory=set)
    guest_characters: set[int] = field(default_factory=set)
    identity_by_actor: dict[int, int] = field(default_factory=dict)
    # 0.5.0：严格匹配（当天在队 + 职业一致）的 assignment；未匹配的 actor 不出现。
    matched_by_actor: dict[int, int] = field(default_factory=dict)
    position_by_actor: dict[int, str] = field(default_factory=dict)
    position_by_identity: dict[int, str] = field(default_factory=dict)

    @property
    def assignments(self) -> set[int]:
        return self.identities

    @property
    def assignment_by_actor(self) -> dict[int, int]:
        return self.identity_by_actor

    @property
    def strict_by_actor(self) -> dict[int, int]:
        return self.matched_by_actor


def session_identity_participants(db: Session,
                                  session_ids: Iterable[int]) -> dict[int, SessionIdentityParticipants]:
    """场次 → 去重 assignment / 未匹配 actor / 有效位置（跨该场所有战斗）。"""
    ids = [int(session_id) for session_id in session_ids if session_id is not None]
    if not ids:
        return {}
    fights = list(db.scalars(select(Fight).where(Fight.session_id.in_(ids))
                             .order_by(Fight.start_at, Fight.id)))
    project_ids = sorted({int(fight.project_id) for fight in fights})
    result: dict[int, SessionIdentityParticipants] = {
        session_id: SessionIdentityParticipants() for session_id in ids
    }
    for project_id in project_ids:
        project_fights = [fight for fight in fights if int(fight.project_id) == project_id]
        views = build_fight_views(db, project_id, project_fights)
        for fight in project_fights:
            session_id = int(fight.session_id or 0)
            bucket = result.get(session_id)
            view = views.get(int(fight.id))
            if bucket is None or view is None:
                continue
            bucket.identities.update(view["present_members"])
            bucket.guests.update(view["guests"])
            bucket.guest_characters.update(view.get("guest_characters") or set())
            bucket.identity_by_actor.update(view["identity_by_actor"])
            bucket.matched_by_actor.update(view.get("matched_by_actor") or {})
            bucket.position_by_actor.update(view["position_by_actor"])
            bucket.position_by_identity.update(view["positions"])
    return result
