"""后台任务注册表：报告导入等耗时操作放到线程里，前端轮询进度。

0.4.0 起只保留报告导入与名册拉取任务；不存在任何 DPS 拉取任务。
"""

from __future__ import annotations

import threading
import time
import uuid

from .labels import job_kind_label, job_status_label

_lock = threading.Lock()
_jobs: dict[str, dict] = {}


def _decorate(job: dict) -> dict:
    """补展示标签；不改动内部状态字典，避免多处读取互相污染。"""
    item = dict(job)
    item["kind_label"] = job_kind_label(str(item.get("kind") or ""))
    item["status_label"] = job_status_label(str(item.get("status") or ""))
    return item


def _new(kind: str, project_id: int, **meta) -> dict:
    job = {
        "id": uuid.uuid4().hex[:12], "kind": kind, "project_id": project_id,
        "status": "running", "done": 0, "total": 0, "error": None,
        "meta": meta, "started_at": int(time.time() * 1000), "finished_at": None,
    }
    with _lock:
        _jobs[job["id"]] = job
        if len(_jobs) > 50:
            for old in sorted(_jobs.values(), key=lambda j: j["started_at"])[:10]:
                if old["status"] != "running":
                    _jobs.pop(old["id"], None)
    return job


def update(job_id: str, **fields) -> None:
    with _lock:
        job = _jobs.get(job_id)
        if job:
            job.update(fields)


def get_job(job_id: str) -> dict | None:
    with _lock:
        return _decorate(_jobs[job_id]) if job_id in _jobs else None


def list_jobs() -> list[dict]:
    with _lock:
        return [_decorate(job) for job in sorted(
            _jobs.values(), key=lambda j: j["started_at"], reverse=True)]


def start_roster_pull_job(project_id: int, items: list) -> dict:
    """0.2.0-beta4-B1：后台把「日志里的人」加入名册并回填历史。

    ``items`` 为 ``CharacterIn`` 或等价 dict（name / server / job）。任务类型
    ``roster_pull``，按人数推进 ``done`` / ``total``；逐条失败记入 ``errors``，
    全部结束后 ``status=done``（系统级异常才是 ``error``）。
    """
    items = list(items or [])
    total = len(items)
    job = _new("roster_pull", project_id, items=total)
    update(job["id"], total=total, added=0,
           backfilled={"characters": 0, "participants": 0, "fights": 0},
           errors=[])

    def run() -> None:
        from ..core.db import SessionLocal
        from ..models import Project
        from .roster import add_roster_from_logs

        with SessionLocal() as db:
            try:
                if db.get(Project, project_id) is None:
                    raise ValueError("项目不存在")
                update(job["id"], status="running", total=total, done=0)

                def progress(done: int, total_count: int, added: int,
                             backfilled: dict, errors: list[str]) -> None:
                    update(job["id"], done=done, total=total_count, added=added,
                           backfilled=backfilled, errors=list(errors[-20:]))

                result = add_roster_from_logs(db, project_id, items,
                                              progress=progress, ignore_errors=True)
                db.commit()
                update(job["id"], status="done", done=total, total=total,
                       added=result.get("added", 0),
                       backfilled=result.get("backfilled", {}),
                       errors=list(result.get("errors", []))[-20:],
                       result=result, finished_at=int(time.time() * 1000))
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                update(job["id"], status="error", error=str(exc),
                       finished_at=int(time.time() * 1000))

    threading.Thread(target=run, daemon=True).start()
    return _decorate(job)


def start_dps_sync_job(project_id: int, phase: int | None = None,
                       limit: int = 50, include_casts: bool = False) -> dict:
    """0.2.0：从最新 pull 往回补缺失的阶段窗口；一次补齐同一把的全部阶段。

    ``limit`` 按 pull（把）计，默认 50，1–200。
    """
    limit = max(1, min(200, int(limit or 50)))
    job = _new("dps_sync", project_id, phase=phase, limit=limit,
               include_casts=bool(include_casts))
    update(job["id"], total=0, filled=0, rest=0)

    def run() -> None:
        from ..core.db import SessionLocal
        from ..models import Project
        from .dps import group_missing_by_fight, missing_windows, sync_project_dps
        from .fflogs import make_client

        with SessionLocal() as db:
            try:
                project = db.get(Project, project_id)
                if project is None:
                    raise ValueError("项目不存在")
                client = make_client(None, db)
                missing = missing_windows(db, project_id, phase=phase)
                groups = group_missing_by_fight(missing)
                update(job["id"], total=min(len(groups), limit),
                       missing=len(missing), pulls=len(groups))

                def progress(done: int, total: int) -> None:
                    update(job["id"], done=done, total=total)

                result = sync_project_dps(
                    db, project_id, client, limit=limit, phase=phase,
                    include_casts=include_casts, progress=progress)
                update(job["id"], status="done",
                       done=result.get("processed", result["filled"]),
                       filled=result["filled"], failed=result.get("failed", 0),
                       rest=result["rest"], errors=result.get("errors") or [],
                       result=result, finished_at=int(time.time() * 1000))
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                update(job["id"], status="error", error=str(exc),
                       finished_at=int(time.time() * 1000))

    threading.Thread(target=run, daemon=True).start()
    return _decorate(job)


def start_dps_casts_job(project_id: int, phase: int | None = None,
                        limit: int = 50) -> dict:
    """0.2.0：按需补齐已缓存 DamageDone 行的 Casts 数据；一次补齐同一把的全部阶段。

    ``limit`` 按 pull（把）计，默认 50，1–200。
    """
    limit = max(1, min(200, int(limit or 50)))
    job = _new("dps_casts", project_id, phase=phase, limit=limit)
    update(job["id"], total=0, filled=0, rest=0)

    def run() -> None:
        from ..core.db import SessionLocal
        from ..models import Project
        from .dps import group_cast_rows_by_fight, missing_cast_rows, sync_project_casts
        from .fflogs import make_client

        with SessionLocal() as db:
            try:
                project = db.get(Project, project_id)
                if project is None:
                    raise ValueError("项目不存在")
                client = make_client(None, db)
                missing = missing_cast_rows(db, project_id, phase=phase)
                groups = group_cast_rows_by_fight(missing)
                update(job["id"], total=min(len(groups), limit),
                       missing=len(missing), pulls=len(groups))

                def progress(done: int, total: int) -> None:
                    update(job["id"], done=done, total=total)

                result = sync_project_casts(
                    db, project_id, client, phase=phase, limit=limit,
                    progress=progress)
                update(job["id"], status="done",
                       done=result.get("processed", result["filled"]),
                       filled=result["filled"], failed=result.get("failed", 0),
                       rest=result["rest"], points_used=result.get("points_used", 0),
                       errors=result.get("errors") or [],
                       result=result, finished_at=int(time.time() * 1000))
            except Exception as exc:  # noqa: BLE001
                db.rollback()
                update(job["id"], status="error", error=str(exc),
                       finished_at=int(time.time() * 1000))

    threading.Thread(target=run, daemon=True).start()
    return _decorate(job)


def start_import_job(project_id: int, codes: list[str], kind: str = "import_reports") -> dict:
    """后台按顺序导入报告代码；单条失败不影响后续。

    0.1.8：已导入的报告直接跳过；项目设置了 ``encounter_id`` 时，先拉每份报告的
    战斗列表（最多 200 条，会消耗点数）校验副本，不匹配的跳过并计入 ``skipped``。
    """
    items = [str(code).strip() for code in codes if str(code).strip()]
    job = _new(kind, project_id, codes=len(items))
    update(job["id"], total=len(items))

    def run() -> None:
        from sqlalchemy import select

        from ..core.db import SessionLocal
        from ..models import AppSetting, Project, Report
        from .encounters import encounter_ids
        from .fflogs import make_client
        from .importer import import_report, parse_input
        from .prefs import get_encounter_id

        done = imported = failed = skipped = 0
        results: list[dict] = []
        with SessionLocal() as db:
            row = db.get(AppSetting, "fflogs_host")
            default_host = row.value if row else "cn"
            try:
                client = make_client(None, db)
            except Exception as exc:  # noqa: BLE001
                update(job["id"], status="error", error=str(exc),
                       finished_at=int(time.time() * 1000))
                return
            encounter_filter = get_encounter_id(db, project_id)

            for raw in items:
                code: str | None = None
                try:
                    project = db.get(Project, project_id)
                    if not project:
                        raise ValueError("项目不存在")
                    host, code = parse_input(raw, default_host)
                    exists = db.scalar(select(Report.id).where(
                        Report.project_id == project_id, Report.code == code).limit(1))
                    if exists is not None:
                        skipped += 1
                        results.append({"ok": True, "skipped": True, "code": code,
                                        "reason": "已导入"})
                    elif encounter_filter is not None and \
                            encounter_filter not in encounter_ids(client.fetch_report_fights(code)):
                        skipped += 1
                        results.append({"ok": False, "skipped": True, "code": code,
                                        "error": "副本不匹配，已跳过"})
                    else:
                        made = import_report(db, project, host, code, client)
                        imported += 1
                        results.append({"ok": True, "code": code,
                                        "report_id": made.get("report_id"),
                                        "new_fights": made.get("new_fights", 0)})
                except Exception as exc:  # noqa: BLE001
                    db.rollback()
                    failed += 1
                    results.append({"ok": False, "code": code or raw, "error": str(exc)})
                done += 1
                update(job["id"], done=done, imported=imported, failed=failed,
                       skipped=skipped, results=results[:10])

            update(job["id"], status="done", done=done, total=len(items),
                   imported=imported, failed=failed, skipped=skipped,
                   results=results[:10],
                   result={"imported": imported, "failed": failed, "skipped": skipped,
                           "items": results[:10]},
                   finished_at=int(time.time() * 1000))

    threading.Thread(target=run, daemon=True).start()
    return _decorate(job)

