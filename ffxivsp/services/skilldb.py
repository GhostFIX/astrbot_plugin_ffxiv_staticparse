"""本地技能库 / 道具库的后端只读访问。

数据包由 tools/skilldb 生成（data/skills/），施法分析引擎用它做：
- GCD 判定（action_category 2=魔法 / 3=战技 为 GCD，4=能力 为 oGCD）
- 技能名 / 威力（基准威力口径，不含暴击直击修正）/ 复唱时间
- 爆发药道具识别（items.json，FFLogs cast 的 guid = 物品 ID）

按副本等级选对应档位（70/80/90/100）；查不到的 id 不伪造，返回 None，
由调用方回退（名字 ``#<id>``，不参与 GCD 统计）。
"""

from __future__ import annotations

import json
import threading
from functools import lru_cache
from pathlib import Path

SKILL_PACK_CANDIDATES = [
    # 实例 data_dir 优先（用户可投放更新包），其次随仓库发布的 data/skills。
    Path(__file__).resolve().parents[2] / "data" / "skills",
]


def _skills_dir() -> Path:
    try:
        from ..core.config import settings
        SKILL_PACK_CANDIDATES.insert(0, settings.data_dir / "skills")
    except Exception:  # noqa: BLE001
        pass
    for candidate in SKILL_PACK_CANDIDATES:
        if (candidate / "100" / "skills.json").exists():
            return candidate
    return SKILL_PACK_CANDIDATES[-1]


SKILLS_DIR = _skills_dir()
LEVELS = (70, 80, 90, 100)
GCD_CATEGORIES = {2, 3}  # 2=魔法 3=战技
OGCD_CATEGORY = 4  # 能力

_lock = threading.Lock()


@lru_cache(maxsize=None)
def _skills_pack(level: int) -> dict[int, dict]:
    path = SKILLS_DIR / str(level) / "skills.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    rows = data.get("skills") if isinstance(data, dict) else data
    out: dict[int, dict] = {}
    for row in rows or []:
        try:
            out[int(row.get("action_id"))] = row
        except (TypeError, ValueError):
            continue
    return out


@lru_cache(maxsize=1)
def potion_items() -> dict[int, dict]:
    """爆发药道具表：item_id -> {name, icon_id, kind}。未生成时返回空表。"""
    path = SKILLS_DIR / "items.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    rows = data.get("items") if isinstance(data, dict) else data
    out: dict[int, dict] = {}
    for row in rows or []:
        try:
            out[int(row.get("item_id"))] = row
        except (TypeError, ValueError):
            continue
    return out


def pick_level(duty_level: int | None) -> int:
    """副本等级 → 技能包档位；未知按 100 处理。"""
    try:
        level = int(duty_level or 0)
    except (TypeError, ValueError):
        level = 0
    for candidate in sorted(LEVELS, reverse=True):
        if level >= candidate:
            return candidate
    return max(LEVELS)


def skill_info(action_id: int, level: int | None = None) -> dict | None:
    """查技能元数据；level 为 None 时按 100→90→80→70 顺序回退。"""
    try:
        action_id = int(action_id)
    except (TypeError, ValueError):
        return None
    order = (level,) if level in LEVELS else ()
    order += tuple(sorted(LEVELS, reverse=True))
    for pack_level in dict.fromkeys(order):
        row = _skills_pack(pack_level).get(action_id)
        if row is not None:
            return row
    return None


def skill_name(action_id: int, level: int | None = None) -> str:
    row = skill_info(action_id, level)
    if row is not None and row.get("name"):
        return str(row["name"])
    item = potion_items().get(int(action_id))
    if item is not None and item.get("name"):
        return str(item["name"])
    try:
        return f"#{int(action_id)}"
    except (TypeError, ValueError):
        return "#?"


def is_potion(action_id) -> bool:
    try:
        return int(action_id) in potion_items()
    except (TypeError, ValueError):
        return False


def gcd_category(action_id, level: int | None = None) -> str | None:
    """"gcd" / "ogcd" / None（未知 id，不进 GCD 统计）。"""
    row = skill_info(action_id, level)
    if row is None:
        # 爆发药等道具不是 GCD 技能，按 oGCD 处理（只影响药窗轴下排）。
        return "ogcd" if is_potion(action_id) else None
    try:
        category = int(row.get("action_category") or 0)
    except (TypeError, ValueError):
        return None
    if category in GCD_CATEGORIES:
        return "gcd"
    return "ogcd"


def base_potency(action_id, level: int | None = None) -> int:
    """基准威力（不含暴击/直击/连击/团辅修正；无威力技能为 0）。"""
    row = skill_info(action_id, level)
    if row is None:
        return 0
    try:
        return int(row.get("potency_value") or 0)
    except (TypeError, ValueError):
        return 0


def find_by_name(name: str, job: str | None = None) -> list[dict]:
    """按中文名查技能（命令侧模糊解析用）。job 给了就按职业优先排序。"""
    name = str(name or "").strip()
    if not name:
        return []
    hits: list[dict] = []
    seen: set[int] = set()
    for level in sorted(LEVELS, reverse=True):
        for row in _skills_pack(level).values():
            if str(row.get("name") or "") != name:
                continue
            try:
                action_id = int(row.get("action_id"))
            except (TypeError, ValueError):
                continue
            if action_id in seen:
                continue
            seen.add(action_id)
            item = dict(row)
            item["level_cap"] = level
            hits.append(item)
    if job:
        job = str(job).upper()
        hits.sort(key=lambda r: (0 if str(r.get("class_job") or "").upper() == job
                                 or job in [str(j).upper() for j in (r.get("job_family") or [])]
                                 else 1, -int(r.get("level_cap") or 0)))
    return hits
