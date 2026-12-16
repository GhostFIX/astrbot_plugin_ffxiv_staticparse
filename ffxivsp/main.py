"""AstrBot 插件形态的内嵌 FastAPI 应用入口。

- 只绑定 127.0.0.1（由插件层 uvicorn 启动参数保证），无鉴权，
  仅供容器/进程内的 Playwright 出图渲染与插件 API 隧道回环访问；
- 前端 SPA 由 AstrBot Dashboard 同源托管于 ``views/panel/``（不经本服务），
  渲染专用页位于 ``render_pages/``（本服务以 /render 挂载）；
- 日志监控轮询沿用 APScheduler。
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from .api import (
    auth, backup, characters, day_notes, casts,
    dps, fights, jobs, phase,
    planning, projects, report, reports, schedule, skills, stats, system, watches,
)
from .core.config import settings
from .core.db import SessionLocal, init_db
from .models import AppSetting, now_ms
from .services.applog import setup_logging
from .services.watch import run_all_watches

PACKAGE_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = PACKAGE_DIR.parent
# SPA 静态资源托管在 AstrBot Dashboard 的 views/panel 下；本服务挂 /static
# 仅为 render_pages 里的 Playwright 截图页提供 ui.js / charts.js 等模块。
STATIC_DIR = PLUGIN_DIR / "views" / "panel"
RENDER_DIR = PLUGIN_DIR / "render_pages"


def bootstrap() -> None:
    """首次启动写入 FFLogs 默认站点（其余系统设置走 /api/v1/admin/settings）。"""
    with SessionLocal() as db:
        if not db.get(AppSetting, "fflogs_host"):
            db.add(AppSetting(key="fflogs_host", value=settings.fflogs_host, updated_at=now_ms()))
        db.commit()


@asynccontextmanager
async def lifespan(_: FastAPI):
    setup_logging()
    init_db()
    bootstrap()
    scheduler = None
    if settings.watch_interval_minutes > 0:
        scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
        scheduler.add_job(run_all_watches, IntervalTrigger(minutes=settings.watch_interval_minutes),
                          id="report-watches", max_instances=1, coalesce=True)
        scheduler.start()
    try:
        yield
    finally:
        if scheduler:
            scheduler.shutdown(wait=False)


app = FastAPI(title=settings.app_name, version=settings.version, lifespan=lifespan,
              docs_url="/docs", redoc_url=None, openapi_url="/openapi.json")


@app.middleware("http")
async def security_headers(request, call_next):
    """基础安全响应头。插件形态允许被 AstrBot 面板 iframe 内嵌，不设 X-Frame-Options。"""
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    return response


app.include_router(auth.router, prefix="/api/v1")
app.include_router(characters.router, prefix="/api/v1")
app.include_router(projects.router, prefix="/api/v1")
app.include_router(reports.router, prefix="/api/v1")
app.include_router(schedule.router, prefix="/api/v1")
app.include_router(planning.router, prefix="/api/v1")
app.include_router(day_notes.router, prefix="/api/v1")
app.include_router(fights.router, prefix="/api/v1")
app.include_router(dps.router, prefix="/api/v1")
app.include_router(casts.router, prefix="/api/v1")
app.include_router(skills.router, prefix="/api/v1")
app.include_router(stats.router, prefix="/api/v1")
app.include_router(report.router, prefix="/api/v1")
app.include_router(backup.router, prefix="/api/v1")
app.include_router(watches.router, prefix="/api/v1")
app.include_router(phase.router, prefix="/api/v1")
app.include_router(jobs.router, prefix="/api/v1")
app.include_router(system.router, prefix="/api/v1")

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

if RENDER_DIR.exists():
    app.mount("/render", StaticFiles(directory=RENDER_DIR, html=True), name="render")

# 技能图标：实例 data_dir 优先，其次随仓库发布的 data/skills/icons；
# 取 PNG 数量更多的目录（实例目录可能是旧版 / 部分缓存，此时用完整包兜底）。
_PACKAGE_ICON_DIR = Path(__file__).resolve().parents[1] / "data" / "skills" / "icons"
_ICON_CANDIDATES = [settings.data_dir / "skills" / "icons", _PACKAGE_ICON_DIR]


def _pick_icon_dir() -> Path | None:
    best, best_count = None, -1
    for candidate in _ICON_CANDIDATES:
        try:
            if not candidate.is_dir():
                continue
            count = sum(1 for _ in candidate.glob("*.png"))
        except OSError:
            continue
        if count > best_count:
            best, best_count = candidate, count
    return best


SKILL_ICON_DIR = _pick_icon_dir()
if SKILL_ICON_DIR is not None:
    app.mount("/skill-icons", StaticFiles(directory=SKILL_ICON_DIR), name="skill-icons")


@app.get("/api/v1/health")
def health() -> dict:
    return {"ok": True, "app": settings.app_name,
            "package": settings.package_name, "version": settings.version,
            "desktop": False, "guest_only": False, "plugin": True}
