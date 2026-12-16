"""机器人命令实现。命令通过 AstrBot 装饰器在 main.py 注册，这里放具体逻辑。"""

from __future__ import annotations

import logging
import re
import threading
import urllib.parse

from .client import InternalClient
from . import render as render_service
from . import texts

logger = logging.getLogger(__name__)

PID_RE = re.compile(r"^[2-9A-HJ-KM-NP-TV-Z]{4}-?[2-9A-HJ-KM-NP-TV-Z]{4}$", re.IGNORECASE)
POSITIONS = ("MT", "ST", "D1", "D2", "D3", "D4", "H1", "H2")
METRIC_ALIASES = {"ndps": "ndps", "rdps": "rdps", "adps": "adps", "活跃率": "active"}
RANGE_ALIASES = {"全部": "all", "最近一周": "week", "最近两周": "2weeks", "30天": "30d"}


class CommandError(RuntimeError):
    """命令可预期失败：直接把消息回复给用户。"""


class Commands:
    def __init__(self, plugin) -> None:
        self.plugin = plugin

    # ---------------- 公共工具 ----------------

    @property
    def client(self) -> InternalClient:
        return self.plugin.client

    @property
    def store(self):
        return self.plugin.store

    def _render_url(self, page: str, query: dict) -> str:
        qs = urllib.parse.urlencode(query)
        return f"http://127.0.0.1:{self.plugin.port}/render/{page}.html?{qs}"

    def _projects_by_pid(self) -> dict[str, dict]:
        projects = self.client.get("/projects") or []
        return {str(p.get("pid") or "").upper(): p for p in projects if p.get("pid")}

    def resolve_project(self, args: list[str], umo: str) -> tuple[dict, list[str]]:
        """从参数中找项目 pid；找不到则回落到群绑定。返回 (project, 剩余参数)。"""
        by_pid = self._projects_by_pid()
        rest = list(args)
        for token in list(rest):
            hit = by_pid.get(token.strip().upper())
            if hit:
                rest.remove(token)
                return hit, rest
        binding = self.store.binding(umo)
        if binding:
            project = by_pid.get(str(binding.get("pid") or "").upper())
            if project:
                return project, rest
            raise CommandError("本群绑定的项目已不存在，请重新绑定。")
        raise CommandError("本群未绑定项目：请带上项目 id，或先使用「FF14固定队绑定 <项目id>」。")

    async def _render_or_raise(self, page: str, query: dict) -> bytes:
        try:
            return await render_service.render_image(self._render_url(page, query))
        except RuntimeError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"图片渲染失败：{exc}") from exc

    # ---------------- 帮助 ----------------

    async def help_image(self) -> bytes | None:
        try:
            return await render_service.render_image(self._render_url("help", {}))
        except Exception as exc:  # noqa: BLE001
            logger.warning("帮助出图失败，降级文字：%s", exc)
            return None

    @staticmethod
    def help_text() -> str:
        return texts.help_text()

    # ---------------- 绑定 ----------------

    def bind(self, umo: str, args: list[str]) -> str:
        if not args:
            raise CommandError("用法：FF14固定队绑定 <项目id>。项目 id 是 8 位随机 ID（形如 K7Q2-MX4T），在前端项目页可复制。")
        by_pid = self._projects_by_pid()
        token = args[0].strip().upper()
        project = by_pid.get(token)
        if not project:
            raise CommandError(f"找不到项目「{token}」。项目 id 是面板项目页页头的 "
                               "8 位编码（如 K7Q2-MX4T），可复制后重新发送。")
        self.store.bind(umo, project["id"], project["pid"], project.get("name") or "")
        return f"已绑定：{project.get('name')}（{project['pid']}）。此后省略项目 id 的命令都会使用该项目。"

    def unbind(self, umo: str, args: list[str]) -> str:
        if args:
            raise CommandError("用法：FF14固定队解绑（无需参数）。")
        binding = self.store.binding(umo)
        if not binding:
            return "本群没有绑定任何项目。"
        self.store.unbind(umo)
        name = binding.get("name") or ""
        pid = binding.get("pid") or ""
        return f"已解绑：{name}（{pid}）。此后省略项目 id 的命令需要重新绑定或带上项目 id。"

    # ---------------- 同步 ----------------

    def sync(self, umo: str, args: list[str]) -> tuple[str, dict | None]:
        """返回 (即时回复, 后台任务信息或 None)。仅管理员。"""
        from ..ffxivsp.core.db import SessionLocal
        from ..ffxivsp.services import tasks as task_service
        from ..ffxivsp.services.dps import group_missing_by_fight, missing_windows

        project, rest = self.resolve_project(args, umo)
        limit = None
        for token in list(rest):
            if token.isdigit():
                limit = max(1, min(200, int(token)))
                rest.remove(token)
        if rest:
            raise CommandError(f"无法识别的参数：{' '.join(rest)}")

        with SessionLocal() as db:
            running = next((j for j in task_service.list_jobs()
                            if j.get("kind") in ("dps_sync", "dps_casts")
                            and int(j.get("project_id") or 0) == int(project["id"])
                            and j.get("status") == "running"), None)
            if running:
                raise CommandError("该项目已有同步任务在进行中，请等待完成。")
            missing = missing_windows(db, int(project["id"]), phase=None)
            if not missing:
                return f"{project.get('name')}：没有缺失的 DPS 缓存，无需同步。", None
            groups = group_missing_by_fight(missing)
            planned_pulls = min(len(groups), limit or 50)
            job = task_service.start_dps_sync_job(
                int(project["id"]), phase=None, limit=limit or 50)

        reply = f"{project.get('name')}：同步进行中（本次补拉 {planned_pulls} 把）。"
        if limit is not None:
            rest_pulls = max(0, len(groups) - planned_pulls)
            reply += f" 当前剩余缺口 {rest_pulls} 把。"
        reply += " 完成后会再发一条结果通知。" if self.plugin.sync_notify else ""
        return reply, {"job_id": job["id"], "project": project, "umo": umo}

    def watch_sync_job(self, info: dict) -> None:
        """后台线程轮询任务，完成后按开关推送结果。"""
        if not self.plugin.sync_notify:
            return
        from ..ffxivsp.services import tasks as task_service

        def _run() -> None:
            job_id = info.get("job_id")
            project = info.get("project") or {}
            for _ in range(720):  # 最多 1 小时
                job = task_service.get_job(job_id)
                if not job or job.get("status") != "running":
                    break
                import time
                time.sleep(5)
            job = task_service.get_job(job_id) or {}
            status = job.get("status") or "unknown"
            if status == "done":
                text = (f"{project.get('name')}：DPS 同步完成。"
                        f"补拉 {job.get('filled', '?')} 把，剩余 {job.get('rest', '?')} 把。")
            else:
                text = f"{project.get('name')}：DPS 同步结束（状态 {status}）。"
            self.plugin.submit_message(info.get("umo"), text)

        threading.Thread(target=_run, daemon=True, name="ffxivsp-sync-watch").start()

    # ---------------- 简介 ----------------

    async def intro(self, umo: str, args: list[str]) -> dict:
        project, rest = self.resolve_project(args, umo)
        if rest:
            raise CommandError(f"无法识别的参数：{' '.join(rest)}")
        text, links_text = texts.intro_text(self.client, int(project["id"]))
        image = None
        try:
            image = await self._render_or_raise("intro", {"project": project["id"]})
        except RuntimeError as exc:
            logger.warning("简介出图失败，降级文字：%s", exc)
        return {"image": image, "text": text, "links_text": links_text}

    # ---------------- 近况 ----------------

    async def overview(self, umo: str, args: list[str]) -> dict:
        project, rest = self.resolve_project(args, umo)
        if rest:
            raise CommandError(f"无法识别的参数：{' '.join(rest)}")
        text = texts.overview_text(self.client, int(project["id"]))
        image = None
        try:
            image = await self._render_or_raise("overview", {"project": project["id"]})
        except RuntimeError as exc:
            logger.warning("近况出图失败，降级文字（无图表）：%s", exc)
        return {"image": image, "text": text}

    # ---------------- DPS ----------------

    def _resolve_identity(self, project_id: int, token: str) -> str:
        """身份/位置 → aggregate 的 identity 键（c:<id> 或 n:<名>|<服>）。失败抛 CommandError。"""
        from sqlalchemy import select

        from ..ffxivsp.core.db import SessionLocal
        from ..ffxivsp.models import Character, RosterAssignment
        from ..ffxivsp.services.jobs import canonical_job

        token = token.strip()
        if not token:
            raise CommandError("用法：FF14固定队DPS <身份/位置> [口径] [分P] [项目id]。身份如「MT」「D1」，"
                               "或完整「角色名@服务器@位置@职业名」（已结束的历史身份同样可查）。")
        with SessionLocal() as db:
            if token.upper() in POSITIONS:
                pos = token.upper()
                rows = list(db.scalars(select(RosterAssignment).where(
                    RosterAssignment.project_id == project_id,
                    RosterAssignment.position == pos,
                )))
                if not rows:
                    raise CommandError(f"名册中从未有过 {pos}。")
                current = [r for r in rows if r.ends_on is None]
                if current:
                    # 在队身份：regular 优先，其次最早开始（保持原口径）。
                    current.sort(key=lambda r: (0 if r.kind == "regular" else 1,
                                                r.starts_on or "", int(r.id)))
                    target = current[0]
                else:
                    # 该位置已全部离任：回退到最近一段历史身份（含代打），仍可查询。
                    rows.sort(key=lambda r: (r.starts_on or "", int(r.id)))
                    target = rows[-1]
                # 身份键 = i:<assignment_id>（与 DPS / 施法分析聚合口径一致，
                # 职业内置于身份，换职业的数据各自归位）。
                return f"i:{int(target.id)}"

            parts = token.split("@")
            if len(parts) != 4:
                raise CommandError("身份格式：角色名@服务器@位置@职业名，或位置（MT/ST/D1/D2/D3/D4/H1/H2）。"
                                   "已结束的历史身份同样可查。")
            name, server, pos, job = (p.strip() for p in parts)
            pos = pos.upper()
            rows = list(db.scalars(select(RosterAssignment).where(
                RosterAssignment.project_id == project_id,
            )))
            wanted_job = canonical_job(job) or job
            matches = []
            for row in rows:
                if str(row.position or "").upper() != pos:
                    continue
                char = db.get(Character, int(row.character_id)) if row.character_id else None
                if not char:
                    continue
                if (char.name or "").casefold() != name.casefold() \
                        or (char.server or "").casefold() != server.casefold():
                    continue
                row_job = canonical_job(row.job or "") or row.job
                if wanted_job and row_job != wanted_job:
                    continue
                matches.append(row)
            if not matches:
                raise CommandError(f"名册中找不到身份「{token}」（需与名册登记完全一致，"
                                   "支持已结束的历史身份）。")
            # 同名同职业多段身份：优先当前在队，其次最近开始的一段（确定性）。
            current = [m for m in matches if m.ends_on is None]
            pool = current or matches
            pool.sort(key=lambda r: (r.starts_on or "", int(r.id)))
            return f"i:{int((pool[0] if current else pool[-1]).id)}"

    def _default_phase(self, project_id: int) -> int:
        """最远且有数据的阶段。"""
        from sqlalchemy import select

        from ..ffxivsp.core.db import SessionLocal
        from ..ffxivsp.models import Fight, FightPhaseDps, Report
        from ..ffxivsp.services.dps import usable_windows
        from ..ffxivsp.services.phase import phase_stats

        with SessionLocal() as db:
            phases = [int(item["phase"]) for item in phase_stats(db, project_id)] or [1]
            fights = list(db.scalars(select(Fight).where(
                Fight.project_id == project_id, Fight.is_trash == 0)))
            if not fights:
                raise CommandError("该项目还没有战斗记录。")
            cached_rows = list(db.scalars(select(FightPhaseDps).where(
                FightPhaseDps.fight_id.in_([int(f.id) for f in fights]))))
            revisions = {int(r.id): r.revision for r in db.scalars(
                select(Report).where(Report.project_id == project_id))}
            fight_report = {int(f.id): int(f.report_id) for f in fights}
            cached = set()
            for row in cached_rows:
                rev = revisions.get(fight_report.get(int(row.fight_id), 0))
                if rev is None or row.report_revision is None or int(row.report_revision) == int(rev or 0):
                    cached.add((int(row.fight_id), int(row.phase)))
            completed = set()
            for fight in fights:
                for window in usable_windows(fight):
                    completed.add((int(fight.id), int(window.phase)))
            for phase in sorted(phases, reverse=True):
                if any((fid, phase) in cached for fid, _ in completed):
                    return phase
            for phase in sorted(phases, reverse=True):
                if any((fid, phase) in completed for fid, _ in completed):
                    return phase
        raise CommandError("还没有可用于 DPS 的阶段数据。")

    async def dps(self, umo: str, args: list[str]) -> bytes:
        if not args:
            raise CommandError("用法：FF14固定队DPS <身份/位置> [口径] [分P] [项目id]。")
        return await self._dps_impl(umo, args)

    async def _dps_impl(self, umo: str, args: list[str]) -> bytes:
        identity_token = args[0]
        rest = args[1:]

        phase = None
        metric = None
        pid_token = None
        for token in list(rest):
            match = re.fullmatch(r"[Pp](\d{1,2})", token)
            if match:
                phase = int(match.group(1))
                rest.remove(token)
                continue
            if token.lower() in METRIC_ALIASES:
                metric = METRIC_ALIASES[token.lower()]
                rest.remove(token)
                continue
            if PID_RE.match(token):
                pid_token = token
                rest.remove(token)
                continue
        if rest:
            raise CommandError(f"无法识别的参数：{' '.join(rest)}")

        project, _ = self.resolve_project([pid_token] if pid_token else [], umo)
        project_id = int(project["id"])
        identity = self._resolve_identity(project_id, identity_token)
        if phase is None:
            phase = self._default_phase(project_id)
        if metric is None:
            # 未显式指定口径：用项目默认（面板项目设置里可改；未设置 = ndps）。
            from ..ffxivsp.core.db import SessionLocal
            from ..ffxivsp.services.prefs import get_dps_metric
            with SessionLocal() as db:
                metric = get_dps_metric(db, project_id)
        query = {"project": project_id, "phase": phase, "metric": metric,
                 "identity": identity}
        # DPS 命令规格：渲染失败直接报错（图表无法纯文字表示）
        return await self._render_or_raise("dps", query)

    # ---------------- 施法分析 ----------------

    def _parse_cast_args(self, args: list[str], usage: str) -> tuple:
        """解析 [分P] [时间范围] [项目id] 公共参数，返回 (phase, range, pid_token, rest)。"""
        phase = None
        range_value = "all"
        pid_token = None
        rest = list(args)
        for token in list(rest):
            match = re.fullmatch(r"[Pp](\d{1,2})", token)
            if match:
                phase = int(match.group(1))
                rest.remove(token)
                continue
            if token in RANGE_ALIASES:
                range_value = RANGE_ALIASES[token]
                rest.remove(token)
                continue
            if PID_RE.match(token):
                pid_token = token
                rest.remove(token)
                continue
        if rest:
            raise CommandError(f"无法识别的参数：{' '.join(rest)}（{usage}）")
        return phase, range_value, pid_token

    async def casts(self, umo: str, args: list[str]) -> bytes:
        """FF14固定队施法 <身份/位置> [分P] [技能名] [时间范围] [项目id]。"""
        if not args:
            raise CommandError("用法：FF14固定队施法 <身份/位置> [分P] [技能名] [时间范围] [项目id]。"
                               "技能名省略 = 施法概览；GCD 利用率请用「FF14固定队GCD」，"
                               "爆发药请用「FF14固定队药轴」。")
        identity_token = args[0]
        rest = args[1:]

        phase = None
        range_value = "all"
        pid_token = None
        skill_tokens: list[str] = []
        for token in list(rest):
            match = re.fullmatch(r"[Pp](\d{1,2})", token)
            if match:
                phase = int(match.group(1))
                rest.remove(token)
                continue
            if token in RANGE_ALIASES:
                range_value = RANGE_ALIASES[token]
                rest.remove(token)
                continue
            if PID_RE.match(token):
                pid_token = token
                rest.remove(token)
                continue
        skill_tokens = rest
        skill_name = "".join(skill_tokens).strip()

        project, _ = self.resolve_project([pid_token] if pid_token else [], umo)
        project_id = int(project["id"])
        identity = self._resolve_identity(project_id, identity_token)

        query: dict = {"project": project_id, "identity": identity,
                       "range": range_value}
        if not skill_name:
            if phase is None:
                phase = self._default_phase(project_id)
            query.update({"phase": phase})
            return await self._render_or_raise("casts", query)

        # 技能名 → action_id（本地技能包精确匹配）
        from ..ffxivsp.services import skilldb
        hits = skilldb.find_by_name(skill_name)
        if not hits:
            raise CommandError(f"技能库中找不到「{skill_name}」。请核对技能全名。")
        action_ids = {int(h["action_id"]) for h in hits}
        if len(action_ids) > 1:
            names = "、".join(sorted({str(h.get("class_job_name") or h.get("class_job") or "?") for h in hits}))
            raise CommandError(f"「{skill_name}」对应多个技能（{names}），请换用更精确的名称。")
        if phase is None:
            phase = self._default_phase(project_id)
        query.update({"phase": phase, "mode": "skill", "action_id": sorted(action_ids)[0]})
        return await self._render_or_raise("casts", query)

    async def casts_gcd(self, umo: str, args: list[str]) -> bytes:
        """FF14固定队GCD <身份/位置> [分P] [时间范围] [项目id]。

        必须带身份：GCD 利用率图与断档提醒都是单人视角。
        """
        usage = "用法：FF14固定队GCD <身份/位置> [分P] [时间范围] [项目id]"
        if not args:
            raise CommandError(usage)
        identity_token = args[0]
        phase, range_value, pid_token = self._parse_cast_args(args[1:], usage)
        project, _ = self.resolve_project([pid_token] if pid_token else [], umo)
        project_id = int(project["id"])
        identity = self._resolve_identity(project_id, identity_token)
        if phase is None:
            phase = self._default_phase(project_id)
        return await self._render_or_raise("casts", {
            "project": project_id, "identity": identity, "phase": phase,
            "range": range_value, "mode": "gcd"})

    async def casts_potion(self, umo: str, args: list[str]) -> bytes:
        """FF14固定队药轴 <身份/位置> [时间范围] [项目id]。"""
        usage = "用法：FF14固定队药轴 <身份/位置> [时间范围] [项目id]"
        if not args:
            raise CommandError(usage)
        identity_token = args[0]
        phase, range_value, pid_token = self._parse_cast_args(args[1:], usage)
        if phase is not None:
            raise CommandError("爆发药是战斗级分析，不支持分 P 参数。"
                               f"（{usage}）")
        project, _ = self.resolve_project([pid_token] if pid_token else [], umo)
        project_id = int(project["id"])
        identity = self._resolve_identity(project_id, identity_token)
        return await self._render_or_raise("casts", {
            "project": project_id, "identity": identity,
            "range": range_value, "mode": "potion"})

    # ---------------- 排班 ----------------

    async def schedule(self, umo: str, args: list[str]) -> dict:
        project, rest = self.resolve_project(args, umo)
        if rest:
            raise CommandError(f"无法识别的参数：{' '.join(rest)}")
        text = texts.schedule_text(self.client, int(project["id"]))
        image = None
        try:
            image = await self._render_or_raise("schedule", {"project": project["id"]})
        except RuntimeError as exc:
            logger.warning("排班出图失败，降级文字：%s", exc)
        return {"image": image, "text": text}

    # ---------------- 进度 ----------------

    async def progress(self, umo: str, args: list[str]) -> bytes:
        range_value = "all"
        pid_token = None
        rest = list(args)
        for token in list(rest):
            if token in RANGE_ALIASES:
                range_value = RANGE_ALIASES[token]
                rest.remove(token)
            elif PID_RE.match(token):
                pid_token = token
                rest.remove(token)
        if rest:
            raise CommandError(f"无法识别的参数：{' '.join(rest)}"
                               "（时间范围：全部/最近一周/最近两周/30天）")
        project, _ = self.resolve_project([pid_token] if pid_token else [], umo)
        # 进度命令规格：渲染失败直接报错
        return await self._render_or_raise(
            "progress", {"project": project["id"], "range": range_value})

    # ---------------- 上传 ----------------

    def upload(self, umo: str, args: list[str]) -> tuple[str, dict | None]:
        if not args:
            raise CommandError("用法：FF14固定队上传 <fflogs链接> [项目id]")
        url = args[0]
        rest = args[1:]
        project, leftover = self.resolve_project(rest, umo)
        if leftover:
            raise CommandError(f"无法识别的参数：{' '.join(leftover)}")
        from ..ffxivsp.core.db import SessionLocal
        from ..ffxivsp.services.importer import import_report, parse_input

        try:
            host, code = parse_input(url)
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        with SessionLocal() as db:
            from ..ffxivsp.models import Report
            from sqlalchemy import select as _select

            from ..ffxivsp.models import Project
            row = db.scalar(_select(Report).where(
                Report.project_id == int(project["id"]), Report.host == host,
                Report.code == code))
            if row:
                raise CommandError(f"报告 {code} 已在项目「{project.get('name')}」中，无需重复导入。")
            project_row = db.get(Project, int(project["id"]))
            from ..ffxivsp.services.fflogs import FflogsError, make_client
            client = make_client(None, db)
            try:
                result = import_report(db, project_row, host, code, client)
            except FflogsError as exc:
                raise CommandError(f"FFLogs 导入失败：{exc}") from exc
        title = result.get("title") or ""
        return (f"已导入报告 {code}{('「' + title + '」') if title else ''}："
                f"新增 {result.get('new_fights', 0)} 场战斗，"
                f"{result.get('kills', 0)} 次击杀，匹配 {result.get('matched_participants', 0)} 人。"), None
