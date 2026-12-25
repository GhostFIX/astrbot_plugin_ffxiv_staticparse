"""bot/render.py 专用线程生命周期回归测试（Mock Playwright，不依赖真实浏览器）。

运行：venv python -m unittest discover -s scripts -p 'test_render_service.py' -v
"""
from __future__ import annotations

import asyncio
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bot import render as render_service  # noqa: E402


class _FakeHarness:
    def __init__(self) -> None:
        self.browsers: list[_FakeBrowser] = []
        self.controllers: list[_FakePW] = []
        self.active_contexts = 0
        self.max_active_contexts = 0
        self.slow_seconds = 0.03
        self.rendered_urls: list[str] = []
        self.page_error: str | None = None

    def factory(self):
        harness = self

        class _Starter:
            def start(self_nonlocal):
                pw = _FakePW(harness, threading.get_ident())
                harness.controllers.append(pw)
                return pw

        return _Starter()


class _FakePW:
    def __init__(self, harness: _FakeHarness, owner_tid: int) -> None:
        self.h = harness
        self.owner_tid = owner_tid
        self.stopped = False
        self.chromium = self  # 代码访问 pw.chromium.launch(...)

    def launch(self, *, args=None):
        if threading.get_ident() != self.owner_tid:
            raise AssertionError("chromium.launch 跨线程调用")
        b = _FakeBrowser(self.h, self.owner_tid)
        self.h.browsers.append(b)
        return b

    def stop(self):
        if threading.get_ident() != self.owner_tid:
            raise AssertionError("pw.stop 跨线程调用")
        self.stopped = True


class _FakeBrowser:
    def __init__(self, harness: _FakeHarness, owner_tid: int) -> None:
        self.h = harness
        self.owner_tid = owner_tid
        self.connected = True
        self.closed = False
        self.close_tid: int | None = None

    def _assert_thread(self):
        if threading.get_ident() != self.owner_tid:
            raise AssertionError("Playwright 对象跨线程调用")

    def is_connected(self):
        return self.connected

    def new_context(self, *, viewport=None):
        self._assert_thread()
        if not self.connected:
            raise RuntimeError("browser disconnected")
        ctx = _FakeContext(self, viewport)
        self.h.active_contexts += 1
        self.h.max_active_contexts = max(
            self.h.max_active_contexts, self.h.active_contexts)
        return ctx

    def close(self):
        self._assert_thread()
        self.close_tid = threading.get_ident()
        self.closed = True
        self.connected = False


class _FakeContext:
    def __init__(self, browser: _FakeBrowser, viewport) -> None:
        self.browser = browser
        self.viewport = viewport
        self.closed = False

    def new_page(self):
        self.browser._assert_thread()
        return _FakePage(self.browser)

    def close(self):
        self.browser._assert_thread()
        if not self.closed:
            self.closed = True
            self.browser.h.active_contexts -= 1


class _FakePage:
    def __init__(self, browser: _FakeBrowser) -> None:
        self.browser = browser
        self.url = ""

    def goto(self, url, *, wait_until=None, timeout=None):
        self.browser._assert_thread()
        self.url = url
        if "slow" in url:
            time.sleep(self.browser.h.slow_seconds)

    def wait_for_function(self, expr, *, timeout=None):
        self.browser._assert_thread()

    def evaluate(self, expr):
        self.browser._assert_thread()
        return self.browser.h.page_error

    def screenshot(self, *, full_page=True, type="png", timeout=None):
        self.browser._assert_thread()
        self.browser.h.rendered_urls.append(self.url)
        return b"PNG:" + self.url.encode("utf-8")


def _wait_for(predicate, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return bool(predicate())


class RenderServiceTest(unittest.TestCase):
    def setUp(self):
        self.harness = _FakeHarness()
        self.manager = render_service._RenderManager()
        patches = [
            mock.patch.object(render_service, "_manager", self.manager),
            mock.patch("playwright.sync_api.sync_playwright",
                       side_effect=self.harness.factory),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.manager.shutdown, 3.0)

    def test_concurrent_renders_run_on_one_owner_thread_and_shutdown_cleanly(self):
        async def run():
            urls = [f"http://127.0.0.1/slow/{i}" for i in range(8)]
            results = await asyncio.gather(*(
                render_service.render_image(u, timeout_ms=5000) for u in urls))
            self.assertEqual(len(results), 8)
            for u, data in zip(urls, results):
                self.assertEqual(data, b"PNG:" + u.encode())

            # 在主 asyncio 事件循环线程调 shutdown_async：内部仍由 worker 关浏览器。
            ok = await render_service.shutdown_async(timeout=5.0)
            self.assertTrue(ok)

        asyncio.run(run())
        self.assertEqual(len(self.harness.browsers), 1)
        browser = self.harness.browsers[0]
        self.assertTrue(browser.closed)
        self.assertEqual(browser.close_tid, browser.owner_tid)
        self.assertTrue(self.harness.controllers[0].stopped)
        self.assertEqual(self.harness.active_contexts, 0)
        self.assertEqual(self.harness.max_active_contexts, 1)
        self.assertFalse(any(t.name == "ffxivsp-render-worker" and t.is_alive()
                             for t in threading.enumerate()))

    def test_idle_timeout_releases_and_later_render_restarts(self):
        with mock.patch.object(render_service, "_IDLE_TIMEOUT_SECONDS", 0.25):
            first = asyncio.run(render_service.render_image("http://x/a"))
            self.assertTrue(first.startswith(b"PNG:"))
            self.assertEqual(len(self.harness.browsers), 1)
            self.assertTrue(_wait_for(lambda: self.harness.browsers[0].closed))
            b1 = self.harness.browsers[0]
            self.assertEqual(b1.close_tid, b1.owner_tid)
            self.assertTrue(_wait_for(lambda: self.manager._worker is None))

            # 空闲退出后再次出图自动拉起新 worker + 新浏览器。
            second = asyncio.run(render_service.render_image("http://x/b"))
            self.assertEqual(second, b"PNG:http://x/b")
            self.assertEqual(len(self.harness.browsers), 2)
            self.assertTrue(self.manager.shutdown(timeout=3.0))

    def test_sync_shutdown_from_main_thread_and_reopen(self):
        b = asyncio.run(render_service.render_image("http://x/1"))
        self.assertTrue(b.startswith(b"PNG:"))
        # 主线程直接同步 shutdown 也不触发跨线程异常。
        self.assertTrue(render_service.shutdown(timeout=3.0))
        self.assertTrue(self.harness.browsers[0].closed)
        # 模拟 AstrBot 停用后未清 sys.modules 直接重新启用：initialize 调 reopen。
        render_service.reopen()
        self.assertTrue(asyncio.run(render_service.render_image("http://x/2")).startswith(b"PNG:"))
        self.assertEqual(len(self.harness.browsers), 2)
        self.assertTrue(render_service.shutdown(timeout=3.0))
        self.assertTrue(self.harness.browsers[1].closed)

    def test_low_memory_guard_blocks_new_browser_launch(self):
        with mock.patch.object(render_service, "_available_memory_mb", return_value=100.0):
            with self.assertRaises(RuntimeError) as ctx:
                asyncio.run(render_service.render_image("http://x/low-mem"))
            self.assertIn("可用内存", str(ctx.exception))
            self.assertEqual(len(self.harness.browsers), 0)
            self.assertEqual(len(self.harness.controllers), 0)  # 连 Node driver 都没启动

        # 内存恢复到安全水位后无需重启进程即可正常出图。
        render_service.reopen()
        with mock.patch.object(render_service, "_available_memory_mb", return_value=2048.0):
            out = asyncio.run(render_service.render_image("http://x/normal"))
        self.assertTrue(out.startswith(b"PNG:"))
        self.assertTrue(render_service.shutdown(timeout=3.0))

    def test_disconnected_browser_is_recreated(self):
        asyncio.run(render_service.render_image("http://x/first"))
        b1 = self.harness.browsers[0]
        b1.connected = False  # 模拟浏览器意外崩溃但 Python 引用还在
        out = asyncio.run(render_service.render_image("http://x/second"))
        self.assertEqual(out, b"PNG:http://x/second")
        self.assertEqual(len(self.harness.browsers), 2)
        self.assertTrue(b1.closed)
        self.assertTrue(self.manager.shutdown(timeout=3.0))

    def test_shutdown_cancels_queued_jobs_and_closes_browser(self):
        self.harness.slow_seconds = 0.25
        manager = self.manager
        first_fut = manager.submit("http://x/slow/0", 760, 5000)
        # 确保第 1 张已开始且浏览器已创建，再把后续 3 张排进队列。
        self.assertTrue(_wait_for(lambda: len(self.harness.browsers) == 1))
        rest_futs = [manager.submit(f"http://x/slow/{i}", 760, 5000) for i in range(1, 4)]
        t0 = time.monotonic()
        self.assertTrue(manager.shutdown(timeout=3.0))
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 2.5)
        # 当前执行的 1 张可完成，但后续排队的 3 张不应继续执行。
        self.assertLess(len(self.harness.rendered_urls), 4)
        for fut in [first_fut, *rest_futs]:
            try:
                fut.result(timeout=1.0)
            except Exception:
                pass
        b = self.harness.browsers[0]
        self.assertTrue(b.closed)
        self.assertEqual(b.close_tid, b.owner_tid)


if __name__ == "__main__":
    unittest.main()
