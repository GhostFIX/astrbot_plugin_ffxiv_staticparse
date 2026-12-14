"""过本快照：首杀时冻结的过本跨度 / 有效时长。

口径（与 ProjectOut 一致）：

* ``active_span_days``       全部非小怪战斗：最早一场 → 最晚一场的本地自然日差；
                             没有战斗 = 0（实时计算，不落库）。
* ``active_effective_ms``    全部非小怪战斗 ``dur_ms`` 之和（实时计算，不落库）。
* ``clear_span_days``        首次战斗日 → 首杀日的本地自然日差；无击杀 = NULL。
* ``clear_effective_ms``     首次战斗 → 首杀（含首杀那场）非小怪 ``dur_ms`` 之和；
                             无击杀 = NULL。
* ``clear_snapshot_at``      快照写入时间（UTC 毫秒）；无击杀 = NULL。
* ``clear_snapshot_version`` 快照口径版本，见 :data:`SNAPSHOT_VERSION`。

快照只在「首杀之前（含首杀）的战斗发生变化」时才会改写；首杀之后再 +1 场
（post-kill）只会让 active 指标增长，``clear_*`` 与 ``clear_snapshot_at`` 保持不变。
实现上始终计算一次候选值再与库里的值比较，因此 post-kill 导入不会产生写操作。
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.timeutil import local_date, parse_date
from ..models import Fight, Project, now_ms

# 快照口径版本：将来若修改 clear_* 的定义，提升此值即可让旧快照在下次刷新时重算。
SNAPSHOT_VERSION = 1


def times_from_fights(fights: Iterable[Fight]) -> dict:
    """从一组战斗（应已排除小怪）计算 active / clear 口径。"""
    rows = [fight for fight in fights if not int(getattr(fight, "is_trash", 0) or 0)]
    first_fight_at = min((int(fight.start_at) for fight in rows), default=None)
    last_fight_at = max((int(fight.start_at) for fight in rows), default=None)
    kills = [fight for fight in rows if int(getattr(fight, "is_kill", 0) or 0)]
    first_kill_at = min((int(fight.start_at) for fight in kills), default=None)

    active_span_days = 0
    if first_fight_at is not None and last_fight_at is not None:
        active_span_days = max(0, (
            parse_date(local_date(last_fight_at)) - parse_date(local_date(first_fight_at))
        ).days)
    active_effective_ms = sum(int(fight.dur_ms or 0) for fight in rows)

    if first_kill_at is not None and first_fight_at is not None:
        clear_span_days = max(0, (
            parse_date(local_date(first_kill_at)) - parse_date(local_date(first_fight_at))
        ).days)
        clear_effective_ms = sum(
            int(fight.dur_ms or 0) for fight in rows if int(fight.start_at) <= first_kill_at
        )
    else:
        clear_span_days = None
        clear_effective_ms = None

    return {
        "first_fight_at": first_fight_at,
        "last_fight_at": last_fight_at,
        "first_kill_at": first_kill_at,
        "active_span_days": active_span_days,
        "active_effective_ms": active_effective_ms,
        "clear_span_days": clear_span_days,
        "clear_effective_ms": clear_effective_ms,
    }


def refresh_clear_snapshot(db: Session, project_id: int, *, now: int | None = None) -> dict:
    """刷新单个项目的过本快照；值没变化时不写库。

    返回值为最近一次计算出的口径 + ``snapshot_changed``（是否发生写操作）。
    调用方负责 commit（导入 / 旧存档 / 删除报告等写路径都在同一事务里）。
    """
    project = db.get(Project, int(project_id))
    if project is None:
        return {}
    fights = list(db.scalars(select(Fight).where(
        Fight.project_id == int(project_id), Fight.is_trash == 0,
    )))
    times = times_from_fights(fights)
    has_kill = times["first_kill_at"] is not None
    candidate_span = times["clear_span_days"] if has_kill else None
    candidate_ms = times["clear_effective_ms"] if has_kill else None
    candidate_at = (now or now_ms()) if has_kill else None

    stored_current = (
        project.clear_first_kill_at == times["first_kill_at"]
        and project.clear_span_days == candidate_span
        and project.clear_effective_ms == candidate_ms
        and (project.clear_snapshot_at is not None) == has_kill
        and project.clear_snapshot_version == SNAPSHOT_VERSION
    )
    if not stored_current:
        # 无击杀时需要清空旧快照（例如报告被删 / 首杀被回滚）。
        project.clear_first_kill_at = times["first_kill_at"]
        project.clear_span_days = candidate_span
        project.clear_effective_ms = candidate_ms
        project.clear_snapshot_at = candidate_at
        project.clear_snapshot_version = SNAPSHOT_VERSION
        db.flush()
    times["snapshot_changed"] = not stored_current
    times["clear_snapshot_at"] = project.clear_snapshot_at
    times["clear_snapshot_version"] = project.clear_snapshot_version
    return times


def backfill_clear_snapshots(db: Session, *, now: int | None = None) -> int:
    """启动迁移：给已有击杀、但还没写快照的旧项目补一份冻结快照。

    只扫描 ``clear_snapshot_at IS NULL`` 且有非小怪击杀的项目，幂等；返回写入数量。
    """
    projects = list(db.scalars(
        select(Project).join(Fight, Fight.project_id == Project.id).where(
            Project.clear_snapshot_at.is_(None),
            Fight.is_kill == 1,
            Fight.is_trash == 0,
        ).distinct()
    ))
    changed = 0
    for project in projects:
        result = refresh_clear_snapshot(db, project.id, now=now)
        if result.get("snapshot_changed"):
            changed += 1
    db.commit()
    return changed
