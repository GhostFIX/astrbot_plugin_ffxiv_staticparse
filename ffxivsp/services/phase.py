"""阶段元数据：canonical 阶段、完成判定、中位灭团时间与阶段统计。

0.1.9 起阶段号是 canonical P1..Pn：优先用 FFLogs ``report.phases``（按 encounterID）
并过滤 ``isIntermission=true``；旧报告没有元数据时才按 ``phaseTransitions`` 兜底，
且阶段数不会超过 ``fight.last_phase``。

0.4.0 起所有 DPS 指标 / 阶段检查点缓存（``fight_phase_metric``）已移除；本模块只保留
进度、阶段表、热力图与报告需要的阶段元数据计算。
"""

from __future__ import annotations

import json
import re
import statistics
from collections import Counter

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Fight
from .prefs import PHASE_THRESHOLD_DEFAULT

# FFLogs 阶段名通常自带 "P1: xxx"；没有前缀时补上 canonical 编号。
_PHASE_PREFIX_RE = re.compile(r"^P\d+(?:\s|:|：|$)", re.IGNORECASE)
_PHASE_NAME_PREFIX_RE = re.compile(r"^P\d+\s*[:：\-–—]\s*", re.IGNORECASE)
_INTERMISSION_PREFIX_RE = re.compile(r"^(?:intermission|transition|过渡|中场)\s*[:：]?\s*",
                                     re.IGNORECASE)


# ---------------------------------------------------------------- 阶段元数据
#
# FFLogs ``report.phases`` 按 encounterID 给出该副本的全部阶段，并用
# ``isIntermission`` 标出过场 / 小游戏阶段。0.1.9 起 canonical 阶段 = 过滤掉
# intermission 后的 P1..Pn（例如绝亚历山大 6 个阶段里 2 个 intermission -> P1..P4）。
# 旧报告没有元数据时退回 phaseTransitions，并最多展开到 fight.last_phase 个阶段。


def _safe_int(value) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _load_json(raw):
    if raw is None:
        return None
    if isinstance(raw, (list, dict)):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return None


def normalize_phase_entries(raw) -> list[dict]:
    """把 FFLogs 阶段列表 / 已存 JSON 归一化成 ``[{id,name,isIntermission}]``。

    兼容 ``{"phases": [...]}`` 包装、JSON 字符串、以及 0.1.9 之前没有写入的
    ``is_intermission`` 蛇形键。顺序保持 FFLogs 原样（按 id 递增）。
    """
    data = _load_json(raw)
    if isinstance(data, dict):
        data = data.get("phases")
    if not isinstance(data, list):
        return []
    entries: list[dict] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        phase_id = _safe_int(item.get("id"))
        if phase_id is None:
            continue
        name = str(item.get("name") or "").strip()
        intermission = item.get("isIntermission", item.get("is_intermission", False))
        entries.append({
            "id": phase_id,
            "name": name,
            "isIntermission": bool(intermission),
        })
    return entries


def canonical_phase_entries(raw) -> list[dict]:
    """只保留非 intermission 阶段，索引 0 即 canonical P1。"""
    return [entry for entry in normalize_phase_entries(raw) if not entry["isIntermission"]]


def phase_meta_json(entries) -> str | None:
    """阶段列表 -> 紧凑 JSON；空列表返回 None（避免把空数组写进库）。"""
    normalized = normalize_phase_entries(entries)
    if not normalized:
        return None
    return json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))


def build_report_phase_meta(report_phases) -> str | None:
    """FFLogs ``report.phases`` -> ``{encounterID: [{id,name,isIntermission}]}`` JSON。

    存 Report.phase_meta；Fight.phase_meta 再按自己的 encounter_id 取对应列表。
    """
    data = _load_json(report_phases)
    if not isinstance(data, list):
        return None
    encounters: dict[str, list[dict]] = {}
    for item in data:
        if not isinstance(item, dict):
            continue
        encounter_id = _safe_int(item.get("encounterID", item.get("encounter_id")))
        if encounter_id is None:
            continue
        entries = normalize_phase_entries(item.get("phases"))
        if entries:
            encounters[str(encounter_id)] = entries
    if not encounters:
        return None
    return json.dumps(encounters, ensure_ascii=False, separators=(",", ":"))


def phase_meta_for_encounter(raw, encounter_id) -> list[dict]:
    """从 Report.phase_meta（或原始 report.phases 列表）取某 encounter 的阶段列表。"""
    data = _load_json(raw)
    if data is None:
        return []
    if isinstance(data, list):
        has_encounter = any(
            isinstance(item, dict) and ("encounterID" in item or "encounter_id" in item)
            for item in data
        )
        if has_encounter:
            wanted = _safe_int(encounter_id)
            for item in data:
                if not isinstance(item, dict):
                    continue
                found = _safe_int(item.get("encounterID", item.get("encounter_id")))
                if found == wanted:
                    return normalize_phase_entries(item.get("phases"))
            return []
        return normalize_phase_entries(data)
    if isinstance(data, dict):
        encounters = data.get("encounters")
        if not isinstance(encounters, dict):
            # 兼容直接 {encounterID: {phases: [...]}} 的写法。
            encounters = data if "phases" not in data else None
        if isinstance(encounters, dict):
            value = None
            for key in (str(encounter_id), str(_safe_int(encounter_id))):
                if key in encounters:
                    value = encounters[key]
                    break
            if isinstance(value, dict):
                return normalize_phase_entries(value.get("phases"))
            if isinstance(value, list):
                return normalize_phase_entries(value)
            return []
        return normalize_phase_entries(data.get("phases"))
    return []


def fight_phase_entries(fight: Fight) -> list[dict]:
    """该场战斗所属 encounter 的完整阶段列表（含 intermission）。

    优先读 Fight.phase_meta（导入时从 Report.phase_meta 反归一化）；也兼容调用方
    直接把 Report 对象/Report.phase_meta 挂在 fight 上（纯函数测试、临时查询）。
    """
    entries = normalize_phase_entries(getattr(fight, "phase_meta", None))
    if entries:
        return entries
    report = getattr(fight, "report", None)
    if report is not None:
        entries = phase_meta_for_encounter(getattr(report, "phase_meta", None),
                                           getattr(fight, "encounter_id", None))
        if entries:
            return entries
    return phase_meta_for_encounter(getattr(fight, "report_phase_meta", None),
                                    getattr(fight, "encounter_id", None))


def display_phase_label(index: int, name: str | None) -> str:
    """canonical 阶段显示名，例如 ``P1: Living Liquid``；没名字时退回 ``P1``。"""
    text = (name or "").strip()
    if not text:
        return f"P{index}"
    if _PHASE_PREFIX_RE.match(text):
        return text
    return f"P{index}: {text}"


def short_phase_name(name: str | None) -> str | None:
    """去掉 ``P1:`` / ``Intermission:`` 前缀后的短名（tooltip 用）。"""
    text = (name or "").strip()
    text = _PHASE_NAME_PREFIX_RE.sub("", text)
    text = _INTERMISSION_PREFIX_RE.sub("", text)
    return text.strip() or None


def phase_display_labels(entries) -> list[dict]:
    """canonical 阶段 -> ``[{phase, phase_label, phase_name}]``（1-based）。"""
    out: list[dict] = []
    for index, entry in enumerate(canonical_phase_entries(entries), start=1):
        out.append({
            "phase": index,
            "phase_label": display_phase_label(index, entry.get("name")),
            "phase_name": short_phase_name(entry.get("name")),
        })
    return out


def fight_phase_labels(fight: Fight) -> list[dict]:
    return phase_display_labels(fight_phase_entries(fight))


# ---------------------------------------------------------------- 基础计算


def _parse_transitions(fight: Fight) -> list[dict]:
    """phase_json -> ``[{id, startTime}]``；旧数据没有 id 时 id 为 None。"""
    try:
        raw = json.loads(getattr(fight, "phase_json", None) or "[]")
    except Exception:
        return []
    if not isinstance(raw, list):
        return []
    transitions: list[dict] = []
    for item in raw:
        if isinstance(item, dict):
            start = _safe_int(item.get("startTime"))
            if start is None:
                continue
            transitions.append({"id": _safe_int(item.get("id")), "startTime": max(0, start)})
        elif isinstance(item, (int, float)):  # 兼容极早期只存秒数的数据
            transitions.append({"id": None, "startTime": max(0, int(item))})
    return transitions


def _duration(fight: Fight) -> int:
    return max(0, _safe_int(getattr(fight, "dur_ms", 0)) or 0)


def _bounds_from_starts(starts: list[int], dur_ms: int) -> list[tuple[int, int]]:
    if not starts:
        return []
    bounds: list[tuple[int, int]] = []
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else dur_ms
        bounds.append((start, max(start, end)))
    return bounds


def _canonical_bounds(fight: Fight, canonical: list[dict],
                      transitions: list[dict]) -> list[tuple[int, int]] | None:
    """用 transition id -> canonical 阶段，得到该场实际到达的 canonical 边界。

    P1 固定从 0 开始；每个非 intermission 阶段的 startTime 取同 id 的 transition。
    transition 缺失说明这场还没打到该阶段（阶段是前缀），直接截断。返回 None 表示
    元数据无法使用（例如全部是 intermission），交给旧口径兜底。
    """
    if not canonical:
        return None
    id_starts: dict[int, int] = {}
    for transition in transitions:
        tid = transition.get("id")
        if tid is not None:
            id_starts.setdefault(int(tid), int(transition["startTime"]))
    if transitions and not id_starts:
        # 旧 phase_json 只有 startTime、没有 id，无法映射到 canonical 编号。
        return None
    starts = [0]
    for entry in canonical[1:]:
        start = id_starts.get(int(entry["id"]))
        if start is None:
            break
        if start <= starts[-1]:
            break
        starts.append(start)
    # lastPhase 是 FFLogs 给的最远 canonical 阶段；transition 缺失时至少把它补出来，
    # 避免“log 没有 phaseTransitions”把 P2+ 全部吞掉。缺失的窗口按 0 长度处理。
    last_phase = _safe_int(getattr(fight, "last_phase", None))
    if last_phase is not None and 0 < last_phase <= len(canonical):
        while len(starts) < last_phase:
            starts.append(_duration(fight))
    return _bounds_from_starts(starts, _duration(fight))


def _legacy_bounds(fight: Fight, transitions: list[dict],
                   last_phase: int | None) -> list[tuple[int, int]]:
    """旧报告兜底：按 transition 时间切分，阶段数不超过 fight.last_phase。"""
    rels = sorted({int(item["startTime"]) for item in transitions
                   if item["startTime"] is not None})
    if last_phase is not None and last_phase > 0:
        # N 个阶段只有 N-1 个内部边界；多出来的 transition 多半是 intermission。
        rels = rels[:max(0, int(last_phase) - 1)]
    return _bounds_from_starts([0] + rels, _duration(fight))


def phase_layout(fight: Fight) -> dict:
    """一场战斗的 canonical 阶段布局。

    返回 ``{"bounds": [(start,end)...], "canonical": bool, "entries": [...]}``；
    ``entries`` 为过滤掉 intermission 后的 canonical 阶段（可能为空）。
    """
    transitions = _parse_transitions(fight)
    entries = canonical_phase_entries(fight_phase_entries(fight))
    if entries:
        bounds = _canonical_bounds(fight, entries, transitions)
        if bounds:
            return {"bounds": bounds, "canonical": True, "entries": entries,
                    "transitions": transitions}
    return {
        "bounds": _legacy_bounds(fight, transitions,
                                 _safe_int(getattr(fight, "last_phase", None))),
        "canonical": False,
        "entries": entries,
        "transitions": transitions,
    }


def phase_bounds(fight: Fight) -> list[tuple[int, int]]:
    """返回 [(start_ms, end_ms)]，相对战斗开始；优先用 canonical 阶段。"""
    return phase_layout(fight)["bounds"]


def completed_phase_count(fight: Fight, bounds: list[tuple[int, int]] | None = None) -> int:
    """已完成的最高阶段编号（canonical）。

    - 有阶段元数据：该场实际到达 n 个 canonical 阶段 -> 完成 n-1（击杀再 +1）；
    - 旧数据：transition 次数 / last_phase 推算，并夹在 bounds 范围内。
    """
    layout = phase_layout(fight)
    if bounds is None:
        bounds = layout["bounds"]
    if not bounds:
        return 0
    is_kill = 1 if int(getattr(fight, "is_kill", 0) or 0) else 0
    cap = len(bounds) - 1 + is_kill
    if layout["canonical"]:
        return max(0, cap)
    last_phase = _safe_int(getattr(fight, "last_phase", None))
    if last_phase is not None and last_phase > 0:
        completed = max(0, last_phase - 1) + is_kill
    else:
        completed = len(layout["transitions"]) + is_kill
    return max(0, min(completed, cap))


def round_to_15(seconds: float | int | None) -> int | None:
    if seconds is None:
        return None
    value = float(seconds)
    if value <= 0:
        return 0
    return max(15, int(round(value / 15.0)) * 15)


def format_seconds(seconds: int | float | None) -> str:
    value = max(0, int(seconds or 0))
    return f"{value // 60:02d}:{value % 60:02d}"


def phase_label(phase: int, mode: str, checkpoint_seconds: int = 0) -> str:
    if mode == "complete":
        return f"P{phase} 完成"
    if mode == "median":
        return f"P{phase} 中位 {format_seconds(checkpoint_seconds)}"
    if mode == "fixed":
        return f"P{phase} 固定 {int(checkpoint_seconds)}s"
    return f"P{phase}"


def phase_stats(db: Session, project_id: int, threshold: int = PHASE_THRESHOLD_DEFAULT) -> list[dict]:
    """每个阶段的项目级统计。

    0.1.9 起阶段号是 canonical P1..Pn（过滤 FFLogs intermission），不会再出现
    绝亚历山大 P5–P7 这种由 phaseTransitions+1 产生的假阶段。击杀参与所有阶段
    的 reached / completed（击杀最后一阶段算完成），中位灭团仍只看未击杀场次。
    """
    threshold = max(1, int(threshold or PHASE_THRESHOLD_DEFAULT))
    fights = list(db.scalars(select(Fight).where(
        Fight.project_id == project_id, Fight.is_trash == 0)))
    layouts = {fight.id: phase_layout(fight) for fight in fights}
    max_phase = 1
    label_votes: dict[int, Counter] = {}
    name_votes: dict[int, Counter] = {}
    for fight in fights:
        layout = layouts[fight.id]
        max_phase = max(max_phase, len(layout["bounds"]),
                        len(layout.get("entries") or []))
        for item in phase_display_labels(layout["entries"]):
            index = int(item["phase"])
            label_votes.setdefault(index, Counter())[item["phase_label"]] += 1
            if item["phase_name"]:
                name_votes.setdefault(index, Counter())[item["phase_name"]] += 1

    def _majority(votes: dict[int, Counter], index: int) -> str | None:
        bucket = votes.get(index)
        return bucket.most_common(1)[0][0] if bucket else None

    out = []
    for phase in range(1, max_phase + 1):
        reached = completed = 0
        wipe_seconds: list[float] = []
        for fight in fights:
            bounds = layouts[fight.id]["bounds"]
            if phase > len(bounds):
                continue
            start, _end = bounds[phase - 1]
            has_next = phase < len(bounds)
            is_last = phase == len(bounds)
            is_kill = bool(getattr(fight, "is_kill", 0))
            # 击杀也算到达/完成（最后一阶段的击杀额外算完成）。
            reached += 1
            if has_next or (is_last and is_kill):
                completed += 1
            if is_last and not is_kill:
                wipe_seconds.append(max(0, fight.dur_ms - start) / 1000.0)
        median = round_to_15(statistics.median(wipe_seconds)) if wipe_seconds else None
        canonical_name = _majority(name_votes, phase)
        qualifies = completed >= threshold
        if qualifies:
            chosen_mode, chosen_seconds = "complete", 0
        elif median:
            chosen_mode, chosen_seconds = "median", int(median)
        else:
            chosen_mode, chosen_seconds = None, None
        out.append({
            "phase": phase,
            # 兼容旧字段
            "reached": reached,
            "completed": completed,
            "median_wipe_seconds": median,
            "suggested_mode": "complete" if qualifies else "median",
            # 0.1.4 新增
            "completion_count": completed,
            "threshold": threshold,
            "qualifies": qualifies,
            "chosen_mode": chosen_mode,
            "chosen_seconds": chosen_seconds,
            "chosen_label": phase_label(phase, chosen_mode, chosen_seconds or 0)
            if chosen_mode else None,
            # 0.1.9 canonical 阶段显示名（旧报告没有元数据时回退 P{n}）。
            # `name` 是 `phase_name` 的短别名，兼容“/phases 返回 phase_label/name”的读法。
            "phase_label": _majority(label_votes, phase) or f"P{phase}",
            "phase_name": canonical_name,
            "name": canonical_name,
        })
    return out


def chosen_summary(stats: list[dict], threshold: int = PHASE_THRESHOLD_DEFAULT) -> list[dict]:
    return [
        {
            "phase": int(row["phase"]),
            "mode": row["chosen_mode"],
            "checkpoint_seconds": row["chosen_seconds"] or 0,
            "completion_count": int(row.get("completed") or 0),
            "median_seconds": row.get("median_wipe_seconds"),
            "threshold": threshold,
            "label": row["chosen_label"],
            # 0.1.9 canonical 阶段名（前端 tooltip / 分组标题）
            "phase_label": row.get("phase_label"),
            "phase_name": row.get("phase_name"),
        }
        for row in stats if row.get("chosen_mode")
    ]
