"""项目级偏好与检查点设置。

- ``day_one_{project_id}``：项目 Day 1
- ``phase_threshold_{project_id}``：阶段完成阈值（默认 5）
- ``zone_{project_id}``：报告副本筛选（空字符串 = 不过滤，0.1.5 旧口径，保留兼容）
- ``encounter_id_{project_id}`` / ``encounter_name_{project_id}``：0.1.8 副本（FFLogs
  encounterID）筛选；空 = 不过滤。比 zone 字符串更精确，供预览 / 批量导入 / 监控共用。
  ``encounter_name`` 始终保存 FFLogs 原名（不做中文映射）。
- ``encounter_display_name_{project_id}``：0.2.0-beta2 项目自定义副本显示名（项目卡片 /
  页头用）；空 = 回退 FFLogs 原名，再回退内容类型标签。
- ``preview_concurrency``：0.2.0-beta4-B1 清理新增的**全局**设置（不按项目），
  报告预览 enrichment 的并发上限，默认 3，范围 1..6。
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from ..core.config import settings
from ..core.timeutil import date_str, parse_date
from ..models import AppSetting, now_ms

PHASE_THRESHOLD_DEFAULT = 5
PHASE_THRESHOLD_MIN = 1
PHASE_THRESHOLD_MAX = 50
PREVIEW_CONCURRENCY_KEY = "preview_concurrency"
PREVIEW_CONCURRENCY_DEFAULT = 3
PREVIEW_CONCURRENCY_MIN = 1
PREVIEW_CONCURRENCY_MAX = 6
ZONE_MAX_LENGTH = 120
ENCOUNTER_NAME_MAX_LENGTH = 120


def _day_one_key(project_id: int) -> str:
    return f"day_one_{project_id}"


def _phase_threshold_key(project_id: int) -> str:
    return f"phase_threshold_{project_id}"


def _zone_key(project_id: int) -> str:
    return f"zone_{project_id}"


def _encounter_id_key(project_id: int) -> str:
    return f"encounter_id_{project_id}"


def _encounter_name_key(project_id: int) -> str:
    return f"encounter_name_{project_id}"


def _encounter_display_name_key(project_id: int) -> str:
    return f"encounter_display_name_{project_id}"


def normalize_day_one(value: str | None) -> str | None:
    """校验并归一化 ISO 日期；空字符串等同于未设置。非法日期抛 ValueError。"""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    return date_str(parse_date(text))


def _upsert(db: Session, key: str, value: str) -> None:
    row = db.get(AppSetting, key)
    if row:
        row.value = value
        row.updated_at = now_ms()
    else:
        db.add(AppSetting(key=key, value=value, updated_at=now_ms()))


def _int_value(db: Session, key: str, default: int, low: int, high: int) -> int:
    row = db.get(AppSetting, key)
    try:
        value = int(row.value) if row else default
    except (TypeError, ValueError):
        value = default
    return max(low, min(value, high))


def get_day_one(db: Session, project_id: int) -> str | None:
    row = db.get(AppSetting, _day_one_key(project_id))
    return row.value if row and row.value else None


def set_day_one(db: Session, project_id: int, value: str | None) -> None:
    """设置项目 Day 1；传 None / 空字符串时清除。"""
    key = _day_one_key(project_id)
    normalized = normalize_day_one(value)
    row = db.get(AppSetting, key)
    if normalized is None:
        if row:
            db.delete(row)
        return
    _upsert(db, key, normalized)


def normalize_phase_threshold(value: int | None) -> int:
    if value is None:
        return PHASE_THRESHOLD_DEFAULT
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("阶段完成阈值需要 1–50 的整数") from exc
    if number < PHASE_THRESHOLD_MIN or number > PHASE_THRESHOLD_MAX:
        raise ValueError("阶段完成阈值需要 1–50 的整数")
    return number


def get_phase_threshold(db: Session, project_id: int) -> int:
    return _int_value(db, _phase_threshold_key(project_id), PHASE_THRESHOLD_DEFAULT,
                      PHASE_THRESHOLD_MIN, PHASE_THRESHOLD_MAX)


def set_phase_threshold(db: Session, project_id: int, value: int | None) -> int:
    threshold = normalize_phase_threshold(value)
    _upsert(db, _phase_threshold_key(project_id), str(threshold))
    return threshold


def normalize_zone(value: str | None) -> str:
    """副本名只做去空白/截断；空字符串表示不过滤。"""
    return (value or "").strip()[:ZONE_MAX_LENGTH]


def get_zone(db: Session, project_id: int) -> str:
    row = db.get(AppSetting, _zone_key(project_id))
    return (row.value or "").strip() if row else ""


def set_zone(db: Session, project_id: int, value: str | None) -> str:
    """设置项目副本筛选；传 None / 空字符串时清除。"""
    key = _zone_key(project_id)
    zone = normalize_zone(value)
    row = db.get(AppSetting, key)
    if not zone:
        if row:
            db.delete(row)
        return ""
    _upsert(db, key, zone)
    return zone


def normalize_encounter_name(value: str | None) -> str:
    """副本名只做去空白/截断；空字符串表示未记录。"""
    return (value or "").strip()[:ENCOUNTER_NAME_MAX_LENGTH]


def get_encounter_id(db: Session, project_id: int) -> int | None:
    """项目副本筛选的 encounterID；未设置 / 非法 / 0 都按不过滤处理。"""
    row = db.get(AppSetting, _encounter_id_key(project_id))
    if not row:
        return None
    try:
        value = int(row.value)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def get_encounter_name(db: Session, project_id: int) -> str:
    row = db.get(AppSetting, _encounter_name_key(project_id))
    return normalize_encounter_name(row.value if row else "")


# 0.2.0：技能数据只覆盖这些副本等级；70/80/90/100。
DUTY_LEVELS = (70, 80, 90, 100)


def _duty_level_key(project_id: int) -> str:
    return f"duty_level_{project_id}"


def normalize_duty_level(value) -> int | None:
    """副本等级只接受 70/80/90/100；空/0/其他值视为未设置。"""
    try:
        level = int(value) if value is not None else 0
    except (TypeError, ValueError):
        return None
    return level if level in DUTY_LEVELS else None


def get_duty_level(db: Session, project_id: int) -> int | None:
    row = db.get(AppSetting, _duty_level_key(project_id))
    return normalize_duty_level(row.value if row else None)


def set_duty_level(db: Session, project_id: int, value: int | None) -> int | None:
    level = normalize_duty_level(value)
    key = _duty_level_key(project_id)
    if level is None:
        row = db.get(AppSetting, key)
        if row:
            db.delete(row)
        return None
    _upsert(db, key, str(level))
    return level


def normalize_encounter_display_name(value: str | None) -> str:
    """自定义副本显示名：去空白 / 截断；空字符串表示未设置。"""
    return (value or "").strip()[:ENCOUNTER_NAME_MAX_LENGTH]


def get_encounter_display_name(db: Session, project_id: int) -> str:
    row = db.get(AppSetting, _encounter_display_name_key(project_id))
    return normalize_encounter_display_name(row.value if row else "")


def set_encounter_display_name(db: Session, project_id: int, value: str | None) -> str:
    """设置自定义副本显示名；传 None / 空字符串时清除。与 encounter 筛选相互独立。"""
    key = _encounter_display_name_key(project_id)
    display = normalize_encounter_display_name(value)
    row = db.get(AppSetting, key)
    if not display:
        if row:
            db.delete(row)
        return ""
    _upsert(db, key, display)
    return display


def get_schedule_grace_minutes(db: Session, project_id: int) -> int:
    return _int_value(db, f"schedule_grace_minutes_{project_id}",
                      settings.schedule_grace_minutes, 0, 180)


def set_schedule_grace_minutes(db: Session, project_id: int, value: int | None) -> int:
    minutes = settings.schedule_grace_minutes if value is None else int(value)
    minutes = max(0, min(180, minutes))
    _upsert(db, f"schedule_grace_minutes_{project_id}", str(minutes))
    return minutes


def get_timeline_overlap_days(db: Session, project_id: int) -> int:
    return _int_value(db, f"timeline_overlap_days_{project_id}", 1, 0, 2_147_483_647)


def set_timeline_overlap_days(db: Session, project_id: int, value: int | None) -> int:
    days = 1 if value is None else max(0, int(value))
    _upsert(db, f"timeline_overlap_days_{project_id}", str(days))
    return days


def set_encounter(db: Session, project_id: int, encounter_id: int | None,
                  encounter_name: str | None = None) -> tuple[int | None, str]:
    """设置项目副本筛选；``encounter_id`` 为 None / 0 时清除 id 与名字。

    名字可省略（例如只按 id 清除/更新），此时保留已有名字；传空字符串则清掉名字。
    """
    try:
        value = int(encounter_id) if encounter_id is not None else 0
    except (TypeError, ValueError) as exc:
        raise ValueError("副本编号需要正整数") from exc
    id_key = _encounter_id_key(project_id)
    name_key = _encounter_name_key(project_id)
    if value <= 0:
        for key in (id_key, name_key):
            row = db.get(AppSetting, key)
            if row:
                db.delete(row)
        return None, ""
    name = normalize_encounter_name(encounter_name) if encounter_name is not None \
        else get_encounter_name(db, project_id)
    _upsert(db, id_key, str(value))
    if name:
        _upsert(db, name_key, name)
    else:
        row = db.get(AppSetting, name_key)
        if row:
            db.delete(row)
    return value, name


def normalize_preview_concurrency(value: int | str | None) -> int:
    """校验预览并发：必须是 1..6 的整数（空 / 非法值回落默认 3）。"""
    if value is None:
        return PREVIEW_CONCURRENCY_DEFAULT
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("预览并发数需要 1–6 的整数") from exc
    if number < PREVIEW_CONCURRENCY_MIN or number > PREVIEW_CONCURRENCY_MAX:
        raise ValueError("预览并发数需要 1–6 的整数")
    return number


def get_preview_concurrency(db: Session) -> int:
    """全局预览并发；未设置 / 非法 / 越界都收敛到 1..6（默认 3）。"""
    return _int_value(db, PREVIEW_CONCURRENCY_KEY, PREVIEW_CONCURRENCY_DEFAULT,
                      PREVIEW_CONCURRENCY_MIN, PREVIEW_CONCURRENCY_MAX)


def set_preview_concurrency(db: Session, value: int | str | None) -> int:
    """写入全局预览并发；返回实际写入的值。"""
    concurrency = normalize_preview_concurrency(value)
    _upsert(db, PREVIEW_CONCURRENCY_KEY, str(concurrency))
    return concurrency


# ---------------- 项目级 DPS 默认口径 ----------------
# 键：dps_metric_{project_id}；值限 ndps/rdps/adps，未设置 = 跟随全局默认（ndps）。

DPS_METRICS = ("ndps", "rdps", "adps")
DPS_METRIC_DEFAULT = "ndps"


def normalize_dps_metric(value: str | None) -> str | None:
    """校验口径；None / 空 / 非法值返回 None（= 跟随全局默认）。"""
    text = str(value or "").strip().lower()
    return text if text in DPS_METRICS else None


def get_dps_metric(db: Session, project_id: int) -> str:
    row = db.get(AppSetting, f"dps_metric_{project_id}")
    return normalize_dps_metric(row.value if row else None) or DPS_METRIC_DEFAULT


def set_dps_metric(db: Session, project_id: int, value: str | None) -> str:
    """设置项目默认口径；None / 非法值清除（回落 ndps）。返回生效值。"""
    key = f"dps_metric_{project_id}"
    metric = normalize_dps_metric(value)
    if metric is None:
        row = db.get(AppSetting, key)
        if row:
            db.delete(row)
        return DPS_METRIC_DEFAULT
    _upsert(db, key, metric)
    return metric


# ---------------- 项目级上班提醒（AstrBot 插件形态） ----------------
# 键：reminder_enabled_{project_id} / reminder_hours_before_{project_id} /
#     reminder_at_all_{project_id}；提醒只推送到绑定该项目的群（插件侧 Store）。

REMINDER_HOURS_DEFAULT = 2
REMINDER_HOURS_MIN = 1
REMINDER_HOURS_MAX = 72


def _bool_value(db: Session, key: str, default: bool) -> bool:
    row = db.get(AppSetting, key)
    if row is None or row.value is None:
        return default
    return str(row.value).strip().lower() not in ("0", "false", "no", "")


def _set_bool(db: Session, key: str, value, default: bool) -> bool:
    flag = default if value is None else bool(value)
    _upsert(db, key, "1" if flag else "0")
    return flag


def get_reminder_enabled(db: Session, project_id: int) -> bool:
    return _bool_value(db, f"reminder_enabled_{project_id}", True)


def set_reminder_enabled(db: Session, project_id: int, value) -> bool:
    return _set_bool(db, f"reminder_enabled_{project_id}", value, True)


def get_reminder_hours_before(db: Session, project_id: int) -> int:
    return _int_value(db, f"reminder_hours_before_{project_id}",
                      REMINDER_HOURS_DEFAULT, REMINDER_HOURS_MIN, REMINDER_HOURS_MAX)


def set_reminder_hours_before(db: Session, project_id: int, value) -> int:
    try:
        hours = REMINDER_HOURS_DEFAULT if value is None else int(value)
    except (TypeError, ValueError):
        hours = REMINDER_HOURS_DEFAULT
    hours = max(REMINDER_HOURS_MIN, min(REMINDER_HOURS_MAX, hours))
    _upsert(db, f"reminder_hours_before_{project_id}", str(hours))
    return hours


def get_reminder_at_all(db: Session, project_id: int) -> bool:
    return _bool_value(db, f"reminder_at_all_{project_id}", False)


def set_reminder_at_all(db: Session, project_id: int, value) -> bool:
    return _set_bool(db, f"reminder_at_all_{project_id}", value, False)
