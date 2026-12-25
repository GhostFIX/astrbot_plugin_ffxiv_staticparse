"""astrbot_plugin_ffxiv_staticparse：FFXIV 固定队工具（AstrBot 插件形态）。

在 AstrBot 进程内嵌运行 FFXIVStaticParse 的 FastAPI 实例（仅 127.0.0.1 回环，
服务于机器人出图渲染与面板 API 转发）；面板前端由 AstrBot 同源托管于
views/panel，浏览器请求经 Dashboard 桥转发到本插件的 API 隧道，
因此无需映射端口、无需配置监听地址。
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path

from astrbot.api import AstrBotConfig
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.event.filter import PermissionType
from astrbot.api.message_components import Image, Plain
from astrbot.api.star import Context, Star, register

from .bot.client import InternalClient
from .bot.commands import CommandError, Commands
from .bot.reminder import run_reminder_cycle
from .bot.store import Store

# 用本插件命名空间的 logger：写入文件日志时能通过 applog 的组件过滤器
#（astrbot.api.logger 的名字会被过滤掉，导致启动/提醒日志不可见）。
import logging

logger = logging.getLogger(__name__)

PLUGIN_NAME = "astrbot_plugin_ffxiv_staticparse"
PLUGIN_DIR = Path(__file__).resolve().parent

# 内部回环端口：只在容器/进程内被 Playwright 出图与本插件隧道访问，
# 不对外暴露、不需要端口映射，用户不可配置。
INTERNAL_PORT = 6186

# Dashboard 桥请求/响应适配：优先新版 astrbot.api.web，缺失时退回 Quart 兼容层
#（与 register_web_api 的兼容上下文对应，RssHubKai 同款路径，已验证 >= 4.24.2）。
try:  # pragma: no cover - 取决于宿主 AstrBot 版本
    from astrbot.api.web import error_response as _err_resp
    from astrbot.api.web import json_response as _ok_resp
    from astrbot.api.web import request as _request

    _HAS_WEB_API = True
except ImportError:  # pragma: no cover
    from quart import jsonify as _quart_jsonify
    from quart import request as _request

    _HAS_WEB_API = False


def _json_ok(payload):
    if _HAS_WEB_API:
        return _ok_resp(payload)
    return _quart_jsonify(payload)


def _json_err(message: str, status_code: int):
    if _HAS_WEB_API:
        return _err_resp(message, status_code=status_code)
    return ({"status": "error", "message": message}, status_code)


def _migrate_legacy_data_dir(data_dir: Path) -> None:
    """把旧版误存进插件安装目录的数据（data/instance + plugin_state.json）搬到新位置。

    0.2.0-a 及更早版本在旧 AstrBot（无 get_plugin_data_dir）上会把数据写到
    ``data/plugins/<name>/data/`` 内；该目录会随插件重装被删除。启动时若发现
    旧库仍在且新位置尚无库，则整体搬迁（原位置保留备份目录，不直接删除）。
    """
    import shutil

    legacy_dir = PLUGIN_DIR / "data"
    try:
        if legacy_dir.resolve() == data_dir.resolve() or not legacy_dir.exists():
            return
        legacy_db = legacy_dir / "instance" / "ffxivstaticparse.db"
        new_db = data_dir / "instance" / "ffxivstaticparse.db"
        moved: list[str] = []
        if legacy_db.exists() and not new_db.exists():
            (data_dir / "instance").mkdir(parents=True, exist_ok=True)
            for name in ("ffxivstaticparse.db", "ffxivstaticparse.db-wal",
                         "ffxivstaticparse.db-shm"):
                src = legacy_dir / "instance" / name
                if src.exists():
                    shutil.move(str(src), str(data_dir / "instance" / name))
                    moved.append(name)
        legacy_state = legacy_dir / "plugin_state.json"
        if legacy_state.exists() and not (data_dir / "plugin_state.json").exists():
            shutil.move(str(legacy_state), str(data_dir / "plugin_state.json"))
            moved.append("plugin_state.json")
        if moved:
            logger.info("FFXIVStaticParse：已从插件目录迁移数据到 %s：%s",
                        data_dir, ", ".join(moved))
    except Exception as exc:  # noqa: BLE001 - 迁移失败不阻断启动
        logger.warning("FFXIVStaticParse：旧数据目录迁移失败（不影响启动）：%s", exc)


async def _read_json_body() -> dict:
    if _HAS_WEB_API:
        data = await _request.json(default={})
    else:
        data = await _request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@register(PLUGIN_NAME, "GhostFIX", "FFXIV 固定队工具：项目 / 名册 / 排班 / FFLogs 进度与 DPS 管理", "0.2.3-a")
class FFXIVStaticParsePlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.port = INTERNAL_PORT
        try:
            self.data_dir = Path(self.get_plugin_data_dir())
        except Exception:  # noqa: BLE001 - 兼容旧版本 AstrBot（无 get_plugin_data_dir）
            # 绝不能兜底到插件安装目录内：AstrBot 从链接重装插件会整个删除插件
            # 目录，数据会随之丢失。按 AstrBot 目录约定（data/plugins/<name>）推导
            # 数据根，落回 data/plugin_data/<name>，与新版本 API 的落点一致。
            plugins_root = PLUGIN_DIR.parent
            data_root = plugins_root.parent
            if plugins_root.name == "plugins" and data_root.name == "data":
                self.data_dir = data_root / "plugin_data" / PLUGIN_NAME
            else:
                self.data_dir = PLUGIN_DIR / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        _migrate_legacy_data_dir(self.data_dir)
        # Chromium 固定装到插件数据目录：下载（面板「渲染组件」卡片）与启动
        # （出图）读同一位置；插件升级/重装不丢。不覆盖宿主已有设置。
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH",
                              str(self.data_dir / "ms-playwright"))
        self.store = Store(self.data_dir / "plugin_state.json")
        self.client = InternalClient(self.port)
        self.commands = Commands(self)
        # 面板由 AstrBot Dashboard 同源托管（views/panel），浏览器只触达视图目录，
        # 访问不到回环服务上的 /skill-icons；把图标同步进视图目录，随面板静态
        # 资源发布，与职业图标（views/panel/icons/jobs）同机制生效。
        self._sync_skill_icons()

        self._server_thread: threading.Thread | None = None
        self._uvicorn_server = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._scheduler = None
        self._httpx = None
        self._closed = False

        # 先注入配置再导入 ffxivsp（数据库引擎在 import 时按 data_dir 创建）
        from .ffxivsp.core import config as core_config

        fflogs_host = str(config.get("fflogs_host", "cn") or "cn").strip().lower()
        if fflogs_host not in ("cn", "global"):
            fflogs_host = "cn"
        core_config.configure(
            data_dir=str(self.data_dir / "instance"),
            fflogs_client_id=str(config.get("fflogs_client_id", "") or ""),
            fflogs_client_secret=str(config.get("fflogs_client_secret", "") or ""),
            fflogs_host=fflogs_host,
            watch_interval_minutes=int(config.get("watch_interval_minutes", 10)),
        )

        context.register_web_api(f"/{PLUGIN_NAME}/api", self._api_tunnel, ["POST"],
                                 "FFXIVStaticParse 面板 API 隧道")

    def _sync_skill_icons(self) -> None:
        """把技能图标发布进面板视图目录（views/panel/skill-icons）。

        面板页经 AstrBot Dashboard 同源托管，浏览器相对路径 ``./skill-icons/``
        只能解析到视图目录下，回环服务上的 StaticFiles 挂载在插件形态下
        不会被访问到。来源：随仓库发布的完整包优先；实例目录可能是不全的
        旧缓存，仅在包内缺失时用其补齐。覆盖拷贝以吸收图标包升级。
        """
        import shutil

        package_dir = PLUGIN_DIR / "data" / "skills" / "icons"
        instance_dir = self.data_dir / "instance" / "skills" / "icons"
        target = PLUGIN_DIR / "views" / "panel" / "skill-icons"
        if not package_dir.is_dir():
            logger.warning("FFXIVStaticParse：未找到技能图标包 %s，面板技能图标将缺失",
                           package_dir)
            return
        target.mkdir(parents=True, exist_ok=True)
        copied = 0
        for src in sorted(package_dir.glob("*.png")):
            dst = target / src.name
            try:
                if dst.exists() and dst.stat().st_size == src.stat().st_size:
                    continue
                shutil.copy2(src, dst)
                copied += 1
            except OSError as exc:
                logger.warning("FFXIVStaticParse：技能图标 %s 发布失败：%s", src.name, exc)
        # 实例目录里包内没有的文件（极少见）一并带上，保证面板不裂图
        if instance_dir.is_dir():
            for src in sorted(instance_dir.glob("*.png")):
                dst = target / src.name
                if dst.exists():
                    continue
                try:
                    shutil.copy2(src, dst)
                    copied += 1
                except OSError as exc:
                    logger.warning("FFXIVStaticParse：技能图标 %s 发布失败：%s",
                                   src.name, exc)
        logger.info("FFXIVStaticParse：面板技能图标已发布 %d 个到 %s",
                    copied, target)

    # ---------------- 配置开关 ----------------

    @property
    def sync_notify(self) -> bool:
        return bool(self.config.get("sync_notify", True))

    # ---------------- 生命周期 ----------------

    async def initialize(self) -> None:
        import httpx

        from .bot import render as render_service

        self._closed = False
        render_service.reopen()
        self._loop = asyncio.get_running_loop()
        self._httpx = httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=10.0))
        self._start_server()
        self._start_scheduler()
        logger.info("FFXIVStaticParse 内嵌实例已启动（仅回环，面板经 AstrBot 同源桥访问）")

    def _start_server(self) -> None:
        import uvicorn

        from .ffxivsp.main import app

        # 防止同一 app 实例被重复 initialize 时累积绑定旧插件实例的路由。
        plugin_route_paths = {
            "/api/v1/projects/{project_id}/bindings",
            "/api/v1/projects/{project_id}/reminder-test",
        }
        app.router.routes[:] = [
            route for route in app.router.routes
            if getattr(route, "path", None) not in plugin_route_paths
        ]
        # 群绑定列表（插件 Store 私有数据）：挂在内部 API 上，面板经隧道读取。
        app.add_api_route("/api/v1/projects/{project_id}/bindings",
                          self._project_bindings, methods=["GET"])
        app.add_api_route("/api/v1/projects/{project_id}/reminder-test",
                          self._reminder_test, methods=["POST"])

        config = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning",
                                timeout_graceful_shutdown=10)
        server = uvicorn.Server(config)

        def _run() -> None:
            try:
                asyncio.run(server.serve())
            except SystemExit as exc:
                logger.error("FFXIVStaticParse 内嵌服务进程退出（端口可能被占用）：%s", exc)
            except Exception as exc:  # noqa: BLE001
                logger.exception("FFXIVStaticParse 内嵌服务线程异常退出：%s", exc)

        self._server_thread = threading.Thread(target=_run, daemon=True,
                                               name="ffxivsp-uvicorn")
        self._server_thread.start()
        self._uvicorn_server = server

    def _start_scheduler(self) -> None:
        from apscheduler.schedulers.background import BackgroundScheduler
        from apscheduler.triggers.interval import IntervalTrigger

        self._scheduler = BackgroundScheduler(timezone="Asia/Shanghai")
        self._scheduler.add_job(run_reminder_cycle, IntervalTrigger(minutes=1),
                                args=[self], id="raid-reminder", max_instances=1, coalesce=True)
        self._scheduler.start()

    async def terminate(self) -> None:
        """按依赖顺序关停：先拒新请求→停截图 worker→停内嵌服务→释放连接池与缓存。"""
        if self._closed:
            return
        self._closed = True

        try:
            if self._scheduler:
                self._scheduler.shutdown(wait=False)
        except Exception:  # noqa: BLE001
            pass
        self._scheduler = None

        try:
            from .ffxivsp.services import analysis
            analysis.clear_collect_cache()
        except Exception:  # noqa: BLE001
            pass

        from .bot import render as render_service
        try:
            # 浏览器 close/stop 均在 render 的专用 worker 线程执行；放后台等待不卡主循环。
            await render_service.shutdown_async(timeout=15.0)
        except Exception as exc:  # noqa: BLE001
            logger.warning("FFXIVStaticParse：停止截图服务时出现异常：%s", exc)

        try:
            server = self._uvicorn_server
            if server:
                server.should_exit = True
            thread = self._server_thread
            if thread and thread.is_alive():
                await asyncio.to_thread(thread.join, 10.0)
                if thread.is_alive():
                    logger.warning("FFXIVStaticParse：内嵌服务线程未在 10s 内完全退出")
        except Exception:  # noqa: BLE001
            pass
        self._uvicorn_server = None

        try:
            if self._httpx:
                await self._httpx.aclose()
        except Exception:  # noqa: BLE001
            pass
        self._httpx = None

        try:
            from .ffxivsp.core.db import engine
            await asyncio.to_thread(engine.dispose)
        except Exception:  # noqa: BLE001
            pass
        logger.info("FFXIVStaticParse 内嵌实例已停止")

    # ---------------- 主动消息 ----------------

    def submit_message(self, umo: str, text: str, at_all: bool = False) -> None:
        """从后台线程向会话投递消息；@all 为尽力而为，失败自动降级纯文本。"""
        if self._closed or not umo or not self._loop:
            return

        async def _send(with_at: bool) -> None:
            try:
                chain = []
                if with_at:
                    try:
                        from astrbot.api.message_components import At
                        chain.append(At(qq="all"))
                        chain.append(Plain("\n"))
                    except Exception:  # noqa: BLE001
                        pass
                chain.append(Plain(text))
                await self.context.send_message(umo, chain)
            except Exception:  # noqa: BLE001
                if with_at:
                    await self.context.send_message(umo, [Plain(text)])
                else:
                    logger.warning("FFXIVStaticParse 主动消息发送失败：%s", umo)

        try:
            asyncio.run_coroutine_threadsafe(_send(at_all), self._loop)
        except Exception:  # noqa: BLE001
            logger.warning("FFXIVStaticParse 主动消息入队失败：%s", umo)

    # ---------------- 群绑定 ----------------

    def _project_bindings(self, project_id: int) -> dict:
        """绑定本项目的群列表（umo + 绑定时的项目名 / pid），面板项目设置展示用。"""
        items = [{"umo": umo, "name": info.get("name") or "", "pid": info.get("pid") or ""}
                 for umo, info in self.store.bindings_for_project(int(project_id))]
        return {"items": items}

    def _reminder_test(self, project_id: int) -> dict:
        """向绑定本项目的所有群发送一条测试提醒；返回送达的群数量。

        @全体成员取项目当前的提醒设置（与真实提醒一致）；不计入提醒去重。
        """
        from .ffxivsp.core.db import SessionLocal
        from .ffxivsp.models import Project
        from .ffxivsp.services.prefs import get_reminder_at_all

        project_id = int(project_id)
        bindings = self.store.bindings_for_project(project_id)
        if not bindings:
            return {"sent": 0}
        name = ""
        at_all = False
        try:
            with SessionLocal() as db:
                project = db.get(Project, project_id)
                name = project.name if project else ""
                at_all = get_reminder_at_all(db, project_id)
        except Exception:  # noqa: BLE001 - 设置读取失败时按默认值发纯文本
            pass
        text = (f"【上班提醒·测试】{name}\n"
                "这是一条测试消息：如果看到它，说明上班提醒可以正常送达本群。")
        for umo, _ in bindings:
            self.submit_message(umo, text, at_all=at_all)
        return {"sent": len(bindings)}

    # ---------------- 插件页面 API 隧道 ----------------

    async def _api_tunnel(self):
        """把 Dashboard 桥请求转发给内部回环 FastAPI 实例。

        前端经 ``AstrBotPluginView.apiPost("api", {method, path, query, body})``
        调用；桥只支持 GET/POST，因此原始 HTTP 方法（含 PUT/PATCH/DELETE）
        由 body 显式携带。响应统一包一层 ``{"data": ..., "_sp": 1}``，
        规避桥对顶层 ``data`` 字段的自动解包规则；错误消息带 ``[状态码]``
        前缀，前端适配层据此还原 err.status。
        """
        if self._closed or self._httpx is None:
            return _json_err("[503] 插件正在停用，请稍后重试", 503)
        payload = await _read_json_body()
        method = str(payload.get("method") or "GET").upper()
        path = str(payload.get("path") or "")
        if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            return _json_err(f"[400] 不支持的 method：{method}", 400)
        if not path.startswith("/") or ".." in path:
            return _json_err("[400] 非法 path", 400)
        query = payload.get("query")
        params: list[tuple[str, str]] = []
        if isinstance(query, dict):
            for key, value in query.items():
                if value is None:
                    continue
                if isinstance(value, (list, tuple)):
                    params.extend((key, str(item)) for item in value)
                else:
                    params.append((key, str(value)))
        body = payload.get("body")
        url = f"http://127.0.0.1:{self.port}/api/v1{path}"

        last_exc: Exception | None = None
        for _ in range(3):  # 内嵌服务刚启动时可能有短暂连接拒绝
            try:
                resp = await self._httpx.request(
                    method, url, params=params, json=body if body is not None else None)
                break
            except Exception as exc:  # noqa: BLE001 - httpx 连接类错误
                last_exc = exc
                await asyncio.sleep(0.3)
        else:
            return _json_err(f"[502] 内嵌服务不可达：{last_exc}", 502)

        text = resp.text
        try:
            data = json.loads(text) if text else None
        except ValueError:
            data = text
        if resp.status_code >= 400:
            detail = data.get("detail") if isinstance(data, dict) else data
            if not isinstance(detail, str):
                detail = json.dumps(detail, ensure_ascii=False) if detail is not None else ""
            detail = detail or resp.reason_phrase or "请求失败"
            return _json_err(f"[{resp.status_code}] {detail}", resp.status_code)
        return _json_ok({"data": data, "_sp": 1})

    # ---------------- 命令 ----------------

    # filter.command 触发后 message_str 仍含命令关键字本身（如「/FF14固定队绑定 xxx」），
    # 需要把关键字 token（连同 / 等前缀符号）剥掉再交给命令逻辑。
    _COMMAND_NAMES = frozenset({"ff14固定队帮助", "ff14固定队绑定", "ff14固定队解绑",
                                "ff14固定队同步", "ff14固定队简介", "ff14固定队近况",
                                "ff14固定队dps", "ff14固定队排班", "ff14固定队进度",
                                "ff14固定队上传", "ff14固定队施法", "ff14固定队gcd",
                                "ff14固定队药轴"})

    @classmethod
    def _args(cls, event: AstrMessageEvent) -> list[str]:
        tokens = [part for part in str(event.message_str or "").split() if part]
        for i, token in enumerate(tokens):
            key = token.strip("/！!。.．").lower()
            if key in cls._COMMAND_NAMES:
                return tokens[i + 1:]
        return tokens[1:] if len(tokens) > 1 else []

    @staticmethod
    def _umo(event: AstrMessageEvent) -> str:
        return getattr(event, "unified_msg_origin", "") or ""

    @filter.command("FF14固定队帮助")
    async def cmd_help(self, event: AstrMessageEvent):
        image = await self.commands.help_image()
        if image:
            yield event.chain_result([Image(file=self._save_png(image))])
        else:
            yield event.plain_result(self.commands.help_text())

    @filter.command("FF14固定队绑定")
    @filter.permission_type(PermissionType.ADMIN)
    async def cmd_bind(self, event: AstrMessageEvent):
        try:
            text = self.commands.bind(self._umo(event), self._args(event))
        except CommandError as exc:
            text = f"绑定失败：{exc}"
        yield event.plain_result(text)

    @filter.command("FF14固定队解绑")
    @filter.permission_type(PermissionType.ADMIN)
    async def cmd_unbind(self, event: AstrMessageEvent):
        try:
            text = self.commands.unbind(self._umo(event), self._args(event))
        except CommandError as exc:
            text = f"解绑失败：{exc}"
        yield event.plain_result(text)

    @filter.command("FF14固定队同步")
    @filter.permission_type(PermissionType.ADMIN)
    async def cmd_sync(self, event: AstrMessageEvent):
        try:
            text, job_info = self.commands.sync(self._umo(event), self._args(event))
        except CommandError as exc:
            text, job_info = f"同步失败：{exc}", None
        yield event.plain_result(text)
        if job_info:
            self.commands.watch_sync_job(job_info)

    @filter.command("FF14固定队简介")
    async def cmd_intro(self, event: AstrMessageEvent):
        try:
            result = await self.commands.intro(self._umo(event), self._args(event))
        except CommandError as exc:
            yield event.plain_result(f"简介失败：{exc}")
            return
        if result.get("image"):
            yield event.chain_result([Image(file=self._save_png(result["image"]))])
        else:
            yield event.plain_result(result["text"])
        if result.get("links_text"):
            yield event.plain_result(result["links_text"])

    @filter.command("FF14固定队近况")
    async def cmd_overview(self, event: AstrMessageEvent):
        try:
            result = await self.commands.overview(self._umo(event), self._args(event))
        except CommandError as exc:
            yield event.plain_result(f"近况失败：{exc}")
            return
        if result.get("image"):
            yield event.chain_result([Image(file=self._save_png(result["image"]))])
        else:
            yield event.plain_result(result["text"])

    @filter.command("FF14固定队DPS", alias={"FF14固定队dps", "FF14固定队Dps",
                                           "FF14固定队dPS", "FF14固定队dpS",
                                           "FF14固定队DpS", "FF14固定队dPs",
                                           "FF14固定队DPs"})
    async def cmd_dps(self, event: AstrMessageEvent):
        try:
            image = await self.commands.dps(self._umo(event), self._args(event))
        except CommandError as exc:
            yield event.plain_result(f"DPS 失败：{exc}")
            return
        except RuntimeError as exc:
            yield event.plain_result(f"DPS 出图失败：{exc}")
            return
        yield event.chain_result([Image(file=self._save_png(image))])

    @filter.command("FF14固定队施法")
    async def cmd_casts(self, event: AstrMessageEvent):
        try:
            image = await self.commands.casts(self._umo(event), self._args(event))
        except CommandError as exc:
            yield event.plain_result(f"施法失败：{exc}")
            return
        except RuntimeError as exc:
            yield event.plain_result(f"施法出图失败：{exc}")
            return
        yield event.chain_result([Image(file=self._save_png(image))])

    @filter.command("FF14固定队GCD", alias={"FF14固定队gcd", "FF14固定队Gcd"})
    async def cmd_casts_gcd(self, event: AstrMessageEvent):
        try:
            image = await self.commands.casts_gcd(self._umo(event), self._args(event))
        except CommandError as exc:
            yield event.plain_result(f"GCD 失败：{exc}")
            return
        except RuntimeError as exc:
            yield event.plain_result(f"GCD 出图失败：{exc}")
            return
        yield event.chain_result([Image(file=self._save_png(image))])

    @filter.command("FF14固定队药轴")
    async def cmd_casts_potion(self, event: AstrMessageEvent):
        try:
            image = await self.commands.casts_potion(self._umo(event), self._args(event))
        except CommandError as exc:
            yield event.plain_result(f"爆发药失败：{exc}")
            return
        except RuntimeError as exc:
            yield event.plain_result(f"爆发药出图失败：{exc}")
            return
        yield event.chain_result([Image(file=self._save_png(image))])

    @filter.command("FF14固定队排班")
    async def cmd_schedule(self, event: AstrMessageEvent):
        try:
            result = await self.commands.schedule(self._umo(event), self._args(event))
        except CommandError as exc:
            yield event.plain_result(f"排班失败：{exc}")
            return
        if result.get("image"):
            yield event.chain_result([Image(file=self._save_png(result["image"]))])
        else:
            yield event.plain_result(result["text"])

    @filter.command("FF14固定队进度")
    async def cmd_progress(self, event: AstrMessageEvent):
        try:
            image = await self.commands.progress(self._umo(event), self._args(event))
        except CommandError as exc:
            yield event.plain_result(f"进度失败：{exc}")
            return
        except RuntimeError as exc:
            yield event.plain_result(f"进度出图失败：{exc}")
            return
        yield event.chain_result([Image(file=self._save_png(image))])

    @filter.command("FF14固定队上传")
    @filter.permission_type(PermissionType.ADMIN)
    async def cmd_upload(self, event: AstrMessageEvent):
        try:
            text, _ = self.commands.upload(self._umo(event), self._args(event))
        except CommandError as exc:
            text = f"上传失败：{exc}"
        yield event.plain_result(text)

    # ---------------- 图片落盘 ----------------

    def _save_png(self, data: bytes) -> str:
        import tempfile

        fd, path = tempfile.mkstemp(prefix="ffxivsp-", suffix=".png")
        with open(fd, "wb") as fh:
            fh.write(data)
        return path
