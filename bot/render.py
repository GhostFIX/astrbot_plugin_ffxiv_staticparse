"""Playwright 截图服务：访问内嵌实例的 /render 出图页，整页截图为 PNG。

惰性初始化浏览器；未安装 playwright 或 Chromium 时抛出带安装提示的 RuntimeError，
由命令层按各命令约定的降级策略处理。
"""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ffxivsp-render")
_lock = threading.Lock()
_state: dict = {"playwright": None, "browser": None}


def _ensure_browser():
    if _state["browser"] is not None:
        return _state["browser"]
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover - 取决于用户环境
        raise RuntimeError(
            "未安装 Playwright，无法生成图片。请在 AstrBot 宿主执行："
            "pip install playwright && playwright install chromium"
        ) from exc
    pw = sync_playwright().start()
    try:
        browser = pw.chromium.launch()
    except Exception as exc:  # pragma: no cover - 取决于用户环境
        pw.stop()
        raise RuntimeError(_friendly_launch_error(exc)) from exc
    _state["playwright"] = pw
    _state["browser"] = browser
    return browser


def _friendly_launch_error(exc: Exception) -> str:
    """把 Playwright 启动失败的英文横幅换成可读提示（保留关键 stderr 行）。"""
    text = str(exc) or repr(exc)
    if "Executable doesn't exist" in text or "playwright install" in text:
        return ("未安装 Chromium 渲染组件（约 150MB）。可直接在面板「系统设置 → 渲染组件」"
                "一键下载，或在 AstrBot 宿主执行：playwright install chromium。")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    kept = [lines[0]] if lines else ["Chromium 启动失败"]
    # Browser stderr 段才是真实原因（如缺 libnss3），不能丢。
    for index, line in enumerate(lines):
        if "Browser stderr:" in line:
            kept.extend(lines[index + 1:index + 4])
            break
    if any(("loading shared libraries" in line or "cannot open shared object" in line)
           for line in kept):
        kept.append("缺少系统运行库：在宿主执行 playwright install --with-deps chromium（需要 root）")
    return "\n".join(kept)


def shutdown() -> None:
    """插件卸载时释放浏览器进程。"""
    with _lock:
        try:
            if _state["browser"] is not None:
                _state["browser"].close()
        except Exception:
            pass
        try:
            if _state["playwright"] is not None:
                _state["playwright"].stop()
        except Exception:
            pass
        _state["browser"] = None
        _state["playwright"] = None


def _render_sync(url: str, width: int, timeout_ms: int) -> bytes:
    with _lock:
        browser = _ensure_browser()
        page = browser.new_page(viewport={"width": width, "height": 900})
        try:
            page.goto(url, wait_until="load", timeout=timeout_ms)
            page.wait_for_function("window.__render_done === true", timeout=timeout_ms)
            error = page.evaluate("window.__render_error || null")
            if error:
                raise RuntimeError(f"出图页报错：{error}")
            return page.screenshot(full_page=True, type="png")
        finally:
            page.close()


async def render_image(url: str, *, width: int = 760, timeout_ms: int = 30_000) -> bytes:
    """渲染出图页并返回 PNG 字节；失败抛 RuntimeError（含可读的安装/运行提示）。"""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_executor, _render_sync, url, width, timeout_ms)
