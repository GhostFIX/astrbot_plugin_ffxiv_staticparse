"""冒烟：新库建表 + 建项目（自动 pid）+ 老库迁移回填 pid。

运行：FFXIVSP_SMOKE_DIR=<可写目录> python scripts/smoke_backend.py
（venv 解释器在新工作区无写权限，临时目录需指向其可写位置。）
"""
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ffxivsp.core import config

base = Path(os.environ.get("FFXIVSP_SMOKE_DIR") or ".").resolve()
tmp = base / "smoke-data"
shutil.rmtree(tmp, ignore_errors=True)
tmp.mkdir(parents=True, exist_ok=True)
config.configure(data_dir=str(tmp))

from sqlalchemy import select  # noqa: E402

from ffxivsp.core.db import SessionLocal, init_db, engine  # noqa: E402
from ffxivsp.models import Project  # noqa: E402
from ffxivsp.services.pidgen import generate_unique_pid  # noqa: E402

init_db()
with SessionLocal() as db:
    p1 = Project(name="测试队甲", content_type="ultimate")
    db.add(p1)
    db.flush()
    p1.pid = generate_unique_pid(db)
    p2 = Project(name="测试队乙", content_type="savage", pid=generate_unique_pid(db))
    db.add(p2)
    db.commit()
    rows = list(db.scalars(select(Project).order_by(Project.id)))
    for row in rows:
        print("project:", row.id, row.name, row.pid)
    assert all(r.pid and len(r.pid) == 9 for r in rows), "pid 格式错误"

# 模拟老库：删掉 pid 列数据，重跑迁移应回填
with engine.begin() as conn:
    conn.exec_driver_sql("UPDATE project SET pid = NULL")
init_db()
with SessionLocal() as db:
    rows = list(db.scalars(select(Project).order_by(Project.id)))
    for row in rows:
        print("backfilled:", row.id, row.pid)
    assert all(r.pid for r in rows), "回填失败"

# 唯一索引存在
from sqlalchemy import inspect  # noqa: E402

indexes = {i["name"] for i in inspect(engine).get_indexes("project")}
print("indexes:", sorted(indexes))
assert "ux_project_pid" in indexes
print("SMOKE_OK")
shutil.rmtree(base / "smoke-data", ignore_errors=True)
