"""固定队 8 格位置：MT/ST（坦克）、H1/H2（治疗）、D1–D4（输出）。

0.2.0 起位置是**每个人必有**的属性（不再是可选标注）：
写入口按职责自动补空位，找不到空位时允许重复（首发 + 替补同位置）。
卡片 / 时间线各自决定重复位置怎么展示：
卡片取最早入队者，时间线把同时段的人并到同一条泳道（2 人拆细道，3+ 列名单）。
"""

from __future__ import annotations

from collections.abc import Iterable

from .jobs import canonical_job

POSITION_ORDER: tuple[str, ...] = ("MT", "ST", "H1", "H2", "D1", "D2", "D3", "D4")
POSITION_SET = frozenset(POSITION_ORDER)

ROLE_POSITIONS: dict[str, tuple[str, ...]] = {
    "tank": ("MT", "ST"),
    "healer": ("H1", "H2"),
    "dps": ("D1", "D2", "D3", "D4"),
}

POSITION_ROLE: dict[str, str] = {
    **{position: "tank" for position in ROLE_POSITIONS["tank"]},
    **{position: "healer" for position in ROLE_POSITIONS["healer"]},
    **{position: "dps" for position in ROLE_POSITIONS["dps"]},
}

ROLE_ORDER: dict[str, int] = {"tank": 0, "healer": 1, "dps": 2, "unknown": 3}

# 0.2.0-beta4-B2-A 修正：职业 -> 默认站位。
#
# 只用于**新建身份 / 历史职业补身份**时的缺省值，绝不参与合法性校验：
# 手动把学者放到 H1、把骑士放到 MT 都是允许的（导入 / 编辑时以显式 position 为准）。
# 近战统一 D1（不区分 D1/D2，保持确定性；需要 D2 时手动指定）。
JOB_DEFAULT_POSITION: dict[str, str] = {
    "Paladin": "ST",
    "Gunbreaker": "ST",
    "Warrior": "MT",
    "Dark Knight": "MT",
    "White Mage": "H1",
    "Astrologian": "H1",
    "Scholar": "H2",
    "Sage": "H2",
    "Dancer": "D3",
    "Machinist": "D3",
    "Bard": "D3",
    "Black Mage": "D4",
    "Pictomancer": "D4",
    "Red Mage": "D4",
    "Summoner": "D4",
    "Monk": "D1",
    "Dragoon": "D1",
    "Ninja": "D1",
    "Samurai": "D1",
    "Reaper": "D1",
    "Viper": "D1",
}


def default_position_for_job(job: str | None) -> str | None:
    """职业的默认站位；未知 / 空职业返回 None（调用方回退 :func:`auto_position`）。

    映射口径（与需求一致）：

    * 坦克：PLD/GNB → ST，WAR/DRK → MT
    * 治疗：WHM/AST → H1，SCH/SGE → H2
    * 远程：DNC/MCH/BRD → D3，BLM/PCT/RDM/SMN → D4
    * 近战：MNK/DRG/NIN/SAM/RPR/VPR → D1（统一 D1，确定性优先）

    传入缩写 / 国服译名 / ``DarkKnight`` 这类旧写法时先经 ``canonical_job`` 归一化。
    """
    canonical = canonical_job(job)
    if not canonical:
        return None
    return JOB_DEFAULT_POSITION.get(canonical)


def normalize_position(value: str | None) -> str | None:
    """规范化位置：空白 -> None；大小写不敏感；非法值抛 ValueError。"""
    text = (value or "").strip().upper()
    if not text:
        return None
    if text not in POSITION_SET:
        raise ValueError(f"位置非法: {value}")
    return text


def position_sort_key(position: str | None) -> tuple[int, str]:
    """按 MT/ST/H1/H2/D1–D4 排序；未分配排最后。"""
    if position in POSITION_SET:
        return POSITION_ORDER.index(position), position
    return len(POSITION_ORDER), ""


def slots_for_role(role: str | None) -> tuple[str, ...]:
    return ROLE_POSITIONS.get((role or "").strip().lower(), ())


def auto_position(role: str | None, used: Iterable[str | None] = ()) -> str:
    """0.2.0 位置自动补全：优先空位，没有空位就允许重复并选最空的一格。

    * 坦克 → MT/ST，治疗 → H1/H2，输出 → D1–D4；
    * 所有格都有人时选占用最少的那格（同占用按 MT→D4 顺序），保证结果稳定；
    * 职责未知时按 D4 之外的顺序兜底：先找全空位，再选占用最少的格。
    """
    counts: dict[str, int] = {position: 0 for position in POSITION_ORDER}
    for value in used:
        if value in counts:
            counts[value] += 1

    slots = slots_for_role(role) or POSITION_ORDER
    for position in slots:
        if counts[position] == 0:
            return position
    return min(slots, key=lambda position: (counts[position], POSITION_ORDER.index(position)))


def cover_positions(positions: Iterable[str | None]) -> set[str]:
    """把「当前在场的人的站位」折成已覆盖位置集合（非法值忽略）。"""
    return {value for value in positions if value in POSITION_SET}


def missing_positions(covered: Iterable[str | None]) -> list[str]:
    """按 MT→D4 顺序返回没被覆盖的位置。"""
    hit = cover_positions(covered)
    return [position for position in POSITION_ORDER if position not in hit]
