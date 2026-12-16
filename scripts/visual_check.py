"""目视检查：真实 uvicorn 实例 + 合成数据 + Playwright 截图。

覆盖出图页（help/intro/overview/dps/schedule/progress）与前端 SPA
（#/manage 与 #/p/{id}?tab=settings|kanban|roster|dps），PNG 落盘后由人工
（或 ReadMediaFile）逐张核对。渲染页失败信号 = 窗口.__render_error。

SPA 由 AstrBot Dashboard 托管、数据走视图桥，独立冒烟里这两样都没有：脚本
自行补了「面板目录兜底 + index.html 回落」的静态托管，并给 Playwright 注入
直连本服务的桥垫片（window.AstrBotPluginView）。夹具里 MT 带两种爆发药
（验证施法列表道具行与图标）、疾风在第 6 场以未登记的 RPR 身份参战
（验证名册「未登记 ×N」徽标）、项目默认口径设为 rdps（验证设置页回显与
DPS 页默认口径）。

运行（venv python）：
  FFXIVSP_SMOKE_DIR=<可写目录> [FFXIVSP_VISUAL_OUT=<截图目录>] python scripts/visual_check.py
"""

import asyncio
import json
import os
import shutil
import sys
import threading
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

base = Path(os.environ.get("FFXIVSP_SMOKE_DIR") or ".").resolve()
work = base / "visual"
shutil.rmtree(work, ignore_errors=True)
(work / "instance").mkdir(parents=True, exist_ok=True)

# /skill-icons 挂载在 ffxivsp.main 导入时按实例 data_dir/skills/icons 判定；
# 冒烟实例是空目录，这里把仓库自带的技能包（含 items.json 与图标）复制进去，
# 让施法列表 / 爆发药行的图标在截图里真实可见。
REPO_SKILLS = Path(__file__).resolve().parent.parent / "data" / "skills"
if REPO_SKILLS.exists():
    shutil.copytree(REPO_SKILLS, work / "instance" / "skills", dirs_exist_ok=True)
out = Path(os.environ.get("FFXIVSP_VISUAL_OUT") or (work / "shots"))
out.mkdir(parents=True, exist_ok=True)

# Chromium 下载在隔离目录（venv python 对默认 %TEMP% 无写权限）。
os.environ.setdefault(
    "PLAYWRIGHT_BROWSERS_PATH",
    r"J:\DS_H_Project\FFXIVStaticParse\.playwright-browsers")

from ffxivsp.core import config  # noqa: E402

PORT = 6197
config.configure(data_dir=str(work / "instance"), watch_interval_minutes=0)

import uvicorn  # noqa: E402
from fastapi.responses import FileResponse  # noqa: E402

from ffxivsp.main import app  # noqa: E402

# SPA 正式由 AstrBot Dashboard 托管，本服务不挂 /；冒烟要目视面板页，这里补
# 一个只用于截图的兜底：面板目录内的真实文件直出，其余路径回落 index.html
# （等价 Dashboard 的托管行为）。必须注册在 API 路由与 /static /render
# /skill-icons 挂载之后（本脚本在 import app 之后追加，天然满足），才不会抢
# 它们的匹配。
PANEL_DIR = Path(__file__).resolve().parent.parent / "views" / "panel"


@app.get("/{full_path:path}", include_in_schema=False)
def _spa_fallback(full_path: str):
    candidate = (PANEL_DIR / full_path).resolve()
    if full_path and candidate.is_file() and candidate.is_relative_to(PANEL_DIR):
        return FileResponse(candidate)
    return FileResponse(PANEL_DIR / "index.html")

server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="error"))
threading.Thread(target=lambda: asyncio.run(server.serve()), daemon=True).start()
for _ in range(100):
    try:
        import urllib.request
        urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/v1/health", timeout=1)
        break
    except Exception:
        time.sleep(0.1)
else:
    raise SystemExit("server did not start")

from sqlalchemy.orm import Session  # noqa: E402

from ffxivsp.core.db import SessionLocal  # noqa: E402
from ffxivsp.models import (  # noqa: E402
    CalendarDayNote, Character, Fight, FightParticipant, FightPhaseDps, Project,
    ProjectLink, RaidSession, Report, RosterAssignment, ScheduleOccurrence,
)
from ffxivsp.services.dps import usable_windows  # noqa: E402
from ffxivsp.services.pidgen import generate_unique_pid  # noqa: E402
from ffxivsp.services.prefs import set_dps_metric  # noqa: E402

TZ = timezone(timedelta(hours=8))  # Asia/Hong_Kong


def ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def local(y, m, d, hh, mm=0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=TZ)


# ---------------------------------------------------------------- 合成数据
ROSTER = [
    # name, server, job, position
    ("铜墙铁壁", "潮风亭", "PLD", "MT"),
    ("不倒翁", "幻影群岛", "WAR", "ST"),
    ("白月光", "潮风亭", "WHM", "H1"),
    ("绿宝石", "红茶川", "SGE", "H2"),
    ("红叶", "潮风亭", "SAM", "D1"),
    ("疾风", "太阳海岸", "NIN", "D2"),
    ("夜莺", "潮风亭", "BRD", "D3"),
    ("星尘", "伊修加德", "BLM", "D4"),
]
JOBS_N = {"PLD": 12500, "WAR": 12800, "WHM": 6200, "SGE": 6400,
          "SAM": 23200, "NIN": 22600, "BRD": 19800, "BLM": 23400}

PHASE_ENTRIES = [
    {"id": 1, "name": "P1: 烈风之兆", "isIntermission": False},
    {"id": 2, "name": "P2: 豪雨之兆", "isIntermission": False},
    {"id": 3, "name": "P3: 雷云之兆", "isIntermission": False},
    {"id": 4, "name": "P4: 终局", "isIntermission": False},
]
ENCOUNTER_ID = 1075
ZONE_NAME = "阿卡狄亚零式登天斗技场 轻量级4"
PHASE_META_FIGHT = json.dumps(PHASE_ENTRIES, ensure_ascii=False, separators=(",", ":"))
PHASE_META_REPORT = json.dumps(
    {str(ENCOUNTER_ID): PHASE_ENTRIES}, ensure_ascii=False, separators=(",", ":"))

# 施法夹具 v4：真实技能 + (t, id) 时间流（fight 相对毫秒）。GCD 每 2.5s 一个、
# 每 4 个插一个能力技；全员 P2 固定时刻喝爆发药（MT 击杀把 P4 再喝一瓶，奇数把
# 换 3级意力之宝药凑多道具明细）；D2 疾风 P3 固定时段在 4/6 把中断档（验证断档
# 对比提醒）；P4 全团集体断档（验证机制行）。
_SKILL_ROWS = json.loads(
    (REPO_SKILLS / "100" / "skills.json").read_text(encoding="utf-8"))
_SKILL_ROWS = _SKILL_ROWS.get("skills", _SKILL_ROWS)
_ITEMS = json.loads((REPO_SKILLS / "items.json").read_text(encoding="utf-8"))
_ITEMS = _ITEMS.get("items", _ITEMS)
POTION_MAIN = {"id": 44157, "name": "刚力之宝药"}   # 100 级力量爆发药
POTION_SUB = {"id": 45999, "name": "3级意力之宝药"}
# FFLogs cast 事件里道具 guid = item_id + 1000000（xivanalysis ITEM_ID_OFFSET），
# 夹具按真实口径造数，才能覆盖后端的偏移换算逻辑。
ITEM_GUID_OFFSET = 1_000_000
_NAME_BY_ID = {int(r["action_id"]): str(r["name"]) for r in _SKILL_ROWS}
_NAME_BY_ID.update({int(i["item_id"]): str(i["name"]) for i in _ITEMS})
_NAME_BY_ID.update({int(i["item_id"]) + ITEM_GUID_OFFSET: str(i["name"])
                    for i in _ITEMS})
_GCD_ROWS: dict[str, list] = {}
_OGCD_ROWS: dict[str, list] = {}
for _r in _SKILL_ROWS:
    if _r.get("is_pvp"):
        continue
    _job, _cat = _r.get("class_job"), _r.get("action_category")
    if _cat in (2, 3):
        _GCD_ROWS.setdefault(_job, []).append(_r)
    elif _cat == 4:
        _OGCD_ROWS.setdefault(_job, []).append(_r)

GCD_CYCLE_MS = 2500
D2_INDEX = 5                     # 疾风（NIN）
GAP_PULLS = (1, 2, 3, 5)         # 这几把 D2 在 P3 断档 → 触发断档对比提醒
MECH_PULLS = (1, 2, 3)           # 这几把全团 P4 集体断档 → 机制行


def _potion_guid_for(index: int, ext_id: int) -> int:
    raw = POTION_SUB["id"] if (index == 0 and ext_id % 2 == 1) else POTION_MAIN["id"]
    return raw + ITEM_GUID_OFFSET


def _gen_log(index: int, job: str, ext_id: int, is_kill: bool,
             windows: list) -> list:
    """windows: [(phase, start_ms, end_ms)]（fight 相对）。返回 [(ms, id)]。"""
    events: list = []
    # 每职业只取前几个技能循环，次数集中（真实循环的近似），避免摊到全技能表。
    gcd_rows = (_GCD_ROWS.get(job) or [])[:3]
    ogcd_rows = (_OGCD_ROWS.get(job) or [])[:4]
    potion_id = _potion_guid_for(index, ext_id)
    gi = 0
    for phase, w_start, w_end in windows:
        t = w_start + 3000
        potion_at = w_start + 8000 if phase == 2 else None
        while t < w_end - 2000:
            if potion_at is not None and abs(t - potion_at) < GCD_CYCLE_MS:
                events.append((potion_at, potion_id))
                potion_at = None
                continue
            # D2 个人断档：P3 开始后 32~41 秒无 GCD（gap 起点落 +0:30 桶）
            if (index == D2_INDEX and phase == 3 and ext_id in GAP_PULLS
                    and w_start + 32000 <= t < w_start + 41000):
                t = w_start + 41000
                continue
            # 全团机制断档：P4 开始后 60~69 秒（全演员同桶 → 机制行）
            if (phase == 4 and ext_id in MECH_PULLS
                    and w_start + 60000 <= t < w_start + 69000):
                t = w_start + 69000
                continue
            if gcd_rows:
                events.append((t, int(gcd_rows[gi % len(gcd_rows)]["action_id"])))
                gi += 1
                if gi % 4 == 0 and ogcd_rows:
                    events.append(
                        (t + 800, int(ogcd_rows[gi % len(ogcd_rows)]["action_id"])))
            t += GCD_CYCLE_MS
        # MT 击杀把 P4 再喝一瓶（第二药窗组）
        if index == 0 and is_kill and phase == 4:
            events.append((w_start + 10000, potion_id))
        # 未知 id（小众技能/新道具）：每把一次，验证聚合隐藏逻辑
        if index == 0 and phase == 2:
            events.append((w_start + 5000, 34559029))
    events.sort(key=lambda e: e[0])
    return events


def fixture_casts(ext_id: int, actor_base: int, is_kill: bool,
                  transitions: list, dur_ms: int) -> dict:
    """返回 {phase: v4 casts_dict}；含 __log 时间流与按窗口统计的 abilities。"""
    starts = [(1, 0)] + [(int(pid), int(st)) for pid, st in transitions]
    windows = [(pid, st, starts[n + 1][1] if n + 1 < len(starts) else dur_ms)
               for n, (pid, st) in enumerate(starts)]
    logs = {str(actor_base + n): _gen_log(n, job, ext_id, is_kill, windows)
            for n, (_name, _srv, job, _pos) in enumerate(ROSTER)}
    out = {}
    for phase, w_start, w_end in windows:
        casts: dict = {"__v": 4}
        # __log 与生产缓存同形态：只含本窗口事件（P1 带 12s 前探，倒数喝药可归入）。
        log_start = -12000 if phase == 1 else w_start
        for akey, events in logs.items():
            counts: dict[int, dict] = {}
            for t, aid in events:
                if not (w_start <= t < w_end):
                    continue
                counts.setdefault(aid, 0)
                counts[aid] += 1
            rows = [{"id": aid, "name": _NAME_BY_ID.get(aid, f"#{aid}"),
                     "casts": n,
                     "consumable": aid in (POTION_MAIN["id"] + ITEM_GUID_OFFSET, POTION_SUB["id"] + ITEM_GUID_OFFSET)}
                    for aid, n in counts.items()]
            casts[akey] = sorted(rows, key=lambda item: (-int(item["casts"]), str(item["name"])))
        casts["__log"] = {akey: [e for e in events if log_start <= e[0] < w_end]
                          for akey, events in logs.items()}
        out[phase] = casts
    return out


# (外部 fight_id, 开始(local), dur_ms, transitions[(phase_id, start)], last_phase, is_kill, fight_pct)
today = datetime.now(TZ).date()
d0 = today - timedelta(days=2)
d1 = today - timedelta(days=1)
FIGHTS = [
    (1, local(d0.year, d0.month, d0.day, 21, 5), 420000,
     [(2, 120000), (3, 240000), (4, 330000)], 4, 1, 100.0),
    (2, local(d0.year, d0.month, d0.day, 21, 55), 300000,
     [(2, 115000), (3, 235000), (4, 290000)], 4, 0, 12.5),
    (3, local(d1.year, d1.month, d1.day, 21, 2), 415000,
     [(2, 110000), (3, 230000), (4, 320000)], 4, 1, 100.0),
    (4, local(d1.year, d1.month, d1.day, 21, 45), 260000,
     [(2, 118000)], 2, 0, 58.7),
    (5, local(today.year, today.month, today.day, 20, 35), 430000,
     [(2, 122000), (3, 245000), (4, 335000)], 4, 1, 100.0),
    (6, local(today.year, today.month, today.day, 21, 25), 405000,
     [(2, 119000), (3, 238000), (4, 328000)], 4, 0, 3.1),
]

with SessionLocal() as db:
    project = Project(
        name="目视冒烟·轻量级4层",
        content_type="savage",
        zone_id=ENCOUNTER_ID,
        status="progging",
        note=("攻略优先级：P3 雷云后的雷云之刃换位。\n"
              "装备分配：本周武器箱给 D1。\n"
              "请假请提前一天在群里说。"),
    )
    db.add(project)
    db.flush()
    project.pid = generate_unique_pid(db)

    chars = []
    for name, srv, job, pos in ROSTER:
        c = Character(project_id=project.id, name=name, name_norm=name.lower(),
                      server=srv, server_norm=srv.lower(), job=job)
        db.add(c)
        db.flush()
        chars.append(c)
        db.add(RosterAssignment(
            project_id=project.id, character_id=c.id, job=job, position=pos,
            kind="regular", starts_on="2026-11-20", ends_on=None))

    db.add(ProjectLink(project_id=project.id, label="攻略文档",
                       url="https://example.com/guide", sort_order=1))
    db.add(ProjectLink(project_id=project.id, label="第一视角视频",
                       url="https://example.com/vod", sort_order=2))
    db.add(CalendarDayNote(project_id=project.id,
                           day=today.isoformat(), text="今晚清 CD，明晚加练 P4"))

    first_start = ms(FIGHTS[0][1])
    last_end = ms(FIGHTS[-1][1]) + FIGHTS[-1][2]
    # 两次上班记录（overview 页的「最近 5 次上班」）：21:00–23:30。
    for day, hh0, kind in ((d0, 21, "raid"), (d1, 21, "raid")):
        s_start = ms(local(day.year, day.month, day.day, hh0))
        s_end = s_start + 150 * 60_000
        db.add(RaidSession(project_id=project.id, start_at=s_start, end_at=s_end,
                           kind=kind, kind_source="auto", note=None))
    report = Report(project_id=project.id, host="cn", code="VISUALTEST01",
                    url="https://cn.fflogs.com/reports/VISUALTEST01",
                    title="轻量级4层 开荒与伐木", start_at=first_start - 60000,
                    end_at=last_end + 60000, revision=1, visibility="public",
                    zone_name=ZONE_NAME, encounter_id=ENCOUNTER_ID,
                    encounter_name="假想敌·轻量级4", phase_meta=PHASE_META_REPORT,
                    sync_status="ok")
    db.add(report)
    db.flush()

    for ext_id, start_local, dur, transitions, last_phase, is_kill, pct in FIGHTS:
        start_at = ms(start_local)
        fight = Fight(
            report_id=report.id, project_id=project.id, fight_id=ext_id,
            encounter_id=ENCOUNTER_ID, zone_name=ZONE_NAME,
            start_at=start_at, end_at=start_at + dur, dur_ms=dur,
            is_kill=is_kill, is_trash=0, boss_pct=pct if is_kill else None,
            fight_pct=pct, last_phase=last_phase,
            phase_json=json.dumps(
                [{"id": pid, "startTime": st} for pid, st in transitions],
                separators=(",", ":")),
            phase_meta=PHASE_META_FIGHT,
        )
        db.add(fight)
        db.flush()

        actor = 100 * ext_id
        windows = usable_windows(fight)
        fight_casts = fixture_casts(ext_id, actor, bool(is_kill), transitions, dur)
        for window in windows:
            players = []
            for index, ((name, srv, job, pos), char) in enumerate(zip(ROSTER, chars)):
                jitter = 1.0 + (((ext_id * 13 + index * 7 + window.phase * 3) % 11) - 5) / 50.0
                n = round(JOBS_N[job] * jitter, 1)
                players.append({
                    "actor_id": actor + index,
                    "name": name,
                    "server": srv,
                    "job": job,
                    "character_id": char.id,
                    "is_guest": False,
                    "n": n,
                    "r": round(n * 0.94, 1),
                    "a": round(n * 1.05, 1),
                    "active_ms": int(window.window_ms * 0.95),
                    "active_pct": 95.0,
                })
            db.add(FightPhaseDps(
                fight_id=fight.id, phase=window.phase,
                window_ms=window.window_ms, downtime_ms=0,
                team_damage=round(sum(p["n"] for p in players), 1),
                players_json=json.dumps(players, ensure_ascii=False, separators=(",", ":")),
                casts_json=json.dumps(fight_casts[int(window.phase)], ensure_ascii=False,
                                      separators=(",", ":")),
                report_revision=1))
        for index, ((name, srv, job, pos), char) in enumerate(zip(ROSTER, chars)):
            db.add(FightParticipant(
                fight_id=fight.id, actor_id=actor + index, character_id=char.id,
                name_snapshot=name, server_snapshot=srv, job=job,
                role=("tank" if pos in ("MT", "ST") else
                      "healer" if pos in ("H1", "H2") else "dps"),
                matched_by="link", is_guest=0))
        if ext_id == 6:
            # 替补身份：疾风第 6 场以 RPR 参战（名册只登记了 NIN 身份），
            # 该场严格匹配落不到任何 assignment，用于名册页「未登记 ×N」徽标。
            db.add(FightParticipant(
                fight_id=fight.id, actor_id=699, character_id=chars[5].id,
                name_snapshot="疾风", server_snapshot="太阳海岸", job="RPR",
                role="dps", matched_by="link", is_guest=0))
    # 项目默认口径设为 rdps：验证设置页下拉回显与 DPS 页默认口径回落。
    set_dps_metric(db, project.id, "rdps")
    db.commit()
    PID = project.pid
    PROJ_ID = project.id
    MT_CID = chars[0].id
    D2_CID = chars[5].id

# MT（PLD）的首个 GCD 技能 id，供施法分析出图页单技能模式使用。
MT_GCD_ID = int((_GCD_ROWS.get("PLD") or [{}])[0].get("action_id") or 0)

# 本周 / 下周班次（本地周一为一周之始，与 schedule 出图页同口径）。
monday = today - timedelta(days=today.weekday())
occ_rows = [
    (monday + timedelta(days=2), 21, 23),   # 本周三
    (monday + timedelta(days=3), 21, 23),   # 本周四
    (monday + timedelta(days=9), 20, 22),   # 下周三
]
with SessionLocal() as db:
    for day, hh0, hh1 in occ_rows:
        start = ms(local(day.year, day.month, day.day, hh0))
        end = ms(local(day.year, day.month, day.day, hh1))
        db.add(ScheduleOccurrence(project_id=PROJ_ID, occ_date=day.isoformat(),
                                  start_at=start, end_at=end, kind="scheduled"))
    db.commit()

print(f"[seed] project={PROJ_ID} pid={PID} mt_cid={MT_CID}")

# ---------------------------------------------------------------- 截图
from playwright.sync_api import sync_playwright  # noqa: E402

BASE_URL = f"http://127.0.0.1:{PORT}"
RENDER_PAGES = [
    ("help", f"{BASE_URL}/render/help.html", 760),
    ("intro", f"{BASE_URL}/render/intro.html?project={PROJ_ID}", 760),
    ("overview", f"{BASE_URL}/render/overview.html?project={PROJ_ID}", 760),
    ("dps", f"{BASE_URL}/render/dps.html?project={PROJ_ID}&phase=2&metric=rdps", 760),
    ("dps_identity", f"{BASE_URL}/render/dps.html?project={PROJ_ID}&phase=4&metric=ndps&identity=i:1", 760),
    ("casts_gcd", f"{BASE_URL}/render/casts.html?project={PROJ_ID}&phase=3&identity=i:1&mode=gcd", 900),
    ("casts_gcd_d2", f"{BASE_URL}/render/casts.html?project={PROJ_ID}&phase=3&identity=i:6&mode=gcd&range=30d", 900),
    ("casts_skill", f"{BASE_URL}/render/casts.html?project={PROJ_ID}&phase=2&identity=i:1&mode=skill&action_id={MT_GCD_ID}", 900),
    ("casts_potion", f"{BASE_URL}/render/casts.html?project={PROJ_ID}&identity=i:1&mode=potion", 900),
    ("schedule", f"{BASE_URL}/render/schedule.html?project={PROJ_ID}", 760),
    ("progress", f"{BASE_URL}/render/progress.html?project={PROJ_ID}", 760),
]
# SPA 数据走 AstrBot 视图桥（window.AstrBotPluginView.apiPost），独立冒烟没有
# Dashboard，这里注入一个直连本服务的桥垫片；路由在 location.hash 里，所以
# 目标地址用 /#/p/{id}?tab=... 形式。
BRIDGE_JS = """
window.AstrBotPluginView = {
  ready: () => Promise.resolve(),
  apiPost: async (tunnel, args) => {
    const { method = "GET", path = "/", query = {}, body = null } = args || {};
    const url = new URL("/api/v1" + path, location.origin);
    for (const [k, v] of Object.entries(query || {})) {
      if (Array.isArray(v)) v.forEach((x) => url.searchParams.append(k, x));
      else if (v !== undefined && v !== null) url.searchParams.set(k, v);
    }
    const res = await fetch(url.toString(), {
      method,
      headers: body != null ? { "Content-Type": "application/json" } : undefined,
      body: body != null ? JSON.stringify(body) : undefined,
    });
    let data = null;
    try { data = await res.json(); } catch { data = null; }
    if (!res.ok) {
      const detail = data && data.detail ? data.detail : res.statusText;
      throw new Error("[" + res.status + "] " + detail);
    }
    return data;
  },
};
"""

SPA_PAGES = [
    ("spa_home", f"{BASE_URL}/#/manage", 1366),
    ("spa_settings", f"{BASE_URL}/#/p/{PROJ_ID}?tab=settings", 1366),
    ("spa_kanban", f"{BASE_URL}/#/p/{PROJ_ID}?tab=kanban", 1366),
    ("spa_roster", f"{BASE_URL}/#/p/{PROJ_ID}?tab=roster", 1366),
    ("spa_dps", f"{BASE_URL}/#/p/{PROJ_ID}?tab=dps", 1366),
]

results = []
pw = sync_playwright().start()
browser = pw.chromium.launch()
try:
    for name, url, width in RENDER_PAGES:
        page = browser.new_page(viewport={"width": width, "height": 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        try:
            page.goto(url, wait_until="load", timeout=30_000)
            page.wait_for_function("window.__render_done === true", timeout=30_000)
            render_error = page.evaluate("window.__render_error || null")
            path = out / f"{name}.png"
            page.screenshot(path=str(path), full_page=True)
            status = f"render_error={render_error}" if render_error else "ok"
            if render_error or errors:
                status += f" console={errors[:3]}"
            print(f"[shot] {name}: {status}")
            results.append((name, status))
        except Exception as exc:
            print(f"[shot] {name}: FAILED {exc} console={errors[:3]}")
            results.append((name, f"FAILED {exc}"))
        finally:
            page.close()
    for name, url, width in SPA_PAGES:
        context = browser.new_context(viewport={"width": width, "height": 1500})
        context.add_init_script(BRIDGE_JS)
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        try:
            page.goto(url, wait_until="load", timeout=30_000)
            page.wait_for_load_state("networkidle", timeout=30_000)
            page.wait_for_timeout(800)
            path = out / f"{name}.png"
            page.screenshot(path=str(path), full_page=False)
            status = "ok" + (f" console={errors[:3]}" if errors else "")
            print(f"[shot] {name}: {status}")
            results.append((name, status))
        except Exception as exc:
            print(f"[shot] {name}: FAILED {exc} console={errors[:3]}")
            results.append((name, f"FAILED {exc}"))
        finally:
            context.close()
finally:
    browser.close()
    pw.stop()

bad = [r for r in results if r[1] != "ok"]
server.should_exit = True
if bad:
    print(f"VISUAL_CHECK_DONE_WITH_ISSUES {len(bad)}/{len(results)}")
    raise SystemExit(1)
print("VISUAL_CHECK_OK")
