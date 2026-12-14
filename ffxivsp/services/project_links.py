"""0.6.0 看板：项目自定义链接（攻略 / 视频 / 文档等）。

纯服务层：负责入参清洗、单项目条数上限与排序，不提交事务（由 API 层统一
``audit`` + ``db.commit()``）。链接文本 1–60 字符；地址只允许 http/https，
省略 scheme 时自动补 ``https://``，最长 500 字符。
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import ProjectLink, now_ms

MAX_LINKS = 30
LABEL_MAX = 60
URL_MAX = 500

_SCHEME_RE = re.compile(r"^(?P<scheme>[A-Za-z][A-Za-z0-9+.\-]*):")
_URL_ERROR = "链接需要是 http(s) 地址"


def normalize_label(value: str) -> str:
    """去首尾空白并校验长度；空文本抛 ValueError。"""
    text = str(value or "").strip()
    if not text:
        raise ValueError("链接文本不能为空")
    if len(text) > LABEL_MAX:
        raise ValueError(f"链接文本最多 {LABEL_MAX} 个字符")
    return text


def normalize_url(value: str) -> str:
    """规范化链接地址：补 scheme、只允许 http/https、最长 500 字符。"""
    text = str(value or "").strip()
    if not text:
        raise ValueError(_URL_ERROR)
    # 协议相对地址（//host/path）按 https 处理。
    if text.startswith("//"):
        text = "https:" + text
    match = _SCHEME_RE.match(text)
    if match is not None and text[match.end():][:1].isdigit():
        # "example.com:8080/path"：冒号后是端口，按 host:port 处理，不是 scheme。
        match = None
    if match is None:
        text = "https://" + text
    else:
        scheme = match.group("scheme").lower()
        if scheme not in ("http", "https"):
            raise ValueError(_URL_ERROR)
        # 明确写了 http(s) 但漏掉 // 的也补齐。
        rest = text[match.end():]
        if not rest.startswith("//"):
            text = f"{scheme}://{rest.lstrip('/')}"
    if len(text) > URL_MAX:
        raise ValueError(f"链接地址最多 {URL_MAX} 个字符")
    parsed = urlsplit(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(_URL_ERROR)
    return text


def list_links(db: Session, project_id: int) -> list[ProjectLink]:
    """项目全部链接，按 ``sort_order`` / ``id`` 升序。"""
    return list(db.scalars(select(ProjectLink).where(
        ProjectLink.project_id == int(project_id),
    ).order_by(ProjectLink.sort_order, ProjectLink.id)))


def create_link(db: Session, project_id: int, label: str, url: str) -> ProjectLink:
    """新增一条链接并 flush；条数超过 30 抛 ValueError。"""
    clean_label = normalize_label(label)
    clean_url = normalize_url(url)
    pid = int(project_id)
    total = int(db.scalar(select(func.count()).select_from(ProjectLink).where(
        ProjectLink.project_id == pid)) or 0)
    if total >= MAX_LINKS:
        raise ValueError(f"自定义链接最多 {MAX_LINKS} 条")
    current_max = db.scalar(select(func.max(ProjectLink.sort_order)).where(
        ProjectLink.project_id == pid))
    row = ProjectLink(
        project_id=pid,
        label=clean_label,
        url=clean_url,
        # 第一条 = 0；之后追加到当前最大值 +1。
        sort_order=int(current_max if current_max is not None else -1) + 1,
        created_at=now_ms(),
    )
    db.add(row)
    db.flush()
    return row


def delete_link(db: Session, project_id: int, link_id: int) -> None:
    """删除项目内一条链接；不存在或不属于该项目抛 LookupError。"""
    row = db.scalar(select(ProjectLink).where(
        ProjectLink.id == int(link_id),
        ProjectLink.project_id == int(project_id),
    ))
    if row is None:
        raise LookupError("链接不存在")
    db.delete(row)
    db.flush()
