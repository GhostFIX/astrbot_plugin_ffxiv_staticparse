"""固定队生命周期：归档（结束）/ 重新开启 + 归档后的可见性。

0.2.0-beta4-B1 起「结束固定队」的语义改为**归档**：

* 只写 ``project_lifecycle.ended_on``（归档日期，本地日期）并让项目只读；
  **不删除**任何班次、出勤、场次、调整记录或战斗。
* 归档后只隐藏「未执行的未来计划」：``occ_date > ended_on`` 且没有实际场次 /
  出勤 / 调整记录的 ``scheduled`` 班次不出现在排班 / 日历接口里。有日志的
  实际班次、人工调整过的班次仍然可见（只读）。
* 重新开启只清除 ``ended_on``，不删除 / 不重建已有班次；从
  ``max(本周一, 归档日 + 1)`` 起幂等补齐缺失的计划（已有班次全部跳过）。
* 结束后项目只读：写接口由 ``api/deps.ensure_project_writable`` 统一返回 409；
  查看、导出、重新开启不受影响。归档 / 重新开启不写审计日志。

``Project.status`` 继续表示进度状态，与生命周期互不影响。
"""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.timeutil import date_str, parse_date, to_local
from ..models import ProjectLifecycle, ScheduleOccurrence, now_ms

# 只读拦截的统一文案（前端与测试都按这个语义判断）
READ_ONLY_MESSAGE = "固定队已结束，项目为只读；如需修改请先「重新开启」"


def get_lifecycle(db: Session, project_id: int) -> ProjectLifecycle | None:
    return db.get(ProjectLifecycle, project_id)


def get_ended_on(db: Session, project_id: int) -> str | None:
    """项目归档日期（YYYY-MM-DD）；进行中返回 None。"""
    row = db.get(ProjectLifecycle, project_id)
    return row.ended_on if row and row.ended_on else None


def is_project_ended(db: Session, project_id: int) -> bool:
    return get_ended_on(db, project_id) is not None


def normalize_ended_on(value: str | None) -> date:
    """校验归档日期；缺省 = 今天（本地时区）。非法日期抛 ValueError。"""
    if value is None or not str(value).strip():
        return to_local(now_ms()).date()
    return parse_date(str(value).strip())


def hidden_occurrence_ids(db: Session, project_id: int,
                          occurrences: list[ScheduleOccurrence] | None = None) -> set[int]:
    """归档后应隐藏的班次 id：归档日之后、未执行、未被人工调整的计划。

    「未执行」= 没有匹配到的实际场次（session/fight）；「未被人工调整」= 状态仍是
    ``scheduled``、没有调班记录、没有备注、没有出勤 / 调整记录。满足这些条件的未来
    计划在归档后不再返回给排班 / 日历接口（数据仍在库里，重新开启即恢复可见）。
    """
    ended_on = get_ended_on(db, project_id)
    if not ended_on:
        return set()
    if occurrences is None:
        occurrences = list(db.scalars(select(ScheduleOccurrence).where(
            ScheduleOccurrence.project_id == project_id,
            ScheduleOccurrence.occ_date > ended_on,
        )))
    candidates = [occ for occ in occurrences if str(occ.occ_date) > ended_on]
    if not candidates:
        return set()

    # 延迟导入：attendance 依赖 lifecycle，避免模块级循环。
    from .attendance import protected_occurrence_ids

    protected = protected_occurrence_ids(db, project_id, candidates)
    return {int(occ.id) for occ in candidates if int(occ.id) not in protected}


def end_project(db: Session, project_id: int, ended_on: str | None = None) -> dict:
    """归档固定队：写 ended_on 并切只读；不删除任何数据。"""
    day = normalize_ended_on(ended_on)
    row = db.get(ProjectLifecycle, project_id)
    if row is None:
        row = ProjectLifecycle(project_id=project_id)
        db.add(row)
    row.ended_on = date_str(day)
    row.ended_at = now_ms()
    row.updated_at = now_ms()
    db.flush()
    hidden = len(hidden_occurrence_ids(db, project_id))
    return {
        "ended_on": row.ended_on,
        "deleted_occurrences": 0,
        "hidden_occurrences": hidden,
        "archived": True,
    }


def clear_ended_on(db: Session, project_id: int) -> str | None:
    """清除结束标记（重新开启）；返回清除前的 ended_on。"""
    row = db.get(ProjectLifecycle, project_id)
    if row is None or not row.ended_on:
        return None
    previous = row.ended_on
    row.ended_on = None
    row.ended_at = None
    row.updated_at = now_ms()
    db.flush()
    return previous


def reopen_project(db: Session, project_id: int) -> dict:
    """重新开启：清除 ended_on，幂等补齐未来计划（不动已有班次）。

    生成起点 = ``max(本周一, 归档日 + 1)``；已有班次（包括归档期间隐藏的计划）
    全部保留，重新开启后立即恢复可见，不会重复生成。
    """
    previous = clear_ended_on(db, project_id)
    today = to_local(now_ms()).date()
    start_day = today - timedelta(days=today.isoweekday() - 1)  # 本周一
    if previous:
        try:
            start_day = max(start_day, parse_date(previous) + timedelta(days=1))
        except ValueError:
            pass
    # 延迟导入避免 schedule -> lifecycle -> schedule 的循环依赖
    from .schedule import generate_historical

    result = generate_historical(db, project_id, start_day=start_day)
    return {
        "ended_on": None,
        "read_only": False,
        "archived": False,
        "regenerated": int(result.get("added") or 0),
        "from": result.get("from"),
        "to": result.get("to"),
    }
