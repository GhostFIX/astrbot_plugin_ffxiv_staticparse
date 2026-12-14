"""排班：周规则 -> 具体班次实例；班次与场次按时间窗互相匹配。

0.2.0-beta4-B1 起支持**按周覆盖**：``schedule_rule.week_start`` 非空表示只对那一周
生效的规则（周一日期），为空表示全局默认。生成某一天时，如果它所在周存在覆盖规则，
就只用覆盖规则；否则回退全局规则。

P0（0.4.x）起支持**排班版本**（``schedule_version`` / ``schedule_version_rule``）：
项目有版本时，某天被某个版本覆盖（``starts_on <= day <= ends_on``，ends_on 为空 =
一直生效）就用该版本的规则；多个版本同时覆盖取 ``starts_on`` 最晚的一个。
生效优先级：**按周覆盖规则 > 版本规则 > 全局规则**。

生成分两种：

* **滚动生成** ``generate_occurrences``：沿用旧窗口（今天前 4 周 ~ 未来 8 周），
  用于兼容旧调用。
* **历史补齐** ``generate_historical``：起点取 ``max(Day1, 最早战斗日期)``，两者
  都没有时退回项目创建日期；终点未来 8 周（归档后截断到 ``ended_on``）。规则变更、
  Day1 变更、手动补齐都走这一条，只补缺失的，不覆盖已存在的班次。

按周重建 ``regenerate_week`` 只改那一周未执行的计划班次：有实际场次 / 出勤 /
调整记录 / 非 ``scheduled`` 状态的班次一律保留。
"""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from ..core.timeutil import combine, date_str, local_date, parse_date, to_local
from ..models import (
    Attendance, Fight, OccurrenceAttendance, OccurrenceMeta, Project, RaidSession,
    ScheduleOccurrence, ScheduleVersion, ScheduleVersionRule, now_ms,
)
from .lifecycle import get_ended_on
from .prefs import get_day_one
from .schedule_versions import EARLIEST_DAY

RAID_KINDS = ("scheduled", "confirmed", "rescheduled")

# 自动补齐 / 重新开启统一看到「未来 8 周」
BACKFILL_WEEKS_FORWARD = 8


def normalize_week_start(value: str | date) -> str:
    """把任意日期归一化到所在 ISO 周（周一），返回 ``YYYY-MM-DD``。

    非法日期抛 ``ValueError``（接口层转 422）。
    """
    day = value if isinstance(value, date) else parse_date(str(value).strip())
    return date_str(day - timedelta(days=day.isoweekday() - 1))


def week_bounds(week_start: str | date) -> tuple[date, date]:
    """返回该周的 (周一, 周日)。"""
    monday = parse_date(normalize_week_start(week_start))
    return monday, monday + timedelta(days=6)


def _week_key(day: date) -> str:
    return date_str(day - timedelta(days=day.isoweekday() - 1))


def generation_bounds(db: Session, project_id: int) -> tuple[date, date]:
    """历史补齐的默认区间。

    起点 = ``max(Day1, 最早战斗日期)``；两者都没有时保留旧的「向前 4 周」窗口，
    这样新建项目后补导上周日志仍能匹配到班次（历史锚点出现后起点会自动前移）。

    终点 = 今天 + 8 周，已归档的项目再截断到 ``ended_on``（含当天）。
    """
    today = to_local(now_ms()).date()
    candidates: list[date] = []
    day_one = get_day_one(db, project_id)
    if day_one:
        try:
            candidates.append(parse_date(day_one))
        except ValueError:
            pass
    earliest = db.scalar(select(func.min(Fight.start_at)).where(
        Fight.project_id == project_id))
    if earliest is not None:
        candidates.append(parse_date(local_date(int(earliest))))
    start_day = max(candidates) if candidates else today - timedelta(weeks=4)

    end_day = today + timedelta(weeks=BACKFILL_WEEKS_FORWARD)
    ended_on = get_ended_on(db, project_id)
    if ended_on:
        try:
            end_day = min(end_day, parse_date(ended_on))
        except ValueError:
            pass
    return start_day, end_day


def _project_versions(db: Session, project_id: int
                      ) -> list[tuple[ScheduleVersion, list[ScheduleVersionRule]]]:
    """P0 排班版本 + 各自规则，按 starts_on / id 升序。"""
    versions = list(db.scalars(select(ScheduleVersion).where(
        ScheduleVersion.project_id == project_id).order_by(
        ScheduleVersion.starts_on, ScheduleVersion.id)))
    if not versions:
        return []
    rules = list(db.scalars(select(ScheduleVersionRule).where(
        ScheduleVersionRule.version_id.in_([int(row.id) for row in versions])
    ).order_by(ScheduleVersionRule.weekday, ScheduleVersionRule.start_minute,
               ScheduleVersionRule.id)))
    grouped: dict[int, list[ScheduleVersionRule]] = {}
    for rule in rules:
        grouped.setdefault(int(rule.version_id), []).append(rule)
    return [(version, grouped.get(int(version.id), [])) for version in versions]


def _version_rules_for_day(
        versions: list[tuple[ScheduleVersion, list[ScheduleVersionRule]]],
        day: date) -> list[ScheduleVersionRule] | None:
    """覆盖当天的版本规则；不在任何版本内返回 None。

    闭区间：``starts_on <= day <= ends_on``（ends_on 为空 = 一直生效）。多个版本
    同时覆盖时取 starts_on 最晚（再按 id 最大）的一个，结果确定。
    """
    if not versions:
        return None
    day_text = date_str(day)
    best: tuple[tuple[str, int], list[ScheduleVersionRule]] | None = None
    for version, rules in versions:
        starts_on = version.starts_on
        # 空开始日期与基线哨兵 1970-01-01 同为「自最初生效」，对所有日期适用；
        # 起点等同时按 id 取最新（默认方案压过基线）。
        if starts_on and starts_on != EARLIEST_DAY and day_text < starts_on:
            continue
        if version.ends_on is not None and day_text > version.ends_on:
            continue
        start_key = "" if not starts_on or starts_on == EARLIEST_DAY else starts_on
        key = (start_key, int(version.id))
        if best is None or key >= best[0]:
            best = (key, rules)
    return None if best is None else best[1]


def desired_slots(db: Session, project_id: int, start_day: date,
                  end_day: date) -> dict[int, int]:
    """排班版本规则在 ``[start_day, end_day]`` 内应生成的班次槽。

    0.5.0：**只使用排班版本**（``schedule_version`` / ``schedule_version_rule``）。
    返回 ``{start_at: end_at}``，同一个开始时间只保留第一条规则。
    """
    if start_day > end_day:
        return {}
    versions = _project_versions(db, project_id)
    if not versions:
        return {}

    slots: dict[int, int] = {}
    day = start_day
    while day <= end_day:
        version_rules = _version_rules_for_day(versions, day)
        for rule in (version_rules or []):
            if day.isoweekday() != rule.weekday:
                continue
            offset = 1 if rule.end_minute <= rule.start_minute else 0
            start_at = combine(date_str(day), rule.start_minute)
            end_at = combine(date_str(day), rule.end_minute, day_offset=offset)
            slots.setdefault(int(start_at), int(end_at))
        day += timedelta(days=1)
    return slots


def _existing_slots(db: Session, project_id: int) -> tuple[set[int], set[int]]:
    """已有班次的 start_at 与调班前的原始 start_at，用于去重。"""
    starts: set[int] = set()
    moved: set[int] = set()
    rows = db.execute(select(
        ScheduleOccurrence.start_at, ScheduleOccurrence.moved_from_start,
    ).where(ScheduleOccurrence.project_id == project_id)).all()
    for start_at, moved_from in rows:
        starts.add(int(start_at))
        if moved_from is not None:
            moved.add(int(moved_from))
    return starts, moved


def generate_range(db: Session, project_id: int, start_day: date,
                   end_day: date | None = None, *, dry_run: bool = False) -> list[str]:
    """按周规则（含按周覆盖）生成 ``[start_day, end_day]`` 的班次；返回新增的 occ_date。

    * 只补缺失的：已存在的 start_at（以及被调班腾出来的原始 start_at）直接跳过。
    * 不覆盖任何已有班次（确认 / 调班 / 取消 / 加练都保持原样）。
    * 项目已归档时终点截断到结束日，绝不生成结束日之后的班次。
    """
    ended_on = get_ended_on(db, project_id)
    if ended_on:
        try:
            cap = parse_date(ended_on)
        except ValueError:
            cap = None
        if cap is not None:
            end_day = cap if end_day is None else min(end_day, cap)
    if end_day is None:
        end_day = to_local(now_ms()).date() + timedelta(weeks=BACKFILL_WEEKS_FORWARD)
    if start_day > end_day:
        return []

    slots = desired_slots(db, project_id, start_day, end_day)
    if not slots:
        return []

    starts, moved = _existing_slots(db, project_id)
    created: list[str] = []
    for start_at in sorted(slots):
        if start_at in starts or start_at in moved:
            continue
        end_at = slots[start_at]
        occ_date = local_date(start_at)
        if not dry_run:
            db.add(ScheduleOccurrence(
                project_id=project_id, occ_date=occ_date,
                start_at=start_at, end_at=end_at, kind="scheduled",
                updated_at=now_ms(),
            ))
        starts.add(start_at)
        created.append(occ_date)
    if not dry_run:
        db.flush()
    return created


def generate_historical(db: Session, project_id: int, *, start_day: date | None = None,
                        end_day: date | None = None, dry_run: bool = False) -> dict:
    """历史补齐：默认从项目起点补到未来 8 周；显式 from/to 可覆盖区间。"""
    bound_start, bound_end = generation_bounds(db, project_id)
    start = start_day or bound_start
    end = end_day or bound_end
    if end_day is not None:
        # 显式终点也要遵守结束日；结束日之后绝不再生成
        ended_on = get_ended_on(db, project_id)
        if ended_on:
            try:
                end = min(end, parse_date(ended_on))
            except ValueError:
                pass
    dates = generate_range(db, project_id, start, end, dry_run=dry_run)
    return {
        "added": len(dates),
        "dates": dates,
        "dry_run": bool(dry_run),
        "from": date_str(start),
        "to": date_str(end),
    }


# ---------------------------------------------------------------- 未执行计划维护


def _delete_occurrences(db: Session, occurrences: list[ScheduleOccurrence]) -> None:
    """删除一批「未执行计划」并显式清理依赖行（兼容未开外键的旧库）。

    调用方负责先用 :func:`protected_occurrence_ids` 排除有实际场次 / 出勤 / 调整的
    班次；这里只解绑场次，不删除场次本身（真实战斗永远保留）。
    """
    ids = [int(occ.id) for occ in occurrences]
    if not ids:
        return
    db.execute(update(RaidSession).where(RaidSession.occurrence_id.in_(ids))
               .values(occurrence_id=None))
    db.execute(delete(OccurrenceAttendance).where(OccurrenceAttendance.occurrence_id.in_(ids)))
    db.execute(delete(Attendance).where(Attendance.occurrence_id.in_(ids)))
    db.execute(delete(OccurrenceMeta).where(OccurrenceMeta.occurrence_id.in_(ids)))
    db.execute(delete(ScheduleOccurrence).where(ScheduleOccurrence.id.in_(ids)))
    db.flush()


def delete_unexecuted_plans(db: Session, project_id: int, *,
                            start_at: int | None = None,
                            end_at: int | None = None) -> int:
    """删除区间内**未执行**的计划班次（``kind='scheduled'`` 且无实际/调整记录）。

    返回删除数量。全局规则变更前用它清掉旧计划，再按新规则补齐。
    """
    from .attendance import protected_occurrence_ids

    stmt = select(ScheduleOccurrence).where(
        ScheduleOccurrence.project_id == project_id,
        ScheduleOccurrence.kind == "scheduled",
    )
    if start_at is not None:
        stmt = stmt.where(ScheduleOccurrence.start_at >= start_at)
    if end_at is not None:
        stmt = stmt.where(ScheduleOccurrence.start_at <= end_at)
    occurrences = list(db.scalars(stmt))
    if not occurrences:
        return 0
    protected = protected_occurrence_ids(db, project_id, occurrences)
    stale = [occ for occ in occurrences if int(occ.id) not in protected]
    _delete_occurrences(db, stale)
    return len(stale)


def regenerate_week(db: Session, project_id: int, week_start: str | date, *,
                    dry_run: bool = False) -> dict:
    """按周重建：只更新 / 删除该周未执行的计划班次。

    * 有实际场次（session/fight）、出勤/调整记录、非 ``scheduled`` 状态、
      调班过的班次一律保留，绝不删除。
    * 计划班次：开始时间仍在规则槽里 → 只更新结束时间 / rule_id；不在槽里 → 删除。
    * 最后只补该周缺失的槽，不会碰其他周。
    """
    from .attendance import protected_occurrence_ids

    monday, sunday = week_bounds(week_start)
    lo = combine(date_str(monday), 0)
    hi = combine(date_str(sunday + timedelta(days=1)), 0)  # 下周一 00:00（不含）
    occurrences = list(db.scalars(select(ScheduleOccurrence).where(
        ScheduleOccurrence.project_id == project_id,
        ScheduleOccurrence.start_at >= lo,
        ScheduleOccurrence.start_at < hi,
    ).order_by(ScheduleOccurrence.start_at)))

    desired = desired_slots(db, project_id, monday, sunday)
    protected = protected_occurrence_ids(db, project_id, occurrences)
    stale: list[ScheduleOccurrence] = []
    kept_starts: set[int] = set()
    updated = 0
    kept = 0
    for occ in occurrences:
        if int(occ.id) in protected:
            kept += 1
            kept_starts.add(int(occ.start_at))
            continue
        target = desired.get(int(occ.start_at))
        if target is None:
            stale.append(occ)
            kept_starts.discard(int(occ.start_at))
            continue
        kept += 1
        kept_starts.add(int(occ.start_at))
        end_at = target
        if int(occ.end_at) != end_at:
            updated += 1
            if not dry_run:
                occ.end_at = end_at
                occ.updated_at = now_ms()

    # 调班腾出来的原始时间也不能再生成（与 generate_range 口径一致）。
    _, moved = _existing_slots(db, project_id)
    missing = [start for start in sorted(desired)
               if start not in kept_starts and start not in moved]
    added_dates = [local_date(start) for start in missing]

    if not dry_run:
        _delete_occurrences(db, stale)
        added_dates = generate_range(db, project_id, monday, sunday)
    return {
        "week_start": date_str(monday),
        "from": date_str(monday),
        "to": date_str(sunday),
        "added": len(added_dates),
        "removed": len(stale),
        "updated": updated,
        "kept": kept,
        "preserved": len(protected),
    }


def regenerate_range(db: Session, project_id: int, start_day: date,
                     end_day: date) -> dict:
    """按周重建 ``[start_day, end_day]`` 内**未执行**的计划班次。

    P0 排班版本写入后使用：版本规则可能改变任意一天的槽位，因此逐周调用
    :func:`regenerate_week`（有实际场次 / 出勤 / 调整 / 锁定的班次一律保留）。
    区间会被收敛到 :func:`generation_bounds`（项目历史起点 ~ 未来 8 周 /
    归档日），避免对不存在班次的远古日期做无意义的空转。
    """
    bound_start, bound_end = generation_bounds(db, project_id)
    start = max(start_day, bound_start)
    end = min(end_day, bound_end)
    result = {
        "from": date_str(start) if start <= end else None,
        "to": date_str(end) if start <= end else None,
        "added": 0, "removed": 0, "updated": 0, "kept": 0, "preserved": 0,
        "weeks": 0,
    }
    if start > end:
        return result
    monday = parse_date(normalize_week_start(start))
    while monday <= end:
        week = regenerate_week(db, project_id, monday)
        result["weeks"] += 1
        for key in ("added", "removed", "updated", "kept", "preserved"):
            result[key] += int(week.get(key) or 0)
        monday += timedelta(days=7)
    return result


def find_matching_occurrence(db: Session, project_id: int, start_at: int, end_at: int) -> ScheduleOccurrence | None:
    """时间窗重叠（含宽限）里重叠最多的非取消班次。

    0.5.0：宽限唯一来源是**项目级** ``schedule_grace_minutes``（prefs）；
    版本规则 / 旧规则的 ``grace_minutes`` 不参与匹配。
    """
    from .prefs import get_schedule_grace_minutes

    grace = get_schedule_grace_minutes(db, project_id) * 60_000
    rows = list(db.scalars(select(ScheduleOccurrence).where(
        ScheduleOccurrence.project_id == project_id,
        ScheduleOccurrence.kind != "canceled",
        ScheduleOccurrence.start_at <= end_at + grace,
        ScheduleOccurrence.end_at >= start_at - grace,
    )))
    best, best_overlap = None, 0
    for occ in rows:
        overlap = min(end_at, occ.end_at) - max(start_at, occ.start_at)
        if overlap > best_overlap:
            best, best_overlap = occ, overlap
    return best


def kind_for_occurrence(occ: ScheduleOccurrence | None) -> str:
    if occ is None:
        return "practice"
    return "raid" if occ.kind in RAID_KINDS else "practice"
