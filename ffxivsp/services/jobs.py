"""职业 -> 职责、显示名、短名与图标。

FFLogs 返回英文职业名（如 ``DarkKnight`` / ``WhiteMage``），旧数据里也可能有
``PLD`` 这类缩写或国服译名。这里统一归一化到英文全名，并提供：

* ``label`` 中文全名（骑士 / 暗黑骑士 …）
* ``abbr``  单字缩写（骑 / 暗 …，报告表头等窄列用）
* ``short`` 两字短名（骑士 / 黑骑 / 白魔 …），0.2.0 起也是图标文件名
* ``role``  tank / healer / dps
"""

from __future__ import annotations

import re

# key（去分隔符小写） -> (英文全名, 中文全名, 中文单字缩写, 职责, 中文短名)
JOB_TABLE: dict[str, tuple[str, str, str, str, str]] = {
    "paladin": ("Paladin", "骑士", "骑", "tank", "骑士"),
    "warrior": ("Warrior", "战士", "战", "tank", "战士"),
    "darkknight": ("Dark Knight", "暗黑骑士", "暗", "tank", "黑骑"),
    "gunbreaker": ("Gunbreaker", "绝枪战士", "枪", "tank", "绝枪"),
    "whitemage": ("White Mage", "白魔法师", "白", "healer", "白魔"),
    "scholar": ("Scholar", "学者", "学", "healer", "学者"),
    "astrologian": ("Astrologian", "占星术士", "占", "healer", "占星"),
    "sage": ("Sage", "贤者", "贤", "healer", "贤者"),
    "monk": ("Monk", "武僧", "僧", "dps", "武僧"),
    "dragoon": ("Dragoon", "龙骑士", "龙", "dps", "龙骑"),
    "ninja": ("Ninja", "忍者", "忍", "dps", "忍者"),
    "samurai": ("Samurai", "武士", "侍", "dps", "武士"),
    "reaper": ("Reaper", "钐镰客", "镰", "dps", "镰刀"),
    "viper": ("Viper", "蝰蛇剑士", "蛇", "dps", "蝰蛇"),
    "bard": ("Bard", "吟游诗人", "诗", "dps", "诗人"),
    "machinist": ("Machinist", "机工士", "机", "dps", "机工"),
    "dancer": ("Dancer", "舞者", "舞", "dps", "舞者"),
    "blackmage": ("Black Mage", "黑魔法师", "黑", "dps", "黑魔"),
    "summoner": ("Summoner", "召唤师", "召", "dps", "召唤"),
    "redmage": ("Red Mage", "赤魔法师", "赤", "dps", "赤魔"),
    "pictomancer": ("Pictomancer", "绘灵法师", "绘", "dps", "画家"),
    "bluemage": ("Blue Mage", "青魔法师", "青", "dps", "青魔"),
}

JOB_ALIASES: dict[str, str] = {
    "pld": "paladin", "war": "warrior", "drk": "darkknight", "gnb": "gunbreaker",
    "whm": "whitemage", "sch": "scholar", "ast": "astrologian", "sge": "sage",
    "mnk": "monk", "drg": "dragoon", "nin": "ninja", "sam": "samurai",
    "rpr": "reaper", "vpr": "viper", "brd": "bard", "mch": "machinist",
    "dnc": "dancer", "blm": "blackmage", "smn": "summoner", "rdm": "redmage",
    "pct": "pictomancer", "blu": "bluemage",
    # 国服译名
    "骑士": "paladin", "战士": "warrior", "暗黑骑士": "darkknight", "绝枪战士": "gunbreaker",
    "白魔法师": "whitemage", "学者": "scholar", "占星术士": "astrologian", "贤者": "sage",
    "武僧": "monk", "龙骑士": "dragoon", "忍者": "ninja", "武士": "samurai",
    "钐镰客": "reaper", "蝰蛇剑士": "viper", "吟游诗人": "bard", "机工士": "machinist",
    "舞者": "dancer", "黑魔法师": "blackmage", "召唤师": "summoner", "赤魔法师": "redmage",
    "绘灵法师": "pictomancer", "青魔法师": "bluemage",
    # 0.2.0 两字短名也接受（前端筛选 / 旧链接可能传过来）
    "黑骑": "darkknight", "绝枪": "gunbreaker", "白魔": "whitemage", "占星": "astrologian",
    "龙骑": "dragoon", "镰刀": "reaper", "蝰蛇": "viper", "诗人": "bard", "机工": "machinist",
    "黑魔": "blackmage", "召唤": "summoner", "赤魔": "redmage", "画家": "pictomancer",
    "青魔": "bluemage",
}

JOB_ORDER: dict[str, int] = {key: index for index, key in enumerate(JOB_TABLE)}

TANKS = {"paladin", "warrior", "darkknight", "gunbreaker", "骑士", "战士", "暗黑骑士", "绝枪战士"}
HEALERS = {"whitemage", "scholar", "astrologian", "sage", "白魔法师", "学者", "占星术士", "贤者"}
DPS = {
    "monk", "dragoon", "ninja", "samurai", "reaper", "viper",
    "bard", "machinist", "dancer",
    "blackmage", "summoner", "redmage", "pictomancer", "bluemage",
    "武僧", "龙骑士", "忍者", "武士", "钐镰客", "蝰蛇剑士",
    "吟游诗人", "机工士", "舞者",
    "黑魔法师", "召唤师", "赤魔法师", "绘灵法师", "青魔法师",
}


def job_key(job: str | None) -> str:
    """把职业名压成 JOB_TABLE / JOB_ALIASES 使用的 key。"""
    if not job:
        return ""
    text = str(job).strip().lower()
    compact = re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", text)
    return JOB_ALIASES.get(compact, compact)


def job_entry(job: str | None) -> tuple[str, str, str, str, str] | None:
    return JOB_TABLE.get(job_key(job))


def canonical_job(job: str | None) -> str | None:
    """返回统一的英文全名；未知职业原样返回（去首尾空白）。"""
    entry = job_entry(job)
    if entry:
        return entry[0]
    text = (job or "").strip()
    return text or None


def job_display(job: str | None) -> dict:
    """返回 {job, label, abbr, short, role}；未知职业用原文兜底。"""
    entry = job_entry(job)
    if entry:
        name, label, abbr, role, short = entry
        return {"job": name, "label": label, "abbr": abbr, "short": short, "role": role}
    text = (job or "").strip()
    return {
        "job": text or None, "label": text or "未知",
        "abbr": (text[:1] or "?"), "short": text or "未知", "role": None,
    }


def job_short(job: str | None) -> str | None:
    entry = job_entry(job)
    return entry[4] if entry else ((job or "").strip() or None)


def job_role(job: str | None) -> str | None:
    entry = job_entry(job)
    if entry:
        return entry[3]
    if not job:
        return None
    key = job.replace(" ", "").lower()
    if key in TANKS:
        return "tank"
    if key in HEALERS:
        return "healer"
    if key in DPS:
        return "dps"
    return None


def job_sort_key(job: str | None) -> tuple[int, str]:
    canonical = canonical_job(job) or ""
    return JOB_ORDER.get(job_key(canonical), 999), canonical
