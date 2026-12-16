#!/usr/bin/env python3
"""生成本地道具库（爆发药等战斗消耗品），供 DPS 页施法列表展示道具行。

FFLogs 的 Casts 表中，使用道具产生的 cast 以 **物品 ID** 作为 guid，
名字为物品名（国服客户端语言）。本地技能库 skills.json 只收玩家技能，
因此爆发药需要单独从 Item.csv 提取。

数据源与 import_skills.py 相同：FFCafe ffxiv-datamining-cn（国服解包），
经 jsDelivr CDN 下载（国内直连友好）。道具 ID 跨版本稳定，只需用
最新 pinned tag 生成一份 ``data/skills/items.json``（不按等级分档）。

用法::

    python tools/skilldb/import_items.py                  # 下载并生成
    python tools/skilldb/import_items.py --cache Item.csv # 用本地缓存 CSV
    python tools/skilldb/import_items.py --fetch-icons  # 顺带下载道具图标

筛选口径：``ItemAction`` 非空（游戏内可用）且名字匹配属性药剂命名
（刚力/巧力/耐力/智力/意力 之 药/妙药/秘药/灵药/幻药/宝药/仙药/龙药，
可带 ``N级`` 前缀）。与 services/dps.py 的 _CONSUMABLE_RE 保持同口径。
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT = ROOT / "data" / "skills" / "items.json"
DEFAULT_CACHE = Path(__file__).resolve().parent / "cache"
DEFAULT_TAG = "patch-7.35"
SOURCE_CDN = "https://cdn.jsdelivr.net/gh/thewakingsands/ffxiv-datamining-cn"
SOURCE_REPO = "https://github.com/thewakingsands/ffxiv-datamining-cn"

# 属性药剂命名（与 ffxivsp/services/dps.py 的 _CONSUMABLE_RE 同口径）。
STAT_MEDICINE_RE = re.compile(
    r"^(?:[1-9]级)?(?:刚力|巧力|耐力|智力|意力)"
    r"之(?:药|妙药|秘药|灵药|幻药|宝药|仙药|龙药|强化仙药|药汤)$"
)

SCHEMA_VERSION = 1


def download_csv(tag: str, destination: Path) -> None:
    url = f"{SOURCE_CDN}@{tag}/Item.csv"
    print(f"downloading {url}")
    request = urllib.request.Request(url, headers={"User-Agent": "ffxiv-staticparse-skilldb"})
    with urllib.request.urlopen(request, timeout=300) as response:
        payload = response.read()
    if len(payload) < 1_000_000:
        raise RuntimeError(f"downloaded file looks too small: {len(payload)} bytes")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(payload)
    print(f"cached {destination} ({len(payload)} bytes)")


def icon_url(icon_id: int) -> str:
    folder = (int(icon_id) // 1000) * 1000
    return f"https://xivapi.com/i/{folder:06d}/{int(icon_id):06d}.png"


def load_items(csv_path: Path) -> list[dict]:
    rows = list(csv.reader(io.StringIO(csv_path.read_text(encoding="utf-8-sig"))))
    if len(rows) < 4:
        raise RuntimeError("Item.csv too short")
    columns = {name: index for index, name in enumerate(rows[1])}
    for field in ("#", "Name", "Icon", "ItemAction"):
        if field not in columns:
            raise RuntimeError(f"Item.csv missing column: {field}")

    items = []
    for row in rows[3:]:
        if len(row) <= columns["Name"]:
            continue
        name = row[columns["Name"]].strip()
        if not name or not STAT_MEDICINE_RE.match(name):
            continue
        if not row[columns["ItemAction"]].strip() or row[columns["ItemAction"]] == "0":
            continue  # 任务道具 / 不可使用
        try:
            item_id = int(row[columns["#"]])
            icon_id = int(row[columns["Icon"]] or 0)
        except ValueError:
            continue
        items.append({"item_id": item_id, "name": name, "icon_id": icon_id,
                      "kind": "爆发药"})
    items.sort(key=lambda item: item["item_id"])
    return items


def fetch_icons(items: list[dict], icons_dir: Path) -> int:
    icons_dir.mkdir(parents=True, exist_ok=True)
    fetched = 0
    for item in items:
        icon_id = int(item.get("icon_id") or 0)
        if icon_id <= 0:
            continue
        target = icons_dir / f"{icon_id}.png"
        if target.exists():
            continue
        request = urllib.request.Request(
            icon_url(icon_id), headers={"User-Agent": "ffxiv-staticparse-skilldb"})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                payload = response.read()
        except Exception as exc:  # noqa: BLE001
            print(f"warning: icon {icon_id} failed: {exc}", file=sys.stderr)
            continue
        if not payload.startswith(b"\x89PNG"):
            print(f"warning: icon {icon_id} not a PNG", file=sys.stderr)
            continue
        target.write_bytes(payload)
        fetched += 1
    return fetched


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tag", default=DEFAULT_TAG, help="datamining tag（默认 patch-7.35）")
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE,
                        help="Item.csv 缓存目录（默认 tools/skilldb/cache）")
    parser.add_argument("--cache", type=Path, default=None,
                        help="直接使用本地 Item.csv，跳过下载")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT,
                        help=f"输出路径（默认 {DEFAULT_OUT.relative_to(ROOT)}）")
    parser.add_argument("--fetch-icons", action="store_true",
                        help="顺带把道具图标下载到 data/skills/icons/")
    args = parser.parse_args()

    if args.cache:
        csv_path = args.cache
        if not csv_path.exists():
            raise SystemExit(f"cache file not found: {csv_path}")
        tag = args.tag
    else:
        csv_path = args.cache_dir / f"Item-{args.tag}.csv"
        if not csv_path.exists():
            download_csv(args.tag, csv_path)
        tag = args.tag

    items = load_items(csv_path)
    if not items:
        raise SystemExit("no consumable items matched; check the CSV and regex")

    payload = {
        "schema_version": SCHEMA_VERSION,
        "dataset_version": datetime.now(timezone.utc).strftime("%Y.%m.%d"),
        "game_version": tag.replace("patch-", ""),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source_repository": SOURCE_REPO,
        "source_tag": tag,
        "count": len(items),
        "items": items,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                        encoding="utf-8")
    print(f"wrote {args.out} ({len(items)} items)")
    for item in items:
        print(f"  {item['item_id']:>6} {item['name']} icon={item['icon_id']}")

    if args.fetch_icons:
        fetched = fetch_icons(items, ROOT / "data" / "skills" / "icons")
        print(f"icons fetched: {fetched}")


if __name__ == "__main__":
    main()
