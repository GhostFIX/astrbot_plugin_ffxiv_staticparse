"""报告导入：upsert 报告/战斗/参战者 -> 角色匹配 -> 场次与出勤重建。"""

from __future__ import annotations

import hashlib
import json
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Fight, FightParticipant, Project, Report, now_ms
from .clear_snapshot import refresh_clear_snapshot
from .coverage import refresh_fight_covers
from .encounters import pick_encounter
from .fflogs import FflogsClient
from .jobs import job_role
from .matcher import Matcher
from .phase import build_report_phase_meta, phase_meta_for_encounter, phase_meta_json
from .sessionizer import rebuild_sessions

CODE_RE = re.compile(r"[A-Za-z0-9]{6,32}")
URL_RE = re.compile(r"/reports/([A-Za-z0-9]+)")


def parse_input(raw: str, default_host: str = "cn") -> tuple[str, str]:
    """从链接或裸码解析出 (host, code)。"""
    text = (raw or "").strip()
    host = default_host
    if "cn.fflogs.com" in text:
        host = "cn"
    elif "fflogs.com" in text:
        host = "global"
    match = URL_RE.search(text)
    code = match.group(1) if match else text
    if not CODE_RE.fullmatch(code):
        raise ValueError("无法识别的报告链接或报告代码，请检查后重试")
    return host, code


def import_report(db: Session, project: Project, host: str, code: str, client: FflogsClient) -> dict:
    payload = client.fetch_report(code)

    report = db.scalar(select(Report).where(
        Report.project_id == project.id, Report.host == host, Report.code == code,
    ))
    if not report:
        report = Report(project_id=project.id, host=host, code=code, created_at=now_ms())
        db.add(report)
        db.flush()

    report.title = payload.title or report.title
    report.start_at = payload.start_time or report.start_at
    report.end_at = payload.end_time or report.end_at
    report.revision = payload.revision if payload.revision is not None else report.revision
    report.visibility = payload.visibility or report.visibility
    report.zone_name = payload.zone_name or report.zone_name

    # 0.2.1：副本限制（prefs.encounter_id）在战斗级生效。此前只决定「要不要
    # 导入整份报告」，混合副本报告（龙诗+绝妖星同 report）会把其他副本战斗
    # 一起导入，进度/DPS 被污染。非所选副本战斗软删除（is_trash=1）：读数都
    # 过滤 trash，取消限制后重新导入同一份报告即可恢复。
    from .prefs import get_encounter_id
    pref_encounter_id = get_encounter_id(db, project.id)

    # 0.1.8 副本：取第一个非 trash 战斗的 encounterID/name；多副本取出现最多者。
    # 设置了副本限制时按过滤后的战斗取，报告副本标签与统计口径一致。
    scoped_fights = payload.fights
    if pref_encounter_id is not None:
        scoped = [f for f in payload.fights
                  if int(f.get("encounterID") or 0) in (0, int(pref_encounter_id))]
        if scoped:
            scoped_fights = scoped
    encounter_id, encounter_name = pick_encounter(scoped_fights)
    if encounter_id is not None:
        report.encounter_id = encounter_id
        report.encounter_name = encounter_name or report.encounter_name
    # 0.1.9 阶段元数据：按 encounterID 存 FFLogs report.phases，供 canonical P1..Pn 使用。
    # 新版 FFLogs 返回为空时保留旧值，避免一次缺字段的响应把已同步的元数据清空。
    fetched_phase_meta = build_report_phase_meta(payload.phases)
    if fetched_phase_meta:
        report.phase_meta = fetched_phase_meta
    report.sync_status = "ok"
    report.last_error = None
    report.fetched_at = now_ms()

    matcher = Matcher(db, project.id)
    base_time = payload.start_time or 0

    new_fights = 0
    kills = 0
    guests = 0
    matched = 0
    touched: list[Fight] = []

    for raw in payload.fights:
        fight_id = int(raw.get("id") or 0)
        if not fight_id:
            continue
        blocked = (pref_encounter_id is not None
                   and raw.get("encounterID") not in (None, 0)
                   and int(raw["encounterID"]) != int(pref_encounter_id))
        start_rel = int(raw.get("startTime") or 0)
        end_rel = int(raw.get("endTime") or 0)
        start_at = base_time + start_rel if base_time else start_rel
        end_at = base_time + end_rel if base_time else end_rel

        fight = db.scalar(select(Fight).where(Fight.report_id == report.id, Fight.fight_id == fight_id))
        if not fight:
            if blocked:
                continue  # 非所选副本：不建行；取消限制后重导该报告即可纳入
            fight = Fight(report_id=report.id, project_id=project.id, fight_id=fight_id, created_at=now_ms())
            db.add(fight)
            new_fights += 1

        fight.encounter_id = raw.get("encounterID")
        fight.zone_name = raw.get("name") or report.zone_name
        fight.start_at = start_at
        fight.end_at = end_at
        fight.dur_ms = max(0, end_at - start_at)
        fight.is_kill = 1 if raw.get("kill") else 0
        fight.is_trash = 1 if (raw.get("encounterID") == 0 or blocked) else 0
        fight.boss_pct = _float(raw.get("bossPercentage"))
        fight.fight_pct = _float(raw.get("fightPercentage"))
        fight.last_phase = raw.get("lastPhase")
        transitions = raw.get("phaseTransitions") or []
        # 0.1.9：保留 transition id，才能把 FFLogs 阶段元数据（含 intermission）
        # 映射到 canonical P1..Pn；旧数据只有 startTime，会走 last_phase 兜底。
        fight.phase_json = json.dumps(
            [{"id": _int_or_none(t.get("id")),
              "startTime": int(t.get("startTime") or 0) - start_rel}
             for t in transitions],
            ensure_ascii=False,
        )
        fight.phase_meta = phase_meta_json(phase_meta_for_encounter(
            report.phase_meta, raw.get("encounterID")))
        if fight.is_kill and not fight.is_trash:
            kills += 1

        db.flush()  # 拿到 fight.id 后再挂参战者

        existing = {
            p.actor_id: p
            for p in db.scalars(select(FightParticipant).where(FightParticipant.fight_id == fight.id))
        }
        character_ids: set[int] = set()
        for actor_id in raw.get("friendlyPlayers") or []:
            actor = payload.actors.get(int(actor_id))
            if not actor or not _is_real_player(actor):
                continue
            result = matcher.match(actor.name, actor.server)
            row = existing.get(int(actor_id))
            if not row:
                row = FightParticipant(fight_id=fight.id, actor_id=int(actor_id),
                                       name_snapshot=actor.name)
                db.add(row)
            row.name_snapshot = actor.name
            row.server_snapshot = actor.server
            row.job = actor.job
            row.role = job_role(actor.job)
            row.character_id = result.character_id
            row.matched_by = result.matched_by
            row.is_guest = 1 if result.is_guest else 0
            if result.character_id:
                character_ids.add(result.character_id)
            elif result.is_guest:
                guests += 1
        matched += len(character_ids)

        fight.comp_hash = _comp_hash(character_ids)
        touched.append(fight)

    db.flush()
    # 先重建场次（确定 fight.session_id），再按「当天有效名册位置 + 本场参战者」
    # 算 8 位置覆盖，不再拿全体名册 id 比较（9 人名册 + 8 人上场不应算缺员）。
    rebuild_sessions(db, project.id)
    refresh_fight_covers(db, project.id, touched)
    # 0.2.0-beta4：只有「首杀及之前的战斗」变化才会改写 clear_*；post-kill 只增长 active。
    refresh_clear_snapshot(db, project.id)
    db.commit()

    return {
        "project_id": project.id, "host": host, "code": code, "report_id": report.id,
        "title": report.title, "new_fights": new_fights, "kills": kills,
        "guests": guests, "matched_participants": matched,
        "encounter_id": report.encounter_id, "encounter_name": report.encounter_name,
    }


def _is_real_player(actor) -> bool:
    """过滤 'Multiple Players' / Limit Break 这类聚合 actor。"""
    if not actor.server:
        return False
    if (actor.job or "").lower() == "limitbreak":
        return False
    if actor.name in ("Multiple Players", "Limit Break", "LimitBreak"):
        return False
    return True


def _float(value) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _int_or_none(value) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _comp_hash(ids: set[int]) -> str | None:
    if not ids:
        return None
    raw = ",".join(str(i) for i in sorted(ids)).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:16]
