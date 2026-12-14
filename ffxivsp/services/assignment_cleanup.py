"""0.5.0 名册安排数据质量：**只读预览 + 提示**（不自动删除 / 不合并）。

背景：

* 0.5.0 起 ``roster_assignment`` 是唯一名册口径，一线 UI / 旧导入偶尔会把同一
  条安排写两次（完全相同的 project + character + job + position + 日期 + kind）；
* 同一角色**不同职业**的同位置开放式安排（例如骑士 MT + 黑暗骑士 MT，都 regular
  且没有结束日）是**正常换职业**，不是重复；
* 数据质量功能现在只做两件事：
  1. :func:`preview_duplicates` 返回候选（exact_duplicate / open_overlap /
     job_change），**只读**，不写任何数据；
  2. :func:`cleanup_disabled` 返回同一次预览 + 「已禁用」说明。POST 清理接口
     只调用它：**永不合并、永不关闭、永不删除**，已有重复安排保持原样。
* 真正处理重复需要管理员手工编辑名册；本模块不提供任何写库入口，避免误删历史
  数据。重复调用结果完全一致（幂等）。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.timeutil import date_str, parse_date
from ..models import Character, RosterAssignment
from .jobs import job_key

# 数据质量清理只读提示：前端弹窗 / 接口说明共用，不能出现内部字段名。
CLEANUP_WARNING = (
    "数据质量检查只做提示：系统不会合并、关闭或删除任何名册安排。"
    "如确有重复，请管理员在名册中人工调整；现有记录保持原样。"
)


def _position_key(value: str | None) -> str:
    return (value or "").strip().upper()


def _kind_key(value: str | None) -> str:
    return (value or "regular").strip().lower()


def _exact_key(row: RosterAssignment) -> tuple:
    """完全重复的判定键：project 作用域内，其余字段逐项相同。"""
    return (
        int(row.character_id),
        job_key(row.job),
        _position_key(row.position),
        row.starts_on,
        row.ends_on or "",
        _kind_key(row.kind),
    )


def _character_names(db: Session, rows: Iterable[RosterAssignment]) -> dict[int, str]:
    ids = {int(row.character_id) for row in rows}
    if not ids:
        return {}
    return {
        int(character.id): character.name
        for character in db.scalars(select(Character).where(Character.id.in_(ids)))
    }


def _candidate(row: RosterAssignment, name: str, **extra) -> dict:
    data = {
        "kind": "exact_duplicate",
        "action": "merge",
        "character_id": int(row.character_id),
        "name": name,
        "job": row.job,
        "position": row.position,
        "assignment_kind": _kind_key(row.kind),
        "starts_on": row.starts_on,
        "ends_on": row.ends_on,
        "keep_id": None,
        "duplicate_ids": [],
        "ids": [],
        "close_id": None,
        "close_ends_on": None,
        "same_job": True,
        "jobs": [row.job] if row.job else [],
        "reason": "",
    }
    data.update(extra)
    return data


def preview_duplicates(db: Session, project_id: int) -> dict:
    """返回项目的重复候选；**只读**，不修改任何行（不触发历史回填）。

    ``action`` 字段只描述建议的人工处理方式（系统不会自动执行），并始终带
    ``action_enabled = false`` 与中文提示。
    """
    rows = list(db.scalars(select(RosterAssignment).where(
        RosterAssignment.project_id == int(project_id)).order_by(
        RosterAssignment.starts_on, RosterAssignment.id)))
    names = _character_names(db, rows)

    exact_groups: dict[tuple, list[RosterAssignment]] = defaultdict(list)
    for row in rows:
        exact_groups[_exact_key(row)].append(row)

    exact_duplicates: list[dict] = []
    for group in exact_groups.values():
        if len(group) < 2:
            continue
        ordered = sorted(group, key=lambda row: int(row.id))
        keep, duplicates = ordered[0], ordered[1:]
        exact_duplicates.append(_candidate(
            keep, names.get(int(keep.character_id), ""),
            kind="exact_duplicate",
            action="merge",
            keep_id=int(keep.id),
            duplicate_ids=[int(row.id) for row in duplicates],
            ids=[int(row.id) for row in ordered],
            reason="角色、职业、位置、起止日期与安排类型完全相同；"
                   "建议人工核对后只保留一条",
        ))
    exact_duplicates.sort(key=lambda item: item["keep_id"])

    # 同角色 + 同位置 + 都 regular 且都开放（ends_on = None）的多条安排。
    open_groups: dict[tuple[int, str], list[RosterAssignment]] = defaultdict(list)
    for row in rows:
        if _kind_key(row.kind) != "regular" or row.ends_on is not None:
            continue
        open_groups[(int(row.character_id), _position_key(row.position))].append(row)

    open_overlaps: list[dict] = []
    for (character_id, position), group in open_groups.items():
        if len(group) < 2:
            continue
        ordered = sorted(group, key=lambda row: (row.starts_on or "", int(row.id)))
        for older, newer in zip(ordered, ordered[1:]):
            same_job = job_key(older.job) == job_key(newer.job)
            if same_job and older.starts_on == newer.starts_on:
                # 完全重复已由 exact_duplicate 覆盖，避免重复候选。
                continue
            close_ends_on = None
            if same_job and newer.starts_on:
                close_ends_on = date_str(parse_date(newer.starts_on) - timedelta(days=1))
            reason = (
                "同角色、同位置、同职业，且两段安排都未结束："
                "建议人工确认是否把较早一段的结束日期改到新安排开始日前一天"
                if same_job else
                "同角色、同位置但职业不同，且都未结束：属于正常换职业，"
                "系统不会关闭或删除任何一条"
            )
            open_overlaps.append(_candidate(
                older, names.get(character_id, ""),
                kind="open_overlap" if same_job else "job_change",
                action="close_older" if same_job else "none",
                position=position,
                ids=[int(older.id), int(newer.id)],
                keep_id=int(newer.id),
                close_id=int(older.id),
                close_ends_on=close_ends_on,
                same_job=same_job,
                jobs=[older.job, newer.job],
                reason=reason,
            ))
    open_overlaps.sort(key=lambda item: (item["character_id"], item["position"] or "",
                                         item["ids"]))

    duplicate_rows = sum(len(item["duplicate_ids"]) for item in exact_duplicates)
    return {
        "project_id": int(project_id),
        "exact_duplicates": exact_duplicates,
        "open_overlaps": open_overlaps,
        # 汇总字段（前端可直接显示）。
        "exact_group_count": len(exact_duplicates),
        "duplicate_row_count": duplicate_rows,
        "close_older_count": sum(
            1 for item in open_overlaps if item["action"] == "close_older"),
        "job_change_count": sum(
            1 for item in open_overlaps if item["action"] == "none"),
        # 0.5.0：清理动作已关闭，页面据此禁用按钮并展示提示。
        "action_enabled": False,
        "warning": CLEANUP_WARNING,
    }


def cleanup_disabled(db: Session, project_id: int) -> dict:
    """清理接口的只读结果：返回预览 + 禁用说明，**绝不写库**。

    返回结构与旧版本保持一致（所有计数为 0），额外给出 ``action_enabled`` 与
    ``warning``，供前端显示「已改为提示」。
    """
    return {
        "dry_run": True,
        "action_enabled": False,
        "warning": CLEANUP_WARNING,
        "groups": 0,
        "merged": 0,
        "closed": 0,
        "repointed_attendance": 0,
        "dropped_attendance": 0,
        "repointed_positions": 0,
        "dropped_positions": 0,
        "preview": preview_duplicates(db, project_id),
    }


__all__ = [
    "CLEANUP_WARNING", "cleanup_disabled", "preview_duplicates",
]
