"""Chromium 渲染组件：安装（面板一键下载）与状态检查。

浏览器固定装到插件数据目录（``PLAYWRIGHT_BROWSERS_PATH``，插件 main.py 启动时
注入），下载与启动读同一位置——插件升级/重装不丢，容器重建只要数据卷还在也
不用重装。国内镜像用 npmmirror 的 playwright 二进制镜像。

「已安装」的判定以**能否真实启动**为准，文件定位只用于展示路径：playwright
的浏览器目录布局随版本变化（如 ``chrome-headless-shell-linux64/``），glob 匹配
可能滞后，但只要能启动就说明组件就绪。
"""

from __future__ import annotations

import glob
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

# npmmirror 二进制镜像（playwright 官方 CDN 在国内常不可用）。
MIRROR_DOWNLOAD_HOST = "https://registry.npmmirror.com/-/binary/playwright"

# 各平台 / 各版本布局的 Chromium 可执行文件（glob 相对浏览器根目录）。
_BROWSER_PATTERNS = (
    "chromium-*/chrome-linux/chrome",
    "chromium-*/chrome-linux64/chrome",
    "chromium-*/chrome-mac/Chromium.app/Contents/MacOS/Chromium",
    "chromium-*/chrome-mac-arm64/Chromium.app/Contents/MacOS/Chromium",
    "chromium-*/chrome-win/chrome.exe",
    "chromium-*/chrome-win64/chrome.exe",
    # headless shell（playwright 1.49+ 无头默认走它）
    "chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell",
    "chromium_headless_shell-*/chrome-linux/headless_shell",
    "chromium_headless_shell-*/chrome-headless-shell-win64/chrome-headless-shell.exe",
    "chromium_headless_shell-*/chrome-win/headless_shell.exe",
    "chromium_headless_shell-*/chrome-mac/headless_shell",
    "chromium_headless_shell-*/chrome-mac-arm64/headless_shell",
)

_state: dict = {
    "installing": False,
    "percent": None,       # 0-100，解析不到时为 None
    "line": "",            # 安装器最近一行输出（展示用）
    "error": None,         # 最近一次安装/自检失败原因
    "checked_at": 0.0,     # 最近一次自检时间戳
}
_lock = threading.Lock()

_MISSING_LIB_RE = re.compile(
    r"error while loading shared libraries|cannot open shared object file|Library not loaded",
    re.IGNORECASE)
_PERCENT_RE = re.compile(r"(\d{1,3})\s*%")
_CHECK_TTL_SECONDS = 300  # 自检结果缓存：成功后在时长内不重复拉起浏览器


def _browsers_root() -> Path:
    return Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
                or (Path.home() / ".cache" / "ms-playwright"))


def find_browser() -> tuple[bool, str]:
    """在浏览器根目录下找 Chromium 可执行文件，返回 (是否找到, 路径)。"""
    root = _browsers_root()
    candidates: list[str] = []
    for pattern in _BROWSER_PATTERNS:
        candidates.extend(glob.glob(str(root / pattern)))
    candidates.sort()
    for path in candidates:
        if Path(path).exists():
            return True, path
    return False, ""


def launch_check() -> str | None:
    """实际拉起一次 headless Chromium 验证可用；返回 None 或首行错误。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return "未安装 playwright Python 包"
    try:
        pw = sync_playwright().start()
        try:
            browser = pw.chromium.launch()
            browser.close()
        finally:
            pw.stop()
        return None
    except Exception as exc:  # noqa: BLE001
        return (str(exc) or repr(exc)).splitlines()[0].strip() or "Chromium 启动失败"


def _playwright_importable() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
        return True
    except ImportError:
        return False


def status() -> dict:
    with _lock:
        snapshot = dict(_state)
    found, path = find_browser()
    error = snapshot["error"]
    checked_at = snapshot["checked_at"]

    # 不在安装中时按节流做真实启动自检（拉起浏览器有开销，不能随轮询重复）。
    need_check = (
        not snapshot["installing"]
        and _playwright_importable()
        and (checked_at == 0.0 or time.time() - checked_at > _CHECK_TTL_SECONDS)
    )
    if need_check:
        error = launch_check()
        with _lock:
            _state["error"] = error
            _state["checked_at"] = time.time()
        checked_at = _state["checked_at"]

    # 已安装判定：找到可执行文件，或路径没匹配上但真实启动成功。
    launch_ok = _playwright_importable() and error is None and checked_at != 0.0
    installed = found or launch_ok
    if not found and installed:
        path = ""
    return {
        "installed": installed,
        "path": path,
        "browsers_root": str(_browsers_root()),
        "playwright_importable": _playwright_importable(),
        "installing": snapshot["installing"],
        "percent": snapshot["percent"],
        "line": snapshot["line"],
        "error": error,
        "checked_at": checked_at,
    }


def start_install(mirror: bool) -> dict:
    """后台启动 ``playwright install chromium``；已在安装中则直接返回状态。"""
    with _lock:
        if _state["installing"]:
            already = True
        else:
            already = False
            _state.update(installing=True, percent=None, line="准备下载…", error=None)
    if already:
        return {"started": False, **status()}
    thread = threading.Thread(target=_install_worker, args=(mirror,),
                              name="ffxivsp-render-install", daemon=True)
    thread.start()
    return {"started": True}


def _run_installer(cmd: list[str], env: dict) -> str | None:
    """运行安装器子进程并回读进度；返回错误文本或 None。"""
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace", env=env)
        assert proc.stdout is not None
        for line in proc.stdout:
            text = line.strip()
            if not text:
                continue
            match = _PERCENT_RE.search(text)
            with _lock:
                _state["line"] = text
                if match:
                    _state["percent"] = max(0, min(100, int(match.group(1))))
        code = proc.wait()
        if code != 0:
            return f"安装器退出码 {code}（可重试，或开代理后重试）"
        return None
    except Exception as exc:  # noqa: BLE001
        return (str(exc) or repr(exc)).splitlines()[0].strip()


def _install_worker(mirror: bool) -> None:
    env = dict(os.environ)
    if mirror:
        env["PLAYWRIGHT_DOWNLOAD_HOST"] = MIRROR_DOWNLOAD_HOST

    error = _run_installer([sys.executable, "-m", "playwright", "install", "chromium"], env)
    if error is None:
        with _lock:
            _state["line"] = "下载完成，验证中…"
        error = launch_check()
        if error and _MISSING_LIB_RE.search(error):
            # 精简容器缺系统库：自动补装（apt，需要 root；失败则给出手动命令）。
            with _lock:
                _state["line"] = "缺少系统运行库，自动安装系统依赖中（可能较慢）…"
            error = _run_installer(
                [sys.executable, "-m", "playwright", "install", "--with-deps", "chromium"],
                env)
            if error is None:
                error = launch_check()
    if error and _MISSING_LIB_RE.search(error):
        error += "（可手动执行：playwright install --with-deps chromium，需要 root）"
    with _lock:
        _state.update(installing=False, error=error, checked_at=time.time(),
                      percent=100 if error is None else _state["percent"],
                      line="安装完成" if error is None else _state["line"])
