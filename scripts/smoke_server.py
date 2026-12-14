"""冒烟：内嵌 FastAPI 实例整体启动 + 关键端点 + 出图页静态服务。

运行：FFXIVSP_SMOKE_DIR=<可写目录> python scripts/smoke_server.py
"""

import json
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ffxivsp.core import config  # noqa: E402

base = Path(os.environ.get("FFXIVSP_SMOKE_DIR") or ".").resolve()
data_dir = base / "smoke-server-data"
shutil.rmtree(data_dir, ignore_errors=True)
data_dir.mkdir(parents=True, exist_ok=True)
config.configure(data_dir=str(data_dir), watch_interval_minutes=0)

from fastapi.testclient import TestClient  # noqa: E402

from ffxivsp.main import app  # noqa: E402


def check(name, condition, extra=""):
    status = "ok" if condition else "FAIL"
    print(f"[{status}] {name} {extra}")
    if not condition:
        raise SystemExit(f"check failed: {name}")


with TestClient(app) as client:
    health = client.get("/api/v1/health").json()
    check("health", health.get("ok") and health.get("guest_only") is False, json.dumps(health))

    me = client.get("/api/v1/admin/me").json()
    check("admin/me 恒为管理员", me.get("authenticated") is True and me.get("role") == "admin")

    login = client.post("/api/v1/admin/login", json={"password": "whatever"}).json()
    check("login 空操作成功", login.get("authenticated") is True)

    created = client.post("/api/v1/projects", json={"name": "冒烟队", "content_type": "ultimate"})
    check("创建项目 201", created.status_code == 201, created.text[:200])
    project = created.json()
    check("pid 存在且格式正确", project.get("pid") and len(project["pid"]) == 9, project.get("pid"))

    projects = client.get("/api/v1/projects").json()
    check("项目列表含 pid", projects and projects[0].get("pid"))

    pid_upper = project["pid"].upper()
    detail = client.get(f"/api/v1/projects/{project['id']}").json()
    check("项目详情无鉴权可读", detail.get("name") == "冒烟队")

    summary = client.get(f"/api/v1/projects/{project['id']}/summary")
    check("summary", summary.status_code == 200, summary.text[:120])

    occ = client.get(f"/api/v1/projects/{project['id']}/occurrences?start=0&end=9999999999999")
    check("occurrences", occ.status_code == 200, occ.text[:120])

    unlock = client.post(f"/api/v1/projects/{project['id']}/access", json={"password": "x"})
    check("access 解锁空操作", unlock.status_code == 200, unlock.text[:120])

    help_page = client.get("/render/help.html")
    check("help.html 可访问", help_page.status_code == 200 and "命令一览" in help_page.text)

    intro = client.get(f"/render/intro.html?project={project['id']}")
    check("intro.html 可访问", intro.status_code == 200)

    overview = client.get(f"/render/overview.html?project={project['id']}")
    check("overview.html 可访问", overview.status_code == 200)

    dps_page = client.get(f"/render/dps.html?project={project['id']}&metric=ndps")
    check("dps.html 可访问", dps_page.status_code == 200)

    schedule_page = client.get(f"/render/schedule.html?project={project['id']}")
    check("schedule.html 可访问", schedule_page.status_code == 200)

    progress_page = client.get(f"/render/progress.html?project={project['id']}&range=all")
    check("progress.html 可访问", progress_page.status_code == 200)

    index = client.get("/")
    check("前端 index", index.status_code == 200 and "app.js" in index.text)

    ui_js = client.get("/static/js/ui.js")
    charts_js = client.get("/static/js/charts.js")
    check("静态 js 可访问", ui_js.status_code == 200 and charts_js.status_code == 200)

    render_common = client.get("/render/_common.js")
    check("_common.js 可访问", render_common.status_code == 200)

print("SERVER_SMOKE_OK")
shutil.rmtree(data_dir, ignore_errors=True)
