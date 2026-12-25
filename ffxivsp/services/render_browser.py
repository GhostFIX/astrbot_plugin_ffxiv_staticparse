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
import logging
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
    "probe_running": False, # 显式启动自检进行中（轮询 status 绝不自动触发）
}
_lock = threading.Lock()
# 真实 Chromium 自检的全局互斥：手动 probe 与安装后验证共用，防重叠拉起。
_probe_exec_lock = threading.Lock()

_MISSING_LIB_RE = re.compile(
    r"error while loading shared libraries|cannot open shared object file|Library not loaded",
    re.IGNORECASE)
_PERCENT_RE = re.compile(r"(\d{1,3})\s*%")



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


logger = logging.getLogger(__name__)
_MIN_LAUNCH_MEM_AVAILABLE_MB = 320.0


def _available_memory_mb() -> float | None:
    try:
        with open("/proc/meminfo", "r", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return float(line.split()[1]) / 1024.0
    except (OSError, ValueError, IndexError):
        pass
    return None


def launch_check() -> str | None:
    """实际拉起一次 headless Chromium 验证可用；返回 None 或首行错误。

    仅在显式 probe 或安装后验证调用；启动前检查 Linux MemAvailable 水位。
    """
    avail = _available_memory_mb()
    if avail is not None and avail < _MIN_LAUNCH_MEM_AVAILABLE_MB:
        msg = (f"当前系统可用内存仅 {avail:.0f}MB（低于安全启动阈值 "
               f"{_MIN_LAUNCH_MEM_AVAILABLE_MB:.0f}MB），已跳过 Chromium 启动自检")
        logger.warning("FFXIVStaticParse：%s", msg)
        return msg

    t0 = time.monotonic()
    avail_label = f"{avail:.0f}MB" if avail is not None else "unknown"
    logger.info("FFXIVStaticParse：开始 Chromium 启动自检 MemAvailable=%s", avail_label)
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
        after_avail = _available_memory_mb()
        after_label = f"{after_avail:.0f}MB" if after_avail is not None else "unknown"
        logger.info("FFXIVStaticParse：Chromium 启动自检通过，耗时 %dms MemAvailable=%s",
                    int((time.monotonic() - t0) * 1000), after_label)
        return None
    except Exception as exc:  # noqa: BLE001
        err = (str(exc) or repr(exc)).splitlines()[0].strip() or "Chromium 启动失败"
        logger.warning("FFXIVStaticParse：Chromium 启动自检失败，耗时 %dms 原因=%s",
                       int((time.monotonic() - t0) * 1000), err)
        return err


def _playwright_importable() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
        return True
    except ImportError:
        return False


def status() -> dict:
    """只读状态快照（供 1.5s 前端轮询调用）：绝不在这里拉起 Chromium。

    真实启动验证只发生在：① 用户显式点击「检测启动」的 probe()；② 安装完成后
    的一次性验证。已安装判断优先看本地二进制文件是否存在，找不到时再参考最近
    一次真实启动成功结果。
    """
    found, path = find_browser()
    with _lock:
        snapshot = dict(_state)
    error = snapshot["error"]
    checked_at = snapshot["checked_at"]
    pw_importable = _playwright_importable()

    # 已安装判定：找到可执行文件，或路径没匹配上但最近一次真实启动成功。
    launch_ok = pw_importable and error is None and checked_at != 0.0
    installed = bool(found or launch_ok)
    if not found and installed:
        path = ""
    return {
        "installed": installed,
        "path": path,
        "browsers_root": str(_browsers_root()),
        "playwright_importable": pw_importable,
        "installing": snapshot["installing"],
        "percent": snapshot["percent"],
        "line": snapshot["line"],
        "error": error,
        "checked_at": checked_at,
        "probe_running": bool(snapshot.get("probe_running")),
    }


def _verified_launch_check() -> str | None:
    with _probe_exec_lock:
        return launch_check()


def probe() -> dict:
    """显式执行一次 Chromium 启动自检；已在自检中时立即返回当前状态（单飞）。"""
    with _lock:
        already = bool(_state.get("probe_running"))
        if not already:
            _state["probe_running"] = True
    if already:
        result = status()
        result["probe_started"] = False
        return result

    try:
        try:
            error = _verified_launch_check()
        except Exception as exc:  # noqa: BLE001 - 保底转成状态文案
            error = (str(exc) or repr(exc)).splitlines()[0].strip() or "Chromium 启动失败"
        with _lock:
            _state["error"] = error
            _state["checked_at"] = time.time()
    finally:
        with _lock:
            _state["probe_running"] = False

    result = status()
    result["probe_started"] = True
    return result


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
        error = _verified_launch_check()
        if error and _MISSING_LIB_RE.search(error):
            # 精简容器缺系统库：自动补装（apt，需要 root；失败则给出手动命令）。
            with _lock:
                _state["line"] = "缺少系统运行库，自动安装系统依赖中（可能较慢）…"
            error = _run_installer(
                [sys.executable, "-m", "playwright", "install", "--with-deps", "chromium"],
                env)
            if error is None:
                error = _verified_launch_check()
    if error and _MISSING_LIB_RE.search(error):
        error += "（可手动执行：playwright install --with-deps chromium，需要 root）"
    with _lock:
        _state.update(installing=False, error=error, checked_at=time.time(),
                      percent=100 if error is None else _state["percent"],
                      line="安装完成" if error is None else _state["line"])
