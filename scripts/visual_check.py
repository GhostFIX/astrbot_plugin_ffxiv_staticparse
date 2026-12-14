"""目视检查：真实 uvicorn 实例 + 合成数据 + Playwright 截图。

覆盖 6 个出图页（help/intro/overview/dps/schedule/progress）与前端 SPA
（首页项目卡 /p/{id}?tab=settings /p/{id}?tab=kanban），PNG 落盘后由人工
（或 ReadMediaFile）逐张核对。渲染页失败信号 = 窗口.__render_error。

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

from ffxivsp.main import app  # noqa: E402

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

# (外部 fight_id, 开始(local), dur_ms, transitions[(phase_id, start)], last_phase, is_kill, fight_pct)
today = datetime.now(TZ).date()
d0 = today - timedelta(days=2)
d1 = today - timedelta(days=1)
FIGHTS = [
    (1, local(d0.year, d0.month, d0.day, 21, 5), 420000,
     [(2, 120000), (3, 240000), (4, 330000)], 4, 1, 100.0),
    (2, local(d0.year, d0.month, d0.day, 21, 55), 300000,
     [(2, 115000), (3, 235000)], 3, 0, 34.2),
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
                casts_json='{"__v":2}',
                report_revision=1))
        for index, ((name, srv, job, pos), char) in enumerate(zip(ROSTER, chars)):
            db.add(FightParticipant(
                fight_id=fight.id, actor_id=actor + index, character_id=char.id,
                name_snapshot=name, server_snapshot=srv, job=job,
                role=("tank" if pos in ("MT", "ST") else
                      "healer" if pos in ("H1", "H2") else "dps"),
                matched_by="link", is_guest=0))
    db.commit()
    PID = project.pid
    PROJ_ID = project.id
    MT_CID = chars[0].id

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
    ("dps_identity", f"{BASE_URL}/render/dps.html?project={PROJ_ID}&phase=4&metric=ndps&identity=c:{MT_CID}", 760),
    ("schedule", f"{BASE_URL}/render/schedule.html?project={PROJ_ID}", 760),
    ("progress", f"{BASE_URL}/render/progress.html?project={PROJ_ID}", 760),
]
SPA_PAGES = [
    ("spa_home", f"{BASE_URL}/", 1366),
    ("spa_settings", f"{BASE_URL}/p/{PROJ_ID}?tab=settings", 1366),
    ("spa_kanban", f"{BASE_URL}/p/{PROJ_ID}?tab=kanban", 1366),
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
        page = browser.new_page(viewport={"width": width, "height": 1500})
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
            page.close()
finally:
    browser.close()
    pw.stop()

bad = [r for r in results if r[1] != "ok"]
server.should_exit = True
if bad:
    print(f"VISUAL_CHECK_DONE_WITH_ISSUES {len(bad)}/{len(results)}")
    raise SystemExit(1)
print("VISUAL_CHECK_OK")
