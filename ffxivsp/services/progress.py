"""FFLogs 进度口径。

FFLogs 的 ``bossPercentage`` / ``fightPercentage`` 都是“剩余 HP 百分比”，
数值越小代表打得越远：

* ``boss_pct``   = 当前阶段 boss 剩余 HP%（只在同一阶段内可比）
* ``fight_pct``  = 整场战斗剩余 HP%（跨阶段可比）

所以：

* 总进度 %       = 100 - fight_pct（fight_pct 缺失时保持 None，不能拿 boss_pct 顶替）
* 本阶段进度 %   = 100 - boss_pct（只适合在同一阶段内比较）

击杀（kill）没有剩余 HP 的概念，统一按 100% 处理。所有函数只做纯计算，
不查数据库，方便 API / 统计 / 前端复用。
"""

from __future__ import annotations

from collections.abc import Iterable
from math import isfinite
from typing import Any


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) else None


def _clamp(value: float) -> float:
    return round(max(0.0, min(100.0, value)), 2)


def total_progress(fight: Any) -> float | None:
    """整场总进度 % = 100 - fightPercentage；缺失时返回 None（不退回 boss_pct）。"""
    if getattr(fight, "is_kill", 0):
        return 100.0
    fight_pct = _finite(getattr(fight, "fight_pct", None))
    if fight_pct is None:
        return None
    return _clamp(100.0 - fight_pct)


def best_progress(fights: Iterable[Any]) -> dict[str, Any]:
    """汇总“最佳总进度 / 最远阶段 / 该阶段 boss 剩余”。

    - 最佳总进度取所有能算出总进度的战斗中的最大值（击杀=100）；
    - 最远阶段取所有战斗 ``last_phase`` 的最大值；
    - boss 剩余取“到达最远阶段”的战斗里最小的 boss_pct（最接近击杀的那把）；
      若这些战斗都没有 boss_pct，则为 None。
    """
    rows = list(fights or [])
    best_fight = None
    best_total: float | None = None
    for fight in rows:
        value = total_progress(fight)
        if value is None:
            continue
        if best_total is None or value > best_total or (
            value == best_total and (getattr(fight, "start_at", 0) or 0) > (getattr(best_fight, "start_at", 0) or 0)
        ):
            best_total = value
            best_fight = fight

    furthest_phase: int | None = None
    for fight in rows:
        phase = getattr(fight, "last_phase", None)
        try:
            phase_value = int(phase) if phase is not None else None
        except (TypeError, ValueError):
            phase_value = None
        if phase_value is not None and (furthest_phase is None or phase_value > furthest_phase):
            furthest_phase = phase_value

    boss_remaining: float | None = None
    if furthest_phase is not None:
        pool = [
            _finite(getattr(fight, "boss_pct", None))
            for fight in rows
            if _phase_of(fight) == furthest_phase
        ]
        pool = [value for value in pool if value is not None]
        if pool:
            boss_remaining = round(min(pool), 2)

    return {
        "best_total_progress": best_total,
        "best_fight_at": getattr(best_fight, "start_at", None) if best_fight is not None else None,
        "furthest_phase": furthest_phase,
        "boss_remaining": boss_remaining,
    }


def _phase_of(fight: Any) -> int | None:
    value = getattr(fight, "last_phase", None)
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None
