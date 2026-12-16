#!/usr/bin/env python3
"""Optionally cache action icons for the local skill database.

The main importer only stores ``icon_id``/``icon_path`` and never downloads
images.  This helper is deliberately conservative: by default it prints what
it would do and only downloads a small sample.  Use ``--all`` when you really
want the complete icon cache.

Examples::

    python tools/skilldb/fetch_icons.py --dry-run
    python tools/skilldb/fetch_icons.py --limit 30
    python tools/skilldb/fetch_icons.py --level 80 --ids 3164,3165
    python tools/skilldb/fetch_icons.py --all

Icons are written as ``backend/data/skills/icons/{icon_id}.png``.  The PNG
CDN is XIVAPI's public icon mirror; the database itself does not depend on it.
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA = ROOT / "backend" / "data" / "skills"
DEFAULT_LEVELS = (70, 80, 90, 100)


def parse_levels(raw: str) -> list[int]:
    levels = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            level = int(part)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"invalid level: {part}") from exc
        if level not in DEFAULT_LEVELS:
            raise argparse.ArgumentTypeError(f"unsupported level: {level}")
        levels.append(level)
    return sorted(set(levels)) or list(DEFAULT_LEVELS)


def collect_icons(data_dir: Path, levels: list[int]) -> dict[int, str]:
    icons: dict[int, str] = {}
    for level in levels:
        path = data_dir / str(level) / "skills.json"
        if not path.exists():
            print(f"warning: missing {path}", flush=True)
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        for skill in payload.get("skills") or []:
            icon_id = int(skill.get("icon_id") or 0)
            path_value = str(skill.get("icon_path") or "")
            if icon_id > 0 and path_value:
                icons.setdefault(icon_id, path_value)
    return icons


def icon_url(icon_id: int) -> str:
    folder = (icon_id // 1000) * 1000
    return f"https://xivapi.com/i/{folder:06d}/{icon_id:06d}.png"


def download_one(icon_id: int, destination: Path, overwrite: bool) -> bool:
    if destination.exists() and not overwrite:
        return False
    url = icon_url(icon_id)
    for attempt in range(1, 5):
        try:
            request = urllib.request.Request(
                url, headers={"User-Agent": "FFXIVStaticParse-skilldb/1.0"}
            )
            with urllib.request.urlopen(request, timeout=30) as response:
                content_type = response.headers.get("Content-Type", "")
                data = response.read()
            if "image" not in content_type or len(data) < 100:
                raise ValueError(f"unexpected response: {content_type}, {len(data)} bytes")
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
            return True
        except Exception as exc:  # noqa: BLE001
            if attempt == 4:
                print(f"  FAILED {icon_id}: {exc}", flush=True)
                return False
            time.sleep(0.5 * attempt)
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--level", default="70,80,90,100", help="comma-separated level caps")
    parser.add_argument("--ids", default="", help="explicit comma-separated icon ids")
    parser.add_argument("--limit", type=int, default=20, help="max icons to download (default 20)")
    parser.add_argument("--all", action="store_true", help="download every icon (overrides --limit)")
    parser.add_argument("--dry-run", action="store_true", help="only print the plan")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--sleep", type=float, default=0.05, help="delay between downloads")
    args = parser.parse_args(argv)

    levels = parse_levels(args.level)
    icons = collect_icons(args.data_dir, levels)
    if args.ids.strip():
        wanted = {int(part) for part in args.ids.split(",") if part.strip().isdigit()}
        icons = {key: value for key, value in icons.items() if key in wanted}
    ids = sorted(icons)
    limit = 0 if args.all else max(0, args.limit)
    selected = ids if limit == 0 else ids[:limit]
    destination_dir = args.data_dir / "icons"

    print(f"levels: {levels}")
    print(f"unique icon ids: {len(ids)}")
    print(f"selected: {len(selected)} (limit={limit or 'all'})")
    print(f"destination: {destination_dir}")
    for icon_id in selected[:10]:
        print(f"  {icon_id}: {icon_url(icon_id)}")
    if len(selected) > 10:
        print(f"  ... {len(selected) - 10} more")
    if args.dry_run:
        print("dry-run: no files written")
        return 0

    downloaded = skipped = failed = 0
    for index, icon_id in enumerate(selected, start=1):
        destination = destination_dir / f"{icon_id}.png"
        if destination.exists() and not args.overwrite:
            skipped += 1
            continue
        if download_one(icon_id, destination, args.overwrite):
            downloaded += 1
        else:
            failed += 1
        if index % 25 == 0:
            print(f"  progress: {index}/{len(selected)}", flush=True)
        if args.sleep:
            time.sleep(max(0.0, args.sleep))
    print(f"downloaded={downloaded} skipped={skipped} failed={failed}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
