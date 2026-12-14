"""0.2.0 名册时间线：8 条固定位置行，x = Day1 → 今天。

0.2.0-beta4-B2-A：时间线按**身份**（``roster_identity``）而不是角色组织：

* 同一角色的多个身份是**独立成员 / 独立块**，各自有自己的位置与在队区间；
* 每个人（身份）仍有固定颜色（按身份 id 顺序，同角色多身份颜色不同）；
* 视觉一日重叠裁切：同一位置下，A 的最后在队日 == B 的入队日时，把 A 的
  **显示** ``end`` 收到前一天（避免两根线在交界日重叠）；``start_on`` /
  ``end_on``（以及 ``actual_*`` 别名）保留未裁切的原始日期，供前端 tooltip；
* 裁切只发生在响应里，**不修改** ``roster_tenure`` / 身份数据；>=2 天重叠不裁切。

每个位置一行；行内按「同时在队人数」决定泳道数（需求 §4）：

* 最多 1 人同位置同时在队 → 1 条泳道；
* 最多 2 人同时在队 → 拆成 2 条细泳道；
* 3 人及以上同时在队 → 聚成 1 个块，块里列出全部名字 + 「+N」。

块的左右端点是身份某段在队区间与 [Day1, 今天] 的交集；同一个人可以有多段
（离队后再次入队）。
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.timeutil import date_str, local_date, parse_date
from ..models import Character, RosterAssignment, now_ms
from .members import canonical_member_job, exclusive_end, member_position
from .positions import POSITION_ORDER
from .tenure import identity_spans, span_blocks

# 16 色循环；同一个成员（身份）在项目内固定取同一个色号。
PALETTE: tuple[str, ...] = (
    "#e8734a", "#4a9de8", "#5cb87a", "#c9a227", "#a06ee1", "#e05c8a",
    "#3fb8b0", "#d1693b", "#7d8ee0", "#8fbf4a", "#cf5ea8", "#4fb0d9",
    "#e0a33f", "#6f7fd6", "#b5563f", "#5aa9a0",
)


def _day_span(day_one: str, today: str) -> int:
    return (parse_date(today) - parse_date(day_one)).days


def _clip(block: dict, lo: str, hi: str) -> dict | None:
    start = max(block["start"], lo)
    end = min(block["end"], hi)
    if start > end:
        return None
    clipped = dict(block)
    clipped["start"] = start
    clipped["end"] = end
    return clipped


def _contiguous_days(blocks: Iterable[dict], lo: str, hi: str) -> list[str]:
    days: set[str] = set()
    for block in blocks:
        cursor = parse_date(max(block["start"], lo))
        last = parse_date(min(block["end"], hi))
        while cursor <= last:
            days.add(date_str(cursor))
            cursor += timedelta(days=1)
    return sorted(days)


def _daily_counts(blocks_by_member: dict[int, list[dict]], lo: str, hi: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for blocks in blocks_by_member.values():
        for day in _contiguous_days(blocks, lo, hi):
            counts[day] = counts.get(day, 0) + 1
    return counts


def _dense_ranges(days: Iterable[str], minimum: int) -> list[tuple[str, str]]:
    """把「人数 >= minimum」的连续日期折成区间。"""
    del minimum
    ordered = sorted(days)
    ranges: list[tuple[str, str]] = []
    start: str | None = None
    previous: str | None = None
    for day in ordered:
        if start is None:
            start = previous = day
            continue
        if parse_date(day).toordinal() - parse_date(previous).toordinal() == 1:
            previous = day
            continue
        ranges.append((start, previous))
        start = previous = day
    if start is not None and previous is not None:
        ranges.append((start, previous))
    return ranges


def _two_lanes(blocks_by_member: dict[int, list[dict]]) -> dict[int, int]:
    """2 人同时段：贪心把相互重叠的人分到不同泳道。"""
    assignment: dict[int, int] = {}
    lane_ends: list[list[tuple[int, int]]] = [[], []]
    for identity_id, blocks in sorted(blocks_by_member.items()):
        placed = False
        for lane in (0, 1):
            conflict = False
            for block in blocks:
                start = parse_date(block["start"]).toordinal()
                end = parse_date(block["end"]).toordinal()
                for used_start, used_end in lane_ends[lane]:
                    if start <= used_end and end >= used_start:
                        conflict = True
                        break
                if conflict:
                    break
            if not conflict:
                assignment[identity_id] = lane
                for block in blocks:
                    lane_ends[lane].append((parse_date(block["start"]).toordinal(),
                                            parse_date(block["end"]).toordinal()))
                placed = True
                break
        if not placed:
            assignment[identity_id] = 0
    return assignment


def _member_meta(db: Session, project_id: int) -> list[dict]:
    """一名成员 = 一条 assignment（0.5.0）；同角色多条是两行 / 两种颜色。"""
    rows = db.execute(
        select(RosterAssignment, Character)
        .join(Character, Character.id == RosterAssignment.character_id)
        .where(RosterAssignment.project_id == project_id)
        .order_by(RosterAssignment.starts_on, RosterAssignment.id)
    ).all()
    return [
        {
            "identity_id": int(assignment.id),
            "assignment_id": int(assignment.id),
            "character_id": int(character.id),
            "name": character.name,
            "server": character.server,
            "position": assignment.position or member_position(assignment),
            "joined_on": assignment.starts_on,
            "left_on": exclusive_end(assignment.ends_on),
            "job": canonical_member_job(assignment.job, character),
            "kind": (assignment.kind or "regular"),
            "color": PALETTE[index % len(PALETTE)],
        }
        for index, (assignment, character) in enumerate(rows)
    ]


def _clip_same_position_day_overlap(entries: list[dict]) -> None:
    """同一位置的视觉一日重叠裁切（只改 ``start`` / ``end`` 显示字段）。

    规则：如果同一位置下存在另一个块 B，使得 ``B.start == A.end`` 且
    ``B.start > A.start``（A 至少还有一天可显示），就把 A 的显示 end 收到前一天。
    >=2 天的重叠、只重合入队起点（同日入队）、以及同一条身份内的连续段都不裁。
    """
    pairs: list[tuple[dict, dict]] = [
        (item, block) for item in entries for block in item["blocks"]
    ]
    for item, block in pairs:
        block.setdefault("clipped", False)
        for other_item, other in pairs:
            if other_item is item and other is block:
                continue
            if other.get("start") == block.get("end") \
                    and other.get("start", "") > block.get("start", ""):
                block["end"] = date_str(parse_date(block["end"]) - timedelta(days=1))
                block["clipped"] = True
                break


def _block_payload(item: dict, block: dict) -> dict:
    """时间线块出参：``start``/``end`` 为显示值，``start_on``/``end_on`` 为原始值。"""
    return {
        "identity_id": item["identity_id"],
        "assignment_id": item["assignment_id"],
        "character_id": item["character_id"],
        "name": item["name"],
        "color": item["color"],
        "start": block["start"],
        "end": block["end"],
        # 显式别名：前端拿它画条 / 判断 tooltip 更直观；与 start/end 同值。
        "display_start": block["start"],
        "display_end": block["end"],
        # 原始（未做一日重叠裁切）inclusive 日期；开放端 / 无起点 = None。
        "start_on": block.get("start_on"),
        "end_on": block.get("end_on"),
        "actual_start": block.get("start_on"),
        "actual_end": block.get("end_on"),
        "clipped": bool(block.get("clipped")),
        "open": block.get("open", False),
    }


def _member_payload(item: dict) -> dict:
    return {
        "identity_id": item["identity_id"],
        "assignment_id": item["assignment_id"],
        "character_id": item["character_id"],
        "name": item["name"],
        "server": item.get("server"),
        "position": item.get("position"),
        "color": item["color"],
        "joined_on": item.get("joined_on"),
        "left_on": item.get("left_on"),
    }


def build_timeline(db: Session, project_id: int, day_one: str | None = None,
                   today: str | None = None,
                   start: str | None = None, end: str | None = None) -> dict:
    """返回 8 行时间线数据；``start``/``end`` 可覆盖默认的 [Day1, 今天]。"""
    from .attendance import project_day_one

    today = end or local_date(now_ms())
    day_one = day_one or start or project_day_one(db, project_id) or today
    if day_one > today:
        day_one = today
    lo, hi = day_one, today

    spans = identity_spans(db, project_id)
    members = _member_meta(db, project_id)

    by_position: dict[str, list[dict]] = {position: [] for position in POSITION_ORDER}
    unknown: list[dict] = []
    for member in members:
        identity_id = member["identity_id"]
        blocks = [block for block in (
            _clip(block, lo, hi) for block in span_blocks(
                spans.get(identity_id, []), day_one, today))
            if block]
        if not blocks:
            continue
        item = {
            "identity_id": identity_id,
            "assignment_id": member["assignment_id"],
            "character_id": member["character_id"],
            "name": member["name"],
            "server": member["server"],
            "position": member["position"],
            "joined_on": member["joined_on"],
            "left_on": member["left_on"],
            "color": member["color"],
            "blocks": blocks,
        }
        if member["position"] in by_position:
            by_position[member["position"]].append(item)
        else:
            unknown.append(item)

    rows: list[dict] = []
    for position in POSITION_ORDER:
        entries = by_position.get(position, [])
        if entries:
            _clip_same_position_day_overlap(entries)
        blocks_by_member = {item["identity_id"]: item["blocks"] for item in entries}
        daily = _daily_counts(blocks_by_member, lo, hi) if entries else {}
        max_concurrency = max(daily.values()) if daily else 0

        if max_concurrency >= 3:
            dense = {day for day, count in daily.items() if count >= 3}
            ranges = _dense_ranges(dense, 3)
            clusters: list[dict] = []
            for start_day, end_day in ranges:
                inside = [
                    item for item in entries
                    if any(block["start"] <= end_day and block["end"] >= start_day
                           for block in item["blocks"])
                ]
                clusters.append({
                    "start": start_day,
                    "end": end_day,
                    "items": [{
                        "identity_id": item["identity_id"],
                        "assignment_id": item["assignment_id"],
                        "character_id": item["character_id"],
                        "name": item["name"], "color": item["color"],
                    } for item in inside],
                    "count": len(inside),
                    "label": "/".join(item["name"] for item in inside[:3]) +
                             (f" +{len(inside) - 3}" if len(inside) > 3 else ""),
                })
            lanes = [{
                "index": 0,
                "thin": False,
                "items": [_block_payload(item, block)
                          for item in entries for block in item["blocks"]],
                "clusters": clusters,
            }]
        elif max_concurrency == 2:
            assignment = _two_lanes(blocks_by_member)
            lanes = []
            for lane in (0, 1):
                lanes.append({
                    "index": lane, "thin": True, "clusters": [],
                    "items": [_block_payload(item, block)
                              for item in entries
                              if assignment.get(item["identity_id"]) == lane
                              for block in item["blocks"]],
                })
        else:
            lanes = [{
                "index": 0,
                "thin": False,
                "clusters": [],
                "items": [_block_payload(item, block)
                          for item in entries for block in item["blocks"]],
            }]

        rows.append({
            "position": position,
            "max_concurrency": max_concurrency,
            "identity_ids": [item["identity_id"] for item in entries],
            "assignment_ids": [item["assignment_id"] for item in entries],
            "members": [_member_payload(item) for item in entries],
            "lanes": lanes,
        })

    return {
        "day_one": day_one,
        "today": today,
        "start": lo,
        "end": hi,
        "days": max(0, _day_span(lo, hi)),
        "rows": rows,
        "positions": list(POSITION_ORDER),
        "unpositioned": [{
            "identity_id": item["identity_id"],
            "assignment_id": item["assignment_id"],
            "character_id": item["character_id"],
            "name": item["name"], "color": item["color"],
        } for item in unknown],
        "palette": list(PALETTE),
    }
