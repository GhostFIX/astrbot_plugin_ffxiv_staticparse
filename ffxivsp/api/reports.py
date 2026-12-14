from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, time as dt_time
from math import ceil

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import delete, exists, func, or_, select
from sqlalchemy.orm import Session

from ..core.db import get_db
from ..core.timeutil import TZ, parse_date, to_ms
from ..models import AppSetting, Fight, Project, Report, now_ms
from ..schemas import (
    BulkImportIn, EncounterOut, ImportIn, ImportItemOut, ReportOut, ReportPageOut,
    ReportPreviewItem, ReportPreviewOut,
)
from ..services.encounters import encounter_ids, encounter_label_cn, pick_encounter
from ..services.clear_snapshot import refresh_clear_snapshot
from ..services.fflogs import FflogsError, make_client
from ..services.importer import import_report, parse_input
from ..services.prefs import get_encounter_id, get_preview_concurrency
from ..services.sessionizer import rebuild_sessions
from ..services.tasks import start_import_job
from ..services.watch import fetch_user_reports, report_zone_name
from .deps import (
    audit, current_admin, ensure_project_access, ensure_project_writable, project_or_404,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["reports"])

REPORT_PAGE_SIZE_DEFAULT = 20
REPORT_PAGE_SIZE_MAX = 100
# 0.1.8：上传者预览一次最多 200 份；只为当前页最多 20 份报告额外拉 fights。
PREVIEW_LIMIT_MAX = 200
PREVIEW_ENRICH_MAX = 20
_ENCOUNTER_CACHE_TTL_SECONDS = 15 * 60
_ENCOUNTER_CACHE_MAX = 500
# (host, code) -> (缓存时间, fights)。同一份报告在翻页/重复查询时不再打 FFLogs。
_encounter_cache: dict[tuple[str, str], tuple[float, list[dict]]] = {}
# 预览并发时多个线程会同时读写缓存；只锁内存字典，不锁网络调用 / 数据库。
_encounter_cache_lock = threading.Lock()


def _cache_lookup(host_key: str, code: str) -> tuple[bool, list[dict] | None]:
    """只读内存缓存；返回 ``(是否命中有效缓存, fights)``。"""
    key = (host_key, code)
    now = time.time()
    with _encounter_cache_lock:
        cached = _encounter_cache.get(key)
        if cached and now - cached[0] < _ENCOUNTER_CACHE_TTL_SECONDS:
            return True, cached[1]
    return False, None


def _cache_store(host_key: str, code: str, fights: list[dict]) -> None:
    key = (host_key, code)
    with _encounter_cache_lock:
        if len(_encounter_cache) >= _ENCOUNTER_CACHE_MAX:
            _encounter_cache.clear()
        _encounter_cache[key] = (time.time(), fights)


def _cached_report_fights(client, host_key: str, code: str) -> tuple[list[dict] | None, bool]:
    """返回 ``(fights, 是否本次真的调用了 FFLogs)``；失败返回 ``(None, True)``。

    单单为了显示“副本”而拉整份报告太贵，这里用 15 分钟内存缓存兜住翻页/重查。
    旧测试里的 FakeClient 可能没有 ``fetch_report_fights``，失败只记日志、不阻断预览。
    """
    hit, cached = _cache_lookup(host_key, code)
    if hit:
        return cached, False
    try:
        fights = client.fetch_report_fights(code)
    except Exception as exc:  # noqa: BLE001
        logger.warning("预览报告 %s 的战斗列表获取失败：%s", code, exc)
        return None, True
    _cache_store(host_key, code, fights)
    return fights, True


def _fetch_preview_encounters(client, host_key: str, codes: list[str],
                              concurrency: int) -> dict[str, list[dict] | None]:
    """按顺序为待补报告拉 fights；并发上限来自全局 ``preview_concurrency``。

    只使用同一个 FFLogs client（同一套 token），不在工作线程里碰 SQLAlchemy
    session；返回 ``{code: fights}``，结果用于主线程按原顺序组装响应。
    """
    if not codes:
        return {}
    workers = max(1, min(int(concurrency or 1), len(codes)))
    if workers == 1:
        return {code: _cached_report_fights(client, host_key, code)[0]
                for code in codes}

    results: dict[str, list[dict] | None] = {}
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="preview-enrich") as pool:
        futures = {
            pool.submit(_cached_report_fights, client, host_key, code): code
            for code in codes
        }
        for future in as_completed(futures):
            code = futures[future]
            try:
                results[code] = future.result()[0]
            except Exception as exc:  # noqa: BLE001
                logger.warning("预览报告 %s 的并发获取失败：%s", code, exc)
                results[code] = None
    return results


def _parse_day_ms(value: str | None, *, end: bool) -> int | None:
    """把 YYYY-MM-DD 转成当天本地 00:00 / 23:59:59.999 的 UTC 毫秒。"""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    day = parse_date(text)
    moment = datetime.combine(day, dt_time.max if end else dt_time.min, tzinfo=TZ)
    return to_ms(moment)


@router.post("/projects/{project_id}/reports", response_model=list[ImportItemOut])
def import_reports(project_id: int, body: ImportIn,
                   _: bool = Depends(current_admin), db: Session = Depends(get_db)) -> list[ImportItemOut]:
    project = project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    row = db.get(AppSetting, "fflogs_host")
    default_host = row.value if row else "cn"

    results: list[ImportItemOut] = []
    # 0.1.9：项目设置了副本筛选时，直接导入也只用该副本的报告。
    encounter_filter = get_encounter_id(db, project_id)
    for raw in body.inputs:
        host: str | None = None
        code: str | None = None
        try:
            host, code = parse_input(raw, default_host)
            client = make_client(host, db)
            if encounter_filter is not None and \
                    encounter_filter not in encounter_ids(client.fetch_report_fights(code)):
                results.append(ImportItemOut(
                    ok=False, skipped=True, code=code, host=host,
                    error="副本不匹配，已跳过",
                ))
                continue
            made = import_report(db, project, host, code, client)
            results.append(ImportItemOut(ok=True, **made))
        except (ValueError, FflogsError) as exc:
            db.rollback()
            results.append(ImportItemOut(ok=False, code=code, host=host, error=str(exc)))
    return results


@router.get("/projects/{project_id}/reports", response_model=ReportPageOut | list[ReportOut])
def list_reports(project_id: int, request: Request, page: int = 1,
                 page_size: int = REPORT_PAGE_SIZE_DEFAULT, legacy: bool = False,
                 db: Session = Depends(get_db)) -> ReportPageOut | list[Report]:
    """项目已导入报告（0.1.6 起分页）。

    默认返回 ``{items,total,page,pages,page_size}``，按导入时间倒序（created_at, id 都倒序）；
    只有显式 ``legacy=1`` 才返回旧的完整数组（按报告开始时间正序，忽略 page/page_size）。
    """
    project = project_or_404(db, project_id)
    ensure_project_access(request, db, project)

    conds = [Report.project_id == project_id]
    # 0.1.9：项目设置了副本筛选时，报告列表与导出/同步使用同一口径。
    encounter_filter = get_encounter_id(db, project_id)
    if encounter_filter is not None:
        # 老报告可能没有 report.encounter_id，但战斗行已经有 encounter_id；
        # 只要该报告有任一场战斗匹配，仍应显示，不能因为报告字段为空就清空列表。
        conds.append(or_(
            Report.encounter_id == encounter_filter,
            exists().where(
                Fight.report_id == Report.id,
                Fight.encounter_id == encounter_filter,
            ),
        ))
    if legacy:
        # 旧调用方与旧测试拿到的仍是完整数组，保持原来的开始时间正序。
        return list(db.scalars(select(Report).where(*conds).order_by(Report.start_at)))

    size = max(1, min(REPORT_PAGE_SIZE_MAX, int(page_size)))
    total = int(db.scalar(select(func.count()).select_from(Report).where(*conds)) or 0)
    pages = max(1, ceil(total / size))
    current = max(1, min(int(page), pages))
    reports = list(db.scalars(
        select(Report).where(*conds)
        .order_by(Report.created_at.desc(), Report.id.desc())
        .offset((current - 1) * size).limit(size)
    ))
    items = [ReportOut.model_validate(report) for report in reports]
    return ReportPageOut(items=items, total=total, page=current, pages=pages, page_size=size)


@router.get("/projects/{project_id}/reports/preview", response_model=ReportPreviewOut)
def preview_reports(project_id: int, user_id: str, days: int = 30, limit: int = 50,
                    page: int = 1,
                    from_: str | None = Query(default=None, alias="from"),
                    to: str | None = None,
                    encounter_id: int | None = None,
                    _: bool = Depends(current_admin), db: Session = Depends(get_db)) -> ReportPreviewOut:
    """列出某 FFLogs 用户最近的报告，并标记是否已导入本项目。

    0.1.8：支持 ``from`` / ``to``（ISO 日期，闭区间）、``page``（FFLogs 报告分页）、
    ``limit`` 最大 200；``encounter_id`` 为项目副本筛选。
    0.2.0-beta2：**不再按 zone 过滤**（旧的 ``zone`` 查询参数被忽略），副本筛选只认
    ``encounter_id``；返回的 ``encounter_name`` 一律是 FFLogs 原名。
    当前页最多为 20 份报告额外拉一次 ``fights {encounterID name}``（内存缓存），
    用于返回去重的 ``encounters`` 选项和每份报告的 ``encounter_id/name``。
    """
    project_or_404(db, project_id)
    raw = (user_id or "").strip()
    if not raw.isdigit():
        raise HTTPException(status_code=422, detail="请填写数字形式的 FFLogs 用户 ID")
    days = max(1, min(int(days), 365))
    limit = max(1, min(int(limit), PREVIEW_LIMIT_MAX))
    page = max(1, int(page))
    try:
        start_ms = _parse_day_ms(from_, end=False)
        end_ms = _parse_day_ms(to, end=True)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="开始 / 结束日期需要合法的 YYYY-MM-DD 日期") from exc
    if start_ms is None:
        start_ms = now_ms() - days * 86_400_000
    if end_ms is not None and end_ms < start_ms:
        raise HTTPException(status_code=422, detail="开始日期不能晚于结束日期")

    # 0.1.9：请求没显式给 encounter_id 时沿用项目偏好；显式 0 = 本次不筛选。
    if encounter_id is None:
        filter_encounter = get_encounter_id(db, project_id)
    else:
        filter_encounter = int(encounter_id) if encounter_id > 0 else None
    client = make_client(None, db)
    try:
        # 只有真的用到日期区间/分页时才换新调用形状，旧的 4 参数调用保持兼容。
        if end_ms is not None or page > 1:
            rows = fetch_user_reports(client, int(raw), limit, start_ms, end_ms, page)
        else:
            rows = fetch_user_reports(client, int(raw), limit, start_ms)
    except FflogsError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    visible: list[tuple[str, dict, str]] = []
    zones: list[str] = []
    for row in rows:
        code = str(row.get("code") or "").strip()
        if not code:
            continue
        zone_name = report_zone_name(row)
        # 0.2.0-beta2：不再按 zone 过滤；zones 仅作为兼容数据返回。
        if zone_name and zone_name not in zones:
            zones.append(zone_name)
        visible.append((code, row, zone_name))

    host_key = getattr(client, "host_key", "cn")
    codes = [code for code, _row, _zone in visible]
    imported = set(db.scalars(select(Report.code).where(
        Report.project_id == project_id, Report.host == host_key, Report.code.in_(codes),
    ))) if codes else set()

    # 只为当前页最多 20 份报告拉 fights；已缓存的直接复用，不占预算。
    # 预算 / 缓存判断必须在主线程完成：工作线程只调 FFLogs，不碰 DB / session。
    enrich_budget = PREVIEW_ENRICH_MAX
    prefetched: dict[str, list[dict] | None] = {}
    pending: list[str] = []
    for code in dict.fromkeys(codes):
        hit, cached_fights = _cache_lookup(host_key, code)
        if hit:
            prefetched[code] = cached_fights
        elif enrich_budget > 0:
            pending.append(code)
            enrich_budget -= 1
    prefetched.update(_fetch_preview_encounters(
        client, host_key, pending, get_preview_concurrency(db)))

    meta: dict[str, tuple[int | None, str | None]] = {}
    encounters: list[EncounterOut] = []
    seen_encounters: set[int] = set()
    for code in codes:
        fights = prefetched.get(code)
        found_id, found_name = pick_encounter(fights) if fights is not None else (None, None)
        meta[code] = (found_id, found_name)
        if found_id is not None and found_id not in seen_encounters:
            seen_encounters.add(found_id)
            encounters.append(EncounterOut(
                id=found_id, name=found_name or "",
                name_cn=encounter_label_cn(found_id, found_name),
            ))

    reports: list[ReportPreviewItem] = []
    for code, row, zone_name in visible:
        found_id, found_name = meta.get(code, (None, None))
        if filter_encounter is not None and found_id != filter_encounter:
            continue
        reports.append(ReportPreviewItem(
            code=code, title=row.get("title"), start_time=_int_or_none(row.get("startTime")),
            zone=zone_name or None, imported=code in imported,
            encounter_id=found_id, encounter_name=found_name,
            encounter_name_cn=encounter_label_cn(found_id, found_name) if found_id is not None else None,
        ))
    return ReportPreviewOut(reports=reports, zones=zones, encounters=encounters,
                            page=page, limit=limit)


@router.post("/projects/{project_id}/reports/bulk")
def bulk_import_reports(project_id: int, body: BulkImportIn,
                        _: bool = Depends(current_admin), db: Session = Depends(get_db)) -> dict:
    """后台批量导入报告代码；自动去重，最多 200 条（0.1.8 起从 50 提高）。"""
    project = project_or_404(db, project_id)
    ensure_project_writable(db, project_id)
    codes: list[str] = []
    seen: set[str] = set()
    for raw in body.codes:
        code = (raw or "").strip()
        if code and code not in seen:
            seen.add(code)
            codes.append(code)
    if not codes:
        raise HTTPException(status_code=422, detail="请至少提供一个报告代码")
    if len(codes) > 200:
        raise HTTPException(status_code=422, detail="一次最多导入 200 份报告")
    audit(db, "report.bulk", "project", project.id, detail=str(len(codes)))
    db.commit()
    job = start_import_job(project.id, codes)
    return {"job": job}


@router.post("/reports/{report_id}/sync", response_model=ImportItemOut)
def sync_report(report_id: int, _: bool = Depends(current_admin), db: Session = Depends(get_db)) -> ImportItemOut:
    report = db.get(Report, report_id)
    if not report:
        raise HTTPException(status_code=404, detail="报告不存在")
    project = db.get(Project, report.project_id)
    if not project:
        raise HTTPException(status_code=404, detail="项目不存在")
    ensure_project_writable(db, project.id)
    if report.host == "legacy":
        raise HTTPException(status_code=422, detail="旧存档报告不能重新同步")
    try:
        made = import_report(db, project, report.host, report.code, make_client(report.host, db))
    except FflogsError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return ImportItemOut(ok=True, **made)


@router.delete("/reports/{report_id}", status_code=204)
def delete_report(report_id: int, _: bool = Depends(current_admin), db: Session = Depends(get_db)) -> None:
    report = db.get(Report, report_id)
    if not report:
        raise HTTPException(status_code=404, detail="报告不存在")
    project_id = report.project_id
    ensure_project_writable(db, project_id)
    audit(db, "report.delete", "report", report.id)
    db.delete(report)
    db.flush()
    rebuild_sessions(db, project_id)
    # 报告被删后首杀可能回滚 / 前序战斗减少：重新核对快照。
    refresh_clear_snapshot(db, project_id)
    db.commit()


def _int_or_none(value) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None
