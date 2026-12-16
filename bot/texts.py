"""文字降级输出：与出图页同口径的纯文本版本（帮助 / 简介 / 近况 / 排班）。"""

from __future__ import annotations

from datetime import datetime

from .client import InternalClient

WEEKDAYS = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
PROJECT_STATUS_LABEL = {"progging": "开荒中", "cleared": "已过本", "paused": "暂停", "archived": "归档"}
DAY_MS = 24 * 60 * 60 * 1000


def _dt(ms: int) -> datetime:
    return datetime.fromtimestamp(int(ms) / 1000)


def fmt_date_full(ms) -> str:
    if not ms:
        return "—"
    d = _dt(ms)
    return f"{d.year}-{d.month:02d}-{d.day:02d}"


def fmt_date(ms) -> str:
    return fmt_date_full(ms)


def fmt_time(ms) -> str:
    if not ms:
        return "—"
    d = _dt(ms)
    return f"{d.hour:02d}:{d.minute:02d}"


def fmt_dur(ms) -> str:
    if ms is None:
        return "—"
    s = max(0, round(int(ms) / 1000))
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    if h:
        return f"{h}h{m:02d}m"
    return f"{m}m{s:02d}s"


def fmt_min_sec(ms) -> str:
    if ms is None:
        return "—"
    s = max(0, round(int(ms) / 1000))
    return f"{s // 60}:{s % 60:02d}"


def fmt_rel(ms) -> str:
    if not ms:
        return ""
    now = datetime.now().timestamp() * 1000
    diff = int(ms) - now
    days = round(abs(diff) / 86400000)
    if days >= 1:
        return f"{days} 天后" if diff > 0 else f"{days} 天前"
    hours = round(abs(diff) / 3600000)
    if hours >= 1:
        return f"{hours} 小时后" if diff > 0 else f"{hours} 小时前"
    return "即将开始" if diff > 0 else "刚刚"


def weekday_of(iso_date: str) -> str:
    try:
        y, m, d = (int(part) for part in iso_date.split("-"))
        return WEEKDAYS[datetime(y, m, d).weekday()]
    except Exception:
        return ""


def _span(days, ms) -> str:
    parts = []
    if days is not None:
        parts.append(f"{max(0, round(days))} 天")
    if ms is not None:
        minutes = max(0, round(int(ms) / 60000))
        parts.append(f"{minutes // 60} 小时 {minutes % 60} 分")
    return " · ".join(parts)


def project_status_line(p: dict) -> str:
    kills = max(0, int(p.get("kill_count") or 0))
    if p.get("archived") or p.get("read_only") or p.get("ended_on") or p.get("status") == "archived":
        if not p.get("ended_on"):
            return f"已归档 · 击杀 {kills} 次"
        return f"已归档 · 击杀 {kills} 次 · 归档于 {str(p['ended_on'])[:10]}"
    if kills > 0:
        first = f"首杀 {fmt_date_full(p['first_kill_at'])}" if p.get("first_kill_at") else "首杀 —"
        fastest = f"最快 {fmt_min_sec(p['fastest_kill_ms'])}" if p.get("fastest_kill_ms") is not None else "最快 —"
        return f"已击杀 {kills} 次 · {first} · {fastest}"
    status = PROJECT_STATUS_LABEL.get(p.get("status"), p.get("status") or "开荒中")
    value = p.get("furthest_total_progress")
    progress = f"{round(float(value))}%" if value is not None else "—"
    text = f"{status} · 最远总进度 {progress}"
    if p.get("furthest_phase") is not None:
        text += f" · P{p['furthest_phase']}"
    return text


def encounter_display_name(p: dict) -> str:
    raw = p.get("encounter_display_name") or p.get("encounter_name")
    if raw and str(raw).strip():
        return str(raw).strip()
    return {"savage": "零式", "ultimate": "绝境", "criterion": "异闻", "other": "其他"}.get(
        p.get("content_type"), p.get("content_type") or "")


def active_span_text(p: dict) -> str:
    days = p.get("active_span_days")
    if days is None and p.get("clear_span_days") is not None:
        days = p["clear_span_days"]
    if days is None and p.get("first_fight_at"):
        a = _dt(p["first_fight_at"])
        b = datetime.now()
        days = max(0, (datetime(b.year, b.month, b.day) - datetime(a.year, a.month, a.day)).days)
    ms = p.get("active_effective_ms")
    if ms is None:
        ms = p.get("clear_effective_ms")
    return _span(days, ms)


def clear_span_text(p: dict) -> str:
    if not (int(p.get("kill_count") or 0) > 0 or p.get("first_kill_at")):
        return ""
    days = p.get("clear_span_days")
    text = _span(days, p.get("clear_effective_ms"))
    return f"首次过本 · {text}" if text else "首次过本"


def header_lines(p: dict, summary: dict, prefs: dict) -> list[str]:
    day_one = (prefs or {}).get("day_one") or p.get("day_one") or "—"
    lines = [f"{p.get('name', '')} DAY1 {day_one}"]
    next_at = (summary or {}).get("next_occurrence_at")
    next_text = (f"下次上班 {fmt_date_full(next_at)} {fmt_time(next_at)}（{fmt_rel(next_at)}）"
                 if next_at else "下次上班 —")
    lines.append(f"{encounter_display_name(p)} · {next_text}")
    line3 = project_status_line(p)
    active = active_span_text(p)
    if active:
        line3 += f" 活跃 {active}"
    clear = clear_span_text(p)
    if clear:
        line3 += f"（{clear}）"
    lines.append(line3)
    return lines


# ---------------- 命令文本 ----------------

def help_text() -> str:
    return (
        "命令一览（均以 /FF14固定队 开头）\n"
        "· FF14固定队帮助 — 展示所有命令的使用方法（本条）\n"
        "· FF14固定队绑定 <项目id> — 为当前群绑定默认项目（管理员）\n"
        "· FF14固定队解绑 — 解除当前群的默认项目绑定（管理员）\n"
        "· FF14固定队同步 [数量] [项目id] — 等同前端「从最新补缺」（管理员）\n"
        "· FF14固定队简介 [项目id] — 项目名、DAY1 数据、项目备注；自定义超链接单独发一条\n"
        "· FF14固定队近况 [项目id] — 项目概况三行、最近 5 次上班\n"
        "· FF14固定队DPS <身份/位置> [口径] [分P] [项目id] — 个人趋势、中位 DPS 与团队占比"
        "（口径省略时用项目设置的默认口径）\n"
        "· FF14固定队施法 <身份/位置> [分P] [技能名] [时间范围] [项目id] — 施法分析："
        "省略技能名 = 施法概览，带技能名 = 该技能趋势\n"
        "· FF14固定队GCD <身份/位置> [分P] [时间范围] [项目id] — GCD 利用率与断档提醒"
        "（必须带身份）\n"
        "· FF14固定队药轴 <身份/位置> [时间范围] [项目id] — 爆发药窗口与轴对比（战斗级）\n"
        "· FF14固定队排班 [项目id] — 本周与下周班次（图片含人员名单，文字版仅时间）\n"
        "· FF14固定队进度 [时间范围] [项目id] — 进度散点与热力图（全部/最近一周/最近两周/30天）\n"
        "· FF14固定队上传 <fflogs链接> [项目id] — 导入单条 FFLogs 报告（管理员）\n"
        "说明：项目 id 为 8 位随机 ID（形如 K7Q2-MX4T），可在前端项目页复制；"
        "省略时使用本群绑定的项目。DPS 身份可写「角色名@服务器@位置@职业名」或位置（MT/ST/D1..H2），"
        "命令名与身份参数均不区分大小写。施法/GCD/爆发药的时间范围取值同进度命令"
        "（全部/最近一周/最近两周/30天，以最后一场战斗为基准往前推）。"
    )


def intro_text(client: InternalClient, project_id: int) -> tuple[str, str]:
    """返回 (主文本, 超链接文本)。超链接始终单独一条。"""
    project = client.get(f"/projects/{project_id}")
    prefs = client.get(f"/projects/{project_id}/prefs")
    summary = client.get(f"/projects/{project_id}/summary")
    links = client.get(f"/projects/{project_id}/links") or []
    day_one = (prefs or {}).get("day_one") or project.get("day_one") or "—"
    lines = [f"{project.get('name', '')} DAY1 {day_one}",
             f"副本：{encounter_display_name(project)}",
             project_status_line(project)]
    note = (project.get("note") or "").strip()
    lines.append(f"备注：{note}" if note else "备注：（无）")
    link_lines = [f"· {item.get('label', '')} {item.get('url', '')}" for item in links]
    links_text = "自定义超链接：\n" + "\n".join(link_lines) if link_lines else ""
    return "\n".join(lines), links_text


def overview_text(client: InternalClient, project_id: int) -> str:
    project = client.get(f"/projects/{project_id}")
    prefs = client.get(f"/projects/{project_id}/prefs")
    summary = client.get(f"/projects/{project_id}/summary")
    sessions = client.get(f"/projects/{project_id}/sessions?page=1&page_size=5") or []
    if isinstance(sessions, dict):
        sessions = sessions.get("items") or []
    lines = header_lines(project, summary, prefs)
    lines.append("")
    lines.append("最近 5 次上班：")
    if sessions:
        for s in sessions:
            cover = f" · {s['cover_label']}" if s.get("cover_label") else ""
            lines.append(
                f"· {fmt_date_full(s['start_at'])} {fmt_time(s['start_at'])}–{fmt_time(s['end_at'])}"
                f"（{fmt_dur(s['end_at'] - s['start_at'])}）{s.get('kind_label') or s.get('kind')} "
                f"{s['fight_count']} 把 · {s['kill_count']} 击杀{cover}")
    else:
        lines.append("还没有上班记录")
    return "\n".join(lines)


def _monday_of(now: datetime) -> datetime:
    shift = (now.weekday()) % 7
    return datetime(now.year, now.month, now.day) - __import__("datetime").timedelta(days=shift)


def schedule_text(client: InternalClient, project_id: int) -> str:
    now = datetime.now()
    this_monday = _monday_of(now)
    delta = __import__("datetime").timedelta
    ranges = [("本周", this_monday, this_monday + delta(days=7)),
              ("下周", this_monday + delta(days=7), this_monday + delta(days=14))]
    lines: list[str] = []
    for title, start, end in ranges:
        occs = client.get(
            f"/projects/{project_id}/occurrences?start={int(start.timestamp() * 1000)}"
            f"&end={int(end.timestamp() * 1000)}") or []
        occs = [o for o in occs if o.get("kind") != "canceled"]
        lines.append(f"{title}：")
        if not occs:
            lines.append("（没有排班）")
            continue
        for occ in occs:
            # 文字降级只列时间：人员名单在出图版展示（确认前后都不在文字里列名单）。
            note = f"｜{occ['note']}" if occ.get("note") else ""
            lines.append(
                f"· {occ['occ_date']}（{weekday_of(occ['occ_date'])}）"
                f"{fmt_time(occ['start_at'])}–{fmt_time(occ['end_at'])}{note}")
        lines.append("")
    return "\n".join(lines).rstrip()
