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
    """道具库查询（爆发药等）：FFLogs Casts 里道具 cast 的 guid 是物品 ID。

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


@router.get("/skills/{level}")
def skills_for_level(level: int) -> dict:
    if level not in LEVELS:
        raise HTTPException(status_code=422, detail="只支持 70/80/90/100")
    data = _read_json(SKILLS_DIR / str(level) / "skills.json")
    if isinstance(data, dict) and "skills" in data:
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
    return {"level": level, "skills": found}
