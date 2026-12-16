"""本地技能库 / 道具库的后端只读访问。

数据包由 tools/skilldb 生成（data/skills/），施法分析引擎用它做：
- GCD 判定（action_category 2=魔法 / 3=战技 为 GCD，4=能力 为 oGCD）
- 技能名 / 威力（基准威力口径，不含暴击直击修正）/ 复唱时间
- 爆发药道具识别（items.json；FFLogs cast 里道具 guid 按国服 +34559509 /
  国际服 +1000000 / 原始 id 三种口径依次换算，见 potion_info）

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
# FFLogs 事件流里道具 cast 的 guid 偏移：
# - 国际服 = 物品 ID + 1000000（xivanalysis ITEM_ID_OFFSET）；
# - 国服 cn.fflogs.com = 物品 ID + 34559509（2026-12 实证：同 K 值下 guid 与
#   道具 id 一一对应，且饮用者职业与药剂属性完全自洽）。查询时三种口径都试。
ITEM_GUID_OFFSET = 1_000_000
CN_ITEM_GUID_OFFSET = 34_559_509

STATUS_ID_OFFSET = 1_000_000  # FFLogs 状态事件 abilityGameID = status_id + 1e6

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
def _system_table() -> dict[int, dict]:
    """通用动作补充表（data/skills/system.json）。

    收录玩家 cast 事件里可能出现、但不属于职业技能的动作：自动攻击全家
    （按 ActionCategory=1 整类收录，未来版本新增普攻行自动覆盖）、系统
    动作（冲刺等）与普攻变种。由 tools/skilldb/import_system.py 生成。
    """
    path = SKILLS_DIR / "system.json"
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
    """查技能元数据；level 为 None 时按 100→90→80→70 顺序回退。

    四档技能包都没有时回退通用动作表（自动攻击/冲刺等 system.json 行）。
    """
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
    return _system_table().get(action_id)


def skill_name(action_id: int, level: int | None = None) -> str:
    row = skill_info(action_id, level)
    if row is not None and row.get("name"):
        return str(row["name"])
    item = potion_info(action_id)
    if item is not None and item.get("name"):
        return str(item["name"])
    try:
        return f"#{int(action_id)}"
    except (TypeError, ValueError):
        return "#?"


def potion_info(action_id) -> dict | None:
    """按 cast 事件 guid 查爆发药道具条目。

    guid 口径三选一（命中即止）：国服偏移（item_id + 34559509）、
    国际服偏移（item_id + 1000000，xivanalysis 同口径）、原始 item_id
    （历史缓存 / 旧夹具）。
    """
    try:
        guid = int(action_id)
    except (TypeError, ValueError):
        return None
    items = potion_items()
    for candidate in (guid - CN_ITEM_GUID_OFFSET,
                        guid - ITEM_GUID_OFFSET,
                        guid):
        item = items.get(candidate)
        if item is not None:
            return item
    return None


def is_potion(action_id) -> bool:
    return potion_info(action_id) is not None


@lru_cache(maxsize=1)
def _unable_to_act_ids() -> frozenset[int]:
    """无法行动状态表（data/skills/unable_to_act.json，源自 xivanalysis MIT）。

    存的是原始 status_id；匹配 FFLogs 事件时自行加 STATUS_ID_OFFSET。
    """
    path = SKILLS_DIR / "unable_to_act.json"
    if not path.exists():
        return frozenset()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return frozenset()
    return frozenset(int(i) for i in (data.get("status_ids") or []))


def is_unable_to_act_status(game_id) -> bool:
    """FFLogs buffs/debuffs 事件的 abilityGameID 是否属于无法行动状态。"""
    try:
        guid = int(game_id)
    except (TypeError, ValueError):
        return False
    return (guid - STATUS_ID_OFFSET) in _unable_to_act_ids() or guid in _unable_to_act_ids()


def cast_info(action_id, level: int | None = None) -> dict | None:
    """GCD 名义时长（秒）：{cast, recast}；查不到返回 None。

    对齐 xivanalysis AlwaysBeCasting：单技能占用 = max(吟唱, 复唱)，
    硬读条（吟唱 ≥ 2.5s）另加 100ms 动画锁（调用方处理，见 analysis.gcd_analysis）。
    """
    row = skill_info(action_id, level)
    if row is None:
        return None
    try:
        cast = float(row.get("cast_time") or 0.0)
        recast = float(row.get("recast_time") or 0.0)
    except (TypeError, ValueError):
        return None
    return {"cast": cast, "recast": recast}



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
