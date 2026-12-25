"""render_browser 状态轮询与显式自检互斥测试。"""
from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ffxivsp.services import render_browser  # noqa: E402


class RenderBrowserProbeTest(unittest.TestCase):
    def setUp(self):
        self._old_state = dict(render_browser._state)
        render_browser._state.update({
            "installing": False, "percent": None, "line": "",
            "error": None, "checked_at": 0.0, "probe_running": False,
        })

    def tearDown(self):
        render_browser._state.clear()
        render_browser._state.update(self._old_state)

    def test_polling_status_never_launches_chromium_even_with_stale_cache(self):
        with mock.patch.object(render_browser, "find_browser",
                               return_value=(True, "/fake/chrome")), \
             mock.patch.object(render_browser, "_playwright_importable",
                               return_value=True), \
             mock.patch.object(render_browser, "launch_check",
                               wraps=render_browser.launch_check) as mocked_launch:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=8) as pool:
                rows = list(pool.map(lambda _: render_browser.status(), range(32)))
            self.assertEqual(mocked_launch.call_count, 0)
            self.assertTrue(all(r["installed"] for r in rows))
            self.assertFalse(any(r["probe_running"] for r in rows))

    def test_memavailable_parser_reads_kib_to_mb(self):
        fake_open = mock.mock_open(
            read_data="MemTotal: 8388608 kB\nMemFree: 100000 kB\nMemAvailable: 409600 kB\n")
        with mock.patch("builtins.open", fake_open):
            self.assertEqual(render_browser._available_memory_mb(), 400.0)

    def test_launch_check_blocks_under_low_memavailable(self):
        with mock.patch.object(render_browser, "_available_memory_mb", return_value=80.0), \
             mock.patch("playwright.sync_api.sync_playwright") as pw_factory:
            err = render_browser.launch_check()
            self.assertIsNotNone(err)
            self.assertIn("可用内存", err)
            self.assertIn("已跳过", err)
            pw_factory.assert_not_called()

    def test_explicit_probe_is_single_flight_and_status_reads_during_probe(self):
        entered = threading.Event()
        release = threading.Event()
        calls = 0
        count_lock = threading.Lock()

        def fake_launch():
            nonlocal calls
            with count_lock:
                calls += 1
            entered.set()
            release.wait(timeout=3.0)
            return None

        first_result: list[dict] = []
        with mock.patch.object(render_browser, "find_browser",
                               return_value=(True, "/fake/chrome")), \
             mock.patch.object(render_browser, "_playwright_importable",
                               return_value=True), \
             mock.patch.object(render_browser, "launch_check",
                               side_effect=fake_launch):
            t = threading.Thread(
                target=lambda: first_result.append(render_browser.probe()), daemon=True)
            t.start()
            self.assertTrue(entered.wait(timeout=2.0))

            # 轮询 status 在自检中也不触发新的 launch。
            s_mid = render_browser.status()
            self.assertTrue(s_mid["probe_running"])
            # 第二个并发 probe 立即返回、不重复拉起。
            t0 = time.monotonic()
            second = render_browser.probe()
            self.assertLess(time.monotonic() - t0, 0.1)
            self.assertFalse(second["probe_started"])
            self.assertTrue(second["probe_running"])
            self.assertEqual(calls, 1)

            release.set()
            t.join(timeout=3.0)
            self.assertFalse(t.is_alive())
            self.assertTrue(first_result[0]["probe_started"])
            self.assertTrue(first_result[0]["installed"])
            self.assertEqual(calls, 1)

            after = render_browser.status()
            self.assertFalse(after["probe_running"])
            self.assertIsNone(after["error"])
            self.assertGreater(after["checked_at"], 0)

            # 自检完成后再次显式点击允许做新一轮自检。
            third = render_browser.probe()
            self.assertTrue(third["probe_started"])
            self.assertEqual(calls, 2)


if __name__ == "__main__":
    unittest.main()
