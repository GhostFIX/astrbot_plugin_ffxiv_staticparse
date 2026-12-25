"""施法分析内存缓存：单飞、主动过期、字节预算、代际清理与真实库解析测试。"""
from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from ffxivsp.core.db import Base  # noqa: E402
from ffxivsp.models import (  # noqa: E402
    Character, Fight, FightParticipant, FightPhaseDps, Project, Report, RosterAssignment,
)
from ffxivsp.services import analysis, skilldb  # noqa: E402
from ffxivsp.services.dps import CASTS_VERSION  # noqa: E402


def _fake_pull(n_events: int = 10) -> list:
    return [SimpleNamespace(logs={10: [[i * 1000, 12345] for i in range(n_events)]},
                            identities={})]


class AnalysisCacheTest(unittest.TestCase):
    def setUp(self):
        self._old = (analysis._COLLECT_CACHE_TTL,
                     analysis._COLLECT_CACHE_MAX_BYTES,
                     analysis._COLLECT_CACHE_MAX)
        analysis.clear_collect_cache()
        with analysis._collect_cache_lock:
            analysis._collect_inflight.clear()

    def tearDown(self):
        analysis.clear_collect_cache()
        with analysis._collect_cache_lock:
            analysis._collect_inflight.clear()
        (analysis._COLLECT_CACHE_TTL,
         analysis._COLLECT_CACHE_MAX_BYTES,
         analysis._COLLECT_CACHE_MAX) = self._old

    def test_single_flight_coalesces_concurrent_misses(self):
        lock = threading.Lock()
        calls = 0
        barrier = threading.Barrier(10)

        def slow_build(db, project_id, phase=None, range_code="all"):
            nonlocal calls
            with lock:
                calls += 1
            time.sleep(0.12)
            return _fake_pull()

        with mock.patch.object(analysis, "_collect_revision", return_value=("r1",)), \
             mock.patch.object(analysis, "_collect_pull_casts_impl", side_effect=slow_build):
            def worker():
                barrier.wait(timeout=2.0)
                return analysis.collect_pull_casts(None, 1, phase=2, range_code="all")

            with ThreadPoolExecutor(max_workers=10) as pool:
                results = list(pool.map(lambda _: worker(), range(10)))

        self.assertEqual(calls, 1)
        self.assertTrue(all(r is results[0] for r in results))
        self.assertEqual(len(analysis._collect_cache), 1)
        self.assertGreater(analysis._collect_cache_bytes, 0)

    def test_expired_entries_purged_on_next_access(self):
        analysis._COLLECT_CACHE_TTL = 0.05
        with mock.patch.object(analysis, "_collect_revision", return_value=("r1",)), \
             mock.patch.object(analysis, "_collect_pull_casts_impl",
                               side_effect=lambda *a, **k: _fake_pull()):
            analysis.collect_pull_casts(None, 1, phase=1)
            self.assertIn((1, 1, "all"), analysis._collect_cache)
            time.sleep(0.08)
            # 请求另一个键触发全局过期清扫，phase=1 的过期大列表不能继续留在内存。
            analysis.collect_pull_casts(None, 1, phase=2)
            self.assertNotIn((1, 1, "all"), analysis._collect_cache)
            self.assertIn((1, 2, "all"), analysis._collect_cache)

    def test_byte_budget_eviction_and_oversized_entry_not_retained(self):
        analysis._COLLECT_CACHE_MAX_BYTES = 1000
        analysis._COLLECT_CACHE_MAX = 10
        sizes = {1: 400, 2: 400, 3: 400, 9: 5000}
        payload = {k: [f"item-{k}"] for k in sizes}

        def size_of(pulls):
            return sizes[int(pulls[0].split("-")[1])]

        with mock.patch.object(analysis, "_collect_revision", return_value=("r1",)), \
             mock.patch.object(analysis, "_estimate_pulls_bytes", side_effect=size_of), \
             mock.patch.object(analysis, "_collect_pull_casts_impl",
                               side_effect=lambda db, pid, phase=None, range_code="all":
                               payload[phase]):
            for p in (1, 2, 3):
                analysis.collect_pull_casts(None, 1, phase=p)
            # 预算 1000 只能容下最后两个 400：LRU 淘汰 phase=1。
            self.assertNotIn((1, 1, "all"), analysis._collect_cache)
            self.assertIn((1, 2, "all"), analysis._collect_cache)
            self.assertIn((1, 3, "all"), analysis._collect_cache)
            self.assertLessEqual(analysis._collect_cache_bytes, 1000)

            # 单条目超过总预算时仍返回给当前调用者，但不写入常驻缓存。
            big = analysis.collect_pull_casts(None, 1, phase=9)
            self.assertEqual(big, payload[9])
            self.assertNotIn((1, 9, "all"), analysis._collect_cache)
            self.assertLessEqual(analysis._collect_cache_bytes, 1000)

    def test_clear_during_build_prevents_stale_reinsert(self):
        started = threading.Event()
        release = threading.Event()
        result_box = []

        def build(*args, **kwargs):
            started.set()
            release.wait(timeout=3.0)
            return _fake_pull()

        with mock.patch.object(analysis, "_collect_revision", return_value=("r1",)), \
             mock.patch.object(analysis, "_collect_pull_casts_impl", side_effect=build):
            t = threading.Thread(
                target=lambda: result_box.append(analysis.collect_pull_casts(None, 1, phase=1)),
                daemon=True)
            t.start()
            self.assertTrue(started.wait(timeout=2.0))
            analysis.clear_collect_cache()
            release.set()
            t.join(timeout=3.0)

        self.assertEqual(len(result_box), 1)  # 当前请求仍能拿到结果
        self.assertEqual(len(analysis._collect_cache), 0)
        self.assertEqual(analysis._collect_cache_bytes, 0)
        self.assertEqual(len(analysis._collect_inflight), 0)

    def test_builder_failure_unblocks_all_waiters_and_recovers(self):
        barrier = threading.Barrier(5)
        lock = threading.Lock()
        calls = 0

        def flaky_build(*args, **kwargs):
            nonlocal calls
            with lock:
                calls += 1
            time.sleep(0.08)
            raise RuntimeError("模拟数据库读取失败")

        with mock.patch.object(analysis, "_collect_revision", return_value=("r1",)), \
             mock.patch.object(analysis, "_collect_pull_casts_impl", side_effect=flaky_build):
            def worker():
                barrier.wait(timeout=2.0)
                try:
                    analysis.collect_pull_casts(None, 1, phase=1)
                    return "no-error"
                except Exception as exc:
                    return str(exc)

            with ThreadPoolExecutor(max_workers=5) as pool:
                outcomes = list(pool.map(lambda _: worker(), range(5)))

        self.assertEqual(calls, 1)
        self.assertTrue(all(o == "模拟数据库读取失败" for o in outcomes))
        self.assertEqual(len(analysis._collect_inflight), 0)
        self.assertEqual(len(analysis._collect_cache), 0)

        with mock.patch.object(analysis, "_collect_revision", return_value=("r1",)), \
             mock.patch.object(analysis, "_collect_pull_casts_impl",
                               side_effect=lambda *a, **k: _fake_pull()):
            self.assertEqual(len(analysis.collect_pull_casts(None, 1, phase=1)), 1)


class RealDbCollectPullCastsTest(unittest.TestCase):
    """真实 SQLite 内存库验证：只滤内存驻留，不改变身份与 GCD 分析结果。"""

    def setUp(self):
        analysis.clear_collect_cache()
        self.engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)
        pack = skilldb._skills_pack(100)
        gcd_id = next(int(r["action_id"]) for r in pack.values()
                      if r.get("action_category") in (2, 3))

        base_ms = 1_704_067_200_000  # 2024-01-01 UTC
        roster_events = [[i * 2500, gcd_id] for i in range(50)]
        guest_events = [[i * 700, gcd_id + 1] for i in range(500)]  # 非名册玩家海量事件
        casts = {
            "__v": CASTS_VERSION,
            "__log": {"10": roster_events, "20": guest_events},
            "__down": [],
            "__uta": {},
        }
        players = [
            {"actor_id": 10, "character_id": 1, "name": "在队成员", "server": "陆行鸟",
             "job": "黑魔法师", "active_ms": 170000},
            {"actor_id": 20, "character_id": None, "name": "路人外援", "server": "陆行鸟",
             "job": "黑魔法师", "active_ms": 170000},
        ]
        with self.Session() as db:
            db.add(Project(id=1, name="测试固定队"))
            db.add(Report(id=1, project_id=1, host="cn", code="ABC123",
                          start_at=base_ms, end_at=base_ms + 180_000, revision=1))
            db.add(Fight(id=1, report_id=1, project_id=1, fight_id=1, encounter_id=1001,
                         start_at=base_ms, end_at=base_ms + 180_000, dur_ms=180_000,
                         is_kill=1, is_trash=0, last_phase=1, phase_json="[]"))
            db.add(Character(id=1, project_id=1, name="在队成员", name_norm="在队成员",
                             server="陆行鸟", server_norm="陆行鸟", job="黑魔法师"))
            db.add(RosterAssignment(project_id=1, character_id=1, job="黑魔法师",
                                    position="D1", kind="regular", starts_on="2023-12-01"))
            db.add(FightParticipant(fight_id=1, actor_id=10, character_id=1,
                                    name_snapshot="在队成员", server_snapshot="陆行鸟",
                                    job="黑魔法师"))
            db.add(FightParticipant(fight_id=1, actor_id=20, character_id=None,
                                    name_snapshot="路人外援", server_snapshot="陆行鸟",
                                    job="黑魔法师"))
            db.add(FightPhaseDps(fight_id=1, phase=1, window_ms=180_000, downtime_ms=0,
                                 team_damage=1000, players_json=json.dumps(players, ensure_ascii=False),
                                 casts_json=json.dumps(casts), report_revision=1,
                                 fetched_at=base_ms + 1_000_000))
            db.commit()

    def tearDown(self):
        analysis.clear_collect_cache()
        self.engine.dispose()

    def test_cached_objects_are_lightweight_and_analysis_unchanged(self):
        with self.Session() as db:
            pulls1 = analysis.collect_pull_casts(db, 1, phase=1, range_code="all")
            self.assertEqual(len(pulls1), 1)
            p = pulls1[0]
            self.assertIsNone(p.row)       # 不再持有原始 casts_json / players_json 的 ORM 行
            self.assertEqual(p.abilities, {})
            self.assertIn(10, p.logs)      # 名册成员日志完整保留
            self.assertNotIn(20, p.logs)   # 非名册成员事件流不进入缓存
            self.assertEqual(len(p.logs[10]), 50)
            self.assertEqual(len(p.identities), 1)

            identity_key = next(iter(p.identities))
            overview1 = analysis.phase_gcd_overview(pulls1, identity_key)
            self.assertEqual(overview1["attended"], 1)
            self.assertIsNotNone(overview1["median"])

            # 第二次同参数调用命中内存缓存，返回同一列表但计算结果一致。
            pulls2 = analysis.collect_pull_casts(db, 1, phase=1, range_code="all")
            self.assertIs(pulls1, pulls2)
            overview2 = analysis.phase_gcd_overview(pulls2, identity_key)
            self.assertEqual(overview1, overview2)

            # 数据库里原始 v5 JSON 仍然原样保留，后续扩展随时可读。
            raw_row = db.query(FightPhaseDps).filter_by(fight_id=1, phase=1).one()
            self.assertIn('"__v"', raw_row.casts_json)
            self.assertIn('"20"', raw_row.casts_json)


if __name__ == "__main__":
    unittest.main()
