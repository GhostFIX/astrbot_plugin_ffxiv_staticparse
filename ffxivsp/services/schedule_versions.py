"""P0 排班版本（schedule version）：一段日期内生效的一套周规则。

* 版本日期为本地日期**闭区间**：``starts_on <= day <= ends_on``，``ends_on``
  为空 = 一直生效；
* 同一天命中多个版本时取 ``starts_on`` 最晚（再按 id 最大）的一个，允许边界日
  重叠但结果确定；
* 生成优先级见 :func:`app.services.schedule.desired_slots`：覆盖当天的版本规则 >
  全局规则；
* 版本规则字段口径一致（``end_minute <= start_minute`` 表示跨夜，结束时间落到次日）。
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..core.timeutil import date_str, parse_date
from ..models import (
    ScheduleVersion, ScheduleVersionRule, now_ms,
)

MAX_VERSION_RULES = 50
# 新建项目默认上班方案的版本名称 / 项目级宽限（规则里的 grace 仅为兼容保留）。
DEFAULT_SCHEDULE_LABEL = "默认上班方案"
DEFAULT_SCHEDULE_GRACE_MINUTES = 30


class VersionError(ValueError):
    """排班版本业务错误（接口层 422）。"""


class VersionNotFound(VersionError):
    """排班版本不存在（接口层 404）。"""


def normalize_day(value: str | None, *, field: str = "日期") -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return date_str(parse_date(text))
    except ValueError as exc:
        raise VersionError(f"{field} 需要合法的 YYYY-MM-DD 日期") from exc


def _validate_dates(starts_on: str | None, ends_on: str | None
                    ) -> tuple[str | None, str | None]:
    """校验版本起止日期；开始日期允许为空（= 自最初生效，不限起点）。

    0.2.0-a-astrbot：空开始日期从「解析成今天」改为「保留为空」——
    新建项目的默认上班方案不再默认从今天起算。
    """
    start = normalize_day(starts_on, field="开始日期")
    end = normalize_day(ends_on, field="结束日期")
    if start is not None and end is not None and end < start:
        raise VersionError("结束日期不能早于开始日期")
    return start, end


def _rule_values(rule) -> dict:
    """从 pydantic 入参 / dict 读取一条规则并校验取值范围。"""

    def value(name: str, default=None):
        if isinstance(rule, dict):
            return rule.get(name, default)
        return getattr(rule, name, default)

    try:
        weekday = int(value("weekday"))
    except (TypeError, ValueError) as exc:
        raise VersionError("星期需要 1–7 的整数") from exc
    if not 1 <= weekday <= 7:
        raise VersionError("星期需要 1–7 的整数")
    try:
        start_minute = int(value("start_minute"))
        end_minute = int(value("end_minute"))
    except (TypeError, ValueError) as exc:
        raise VersionError("班次开始 / 结束时间需要整数分钟") from exc
    if not 0 <= start_minute <= 1440 or not 0 <= end_minute <= 1440:
        raise VersionError("班次开始 / 结束时间需要在 0–1440 分钟之间")
    return {
        "weekday": weekday, "start_minute": start_minute,
        "end_minute": end_minute,
    }


def _rule_payload(rule: ScheduleVersionRule) -> dict:
    return {
        "id": int(rule.id),
        "version_id": int(rule.version_id),
        "weekday": int(rule.weekday),
        "start_minute": int(rule.start_minute),
        "end_minute": int(rule.end_minute),
    }


def get_version(db: Session, project_id: int, version_id: int) -> ScheduleVersion:
    row = db.get(ScheduleVersion, int(version_id))
    if row is None or int(row.project_id) != int(project_id):
        raise VersionNotFound("排班版本不存在")
    return row


def _rules_of(db: Session, version_id: int) -> list[ScheduleVersionRule]:
    return list(db.scalars(select(ScheduleVersionRule).where(
        ScheduleVersionRule.version_id == int(version_id)).order_by(
        ScheduleVersionRule.weekday, ScheduleVersionRule.start_minute,
        ScheduleVersionRule.id)))


def version_payload(db: Session, version: ScheduleVersion) -> dict:
    return {
        "id": int(version.id),
        "project_id": int(version.project_id),
        "label": version.label,
        "starts_on": version.starts_on,
        "ends_on": version.ends_on,
        "rules": [_rule_payload(rule) for rule in _rules_of(db, int(version.id))],
        "created_at": version.created_at,
        "updated_at": version.updated_at,
    }


def list_versions(db: Session, project_id: int) -> list[dict]:
    rows = list(db.scalars(select(ScheduleVersion).where(
        ScheduleVersion.project_id == project_id).order_by(
        ScheduleVersion.starts_on, ScheduleVersion.id)))
    return [version_payload(db, row) for row in rows]


def _replace_rules(db: Session, version: ScheduleVersion, rules) -> None:
    from sqlalchemy import delete

    values = [_rule_values(rule) for rule in list(rules or [])]
    if len(values) > MAX_VERSION_RULES:
        raise VersionError(f"版本规则最多 {MAX_VERSION_RULES} 条")
    db.execute(delete(ScheduleVersionRule).where(
        ScheduleVersionRule.version_id == int(version.id)))
    for item in values:
        db.add(ScheduleVersionRule(version_id=int(version.id), **item))
    db.flush()


def create_version(db: Session, project_id: int, *, label: str,
                   starts_on: str | None, ends_on: str | None = None,
                   rules=None) -> ScheduleVersion:
    """创建一个排班版本；``starts_on`` 为空 = 自最初生效（不限起点）。

    0.2.0-a-astrbot：空开始日期不再解析成 Day1 / 最早历史 / 今天，
    而是保留为空，由匹配逻辑视为对所有日期生效。
    """
    text = (label or "").strip()
    if not text:
        raise VersionError("版本名称不能为空")
    start = normalize_day(starts_on, field="开始日期")
    start, end = _validate_dates(start, ends_on)
    row = ScheduleVersion(
        project_id=int(project_id), label=text[:80], starts_on=start, ends_on=end,
        created_at=now_ms(), updated_at=now_ms(),
    )
    db.add(row)
    db.flush()
    _replace_rules(db, row, rules)
    return row


def create_default_schedule_version(db: Session, project_id: int, *,
                                    weekdays, start_minute: int,
                                    end_minute: int) -> ScheduleVersion | None:
    """新建项目的「默认上班方案」版本；``weekdays`` 为空返回 None。

    * 每个 weekday 生成一条同时间段规则；规则 ``grace_minutes`` 只为兼容保留，
      真正生效的是**项目级** ``schedule_grace_minutes``（这里显式写 30）；
    * ``starts_on`` 留空：不限开始日期（自最初生效），不再默认从今天起算。
    """
    from .prefs import set_schedule_grace_minutes

    values = sorted({int(weekday) for weekday in (weekdays or [])})
    if not values:
        return None
    rules = [{
        "weekday": weekday,
        "start_minute": int(start_minute),
        "end_minute": int(end_minute),
    } for weekday in values]
    version = create_version(
        db, project_id, label=DEFAULT_SCHEDULE_LABEL, starts_on=None, rules=rules,
    )
    set_schedule_grace_minutes(db, project_id, DEFAULT_SCHEDULE_GRACE_MINUTES)
    db.flush()
    return version


def update_version(db: Session, version: ScheduleVersion, *, fields: dict
                   ) -> ScheduleVersion:
    """部分更新；``fields`` 来自 ``model_dump(exclude_unset=True)``。

    ``rules`` 出现即整体替换（``[]`` = 该版本没有班次）；``ends_on`` 可显式置空。
    """
    if "label" in fields:
        text = (fields.pop("label") or "").strip()
        if not text:
            raise VersionError("版本名称不能为空")
        version.label = text[:80]
    if "starts_on" in fields or "ends_on" in fields:
        start_value = fields.pop("starts_on", version.starts_on)
        # 显式 null / 空字符串 = 清除开始日期（自最初生效），不再回退解析成今天。
        if start_value is not None and not str(start_value).strip():
            start_value = None
        end_value = fields.pop("ends_on", version.ends_on)
        start, end = _validate_dates(start_value, end_value)
        version.starts_on, version.ends_on = start, end
    rules = fields.pop("rules", None)
    for name in fields:
        raise VersionError("提交的数据包含不支持的字段，请刷新页面后重试")
    version.updated_at = now_ms()
    db.flush()
    if rules is not None:
        _replace_rules(db, version, rules)
    return version


def delete_version(db: Session, version: ScheduleVersion) -> None:
    db.delete(version)
    db.flush()


# ---------------------------------------------------------------- 生效规则


def rules_for_day_map(db: Session, project_id: int,
                      days) -> dict[str, list[ScheduleVersionRule] | None]:
    """``{日期: 覆盖当天的版本规则}``；当天不在任何版本内时值为 None。"""
    wanted = {str(day) for day in days if day}
    if not wanted:
        return {}
    versions = list(db.scalars(select(ScheduleVersion).where(
        ScheduleVersion.project_id == project_id).order_by(
        ScheduleVersion.starts_on, ScheduleVersion.id)))
    if not versions:
        return {day: None for day in wanted}
    rules = list(db.scalars(select(ScheduleVersionRule).where(
        ScheduleVersionRule.version_id.in_([int(row.id) for row in versions])
    ).order_by(ScheduleVersionRule.weekday, ScheduleVersionRule.start_minute,
               ScheduleVersionRule.id)))
    grouped: dict[int, list[ScheduleVersionRule]] = {}
    for rule in rules:
        grouped.setdefault(int(rule.version_id), []).append(rule)
    result: dict[str, list[ScheduleVersionRule] | None] = {}
    for day in wanted:
        best = None
        for version in versions:
            starts_on = version.starts_on
            # 空开始日期与基线哨兵 1970-01-01 同为「自最初生效」，对所有日期适用。
            if starts_on and starts_on != EARLIEST_DAY and day < starts_on:
                continue
            if version.ends_on is not None and day > version.ends_on:
                continue
            # 起点等同时（都自最初生效）按 id 取最新：默认方案（新建）压过基线。
            start_key = "" if not starts_on or starts_on == EARLIEST_DAY else starts_on
            key = (start_key, int(version.id))
            if best is None or key >= best[0]:
                best = (key, version)
        result[day] = None if best is None else grouped.get(int(best[1].id), [])
    return result


# ---------------------------------------------------------------- 0.5.0 兼容写入口

BASELINE_LABEL = "基线"
# 未设置 Day1 时，基线版本从「最初」生效（历史日志可能早于项目创建日）。
EARLIEST_DAY = "1970-01-01"


def baseline_start(db: Session, project_id: int) -> str:
    """基线版本起点：显式 Day1 > （迁移时）最早战斗 / 创建日期 > 最初。"""
    from .prefs import get_day_one

    value = get_day_one(db, project_id)
    return value or EARLIEST_DAY


def project_day_one(db: Session, project_id: int) -> str:
    """项目 Day1：prefs > 最早战斗日期 > 项目创建日期（本地）。"""
    from sqlalchemy import func

    from ..core.timeutil import local_date
    from ..models import Fight, Project, now_ms
    from .prefs import get_day_one

    value = get_day_one(db, project_id)
    if value:
        return value
    earliest = db.scalar(select(func.min(Fight.start_at)).where(
        Fight.project_id == project_id))
    if earliest is not None:
        return local_date(int(earliest))
    project = db.get(Project, project_id)
    if project is not None and project.created_at:
        return local_date(int(project.created_at))
    return local_date(now_ms())


def baseline_version(db: Session, project_id: int, *, create: bool = False
                     ) -> ScheduleVersion | None:
    """项目的基线版本（Day1 .. open）；``create=True`` 时不存在就建。"""
    row = db.scalar(select(ScheduleVersion).where(
        ScheduleVersion.project_id == project_id,
        ScheduleVersion.label == BASELINE_LABEL,
    ).order_by(ScheduleVersion.id).limit(1))
    if row is not None or not create:
        return row
    row = ScheduleVersion(
        project_id=int(project_id), label=BASELINE_LABEL,
        starts_on=baseline_start(db, project_id), ends_on=None,
        created_at=now_ms(), updated_at=now_ms(),
    )
    db.add(row)
    db.flush()
    return row


def week_version(db: Session, project_id: int, week_start: str
                 ) -> ScheduleVersion | None:
    """该周（周一 .. 周日）的周界版本；不存在返回 None。"""
    from ..core.timeutil import date_str, parse_date

    monday = parse_date(week_start)
    sunday = date_str(parse_date(week_start) + timedelta(days=6))
    return db.scalar(select(ScheduleVersion).where(
        ScheduleVersion.project_id == project_id,
        ScheduleVersion.starts_on == date_str(monday),
        ScheduleVersion.ends_on == sunday,
    ).order_by(ScheduleVersion.id).limit(1))


def set_effective_rules(db: Session, project_id: int, rules, *,
                        week_start: str | None = None) -> ScheduleVersion | None:
    """兼容旧 ``PUT /schedule/rules``：把规则写进版本，不碰 ``schedule_rule``。

    * ``week_start`` 非空：写该周（周一到周日）的周界版本；规则为空 = 删除该
      版本（那天回落到基线 / 其它版本）。
    * ``week_start`` 为空：写项目基线版本（Day1 .. open）。
    """
    values = [_rule_values(rule) for rule in list(rules or [])]
    if len(values) > MAX_VERSION_RULES:
        raise VersionError(f"版本规则最多 {MAX_VERSION_RULES} 条")
    if week_start is not None:
        from ..core.timeutil import date_str, parse_date

        monday = parse_date(week_start)
        version = week_version(db, project_id, date_str(monday))
        if not values:
            if version is not None:
                db.delete(version)
                db.flush()
            return None
        if version is None:
            sunday = date_str(parse_date(week_start) + timedelta(days=6))
            version = ScheduleVersion(
                project_id=int(project_id), label=f"周覆盖 {date_str(monday)}",
                starts_on=date_str(monday), ends_on=sunday,
                created_at=now_ms(), updated_at=now_ms(),
            )
            db.add(version)
            db.flush()
        _replace_rules(db, version, values)
        version.updated_at = now_ms()
        db.flush()
        return version

    version = baseline_version(db, project_id, create=True)
    _replace_rules(db, version, values)
    version.updated_at = now_ms()
    db.flush()
    return version


def effective_rules_payload(db: Session, project_id: int,
                            week_start: str | None = None) -> list[dict]:
    """旧 ``GET /schedule/rules`` 的出参：从版本规则反推。"""
    if week_start is not None:
        version = week_version(db, project_id, week_start)
        override = version is not None
        if version is None:
            day_rules = rules_for_day_map(db, project_id, [week_start]).get(week_start)
            if day_rules:
                return [{
                    "id": int(rule.id), "weekday": int(rule.weekday),
                    "start_minute": int(rule.start_minute),
                    "end_minute": int(rule.end_minute),
                    "note": None, "week_start": None, "override": False,
                } for rule in day_rules]
            return []
        return [{
            "id": int(rule.id), "weekday": int(rule.weekday),
            "start_minute": int(rule.start_minute),
            "end_minute": int(rule.end_minute),
            "note": None, "week_start": week_start, "override": override,
        } for rule in _rules_of(db, int(version.id))]
    version = baseline_version(db, project_id)
    if version is None:
        return []
    return [{
        "id": int(rule.id), "weekday": int(rule.weekday),
        "start_minute": int(rule.start_minute),
        "end_minute": int(rule.end_minute),
        "note": None, "week_start": None, "override": False,
    } for rule in _rules_of(db, int(version.id))]
