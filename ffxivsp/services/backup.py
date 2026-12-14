"""实例间数据备份与恢复。

- 全量备份：所有项目 + 系统设置（``app_setting``，但不含管理员口令哈希）。
- 分项目备份：单个项目及其全部关联数据 + 该项目级偏好（``app_setting`` 里
  ``*_{project_id}`` 的键），不包含任何全局系统设置。

备份是纯 JSON：``{"app": "ffxivstaticparse", "kind": "full"|"project",
"version": 1, "tables": {表名: [{列: 值}, ...]}}``。恢复时全量备份清空重灌，
分项目备份重新分配 id 后插入为一个新项目，避免与目标实例冲突。
"""

from __future__ import annotations

from sqlalchemy import func, insert, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.schema import Table

from ..core.db import Base
from ..models import AppSetting, Project, now_ms

BACKUP_APP = "ffxivstaticparse"
BACKUP_VERSION = 1
EXCLUDE_FULL_SETTING_KEYS = {"admin_password_hash"}


def _tables() -> list[Table]:
    return list(Base.metadata.sorted_tables)


def _by_name(name: str) -> Table:
    for table in _tables():
        if table.name == name:
            return table
    raise KeyError(name)


def _rows(db: Session, table: Table) -> list[dict]:
    return [dict(row._mapping) for row in db.execute(select(table))]


def _rows_where(db: Session, table: Table, condition) -> list[dict]:
    return [dict(row._mapping) for row in db.execute(select(table).where(condition))]


def _rows_by_fk(db: Session, table: Table, selected_ids: dict[str, set[int]]) -> list[dict]:
    """按外键链选择属于已选中父表的行（用于没有 project_id 的间接表）。"""
    conditions = []
    for fk in table.foreign_keys:
        parent = fk.column.table.name
        if parent in selected_ids and fk.parent.name in table.columns:
            ids = selected_ids[parent]
            if ids:
                conditions.append(table.c[fk.parent.name].in_(sorted(ids)))
    if not conditions:
        return []
    return _rows_where(db, table, or_(*conditions))


def dump_full(db: Session) -> dict:
    payload_tables: dict[str, list[dict]] = {}
    for table in _tables():
        rows = _rows(db, table)
        if table.name == "app_setting":
            rows = [row for row in rows if row.get("key") not in EXCLUDE_FULL_SETTING_KEYS]
        if rows:
            payload_tables[table.name] = rows
    return {
        "app": BACKUP_APP, "kind": "full", "version": BACKUP_VERSION,
        "created_at": now_ms(), "tables": payload_tables,
    }


def dump_project(db: Session, project_id: int) -> dict:
    project = db.get(Project, project_id)
    if not project:
        raise ValueError("项目不存在")

    payload_tables: dict[str, list[dict]] = {}
    selected_ids: dict[str, set[int]] = {}

    project_table = _by_name("project")
    project_rows = _rows_where(db, project_table, project_table.c.id == project_id)
    payload_tables["project"] = project_rows
    selected_ids["project"] = {project_id}

    for table in _tables():
        name = table.name
        if name in ("project", "team", "audit_log", "app_setting"):
            continue
        if "project_id" in table.columns:
            rows = _rows_where(db, table, table.c.project_id == project_id)
        else:
            rows = _rows_by_fk(db, table, selected_ids)
        if not rows:
            continue
        payload_tables[name] = rows
        if "id" in table.columns:
            selected_ids[name] = {row["id"] for row in rows if row.get("id") is not None}

    # 项目级偏好：只带该项目的键，全局系统设置不放进来。
    settings_table = _by_name("app_setting")
    prefs = [row for row in _rows(db, settings_table)
             if str(row.get("key", "")).endswith(f"_{project_id}")]
    if prefs:
        payload_tables["app_setting"] = prefs

    return {
        "app": BACKUP_APP, "kind": "project", "version": BACKUP_VERSION,
        "created_at": now_ms(), "source_project_id": project_id,
        "tables": payload_tables,
    }


def _validate(payload: dict) -> None:
    if not isinstance(payload, dict) or payload.get("app") != BACKUP_APP:
        raise ValueError("不是本工具的备份文件")
    if payload.get("kind") not in ("full", "project"):
        raise ValueError("备份类型无效")
    if not isinstance(payload.get("tables"), dict):
        raise ValueError("备份缺少数据表")


def restore(db: Session, payload: dict) -> dict:
    _validate(payload)
    if payload["kind"] == "full":
        return _restore_full(db, payload)
    return _restore_project(db, payload)


def _restore_full(db: Session, payload: dict) -> dict:
    tables = _tables()
    # 保留目标实例自己的管理员口令（备份里本来就不含）。
    admin_hash = db.get(AppSetting, "admin_password_hash")
    keep_hash = admin_hash.value if admin_hash else None

    for table in reversed(tables):
        db.execute(table.delete())
    db.flush()

    payload_tables: dict[str, list[dict]] = payload.get("tables", {})
    for table in tables:
        rows = payload_tables.get(table.name)
        if rows:
            db.execute(insert(table), rows)
    db.flush()

    if keep_hash:
        row = db.get(AppSetting, "admin_password_hash")
        if row:
            row.value = keep_hash
        else:
            db.add(AppSetting(key="admin_password_hash", value=keep_hash, updated_at=now_ms()))
    db.commit()
    projects = db.scalar(select(func.count()).select_from(Project)) or 0
    return {"kind": "full", "projects": int(projects)}


def _fk_targets() -> dict[str, dict[str, str]]:
    """{表名: {本表外键列: 被引用表名}}。"""
    targets: dict[str, dict[str, str]] = {}
    for table in _tables():
        mapping: dict[str, str] = {}
        for fk in table.foreign_keys:
            mapping[fk.parent.name] = fk.column.table.name
        targets[table.name] = mapping
    return targets


def _restore_project(db: Session, payload: dict) -> dict:
    tables = {table.name: table for table in _tables()}
    raw: dict[str, list[dict]] = payload.get("tables", {})
    source_project_id = payload.get("source_project_id")

    # 1) 给每个含 id 的表重新分配 id（从目标表当前最大值继续）。
    remap: dict[str, dict[int, int]] = {}
    max_ids: dict[str, int] = {}
    for name, rows in raw.items():
        table = tables.get(name)
        if table is None or "id" not in table.columns:
            continue
        max_ids[name] = int(db.scalar(select(func.max(table.c.id))) or 0)
    for name, rows in raw.items():
        table = tables.get(name)
        if table is None or "id" not in table.columns:
            continue
        current = max_ids[name]
        mapping: dict[int, int] = {}
        for row in rows:
            old = row.get("id")
            if old is None:
                continue
            current += 1
            mapping[int(old)] = current
        remap[name] = mapping

    fk_targets = _fk_targets()

    # 2) 重写 id 与外键列，生成新行。
    new_rows: dict[str, list[dict]] = {}
    for name, rows in raw.items():
        table = tables.get(name)
        if table is None:
            continue
        targets = fk_targets.get(name, {})
        mapped: list[dict] = []
        for row in rows:
            item = dict(row)
            if "id" in item and item.get("id") is not None:
                new_id = remap.get(name, {}).get(int(item["id"]))
                if new_id is not None:
                    item["id"] = new_id
            for column, ref_table in targets.items():
                value = item.get(column)
                if value is None:
                    continue
                ref = remap.get(ref_table)
                if ref and int(value) in ref:
                    item[column] = ref[int(value)]
                else:
                    # 引用目标不在备份里（不应发生），断开外键。
                    item[column] = None
            mapped.append(item)
        new_rows[name] = mapped

    # 3) 项目偏好键把旧项目 id 后缀换成新项目 id。
    new_project_id = None
    if source_project_id is not None and "project" in remap:
        new_project_id = remap["project"].get(int(source_project_id))
    if new_project_id is not None and "app_setting" in new_rows:
        rewritten = []
        for row in new_rows["app_setting"]:
            key = str(row.get("key", ""))
            if key.endswith(f"_{source_project_id}"):
                row = dict(row)
                row["key"] = f"{key[: -len(str(source_project_id))]}{new_project_id}"
            rewritten.append(row)
        new_rows["app_setting"] = rewritten

    # 4) 按依赖顺序插入。
    for table in _tables():
        rows = new_rows.get(table.name)
        if rows:
            db.execute(insert(table), rows)
    db.flush()
    db.commit()
    return {"kind": "project", "project_id": new_project_id}
