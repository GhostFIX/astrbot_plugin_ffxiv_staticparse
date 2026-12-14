"""0.2.0 职业图标：把职业（或旧的多职业集合）折成一个本地图标文件。

图标全部离线放在 ``static/icons/jobs/``（22 个职业 + 3 个职责 + 3 个双色 + 三色），
来源与授权见 ``backend/static/icons/jobs/NOTICE.md``。

0.2.0-beta4-B2-B 起名册 / 出勤 / 参战 / 卡片都以**身份**为单位，一条身份只有
一个职业：这些调用点必须用 :func:`icon_for_identity`，直接取该职业图标；
只有职业未知 / 非法时才回退 ``三色``。旧的多职业集合回落规则（职责 / 双色 /
三色）仅保留在 :func:`icon_for_jobs` 供旧数据 / 兼容接口使用。
"""

from __future__ import annotations

from collections.abc import Iterable

from .jobs import canonical_job, job_entry, job_role, job_short

ICON_DIR = "icons/jobs"
MULTI_ICON = "三色.png"

ROLE_ICON: dict[str, str] = {
    "tank": "蓝职.png",
    "healer": "绿职.png",
    "dps": "红职.png",
}

ROLE_ICON_LABEL: dict[str, str] = {"tank": "蓝职", "healer": "绿职", "dps": "红职"}

# 键按 坦克(蓝) → 治疗(绿) → 输出(红) 排序，与文件名「左色_右色」一致。
_DUAL_ORDER: tuple[str, ...] = ("tank", "healer", "dps")
_DUAL_NAMES: dict[tuple[str, str], str] = {
    ("tank", "healer"): "双色_蓝绿.png",
    ("tank", "dps"): "双色_蓝红.png",
    ("healer", "dps"): "双色_绿红.png",
}


def _dual_icon(roles: Iterable[str]) -> str:
    ordered = tuple(role for role in _DUAL_ORDER if role in set(roles))
    return _DUAL_NAMES.get((ordered[0], ordered[1]), MULTI_ICON)


def icon_for_jobs(jobs: Iterable[str | None] | str | None) -> dict:
    """返回 ``{file, kind, label, jobs}``；``file`` 可直接拼 ``/static/icons/jobs/``。

    kind ∈ job / role / dual / multi，前端可据此决定要不要加底色。
    """
    raw = [jobs] if isinstance(jobs, str) else list(jobs or [])
    resolved: list[tuple[str, str]] = []
    seen: set[str] = set()
    unknown = 0
    for item in raw:
        if item is None or not str(item).strip():
            continue
        entry = job_entry(item)
        if entry is None:
            unknown += 1
            continue
        canonical = canonical_job(item)
        if canonical in seen:
            continue
        seen.add(canonical)
        resolved.append((canonical, entry[3]))

    if unknown or not resolved or len(resolved) >= 4:
        return {"file": MULTI_ICON, "kind": "multi", "label": "三色",
                "jobs": [job for job, _ in resolved]}

    if len(resolved) == 1:
        job, role = resolved[0]
        return {"file": f"{job_short(job)}.png", "kind": "job",
                "label": job_short(job) or job, "jobs": [job]}

    roles = {role for _, role in resolved}
    names = [job for job, _ in resolved]
    if len(roles) == 1:
        role = next(iter(roles))
        return {"file": ROLE_ICON.get(role, MULTI_ICON), "kind": "role",
                "label": ROLE_ICON_LABEL.get(role, "多修"), "jobs": names}
    if len(roles) == 2:
        return {"file": _dual_icon(roles), "kind": "dual",
                "label": "双色", "jobs": names}
    return {"file": MULTI_ICON, "kind": "multi", "label": "三色", "jobs": names}


def icon_for_identity(job: str | None) -> dict:
    """0.2.0-beta4-B2-B：一条名册身份只有一个职业，直接用它自己的职业图标。

    只有**职业未知 / 非法**时才回退 ``三色``；不再因「历史职业集合」而使用
    双色 / 蓝绿红职责图标。
    """
    entry = job_entry(job)
    if entry is None:
        return {"file": MULTI_ICON, "kind": "multi", "label": "三色", "jobs": []}
    canonical = entry[0]
    short = entry[4]
    return {"file": f"{short}.png", "kind": "job", "label": short or canonical,
            "jobs": [canonical]}
