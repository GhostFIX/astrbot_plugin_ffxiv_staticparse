"""Playwright 截图服务：访问内嵌实例的 /render 出图页，整页截图为 PNG。

生命周期约束：同步 Playwright 的 greenlet 绑定在创建它的 OS 线程上，因此
Playwright / Browser 的创建、截图、context 关闭、browser.close() 与 pw.stop()
**全部在同一个专用 worker 线程内执行**。外部线程与 asyncio 事件循环只通过
线程安全 Future 投递任务，不直接触碰 Playwright 对象。

浏览器空闲超时自动释放，断连/崩溃后下次截图自动重建；插件 terminate() 通过
:func:`shutdown_async` 安全等待 worker 完成清理。
"""

from __future__ import annotations

import asyncio
from concurrent.futures import Future, InvalidStateError
import logging
import queue
import threading
import time

logger = logging.getLogger(__name__)

# 默认空闲 5 分钟释放 Chromium + Node driver，避免一次出图后浏览器常驻数天。
_IDLE_TIMEOUT_SECONDS = 300.0
# Linux 容器内 /proc/meminfo MemAvailable 低于此值时拒绝新拉起 Chromium，
# 避免在 VM 内存耗尽边缘启动即崩并产生孤儿/僵尸进程（Windows 本地返回 None 不启用）。
_MIN_LAUNCH_MEM_AVAILABLE_MB = 320.0
_BROWSER_ARGS = (
    "--disable-dev-shm-usage",  # Docker 默认 /dev/shm 仅 64MB，防止大页截图崩溃
    "--disable-background-networking",
    "--disable-extensions",
)


class _WorkerUnavailable(RuntimeError):
    """内部控制流：目标 worker 已进入退出流程，需换新 worker。"""


def _friendly_launch_error(exc: Exception) -> str:
    """把 Playwright 启动失败的英文横幅换成可读提示（保留关键 stderr 行）。"""
    text = str(exc) or repr(exc)
    if "Executable doesn't exist" in text or "playwright install" in text:
        return ("未安装 Chromium 渲染组件（约 150MB）。可直接在面板「系统设置 → 渲染组件」"
                "一键下载，或在 AstrBot 宿主执行：playwright install chromium。")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    kept = [lines[0]] if lines else ["Chromium 启动失败"]
    for index, line in enumerate(lines):
        if "Browser stderr:" in line:
            kept.extend(lines[index + 1:index + 4])
            break
    if any(("loading shared libraries" in line or "cannot open shared object" in line)
           for line in kept):
        kept.append("缺少系统运行库：在宿主执行 playwright install --with-deps chromium（需要 root）")
    return "\n".join(kept)


def _available_memory_mb() -> float | None:
    try:
        with open("/proc/meminfo", "r", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return float(line.split()[1]) / 1024.0
    except (OSError, ValueError, IndexError):
        pass
    return None


def _mem_label() -> str:
    avail = _available_memory_mb()
    return f"{avail:.0f}MB" if avail is not None else "unknown"


def _is_disconnected_error(exc: BaseException) -> bool:
    text = f"{type(exc).__name__}: {exc}".lower()
    return any(key in text for key in (
        "targetclosed", "target closed", "has been closed", "connection closed",
        "browser disconnected", "pipe closed",
    ))


def _safe_result(fut: Future, value) -> None:
    try:
        if not fut.cancelled():
            fut.set_result(value)
    except InvalidStateError:
        pass


def _safe_exception(fut: Future, exc: BaseException) -> None:
    try:
        if not fut.cancelled():
            fut.set_exception(exc)
    except InvalidStateError:
        pass


class _RenderWorker:
    """单线程拥有全部 Playwright 资源；同一 worker 串行渲染。"""

    def __init__(self, on_exit, idle_timeout: float | None = None) -> None:
        self._state_lock = threading.Lock()
        self._q: queue.Queue = queue.Queue()
        self._accepting = True
        self._stopping = threading.Event()
        self._stop_sent = False
        self._idle_timeout = float(
            _IDLE_TIMEOUT_SECONDS if idle_timeout is None else idle_timeout)
        self._on_exit = on_exit
        self.thread = threading.Thread(
            target=self._run, name="ffxivsp-render-worker", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def is_accepting(self) -> bool:
        with self._state_lock:
            return self._accepting

    def submit(self, url: str, width: int, timeout_ms: int) -> Future:
        fut: Future = Future()
        with self._state_lock:
            if not self._accepting:
                raise _WorkerUnavailable()
            self._q.put(("render", fut, (url, width, timeout_ms)))
        return fut

    def request_stop(self) -> None:
        with self._state_lock:
            if self._stop_sent:
                return
            self._stop_sent = True
            self._accepting = False
            self._stopping.set()
        # 立即唤醒正在 get 的 worker；正在执行的单个 Playwright 调用完成后，
        # 循环顶部会看到 _stopping，取消其余排队任务并进入 finally 释放浏览器。
        self._q.put(("stop", None, None))

    def _cancel_queued(self) -> None:
        while True:
            try:
                kind, fut, _args = self._q.get_nowait()
            except queue.Empty:
                return
            if kind == "render" and fut is not None:
                _safe_exception(fut, RuntimeError("渲染服务正在关闭"))

    def _run(self) -> None:
        pw = None
        browser = None

        def close_pair(reason: str) -> None:
            """只在 worker 线程调用：同线程关闭 Browser 与 Playwright driver。"""
            nonlocal pw, browser
            old_browser, old_pw = browser, pw
            browser, pw = None, None
            closed_any = False
            if old_browser is not None:
                closed_any = True
                try:
                    old_browser.close()
                except Exception as exc:  # noqa: BLE001 - 崩溃/断连时 close 可报错
                    logger.debug("截图浏览器 close 忽略异常：%s", exc)
            if old_pw is not None:
                try:
                    old_pw.stop()
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Playwright driver stop 忽略异常：%s", exc)
            if closed_any:
                logger.info("FFXIVStaticParse：截图浏览器已释放（%s）", reason)

        def browser_connected() -> bool:
            if browser is None:
                return False
            try:
                return bool(browser.is_connected())
            except Exception:  # noqa: BLE001
                return False

        def ensure_browser():
            nonlocal pw, browser
            if browser is not None and not browser_connected():
                logger.warning("FFXIVStaticParse：检测到截图浏览器已断连，自动重建")
                close_pair("浏览器断连重建")
            if browser is not None:
                return browser
            avail = _available_memory_mb()
            if avail is not None and avail < _MIN_LAUNCH_MEM_AVAILABLE_MB:
                raise RuntimeError(
                    f"当前系统可用内存仅 {avail:.0f}MB（低于安全启动阈值 "
                    f"{_MIN_LAUNCH_MEM_AVAILABLE_MB:.0f}MB），已跳过 Chromium 启动")
            try:
                from playwright.sync_api import sync_playwright
            except ImportError as exc:  # pragma: no cover - 取决于宿主环境
                raise RuntimeError(
                    "未安装 Playwright，无法生成图片。请在 AstrBot 宿主执行："
                    "pip install playwright && playwright install chromium"
                ) from exc
            new_pw = sync_playwright().start()
            try:
                new_browser = new_pw.chromium.launch(args=list(_BROWSER_ARGS))
            except Exception as exc:  # pragma: no cover - 取决于运行环境
                try:
                    new_pw.stop()
                except Exception:  # noqa: BLE001
                    pass
                raise RuntimeError(_friendly_launch_error(exc)) from exc
            pw, browser = new_pw, new_browser
            logger.info("FFXIVStaticParse：截图浏览器已在专用线程启动（空闲 %.0fs 自动释放）",
                        self._idle_timeout)
            return browser

        def render_one(url: str, width: int, timeout_ms: int) -> bytes:
            b = ensure_browser()
            deadline = time.monotonic() + max(1.0, float(timeout_ms) / 1000.0)

            def remaining_ms() -> int:
                rem = int((deadline - time.monotonic()) * 1000)
                if rem <= 0:
                    raise RuntimeError("图片渲染超时")
                return max(100, rem)

            context = b.new_context(viewport={"width": int(width), "height": 900})
            try:
                page = context.new_page()
                page.goto(url, wait_until="load", timeout=remaining_ms())
                page.wait_for_function("window.__render_done === true",
                                       timeout=remaining_ms())
                error = page.evaluate("window.__render_error || null")
                if error:
                    raise RuntimeError(f"出图页报错：{error}")
                return page.screenshot(full_page=True, type="png",
                                       timeout=remaining_ms())
            finally:
                # 每次独立 context：连同页面、HTTP 缓存、Cookie/Storage 一起释放。
                try:
                    context.close()
                except Exception as exc:  # noqa: BLE001
                    logger.debug("截图 context.close 忽略异常：%s", exc)

        reason = "停止指令"
        try:
            while True:
                try:
                    kind, fut, args = self._q.get(timeout=self._idle_timeout)
                except queue.Empty:
                    with self._state_lock:
                        # submit 在同一把 _state_lock 下先检查 _accepting 再入队，
                        # 因此这里看到 qsize==0 后不会再有新任务进入本 worker。
                        if self._q.qsize() == 0:
                            self._accepting = False
                            reason = "空闲超时自动回收"
                            break
                    continue

                if kind == "stop" or self._stopping.is_set():
                    self._cancel_queued()
                    reason = "插件停止"
                    break

                url, width, timeout_ms = args
                job_t0 = time.monotonic()
                log_path = url.split("?", 1)[0]
                logger.info("FFXIVStaticParse：开始截图渲染 path=%s timeout=%dms MemAvailable=%s",
                            log_path, timeout_ms, _mem_label())
                try:
                    try:
                        data = render_one(url, width, timeout_ms)
                    except Exception as first_exc:
                        # 浏览器刚被杀/崩溃时 is_connected 可能尚未异步刷新，
                        # 只有断连类错误在这里重建一次；页面超时/业务报错不重试。
                        if (_is_disconnected_error(first_exc)
                                and not self._stopping.is_set()):
                            logger.warning("FFXIVStaticParse：截图浏览器断连，自动重建后重试一次：%s",
                                           first_exc)
                            close_pair("浏览器断连重建")
                            data = render_one(url, width, timeout_ms)
                        else:
                            raise
                    _safe_result(fut, data)
                    logger.info("FFXIVStaticParse：截图渲染完成 path=%s 耗时=%dms bytes=%d MemAvailable=%s",
                                log_path, int((time.monotonic() - job_t0) * 1000),
                                len(data), _mem_label())
                except Exception as exc:  # noqa: BLE001 - 单个任务失败不杀 worker
                    _safe_exception(fut, exc)
                    logger.warning("FFXIVStaticParse：截图渲染失败 path=%s 耗时=%dms 原因=%s MemAvailable=%s",
                                   log_path, int((time.monotonic() - job_t0) * 1000),
                                   str(exc).splitlines()[0] if str(exc) else repr(exc),
                                   _mem_label())
                    if not browser_connected() or _is_disconnected_error(exc):
                        close_pair("浏览器异常断连")
        except Exception as exc:  # noqa: BLE001 - 兜底保证 worker 退出并通知回调
            logger.exception("FFXIVStaticParse：截图 worker 异常退出：%s", exc)
            reason = "worker 异常退出"
        finally:
            close_pair(reason)
            with self._state_lock:
                self._accepting = False
            try:
                self._on_exit(self)
            except Exception:  # noqa: BLE001
                pass


class _RenderManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._worker: _RenderWorker | None = None
        self._closed = False

    def reopen(self) -> None:
        """插件 initialize() 时调用，兼容停用后直接重新启用（模块未重新 import）。"""
        with self._lock:
            self._closed = False

    def _on_worker_exit(self, worker: _RenderWorker) -> None:
        with self._lock:
            if self._worker is worker:
                self._worker = None

    def submit(self, url: str, width: int, timeout_ms: int) -> Future:
        while True:
            with self._lock:
                if self._closed:
                    raise RuntimeError("截图服务正在停止，请稍后重试")
                worker = self._worker
                if worker is None or not worker.is_accepting():
                    worker = _RenderWorker(self._on_worker_exit)
                    self._worker = worker
                    worker.start()
                try:
                    return worker.submit(url, width, timeout_ms)
                except _WorkerUnavailable:
                    if self._worker is worker:
                        self._worker = None

    def shutdown(self, timeout: float = 15.0) -> bool:
        """请求 worker 停止并等待其在自有线程关闭浏览器；返回是否完全退出。"""
        with self._lock:
            self._closed = True
            worker = self._worker
            self._worker = None
        if worker is None:
            return True
        worker.request_stop()
        worker.thread.join(timeout=max(0.1, float(timeout)))
        exited = not worker.thread.is_alive()
        if not exited:
            logger.warning("FFXIVStaticParse：截图 worker 在 %.1fs 内未完全退出，"
                           "将在当前 Playwright 调用返回后自动同线程关闭浏览器", timeout)
        return exited


_manager = _RenderManager()


def reopen() -> None:
    _manager.reopen()


def shutdown(timeout: float = 15.0) -> bool:
    """同步关闭接口：可在任意线程调用，浏览器关闭仍发生在 worker 线程。"""
    return _manager.shutdown(timeout=timeout)


async def shutdown_async(timeout: float = 15.0) -> bool:
    """供 AstrBot async terminate() 调用，不阻塞主事件循环等待 worker。"""
    return await asyncio.to_thread(shutdown, timeout)


async def render_image(url: str, *, width: int = 760, timeout_ms: int = 30_000) -> bytes:
    """渲染出图页并返回 PNG 字节；失败抛 RuntimeError 或 Playwright 错误。"""
    fut = _manager.submit(url, int(width), int(timeout_ms))
    return await asyncio.wrap_future(fut)
