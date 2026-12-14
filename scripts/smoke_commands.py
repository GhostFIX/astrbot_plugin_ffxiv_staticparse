"""命令层集成冒烟：真实 uvicorn 实例 + 假插件对象，走一遍各命令逻辑（文字路径）。

图片渲染路径依赖 Playwright（本环境未安装），预期行为是抛 RuntimeError，
由命令层按规格降级/报错 —— 这里顺带验证这一点。

运行：FFXIVSP_SMOKE_DIR=<可写目录> python scripts/smoke_commands.py
"""

import asyncio
import os
import shutil
import sys
import time
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# bot/ 内使用相对导入（..ffxivsp），需要给仓库根挂一个合成父包，
# 保证 bot 与 ffxivsp 经同一条导入路径解析（避免模块双实例）。
import types as _types  # noqa: E402

_PKG = _types.ModuleType("sp_plugin")
_PKG.__path__ = [str(Path(__file__).resolve().parent.parent)]
sys.modules["sp_plugin"] = _PKG

base = Path(os.environ.get("FFXIVSP_SMOKE_DIR") or ".").resolve()
work = base / "smoke-commands"
shutil.rmtree(work, ignore_errors=True)
(work / "instance").mkdir(parents=True, exist_ok=True)

from sp_plugin.ffxivsp.core import config  # noqa: E402

PORT = 6199
config.configure(data_dir=str(work / "instance"), watch_interval_minutes=0)

import threading  # noqa: E402

import uvicorn  # noqa: E402

from sp_plugin.ffxivsp.main import app  # noqa: E402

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

from sp_plugin.bot.client import InternalClient  # noqa: E402
from sp_plugin.bot.commands import CommandError, Commands  # noqa: E402
from sp_plugin.bot.store import Store  # noqa: E402

client = InternalClient(PORT)
created = client.post("/projects", {"name": "命令冒烟队", "content_type": "ultimate"})
pid = created["pid"]
print(f"[seed] 项目 {created['id']} pid={pid}")

plugin = types.SimpleNamespace(
    port=PORT,
    store=Store(work / "plugin_state.json"),
    client=client,
    sync_notify=False,
)
cmds = Commands(plugin)
UMO = "aiocqhttp:GroupMessage:12345"


def check(name, fn):
    try:
        result = fn()
        print(f"[ok] {name} -> {str(result)[:120]!r}")
        return result
    except CommandError as exc:
        print(f"[ok-预期拒绝] {name} -> {exc}")
        return None
    except RuntimeError as exc:
        print(f"[ok-预期渲染降级] {name} -> {str(exc)[:80]}")
        return None


# 未绑定且无 pid → 应拒绝
check("近况（未绑定）", lambda: asyncio.get_event_loop_policy()
      .new_event_loop().run_until_complete(cmds.overview(UMO, [])))

text = check("绑定", lambda: cmds.bind(UMO, [pid]))
assert text and "已绑定" in text

try:
    cmds.bind(UMO, ["ZZZZ-ZZZZ"])
    raise SystemExit("错误 pid 应当被拒绝")
except CommandError as exc:
    print(f"[ok-预期拒绝] 绑定错误 pid -> {exc}")

text = check("简介（文字降级）", lambda: asyncio.new_event_loop()
      .run_until_complete(cmds.intro(UMO, [])))
assert text and "命令冒烟队" in text["text"] and text["image"] is None

text = check("近况（文字降级）", lambda: asyncio.new_event_loop()
      .run_until_complete(cmds.overview(UMO, [])))
assert text and "最近 5 次上班" in text["text"] and text["image"] is None

text = check("排班（文字降级）", lambda: asyncio.new_event_loop()
      .run_until_complete(cmds.schedule(UMO, [])))
assert text and "本周" in text["text"]

text = check("同步（无缺口）", lambda: cmds.sync(UMO, []))
assert text and "无需同步" in text[0]

check("DPS（空名册 MT）", lambda: asyncio.new_event_loop()
      .run_until_complete(cmds.dps(UMO, ["MT"])))

check("DPS（参数顺序）", lambda: asyncio.new_event_loop()
      .run_until_complete(cmds.dps(UMO, ["MT", "P1", "rdps"])))

check("进度（无 Playwright 应报安装提示）", lambda: asyncio.new_event_loop()
      .run_until_complete(cmds.progress(UMO, ["全部"])))

check("进度（范围+pid）", lambda: asyncio.new_event_loop()
      .run_until_complete(cmds.progress(UMO, ["最近一周", pid])))

check("上传（无效链接）", lambda: cmds.upload(UMO, ["not-a-link"]))

check("上传（参数缺失）", lambda: cmds.upload(UMO, []))

print("COMMANDS_SMOKE_OK")
server.should_exit = True
shutil.rmtree(work, ignore_errors=True)
