#!/usr/bin/env python3
"""Build the offline FFXIV player-action database used by the DPS page.

The database is intentionally text-only.  It is generated from the Chinese
client data dumps published by ``thewakingsands/ffxiv-datamining-cn`` and is
pinned to one datamining tag per level cap.  Icons are referenced by id/path
but are NOT downloaded by this script; see ``fetch_icons.py``.

Typical usage (from the repository root)::

    python tools/skilldb/import_skills.py
    python tools/skilldb/import_skills.py --levels 80,90,100 --refresh
    python tools/skilldb/import_skills.py --no-download   # use cache only
    python tools/skilldb/import_skills.py --validate-only

Outputs::

    backend/data/skills/manifest.json
    backend/data/skills/70/skills.json
    backend/data/skills/80/skills.json
    backend/data/skills/90/skills.json
    backend/data/skills/100/skills.json

The importer is deliberately standard-library only so it can run with the
backend virtualenv without adding dependencies.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

# ---------------------------------------------------------------------------
# Pinned sources
# ---------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT = ROOT / "backend" / "data" / "skills"
DEFAULT_CACHE = Path(__file__).resolve().parent / "cache" / "raw"
CACHE_COMMITS = Path(__file__).resolve().parent / "cache" / "commits.json"

SOURCE_REPO = "https://github.com/thewakingsands/ffxiv-datamining-cn"
SOURCE_CDN = "https://cdn.jsdelivr.net/gh/thewakingsands/ffxiv-datamining-cn"

# End-of-expansion datamining tags.  End-of-expansion snapshots are the best
# available approximation of the complete action set for a level cap.  The
# repository starts at patch 4.45, therefore 70 cannot go earlier than 4.45.
LEVEL_SOURCES: dict[int, dict[str, str]] = {
    70: {
        "tag": "patch-4.57",
        "game_version": "4.57",
        "expansion": "Stormblood",
        "note": "Last 4.x datamining tag; repository history starts at 4.45.",
    },
    80: {
        "tag": "patch-5.58",
        "game_version": "5.58",
        "expansion": "Shadowbringers",
        "note": "Last 5.x datamining tag.",
    },
    90: {
        "tag": "patch-6.58",
        "game_version": "6.58",
        "expansion": "Endwalker",
        "note": "Last 6.x datamining tag.",
    },
    100: {
        "tag": "patch-7.35",
        "game_version": "7.35",
        "expansion": "Dawntrail",
        "note": "Latest 7.x tag available when this dataset was generated.",
    },
}

# Fallback commit ids resolved from the GitHub API.  They keep a repeatable
# build working when api.github.com is unavailable or rate-limited.
PINNED_COMMITS: dict[str, str] = {
    "patch-4.57": "e925ec798a8c801d8c0c8d4248309362244505dc",
    "patch-5.58": "bfde0dd23cc333e906cce53eed8bb817253a6cd7",
    "patch-6.58": "39663c3dd533a9167f3f446f6bf6a0af6bdfdbd2",
    "patch-7.35": "17e051ecbabdb6e746d7a7ce265d90c0fc4653ec",
}

SOURCE_FILES = ("Action.csv", "ActionTransient.csv", "ClassJob.csv", "ClassJobCategory.csv")

# ActionCategory -> player-facing type.  Only 2/3/4 occur for combat actions.
ACTION_TYPES = {
    1: "自动攻击",
    2: "魔法",
    3: "战技",
    4: "能力",
    9: "极限技",
    10: "系统",
    11: "道具",
}

JOB_ROLE_NAMES = {
    1: "坦克",
    2: "近战",
    3: "远程物理/魔法",
    4: "治疗",
}

# ClassJob{Parent} is 0 for every row in the CN CSV dumps, so the class/job
# relationship is kept explicitly.  A base class action can be used by the
# corresponding job(s); job actions list their base class as family.
BASE_CLASS_JOBS: dict[str, list[str]] = {
    "GLA": ["PLD"],
    "PGL": ["MNK"],
    "MRD": ["WAR"],
    "LNC": ["DRG"],
    "ARC": ["BRD"],
    "CNJ": ["WHM"],
    "THM": ["BLM"],
    "ACN": ["SMN", "SCH"],
    "ROG": ["NIN"],
}
JOB_BASE_CLASS: dict[str, str] = {
    job: base for base, children in BASE_CLASS_JOBS.items() for job in children
}

# The old 4.x exporter writes True into IsPvP for almost every row (including
# PvE and monster actions), so the flag is unusable there.  Level is the
# reliable discriminator: 4.x PvP actions have ClassJobLevel == 0.  For 5.x+
# the flag is reliable and is also checked.
LEGACY_PVP_TAG = "patch-4.57"

# Innermost <If> only: its body must not contain another <If>.  Repeated
# substitution peels nested conditionals from the inside out.
_IF_RE = re.compile(
    r"<If\(([^<>]*)\)>((?:(?!<If\().)*?)(?:<Else/>((?:(?!<If\().)*?))?</If>",
    re.S,
)
_TAG_RE = re.compile(r"<[^<>]*>")
# UI colour tags wrap their payload: <UIForeground>F201F8</UIForeground>.
# Removing only the angle brackets would leave the hex payload in the text.
_UI_BLOCK_RE = re.compile(r"<UI[^>]*>.*?</UI[^>]*>", re.S)
_POTENCY_RE = re.compile(r"威力\s*[：:]\s*([0-9]+)")
_PLAYER_PARAM_RE = re.compile(r"PlayerParameter\((\d+)\)")
_COMPARE_RE = re.compile(
    r"(GreaterThanOrEqualTo|GreaterThan|LessThanOrEqualTo|LessThan|Equal)\(([^)]*)\)"
)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    path.write_text(text + "\n", encoding="utf-8")


def to_int(value: object, default: int = 0) -> int:
    if value is None:
        return default
    text = str(value).strip()
    if not text:
        return default
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return default


def to_bool(value: object) -> bool:
    return str(value or "").strip().lower() in {"true", "1", "yes"}


def clean_text(raw: str, *, level: int = 0, job_id: int = 0) -> str:
    """Remove game rich-text tags and normalise whitespace.

    The CSV descriptions contain ``<UIForeground>`` and nested ``<If(...)>``
    markup.  The conditional blocks usually encode per-level potency values
    (e.g. 200 at level 94, 140 at 84, 100 below).  Evaluating them for the
    target level/job avoids concatenating several numbers into ``200140100``.
    Unknown conditions keep the main branch.
    """

    text = (raw or "").replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u00a0", " ").replace("\u3000", " ")
    # Peel nested <If> blocks from the inside out.
    for _ in range(24):
        changed = False

        def replace(match: re.Match[str]) -> str:
            nonlocal changed
            changed = True
            condition = match.group(1)
            body = match.group(2)
            other = match.group(3) or ""
            result = _eval_condition(condition, level=level, job_id=job_id)
            if result is True:
                return body
            if result is False:
                return other
            # Unknown condition: keep the main branch.
            return body

        updated = _IF_RE.sub(replace, text)
        if not changed or updated == text:
            break
        text = updated
    # Strip paired UI colour/glow tags together with their payload.
    for _ in range(4):
        updated = _UI_BLOCK_RE.sub("", text)
        if updated == text:
            break
        text = updated
    text = _TAG_RE.sub("", text)
    lines: list[str] = []
    for line in text.split("\n"):
        line = re.sub(r"[ \t]+", " ", line).strip()
        if line or (lines and lines[-1]):
            lines.append(line)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines).strip()


def _eval_condition(expression: str, *, level: int = 0, job_id: int = 0) -> bool | None:
    """Evaluate the tiny comparison subset used in ActionTransient text.

    ``PlayerParameter(68)`` is the job id and ``PlayerParameter(72)`` is the
    player level.  Other parameters and malformed expressions return None so
    the caller can keep the main branch.
    """

    match = _COMPARE_RE.fullmatch(expression.strip())
    if not match:
        return None
    op, args_raw = match.group(1), match.group(2)
    args = [part.strip() for part in args_raw.split(",")]
    if len(args) != 2:
        return None
    values: list[int] = []
    for item in args:
        parameter = _PLAYER_PARAM_RE.fullmatch(item)
        if parameter:
            parameter_id = int(parameter.group(1))
            if parameter_id == 68:
                if job_id <= 0:
                    return None
                values.append(job_id)
            elif parameter_id == 72:
                if level <= 0:
                    return None
                values.append(level)
            else:
                return None
            continue
        try:
            values.append(int(item))
        except ValueError:
            return None
    left, right = values
    return {
        "GreaterThanOrEqualTo": left >= right,
        "GreaterThan": left > right,
        "LessThanOrEqualTo": left <= right,
        "LessThan": left < right,
        "Equal": left == right,
    }[op]


def icon_path(icon_id: int) -> str:
    if icon_id <= 0:
        return ""
    folder = (icon_id // 1000) * 1000
    return f"ui/icon/{folder:06d}/{icon_id:06d}.tex"


def format_seconds(value: float) -> str:
    if value <= 0:
        return "即时" if value == 0 else "0秒"
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return f"{text}秒"


def parse_potency(description: str) -> tuple[str, int | None, list[int]]:
    matches = [(match.start(), int(match.group(1))) for match in _POTENCY_RE.finditer(description)]
    if not matches:
        return "", None, []
    lines = [
        line
        for line in description.split("\n")
        if "威力" in line
    ]
    text = "\n".join(lines).strip()
    values = [value for _, value in matches]
    return text, values[0], values


# ---------------------------------------------------------------------------
# CSV access
# ---------------------------------------------------------------------------


@dataclass
class CsvTable:
    path: Path
    labels: list[str]
    types: list[str]
    rows: list[list[str]]
    index: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for position, label in enumerate(self.labels):
            if label and label not in self.index:
                self.index[label] = position

    def value(self, row: list[str], *labels: str, default: str = "") -> str:
        for label in labels:
            position = self.index.get(label)
            if position is not None and position < len(row):
                value = row[position].strip()
                if value:
                    return value
        return default

    def int_value(self, row: list[str], *labels: str, default: int = 0) -> int:
        return to_int(self.value(row, *labels, default=""), default)

    def bool_value(self, row: list[str], *labels: str) -> bool:
        return to_bool(self.value(row, *labels))


def read_csv_table(path: Path) -> CsvTable:
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        try:
            next(reader)  # internal field keys
            labels = next(reader)
            types = next(reader)
        except StopIteration as exc:
            raise ValueError(f"CSV is too short: {path}") from exc
        rows: list[list[str]] = []
        for line_number, row in enumerate(reader, start=4):
            if not row or not any(cell.strip() for cell in row):
                continue
            if len(row) != len(labels):
                raise ValueError(
                    f"{path.name}:{line_number}: expected {len(labels)} columns, got {len(row)}"
                )
            rows.append(row)
    return CsvTable(path=path, labels=labels, types=types, rows=rows)


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------


@dataclass
class Job:
    job_id: int
    name: str
    abbreviation: str
    category: int
    job_index: int
    role: int
    parent: int
    limited: bool
    family: list[str] = field(default_factory=list)


def load_job_categories(table: CsvTable, jobs: dict[int, Job]) -> dict[int, list[str]]:
    """Map ClassJobCategory row ids to the combat job abbreviations they allow.

    A few real job actions (SAM iaijutsu, DNC dance steps, NIN ninjutsu, ...)
    are stored with ``ClassJob=0`` and only reference their job through this
    category sheet.  Ignoring this table loses those actions.
    """

    combat = {job.abbreviation for job in jobs.values()}
    mapping: dict[int, list[str]] = {}
    for row in table.rows:
        category_id = table.int_value(row, "#", default=0)
        if category_id <= 0:
            continue
        allowed = [
            abbreviation
            for abbreviation in combat
            if table.bool_value(row, abbreviation)
        ]
        mapping[category_id] = sorted(allowed)
    return mapping


def load_jobs(table: CsvTable) -> dict[int, Job]:
    jobs: dict[int, Job] = {}
    for row in table.rows:
        job_id = table.int_value(row, "#", default=-1)
        if job_id <= 0:
            continue
        abbreviation = table.value(row, "Abbreviation").strip()
        if not abbreviation:
            continue
        category = table.int_value(row, "ClassJobCategory", default=-1)
        if category not in (30, 31):
            # 30 = combat, 31 = magic; 32/33 are gathering/crafting.
            continue
        jobs[job_id] = Job(
            job_id=job_id,
            name=table.value(row, "Name").strip(),
            abbreviation=abbreviation,
            category=category,
            job_index=table.int_value(row, "JobIndex", default=0),
            role=table.int_value(row, "Role", default=0),
            parent=table.int_value(row, "ClassJob{Parent}", "ClassJobParent", default=0),
            limited=table.bool_value(row, "IsLimitedJob"),
        )

    children: dict[int, list[int]] = {}
    for job in jobs.values():
        if job.parent in jobs and job.parent != job.job_id:
            children.setdefault(job.parent, []).append(job.job_id)
    for job in jobs.values():
        family = [job.abbreviation]
        if job.parent in jobs and job.parent != job.job_id:
            family.append(jobs[job.parent].abbreviation)
        for child in children.get(job.job_id, []):
            family.append(jobs[child].abbreviation)
        family.extend(BASE_CLASS_JOBS.get(job.abbreviation, []))
        base = JOB_BASE_CLASS.get(job.abbreviation)
        if base:
            family.append(base)
        job.family = sorted(set(family))
    return jobs


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------


def include_action(
    table: CsvTable,
    row: list[str],
    jobs: dict[int, Job],
    job_categories: dict[int, list[str]],
    job_hints: dict[int, int],
    level_cap: int,
    tag: str,
) -> tuple[Job | None, bool] | None:
    """Return ``(job, is_role_action)`` for an included player action."""

    name = table.value(row, "Name").strip()
    if not name:
        return None
    learned = table.int_value(row, "ClassJobLevel", default=0)
    if learned <= 0 or learned > level_cap:
        return None
    if tag != LEGACY_PVP_TAG and table.bool_value(row, "IsPvP"):
        return None

    action_id = table.int_value(row, "#", default=0)
    if table.bool_value(row, "IsRoleAction"):
        return None, True

    jobs_by_abbr = {job.abbreviation: job for job in jobs.values()}
    job: Job | None = None
    job_id = table.int_value(row, "ClassJob", default=-1)
    if job_id in jobs:
        job = jobs[job_id]
    else:
        category_id = table.int_value(row, "ClassJobCategory", default=0)
        allowed = job_categories.get(category_id, [])
        if len(allowed) == 1:
            job = jobs_by_abbr.get(allowed[0])
        elif action_id in job_hints:
            job = jobs.get(job_hints[action_id])

    # 5.x+ marks most player actions with IsPlayerAction.  A handful of real
    # job actions (SAM iaijutsu follow-ups, DNC steps, NIN ninjutsu, ...) are
    # marked false but are still uniquely tied to one combat job above; keep
    # those rather than silently dropping them.
    if job is not None:
        return job, False
    if tag != LEGACY_PVP_TAG and not table.bool_value(row, "IsPlayerAction"):
        return None
    return None


def build_skill(
    table: CsvTable,
    row: list[str],
    *,
    level_cap: int,
    tag: str,
    game_version: str,
    expansion: str,
    jobs: dict[int, Job],
    job_categories: dict[int, list[str]],
    job_hints: dict[int, int],
    descriptions: dict[int, str],
    range_hints: dict[int, int],
) -> dict | None:
    classified = include_action(table, row, jobs, job_categories, job_hints, level_cap, tag)
    if classified is None:
        return None
    job, is_role = classified
    action_id = table.int_value(row, "#", default=0)
    if action_id <= 0:
        return None

    name = table.value(row, "Name").strip()
    learned = table.int_value(row, "ClassJobLevel", default=0)
    category = table.int_value(row, "ActionCategory", default=0)
    action_type = ACTION_TYPES.get(category, "其他")

    description = clean_text(
        descriptions.get(action_id, ""),
        level=level_cap,
        job_id=job.job_id if job else 0,
    )
    potency_text, potency_value, potency_values = parse_potency(description)

    icon_id = table.int_value(row, "Icon", default=0)
    range_raw = table.int_value(row, "Range", default=-1)
    radius = max(0, table.int_value(row, "EffectRange", default=0))
    x_axis = max(0, table.int_value(row, "XAxisModifier", default=0))
    # CSV stores centiseconds: 25 -> 2.50 s, 18 -> 1.80 s.
    cast_time = table.int_value(row, "Cast<100ms>", "Cast100ms", default=0) / 10.0
    recast_time = table.int_value(row, "Recast<100ms>", "Recast100ms", default=0) / 10.0

    # 4.x/5.x use Range=-1 for melee defaults and some self-targeted actions.
    # Prefer the current (100) value for the same action id, then fall back to
    # a type-based default.  range_raw is preserved for auditability.
    range_value = range_raw
    if range_value < 0:
        hint = range_hints.get(action_id)
        if hint is not None and hint >= 0:
            range_value = hint
        elif action_type == "魔法":
            range_value = 25
        elif action_type == "战技":
            range_value = 3
        else:
            range_value = 0

    if radius <= 0:
        radius_text = "0米"
    elif x_axis > 0:
        radius_text = f"{radius}米×{x_axis}米"
    else:
        radius_text = f"{radius}米"

    class_job = "ROLE" if is_role else (job.abbreviation if job else "ROLE")
    class_job_name = "职能技能" if is_role else (job.name if job else "职能技能")
    job_role = 0 if is_role else (job.role if job else 0)
    job_family = ["ROLE"] if is_role else (job.family if job else ["ROLE"])
    is_base_class = bool(job and job.job_index == 0)
    is_limited = bool(job and job.limited)

    skill = {
        "action_id": action_id,
        "level_cap": level_cap,
        "name": name,
        "description": description,
        "icon_id": icon_id,
        "icon_path": icon_path(icon_id),
        "icon_file": f"icons/{icon_id}.png" if icon_id > 0 else "",
        "class_job": class_job,
        "class_job_id": 0 if is_role else (job.job_id if job else 0),
        "class_job_name": class_job_name,
        "job_family": job_family,
        "job_role": job_role,
        "is_base_class": is_base_class,
        "is_limited_job": is_limited,
        "learned_level": learned,
        "action_type": action_type,
        "action_category": category,
        "range": range_value,
        "range_raw": range_raw,
        "range_text": f"{range_value}米",
        "radius": radius,
        "radius_text": radius_text,
        "cast_time": round(cast_time, 2),
        "cast_text": format_seconds(cast_time),
        "recast_time": round(recast_time, 2),
        "recast_text": format_seconds(recast_time),
        "potency_text": potency_text,
        "potency_value": potency_value,
        "potency_values": potency_values,
        "is_pvp": False,
        "is_role_action": is_role,
        # Testcase/dps-skills.js aliases, kept so existing front-end snippets
        # can be migrated without a second lookup table.
        "type": action_type,
        "desc": description,
    }
    return skill


def build_level(
    level_cap: int,
    source: dict[str, str],
    tables: dict[str, CsvTable],
    *,
    dataset_version: str,
    range_hints: dict[int, int] | None = None,
    job_hints: dict[int, int] | None = None,
) -> tuple[dict, dict]:
    action_table = tables["Action.csv"]
    transient_table = tables["ActionTransient.csv"]
    jobs = load_jobs(tables["ClassJob.csv"])
    job_categories = load_job_categories(tables["ClassJobCategory.csv"], jobs)
    tag = source["tag"]

    descriptions: dict[int, str] = {}
    for row in transient_table.rows:
        action_id = transient_table.int_value(row, "#", default=0)
        if action_id:
            descriptions[action_id] = transient_table.value(row, "Description")

    hints = range_hints or {}
    action_job_hints = job_hints or {}
    by_id: dict[int, dict] = {}
    duplicate_count = 0
    for row in action_table.rows:
        skill = build_skill(
            action_table,
            row,
            level_cap=level_cap,
            tag=tag,
            game_version=source["game_version"],
            expansion=source["expansion"],
            jobs=jobs,
            job_categories=job_categories,
            job_hints=action_job_hints,
            descriptions=descriptions,
            range_hints=hints,
        )
        if skill is None:
            continue
        action_id = skill["action_id"]
        if action_id in by_id:
            duplicate_count += 1
            continue
        by_id[action_id] = skill

    def sort_key(skill: dict) -> tuple:
        if skill["is_role_action"]:
            return (3, 0, 0, skill["learned_level"], skill["action_id"])
        job = jobs.get(skill["class_job_id"])
        if job is None:
            return (2, 0, 0, skill["learned_level"], skill["action_id"])
        return (
            0 if job.job_index > 0 else 1,
            job.job_index,
            job.job_id,
            skill["learned_level"],
            skill["action_id"],
        )

    skills = sorted(by_id.values(), key=sort_key)
    job_abbreviations = sorted({skill["class_job"] for skill in skills if skill["class_job"] != "ROLE"})
    classes = sorted({skill["class_job"] for skill in skills if skill["is_base_class"]})
    job_only = sorted({skill["class_job"] for skill in skills if skill["class_job"] != "ROLE" and not skill["is_base_class"]})
    role_actions = sum(1 for skill in skills if skill["is_role_action"])
    with_potency = sum(1 for skill in skills if skill["potency_value"] is not None)
    with_description = sum(1 for skill in skills if skill["description"])
    by_job: dict[str, int] = {}
    for skill in skills:
        by_job[skill["class_job"]] = by_job.get(skill["class_job"], 0) + 1
    by_type: dict[str, int] = {}
    for skill in skills:
        by_type[skill["action_type"]] = by_type.get(skill["action_type"], 0) + 1

    payload = {
        "schema_version": 1,
        "dataset_version": dataset_version,
        "game_version": source["game_version"],
        "expansion": source["expansion"],
        "level_cap": level_cap,
        "count": len(skills),
        "source": {
            "repository": SOURCE_REPO,
            "tag": tag,
            "commit": source.get("commit"),
            "files": list(SOURCE_FILES),
            "note": source.get("note", ""),
        },
        "counts": {
            "actions": len(skills),
            "jobs": len(job_abbreviations),
            "job_only": len(job_only),
            "base_classes": len(classes),
            "role_actions": role_actions,
            "with_potency": with_potency,
            "with_description": with_description,
            "duplicate_action_ids_skipped": duplicate_count,
            "by_job": dict(sorted(by_job.items())),
            "by_type": dict(sorted(by_type.items())),
        },
        "skills": skills,
    }
    return payload, jobs


def build_dataset(
    levels: Iterable[int],
    *,
    out_dir: Path,
    cache_dir: Path,
    download: bool,
    refresh: bool,
    lookup_commits: bool,
    dataset_version: str,
) -> dict:
    selected = sorted(set(levels))
    for level in selected:
        if level not in LEVEL_SOURCES:
            raise SystemExit(f"unsupported level: {level} (expected one of {sorted(LEVEL_SOURCES)})")

    commit_cache = load_commit_cache()
    sources: dict[int, dict[str, str]] = {}
    for level in selected:
        source = dict(LEVEL_SOURCES[level])
        tag = source["tag"]
        commit, origin = resolve_commit(tag, lookup=lookup_commits, cache=commit_cache)
        source["commit"] = commit or ""
        source["commit_source"] = origin
        sources[level] = source
    save_commit_cache(commit_cache)

    # Ensure all source files exist before building anything, so a failed
    # download never leaves a half-updated dataset.
    for level in selected:
        source = sources[level]
        for filename in SOURCE_FILES:
            ensure_source_file(
                source["tag"],
                filename,
                cache_dir=cache_dir,
                download=download,
                refresh=refresh,
            )

    # The current 100 action ids are the best hint for Range=-1 in older files.
    all_tables: dict[int, dict[str, CsvTable]] = {}
    for level in selected:
        tag = sources[level]["tag"]
        all_tables[level] = {
            filename: read_csv_table(cache_dir / f"{tag}_{filename}")
            for filename in SOURCE_FILES
        }

    range_hints: dict[int, int] = {}
    if 100 in selected:
        action_table = all_tables[100]["Action.csv"]
        for row in action_table.rows:
            action_id = action_table.int_value(row, "#", default=0)
            raw = action_table.int_value(row, "Range", default=-1)
            if action_id and raw >= 0:
                range_hints[action_id] = raw

    # Learn action -> job for rows whose ClassJob is 0 from the highest level
    # available.  This rescues a few old-schema actions (e.g. 4.57 SAM
    # 7487-7489) that lost their ClassJob link in the historical CSV.
    job_hints: dict[int, int] = {}
    for level in sorted(selected, reverse=True):
        action_table = all_tables[level]["Action.csv"]
        jobs = load_jobs(all_tables[level]["ClassJob.csv"])
        job_categories = load_job_categories(all_tables[level]["ClassJobCategory.csv"], jobs)
        jobs_by_abbr = {job.abbreviation: job for job in jobs.values()}
        for row in action_table.rows:
            action_id = action_table.int_value(row, "#", default=0)
            if not action_id or action_id in job_hints:
                continue
            job_id = action_table.int_value(row, "ClassJob", default=-1)
            if job_id in jobs:
                job_hints[action_id] = job_id
                continue
            category_id = action_table.int_value(row, "ClassJobCategory", default=0)
            allowed = job_categories.get(category_id, [])
            if len(allowed) == 1 and allowed[0] in jobs_by_abbr:
                job_hints[action_id] = jobs_by_abbr[allowed[0]].job_id

    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_levels: dict[str, dict] = {}
    for level in selected:
        payload, jobs = build_level(
            level,
            sources[level],
            all_tables[level],
            dataset_version=dataset_version,
            range_hints=range_hints,
            job_hints=job_hints,
        )
        output_path = out_dir / str(level) / "skills.json"
        write_json(output_path, payload)
        counts = payload["counts"]
        manifest_levels[str(level)] = {
            "level_cap": level,
            "game_version": sources[level]["game_version"],
            "expansion": sources[level]["expansion"],
            "source_tag": sources[level]["tag"],
            "source_commit": sources[level]["commit"],
            "source_commit_source": sources[level]["commit_source"],
            "source_repository": SOURCE_REPO,
            "source_url": f"{SOURCE_REPO}/tree/{sources[level]['tag']}",
            "source_note": sources[level]["note"],
            "count": payload["count"],
            "file": f"{level}/skills.json",
            "sha256": sha256_file(output_path),
            "bytes": output_path.stat().st_size,
            "counts": counts,
            "jobs": payload["counts"]["by_job"],
        }
        print(
            f"Lv{level}: {payload['count']} actions, "
            f"{counts['jobs']} jobs/classes, {counts['role_actions']} role actions "
            f"({sources[level]['tag']} @ {sources[level]['commit'][:8] or 'unknown'})"
        )

    source_files_meta: dict[str, dict] = {}
    for level in selected:
        tag = sources[level]["tag"]
        source_files_meta[str(level)] = {}
        for filename in SOURCE_FILES:
            path = cache_dir / f"{tag}_{filename}"
            source_files_meta[str(level)][filename] = {
                "url": f"{SOURCE_CDN}@{tag}/{filename}",
                "sha256": sha256_file(path),
                "bytes": path.stat().st_size,
            }

    manifest = {
        "schema_version": 1,
        "dataset_version": dataset_version,
        "game_version": sources[max(selected)]["game_version"],
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "level_caps": selected,
        "source_repository": SOURCE_REPO,
        "source_note": (
            "Text data from the Chinese client datamining CSVs. "
            "PvP, NPC/enemy, crafting/gathering and general (non-job) actions are excluded. "
            "Icons are referenced but not bundled."
        ),
        "levels": manifest_levels,
        "source_files": source_files_meta,
        "icons": {
            "downloaded": False,
            "directory": "icons",
            "naming": "{icon_id}.png",
            "note": "Run tools/skilldb/fetch_icons.py to cache icons; the main import never downloads them.",
        },
    }
    manifest_path = out_dir / "manifest.json"
    write_json(manifest_path, manifest)
    print(f"manifest: {manifest_path} ({manifest_path.stat().st_size} bytes)")
    return manifest


# ---------------------------------------------------------------------------
# Source download / commit resolution
# ---------------------------------------------------------------------------


def load_commit_cache() -> dict[str, str]:
    if CACHE_COMMITS.exists():
        try:
            data = json.loads(CACHE_COMMITS.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {str(key): str(value) for key, value in data.items()}
        except Exception:
            pass
    return {}


def save_commit_cache(cache: dict[str, str]) -> None:
    CACHE_COMMITS.parent.mkdir(parents=True, exist_ok=True)
    CACHE_COMMITS.write_text(
        json.dumps(cache, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def resolve_commit(tag: str, *, lookup: bool, cache: dict[str, str]) -> tuple[str | None, str]:
    if tag in cache:
        return cache[tag], ("pinned" if tag in PINNED_COMMITS else "cache")
    if tag in PINNED_COMMITS:
        cache[tag] = PINNED_COMMITS[tag]
        return PINNED_COMMITS[tag], "pinned"
    if not lookup:
        return None, "unavailable"
    url = f"https://api.github.com/repos/thewakingsands/ffxiv-datamining-cn/git/ref/tags/{tag}"
    try:
        payload = _read_json_url(url, timeout=20)
        obj = payload.get("object") or {}
        if obj.get("type") == "tag" and obj.get("sha"):
            tag_payload = _read_json_url(
                f"https://api.github.com/repos/thewakingsands/ffxiv-datamining-cn/git/tags/{obj['sha']}",
                timeout=20,
            )
            commit = (tag_payload.get("object") or {}).get("sha")
        else:
            commit = obj.get("sha")
        if commit:
            cache[tag] = commit
            return commit, "github-api"
    except Exception as exc:  # noqa: BLE001 - offline builds are expected
        print(f"warning: cannot resolve {tag} commit: {exc}", file=sys.stderr)
    return None, "unavailable"


def _read_json_url(url: str, timeout: int = 30) -> dict:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "FFXIVStaticParse-skilldb/1.0",
            "Accept": "application/vnd.github+json, application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _looks_complete(path: Path) -> bool:
    if not path.exists() or path.stat().st_size <= 1024:
        return False
    with path.open("rb") as handle:
        handle.seek(-1, 2)
        return handle.read(1) == b"\n"


def ensure_source_file(
    tag: str,
    filename: str,
    *,
    cache_dir: Path,
    download: bool,
    refresh: bool,
) -> Path:
    path = cache_dir / f"{tag}_{filename}"
    if refresh and path.exists():
        path.unlink()
    if _looks_complete(path):
        return path
    if path.exists() and not download:
        raise SystemExit(
            f"incomplete cached source {path}; rerun with --refresh or without --no-download"
        )
    if not download:
        raise SystemExit(
            f"missing cached source {path}; run without --no-download or pass --cache-dir"
        )
    if path.exists():
        path.unlink()
    cache_dir.mkdir(parents=True, exist_ok=True)
    download_file(tag, filename, path)
    if not _looks_complete(path):
        raise SystemExit(f"downloaded source does not end with a newline: {path}")
    return path


def download_file(tag: str, filename: str, destination: Path) -> None:
    """Download a CSV in 1 MiB ranges with retries.

    jsDelivr sometimes stalls on 10 MiB+ files; ranged requests are much more
    reliable and also make interrupted builds resumable.  A host that ignores
    ``Range`` answers 200 with the complete body; in that case the body is
    written as a whole instead of appending a 1 MiB prefix.
    """

    hosts = (
        "https://fastly.jsdelivr.net/gh",
        "https://gcore.jsdelivr.net/gh",
        "https://cdn.jsdelivr.net/gh",
    )
    chunk_size = 1024 * 1024
    position = destination.stat().st_size if destination.exists() else 0
    print(f"downloading {tag}/{filename} from {position} bytes...")
    host_index = 0
    for attempt in range(1, 61):
        host = hosts[min(host_index, len(hosts) - 1)]
        url = f"{host}/thewakingsands/ffxiv-datamining-cn@{tag}/{filename}"
        headers = {
            "User-Agent": "FFXIVStaticParse-skilldb/1.0",
            "Accept-Encoding": "identity",
            "Range": f"bytes={position}-{position + chunk_size - 1}",
        }
        try:
            request = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(request, timeout=120) as response:
                status = getattr(response, "status", 200)
                if status == 200:
                    # Range was ignored; take the full response and finish.
                    data = response.read()
                    destination.write_bytes(data)
                    print(f"downloaded {destination} ({len(data)} bytes)")
                    return
                data = response.read(chunk_size + 1)
            if not data:
                break
            mode = "ab" if position else "wb"
            with destination.open(mode) as handle:
                handle.write(data)
            position += len(data)
            print(f"  {filename}: {position} bytes")
            if len(data) < chunk_size:
                print(f"downloaded {destination} ({position} bytes)")
                return
        except urllib.error.HTTPError as exc:
            if exc.code == 416 and position > 0:
                # Requested range starts at EOF: the file is already complete.
                break
            host_index = min(host_index + 1, len(hosts) - 1)
            if attempt == 60:
                raise SystemExit(f"failed to download {tag}/{filename}: {exc}") from exc
            time.sleep(min(5.0, 1.0 + attempt * 0.25))
        except Exception as exc:  # noqa: BLE001
            if attempt == 60:
                raise SystemExit(f"failed to download {tag}/{filename}: {exc}") from exc
            time.sleep(min(5.0, 1.0 + attempt * 0.25))
    if position <= 1024:
        raise SystemExit(f"downloaded file is too small: {destination}")
    print(f"downloaded {destination} ({position} bytes)")


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def validate_dataset(out_dir: Path, expected_levels: Iterable[int] | None = None) -> dict:
    levels = sorted(expected_levels or LEVEL_SOURCES)
    manifest_path = out_dir / "manifest.json"
    if not manifest_path.exists():
        raise SystemExit(f"missing manifest: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    errors: list[str] = []
    if manifest.get("schema_version") != 1:
        errors.append("manifest.schema_version must be 1")
    if sorted(manifest.get("level_caps") or []) != levels:
        errors.append(f"manifest.level_caps must be {levels}")
    if sorted((manifest.get("levels") or {}).keys()) != sorted(str(level) for level in levels):
        errors.append("manifest.levels does not match level_caps")

    required = (
        "action_id",
        "level_cap",
        "name",
        "description",
        "icon_id",
        "icon_path",
        "class_job",
        "learned_level",
        "action_type",
        "range",
        "radius",
        "cast_time",
        "recast_time",
        "potency_text",
        "potency_value",
    )
    summary: dict[str, dict] = {}
    for level in levels:
        level_key = str(level)
        file_path = out_dir / level_key / "skills.json"
        if not file_path.exists():
            errors.append(f"missing {file_path}")
            continue
        payload = json.loads(file_path.read_text(encoding="utf-8"))
        if payload.get("schema_version") != 1:
            errors.append(f"{level_key}: schema_version must be 1")
        if payload.get("level_cap") != level:
            errors.append(f"{level_key}: level_cap mismatch")
        if payload.get("count") != len(payload.get("skills") or []):
            errors.append(f"{level_key}: count does not match skills length")
        meta = (manifest.get("levels") or {}).get(level_key) or {}
        if meta.get("count") != payload.get("count"):
            errors.append(f"{level_key}: manifest count mismatch")
        if meta.get("sha256") and meta["sha256"] != sha256_file(file_path):
            errors.append(f"{level_key}: sha256 mismatch")
        if meta.get("bytes") and meta["bytes"] != file_path.stat().st_size:
            errors.append(f"{level_key}: bytes mismatch")

        ids: set[int] = set()
        job_ids: set[str] = set()
        role_actions = 0
        with_potency = 0
        with_description = 0
        for index, skill in enumerate(payload.get("skills") or []):
            where = f"{level_key}[{index}]"
            for key in required:
                if key not in skill:
                    errors.append(f"{where}: missing {key}")
            action_id = skill.get("action_id")
            if not isinstance(action_id, int) or action_id <= 0:
                errors.append(f"{where}: invalid action_id")
                continue
            if action_id in ids:
                errors.append(f"{where}: duplicate action_id {action_id}")
            ids.add(action_id)
            if skill.get("level_cap") != level:
                errors.append(f"{where}: level_cap mismatch")
            learned = skill.get("learned_level")
            if not isinstance(learned, int) or not (0 < learned <= level):
                errors.append(f"{where}: learned_level out of range")
            if not str(skill.get("name") or "").strip():
                errors.append(f"{where}: empty name")
            if not str(skill.get("class_job") or "").strip():
                errors.append(f"{where}: empty class_job")
            if skill.get("is_pvp"):
                errors.append(f"{where}: PvP action was not excluded")
            if skill.get("is_role_action"):
                role_actions += 1
                if skill.get("class_job") != "ROLE":
                    errors.append(f"{where}: role action class_job must be ROLE")
            else:
                job_ids.add(str(skill.get("class_job")))
                if skill.get("class_job") == "ROLE":
                    errors.append(f"{where}: non-role action has ROLE")
            potency = skill.get("potency_value")
            if potency is not None and not isinstance(potency, int):
                errors.append(f"{where}: potency_value must be int or null")
            if potency is not None:
                with_potency += 1
            if skill.get("description"):
                with_description += 1
            icon_id = skill.get("icon_id")
            if icon_id and skill.get("icon_path") != icon_path(int(icon_id)):
                errors.append(f"{where}: icon_path mismatch")
        summary[level_key] = {
            "actions": len(ids),
            "jobs": len(job_ids),
            "role_actions": role_actions,
            "with_potency": with_potency,
            "with_description": with_description,
        }
    if errors:
        print("VALIDATION FAILED", file=sys.stderr)
        for error in errors[:50]:
            print(f"  - {error}", file=sys.stderr)
        if len(errors) > 50:
            print(f"  ... {len(errors) - 50} more", file=sys.stderr)
        raise SystemExit(1)
    print("validation OK")
    for level, info in summary.items():
        print(
            f"  Lv{level}: {info['actions']} actions, {info['jobs']} jobs/classes, "
            f"{info['role_actions']} role, {info['with_potency']} with potency, "
            f"{info['with_description']} with description"
        )
    return {"manifest": manifest, "summary": summary}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_levels(raw: str) -> list[int]:
    if not raw:
        return sorted(LEVEL_SOURCES)
    levels = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            levels.append(int(part))
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"invalid level: {part}") from exc
    unknown = sorted(set(levels) - set(LEVEL_SOURCES))
    if unknown:
        raise argparse.ArgumentTypeError(f"unsupported levels: {unknown}")
    return sorted(set(levels))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--levels", default="70,80,90,100", help="comma-separated level caps")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--dataset-version", default=None, help="default: UTC date YYYY.MM.DD")
    parser.add_argument("--no-download", action="store_true", help="require all CSVs to be cached")
    parser.add_argument("--refresh", action="store_true", help="re-download cached CSVs")
    parser.add_argument("--no-commit-lookup", action="store_true", help="use pinned commit ids only")
    parser.add_argument("--validate-only", action="store_true", help="validate existing output and exit")
    args = parser.parse_args(argv)

    levels = parse_levels(args.levels)
    if args.validate_only:
        validate_dataset(args.out_dir, levels)
        return 0

    dataset_version = args.dataset_version or datetime.now(timezone.utc).strftime("%Y.%m.%d")
    build_dataset(
        levels,
        out_dir=args.out_dir,
        cache_dir=args.cache_dir,
        download=not args.no_download,
        refresh=args.refresh,
        lookup_commits=not args.no_commit_lookup,
        dataset_version=dataset_version,
    )
    validate_dataset(args.out_dir, levels)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
