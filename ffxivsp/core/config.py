"""运行配置。

AstrBot 插件形态：不再有桌面 / 游客模式，访问者一律视为管理员
（内嵌实例只绑定 127.0.0.1，能打开页面 = 已通过 AstrBot 管理面板）。

所有外部可调参数由插件 ``main.py`` 在导入数据库引擎之前调用
:func:`configure` 注入；环境变量读取保留为本地调试的兜底手段。
"""

from __future__ import annotations

import os
from pathlib import Path


def _env(name: str, default: str = "") -> str:
    value = os.getenv(name)
    return default if value is None else value


def _int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


class Settings:
    def __init__(self) -> None:
        # 对外显示名：FastAPI 标题 / OpenAPI / 顶栏版本接口都使用这个字符串。
        self.app_name = "FFXIV固定队工具"
        # 技术包名：只在必须标识程序本身的技术场景使用（例如 FFLogs 的 User-Agent）。
        self.package_name = "FFXIV_StaticParse"
        # 发布版本标记：前端顶栏 / 页脚显示的就是这个字符串（/api/v1/health）。
        self.version = "0.2.0-astrbot"

        # AstrBot 插件形态：固定管理员模式，无桌面令牌 / 游客概念。
        self.desktop_mode = False
        self.desktop_token = ""
        self.guest_only = False

        # 数据目录：SQLite 文件、备份都放这里；由插件注入（AstrBot 插件数据目录）。
        # 惰性创建：导入模块时不落盘，configure() 或首次使用时再 mkdir。
        self.data_dir = Path(_env("FFXIVSP_DATA_DIR", "./data")).resolve()

        self.database_url = _env(
            "FFXIVSP_DATABASE_URL",
            f"sqlite:///{(self.data_dir / 'ffxivstaticparse.db').as_posix()}",
        )

        # 鉴权已移除：仅为兼容旧接口保留字段，不再校验任何口令。
        self.admin_password = ""
        self.session_days = 7
        self.cookie_name = "ffxivstaticparse_admin"

        # FFLogs
        self.fflogs_host = _env("FFXIVSP_FFLOGS_HOST", "cn")  # cn | global
        self.fflogs_client_id = _env("FFLOGS_CLIENT_ID", "")
        self.fflogs_client_secret = _env("FFLOGS_CLIENT_SECRET", "")
        self.http_timeout = _int("FFXIVSP_HTTP_TIMEOUT", 60)

        # 场次聚类阈值、排班宽限（分钟）
        self.session_gap_minutes = _int("FFXIVSP_SESSION_GAP_MINUTES", 30)
        self.schedule_grace_minutes = _int("FFXIVSP_SCHEDULE_GRACE_MINUTES", 30)

        # 日志监控轮询间隔（分钟）
        self.watch_interval_minutes = _int("FFXIVSP_WATCH_INTERVAL_MINUTES", 10)

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")


settings = Settings()


def configure(*, data_dir: str | None = None,
              fflogs_client_id: str | None = None,
              fflogs_client_secret: str | None = None,
              fflogs_host: str | None = None,
              http_timeout: int | None = None,
              session_gap_minutes: int | None = None,
              schedule_grace_minutes: int | None = None,
              watch_interval_minutes: int | None = None) -> None:
    """插件启动时注入配置；必须在首次 import ``ffxivsp.core.db`` 之前调用。"""
    if data_dir:
        settings.data_dir = Path(data_dir).resolve()
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        settings.database_url = (
            f"sqlite:///{(settings.data_dir / 'ffxivstaticparse.db').as_posix()}")
    if fflogs_client_id is not None:
        settings.fflogs_client_id = fflogs_client_id
    if fflogs_client_secret is not None:
        settings.fflogs_client_secret = fflogs_client_secret
    if fflogs_host:
        settings.fflogs_host = fflogs_host
    if http_timeout:
        settings.http_timeout = int(http_timeout)
    if session_gap_minutes:
        settings.session_gap_minutes = int(session_gap_minutes)
    if schedule_grace_minutes:
        settings.schedule_grace_minutes = int(schedule_grace_minutes)
    if watch_interval_minutes is not None:
        settings.watch_interval_minutes = int(watch_interval_minutes)
