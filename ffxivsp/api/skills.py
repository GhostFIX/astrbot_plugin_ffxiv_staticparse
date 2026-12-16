"""0.2.0：本地技能库只读接口（数据包由 tools/skilldb 生成）。"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query

router = APIRouter(tags=["skills"])

SKILLS_DIR = Path(__file__).resolve().parents[2] / "data" / "skills"
LEVELS = (70, 80, 90, 100)


def _read_json(path: Path):
    if not path.exists():
        raise HTTPException(status_code=404, detail="技能数据尚未生成")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail="技能数据损坏") from exc


@router.get("/skills/manifest")
def skills_manifest() -> dict:
    return _read_json(SKILLS_DIR / "manifest.json")


# 注意：本路由必须声明在 /skills/{level} 之前，否则 "items" 会被
# {level}: int 先匹配并返回 422。
@router.get("/skills/items/lookup")
def item_lookup(ids: str = Query("")) -> dict:
    """道具库查询（爆发药等）：按原始物品 ID 查询。

    注意 FFLogs cast 事件里道具 guid = 物品 ID + 1000000（xivanalysis 同口径），
    查询入参已是归一化后的原始 item_id（调用方负责偏移）。
    数据由 tools/skilldb/import_items.py 生成；未生成时返回 404，
    前端按无道具数据降级（施法列表不显示道具行）。
    """
    data = _read_json(SKILLS_DIR / "items.json")
    rows = data.get("items") if isinstance(data, dict) else data
    wanted = {int(item) for item in ids.split(",") if item.strip().isdigit()}
    if not wanted:
        return {"items": []}
    found = [row for row in (rows or []) if int(row.get("item_id") or 0) in wanted]
    return {"items": found}


def _system_skills() -> list[dict]:
    """通用动作补充表（system.json）：自动攻击全家 / 冲刺等系统动作。"""
    path = SKILLS_DIR / "system.json"
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return []
    rows = data.get("skills") if isinstance(data, dict) else data
    return rows if isinstance(rows, list) else []


@router.get("/skills/{level}")
def skills_for_level(level: int) -> dict:
    if level not in LEVELS:
        raise HTTPException(status_code=422, detail="只支持 70/80/90/100")
    data = _read_json(SKILLS_DIR / str(level) / "skills.json")
    if isinstance(data, dict) and "skills" in data:
        data = dict(data)
        # 追加通用动作表，让前端 skillMap 能解析普攻变种 / 冲刺等 id。
        data["skills"] = data.get("skills", []) + _system_skills()
        data["count"] = len(data["skills"])
        return data
    return {"level": level, "skills": data if isinstance(data, list) else []}


@router.get("/skills/{level}/lookup")
def skill_lookup(level: int, ids: str = Query("")) -> dict:
    if level not in LEVELS:
        raise HTTPException(status_code=422, detail="只支持 70/80/90/100")
    data = _read_json(SKILLS_DIR / str(level) / "skills.json")
    rows = data.get("skills") if isinstance(data, dict) else data
    wanted = {int(item) for item in ids.split(",") if item.strip().isdigit()}
    if not wanted:
        return {"level": level, "skills": []}
    found = [row for row in (rows or []) if int(row.get("action_id") or 0) in wanted]
    # 四档包未命中时再查通用动作表。
    if len(found) < len(wanted):
        hit = {int(row.get("action_id") or 0) for row in found}
        found += [row for row in _system_skills()
                  if int(row.get("action_id") or 0) in wanted
                  and int(row.get("action_id") or 0) not in hit]
    return {"level": level, "skills": found}
