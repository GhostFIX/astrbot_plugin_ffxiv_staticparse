"""迁移验证：旧版（无 pid 列）数据库 → 插件形态。

本机没有含真实项目的 0.2.0 库，因此合成一个「旧 schema」库验证迁移链路：
1. 用当前 models 建库并写入项目数据；
2. 用 db._rebuild_dropping_columns 去掉 pid 列，模拟 0.2.0 旧库；
3. init_db 应自动补列并回填 pid（唯一、8 位格式）；
4. 再走一遍备份导出 / 恢复链路，验证前端「恢复备份」路径。

运行：FFXIVSP_SMOKE_DIR=<可写目录> python scripts/smoke_migration.py
"""

import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

base = Path(os.environ.get("FFXIVSP_SMOKE_DIR") or ".").resolve()
work = base / "smoke-migration"
shutil.rmtree(work, ignore_errors=True)
(work / "instance").mkdir(parents=True, exist_ok=True)

from ffxivsp.core import config  # noqa: E402

config.configure(data_dir=str(work / "instance"), watch_interval_minutes=0)

from sqlalchemy import inspect, select  # noqa: E402

from ffxivsp.core.db import (  # noqa: E402
    Base, SessionLocal, _rebuild_dropping_columns, engine, init_db,
)
from ffxivsp.models import Project  # noqa: E402  确保模型注册

# ---------- 造一个带数据的「旧 schema」库 ----------
# 注意：db._rebuild_dropping_columns 是把表收敛到「模型当前 schema」，
# 不能用来模拟旧表；这里直接改写 sqlite 的 CREATE TABLE SQL 去掉 pid 列。
Base.metadata.create_all(bind=engine)
import sqlite3

db_path = work / "instance" / "ffxivstaticparse.db"
con = sqlite3.connect(str(db_path))
ddl = con.execute(
    "SELECT sql FROM sqlite_master WHERE type='table' AND name='project'").fetchone()[0]
legacy_ddl = ddl.replace('"pid" VARCHAR(16),', '').replace('pid VARCHAR(16),', '')
assert legacy_ddl != ddl, "未能从 DDL 中剔除 pid 列"
con.execute("DROP TABLE project")
con.execute(legacy_ddl)
import time

now_ms = int(time.time() * 1000)
for name in ("合成队甲", "合成队乙", "合成队丙"):
    con.execute(
        "INSERT INTO project (name, content_type, day_offset, status, access_mode,"
        " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (name, "ultimate", 1, "progging", "public", now_ms, now_ms))
con.commit()
con.close()
engine.dispose()

cols = [c["name"] for c in inspect(engine).get_columns("project")]
assert "pid" not in cols
print("[setup] 旧 schema 就绪（project 表无 pid 列），含 3 个合成项目")

# ---------- 路径 1：直接升级 ----------
init_db()
with SessionLocal() as db:
    projects = list(db.scalars(select(Project).order_by(Project.id)))
    print(f"[upgrade] 项目数：{len(projects)}")
    for row in projects:
        print(f"[upgrade]   id={row.id} name={row.name!r} pid={row.pid}")
    assert len(projects) == 3, "项目数不对"
    assert all(p.pid and len(p.pid) == 9 for p in projects), "pid 回填不完整"
    pid_set = {p.pid.upper() for p in projects}
    assert len(pid_set) == len(projects), "pid 重复"
indexes = {i["name"] for i in inspect(engine).get_indexes("project")}
assert "ux_project_pid" in indexes
print("[upgrade] 唯一索引 ux_project_pid 存在")

# 幂等：再跑一次 init_db 不应变化
init_db()
with SessionLocal() as db:
    pids_again = [p.pid for p in db.scalars(select(Project))]
assert set(pids_again) == {p.pid for p in projects}, "重复 init_db 改变了 pid"
print("[upgrade] init_db 幂等")

# ---------- 路径 2：备份恢复链路 ----------
from fastapi.testclient import TestClient  # noqa: E402

from ffxivsp.main import app  # noqa: E402

with TestClient(app) as client:
    backup = client.get("/api/v1/admin/backup/full")
    assert backup.status_code == 200, backup.text[:200]
    payload = backup.json()
    table_rows = (payload.get("tables") or {}).get("project") or []
    project_count = len(table_rows)
    print(f"[restore] 备份导出 ok：projects={project_count}")

    restored = client.post("/api/v1/admin/backup/restore", json=payload)
    assert restored.status_code == 200, restored.text[:300]
    restore_info = restored.json()
    print(f"[restore] restore 接口：{restored.text[:200]}")
    assert restore_info.get("projects") == project_count

with SessionLocal() as db:
    projects2 = list(db.scalars(select(Project).order_by(Project.id)))
    for row in projects2:
        print(f"[restore]   id={row.id} name={row.name!r} pid={row.pid}")
    assert len(projects2) == project_count, "恢复后项目数不一致"
    assert all(p.pid for p in projects2), "恢复后 pid 缺失"

print("MIGRATION_SMOKE_OK")
shutil.rmtree(work, ignore_errors=True)

