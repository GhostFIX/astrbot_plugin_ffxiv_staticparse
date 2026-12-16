#!/usr/bin/env python3
"""生成 ``data/skills/system.json``：战斗日志里可能出现、但不属于任何职业
技能的「通用动作」补充表，作为四档技能包（import_skills.py 产物）的覆盖层。

背景：主导入器刻意排除 PvP / NPC / 生产采集 / **通用（非职业技能）** 动作，
但玩家 cast 事件流里确实会出现这类 guid——典型如疾跑（#3 冲刺）、各版本
新增的普攻行（#50445 攻击）。查不到名字时前端只能显示 ``#<id>``，普攻
过滤（按名字匹配）也会失效，所以单独收一张小表。

收录规则（ClassJob 为 0/-1 的通用行中取战斗日志可见子集）：
- ActionCategory == 1  （自动攻击全家，未来新增普攻行自动覆盖）
- ActionCategory == 10  （系统动作：冲刺、返回、风脉仪等）
- Name ∈ {攻击, 射击}    （挂在其他类别下的普攻变种，如 50445）

排除 PvP 行。行字段对齐技能包子集（前端悬浮窗/图标渲染所需）。

用法（venv python，仓库根目录）::

    python tools/skilldb/import_system.py [--tag ver-2026.11.25.0000.0000]

源数据：thewakingsands/ffxiv-datamining-cn（国服客户端数据挖掘，jsDelivr）。
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
import os
OUT = Path(os.environ.get("FFXIVSP_SYSTEM_OUT") or ROOT / "data" / "skills" / "system.json")
REPO = "thewakingsands/ffxiv-datamining-cn"
DEFAULT_TAG = "ver-2026.11.25.0000.0000"
CSV_URL = "https://cdn.jsdelivr.net/gh/{repo}@{tag}/Action.csv"

# ActionCategory（国服 ActionCategory 表）：1=自动攻击 10=系统
AUTO_ATTACK_CATEGORY = 1
SYSTEM_CATEGORY = 10
AUTO_ATTACK_NAMES = {"攻击", "射击"}
EXCLUDE_CATEGORIES = {0, 8, 9}  # 0=无 8=任务 9=料理等，日志里不会出现

CATEGORY_TYPE = {1: "自动攻击", 2: "魔法", 3: "战技", 4: "能力", 10: "系统"}


def download(tag: str) -> str:
    url = CSV_URL.format(repo=REPO, tag=tag)
    print(f"下载 {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "ffxivsp-system-importer"})
    with urllib.request.urlopen(req, timeout=300) as resp:  # noqa: S310
        return resp.read().decode("utf-8-sig")


def icon_path(icon_id: int) -> str:
    if not icon_id:
        return ""
    return f"ui/icon/{icon_id // 1000:06d}/{icon_id:06d}.tex"


def parse(text: str) -> list[dict]:
    rows = list(csv.reader(io.StringIO(text)))
    if len(rows) < 5:
        raise SystemExit("CSV 行数异常，下载可能不完整")
    out: dict[int, dict] = {}
    for r in rows[4:]:
        if len(r) < 67 or not r[0].isdigit():
            continue
        name = (r[1] or "").strip()
        try:
            icon = int(r[3] or 0)
            category = int(r[4] or 0)
            class_job = int(r[11] or 0)
            is_pvp = r[56] not in ("", "0", "False")
        except ValueError:
            continue
        if not name or not icon:
            continue
        if class_job > 0:            # 职业技能由四档技能包负责
            continue
        if is_pvp or category in EXCLUDE_CATEGORIES:
            continue
        if not (category == AUTO_ATTACK_CATEGORY
                or category == SYSTEM_CATEGORY
                or name in AUTO_ATTACK_NAMES):
            continue
        action_id = int(r[0])
        out[action_id] = {
            "action_id": action_id,
            "name": name,
            "icon_id": icon,
            "icon_path": icon_path(icon),
            "icon_file": f"icons/{icon}.png",
            "action_category": category,
            "action_type": CATEGORY_TYPE.get(category, "系统"),
            "type": CATEGORY_TYPE.get(category, "系统"),
            "class_job": "",
            "class_job_name": "通用",
            "is_pvp": False,
            "is_role_action": False,
            "is_base_class": False,
            "is_limited_job": False,
            "learned_level": 1,
            "system": True,
        }
    return [out[k] for k in sorted(out)]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default=DEFAULT_TAG, help="数据挖掘仓库 tag")
    ap.add_argument("--csv", type=Path, default=None,
                    help="本地 Action.csv 路径（跳过下载，调试用）")
    args = ap.parse_args()

    if args.csv:
        text = args.csv.read_text(encoding="utf-8-sig")
    else:
        text = download(args.tag)
    skills = parse(text)
    payload = {
        "schema_version": 1,
        "source": f"github:{REPO}@{args.tag}",
        "count": len(skills),
        "skills": skills,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    auto = sum(1 for s in skills if s["action_category"] == AUTO_ATTACK_CATEGORY)
    print(f"写入 {OUT}：共 {len(skills)} 行（自动攻击 {auto} / 系统及普攻变种 "
          f"{len(skills) - auto}）")
    for probe in (3, 50445):
        hit = next((s for s in skills if s["action_id"] == probe), None)
        if hit is None:
            print(f"  !! 自检失败：{probe} 未收录", file=sys.stderr)
            raise SystemExit(1)
        print(f"  自检 {probe} -> {hit['name']}（icon {hit['icon_id']}）")


if __name__ == "__main__":
    main()
