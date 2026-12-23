"""上班提醒：扫描未来 N 小时内的班次，向绑定的群发送文字提醒（可 @all，尽力而为）。

0.2.0-a（AstrBot 形态）：提醒配置改为**项目级**（项目设置里开关 / 提前小时数 /
@全体成员），只推送到绑定该项目的群；全局插件配置里的 reminder_* 已移除。
"""

from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy import select

from . import texts

logger = logging.getLogger(__name__)


def scan_due_reminders(store) -> list[dict]:
    """返回 [{project, occurrence, groups, at_all}]，已按班次去重。

    每个项目用自己的提醒开关与提前小时数；只收集绑定群非空的项目。
    """
    from ..ffxivsp.core.db import SessionLocal
    from ..ffxivsp.models import Project, ScheduleOccurrence, now_ms
    from ..ffxivsp.services.prefs import (
        get_reminder_at_all, get_reminder_enabled, get_reminder_hours_before,
    )

    now = now_ms()
    due: list[dict] = []
    with SessionLocal() as db:
        occs = list(db.scalars(select(ScheduleOccurrence).where(
            ScheduleOccurrence.kind != "canceled",
            ScheduleOccurrence.start_at > now,
        ).order_by(ScheduleOccurrence.start_at)))
        for occ in occs:
            project_id = int(occ.project_id)
            if not get_reminder_enabled(db, project_id):
                continue
            horizon = now + get_reminder_hours_before(db, project_id) * 3600_000
            if int(occ.start_at) > horizon:
                continue
            if store.reminded(project_id, int(occ.id)):
                continue
            project = db.get(Project, project_id)
            if not project:
                continue
            groups = [umo for umo, _ in store.bindings_for_project(project_id)]
            if not groups:
                continue
            due.append({"project": project, "occurrence": occ, "groups": groups,
                        "at_all": get_reminder_at_all(db, project_id)})
    return due


def reminder_text(project_name: str, occ) -> str:
    start = datetime.fromtimestamp(int(occ.start_at) / 1000)
    end = datetime.fromtimestamp(int(occ.end_at) / 1000)
    return (f"【上班提醒】{project_name}\n"
            f"{occ.occ_date}（{texts.weekday_of(occ.occ_date)}）"
            f"{start.hour:02d}:{start.minute:02d}–{end.hour:02d}:{end.minute:02d} 开始上班")


def run_reminder_cycle(plugin) -> None:
    """由插件自己的 APScheduler 周期调用（后台线程）。"""
    # 0.2.2 看门狗：文件日志 handler 被外部移除时自动重建并留痕（每分钟一次）。
    try:
        from ..ffxivsp.services.applog import ensure_file_handler
        ensure_file_handler()
    except Exception:  # noqa: BLE001
        logger.exception("日志看门狗自检失败")
    try:
        due = scan_due_reminders(plugin.store)
    except Exception:  # noqa: BLE001
        logger.exception("上班提醒扫描失败")
        return
    # 每分钟一行摘要，让提醒管道状态在日志里可见（成功不再静默）。
    logger.info("上班提醒扫描完成：待提醒 %d 条", len(due))
    for item in due:
        occ = item["occurrence"]
        text = reminder_text(item["project"].name, occ)
        for umo in item["groups"]:
            plugin.submit_message(umo, text, at_all=item["at_all"])
        plugin.store.mark_reminded(int(occ.project_id), int(occ.id))
