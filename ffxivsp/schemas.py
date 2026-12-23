"""Pydantic 出入参。字段用 snake_case，前端按同一套命名消费。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class LoginIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class SettingsIn(BaseModel):
    fflogs_client_id: str | None = None
    fflogs_client_secret: str | None = None
    fflogs_host: str | None = None
    points_warn: int | None = Field(default=None, ge=0, le=10000)
    points_danger: int | None = Field(default=None, ge=0, le=10000)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] | None = None
    log_max_mb: int | None = Field(default=None, ge=1, le=100)
    log_backup_count: int | None = Field(default=None, ge=1, le=20)
    log_access: bool | None = None
    # 0.2.0-beta4-B1 清理：报告预览并发（全局，1..6，默认 3）。
    preview_concurrency: int | None = Field(default=None, ge=1, le=6)


class SettingsOut(BaseModel):
    fflogs_client_id: str
    fflogs_host: str
    secret_set: bool
    # 0.2.0-beta4：显式说明「是否已配置 FFLogs client secret」，永不返回 secret 本身。
    fflogs_client_secret_set: bool = False
    source: str
    points_warn: int = 200
    points_danger: int = 50
    log_level: str = "INFO"
    log_max_mb: int = 5
    log_backup_count: int = 3
    log_access: bool = False
    # 0.2.0-beta4-B1 清理：预览并发默认 3，范围 1..6；越界存储值会被收敛。
    preview_concurrency: int = 3


class CandidateOut(BaseModel):
    # 0.1.5：已从名册移除但日志里仍有历史记录的角色也会回到候选，带上已有 character_id
    character_id: int | None = None
    name: str
    server: str
    job: str | None = None
    count: int = 0
    last_seen: int | None = None
    # 0.2.0-beta4-B1：候选列表直接给中文职业名 / 短名 / 图标，前端不必再查表。
    job_label: str | None = None
    job_short: str | None = None
    icon: str = "三色.png"
    icon_kind: str = "multi"


class CandidatePageOut(BaseModel):
    """0.2.0-beta4-B1：候选分页响应（旧版本是裸列表，前端同步升级为 items）。"""

    items: list[CandidateOut] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    page_size: int = 50
    pages: int = 1
    has_more: bool = False


class AddRosterFromLogsIn(BaseModel):
    items: list[CharacterIn] = Field(default_factory=list, max_length=100)


class MeOut(BaseModel):
    authenticated: bool
    role: str | None = None


class CharacterIn(BaseModel):
    """新建角色：项目内唯一。项目由路径提供；``project_id`` 仅给旧的全局接口
    兼容使用，项目作用域接口会校验两者一致。"""

    name: str = Field(min_length=1, max_length=80)
    server: str = Field(min_length=1, max_length=60)
    job: str | None = Field(default=None, max_length=32)
    note: str | None = None
    project_id: int | None = None


class CharacterPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    server: str | None = Field(default=None, min_length=1, max_length=60)
    job: str | None = Field(default=None, max_length=32)
    note: str | None = None


class CharacterOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    server: str
    job: str | None = None
    note: str | None = None


class ProjectDefaultScheduleIn(BaseModel):
    """新建项目时可选的默认上班方案。

    按星期生成一个排班版本（每个 weekday 一条同时间段规则）；``weekdays`` 为空 /
    省略 = 不创建默认方案，项目照常创建。
    """

    weekdays: list[int] = Field(default_factory=list, max_length=7)
    start_minute: int = Field(default=1200, ge=0, le=1440)
    end_minute: int = Field(default=1320, ge=0, le=1440)

    @field_validator("weekdays")
    @classmethod
    def _validate_weekdays(cls, value: list[int]) -> list[int]:
        weekdays: list[int] = []
        for item in value:
            weekday = int(item)
            if weekday < 1 or weekday > 7:
                raise ValueError("星期需要 1–7 的整数")
            if weekday not in weekdays:
                weekdays.append(weekday)
        return weekdays


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    content_type: str = "savage"
    zone_id: int | None = None
    note: str | None = None
    # 0.1.4：可选 Day 1（项目起始日），不填则日历用最早战斗日期兜底
    day_one: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    # 0.1.4：阶段完成阈值，默认 5
    phase_threshold: int | None = Field(default=5, ge=1, le=50)
    # 0.1.8：可选副本（FFLogs encounterID / 名字），不填则创建后由导入或预览再设置
    encounter_id: int | None = Field(default=None, ge=0)
    encounter_name: str | None = Field(default=None, max_length=120)
    # 默认上班方案：非空 weekdays 时创建「默认上班方案」排班版本并补齐班次。
    default_schedule: ProjectDefaultScheduleIn | None = None


class ProjectPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    content_type: str | None = None
    zone_id: int | None = None
    status: str | None = None
    day_offset: int | None = None
    note: str | None = None


class ProjectCardJobOut(BaseModel):
    """0.2.0 项目卡片坑位：固定 MT/ST/H1/H2/D1–D4，缺人时 name/job 为空、missing=True。"""

    position: str
    character_id: int | None = None
    name: str | None = None
    server: str | None = None
    job: str | None = None
    job_label: str | None = None
    job_abbr: str | None = None
    job_short: str | None = None
    icon: str = "三色.png"
    icon_kind: str = "multi"
    missing: bool = True


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    pid: str | None = None
    content_type: str
    zone_id: int | None = None
    day_offset: int
    status: str
    access_mode: str
    # 0.2.0-beta4：access_mode 的中文标签（公开 / 口令 / 仅管理员）。
    access_label: str = ""
    note: str | None = None
    # 0.1.8 固定队生命周期：结束日期（YYYY-MM-DD）与只读标记；进行中 = None / False
    ended_on: str | None = None
    read_only: bool = False
    # 0.2.0-beta4-B1：归档 = 已结束（与 read_only 同值，语义更明确）。
    archived: bool = False
    # 0.2.0-beta2 副本（项目卡片 / 页头）：原名 / 自定义显示名 / 最终显示
    # encounter_display = 自定义 > 原名 > 内容类型标签
    encounter_id: int | None = None
    encounter_name: str = ""
    encounter_display_name: str = ""
    encounter_display: str = ""
    # 0.2.0：副本同步等级（70/80/90/100）；auto=按副本自动，custom=其他/异闻自定义
    duty_level: int | None = None
    duty_level_auto: int | None = None
    duty_level_custom: int | None = None
    # 0.1.8 从战斗派生的状态指标；不含 ended_on（显式生命周期字段仍独立）
    kill_count: int = 0
    # 开荒 / 过本总时长契约（0.2.0-beta3）：
    # first_fight_at / first_kill_at 为 UTC 毫秒；clear_span_days 为本地自然日差；
    # 0.2.0-beta4：clear_* 读取 Project 上冻结的首杀快照；clear_effective_ms 无击杀 = None；
    # active_* 始终按全部非小怪战斗实时计算。
    first_fight_at: int | None = None
    first_kill_at: int | None = None
    clear_span_days: int | None = None
    clear_effective_ms: int | None = None
    active_span_days: int = 0
    active_effective_ms: int = 0
    # 快照元信息：写入时间（UTC 毫秒，无击杀 = None）与口径版本。
    clear_snapshot_at: int | None = None
    clear_snapshot_version: int = 1
    fastest_kill_ms: int | None = None
    furthest_total_progress: float | None = None
    furthest_phase: int | None = None
    boss_remaining: float | None = None
    # 固定顺序的 8 个坑位，供项目卡片直接渲染
    card_jobs: list[ProjectCardJobOut] = Field(default_factory=list)


class ProjectEndIn(BaseModel):
    """结束固定队；ended_on 缺省 = 今天（本地日期）。"""

    ended_on: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class OccurrenceBackfillIn(BaseModel):
    """0.1.8 手动补齐历史班次；dry_run 只预览不写库。"""

    dry_run: bool = False
    from_: str | None = Field(default=None, alias="from", pattern=r"^\d{4}-\d{2}-\d{2}$")
    to: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class OccurrenceBackfillOut(BaseModel):
    added: int = 0
    dates: list[str] = Field(default_factory=list)
    dry_run: bool = False
    from_: str | None = Field(default=None, alias="from")
    to: str | None = None

    model_config = ConfigDict(populate_by_name=True)


class RosterItemIn(BaseModel):
    character_id: int
    # 0.5.0：assignment id 是新的名册主键；identity_id 保留为同值兼容别名。
    assignment_id: int | None = None
    identity_id: int | None = None
    role: str | None = "unknown"
    job: str | None = None
    # 0.2.0：位置业务必填；缺省时按职责自动补空位（允许重复）。
    position: str | None = None
    # 旧口径：joined_on / left_on（left_on 结束日不含）。
    joined_on: str | None = None
    left_on: str | None = None
    # 新口径：assignment 闭区间 + 业务类型。
    starts_on: str | None = None
    ends_on: str | None = None
    kind: str | None = None
    note: str | None = None


class RosterPutIn(BaseModel):
    items: list[RosterItemIn]


class TenureSpanOut(BaseModel):
    """一段在队区间；start/end 为空表示不限该端。"""

    id: int | None = None
    # 0.2.0-beta4-B2-A：区间归属的身份（主区间 / 老数据可能为空）。
    identity_id: int | None = None
    source: str = "primary"
    start_on: str | None = None
    end_on: str | None = None
    note: str | None = None


class RosterItemOut(BaseModel):
    # 0.5.0：一行 = 一条 assignment；assignment_id 是主键，identity_id 同值兼容。
    id: int | None = None
    assignment_id: int
    identity_id: int
    # 0.2.0-beta4-B2-B：成员展示文案（名字 · 职业短名 · 位置）。
    identity_label: str = ""
    is_primary: bool = False
    character_id: int
    name: str
    server: str
    job: str | None = None
    jobs: list[str] = Field(default_factory=list)
    job_short: str | None = None
    role: str | None = None
    # 0.2.0：位置必填（历史脏数据可能为空，前端显示「—」）
    position: str | None = None
    # 0.2.0-beta4-B2-A 修正：站位是否来自职业默认映射（0.5.0 恒为 False）。
    position_inferred: bool = False
    # 今天是否在队（assignment 日期判定）
    in_team: bool = True
    # 该角色以未登记身份出现的战斗场数（名册页「未登记 ×N」徽标，0 = 不显示）。
    unregistered_fights: int = 0
    # 未登记明细（旧→新，最多 30 条；名册页点徽标展开）。
    unregistered_detail: list[dict] = Field(default_factory=list)
    # 旧口径别名：joined_on / left_on（left_on 结束日不含）。
    joined_on: str | None = None
    left_on: str | None = None
    # 新口径：assignment 闭区间 + 业务类型。
    starts_on: str | None = None
    ends_on: str | None = None
    kind: str = "regular"
    note: str | None = None
    # 0.2.0 职业图标（static/icons/jobs/<icon>）
    icon: str = "三色.png"
    icon_kind: str = "multi"
    icon_label: str = "三色"
    tenure: list[TenureSpanOut] = Field(default_factory=list)
    # 当天生效的安排信息（与 assignment 本身一致；兼容旧键）。
    assignment_id_current: int | None = None
    assignment_kind: str | None = None
    assignment_kind_label: str | None = None
    assignment_position: str | None = None
    assignment_starts_on: str | None = None
    assignment_ends_on: str | None = None
    assignment: dict | None = None


class TenureIn(BaseModel):
    """新增 / 关闭一段在队区间（再次入队）。

    * 只传 character_id + start_on → 从该日起重新入队（end_on 空 = 一直生效）；
    * 传 close_id + end_on → 把该段关在该日；
    * 传 primary=true + character_id → 改写第一段（joined_on / left_on）；
    * 0.2.0-beta4-B2-A：可额外传 identity_id 指定身份；省略时 character_id
      落到该角色的主身份（旧行为不变）。
    """

    character_id: int | None = None
    identity_id: int | None = None
    start_on: str | None = Field(default=None, max_length=10)
    end_on: str | None = Field(default=None, max_length=10)
    note: str | None = Field(default=None, max_length=200)
    close_id: int | None = None
    primary: bool = False


class TenureOut(BaseModel):
    id: int | None = None
    identity_id: int | None = None
    character_id: int
    name: str = ""
    server: str = ""
    source: str = "primary"
    start_on: str | None = None
    end_on: str | None = None
    note: str | None = None


class ProjectAccessIn(BaseModel):
    access_mode: str = Field(pattern="^(public|password|admin)$")
    password: str | None = Field(default=None, max_length=200)


class ProjectAccessOut(BaseModel):
    access_mode: str
    access_label: str = ""


class ProjectPrefsIn(BaseModel):
    day_one: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    phase_threshold: int | None = Field(default=None, ge=1, le=50)
    # 0.1.5：报告副本筛选（空字符串 / null = 清除）
    zone: str | None = Field(default=None, max_length=120)
    # 0.1.8：副本（FFLogs encounterID）筛选；null / 0 = 清除 id 与名字
    encounter_id: int | None = Field(default=None, ge=0)
    encounter_name: str | None = Field(default=None, max_length=120)
    # 0.2.0-beta2：自定义副本显示名（项目卡片 / 页头）；空 = 回退原名
    encounter_display_name: str | None = Field(default=None, max_length=120)
    # 0.2.0：副本等级（70/80/90/100）；未知/其他时手工指定
    duty_level: int | None = Field(default=None, ge=70, le=100)
    # 0.5.0 高级设置：项目级 logs 宽限、时间轴同泳道重叠天数。
    schedule_grace_minutes: int | None = Field(default=None, ge=0, le=180)
    timeline_overlap_days: int | None = Field(default=None, ge=0)
    # 项目级上班提醒（AstrBot 插件形态；仅推送到绑定本项目的群）。
    reminder_enabled: bool | None = None
    reminder_hours_before: int | None = Field(default=None, ge=1, le=72)
    reminder_at_all: bool | None = None
    # DPS 默认口径（ndps/rdps/adps）；null / 非法值 = 清除，回落全局默认 ndps。
    dps_metric: str | None = Field(default=None, max_length=8)


class ProjectPrefsOut(BaseModel):
    day_one: str | None = None
    phase_threshold: int = 5
    zone: str = ""
    # 0.1.8 副本筛选：id + FFLogs 英文名 + 中文显示名（未收录时回退英文）
    encounter_id: int | None = None
    encounter_name: str = ""
    encounter_name_cn: str = ""
    # 0.2.0-beta2：自定义副本显示名（空 = 回退原名 / 内容类型标签）
    encounter_display_name: str = ""
    # 0.2.0：副本同步等级（70/80/90/100）
    duty_level: int | None = None
    duty_level_auto: int | None = None
    duty_level_custom: int | None = None
    schedule_grace_minutes: int = 30
    timeline_overlap_days: int = 1
    # 项目级上班提醒（默认开、提前 2 小时、不 @全体成员）
    reminder_enabled: bool = True
    reminder_hours_before: int = 2
    reminder_at_all: bool = False
    # DPS 默认口径（ndps/rdps/adps）；未设置 = ndps。
    dps_metric: str = "ndps"


class ProjectLinkIn(BaseModel):
    """0.6.0 看板：新增自定义链接。url 允许省略 scheme（服务层补 https://）。"""

    label: str = Field(min_length=1, max_length=60)
    url: str = Field(min_length=1, max_length=500)


class ProjectLinkOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    label: str
    url: str
    sort_order: int


class DpsSyncIn(BaseModel):
    phase: int | None = Field(default=None, ge=1, le=50)
    limit: int = Field(default=50, ge=1, le=200)
    include_casts: bool = False


class DpsCastsIn(BaseModel):
    phase: int | None = Field(default=None, ge=1, le=50)
    limit: int = Field(default=50, ge=1, le=200)


# ---------------------------------------------------------------- 导入 / 战斗 / 排班


class ImportIn(BaseModel):
    inputs: list[str] = Field(min_length=1, max_length=50)


class ImportItemOut(BaseModel):
    ok: bool
    code: str | None = None
    host: str | None = None
    report_id: int | None = None
    title: str | None = None
    new_fights: int = 0
    kills: int = 0
    guests: int = 0
    # 0.1.8：本次导入识别出的副本（老报告可能为空）
    encounter_id: int | None = None
    encounter_name: str | None = None
    # 0.1.9：项目设置了副本筛选时，副本不匹配的报告会跳过而不是报错
    skipped: bool = False
    error: str | None = None


class ReportOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    host: str
    code: str
    title: str | None = None
    start_at: int | None = None
    zone_name: str | None = None
    encounter_id: int | None = None
    encounter_name: str | None = None
    sync_status: str
    fetched_at: int | None = None


class ReportPageOut(BaseModel):
    """0.1.6：项目已导入报告分页响应。items 为当前页，total 为项目内报告总数。"""

    items: list[ReportOut] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    pages: int = 1
    page_size: int = 20


class ReportPreviewItem(BaseModel):
    code: str
    title: str | None = None
    start_time: int | None = None
    zone: str | None = None
    imported: bool = False
    # 0.1.8：这份报告的副本（预览时按需额外拉一次 fights 得到）
    encounter_id: int | None = None
    encounter_name: str | None = None
    encounter_name_cn: str | None = None


class EncounterOut(BaseModel):
    """上传者预览里出现过的副本，供「副本」单选使用。"""

    id: int
    name: str
    name_cn: str


class ReportPreviewOut(BaseModel):
    reports: list[ReportPreviewItem] = Field(default_factory=list)
    # 0.1.5：本次预览里出现过的副本名（去重），供上传者选择弹窗的单一副本筛选使用
    zones: list[str] = Field(default_factory=list)
    # 0.1.8：按 encounterID 去重的副本选项（中文名在 name_cn）；翻页/日期区间共用
    encounters: list[EncounterOut] = Field(default_factory=list)
    page: int = 1
    limit: int = 50


class BulkImportIn(BaseModel):
    codes: list[str] = Field(min_length=1, max_length=200)


class RuleIn(BaseModel):
    weekday: int = Field(ge=1, le=7)
    start_minute: int = Field(ge=0, le=1440)
    end_minute: int = Field(ge=0, le=1440)
    note: str | None = None


class RulesPutIn(BaseModel):
    """替换规则。``week_start`` 非空 = 只替换该周覆盖；为空 = 替换全局默认。

    也可以直接用 ``PUT .../rules?week=YYYY-MM-DD``；两处同时给时必须一致。
    """

    rules: list[RuleIn] = Field(default_factory=list, max_length=20)
    week_start: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class RuleOut(BaseModel):
    id: int
    weekday: int
    start_minute: int
    end_minute: int
    note: str | None = None
    # 0.2.0-beta4-B1：生效周（周一 YYYY-MM-DD）；None = 全局默认。
    week_start: str | None = None
    # 本次返回的是否为该周覆盖（GET ?week= 回退全局时为 False）。
    override: bool = False


class WeekRegenerateIn(BaseModel):
    """按周重建；``week_start`` 可省略（用查询参数 ``week``）。"""

    week_start: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class WeekRegenerateOut(BaseModel):
    week_start: str
    from_: str = Field(alias="from")
    to: str
    added: int = 0
    removed: int = 0
    updated: int = 0
    kept: int = 0
    preserved: int = 0

    model_config = ConfigDict(populate_by_name=True)


# ---------------------------------------------------------------- P0 手动安排 / 排班版本

ASSIGNMENT_KIND = Literal["regular", "trial", "substitute", "alt"]


class AssignmentIn(BaseModel):
    """新建名册安排（0.5.0：assignment 就是名册成员，``job`` 必填）。

    ``assignment_id`` / ``identity_id`` 可选：作为「来源成员」克隆 job/position
    （旧客户端传 identity_id，迁移后两者同值）；``character_id`` 也可以单独给。

    日期口径：``starts_on`` / ``ends_on`` 是本地日期**闭区间**（``ends_on`` 当天
    仍在队）；旧接口的 ``joined_on`` / ``left_on`` 是兼容别名，其中 ``left_on``
    为「结束日不含」。若该角色在项目里有旧在队记录（project_roster /
    roster_identity / roster_tenure），区间必须落在其中，否则 422。
    """

    character_id: int | None = None
    # 来源 assignment / 旧 identity（同值兼容）；不是新行的主键。
    assignment_id: int | None = None
    identity_id: int | None = None
    job: str = Field(..., min_length=1, max_length=32)
    position: str | None = Field(default=None, max_length=8)
    kind: ASSIGNMENT_KIND = "regular"
    starts_on: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    ends_on: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    owner_character_id: int | None = None
    note: str | None = Field(default=None, max_length=2000)


class AssignmentPatch(BaseModel):
    """部分更新；显式 null 清空 ``ends_on`` / ``owner_character_id`` / ``note``。

    只有 ``starts_on`` / ``ends_on`` / ``character_id`` 变化时才校验旧在队区间
    （闭区间，见 :class:`AssignmentIn`）；改 job / position / kind 不受历史日期影响。
    """

    character_id: int | None = None
    job: str | None = Field(default=None, min_length=1, max_length=32)
    position: str | None = Field(default=None, max_length=8)
    kind: ASSIGNMENT_KIND | None = None
    starts_on: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    ends_on: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    owner_character_id: int | None = None
    note: str | None = Field(default=None, max_length=2000)


class AssignmentOut(BaseModel):
    id: int
    # 0.5.0：与 id 同值；identity_id 是旧客户端兼容别名。
    assignment_id: int | None = None
    project_id: int
    character_id: int
    name: str = ""
    server: str = ""
    job: str | None = None
    role: str | None = None
    identity_id: int | None = None
    identity_label: str = ""
    position: str | None = None
    kind: str = "regular"
    kind_label: str = ""
    starts_on: str
    # 0.5.0：闭区间（ends_on 当天仍在队）；left_on 是旧口径（ends_on 次日）。
    ends_on: str | None = None
    joined_on: str | None = None
    left_on: str | None = None
    # 0.5.0 日期校验（只读标记）：within / outside / no_legacy。
    # 没有旧在队记录时允许写入，用 no_legacy 标记「未校验」；历史行不自动修改。
    membership_status: str = "no_legacy"
    membership_warning: str | None = None
    owner_character_id: int | None = None
    owner_name: str | None = None
    note: str | None = None
    created_at: int | None = None
    updated_at: int | None = None


class AssignmentDuplicateCandidateOut(BaseModel):
    """0.5.0 数据质量：一条重复 / 位置重叠候选（预览，只读）。"""

    # exact_duplicate = 完全重复（同 job / 位置 / 日期 / kind）；
    # open_overlap   = 同角色 + 同位置 + 同职业的开放安排；
    # job_change     = 同角色 + 同位置但职业不同（正常换职业，不要自动处理）。
    kind: str
    # merge = 合并到最早 id；close_older = 关闭较旧一条；none = 仅提示。
    action: str
    character_id: int
    name: str = ""
    job: str | None = None
    position: str | None = None
    assignment_kind: str = "regular"
    starts_on: str | None = None
    ends_on: str | None = None
    keep_id: int | None = None
    duplicate_ids: list[int] = Field(default_factory=list)
    ids: list[int] = Field(default_factory=list)
    close_id: int | None = None
    close_ends_on: str | None = None
    same_job: bool = True
    jobs: list[str | None] = Field(default_factory=list)
    reason: str = ""


class AssignmentDuplicatePreviewOut(BaseModel):
    project_id: int
    exact_duplicates: list[AssignmentDuplicateCandidateOut] = Field(default_factory=list)
    open_overlaps: list[AssignmentDuplicateCandidateOut] = Field(default_factory=list)
    exact_group_count: int = 0
    duplicate_row_count: int = 0
    close_older_count: int = 0
    job_change_count: int = 0
    # 0.5.0：数据质量只做提示，页面上的「清理」按钮应保持禁用。
    action_enabled: bool = False
    warning: str = ""


class AssignmentCleanupActionIn(BaseModel):
    """旧客户端的清理动作（仅为兼容保留；服务端已改为只读提示，不会执行）。"""

    action: Literal["merge", "close_older"]
    keep_id: int
    duplicate_ids: list[int] = Field(default_factory=list)
    close_id: int | None = None
    close_ends_on: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class AssignmentCleanupIn(BaseModel):
    """旧客户端清理请求（仅为兼容保留；请求体会被忽略，不会删除 / 合并）。"""

    actions: list[AssignmentCleanupActionIn] = Field(min_length=1, max_length=200)
    dry_run: bool = False


class AssignmentCleanupOut(BaseModel):
    dry_run: bool = False
    # 0.5.0：清理接口只返回提示，action_enabled 恒为 False（不删除 / 不合并）。
    action_enabled: bool = False
    warning: str = ""
    groups: int = 0
    merged: int = 0
    closed: int = 0
    repointed_attendance: int = 0
    dropped_attendance: int = 0
    repointed_positions: int = 0
    dropped_positions: int = 0
    preview: AssignmentDuplicatePreviewOut


class ScheduleVersionRuleIn(BaseModel):
    weekday: int = Field(ge=1, le=7)
    start_minute: int = Field(ge=0, le=1440)
    end_minute: int = Field(ge=0, le=1440)


class ScheduleVersionRuleOut(BaseModel):
    id: int
    version_id: int
    weekday: int
    start_minute: int
    end_minute: int


class ScheduleVersionIn(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    # 排班方案起点：可省略 / null / 空字符串 = 不限（自项目最初即生效），
    # 传具体日期则从该日起生效（同起点时 id 较大者优先）。
    starts_on: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    ends_on: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    rules: list[ScheduleVersionRuleIn] = Field(default_factory=list, max_length=50)

    @field_validator("starts_on", mode="before")
    @classmethod
    def _blank_starts_on(cls, value):
        if isinstance(value, str) and not value.strip():
            return None
        return value


class ScheduleVersionPatch(BaseModel):
    label: str | None = Field(default=None, min_length=1, max_length=80)
    # 显式 null / 空字符串 = 重新解析开始日期（省略 = 不修改）。
    starts_on: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    ends_on: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    # 出现即整体替换该版本的规则（[] = 该版本没有班次）。
    rules: list[ScheduleVersionRuleIn] | None = Field(default=None, max_length=50)

    @field_validator("starts_on", mode="before")
    @classmethod
    def _blank_starts_on(cls, value):
        if isinstance(value, str) and not value.strip():
            return None
        return value


class ScheduleVersionOut(BaseModel):
    id: int
    project_id: int
    label: str
    # 0.2.0-a 起开始日期允许为空（自最初生效）；出参必须可空，否则任何一条
    # 空开始日期的版本都会让列表接口在响应校验处 500。
    starts_on: str | None = None
    ends_on: str | None = None
    rules: list[ScheduleVersionRuleOut] = Field(default_factory=list)
    created_at: int | None = None
    updated_at: int | None = None


# ---------------------------------------------------------------- P0 交接班 / 锁定

class HandoverIn(BaseModel):
    handover: bool


class OccurrenceLockIn(BaseModel):
    # 兼容前端传用户 id（int）或用户名（str）；落库统一转字符串。
    locked_by: str | int | None = None
    note: str | None = Field(default=None, max_length=2000)


class OccurrenceLockOut(BaseModel):
    occurrence_id: int
    locked: bool = False
    locked_at: int | None = None
    locked_by: str | None = None
    note: str | None = None


class WeekLockOut(BaseModel):
    """周批量锁定 / 解锁结果：``items`` 是该周每个班次的状态。"""

    week_start: str
    from_: str = Field(alias="from")
    to: str
    locked: int = 0
    locked_count: int = 0
    changed: int = 0
    occurrence_ids: list[int] = Field(default_factory=list)
    items: list[OccurrenceLockOut] = Field(default_factory=list)

    model_config = ConfigDict(populate_by_name=True)


class DayNoteIn(BaseModel):
    """日历日备注入参；空字符串 = 清空该日备注（PUT 仍返回空文本行）。"""

    text: str = Field(default="", max_length=4000)


class DayNoteOut(BaseModel):
    """日历日备注出参：``date`` = 本地 ``YYYY-MM-DD``；``text`` 为空表示无备注。"""

    project_id: int
    date: str
    day: str
    text: str = ""
    exists: bool = False
    updated_at: int | None = None


class OccurrenceOut(BaseModel):
    id: int
    occ_date: str
    start_at: int
    end_at: int
    kind: str
    moved_from_start: int | None = None
    moved_from_end: int | None = None
    note: str | None = None
    # P0 交接班 + 锁定状态：列表 / 详情 / 日历行都带这三个键。
    handover: bool = False
    locked: bool = False
    lock_note: str | None = None
    # 0.2.0 出勤计数（应到/实到/请假/缺席）与八位置覆盖
    status: str = "scheduled"
    # 0.2.0-beta4：status 的中文标签（计划 / 已确认 / 调班 / 取消）。
    status_label: str = ""
    plan_kind: str = "raid"
    expected: int = 0
    actual: int = 0
    leave: int = 0
    sub: int = 0
    present: int = 0
    absent: int = 0
    # 0.2.0-beta4-B1 四态：休息人数 / 多出来的人（实到但不在应到里）。
    rest: int = 0
    extra: int = 0
    recorded: bool = False
    # 覆盖判定：full=全员（8 位置都有人），short=缺员，缺失位置见 missing_positions
    full: bool = False
    covered_positions: list[str] = Field(default_factory=list)
    missing_positions: list[str] = Field(default_factory=list)
    guests: int = 0
    state: str = "scheduled"
    state_label: str = "待开始"
    short_label: str = "待开"
    # 0.2.0-beta4-B1 清理：展示类型标签（计划班次 / 实际班次 / 加练 / 临时加练）
    # 与带位置计数的覆盖标签（例如「全员 8/8」）；原始 kind / full 等键保持不变。
    kind_label: str = ""
    cover_label: str = ""
    priority: int = 13


class OccurrenceActionIn(BaseModel):
    action: Literal["confirm", "cancel", "reschedule", "extra", "leave"]
    start_at: int | None = None
    end_at: int | None = None
    character_id: int | None = None
    note: str | None = None


class OccurrenceCreateIn(BaseModel):
    """0.2.0-beta4 新增「创建临时加练」的普通班次载荷。

    兼容两种时间写法：

    * ``{"date": "2026-12-10", "start": "21:00", "end": "22:00", "kind": "extra"}``
    * ``{"occ_date": "...", "start_at": <毫秒>, "end_at": <毫秒>, "kind": "extra"}``

    ``start`` / ``end`` 也可以是 ``HH:MM``、ISO 时间或毫秒时间戳；只给
    ``start`` + ``duration_minutes`` 也可以。旧的 ``{action:"extra", start_at, end_at}``
    仍由 :class:`OccurrenceActionIn` 接收。
    """

    kind: Literal["extra"] = "extra"
    date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    occ_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    start_at: int | None = None
    end_at: int | None = None
    start: int | str | None = None
    end: int | str | None = None
    duration_minutes: int | None = Field(default=None, ge=1, le=1440)
    note: str | None = Field(default=None, max_length=2000)


class OccurrenceConfirmIn(BaseModel):
    """应到 / 实到 / 请假 三组人员；替补 = 实到 - 应到，自动推导。

    0.2.0-beta4-B2-B：列表项可以是身份 id / ``"identity:N"``；旧角色 id 仍然
    回落到该角色的主身份（纯数字先按身份解释）。
    """

    expected: list[int | str] = Field(default_factory=list, max_length=100)
    actual: list[int | str] = Field(default_factory=list, max_length=100)
    leave: list[int | str] = Field(default_factory=list, max_length=100)


class OccurrenceAdjustIn(BaseModel):
    """0.1.6 统一「调整」入参。

    mode=normal/extra/reschedule 时写人员：expected 省略 = 当前在队身份；
    actual 多出来的人自动算替补；leave/absent 必须在 expected 里。
    mode=cancel 只改状态，保留历史人员记录。

    0.2.0-beta4-B1 四态：显式传 ``rest``（哪怕是 ``[]``）即启用四态口径——
    ``expected`` 里的人是「应到」，``rest`` 的人从应到/满编检查中移除；
    实际出勤由日志场次判定，``actual`` 只作为兼容的手工补充。

    0.2.0-beta4-B2-B：所有人员列表按**身份**记账；列表项可以是身份 id /
    ``"identity:N"`` / 旧角色 id / ``"character:N"``。纯数字先按本项目身份
    解释，找不到再按旧 character 口径落到主身份（同一角色两条身份可同时出现）。
    """

    mode: Literal["normal", "extra", "cancel", "reschedule"] = "normal"
    start_at: int | None = None
    end_at: int | None = None
    expected: list[int | str] | None = Field(default=None, max_length=100)
    actual: list[int | str] | None = Field(default=None, max_length=100)
    leave: list[int | str] | None = Field(default=None, max_length=100)
    absent: list[int | str] | None = Field(default=None, max_length=100)
    # None = 旧客户端，保持 0.2.0 自动缺席口径；[] = 新四态。
    rest: list[int | str] | None = Field(default=None, max_length=100)
    # P0：交接班标记；省略 = 不改，显式 true/false = 覆盖。
    handover: bool | None = None
    note: str | None = Field(default=None, max_length=2000)


class OccurrenceResetIn(BaseModel):
    """0.1.6 恢复默认；原始时间可显式覆盖（默认读 occurrence_meta）。"""

    original_start_at: int | None = None
    original_end_at: int | None = None


class AttendanceOut(BaseModel):
    # 0.5.0：一行 = 一条 assignment；character_id / identity_id 保留兼容。
    character_id: int
    assignment_id: int | None = None
    identity_id: int | None = None
    identity_label: str = ""
    name: str
    server: str | None = None
    job: str | None = None
    role: str | None = None
    position: str | None = None
    status: str
    # 0.2.0-beta4：每人出勤状态的中文标签（应到 / 实到 / 请假 / 缺席 / 休息 / 替补）。
    status_label: str = ""
    is_expected: bool = False
    # 0.2.0-beta4-B1：四态行 + 日志判定的实际出勤标记；rest 行的 is_expected 恒为 false。
    in_expected: bool = False
    is_rest: bool = False
    actual: bool = False
    is_actual: bool = False


class OccurrenceMatchOut(BaseModel):
    id: int
    start_at: int
    end_at: int
    kind: str
    fights: int = 0
    overlap_ms: int = 0


class OccurrenceDetailOut(BaseModel):
    occurrence: OccurrenceOut
    roster: list[RosterItemOut] = Field(default_factory=list)
    # 旧字段保持角色 id（同角色多身份会去重），新客户端用 *_identities 取身份 id。
    expected: list[int] = Field(default_factory=list)
    actual: list[int] = Field(default_factory=list)
    leave: list[int] = Field(default_factory=list)
    absent: list[int] = Field(default_factory=list)
    # 0.2.0-beta4-B1 四态：休息名单 / 多出来的实到队员（不在应到里）。
    rest: list[int] = Field(default_factory=list)
    extra: list[int] = Field(default_factory=list)
    # 0.2.0-beta4-B2-B：同一角色多条身份分别记账；这些列表是 assignment id
    # （0.5.0 起 identity_id 是兼容别名，同值）。``*_assignments`` 是显式新键。
    expected_identities: list[int] = Field(default_factory=list)
    actual_identities: list[int] = Field(default_factory=list)
    leave_identities: list[int] = Field(default_factory=list)
    absent_identities: list[int] = Field(default_factory=list)
    rest_identities: list[int] = Field(default_factory=list)
    extra_identities: list[int] = Field(default_factory=list)
    expected_assignments: list[int] = Field(default_factory=list)
    actual_assignments: list[int] = Field(default_factory=list)
    leave_assignments: list[int] = Field(default_factory=list)
    absent_assignments: list[int] = Field(default_factory=list)
    rest_assignments: list[int] = Field(default_factory=list)
    extra_assignments: list[int] = Field(default_factory=list)
    attendance: list[AttendanceOut] = Field(default_factory=list)
    sessions: list[OccurrenceMatchOut] = Field(default_factory=list)
    # 0.2.0：逐位置「应到是谁 / 实际是谁 / 是否缺人」+ 路人名单
    positions: list[dict] = Field(default_factory=list)
    missing_positions: list[str] = Field(default_factory=list)
    guests: list[dict] = Field(default_factory=list)


class OccurrenceConfirmOut(BaseModel):
    occurrence: OccurrenceOut
    attendance: list[AttendanceOut] = Field(default_factory=list)


class SessionParticipantOut(BaseModel):
    """0.1.4：场次参战名单（跨该场所有战斗去重），供前端自绘浮层使用。"""

    character_id: int | None = None
    # 0.2.0-beta4-B2-B / 0.5.0：参战角色严格匹配到的名册安排
    # （当天在队 + 职业一致）；未匹配为 None。
    assignment_id: int | None = None
    # 0.5.0 参战名单的分配状态：
    # * matched    = 当天有与该角色 + 日志职业一致的名册安排；
    # * unassigned = 角色在项目名册里，但当天没有职业一致的名册安排；
    # * no_roster  = 角色不在项目名册（或参战行没有关联到角色）。
    assignment_status: str = "no_roster"
    assignment_label: str = ""
    # 0.5.0：identity_id / identity_label 是旧的宽松映射（职业不符时仍会回落），
    # 仅为旧客户端与位置读取保留；新字段不再使用该回落。
    identity_id: int | None = None
    identity_label: str = ""
    name: str
    server: str | None = None
    job: str | None = None
    job_label: str | None = None
    role: str | None = None
    position: str | None = None
    # 0.2.0：名册成员 / 路人；不再有「核心」概念
    is_member: bool = False
    is_guest: bool = False
    icon: str = "三色.png"
    icon_kind: str = "multi"


class SessionPositionItemIn(BaseModel):
    character_id: int
    # None / "" = 清除单场覆盖，回到名册默认位置
    position: str | None = None


class SessionPositionsIn(BaseModel):
    items: list[SessionPositionItemIn] = Field(default_factory=list, max_length=100)


class SessionPositionOut(BaseModel):
    character_id: int
    name: str
    job: str | None = None
    job_label: str | None = None
    role: str | None = None
    # 有效位置 = override ?? roster_position
    position: str | None = None
    roster_position: str | None = None
    override: str | None = None
    is_member: bool = True
    is_guest: bool = False


class SessionPositionsOut(BaseModel):
    session_id: int
    items: list[SessionPositionOut] = Field(default_factory=list)


class FightPositionItemIn(BaseModel):
    """逐场位置覆盖入参（0.5.0）。

    ``assignment_id`` 优先；旧客户端传 ``identity_id``（同值别名）或只传
    ``character_id`` 时回落到该角色战斗当天的 assignment。
    ``position`` 为空 = 清除该成员在本场的覆盖，回到 session / 名册位置。
    """

    assignment_id: int | None = None
    identity_id: int | None = None
    character_id: int | None = None
    position: str | None = None


class FightPositionsIn(BaseModel):
    items: list[FightPositionItemIn] = Field(default_factory=list, max_length=100)


class FightPositionOut(BaseModel):
    assignment_id: int | None = None
    identity_id: int
    identity_label: str = ""
    character_id: int
    name: str
    job: str | None = None
    job_label: str | None = None
    role: str | None = None
    is_primary: bool = False
    in_team: bool = False
    is_participant: bool = False
    # 有效位置 = override ?? session_position ?? identity_position
    position: str | None = None
    identity_position: str | None = None
    session_position: str | None = None
    override: str | None = None


class FightPositionsOut(BaseModel):
    fight_id: int
    session_id: int | None = None
    date: str
    items: list[FightPositionOut] = Field(default_factory=list)


class SessionOut(BaseModel):
    id: int
    start_at: int
    end_at: int
    kind: str
    kind_source: str
    # 0.2.0-beta4-B1 清理：kind 的中文展示类型（实际班次 / 加练 / 混合 / 未判定）。
    kind_label: str = ""
    occurrence_id: int | None = None
    fight_count: int = 0
    kill_count: int = 0
    # 0.2.0：cover = full / short / none（按八位置），missing_positions 给出缺哪几个位置
    cover: str | None = None
    # 带位置计数的覆盖标签（例如「全员 8/8」）。
    cover_label: str = ""
    missing_positions: list[str] = Field(default_factory=list)
    member_count: int = 0
    participant_count: int = 0
    participants: list[SessionParticipantOut] = Field(default_factory=list)
    # 0.1.5：该场次战斗的最佳总进度 / 最远阶段 / 该阶段 boss 剩余
    best_total_progress: float | None = None
    total_progress: float | None = None
    furthest_phase: int | None = None
    boss_remaining: float | None = None
    # 0.2.0：场次第一条战斗所在报告，前端用来跳转 FFLogs 战斗记录。
    report_code: str | None = None
    report_host: str | None = None


class SessionPageOut(BaseModel):
    """0.1.4：场次分页响应。items 为当前页，total 为筛选后的总数。"""

    items: list[SessionOut] = Field(default_factory=list)
    total: int = 0
    page: int = 1
    pages: int = 1
    page_size: int = 20


class SessionPatch(BaseModel):
    kind: Literal["raid", "practice", "mixed", "unknown"]


class ParticipantOut(BaseModel):
    actor_id: int
    character_id: int | None = None
    # 0.5.0：assignment_id 是「当天在队且职业一致」的严格匹配；未匹配为 None。
    # identity_id 保留旧的兼容映射（职业不匹配时仍回落主 assignment），供位置等
    # 旧读取路径使用。
    assignment_id: int | None = None
    # 0.5.0 参战名单的分配状态：
    # * matched    = 当天有与该角色 + 日志职业一致的 assignment；
    # * unassigned = 角色在项目名册里，但当天没有匹配职业的 assignment；
    # * no_roster  = 角色不在项目名册（或参战行没有关联到角色）。
    assignment_status: str = "no_roster"
    assignment_label: str = ""
    identity_id: int | None = None
    identity_label: str = ""
    name: str
    server: str | None = None
    job: str | None = None
    # 0.2.0-beta4-A：参战浮层直接可用中文职业名 / 该场有效位置 / 队员与路人标记。
    job_label: str | None = None
    role: str | None = None
    position: str | None = None
    matched_by: str
    is_member: bool = False
    is_guest: bool
    icon: str = "三色.png"
    icon_kind: str = "multi"


class FightOut(BaseModel):
    id: int
    fight_id: int | None = None
    session_id: int | None = None
    zone_name: str | None = None
    start_at: int
    end_at: int
    dur_ms: int
    is_kill: bool
    phase: str | None = None
    boss_pct: float | None = None
    fight_pct: float | None = None
    # 100 - fight_pct；fight_pct 缺失时为 None（不会用 boss_pct 顶替）
    total_progress: float | None = None
    last_phase: int | None = None
    # 0.1.9 canonical 阶段显示名，例如 P4: Perfect Alexander / Perfect Alexander；
    # 旧报告没有 phase 元数据时为 None（前端回退 P{last_phase}）。
    phase_label: str | None = None
    phase_name: str | None = None
    # 0.2.0-beta4-A：单场八位置覆盖（full/short/none）与缺失位置；roster_cover 保留兼容。
    cover: str | None = None
    roster_cover: str | None = None
    # 0.2.0-beta4-B1 清理：带位置计数的覆盖标签（例如「全员 8/8」）。
    cover_label: str = ""
    missing_positions: list[str] = Field(default_factory=list)
    participants: list[ParticipantOut] = Field(default_factory=list)
    comp_hash: str | None = None


class WatchIn(BaseModel):
    source_type: Literal["user"] = "user"
    source_value: str = Field(min_length=1, max_length=64)
    patterns: str = ""
    mode: Literal["wildcard", "regex"] = "wildcard"
    enabled: bool = True


class WatchBulkIn(BaseModel):
    """0.2.0-beta4-B1：一次给一个项目加多个 FFLogs 用户监控（每个用户一行）。"""

    user_ids: list[str | int] = Field(min_length=1, max_length=20)
    patterns: str = ""
    mode: Literal["wildcard", "regex"] = "wildcard"
    enabled: bool = True


class WatchPatch(BaseModel):
    patterns: str | None = None
    mode: Literal["wildcard", "regex"] | None = None
    enabled: bool | None = None


class WatchOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    source_type: str
    source_value: str
    patterns: str
    mode: str
    enabled: bool
    last_checked_at: int | None = None
    last_result: str | None = None

