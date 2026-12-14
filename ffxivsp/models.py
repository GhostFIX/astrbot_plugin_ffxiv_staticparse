"""ORM 模型，与 docs/schema.sql 一一对应（SQLite 方言，时间统一用 UTC 毫秒）。"""

from __future__ import annotations

import time

from sqlalchemy import (
    Boolean, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text,
)
from sqlalchemy.orm import Mapped, mapped_column

from .core.db import Base


def now_ms() -> int:
    return int(time.time() * 1000)


class Character(Base):
    """一个游戏角色 = 项目内成员；同名同服在不同项目是两条独立记录。"""

    __tablename__ = "character"
    __table_args__ = (
        UniqueConstraint("project_id", "name_norm", "server_norm",
                         name="uq_character_project_name_server"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # 0.6.0：角色完全属于项目；同名同服在不同项目是不同 Character 行。
    project_id: Mapped[int] = mapped_column(
        ForeignKey("project.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(80))
    name_norm: Mapped[str] = mapped_column(String(80))
    server: Mapped[str] = mapped_column(String(60))
    server_norm: Mapped[str] = mapped_column(String(60))
    job: Mapped[str | None] = mapped_column(String(32))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)


class Project(Base):
    __tablename__ = "project"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    # AstrBot 插件形态：对外随机 ID（8 位 Crockford Base32，如 K7Q2-MX4T）。
    # 机器人命令、群绑定全部使用 pid；内部关联仍用数字 id。
    pid: Mapped[str | None] = mapped_column(String(16))
    content_type: Mapped[str] = mapped_column(String(16), default="savage")
    zone_id: Mapped[int | None] = mapped_column(Integer)
    day_offset: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(16), default="progging")
    cleared_at: Mapped[int | None] = mapped_column(Integer)
    access_mode: Mapped[str] = mapped_column(String(16), default="public")
    access_password_hash: Mapped[str | None] = mapped_column(String(255))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)
    updated_at: Mapped[int] = mapped_column(Integer, default=now_ms, onupdate=now_ms)
    # 0.2.0-beta4：过本快照（首次击杀时冻结）。active_span_days /
    # active_effective_ms 不落库，按全部非小怪战斗实时计算；这里只存过本口径。
    # clear_first_kill_at 是内部字段：记录快照覆盖到的首杀，用来识别「首杀变化」。
    clear_span_days: Mapped[int | None] = mapped_column(Integer)
    clear_effective_ms: Mapped[int | None] = mapped_column(Integer)
    clear_snapshot_at: Mapped[int | None] = mapped_column(Integer)
    clear_snapshot_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    clear_first_kill_at: Mapped[int | None] = mapped_column(Integer)


class ProjectLifecycle(Base):
    """0.1.8 固定队生命周期：结束（归档）/ 重新开启。

    单独建表而不是给 ``project`` 补列，老库只需 create_all 建表即可，不需要 ALTER TABLE。
    ``ended_on`` 为本地日期（YYYY-MM-DD）；为空 = 进行中。``Project.status`` 仍表示
    进度状态（开荒中 / 已过本 …），与生命周期互不影响。
    """

    __tablename__ = "project_lifecycle"

    project_id: Mapped[int] = mapped_column(
        ForeignKey("project.id", ondelete="CASCADE"), primary_key=True)
    ended_on: Mapped[str | None] = mapped_column(String(10))
    ended_at: Mapped[int | None] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer, default=now_ms, onupdate=now_ms)


class ProjectLink(Base):
    """0.6.0 看板：项目自定义链接（攻略 / 视频 / 文档等），单项目最多 30 条。

    ``sort_order`` 由服务层按当前最大值 +1 追加；列表按 ``(sort_order, id)``
    升序返回。删除项目时级联清理。
    """

    __tablename__ = "project_link"
    __table_args__ = (Index("idx_project_link_sort", "project_id", "sort_order"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("project.id", ondelete="CASCADE"), nullable=False)
    label: Mapped[str] = mapped_column(String(60), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)


class RosterAssignment(Base):
    """0.5.0 名册安排 = **物理名册成员**（身份 + 在队区间 + 手动安排合并后的唯一实体）。

    * 一行 = 一名队员的一个「坑位」：``character_id + job + position`` 在
      ``[starts_on, ends_on]`` 内有效；同一角色可以有多行（换职业 / 换位置 /
      离队再入队），互相独立；
    * 日期为本地日期**闭区间**：``starts_on <= day <= ends_on``；``ends_on``
      为空 = 一直生效；与旧 ``roster_identity.left_on`` / ``roster_tenure.end_on``
      的「结束日不含」不同，读取旧数据时由迁移层换算；
    * ``kind``：regular / trial / substitute / alt；``regular`` 是常驻队员，
      ``trial`` / ``alt`` 保留自己的日期区间，不会被扩成 Day1..open；
    * ``job`` 必填（新写入由 API 校验）；
    * ``owner_character_id`` 用于「替补 / 小号」的归属人，仅作展示与追溯。

    名册、出勤、逐场位置、时间线、日志参战映射全部以本表为准。
    """

    __tablename__ = "roster_assignment"
    __table_args__ = (
        Index("idx_assignment_project_dates", "project_id", "starts_on", "ends_on"),
        Index("idx_assignment_character", "character_id"),
        Index("idx_assignment_project_job", "project_id", "job"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id", ondelete="CASCADE"))
    character_id: Mapped[int] = mapped_column(ForeignKey("character.id", ondelete="CASCADE"))
    job: Mapped[str | None] = mapped_column(String(32))
    position: Mapped[str] = mapped_column(String(8))
    kind: Mapped[str] = mapped_column(String(16), default="regular")
    starts_on: Mapped[str] = mapped_column(String(10))
    ends_on: Mapped[str | None] = mapped_column(String(10))
    owner_character_id: Mapped[int | None] = mapped_column(
        ForeignKey("character.id", ondelete="SET NULL"))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)
    updated_at: Mapped[int] = mapped_column(Integer, default=now_ms, onupdate=now_ms)


class ScheduleVersion(Base):
    """0.5.0 排班版本：一段日期内生效的一套周规则（**唯一**生成口径）。

    * ``starts_on`` 为空 = 自最初生效（不限起点，与基线哨兵 1970-01-01 同语义）；
      ``ends_on`` 为空 = 一直生效；日期为本地日期**闭区间**；
    * 某天同时命中多个版本时取 ``starts_on`` 最晚（再按 id 最大）的一个，
      因此允许版本在边界日重叠；
    * 0.5.0 起生成只读版本规则；旧 ``schedule_rule``（全局 / 按周覆盖）由启动
      迁移复制成基线版本 / 周界版本后保持只读，不再参与生成；
    * 规则存 :class:`ScheduleVersionRule`，删除版本级联删除规则。
    """

    __tablename__ = "schedule_version"
    __table_args__ = (
        Index("idx_schedule_version_project_dates", "project_id", "starts_on", "ends_on"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id", ondelete="CASCADE"))
    label: Mapped[str] = mapped_column(String(80))
    starts_on: Mapped[str | None] = mapped_column(String(10))
    ends_on: Mapped[str | None] = mapped_column(String(10))
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)
    updated_at: Mapped[int] = mapped_column(Integer, default=now_ms, onupdate=now_ms)


class ScheduleVersionRule(Base):
    """排班版本内的一条周规则。宽限唯一来源是项目级 ``schedule_grace_minutes``。"""

    __tablename__ = "schedule_version_rule"
    __table_args__ = (Index("idx_version_rule_version", "version_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    version_id: Mapped[int] = mapped_column(
        ForeignKey("schedule_version.id", ondelete="CASCADE"))
    weekday: Mapped[int] = mapped_column(Integer)
    start_minute: Mapped[int] = mapped_column(Integer)
    end_minute: Mapped[int] = mapped_column(Integer)


class ScheduleOccurrence(Base):
    __tablename__ = "schedule_occurrence"
    __table_args__ = (UniqueConstraint("project_id", "start_at", name="uq_occurrence_project_start"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id", ondelete="CASCADE"))
    occ_date: Mapped[str] = mapped_column(String(10))
    start_at: Mapped[int] = mapped_column(Integer)
    end_at: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16), default="scheduled")
    moved_from_start: Mapped[int | None] = mapped_column(Integer)
    moved_from_end: Mapped[int | None] = mapped_column(Integer)
    # P0 交接班：只影响「应到候选 / 不自动记缺席」，不改变满编 8 人的要求。
    handover: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("0"), nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[int] = mapped_column(Integer, default=now_ms, onupdate=now_ms)


Index("idx_occ_project_time", ScheduleOccurrence.project_id, ScheduleOccurrence.start_at)


class CalendarDayNote(Base):
    """0.5.0 日历日备注：一个项目的一天一条自由文本。

    取代原先分散在 ``schedule_occurrence.note`` / ``schedule_rule.note`` 的备注：
    启动迁移把班次备注写到它本地日期对应的一行、把按周覆盖规则备注写到该周
    每一天，然后清空旧字段（按需求允许的破坏性迁移）；``project.note`` 不动。
    ``(project_id, day)`` 唯一，日期为本地 ``YYYY-MM-DD``。
    """

    __tablename__ = "calendar_day_note"
    __table_args__ = (
        UniqueConstraint("project_id", "date", name="uq_day_note_project_day"),
        Index("idx_day_note_project_day", "project_id", "date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id", ondelete="CASCADE"))
    day: Mapped[str] = mapped_column("date", String(10))
    text: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)
    updated_at: Mapped[int] = mapped_column(Integer, default=now_ms, onupdate=now_ms)


class Attendance(Base):
    __tablename__ = "attendance"
    __table_args__ = (UniqueConstraint("occurrence_id", "character_id", name="uq_attendance_occ_character"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    occurrence_id: Mapped[int] = mapped_column(ForeignKey("schedule_occurrence.id", ondelete="CASCADE"))
    character_id: Mapped[int] = mapped_column(ForeignKey("character.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(16), default="unknown")
    source: Mapped[str] = mapped_column(String(8), default="auto")
    note: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[int] = mapped_column(Integer, default=now_ms, onupdate=now_ms)


class OccurrenceAttendance(Base):
    """0.1.4 出勤确认：应到/实到/请假/替补。

    旧 `attendance` 表继续由场次自动回填，这里只记人工确认的结果，
    用 is_expected 区分“应到人员”与“替补”（替补 expected=0）。

    0.2.0-beta4-B2-B：出勤按**名册身份**记账；0.5.0 起改为按
    **roster_assignment**（物理名册成员）记账：

    * ``assignment_id`` 是新的唯一记账口径；同一角色可以有多条 assignment
      （不同 job / position / 日期），因此唯一键改为
      ``(occurrence_id, assignment_id) WHERE assignment_id IS NOT NULL``；
    * ``identity_id`` / ``character_id`` 仅作**回滚 / 旧报表兼容**：旧行保留，
      新写入不再填 ``identity_id``（为 NULL）；
    * 旧行启动迁移把 ``identity_id`` 映射到对应 assignment 后回填
      ``assignment_id``；没有对应 assignment 时保持 NULL，读取时按角色主
      assignment 兼容解释。
    """

    __tablename__ = "occurrence_attendance"
    __table_args__ = (
        Index("uq_occ_attendance_assignment", "occurrence_id", "assignment_id",
              unique=True, sqlite_where=text("assignment_id IS NOT NULL"),
              postgresql_where=text("assignment_id IS NOT NULL")),
        Index("uq_occ_attendance_legacy", "occurrence_id", "character_id",
              unique=True, sqlite_where=text("assignment_id IS NULL"),
              postgresql_where=text("assignment_id IS NULL")),
        Index("idx_occ_attendance_occurrence", "occurrence_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    occurrence_id: Mapped[int] = mapped_column(ForeignKey("schedule_occurrence.id", ondelete="CASCADE"))
    character_id: Mapped[int] = mapped_column(ForeignKey("character.id", ondelete="CASCADE"))
    assignment_id: Mapped[int | None] = mapped_column(
        ForeignKey("roster_assignment.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(16), default="absent")
    is_expected: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)


class OccurrenceMeta(Base):
    """0.1.6：班次调整的原始时间（「恢复默认」用）。

    单独建表而不是给 ``schedule_occurrence`` 补列，老库只需 create_all 建表即可，
    不需要 ALTER TABLE。一行对应一个班次，只有调班（reschedule）时才写入。
    """

    __tablename__ = "occurrence_meta"

    occurrence_id: Mapped[int] = mapped_column(
        ForeignKey("schedule_occurrence.id", ondelete="CASCADE"), primary_key=True)
    original_start_at: Mapped[int | None] = mapped_column(Integer)
    original_end_at: Mapped[int | None] = mapped_column(Integer)
    updated_at: Mapped[int] = mapped_column(Integer, default=now_ms, onupdate=now_ms)


class Report(Base):
    __tablename__ = "report"
    __table_args__ = (UniqueConstraint("project_id", "host", "code", name="uq_report_project_host_code"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id", ondelete="CASCADE"))
    host: Mapped[str] = mapped_column(String(10), default="cn")
    code: Mapped[str] = mapped_column(String(32))
    url: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    start_at: Mapped[int | None] = mapped_column(Integer)
    end_at: Mapped[int | None] = mapped_column(Integer)
    revision: Mapped[int | None] = mapped_column(Integer)
    visibility: Mapped[str | None] = mapped_column(String(16))
    zone_name: Mapped[str | None] = mapped_column(String(80))
    # 0.1.8 副本筛选：导入时从第一场非 trash 战斗（多副本取出现最多者）取
    # encounterID / fight.name。老库由启动迁移补列，保持 NULL，重新同步后填充。
    encounter_id: Mapped[int | None] = mapped_column(Integer)
    encounter_name: Mapped[str | None] = mapped_column(String(120))
    # 0.1.9 阶段元数据：FFLogs ``report.phases`` 归一化后的 JSON，按 encounterID
    # 存该副本的阶段列表：{"1075":[{"id":1,"name":"P1: Living Liquid",
    # "isIntermission":false}, ...]}。只有非 intermission 阶段算 canonical P1..Pn。
    # 老库启动迁移补列，重新同步后填充。
    phase_meta: Mapped[str | None] = mapped_column(Text)
    sync_status: Mapped[str] = mapped_column(String(16), default="new")
    last_error: Mapped[str | None] = mapped_column(Text)
    fetched_at: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)


class RaidSession(Base):
    __tablename__ = "session"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id", ondelete="CASCADE"))
    start_at: Mapped[int] = mapped_column(Integer)
    end_at: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16), default="unknown")
    kind_source: Mapped[str] = mapped_column(String(8), default="auto")
    occurrence_id: Mapped[int | None] = mapped_column(ForeignKey("schedule_occurrence.id", ondelete="SET NULL"))
    note: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[int] = mapped_column(Integer, default=now_ms, onupdate=now_ms)


Index("idx_session_project", RaidSession.project_id, RaidSession.start_at)


class SessionPosition(Base):
    """0.1.8 单场位置覆盖：只存与名册默认位置不同的条目。

    ``(session_id, character_id)`` 唯一；未命中时回落到 ``project_roster.position``。
    单独建表而不是给 ``session`` 补列，老库只需 create_all 建表即可。
    """

    __tablename__ = "session_position"
    __table_args__ = (UniqueConstraint("session_id", "character_id", name="uq_session_position"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("session.id", ondelete="CASCADE"))
    character_id: Mapped[int] = mapped_column(ForeignKey("character.id", ondelete="CASCADE"))
    position: Mapped[str] = mapped_column(String(8))
    updated_at: Mapped[int] = mapped_column(Integer, default=now_ms, onupdate=now_ms)


Index("idx_session_position_session", SessionPosition.session_id)


class FightPositionOverride(Base):
    """0.5.0 逐场位置覆盖：按**名册 assignment**覆盖单场站位。

    * 有效位置优先级：``fight_position_override`` > ``session_position``（按角色）>
      ``roster_assignment.position``；
    * 删除战斗 / assignment 时级联清理，不会留下孤儿行。
    """

    __tablename__ = "fight_position_override"
    __table_args__ = (
        Index("uq_fight_position_assignment", "fight_id", "assignment_id",
              unique=True, sqlite_where=text("assignment_id IS NOT NULL"),
              postgresql_where=text("assignment_id IS NOT NULL")),
        Index("idx_fight_position_fight", "fight_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    fight_id: Mapped[int] = mapped_column(
        ForeignKey("fight.id", ondelete="CASCADE"))
    assignment_id: Mapped[int | None] = mapped_column(
        ForeignKey("roster_assignment.id", ondelete="CASCADE"))
    position: Mapped[str] = mapped_column(String(8))
    updated_at: Mapped[int] = mapped_column(Integer, default=now_ms, onupdate=now_ms)


class Fight(Base):
    __tablename__ = "fight"
    __table_args__ = (UniqueConstraint("report_id", "fight_id", name="uq_fight_report_fight"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    report_id: Mapped[int] = mapped_column(ForeignKey("report.id", ondelete="CASCADE"))
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id", ondelete="CASCADE"))
    fight_id: Mapped[int | None] = mapped_column(Integer)
    encounter_id: Mapped[int | None] = mapped_column(Integer)
    zone_name: Mapped[str | None] = mapped_column(String(80))
    start_at: Mapped[int] = mapped_column(Integer)
    end_at: Mapped[int] = mapped_column(Integer)
    dur_ms: Mapped[int] = mapped_column(Integer)
    is_kill: Mapped[int] = mapped_column(Integer, default=0)
    is_trash: Mapped[int] = mapped_column(Integer, default=0)
    boss_pct: Mapped[float | None] = mapped_column(Float)
    fight_pct: Mapped[float | None] = mapped_column(Float)
    last_phase: Mapped[int | None] = mapped_column(Integer)
    phase_json: Mapped[str | None] = mapped_column(Text)
    # 0.1.9 该场 encounter 的阶段列表 JSON（Report.phase_meta 按 encounter 反归一化）。
    # 冗余一份可让 phase_bounds 等纯函数不必回查报告；老库启动迁移补列。
    phase_meta: Mapped[str | None] = mapped_column(Text)
    session_id: Mapped[int | None] = mapped_column(ForeignKey("session.id", ondelete="SET NULL"))
    kind: Mapped[str | None] = mapped_column(String(16))
    comp_hash: Mapped[str | None] = mapped_column(String(64))
    roster_cover: Mapped[str | None] = mapped_column(String(8))
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)


Index("idx_fight_project_time", Fight.project_id, Fight.start_at)
Index("idx_fight_session", Fight.session_id)


class FightPhaseDps(Base):
    """0.2.0：逐场 × 阶段 DPS 缓存（DamageDone + Casts 同窗口）。

    每个 ``(fight_id, phase)`` 一行，players_json / casts_json 保存该窗口的
    原始聚合结果；补缺任务只写缺失行，不改已完成行。窗口由 phase 服务计算。
    """

    __tablename__ = "fight_phase_dps"
    __table_args__ = (UniqueConstraint("fight_id", "phase", name="uq_fight_phase_dps"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    fight_id: Mapped[int] = mapped_column(ForeignKey("fight.id", ondelete="CASCADE"))
    phase: Mapped[int] = mapped_column(Integer)
    window_ms: Mapped[int] = mapped_column(Integer, default=0)
    downtime_ms: Mapped[int] = mapped_column(Integer, default=0)
    team_damage: Mapped[float] = mapped_column(Float, default=0)
    players_json: Mapped[str] = mapped_column(Text, default="[]")
    casts_json: Mapped[str] = mapped_column(Text, default="{}")
    report_revision: Mapped[int | None] = mapped_column(Integer)
    fetched_at: Mapped[int] = mapped_column(Integer, default=now_ms)


Index("idx_fight_phase_dps_fight", FightPhaseDps.fight_id, FightPhaseDps.phase)


class FightParticipant(Base):
    __tablename__ = "fight_participant"
    __table_args__ = (UniqueConstraint("fight_id", "actor_id", name="uq_participant_fight_actor"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    fight_id: Mapped[int] = mapped_column(ForeignKey("fight.id", ondelete="CASCADE"))
    actor_id: Mapped[int] = mapped_column(Integer)
    character_id: Mapped[int | None] = mapped_column(ForeignKey("character.id", ondelete="SET NULL"))
    name_snapshot: Mapped[str] = mapped_column(String(80))
    server_snapshot: Mapped[str | None] = mapped_column(String(60))
    job: Mapped[str | None] = mapped_column(String(32))
    role: Mapped[str | None] = mapped_column(String(16))
    matched_by: Mapped[str] = mapped_column(String(16), default="none")
    is_guest: Mapped[int] = mapped_column(Integer, default=0)


Index("idx_participant_character", FightParticipant.character_id)


class ReportWatch(Base):
    """监控某个 FFLogs 用户（公开报告），按标题模板自动导入。"""

    __tablename__ = "report_watch"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("project.id", ondelete="CASCADE"))
    source_type: Mapped[str] = mapped_column(String(16), default="user")
    source_value: Mapped[str] = mapped_column(String(64))
    patterns: Mapped[str] = mapped_column(Text, default="")
    mode: Mapped[str] = mapped_column(String(16), default="wildcard")
    enabled: Mapped[int] = mapped_column(Integer, default=1)
    last_checked_at: Mapped[int | None] = mapped_column(Integer)
    last_result: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_type: Mapped[str] = mapped_column(String(10), default="system")
    actor_id: Mapped[int | None] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(64))
    target_type: Mapped[str | None] = mapped_column(String(32))
    target_id: Mapped[int | None] = mapped_column(Integer)
    detail_json: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[int] = mapped_column(Integer, default=now_ms)


Index("idx_audit_time", AuditLog.created_at)


class AppSetting(Base):
    __tablename__ = "app_setting"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[int] = mapped_column(Integer, default=now_ms, onupdate=now_ms)
