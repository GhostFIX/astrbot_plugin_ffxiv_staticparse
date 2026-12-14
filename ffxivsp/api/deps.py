"""路由依赖：数据库会话、管理员模式标记、审计写入。

AstrBot 插件形态：移除全部鉴权。内嵌实例只绑定 127.0.0.1，能访问页面
即视为已通过 AstrBot 管理面板登录，因此 is_admin 恒为真、项目访问校验
全部放行。依赖函数保留原签名，调用方（路由）无需改动。
"""

from __future__ import annotations

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from ..core.db import get_db
from ..models import AuditLog
from ..models import now_ms
from ..services.lifecycle import READ_ONLY_MESSAGE, is_project_ended


# 0.2.0-beta4：管理员会话版本（历史字段；插件形态下鉴权已移除，仅作占位）。
ADMIN_SESSION_VERSION_KEY = "admin_session_version"


def admin_session_version(db: Session) -> int:
    return 0


def is_admin(request: Request, db: Session) -> bool:
    """插件形态：恒为管理员。request/db 参数保留以兼容既有调用。"""
    return True


def current_admin(request: Request, db: Session = Depends(get_db)) -> bool:
    if not is_admin(request, db):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="需要管理员登录")
    return True


def audit(db: Session, action: str, target_type: str | None = None, target_id: int | None = None,
          detail: str | None = None, actor_type: str = "admin", actor_id: int | None = None) -> None:
    db.add(AuditLog(actor_type=actor_type, actor_id=actor_id, action=action,
                    target_type=target_type, target_id=target_id, detail_json=detail,
                    created_at=now_ms()))


def project_or_404(db: Session, project_id: int):
    from ..models import Project

    project = db.get(Project, project_id)
    if not project:
        raise HTTPException(status_code=404, detail="项目不存在")
    return project


def project_by_pid_or_404(db: Session, pid: str):
    """按对外随机 pid 解析项目（机器人命令使用），大小写不敏感。"""
    from ..models import Project
    from sqlalchemy import select, func

    normalized = str(pid or "").strip().upper()
    if not normalized:
        raise HTTPException(status_code=404, detail="项目不存在")
    project = db.scalar(select(Project).where(func.upper(Project.pid) == normalized))
    if not project:
        raise HTTPException(status_code=404, detail="项目不存在")
    return project


def ensure_project_writable(db: Session, project_id: int) -> None:
    """固定队结束（归档）后项目只读，所有写接口统一返回 409。"""
    if is_project_ended(db, project_id):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=READ_ONLY_MESSAGE)


def ensure_project_access(request: Request, db: Session, project) -> None:
    """插件形态：鉴权已移除，一律放行。"""
    return None


def ensure_project_or_admin(request: Request, db: Session, project) -> None:
    """插件形态：一律放行。"""
    return None
