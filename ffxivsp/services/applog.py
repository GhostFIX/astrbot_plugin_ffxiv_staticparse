"""应用日志：滚动文件日志、敏感信息脱敏，日志配置存放在 app_setting。"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler

from ..core.config import settings

LOG_FORMAT = "%(asctime)s | %(levelname)s | %(name)s | %(message)s"
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
DEFAULT_LOG_LEVEL = "INFO"
DEFAULT_LOG_MAX_MB = 5
DEFAULT_LOG_BACKUP_COUNT = 3
DEFAULT_LOG_ACCESS = False

_HANDLER_FLAG = "_ffxivstaticparse_handler"
_LEVEL_ORDER = {name: index for index, name in enumerate(LOG_LEVELS)}

# 日志里可能带出 FFLogs 凭证、Cookie、Token，写入文件前统一打码。
_SECRET_RE = re.compile(
    r"(?i)\b(client_secret|client_id|access_token|refresh_token|token|cookie|password)\b"
    r"([\"']?\s*[:=]\s*[\"']?)([^\s,;\"'}]+)"
)
_BEARER_RE = re.compile(r"(?i)\b(bearer)\s+([A-Za-z0-9._~+/=-]{8,})")

_LINE_RE = re.compile(
    r"^(?P<time>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3}) \| "
    r"(?P<level>[A-Z]+) \| (?P<module>[^|]+?) \| (?P<message>.*)$"
)


class MaskingFormatter(logging.Formatter):
    """在格式化后把 secret/token/cookie 的值替换成 ***。"""

    def format(self, record: logging.LogRecord) -> str:
        text = _BEARER_RE.sub(r"\1 ***", super().format(record))
        return _SECRET_RE.sub(r"\1\2***", text)


class _ComponentFilter(logging.Filter):
    """只放行本插件自身的日志，避免 AstrBot 其它组件（httpx2 等）混入日志文件。"""

    PREFIXES = ("ffxivsp", "astrbot_plugin_ffxiv_staticparse",
                "data.plugins.astrbot_plugin_ffxiv_staticparse")

    def filter(self, record: logging.LogRecord) -> bool:
        return (record.name or "").startswith(self.PREFIXES)


class _AccessFilter(logging.Filter):
    """访问日志专用：只放行 uvicorn.access。"""

    def filter(self, record: logging.LogRecord) -> bool:
        return record.name == "uvicorn.access"


def log_file():
    return settings.data_dir / "logs" / "ffxivstaticparse.log"


def _value(db, key: str) -> str | None:
    if db is None:
        return None
    try:
        from ..models import AppSetting

        row = db.get(AppSetting, key)
        return row.value if row else None
    except Exception:  # 建表前调用时静默回退默认值
        return None


def _int_value(db, key: str, default: int, low: int, high: int) -> int:
    try:
        return max(low, min(int(_value(db, key) or default), high))
    except (TypeError, ValueError):
        return default


def _bool_value(db, key: str, default: bool) -> bool:
    raw = _value(db, key)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def read_log_config(db=None) -> dict:
    """读取日志配置；非法值回退默认，越界值收敛到合法区间。"""
    level = (_value(db, "log_level") or DEFAULT_LOG_LEVEL).strip().upper()
    if level not in LOG_LEVELS:
        level = DEFAULT_LOG_LEVEL
    return {
        "log_level": level,
        "log_max_mb": _int_value(db, "log_max_mb", DEFAULT_LOG_MAX_MB, 1, 100),
        "log_backup_count": _int_value(db, "log_backup_count", DEFAULT_LOG_BACKUP_COUNT, 1, 20),
        "log_access": _bool_value(db, "log_access", DEFAULT_LOG_ACCESS),
    }


def _db_config() -> dict:
    try:
        from ..core.db import SessionLocal

        with SessionLocal() as db:
            return read_log_config(db)
    except Exception:  # 首次启动表还不存在时用默认值
        return read_log_config(None)


def setup_logging() -> None:
    """安装/重建文件日志 handler；重复调用不会叠加。log_access 开启时也接管访问日志。"""
    config = _db_config()
    root = logging.getLogger()
    access_logger = logging.getLogger("uvicorn.access")
    for handler in list(root.handlers):
        if getattr(handler, _HANDLER_FLAG, False):
            root.removeHandler(handler)
            if handler in access_logger.handlers:
                access_logger.removeHandler(handler)
            try:
                handler.close()
            except Exception:  # noqa: BLE001
                pass
    for handler in list(access_logger.handlers):
        if getattr(handler, _HANDLER_FLAG, False):
            access_logger.removeHandler(handler)
    root.setLevel(getattr(logging, config["log_level"], logging.INFO))

    path = log_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler: logging.Handler = RotatingFileHandler(
            path,
            maxBytes=config["log_max_mb"] * 1024 * 1024,
            backupCount=config["log_backup_count"],
            encoding="utf-8",
        )
    except OSError:
        handler = logging.StreamHandler()
    setattr(handler, _HANDLER_FLAG, True)
    handler.setLevel(logging.NOTSET)
    handler.setFormatter(MaskingFormatter(LOG_FORMAT))
    handler.addFilter(_ComponentFilter())
    root.addHandler(handler)
    if config["log_access"]:
        # 访问日志用独立 handler + 独立过滤器（同实例无法按 logger 区分过滤）。
        access_handler: logging.Handler = RotatingFileHandler(
            path,
            maxBytes=config["log_max_mb"] * 1024 * 1024,
            backupCount=config["log_backup_count"],
            encoding="utf-8",
        )
        setattr(access_handler, _HANDLER_FLAG, True)
        access_handler.setLevel(logging.NOTSET)
        access_handler.setFormatter(MaskingFormatter(LOG_FORMAT))
        access_handler.addFilter(_AccessFilter())
        access_logger.addHandler(access_handler)
        access_logger.setLevel(logging.INFO)
        access_logger.propagate = False


def reconfigure() -> None:
    """设置变更后重建 handler（大小/备份数/等级立即生效）。"""
    setup_logging()


# ---------------------------------------------------------------- 0.2.2 看门狗
# 真机出现过「日志在重启后写过、随后长期零增长」：handler 在运行中被外部移除
# （AstrBot 与插件自身代码均无 removeHandler，凶手未定位）。看门狗每分钟
# （提醒扫描）与每次读日志（/system/logs）时检查 root 上的自家 handler，
# 失踪即重建并留一行带时间窗的 WARNING，事后可对照死亡时间窗定位凶手。

_last_seen_alive_ms: int | None = None


def file_handler_alive() -> bool:
    """root 上仍存在本插件的文件日志 handler。"""
    return any(getattr(h, _HANDLER_FLAG, False)
               for h in logging.getLogger().handlers)


def ensure_file_handler() -> bool:
    """看门狗自检：handler 失踪则重建并写留痕行；返回本次是否触发了重建。

    每次确认存活都会刷新 ``_last_seen_alive_ms``，因此留痕行能给出一个
    「最后存活 ~ 发现失踪」的时间窗（分钟级）。
    """
    global _last_seen_alive_ms
    if file_handler_alive():
        _last_seen_alive_ms = int(time.time() * 1000)
        return False
    setup_logging()
    lost_at = _last_seen_alive_ms
    _last_seen_alive_ms = int(time.time() * 1000)
    stamp = datetime.fromtimestamp(lost_at / 1000).strftime("%Y-%m-%d %H:%M:%S") \
        if lost_at else "未知"
    logging.getLogger("ffxivsp.watchdog").warning(
        "日志文件 handler 曾在 %s 之后被移除（凶手未定位），已自动重建；"
        "若反复出现请对照该时间窗排查当时的操作", stamp)
    return True


def read_entries(limit: int = 200, level: str | None = None, q: str | None = None) -> list[dict]:
    """读取当前日志与 .1 备份，解析成结构化行；新的在后。"""
    path = log_file()
    paths = [path.with_name(path.name + ".1"), path]
    entries: list[dict] = []
    for one in paths:
        if not one.exists():
            continue
        try:
            with one.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.rstrip("\n")
                    match = _LINE_RE.match(line)
                    if match:
                        entries.append({
                            "time": match.group("time"),
                            "level": match.group("level"),
                            "module": match.group("module").strip(),
                            "message": match.group("message"),
                        })
                    elif entries and line:
                        # 异常栈等多行日志续接到上一条
                        entries[-1]["message"] += "\n" + line
        except OSError:
            continue

    if level:
        wanted = level.strip().upper()
        if wanted in _LEVEL_ORDER:
            threshold = _LEVEL_ORDER[wanted]
            entries = [e for e in entries if _LEVEL_ORDER.get(e["level"].upper(), 0) >= threshold]
        elif wanted:
            entries = [e for e in entries if e["level"].upper() == wanted]
    if q:
        needle = q.strip().lower()
        if needle:
            entries = [e for e in entries
                       if needle in e["message"].lower() or needle in e["module"].lower()]

    limit = max(1, min(int(limit), 1000))
    return entries[-limit:]
