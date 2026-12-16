"""数据库连接与建表。SQLite 打开 WAL 与外键；新库直接 ``create_all``。"""

from __future__ import annotations

import logging
from typing import Generator

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import settings

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    pass


_connect_args = {"check_same_thread": False} if settings.is_sqlite else {}
engine = create_engine(settings.database_url, connect_args=_connect_args, pool_pre_ping=True)


if settings.is_sqlite:

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):  # pragma: no cover - 连接级副作用
        cur = dbapi_connection.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def _drop_table(target: Engine, name: str) -> None:
    if name in inspect(target).get_table_names():
        with target.begin() as connection:
            connection.execute(text(f"DROP TABLE IF EXISTS {name}"))


def _rebuild_dropping_columns(target: Engine, table_name: str,
                              drop_columns: set[str], *, force: bool = False) -> None:
    """一次性清理：重建表去掉已下线列（SQLite，无需旧版兼容）。

    ``create_all`` 只会建表、不会删列；这里对已有库做破坏性收敛。列不存在时是空操作。
    ``force=True`` 时即便没有列要删也重建（用于放宽列约束等场景）。
    """
    inspector = inspect(target)
    if table_name not in inspector.get_table_names():
        return
    existing = {column["name"] for column in inspector.get_columns(table_name)}
    if not force and not (drop_columns & existing):
        return

    from sqlalchemy.schema import CreateIndex, CreateTable

    table = next(t for t in Base.metadata.sorted_tables if t.name == table_name)
    keep = [column for column in table.columns.keys() if column in existing]

    raw = target.raw_connection()
    cursor = raw.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=OFF")
        cursor.execute("BEGIN")
        rows = cursor.execute(
            f"SELECT {', '.join(keep)} FROM {table_name}").fetchall()
        cursor.execute(f"DROP TABLE {table_name}")
        cursor.execute(str(CreateTable(table).compile(dialect=target.dialect)))
        for index in table.indexes:
            cursor.execute(str(CreateIndex(index).compile(dialect=target.dialect)))
        placeholders = ", ".join("?" for _ in keep)
        cursor.executemany(
            f"INSERT INTO {table_name} ({', '.join(keep)}) VALUES ({placeholders})",
            rows)
        cursor.execute("COMMIT")
        logger.info("数据库清理：%s 去掉列 %s", table_name, ", ".join(sorted(drop_columns & existing)))
    except Exception:
        try:
            cursor.execute("ROLLBACK")
        except Exception:  # pragma: no cover - 连接已坏
            pass
        raise
    finally:
        cursor.execute("PRAGMA foreign_keys=ON")
        raw.close()


def _cleanup_legacy_schema(target: Engine) -> None:
    """清理已下线的遗留表 / 列（非 SQLite 跳过）。"""
    if target.dialect.name != "sqlite":
        return
    _rebuild_dropping_columns(target, "project", {"team_id"})
    _rebuild_dropping_columns(target, "roster_assignment", {"identity_id"})
    _rebuild_dropping_columns(target, "occurrence_attendance", {"identity_id"})
    _rebuild_dropping_columns(target, "fight_position_override", {"identity_id"})
    _rebuild_dropping_columns(target, "schedule_version_rule", {"grace_minutes"})
    _rebuild_dropping_columns(target, "schedule_occurrence", {"rule_id"})
    for legacy_table in ("team", "project_roster", "roster_identity", "roster_tenure",
                         "schedule_rule", "occurrence_lock", "share_link"):
        _drop_table(target, legacy_table)


def _backfill_clear_snapshots(target: Engine) -> None:
    """给有击杀、但还没写快照的项目补一份冻结快照（幂等派生数据）。"""
    from ..services.clear_snapshot import backfill_clear_snapshots

    with Session(target) as db:
        try:
            backfill_clear_snapshots(db)
        except Exception:  # noqa: BLE001 - 派生数据迁移失败不应阻断启动
            db.rollback()
            logger.exception("过本快照回填失败；已回滚，不影响已有数据")


def _migrate_project_pid(target: Engine) -> None:
    """AstrBot 插件形态：project 表补 ``pid`` 列并为存量项目生成随机 ID。

    新增列不能用 create_all 覆盖已有库，这里显式 ALTER + 回填 + 唯一索引；
    幂等，可重复执行。
    """
    if target.dialect.name != "sqlite":
        return
    inspector = inspect(target)
    if "project" not in inspector.get_table_names():
        return
    existing = {column["name"] for column in inspector.get_columns("project")}
    if "pid" not in existing:
        with target.begin() as connection:
            connection.execute(text("ALTER TABLE project ADD COLUMN pid VARCHAR(16)"))

    from sqlalchemy import func, select

    from ..models import Project
    from ..services.pidgen import generate_unique_pid

    with Session(target) as db:
        rows = list(db.scalars(select(Project).where(Project.pid.is_(None))))
        for row in rows:
            row.pid = generate_unique_pid(db)
            db.add(row)
        if rows:
            db.commit()
            logger.info("项目随机 ID 回填：%d 个项目", len(rows))

    indexes = {index["name"] for index in inspect(target).get_indexes("project")}
    if "ux_project_pid" not in indexes:
        with target.begin() as connection:
            connection.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS ux_project_pid "
                "ON project (pid)"))


def _relax_schedule_version_start(target: Engine) -> None:
    """``schedule_version.starts_on`` 允许为空（0.2.0-astrbot：空 = 自最初生效）。

    新库由 ``create_all`` 直接建为可空；旧库的 NOT NULL 约束只能重建表去掉。
    """
    if target.dialect.name != "sqlite":
        return
    inspector = inspect(target)
    if "schedule_version" not in inspector.get_table_names():
        return
    column = next((c for c in inspector.get_columns("schedule_version")
                   if c["name"] == "starts_on"), None)
    if column is None or column["nullable"]:
        return
    _rebuild_dropping_columns(target, "schedule_version", set(), force=True)
    logger.info("数据库迁移：schedule_version.starts_on 已允许为空")


def init_db() -> None:
    from .. import models  # noqa: F401  确保模型已注册

    Base.metadata.create_all(bind=engine)
    _cleanup_legacy_schema(engine)
    _migrate_project_pid(engine)
    _relax_schedule_version_start(engine)
    _backfill_clear_snapshots(engine)
    _drop_legacy_casts_cache(engine)


def _drop_legacy_casts_cache(target: Engine) -> None:
    """清除 v4 及更早的施法缓存，让施法数据从零开始（v5 downtime 口径）。

    v5 在 v4 事件流之上新增 ``__down`` / ``__uta``（无敌窗与无法行动窗），
    旧缓存缺这两个字段、分母口径不同，无法升级只能重拉；启动时统一清空
    避免旧数据半新半旧，也避免打开 DPS 页时自动触发补拉。
    幂等：只影响带 ``"__v":N``（N<5）的行，v5 / 空串行不动。
    """
    if target.dialect.name != "sqlite":
        return
    inspector = inspect(target)
    if "fight_phase_dps" not in inspector.get_table_names():
        return
    with target.begin() as connection:
        result = connection.execute(text(
            "UPDATE fight_phase_dps SET casts_json = '' "
            "WHERE casts_json != '' "
            "AND instr(casts_json, '\"__v\"\\:5') = 0"))
    if result.rowcount:
        logger.info("数据库迁移：已清除 %d 行 v4 及更早施法缓存（v5 重拉）",
                    result.rowcount)
