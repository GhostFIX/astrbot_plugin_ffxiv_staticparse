"""0.2.0-beta4 统一中文标签。

只做「代码 → 展示文案」映射，不改变任何已有字段名 / 代码值。前端仍可继续用
旧字段（``state`` / ``access_mode`` / ``kind``），新增的 ``*_label`` 只是给展示层
一个稳定契约。未知代码原样返回，避免吞掉新枚举。

0.2.0-beta4-B1 清理：

* ``scheduled`` 一律显示「待开始」，不再显示有歧义的「计划」；
* 班次 / 场次的展示类型（kind）统一走 :data:`KIND_LABEL`，同时接受语义键
  ``planned`` / ``actual`` / ``extra`` / ``temp`` 与原始代码；
* 覆盖标签由 :func:`cover_label` 生成，带已覆盖位置数（例如「全员 8/8」）。
"""

from __future__ import annotations

PROJECT_ACCESS_LABEL: dict[str, str] = {
    "public": "公开",
    "password": "口令",
    "admin": "仅管理员",
}

ATTENDANCE_STATUS_LABEL: dict[str, str] = {
    "expected": "应到",
    "present": "实到",
    "leave": "请假",
    "absent": "缺席",
    "rest": "休息",
    "substitute": "替补",
}

OCCURRENCE_STATUS_LABEL: dict[str, str] = {
    "scheduled": "待开始",
    "confirmed": "已确认",
    "rescheduled": "调班",
    "canceled": "取消",
    # 结束态别名：历史 / 外部数据可能直接给 ended / completed。
    "ended": "已结束",
    "completed": "已结束",
}

# 展示类型（kind）标签。
#
# 语义键（前端时间线 / 日历可直接使用）：
#   planned = 计划班次，actual = 实际班次，extra = 加练，temp = 临时加练。
# 同时兼容原始 occurrence.kind（scheduled / confirmed / ...）与
# session.kind（raid / practice / ...），避免前端各自维护映射表。
KIND_LABEL: dict[str, str] = {
    "planned": "计划班次",
    "actual": "实际班次",
    "extra": "加练",
    "temp": "临时加练",
    # 原始 occurrence.kind
    "scheduled": "计划班次",
    "confirmed": "实际班次",
    "rescheduled": "调班",
    "canceled": "取消",
    # 原始 session.kind
    "raid": "实际班次",
    "practice": "加练",
    "mixed": "混合",
    "unknown": "未判定",
}

# 覆盖标签；``full`` / ``short`` / ``none`` 仍是后端既有键，不做改名。
COVER_LABEL: dict[str, str] = {
    "full": "全员",
    "short": "缺员",
    "none": "无队员",
    # 0.1.x 旧数据里的 partial 仍按缺员显示
    "partial": "缺员",
}

FULL_SIZE = 8

# 后台任务：0.4.0 起不存在任何 DPS 拉取任务。
JOB_KIND_LABEL: dict[str, str] = {
    "import_reports": "日志导入",
    "roster_pull": "名册拉取",
    "report_sync": "报告同步",
    "legacy_import": "旧存档导入",
    "dps_sync": "DPS 补缺",
    "dps_casts": "施法数据补拉",
}

JOB_STATUS_LABEL: dict[str, str] = {
    "running": "进行中",
    "done": "已完成",
    "error": "失败",
    "queued": "排队中",
}


def project_access_label(mode: str) -> str:
    return PROJECT_ACCESS_LABEL.get(mode, mode)


def attendance_status_label(status: str) -> str:
    return ATTENDANCE_STATUS_LABEL.get(status, status)


def occurrence_status_label(status: str) -> str:
    return OCCURRENCE_STATUS_LABEL.get(status, status)


def kind_label(code: str) -> str:
    """班次 / 场次展示类型标签；未知代码原样返回。"""
    return KIND_LABEL.get(code, code)


def cover_label(cover: str | None, covered: int | None = None,
                total: int = FULL_SIZE) -> str:
    """覆盖标签，例如 ``full + 8 -> 全员 8/8``、``short + 6 -> 缺员 6/8``。

    ``covered`` 为空时只返回「全员 / 缺员 / 无队员」；未知覆盖码原样返回。
    """
    code = cover or "none"
    base = COVER_LABEL.get(code, code)
    if covered is None:
        return base
    try:
        done = max(0, min(int(covered), int(total)))
    except (TypeError, ValueError):
        return base
    return f"{base} {done}/{int(total)}"


def job_kind_label(kind: str) -> str:
    return JOB_KIND_LABEL.get(kind, kind)


def job_status_label(status: str) -> str:
    return JOB_STATUS_LABEL.get(status, status)


def identity_label(name: str | None, job: str | None,
                   position: str | None, server: str | None = None) -> str:
    """身份展示文案：``名字 · 服务器 · 职业短名 · 位置``（缺项自动省略）。

    0.2.0-beta4-B2-B 起出勤 / 参战 / 逐场位置都以「身份」为单位，前端需要
    一个稳定、可读的标签；这里只做展示，不参与任何业务判定。角色名不足以
    唯一定位时，服务器是必要信息。
    """
    from .jobs import canonical_job, job_display

    display = job_display(job)
    job_part = display.get("short") or display.get("label") or canonical_job(job)
    parts = [str(part) for part in (name, server, job_part, position) if part]
    return " · ".join(parts)

