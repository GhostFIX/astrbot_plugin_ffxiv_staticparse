from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from ..core.db import get_db
from ..services.report import ReportRangeError, build_attendance_summary, build_report_data
from .deps import ensure_project_access, project_or_404

router = APIRouter(tags=["report"])


@router.get("/projects/{project_id}/report-data")
def project_report_data(project_id: int, request: Request,
                        from_: str | None = Query(default=None, alias="from",
                                                  description="YYYY-MM-DD；scope=all 时忽略"),
                        to: str | None = Query(default=None,
                                               description="YYYY-MM-DD；scope=all 时忽略"),
                        scope: str | None = Query(
                            default=None, pattern="^(all|range|calendar)$",
                            description="all=全部战斗（默认）；range=from/to；"
                                        "calendar=排班日历选中范围（必须带 from/to）"),
                        phases: str = Query(default="all", pattern="^(all|current)$"),
                        db: Session = Depends(get_db)) -> dict:
    """项目报告数据（只读）。

    - 默认范围 = 最早 / 最晚一场实际战斗的日期，不包含未来计划班次；
    - ``scope=all`` 忽略 from/to；``scope=range`` 按显式区间；
      ``scope=calendar`` 使用前端排班日历选中的区间（from/to 必填）；
    - 考勤只统计有实际场次或人工调整的日期，未来 / 无记录不进分母；
    - ``phases=current`` 时阶段表只返回区间内最远阶段。
    """
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    try:
        return build_report_data(db, project, from_, to, phases, scope)
    except ReportRangeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/projects/{project_id}/attendance-summary")
def project_attendance_summary(project_id: int, request: Request,
                               db: Session = Depends(get_db)) -> dict:
    """看板底部考勤名单：角色 / 实到 / 应到 / 请假 / 缺席 + 日期。"""
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)
    return build_attendance_summary(db, project)
