"""管理员接口（AstrBot 插件形态）。

鉴权已整体移除：任何能访问内嵌实例（127.0.0.1 + AstrBot 管理面板）的人都是
管理员。登录 / 登出 / 改口令保留为无害的兼容空操作，前端无需改动即可直接进入
管理模式；系统设置（FFLogs 凭据、日志配置等）仍然有效。
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..core.db import get_db
from ..models import AppSetting
from ..models import now_ms
from ..schemas import LoginIn, MeOut, SettingsIn, SettingsOut
from ..services import applog
from ..services.prefs import (
    get_preview_concurrency, set_preview_concurrency,
)
from .deps import audit

router = APIRouter(prefix="/admin", tags=["admin"])


@router.post("/login", response_model=MeOut)
def login(body: LoginIn, db: Session = Depends(get_db)) -> MeOut:
    """兼容空操作：插件形态恒为管理员，登录直接成功。"""
    row = db.get(AppSetting, "admin_last_login")
    if row:
        row.value = str(now_ms())
    else:
        db.add(AppSetting(key="admin_last_login", value=str(now_ms()), updated_at=now_ms()))
    db.commit()
    return MeOut(authenticated=True, role="admin")


@router.post("/logout", response_model=MeOut)
def logout() -> MeOut:
    """兼容空操作：没有会话可销毁。"""
    return MeOut(authenticated=True, role="admin")


@router.get("/me", response_model=MeOut)
def me() -> MeOut:
    return MeOut(authenticated=True, role="admin")


@router.post("/password")
def change_password(body: LoginIn, db: Session = Depends(get_db)) -> dict:
    """插件形态不修改任何口令，仅记录审计；返回结构与旧版兼容。"""
    audit(db, "admin.password", "admin", detail="ignored_in_plugin_mode")
    db.commit()
    return {
        "ok": True,
        "sessions_invalidated": False,
        "cookie_cleared": False,
        "reauth_required": False,
        "session_version": 0,
    }


@router.get("/settings", response_model=SettingsOut)
def get_settings(db: Session = Depends(get_db)) -> SettingsOut:
    from ..core.config import settings as runtime_settings

    def value(key: str, default: str = "") -> str:
        row = db.get(AppSetting, key)
        return row.value if row else default

    def int_value(key: str, default: int) -> int:
        try:
            return max(0, min(int(value(key, str(default))), 10000))
        except (TypeError, ValueError):
            return default

    db_id = value("fflogs_client_id")
    db_secret = value("fflogs_client_secret")
    db_host = value("fflogs_host")
    client_id = db_id or runtime_settings.fflogs_client_id
    secret = db_secret or runtime_settings.fflogs_client_secret
    host = db_host or runtime_settings.fflogs_host
    log_config = applog.read_log_config(db)
    return SettingsOut(
        fflogs_client_id=client_id, fflogs_host=host,
        secret_set=bool(secret), fflogs_client_secret_set=bool(secret),
        source="db" if db_id else "env",
        points_warn=int_value("points_warn", 200),
        points_danger=int_value("points_danger", 50),
        preview_concurrency=get_preview_concurrency(db),
        **log_config,
    )


@router.put("/settings", response_model=SettingsOut)
def put_settings(body: SettingsIn, db: Session = Depends(get_db)) -> SettingsOut:
    def upsert(key: str, val: str) -> None:
        row = db.get(AppSetting, key)
        if row:
            row.value = val
            row.updated_at = now_ms()
        else:
            db.add(AppSetting(key=key, value=val, updated_at=now_ms()))

    if body.fflogs_client_id is not None:
        upsert("fflogs_client_id", body.fflogs_client_id.strip())
    if body.fflogs_client_secret:
        upsert("fflogs_client_secret", body.fflogs_client_secret.strip())
    if body.fflogs_host:
        upsert("fflogs_host", body.fflogs_host.strip())
    if body.points_warn is not None:
        upsert("points_warn", str(body.points_warn))
    if body.points_danger is not None:
        upsert("points_danger", str(body.points_danger))
    if body.log_level is not None:
        upsert("log_level", body.log_level)
    if body.log_max_mb is not None:
        upsert("log_max_mb", str(body.log_max_mb))
    if body.log_backup_count is not None:
        upsert("log_backup_count", str(body.log_backup_count))
    if body.log_access is not None:
        upsert("log_access", "1" if body.log_access else "0")
    if body.preview_concurrency is not None:
        set_preview_concurrency(db, body.preview_concurrency)

    log_changed = any(getattr(body, field) is not None for field in (
        "log_level", "log_max_mb", "log_backup_count", "log_access",
    ))
    db.commit()
    if body.log_level is not None:
        logging.getLogger().setLevel(body.log_level)
    if log_changed:
        applog.reconfigure()
    return get_settings(db)
