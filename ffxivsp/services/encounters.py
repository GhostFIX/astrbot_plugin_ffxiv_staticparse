"""FFLogs 副本（encounter）识别与中文名映射。

FFLogs 的 ``fight.encounterID`` 是稳定的副本 ID，``fight.name`` 是 FFLogs 的
副本英文名（例如 ``The Epic of Alexander``）。本模块集中维护一份人工整理的
中文对照表：

- 已导入报告：取第一个非 trash 战斗的 ``encounterID`` / ``name``；同一份报告里
  出现多个副本时取出现次数最多的那个（``pick_encounter``）。
- 预览 / 批量导入 / 日志监控：只需要 ``{encounterID,name}``，用同一套逻辑判断。

新副本（FFLogs 更新后出现、表里还没有）一律回退英文名，不会因为映射缺失报错。
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Fight, Report

# 内容类型标签（与前端 TYPES 一致）：没有任何副本名时的最终回退。
CONTENT_TYPE_LABELS: dict[str, str] = {
    "savage": "零式",
    "ultimate": "绝境",
    "criterion": "异闻",
    "other": "其他",
}

# encounterID -> 中文名。只收录有把握的绝境战；零式按 FFLogs 英文名规则识别，
# 这样新零式（M13S …）不需要改代码也能显示“零式 M13S”。
ENCOUNTER_LABELS_CN: dict[int, str] = {
    1060: "绝巴哈姆特",
    1061: "绝究极神兵",
    1075: "绝亚历山大",
    1076: "绝龙诗",
    1077: "绝欧米茄",
    1079: "绝伊甸",
}

# FFLogs 英文名 -> 中文名（小写子串匹配，兼容 "The Epic of Alexander (Ultimate)"
# 这类带后缀的写法）。
NAME_ALIASES_CN: tuple[tuple[str, str], ...] = (    ("the unending coil of bahamut", "绝巴哈姆特"),
    ("the weapon's refrain", "绝究极神兵"),
    ("the epic of alexander", "绝亚历山大"),
    ("dragonsong's reprise", "绝龙诗"),
    ("the omega protocol", "绝欧米茄"),
    ("futures rewritten", "绝伊甸"),
)

# FFLogs 的零式副本名形如 "AAC Light-Heavyweight M1 (Savage)"；
# 国服习惯把三套零式连续编号为 M1S–M12S。
_SAVAGE_RE = re.compile(
    r"\baac\s+(light[\s-]?heavyweight|cruiserweight|heavyweight)\s+m\s*(\d+)\b"
    r"[^()]*\(savage\)",
    re.IGNORECASE,
)
_SAVAGE_TIER_OFFSET = {
    "light-heavyweight": 0,
    "cruiserweight": 4,
    "heavyweight": 8,
}

# 0.2.0：只支持 70/80/90/100 四档技能数据。
# 绝本 encounterID 固定；零式按英文名识别（Alexander 60 不纳入）。
_ULTIMATE_LEVELS = {
    1061: 70,   # 绝神兵（绝巴哈 1060 按需求排除）
    1075: 80,   # 绝亚历山大
    1076: 90,   # 绝龙诗
    1077: 90,   # 绝欧米茄
    1079: 100,  # 绝伊甸
}
_SAVAGE_LEVEL_BY_NAME = (
    ("omega", 70),
    ("eden", 80),
    ("pand", 90),
    ("pandaemonium", 90),
    ("aac", 100),
)


def duty_level_for_encounter(encounter_id: int | None, name: str | None,
                             content_type: str | None = None) -> int | None:
    """按副本返回技能数据等级；只返回 70/80/90/100，未知/不支持返回 None。"""
    if encounter_id is not None:
        try:
            level = _ULTIMATE_LEVELS.get(int(encounter_id))
        except (TypeError, ValueError):
            level = None
        if level in (70, 80, 90, 100):
            return level
    raw = normalize_name(name)
    if raw:
        for needle, level in _SAVAGE_LEVEL_BY_NAME:
            if needle in raw:
                return level
    return None


def normalize_name(name: str | None) -> str:
    """英文名归一化：去空白、压缩连续空白、转小写。"""
    return re.sub(r"\s+", " ", (name or "").strip()).lower()


def encounter_label_cn(encounter_id: int | None, name: str | None = None) -> str:
    """返回副本中文名；未收录时回退英文名，再没有就返回空串。

    优先用 encounterID（稳定），其次按英文名别名 / 零式规则匹配。
    """
    if encounter_id is not None:
        try:
            label = ENCOUNTER_LABELS_CN.get(int(encounter_id))
        except (TypeError, ValueError):
            label = None
        if label:
            return label

    raw = (name or "").strip()
    if not raw:
        return ""
    lowered = normalize_name(raw)
    for alias, label in NAME_ALIASES_CN:
        if alias in lowered:
            return label
    match = _SAVAGE_RE.search(raw)
    if match:
        tier = re.sub(r"[\s-]+", "-", match.group(1).lower())
        offset = _SAVAGE_TIER_OFFSET.get(tier)
        if offset is not None:
            return f"零式 M{offset + int(match.group(2))}S"
    return raw


def _fight_encounter_id(fight: dict) -> int | None:
    if not isinstance(fight, dict):
        return None
    raw = fight.get("encounterID", fight.get("encounter_id"))
    try:
        value = int(raw) if raw is not None else 0
    except (TypeError, ValueError):
        return None
    # FFLogs 把 trash / 非副本战斗记为 encounterID 0（或缺失），一律忽略。
    return value if value > 0 else None


def pick_encounter(fights: list[dict] | None) -> tuple[int | None, str | None]:
    """从一场报告的战斗列表里挑出主副本。

    - 只统计非 trash（``encounterID > 0``）的战斗；
    - 出现次数最多者胜出，次数相同时取先出现的；
    - 名字取该副本第一场战斗的 ``name``。
    """
    counts: dict[int, int] = {}
    first_index: dict[int, int] = {}
    names: dict[int, str] = {}
    for index, fight in enumerate(fights or []):
        encounter_id = _fight_encounter_id(fight)
        if encounter_id is None:
            continue
        counts[encounter_id] = counts.get(encounter_id, 0) + 1
        first_index.setdefault(encounter_id, index)
        if encounter_id not in names and isinstance(fight.get("name"), str):
            name = fight["name"].strip()
            if name:
                names[encounter_id] = name
    if not counts:
        return None, None
    best = max(counts, key=lambda eid: (counts[eid], -first_index[eid]))
    return best, names.get(best)


def encounter_ids(fights: list[dict] | None) -> set[int]:
    """一场报告里出现过的所有非 trash encounterID。"""
    result: set[int] = set()
    for fight in fights or []:
        encounter_id = _fight_encounter_id(fight)
        if encounter_id is not None:
            result.add(encounter_id)
    return result


def _label(encounter_id: int, name: str | None) -> str:
    return encounter_label_cn(encounter_id, name) or f"副本 #{encounter_id}"


def project_encounter_options(db: Session, project_id: int) -> list[dict]:
    """项目可选的副本列表，供设置页下拉框使用。

    优先取本项目已导入报告的 ``encounter_id / encounter_name``（0.1.8 导入时写入）；
    老报告还没补副本列时，回退到其战斗的 ``encounter_id / zone_name``；
    最后把项目当前偏好里已选、但还没导入任何报告的副本也带上（从上传者预览里
    选中后会立即写入偏好，此时项目里可能还没有这个副本的报告）。
    """
    from .prefs import get_encounter_id, get_encounter_name

    names: dict[int, str] = {}
    order: list[int] = []

    def remember(encounter_id, name) -> None:
        try:
            value = int(encounter_id) if encounter_id is not None else 0
        except (TypeError, ValueError):
            return
        if value <= 0:
            return
        if value not in names:
            order.append(value)
            names[value] = ""
        text = str(name or "").strip()
        if text and not names[value]:
            names[value] = text[:120]

    rows = db.execute(
        select(Report.encounter_id, Report.encounter_name)
        .where(Report.project_id == project_id, Report.encounter_id.is_not(None))
        .distinct()
    ).all()
    for encounter_id, name in rows:
        remember(encounter_id, name)

    if not names:
        # 0.1.8 之前导入的老报告没有副本列；用战斗上的副本回退。
        fight_rows = db.execute(
            select(Fight.encounter_id, Fight.zone_name)
            .where(Fight.project_id == project_id, Fight.encounter_id.is_not(None))
            .distinct()
        ).all()
        for encounter_id, name in fight_rows:
            remember(encounter_id, name)

    pref_id = get_encounter_id(db, project_id)
    if pref_id is not None:
        remember(pref_id, get_encounter_name(db, project_id))

    return [
        {"id": encounter_id, "name": names[encounter_id],
         "name_cn": _label(encounter_id, names[encounter_id])}
        for encounter_id in sorted(order)
    ]


def apply_encounter_restriction(db: Session, project_id: int,
                                encounter_id: int | None = None) -> int:
    """保存 / 清除副本限制时，库内同步显示范围（不消耗 FFLogs 点数）。

    1. 先把所有已知副本的战斗恢复可见（is_trash=0）——切换副本只是改显示
       口径，数据始终全量保留，切回来立即恢复，不需要重新导入；
    2. 有限制时再把非所选副本的战斗软删除（is_trash=1）。所有统计读数都过滤
       is_trash，因此进度 / DPS 立即只反映所选副本。

    encounter_id 为 None（清除限制）时只做第 1 步。encounter_id 为 0 / NULL
    的战斗（FFLogs trash 战斗或缺副本信息的老数据）保持原有标记不动。
    """
    rows = db.scalars(select(Fight).where(Fight.project_id == project_id)).all()
    affected = 0
    for row in rows:
        if row.encounter_id and row.is_trash != 0:
            row.is_trash = 0
            affected += 1
    if encounter_id is not None:
        for row in rows:
            if row.encounter_id and int(row.encounter_id) != int(encounter_id):
                row.is_trash = 1
                affected += 1
    return affected


def content_type_label(content_type: str | None) -> str:
    """内容类型 -> 中文标签；未知类型原样返回（可能是空串）。"""
    text = (content_type or "").strip()
    return CONTENT_TYPE_LABELS.get(text, text)


def report_encounter_names(db: Session, project_ids: Iterable[int]) -> dict[int, str]:
    """每个项目已导入报告里出现最多的**原始**副本名（与导入时 pick_encounter 同口径）。

    只用于项目卡片 / 页头的「原名」回退，不做任何中文映射。
    """
    ids = sorted({int(pid) for pid in project_ids})
    if not ids:
        return {}
    rows = db.execute(
        select(Report.project_id, Report.encounter_name,
               func.count().label("uses"), func.min(Report.start_at).label("first_at"))
        .where(Report.project_id.in_(ids), Report.encounter_name.is_not(None),
               Report.encounter_name != "")
        .group_by(Report.project_id, Report.encounter_name)
    ).all()
    best: dict[int, tuple[int, int, str]] = {}
    for project_id, name, uses, first_at in rows:
        text = str(name or "").strip()
        if not text:
            continue
        key = (-int(uses or 0), int(first_at or 0), text)
        current = best.get(int(project_id))
        if current is None or key < current:
            best[int(project_id)] = key
    return {pid: key[2] for pid, key in best.items()}


def project_encounter_fields(db: Session, project, names: dict[int, str] | None = None) -> dict:
    """项目卡片 / 页头的副本字段。

    ``encounter_name``          FFLogs 原名（优先项目副本筛选里保存的名字，其次已导入报告）
    ``encounter_display_name``  项目自定义显示名（0.2.0-beta2）
    ``encounter_display``       最终显示名：自定义 > 原名 > 内容类型标签
    """
    from .prefs import (
        get_duty_level, get_encounter_display_name, get_encounter_id, get_encounter_name,
    )

    project_id = int(project.id)
    original = get_encounter_name(db, project_id)
    if not original:
        bucket = names if names is not None else report_encounter_names(db, [project_id])
        original = bucket.get(project_id, "")
    display_name = get_encounter_display_name(db, project_id)
    display = display_name or original or content_type_label(
        getattr(project, "content_type", None))
    encounter_id = get_encounter_id(db, project_id)
    auto_level = duty_level_for_encounter(
        encounter_id, original or display, getattr(project, "content_type", None))
    custom_level = get_duty_level(db, project_id)
    return {
        "encounter_id": encounter_id,
        "encounter_name": original,
        "encounter_display_name": display_name,
        "encounter_display": display,
        "duty_level": auto_level or custom_level,
        "duty_level_auto": auto_level,
        "duty_level_custom": custom_level,
    }


def project_encounter_fields_for(db: Session, projects: Iterable) -> dict[int, dict]:
    """批量版 ``project_encounter_fields``：报告原名一次查询取回。"""
    rows = list(projects)
    names = report_encounter_names(db, [project.id for project in rows])
    return {int(project.id): project_encounter_fields(db, project, names) for project in rows}

