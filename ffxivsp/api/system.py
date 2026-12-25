from __future__ import annotations

import time

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..core.config import settings
from ..core.db import get_db
from ..models import AppSetting
from ..services import applog
from ..services import render_browser
from ..services.fflogs import FflogsError, make_client
from .deps import current_admin

router = APIRouter(tags=["system"])
_cache = {"at": 0.0, "data": None}


def _int_setting(db: Session, key: str, default: int) -> int:
    row = db.get(AppSetting, key)
    try:
        return max(0, min(int(row.value), 10000)) if row else default
    except (TypeError, ValueError):
        return default


@router.get("/system/fflogs-status")
def fflogs_status(_: bool = Depends(current_admin), db: Session = Depends(get_db)) -> dict:
    """FFLogs API 点数余量（缓存 60 秒），阈值每次从设置读取。"""
    now = time.time()
    if _cache["data"] is not None and now - _cache["at"] < 60:
        result = dict(_cache["data"])
    else:
        try:
            data = make_client(None, db).rate_limit()
            result = {
                "configured": True,
                "limit_per_hour": int(data.get("limitPerHour") or 0),
                "spent": int(data.get("pointsSpentThisHour") or 0),
                "remaining": int(data.get("limitPerHour") or 0) - int(data.get("pointsSpentThisHour") or 0),
                "reset_in": int(data.get("pointsResetIn") or 0),
            }
        except (FflogsError, Exception) as exc:  # noqa: BLE001
            result = {"configured": False, "error": str(exc)}
        _cache.update(at=now, data=result)
    result["points_warn"] = _int_setting(db, "points_warn", 200)
    result["points_danger"] = _int_setting(db, "points_danger", 50)
    # 0.2.0-beta4：只暴露“secret 是否存在”，永不返回 secret 内容。
    secret_row = db.get(AppSetting, "fflogs_client_secret")
    result["secret_set"] = bool((secret_row.value if secret_row else "")
                                or settings.fflogs_client_secret)
    return result


@router.get("/system/logs")
def system_logs(limit: int = 200, level: str | None = None, q: str | None = None,
                _: bool = Depends(current_admin)) -> dict:
    """读取滚动日志（当前文件 + .1 备份），按等级/关键字过滤，新的在后。"""
    # 0.2.2 看门狗兜底：提醒调度器也死掉时，打开日志弹窗仍能触发重建并留痕。
    recovered = applog.ensure_file_handler()
    entries = applog.read_entries(limit=limit, level=level, q=q)
    return {"entries": entries, "path": str(applog.log_file()),
            "pipeline_recovered": recovered}


class RenderBrowserInstallIn(BaseModel):
    """mirror=True 时使用 npmmirror 下载源（国内推荐）。"""
    mirror: bool = True


@router.get("/system/render-browser")
def render_browser_status(_: bool = Depends(current_admin)) -> dict:
    """Chromium 渲染组件状态：是否安装 / 安装进度 / 自检结果。"""
    return render_browser.status()


@router.post("/system/render-browser/probe")
def render_browser_probe(_: bool = Depends(current_admin)) -> dict:
    """手动触发一次真实启动自检；并发调用单飞，不与轮询自动重拉叠加。"""
    return render_browser.probe()


@router.post("/system/render-browser/install")
def render_browser_install(body: RenderBrowserInstallIn,
                           _: bool = Depends(current_admin)) -> dict:
    """后台下载安装 Chromium（约 150MB），前端轮询 status 看进度。"""
    return render_browser.start_install(mirror=body.mirror)
