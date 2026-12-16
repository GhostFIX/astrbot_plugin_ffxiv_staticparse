"""二期施法分析引擎单测：GCD 利用率 / 断档热图 / 药窗分组排名。

直接构造 PullCasts 替身（SimpleNamespace），不走 DB。
运行（venv python）：python -m unittest scripts.test_analysis -v
"""

import sys
import json
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ffxivsp.services import analysis  # noqa: E402

REPO_SKILLS = Path(__file__).resolve().parent.parent / "data" / "skills"


def _real_ids() -> tuple[int, int, int, int]:
    """从 100 档技能包取真实 (GCD, GCD, oGCD, 爆发药 item) id。"""
    import json
    rows = json.loads((REPO_SKILLS / "100" / "skills.json").read_text(encoding="utf-8"))
    rows = rows.get("skills", rows)
    gcd = [int(r["action_id"]) for r in rows
           if r.get("action_category") in (2, 3) and not r.get("is_pvp")]
    ogcd = [int(r["action_id"]) for r in rows
            if r.get("action_category") == 4 and not r.get("is_pvp")]
    items = json.loads((REPO_SKILLS / "items.json").read_text(encoding="utf-8"))
    items = items.get("items", items)
    potion = int(items[0]["item_id"])
    return gcd[0], gcd[1], ogcd[0], potion


GCD_A, GCD_B, OGCD_A, POTION = _real_ids()
LEVEL = 100


def make_window(start=0, end=120_000, phase=3):
    return SimpleNamespace(start_ms=start, end_ms=end, phase=phase)


def make_pull(fid, logs, identities, start=0, end=120_000, phase=3,
              dur_ms=400_000):
    fight = SimpleNamespace(id=fid, start_at=1_700_000_000_000 + fid * 600_000,
                            dur_ms=dur_ms, is_kill=1)
    row = SimpleNamespace()
    return analysis.PullCasts(
        fight=fight, window=make_window(start, end, phase), row=row, level=LEVEL,
        identities=identities, logs=logs, abilities={},
    )


def idents(*specs):
    """specs: (key, actor_id, position)；active_ms 给满窗口。"""
    return {key: {"actor_id": aid, "name": key, "server": "s", "job": "BLM",
                  "position": pos, "active_ms": 120_000}
            for key, aid, pos in specs}


def uniform_log(start, end, cycle=2500, aids=(GCD_A, GCD_B)):
    """满覆盖 GCD 时间流（首尾贴窗），每 4 个插一个能力技。"""
    events = []
    i = 0
    t = start
    while t <= end - cycle:
        events.append((t, aids[i % len(aids)]))
        i += 1
        if i % 4 == 0:
            events.append((t + 800, OGCD_A))
        t += cycle
    return events


class TestGcdAnalysis(unittest.TestCase):
    def test_full_coverage(self):
        log = uniform_log(0, 120_000)
        result = analysis.gcd_analysis(log, make_window(), 120_000, LEVEL)
        self.assertIsNotNone(result)
        self.assertEqual(result["util_pct"], 100.0)
        self.assertEqual(result["gaps"], [])

    def test_gaps_detected(self):
        log = uniform_log(0, 120_000)
        # 手动制造 30~40s 断档：删掉落在区间的 GCD 事件。
        log = [(t, a) for t, a in log
               if not (30_000 <= t <= 40_000 and a in (GCD_A, GCD_B))]
        result = analysis.gcd_analysis(log, make_window(), 120_000, LEVEL)
        self.assertTrue(result["gaps"])
        seg = result["gaps"][0]
        self.assertGreaterEqual(seg["start_rel_ms"], 25_000)
        self.assertGreaterEqual(seg["dur_ms"], 5000)
        self.assertLess(result["util_pct"], 98.0)


class TestGapsHeatmap(unittest.TestCase):
    def _pull(self, fid, d2_gap, others_gap, phase_start=0):
        logs = {}
        events_d = uniform_log(phase_start, phase_start + 120_000)
        if d2_gap:
            events_d = [(t, a) for t, a in events_d
                        if not (phase_start + 32_000 <= t <= phase_start + 41_000
                                and a in (GCD_A, GCD_B))]
        logs[2] = events_d   # D2 演员
        for aid in (1, 3):   # D1 / D3：机制行需要全员同桶断档
            events_o = uniform_log(phase_start, phase_start + 120_000)
            if others_gap:
                events_o = [(t, a) for t, a in events_o
                            if not (phase_start + 60_000 <= t <= phase_start + 69_000
                                    and a in (GCD_A, GCD_B))]
            logs[aid] = events_o
        return make_pull(fid, logs, idents(("d1", 1, "D1"), ("d2", 2, "D2"), ("d3", 3, "D3")))

    def test_alert_and_mechanism(self):
        pulls = [self._pull(i, d2_gap=i in (1, 2, 3, 5), others_gap=i in (1, 2, 3))
                 for i in range(1, 7)]
        data = analysis.gaps_heatmap(pulls)
        self.assertIsNotNone(data)
        buckets = {r["bucket"]: r for r in data["rows"]}
        # D2 断档桶（+0:30）应触发提醒
        self.assertTrue(any(a["identity_key"] == "d2" for a in data["alerts"]),
                        f"alerts={data['alerts']}")
        # 全团集体断档桶应标记为机制行
        mech_buckets = [b for b, r in buckets.items() if r["is_mechanism"]]
        self.assertTrue(mech_buckets)
        # 机制行不产生提醒
        for a in data["alerts"]:
            self.assertFalse(buckets[a["bucket"]]["is_mechanism"])

    def test_too_few_pulls(self):
        pulls = [self._pull(i, d2_gap=True, others_gap=False) for i in range(1, 4)]
        self.assertIsNone(analysis.gaps_heatmap(pulls))


class TestPotionGrouping(unittest.TestCase):
    def _window(self, fid, t_ms, sequence, potency, trunc=0, phase=2):
        return {"identity_key": "d4", "fight_id": fid, "label": f"12-{fid:02d} 第{fid}把",
                "date": 1_700_000_000_000 + fid * 600_000, "is_kill": True,
                "t_ms": t_ms, "phase": phase, "trunc_ms": trunc,
                "gcd": sum(1 for a in sequence if a in (GCD_A, GCD_B)),
                "ogcd": sum(1 for a in sequence if a == OGCD_A),
                "potency": potency, "sequence": sequence, "potion_id": POTION,
                "level": LEVEL}

    def test_cluster_split_and_ungrouped(self):
        wins = [self._window(1, 100_000, [GCD_A, GCD_A], 1000),
                self._window(2, 110_000, [GCD_A, GCD_A], 1000),
                self._window(3, 115_000, [GCD_A, GCD_A], 1000),
                self._window(4, 300_000, [GCD_A], 500),
                self._window(5, 305_000, [GCD_A], 500)]
        groups, ungrouped = analysis._cluster_windows(wins)
        self.assertEqual(len(groups), 1)          # >20s 切组
        self.assertEqual(len(ungrouped), 2)         # 小组 <3 归未分组

    def test_summarize_modal_best_worst(self):
        seq_main = [GCD_A, OGCD_A, GCD_B]
        wins = [self._window(i, 100_000 + i * 1000, seq_main, 1200) for i in (1, 2, 3)]
        wins.append(self._window(4, 104_000, [GCD_B, GCD_A, GCD_A, OGCD_A], 900))
        summaries, _un = analysis._cluster_windows(wins)
        summary = summaries[0]
        self.assertEqual(summary["modal"]["agree"], 3)
        self.assertEqual(summary["modal"]["of"], 4)
        self.assertEqual(list(summary["modal"]["sequence"]), seq_main)
        self.assertEqual(summary["best"]["potency"], 1200)
        self.assertEqual(summary["worst"]["potency"], 900)

    def test_truncated_excluded_from_ranking_pool(self):
        seq = [GCD_A, GCD_A]
        wins = [self._window(i, 100_000 + i * 1000, seq, 1000 + i * 100) for i in (1, 2)]
        wins.append(self._window(3, 103_000, seq, 50_000, trunc=28_000))
        summaries, _un = analysis._cluster_windows(wins)
        summary = summaries[0]
        # 截断把（威力虚高 50000）不得进 best/worst 排名池
        self.assertNotEqual(summary["best"]["potency"], 50_000)
        self.assertEqual(summary["truncated"], 1)


class TestAbcAlignment(unittest.TestCase):
    """0.2.1 全对齐 xivanalysis AlwaysBeCasting 的口径测试。

    真实技能样本（100 档技能包）：
    - HARDCAST = 冰封(154)：吟唱 3.5s 复唱 2.5s → 占用 3.6s（含 100ms 动画锁）
    - INSTANT_A/B = 日珥斩(16457) / 沥血剑(3538)：瞬发 2.5s 复唱
    """

    HARDCAST = 154
    INSTANT_A = 16457
    INSTANT_B = 3538

    def _uniform(self, aid, cycle, end=120_000, start=0):
        events = []
        t = start
        while t <= end - cycle:
            events.append((t, aid))
            t += cycle
        return events

    def test_hardcast_chain_full_coverage_no_false_gaps(self):
        """读条链：占用 = max(吟唱+动画锁, 复唱) = 3.6s。

        33 个 GCD @3600ms：首个 @0 按预读计 100ms（0-3500+3600），
        覆盖 = 100 + 32×3600 = 115300 → 96.08；间隔 3.6s < 6s 无断档。
        """
        log = self._uniform(self.HARDCAST, 3600)
        result = analysis.gcd_analysis(log, make_window(), 120_000, LEVEL)
        self.assertIsNotNone(result)
        self.assertEqual(result["util_pct"], 96.08)
        self.assertEqual(result["gaps"], [])

    def test_caster_tax_and_long_recast(self):
        """红宝石毁荡：吟唱 2.8s(≥2.5 → +100ms 税) 复唱 3.0s → 占用 3.0s；
        38 个 @3100ms 连续施放不构成断档；首个 @0 按预读计 200ms
        （0-2800+3000），覆盖 = 200 + 37×3000 = 111200 → 92.67。"""
        rows = json.loads((REPO_SKILLS / "100" / "skills.json").read_text(encoding="utf-8"))
        rows = rows.get("skills", rows)
        ruby = next(r for r in rows if int(r["action_id"]) == 25817)  # 红宝石毁荡
        self.assertGreaterEqual(float(ruby["cast_time"]), 2.5)
        self.assertEqual(float(ruby["recast_time"]), 3.0)
        log = self._uniform(25817, 3100)
        result = analysis.gcd_analysis(log, make_window(), 120_000, LEVEL)
        self.assertEqual(result["util_pct"], 92.67)
        self.assertEqual(result["gaps"], [])

    def test_speed_factor_from_instant_gaps(self):
        """瞬发 2.31s 间隔 → 速度系数 0.924（cycle_ms≈2310），不构成断档；
        覆盖 = 51×2310 = 117810 → 98.17；仅末尾空转 1 个断档。"""
        log = self._uniform(self.INSTANT_A, 2310)
        result = analysis.gcd_analysis(log, make_window(), 120_000, LEVEL)
        self.assertAlmostEqual(result["cycle_ms"], 2310, delta=5)
        self.assertEqual(result["gaps"], [])
        self.assertAlmostEqual(result["util_pct"], 98.17, places=1)

    def test_downtime_denominator_and_exclusions(self):
        """v5 分母 = 窗口 − downtime（无敌+无法行动合并）；downtime 内的 GCD
        不计占用、断档窗重叠剔除。覆盖率 = 120000 − 5×2500 = 107500，
        分母 108000 → 99.54。"""
        log = self._uniform(self.INSTANT_A, 2500)
        result = analysis.gcd_analysis(log, make_window(), 120_000, LEVEL,
                                       down=[[30_000, 40_000]],
                                       uta=[[60_000, 62_000]])
        self.assertEqual(result["downtime_ms"], 12_000)
        self.assertEqual(result["gaps"], [])
        self.assertEqual(result["coverage_ms"], 107_500)
        self.assertEqual(result["util_pct"], 99.54)

    def test_slidecast_offset(self):
        """硬读条后 2.6s 接瞬发等短间隔链：利用率口径正常，间隔 <6s 无断档。"""
        log = [(0, self.HARDCAST), (2600, self.INSTANT_A),
               (5200, self.INSTANT_A), (7800, self.INSTANT_A),
               (10400, self.INSTANT_A)]
        result = analysis.gcd_analysis(log, make_window(0, 120_000), 120_000, LEVEL)
        self.assertEqual(result["gaps"], [])

    def test_gap_fixed_six_second_threshold(self):
        """断档（旧模型）：相邻 GCD 完成事件间隔 ≥6s 记一个，
        时长 = 间隔 − 该把中位间隔。"""
        log = [(0, self.INSTANT_A), (2500, self.INSTANT_A), (9000, self.INSTANT_A),
               (11500, self.INSTANT_A), (14000, self.INSTANT_A)]
        result = analysis.gcd_analysis(log, make_window(0, 120_000), 120_000, LEVEL)
        self.assertEqual(result["gaps"],
                         [{"start_ms": 2500, "start_rel_ms": 2500,
                           "dur_ms": 4000}])  # 6500 − 中位间隔 2500

    def test_gap_below_threshold_ignored(self):
        """5.9s 间隔（含读条占用的间隔）< 6s 不断档。"""
        log = [(0, self.HARDCAST), (5900, self.HARDCAST), (11800, self.HARDCAST)]
        result = analysis.gcd_analysis(log, make_window(0, 120_000), 120_000, LEVEL)
        self.assertEqual(result["gaps"], [])

    def test_gap_overlapping_downtime_excluded(self):
        """断档与 downtime 重叠 → 剔除（转阶段/无敌不算个人断档）。"""
        log = [(0, self.INSTANT_A), (2500, self.INSTANT_A), (9000, self.INSTANT_A),
               (11500, self.INSTANT_A), (14000, self.INSTANT_A)]
        result = analysis.gcd_analysis(log, make_window(0, 120_000), 120_000, LEVEL,
                                       down=[[3000, 9500]])
        self.assertEqual(result["gaps"], [])

    def test_no_trailing_window(self):
        """末尾空转不计断档（粗粒度事件口径：只看相邻 GCD 间隔）。"""
        log = [(t, self.INSTANT_A) for t in range(0, 90_001, 2500)]
        result = analysis.gcd_analysis(log, make_window(0, 120_000), 120_000, LEVEL)
        self.assertEqual(result["gaps"], [])

    def test_precast_and_end_clamp(self):
        """开场预读（读条起点在窗口前）与结尾截断。"""
        # 预读：冰封 @1000，吟唱起点 -2500 → uptime = 1000 - 3500 + 3600 = 1100
        # 后续瞬发每 2.5s；最后 @117500 占用截断到 120000（2500）
        log = [(1000, self.HARDCAST)] \
            + [(t, self.INSTANT_A) for t in range(4600, 117501, 2500)]
        result = analysis.gcd_analysis(log, make_window(), 120_000, LEVEL)
        self.assertIsNotNone(result["util_pct"])

    def test_softcast_interval_below_threshold(self):
        """软读条链（吟唱 1.5s，如召唤毁荡）间隔 ~2.5s 无断档。"""
        rows = json.loads((REPO_SKILLS / "100" / "skills.json").read_text(encoding="utf-8"))
        rows = rows.get("skills", rows)
        ruin = next(r for r in rows if int(r["action_id"]) == 163)  # 召唤毁荡
        self.assertLess(float(ruin["cast_time"]), 2.5)
        log = [(0, self.INSTANT_A), (3000, 163),
               (5500, 163), (8000, 163), (10500, 163)]
        result = analysis.gcd_analysis(log, make_window(), 120_000, LEVEL)
        self.assertEqual(result["gaps"], [])


class TestRangeCutoff(unittest.TestCase):
    """时间范围过滤：与进度命令同口径（以最后一场战斗为基准往前推）。"""

    def _fights(self, days_spread: int) -> list:
        base = 1_700_000_000_000
        return [SimpleNamespace(start_at=base + d * analysis.DAY_MS)
                for d in range(days_spread)]

    def test_cutoff_relative_to_latest(self):
        fights = self._fights(40)  # 0..39 天
        cutoff = analysis.range_cutoff_ms(fights, "30d")
        latest = fights[-1].start_at
        self.assertEqual(cutoff, latest - 30 * analysis.DAY_MS)
        kept = [f for f in fights if f.start_at >= cutoff]
        # 闭区间 [最新-30d, 最新]：按天采样是 31 个点
        self.assertEqual(len(kept), 31)

    def test_unknown_or_all_returns_none(self):
        fights = self._fights(5)
        self.assertIsNone(analysis.range_cutoff_ms(fights, "all"))
        self.assertIsNone(analysis.range_cutoff_ms(fights, ""))
        self.assertIsNone(analysis.range_cutoff_ms(fights, "bogus"))
        self.assertIsNone(analysis.range_cutoff_ms([], "week"))


class TestPotionGuidOffsets(unittest.TestCase):
    """道具 cast guid 三口径：国服 +34559509 / 国际服 +1000000 / 原始 item_id。

    国服偏移为 2026-12 实证（见 commit 59a4061 与 skilldb.CN_ITEM_GUID_OFFSET
    注释）；三个口径都必须能命中，垃圾编号必须被拒。
    """

    def test_cn_offset(self):
        from ffxivsp.services import skilldb
        info = skilldb.potion_info(POTION + skilldb.CN_ITEM_GUID_OFFSET)
        self.assertIsNotNone(info)
        self.assertEqual(int(info["item_id"]), POTION)
        self.assertTrue(skilldb.is_potion(POTION + skilldb.CN_ITEM_GUID_OFFSET))

    def test_intl_offset(self):
        from ffxivsp.services import skilldb
        info = skilldb.potion_info(POTION + skilldb.ITEM_GUID_OFFSET)
        self.assertIsNotNone(info)
        self.assertEqual(int(info["item_id"]), POTION)

    def test_raw_id(self):
        from ffxivsp.services import skilldb
        info = skilldb.potion_info(POTION)
        self.assertIsNotNone(info)

    def test_garbage_rejected(self):
        from ffxivsp.services import skilldb
        self.assertIsNone(skilldb.potion_info(123_456_789))
        self.assertFalse(skilldb.is_potion(123_456_789))


class TestSkillOverview(unittest.TestCase):
    def test_median_max_min(self):
        pulls = []
        for fid in range(1, 5):
            log = uniform_log(0, 120_000)
            if fid == 2:
                # 第 2 把后半不打了 → 该技能次数偏低
                log = [(t, a) for t, a in log if t < 60_000]
            if fid == 3:
                log = log + [(119_000, GCD_B), (119_500, GCD_B)]  # 第 3 把多打 2 个
            pulls.append(make_pull(fid, {9: log}, idents(("d1", 9, "D1"))))
        data = analysis.phase_skill_overview(pulls, "d1", GCD_B)
        self.assertEqual(data["attended"], 4)
        self.assertLess(data["min"]["count"], data["median"])
        self.assertGreater(data["max"]["count"], data["median"])


class TestIdentityKeyRouting(unittest.TestCase):
    """身份键口径：施法分析的消费端对键不透明，但未登记身份不能出现。"""

    def test_log_for_returns_actor_log(self):
        pull = make_pull(1, {7: [(0, GCD_A), (2500, GCD_B)]},
                         idents(("i:1", 7, "D1")))
        self.assertEqual(len(pull.log_for("i:1")), 2)
        self.assertIsNone(pull.log_for("nope"))


if __name__ == "__main__":
    unittest.main()
