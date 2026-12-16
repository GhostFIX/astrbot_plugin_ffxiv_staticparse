"""Boss 补充 downtime 表（data/bosses/<encounter_id>.json）。

targetabilityupdate 覆盖不到的转场/机制窗（如强制位移）由本表人工补充，
随技能库更新从 xivanalysis ``src/parser/bosses/*`` 同步（MIT 署名见 README）。

文件格式（fight 相对毫秒，闭区间）::

    {
      "name": "P1 转场（示例）",
      "extra_downtime": [[123000, 145000]],
      "source": "xivanalysis src/parser/bosses/<boss> (MIT)"
    }

无表的 encounter 返回空列表；时间窗由 gcd_analysis 统一裁剪到阶段窗口。
"""

from __future__ import annotations

import json
import threading
from functools import lru_cache
from pathlib import Path

from .skilldb import SKILL_PACK_CANDIDATES

_lock = threading.Lock()


def _bosses_dir() -> Path | None:
    for candidate in SKILL_PACK_CANDIDATES:
        path = candidate.parent / "bosses"
        if path.is_dir():
            return path
    return None


@lru_cache(maxsize=None)
def extra_downtime(encounter_id: int) -> list[list[int]]:
    """某 encounter 的人工补充 downtime 窗 [[start_ms, end_ms], ...]。"""
    base = _bosses_dir()
    if base is None:
        return []
    path = base / f"{int(encounter_id)}.json"
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return []
    out: list[list[int]] = []
    for item in data.get("extra_downtime") or []:
        try:
            s, e = int(item[0]), int(item[1])
        except (TypeError, ValueError, IndexError):
            continue
        if e > s:
            out.append([s, e])
    return out
