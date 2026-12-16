/**
 * 0.2.0 名册页：项目卡片（8 坑位）+ 8 行时间线 + 名册表（职业图标在最左列）。
 *
 * 口径（与后端一致）：
 * - 名册里每个人都是队员；P0 的正式 / 试用 / 替补 / 小号只是名单分配标签，
 *   不改变 8 坑位、时间线或名册成员身份；
 * - 卡片按今天的在队情况取 8 坑位，同位置多人取**最早入队**；
 * - 时间线 8 条固定位置行，x = Day1 → 今天；同位置 2 人拆细道，3 人以上并块。
 */

import { api } from "./api.js";
import {
  esc, modal, toast, confirmDialog, POSITION_ORDER, normalizeListPayload, jobProgressText,
  jobFromResponse, nameWithServer,
} from "./ui.js";

/* 职业图标为视图静态资源：相对路径沿 AstrBot 视图令牌前缀解析，与 js/ 同级。 */
const ICON_BASE = "./icons/jobs/";
/**
 * 职业表：key / 中文名 / 单字缩写 / 图标短名（= 图标文件名）/ 英文全名 / 职责 / 默认位置。
 * 默认位置只是「新增身份时的初始值」，用户可以手动改成任意位置；不参与校验。
 * 近战统一标 D1（与后端 default_position_for_job 同口径；D2 由用户手动指定）。
 */
const JOB_TABLE = {
  paladin: { full: "骑士", abbr: "骑", short: "骑士", en: "Paladin", role: "tank", position: "ST" },
  warrior: { full: "战士", abbr: "战", short: "战士", en: "Warrior", role: "tank", position: "MT" },
  darkknight: { full: "暗黑骑士", abbr: "暗", short: "黑骑", en: "Dark Knight", role: "tank", position: "MT" },
  gunbreaker: { full: "绝枪战士", abbr: "枪", short: "绝枪", en: "Gunbreaker", role: "tank", position: "ST" },
  whitemage: { full: "白魔法师", abbr: "白", short: "白魔", en: "White Mage", role: "healer", position: "H1" },
  scholar: { full: "学者", abbr: "学", short: "学者", en: "Scholar", role: "healer", position: "H2" },
  astrologian: { full: "占星术士", abbr: "占", short: "占星", en: "Astrologian", role: "healer", position: "H1" },
  sage: { full: "贤者", abbr: "贤", short: "贤者", en: "Sage", role: "healer", position: "H2" },
  monk: { full: "武僧", abbr: "僧", short: "武僧", en: "Monk", role: "dps", position: "D1", melee: true },
  dragoon: { full: "龙骑士", abbr: "龙", short: "龙骑", en: "Dragoon", role: "dps", position: "D1", melee: true },
  ninja: { full: "忍者", abbr: "忍", short: "忍者", en: "Ninja", role: "dps", position: "D1", melee: true },
  samurai: { full: "武士", abbr: "侍", short: "武士", en: "Samurai", role: "dps", position: "D1", melee: true },
  reaper: { full: "钐镰客", abbr: "镰", short: "镰刀", en: "Reaper", role: "dps", position: "D1", melee: true },
  viper: { full: "蝰蛇剑士", abbr: "蛇", short: "蝰蛇", en: "Viper", role: "dps", position: "D1", melee: true },
  bard: { full: "吟游诗人", abbr: "诗", short: "诗人", en: "Bard", role: "dps", position: "D3" },
  machinist: { full: "机工士", abbr: "机", short: "机工", en: "Machinist", role: "dps", position: "D3" },
  dancer: { full: "舞者", abbr: "舞", short: "舞者", en: "Dancer", role: "dps", position: "D3" },
  blackmage: { full: "黑魔法师", abbr: "黑", short: "黑魔", en: "Black Mage", role: "dps", position: "D4" },
  summoner: { full: "召唤师", abbr: "召", short: "召唤", en: "Summoner", role: "dps", position: "D4" },
  redmage: { full: "赤魔法师", abbr: "赤", short: "赤魔", en: "Red Mage", role: "dps", position: "D4" },
  pictomancer: { full: "绘灵法师", abbr: "绘", short: "画家", en: "Pictomancer", role: "dps", position: "D4" },
  bluemage: { full: "青魔法师", abbr: "青", short: "青魔", en: "Blue Mage", role: "dps", position: "" },
};
const JOB_ALIASES = {
  pld: "paladin", war: "warrior", drk: "darkknight", gnb: "gunbreaker", whm: "whitemage",
  sch: "scholar", ast: "astrologian", sge: "sage", mnk: "monk", drg: "dragoon", nin: "ninja",
  sam: "samurai", rpr: "reaper", vpr: "viper", brd: "bard", mch: "machinist", dnc: "dancer",
  blm: "blackmage", smn: "summoner", rdm: "redmage", pct: "pictomancer", blu: "bluemage",
  // 国服译名 / 两字短名（与后端 services/jobs.py 的 JOB_ALIASES 对齐）
  骑士: "paladin", 战士: "warrior", 暗黑骑士: "darkknight", 绝枪战士: "gunbreaker",
  白魔法师: "whitemage", 学者: "scholar", 占星术士: "astrologian", 贤者: "sage",
  武僧: "monk", 龙骑士: "dragoon", 忍者: "ninja", 武士: "samurai", 钐镰客: "reaper",
  蝰蛇剑士: "viper", 吟游诗人: "bard", 机工士: "machinist", 舞者: "dancer",
  黑魔法师: "blackmage", 召唤师: "summoner", 赤魔法师: "redmage", 绘灵法师: "pictomancer",
  青魔法师: "bluemage", 黑骑: "darkknight", 绝枪: "gunbreaker", 白魔: "whitemage",
  占星: "astrologian", 龙骑: "dragoon", 镰刀: "reaper", 蝰蛇: "viper", 诗人: "bard",
  机工: "machinist", 黑魔: "blackmage", 召唤: "summoner", 赤魔: "redmage", 画家: "pictomancer",
  青魔: "bluemage",
};
/** 新增身份下拉框的分组；value 用职业 key，提交时换成英文全名。 */
const JOB_GROUPS = [
  { label: "坦克", keys: ["paladin", "warrior", "darkknight", "gunbreaker"] },
  { label: "治疗", keys: ["whitemage", "scholar", "astrologian", "sage"] },
  { label: "近战", keys: ["monk", "dragoon", "ninja", "samurai", "reaper", "viper"] },
  { label: "远程物理", keys: ["bard", "machinist", "dancer"] },
  { label: "法系", keys: ["blackmage", "summoner", "redmage", "pictomancer"] },
  { label: "其他", keys: ["bluemage"] },
];
export function jobInfo(raw) {
  const compact = String(raw || "").trim().toLowerCase().replace(/[^a-z0-9\u4e00-\u9fff]/g, "");
  const key = JOB_ALIASES[compact] || compact;
  const hit = JOB_TABLE[key];
  if (hit) {
    return {
      key, full: hit.full, abbr: hit.abbr, short: hit.short, en: hit.en,
      role: hit.role, position: hit.position, melee: Boolean(hit.melee),
    };
  }
  const text = String(raw || "").trim();
  // 未知英文职业不直接回显到界面 / 提示：能识别成中文才显示原文，否则统一「未知职业」。
  const display = /[\u4e00-\u9fff]/.test(text) ? text : "未知职业";
  return {
    key: "", full: display, abbr: (display || "?").slice(0, 1), short: "",
    en: text, role: null, position: "", melee: false,
  };
}

/** 职责只由职业决定（前端不再提供可编辑的职责下拉框）。 */
export function roleOfJob(raw) {
  return jobInfo(raw).role || "unknown";
}

/**
 * 职业 → 默认位置（只是新增身份时的初始值，用户可改成任意位置，不做校验）。
 * 与后端 ``services/positions.py::default_position_for_job`` 保持同一口径：
 * 近战统一 D1（需要 D2 时手动指定），未知职业返回空串（交给后端按职责兜底）。
 * ``used`` 参数保留给调用方（批量 / 表单）避让逻辑，当前口径不依赖占用情况。
 */
export function defaultPositionForJob(raw) {
  const info = jobInfo(raw);
  if (!info.key) return "";
  return info.position || "";
}

/**
 * 职业 → 图标文件名（B2-B）。
 * 一个身份只对应一个职业：已知职业永远用该职业图标；未知职业返回空串，
 * 由 jobIconHTML 渲染中性的单图标，不再回退到后端的双色 / 三色多修图标。
 */
export function jobIconFile(raw) {
  const info = jobInfo(raw);
  return info.key && info.short ? `${info.short}.png` : "";
}

/** 该身份自己的职业图标：只认 identity.job / job_label，忽略后端 icon（双色 / 三色）。 */
export function identityIconFile(row) {
  const source = row && typeof row === "object" ? row : {};
  return jobIconFile(source.job || source.job_label || "");
}

/** 图标 URL；空文件名不拼路径，交给 jobIconHTML 画中性图标。 */
export function iconURL(file) {
  return file ? `${ICON_BASE}${encodeURIComponent(file)}` : "";
}

/** 未知职业的中性单图标（不出现双色_* / 三色）。 */
export function jobIconHTML(rowOrJob, className = "job-ico") {
  const file = rowOrJob && typeof rowOrJob === "object"
    ? identityIconFile(rowOrJob) : jobIconFile(rowOrJob);
  if (file) return `<img class="${className}" src="${iconURL(file)}" alt="">`;
  return `<span class="${className} job-ico-unknown" role="img"
    aria-label="未知职业" title="未知职业">?</span>`;
}

function dayIndex(dayOne, day) {
  const a = Date.parse(`${dayOne}T00:00:00`);
  const b = Date.parse(`${day}T00:00:00`);
  if (!Number.isFinite(a) || !Number.isFinite(b)) return 0;
  return Math.round((b - a) / 86_400_000);
}

function shiftDay(day, offset) {
  const base = new Date(`${day}T00:00:00`);
  base.setDate(base.getDate() + offset);
  const pad = (n) => String(n).padStart(2, "0");
  return `${base.getFullYear()}-${pad(base.getMonth() + 1)}-${pad(base.getDate())}`;
}

function roleLabel(role) {
  return { tank: "坦克", healer: "治疗", dps: "输出" }[role] || "—";
}

/* ------------------------------------------------------------ B2-A 身份（identity）兼容 */

/**
 * 后端 B2-A：名册一行 = 一个身份（roster_identity），同一角色可以有多行。
 * 新后端返回 `identity_id`；老后端只有 `character_id`。为兼容过渡期，
 * 也接受旧接口可能给出的行 `id`（没有身份字段时视为这一行的唯一键）。
 * 返回 Number 或 null；不抛异常，页面在完全没有身份字段时保持旧行为。
 */
export function identityIdOf(row) {
  if (!row || typeof row !== "object") return null;
  for (const field of ["identity_id", "id"]) {
    const value = row[field];
    if (value === null || value === undefined || value === "") continue;
    const number = Number(value);
    if (Number.isFinite(number)) return number;
  }
  return null;
}

/**
 * 真正的身份 ID：只认 `identity_id`。
 * 身份写接口（POST/PATCH/DELETE /roster/identities、tenure identity_id）只在后端
 * 明确给出 identity_id 时使用；`id` 只作为行键兜底，不能当身份写接口的 ID。
 */
export function trueIdentityIdOf(row) {
  if (!row || typeof row !== "object") return null;
  const value = row.identity_id;
  if (value === null || value === undefined || value === "") return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

/**
 * 成员唯一键：有身份 ID 用身份，否则退回角色 ID。
 * 前缀避免「身份 12」和「角色 12」互相误命中。
 */
export function memberKeyOf(row) {
  if (!row || typeof row !== "object") return "";
  const identity = identityIdOf(row);
  if (identity != null) return `identity:${identity}`;
  if (row.character_id == null || row.character_id === "") return "";
  const character = Number(row.character_id);
  return Number.isFinite(character) ? `character:${character}` : "";
}

/** 在 roster 里按身份优先、角色兜底找一行（时间线块 / 操作按钮共用）。 */
export function findRosterMember(roster, identityId = null, characterId = null) {
  const rows = Array.isArray(roster) ? roster : [];
  if (identityId != null && identityId !== "") {
    const wanted = String(identityId);
    const hit = rows.find((row) => String(identityIdOf(row)) === wanted);
    if (hit) return hit;
  }
  if (characterId != null && characterId !== "" && Number.isFinite(Number(characterId))) {
    const wanted = Number(characterId);
    return rows.find((row) => Number(row.character_id) === wanted) || null;
  }
  return null;
}

/* ------------------------------------------------------------ B2-A 展示名（名字 + 稳定后缀） */

/** 名字 + 区服：同一角色的多条身份归到一组。 */
function rosterGroupKey(row) {
  if (!row || typeof row !== "object") return "";
  return `${String(row.name || "").trim()}\u0000${String(row.server || "").trim()}`;
}

/**
 * 稳定展示名（0.5.0）：同一角色只显示纯名字，不再生成 `名字#1` / `名字#2` 后缀。
 * 名册按角色分组后，身份 / 分配差异由父子行和分配类型表达；时间线、警告、
 * 在队区间弹窗与删除确认共用同一份纯名字。
 *
 * 返回 Map：memberKeyOf(row) -> 展示名（时间线 item 有 identity_id，可直接命中）。
 */
export function identityDisplayNames(roster) {
  const groups = new Map();
  for (const row of Array.isArray(roster) ? roster : []) {
    if (!row || typeof row !== "object") continue;
    const key = rosterGroupKey(row);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(row);
  }
  const names = new Map();
  for (const rows of groups.values()) {
    for (const row of rows) {
      const base = String((row && row.name) || "").trim() || "—";
      const key = memberKeyOf(row);
      if (key && !names.has(key)) names.set(key, base);
    }
  }
  return names;
}

/** 从 identityDisplayNames 的结果里取一行的展示名；取不到退回纯名字。 */
export function displayNameOf(names, row) {
  const fallback = String((row && row.name) || "");
  if (!names || !row) return fallback;
  const key = memberKeyOf(row);
  if (key && names.has(key)) return names.get(key);
  const identity = trueIdentityIdOf(row);
  if (identity != null && names.has(`identity:${identity}`)) {
    return names.get(`identity:${identity}`);
  }
  return fallback;
}

/** 展示名 HTML：0.5.0 起只显示纯角色名，不再有 `#1/#2` 后缀。 */
export function displayNameHTML(name) {
  return esc(String(name || ""));
}

/** 同一「名字 + 区服」的身份数（>1 才需要后缀 / 删除提示）。 */
function identityCountFor(roster, row) {
  const key = rosterGroupKey(row);
  if (!key) return 1;
  let count = 0;
  for (const other of Array.isArray(roster) ? roster : []) {
    if (rosterGroupKey(other) === key) count += 1;
  }
  return count;
}

/* ------------------------------------------------------------ B2-A 推断位置 / 身份图标 */

/** 手动改过位置的 identity id：即使后端仍返回 position_inferred，也不再显示推断徽标。 */
const manuallyEditedPositions = new Set();

function positionInferredVisible(row) {
  if (!row || row.position_inferred !== true) return false;
  const identity = trueIdentityIdOf(row);
  return identity == null || !manuallyEditedPositions.has(identity);
}

/** 推断位置的小徽标：`位置为默认推断，可修改`（悬停 / aria-label）。 */
function positionInferredBadge(row) {
  if (!positionInferredVisible(row)) return "";
  return `<span class="badge inferred" data-tip="位置为默认推断，可修改"
    aria-label="位置为默认推断，可修改">推断</span>`;
}

/** 该身份自己的职业：一个身份只对应一个职业；不再合并角色历史职业。 */
function identityJobInfos(row) {
  const own = jobInfo((row && (row.job || row.job_label)) || "");
  if (own.key) return [own];
  const fallback = jobList(row)[0];
  return fallback ? [jobInfo(fallback)] : [];
}

/** 取第一个「真正出现在对象上」的字段（null 也算出现：null = 该端不限）。 */
function firstOwnField(source, names) {
  for (const name of names) {
    if (Object.prototype.hasOwnProperty.call(source, name)) {
      return { present: true, value: source[name] };
    }
  }
  return { present: false, value: undefined };
}

/**
 * 时间线块的「真实在队区间」。
 *
 * 后端 B2-A：绘图用的 `start` / `end` 是**裁剪后的显示区间**；真实区间在
 * `start_on` / `end_on`（`actual_start` / `actual_end` 是同一值的别名）。
 * `display_start` / `display_end` 是当前后端对裁剪后 `start` / `end` 的显式别名，
 * 这里只作为没有 raw 字段的旧响应兜底，避免把裁剪值误当成真实区间。
 *
 * 同一位置同一角色多个身份时，后端只在「A 的最后一天 == B 的入队日」时把 A 的
 * 显示 end 裁到前一天；悬停提示必须用真实区间，否则 A 会显示成到 B 的入队日。
 *
 * 注意：raw 字段为 null 表示该端不限（最初 / 至今），不能再退回裁剪后的 start/end。
 */
export function timelineTooltipRange(item) {
  const source = item && typeof item === "object" ? item : {};
  const startField = firstOwnField(source, ["start_on", "actual_start", "display_start"]);
  const endField = firstOwnField(source, ["end_on", "actual_end", "display_end"]);
  const start = startField.present ? startField.value : source.start;
  const end = endField.present ? endField.value : source.end;
  const openEnd = end == null || end === "";
  return {
    start: start == null ? "" : String(start),
    end: end == null ? "" : String(end),
    openStart: start == null || start === "",
    openEnd,
    // 新后端 open=true 与 end_on=null 同义；老后端没有 raw 字段时沿用 open。
    open: openEnd || source.open === true,
    hasRawRange: startField.present || endField.present,
  };
}

/**
 * 3 人以上并块的真实区间：优先用 cluster 自己的 raw 字段；没有就聚合成员条目的
 * start_on / end_on，保证悬停不会只显示被裁剪后的 cluster.start/end。
 */
export function timelineClusterRange(cluster) {
  const direct = timelineTooltipRange(cluster);
  const members = (cluster && cluster.items) || [];
  if (direct.hasRawRange || !members.length) return direct;
  const ranges = members
    .map((member) => timelineTooltipRange(member))
    .filter((range) => range.hasRawRange);
  // 后端的 cluster.items 只有 identity_id / name / color 时不带原始日期；
  // 此时只能回退到 cluster 的 start / end，不要显示成「最初 → 至今」。
  if (!ranges.length) return direct;
  let start = "";
  let end = "";
  let openEnd = false;
  for (const range of ranges) {
    if (range.start && (!start || range.start < start)) start = range.start;
    if (range.openEnd) openEnd = true;
    if (range.end && (!end || range.end > end)) end = range.end;
  }
  return {
    start,
    end: openEnd ? "" : end,
    openStart: !start,
    openEnd,
    open: openEnd,
    hasRawRange: true,
  };
}

/* ------------------------------------------------------------ 过滤器状态 */

let rosterFilter = { project: null, q: "", position: "", job: "" };
let timelineZoom = 1;
let timelineResizeObserver = null;

/* ------------------------------------------------------------ P0 名单分配 */

/**
 * P0 名单分配（正式 / 试用 / 替补 / 小号）。
 *
 * 后端接口尚未完成时也可能返回老名册形状，所以这里全部按可选字段处理：
 * - 行上直接带 `assignment_kind` / `assignmentKind` / `kind`；
 * - 行上带 `assignments`（数组）或 `assignment`（对象）；
 * - 或者页面另外请求 `/assignments` 得到独立列表，再按 identity_id / character_id 关联。
 */
const ASSIGNMENT_KINDS = {
  formal: { label: "正式", cls: "formal" },
  trial: { label: "试用", cls: "trial" },
  substitute: { label: "替补", cls: "sub" },
  alt: { label: "小号", cls: "alt" },
};
const ASSIGNMENT_KIND_ALIASES = {
  formal: "formal", regular: "formal", core: "formal", main: "formal", official: "formal",
  正式: "formal", 常驻: "formal", 常驻队员: "formal",
  trial: "trial", probation: "trial", probationary: "trial", trial_period: "trial",
  试用: "trial", 试用期: "trial",
  substitute: "substitute", sub: "substitute", backup: "substitute", reserve: "substitute",
  bench: "substitute", replacement: "substitute",
  替补: "substitute",
  alt: "alt", alternate: "alt", alt_character: "alt", twink: "alt", altaccount: "alt",
  alt_account: "alt", 小号: "alt", 小號: "alt",
};

/** 把后端 / 中文 / 常见别名统一成 formal / trial / substitute / alt。 */
export function normalizeAssignmentKind(value) {
  const raw = String(value ?? "").trim();
  if (!raw) return "";
  const key = raw.toLowerCase().replace(/[\s-]+/g, "_");
  return ASSIGNMENT_KIND_ALIASES[key] || ASSIGNMENT_KIND_ALIASES[raw] || "";
}

export function assignmentKindLabel(value) {
  const kind = normalizeAssignmentKind(value);
  return kind ? ASSIGNMENT_KINDS[kind].label : String(value ?? "").trim();
}

/** 前端 formal 对应后端的 regular；其它类型同名。 */
export function assignmentApiKind(value) {
  const kind = normalizeAssignmentKind(value);
  return kind === "formal" ? "regular" : (kind || "regular");
}

function assignmentKindClass(value) {
  const kind = normalizeAssignmentKind(value);
  return kind ? ASSIGNMENT_KINDS[kind].cls : "";
}

/** 从名册行 / 班次行 / 分配行里尽力读出名单类型；未知值返回空串。 */
export function assignmentKindOf(source) {
  if (!source || typeof source !== "object") return "";
  for (const key of ["assignment_kind", "assignmentKind", "assignment_type",
    "assignment_kind_label", "assignmentKindLabel"]) {
    const kind = normalizeAssignmentKind(source[key]);
    if (kind) return kind;
  }
  for (const key of ["assignment", "current_assignment"]) {
    const nested = source[key];
    if (nested && typeof nested === "object") {
      const kind = assignmentKindOf(nested);
      if (kind) return kind;
    }
  }
  if (Array.isArray(source.assignments) && source.assignments.length) {
    const rows = source.assignments.filter((row) => row && typeof row === "object");
    const active = rows.filter((row) => assignmentActiveOn(row, todayIso()));
    const pool = (active.length ? active : rows).slice().sort((a, b) => {
      const sa = assignmentStartDay(a);
      const sb = assignmentStartDay(b);
      if (sa !== sb) return sa < sb ? 1 : -1;
      return Number(b.id || 0) - Number(a.id || 0);
    });
    const kind = pool[0] ? assignmentKindOf(pool[0]) : "";
    if (kind) return kind;
  }
  // 只有明确是分配类型时才接受裸 kind，避免把班次的 extra / canceled 当成名单类型。
  return normalizeAssignmentKind(source.kind);
}

function assignmentBadgeHTML(source, extraClass = "") {
  const kind = typeof source === "string" ? normalizeAssignmentKind(source) : assignmentKindOf(source);
  if (!kind) return "";
  const meta = ASSIGNMENT_KINDS[kind];
  const extra = extraClass ? ` ${extraClass}` : "";
  return `<span class="badge assn-${meta.cls}${extra}" data-assignment-kind="${esc(kind)}"
    data-tip="名单分配：${esc(meta.label)}">${esc(meta.label)}</span>`;
}

function listFromPayload(value) {
  if (Array.isArray(value)) return value;
  if (!value || typeof value !== "object") return [];
  for (const key of ["assignments", "items", "rows", "data"]) {
    if (Array.isArray(value[key])) return value[key];
    if (value[key] && typeof value[key] === "object") {
      const nested = listFromPayload(value[key]);
      if (nested.length) return nested;
    }
  }
  return [];
}

/** 兼容裸数组 / `{assignments}` / `{items}` / `{data:{items}}`。 */
export function normalizeAssignments(payload) {
  return listFromPayload(payload).filter((row) => row && typeof row === "object");
}

function todayIso(now = new Date()) {
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
}

function toIsoDay(value) {
  if (value == null || value === "") return "";
  if (typeof value === "number" && Number.isFinite(value)) return todayIso(new Date(value));
  const text = String(value).trim();
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(text);
  return match ? `${match[1]}-${match[2]}-${match[3]}` : "";
}

function assignmentStartDay(assignment) {
  for (const key of ["starts_on", "start_on", "start_date", "starts_at", "start", "week_start"]) {
    const value = toIsoDay(assignment && assignment[key]);
    if (value) return value;
  }
  return "";
}

function assignmentEndDay(assignment) {
  for (const key of ["ends_on", "end_on", "end_date", "ends_at", "end", "week_end"]) {
    const value = toIsoDay(assignment && assignment[key]);
    if (value) return value;
  }
  const start = assignmentStartDay(assignment);
  if (start && assignment && assignment.week_start) {
    const date = new Date(`${start}T00:00:00`);
    if (Number.isFinite(date.getTime())) {
      return todayIso(new Date(date.getFullYear(), date.getMonth(), date.getDate() + 6));
    }
  }
  return "";
}

function assignmentInactive(assignment) {
  const row = assignment || {};
  if (row.active === false || row.active === 0 || row.enabled === false
      || row.is_active === false || row.disabled === true) return true;
  if (row.deleted_at != null && row.deleted_at !== "") return true;
  const status = String(row.status || "").trim().toLowerCase();
  return ["inactive", "ended", "expired", "canceled", "cancelled", "deleted"].includes(status);
}

/** 某条分配在指定日期是否生效（开始 / 结束都含当天；缺省 = 不限）。 */
export function assignmentActiveOn(assignment, dateIso = todayIso()) {
  if (!assignment || typeof assignment !== "object" || assignmentInactive(assignment)) return false;
  const start = assignmentStartDay(assignment);
  const end = assignmentEndDay(assignment);
  const day = toIsoDay(dateIso) || todayIso();
  if (start && start > day) return false;
  if (end && end < day) return false;
  return true;
}

function assignmentIdentityId(assignment) {
  const row = assignment || {};
  for (const value of [row.identity_id, row.identityId,
    row.identity && typeof row.identity === "object" ? row.identity.id : null]) {
    if (value != null && value !== "") return value;
  }
  return null;
}

function assignmentCharacterId(assignment) {
  const row = assignment || {};
  for (const value of [row.character_id, row.characterId,
    row.character && typeof row.character === "object" ? row.character.id : null]) {
    if (value != null && value !== "") return value;
  }
  return null;
}

/** 冲突按“归属角色”判断；没有 owner 时退回被分配角色 / 身份。 */
function assignmentOwnerKey(assignment) {
  const row = assignment || {};
  for (const key of ["owner_character_id", "owner_characterId"]) {
    if (row[key] != null && row[key] !== "") return `character:${row[key]}`;
  }
  const character = assignmentCharacterId(row);
  if (character != null && character !== "") return `character:${character}`;
  const identity = assignmentIdentityId(row);
  if (identity != null && identity !== "") return `identity:${identity}`;
  return "";
}

function assignmentDisplayName(assignment) {
  const row = assignment || {};
  const nested = (row.identity && typeof row.identity === "object" && row.identity.name)
    || (row.character && typeof row.character === "object" && row.character.name) || "";
  return String(row.identity_label || row.display_name || row.name || row.character_name
    || nested || row.label || "").trim();
}

function assignmentMatchesRow(assignment, row) {
  if (!assignment || !row) return false;
  const identity = trueIdentityIdOf(row);
  const character = row.character_id;
  const aIdentity = assignmentIdentityId(assignment);
  const aCharacter = assignmentCharacterId(assignment);
  if (identity != null && aIdentity != null && aIdentity !== "") {
    return Number(aIdentity) === Number(identity);
  }
  if (character != null && character !== "" && aCharacter != null && aCharacter !== "") {
    return Number(aCharacter) === Number(character);
  }
  return false;
}

/** 当前生效的分配（同身份多条时取开始日期最晚 / id 最大的一条）。 */
export function activeAssignmentForRow(assignments, row, dateIso = todayIso()) {
  const rows = normalizeAssignments(assignments).filter((item) =>
    assignmentMatchesRow(item, row) && assignmentActiveOn(item, dateIso));
  rows.sort((a, b) => {
    const sa = assignmentStartDay(a);
    const sb = assignmentStartDay(b);
    if (sa !== sb) return sa < sb ? 1 : -1;
    return Number(b.id || 0) - Number(a.id || 0);
  });
  return rows[0] || null;
}

/**
 * 名册行 / 时间线块的有效名单类型：行内字段优先，其次独立 assignments 列表。
 * 返回 formal / trial / substitute / alt，取不到返回空串。
 */
export function rosterAssignmentKind(row, assignments = [], dateIso = todayIso()) {
  const direct = assignmentKindOf(row);
  if (direct) return direct;
  const match = activeAssignmentForRow(assignments, row, dateIso);
  return match ? assignmentKindOf(match) : "";
}

/* ------------------------------------------------------------ 分配时间轴 / 数据质量 */

/** 项目设置 `timeline_overlap_days` 的默认值：同一泳道允许 1 天重叠。 */
export const TIMELINE_OVERLAP_DEFAULT = 1;

/** 设置值收敛到 0..30 的整数；非法值回退默认 1。 */
export function normalizeOverlapDays(value) {
  if (value == null || value === "") return TIMELINE_OVERLAP_DEFAULT;
  const number = Number(value);
  if (!Number.isFinite(number)) return TIMELINE_OVERLAP_DEFAULT;
  return Math.max(0, Math.min(30, Math.round(number)));
}

/**
 * 读取项目的时间轴重叠阈值：项目 prefs 优先；后端还没上线该字段时，
 * 退回模块内内存缓存（设置页保存失败时也会写这里），最后回退默认 1。
 * AstrBot 视图沙箱无 LocalStorage，统一用内存 Map（刷新后不保留）。
 */
const overlapDaysMemory = new Map();

export function getProjectOverlapDays(prefs, projectId = "") {
  if (prefs && prefs.timeline_overlap_days != null
      && Number.isFinite(Number(prefs.timeline_overlap_days))) {
    return normalizeOverlapDays(prefs.timeline_overlap_days);
  }
  const saved = overlapDaysMemory.get(String(projectId));
  if (saved != null && saved !== "") return normalizeOverlapDays(saved);
  return TIMELINE_OVERLAP_DEFAULT;
}

/** 后端未支持该 prefs 字段时，把阈值保存在内存里，至少本次会话内生效。 */
export function rememberOverlapDays(projectId, value) {
  const normalized = normalizeOverlapDays(value);
  overlapDaysMemory.set(String(projectId), String(normalized));
  return normalized;
}

/**
 * 每条分配的稳定「随机」颜色：同一个 assignment id 永远得到同一个色相。
 * 用黄金角（137.508°）离散整数 id，避免顺序 id 在 FNV 低比特 / 取模后挤成两三个色相；
 * 非数字 id 用 FNV-1a 强散列再映射到色相，仍然保持同一条分配永远同色。
 */
const GOLDEN_ANGLE = 137.508;
export function assignmentColor(assignment) {
  const row = assignment || {};
  const rawId = row.id ?? row.assignment_id;
  const numeric = rawId == null || rawId === "" ? NaN : Number(rawId);
  let hue;
  if (Number.isFinite(numeric)) {
    hue = ((numeric * GOLDEN_ANGLE) % 360 + 360) % 360;
  } else {
    const key = `key:${assignmentIdentityId(row)}:${assignmentStartDay(row)}:${assignmentKindOf(row)}`;
    let hash = 2166136261;
    for (const ch of String(key)) {
      hash ^= ch.charCodeAt(0);
      hash = Math.imul(hash, 16777619);
    }
    hue = ((hash >>> 0) / 4294967296) * 360;
  }
  return `hsl(${hue.toFixed(2)} 62% 62%)`;
}

function dayNumber(iso) {
  const [year, month, day] = String(iso || "").split("-").map(Number);
  if (!year || !month || !day) return NaN;
  return Date.UTC(year, month - 1, day) / 86_400_000;
}

function inclusiveDays(startIso, endIso) {
  const start = dayNumber(startIso);
  const end = dayNumber(endIso);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) return 0;
  return Math.round(end - start) + 1;
}

function gapDays(endIso, startIso) {
  const end = dayNumber(endIso);
  const start = dayNumber(startIso);
  if (!Number.isFinite(end) || !Number.isFinite(start) || start <= end) return 0;
  return Math.round(start - end) - 1;
}

/**
 * 同一位置的泳道拆分（0.6）：
 * - 不重叠（或只隔开）→ 同一条泳道，整条分配一个普通段；
 * - 重叠天数 <= 阈值 → 仍同一条泳道，但按**区间并集**切段：每个日期区间只画
 *   一个段，1 条分配生效 = 普通段，2 条以上 = 单个斜纹重叠段（悬停提示全部
 *   名字与各自区间）；前一条普通段在重叠开始前一天结束，不重复覆盖；
 * - 只要与泳道里任意一条重叠超过阈值 → 新泳道，不产生重叠段。
 *
 * 返回值：每条泳道带 `items`（原始条目，`striped` 恒为 false）与 `segments`
 * （按日期顺序展开、互不重叠的段，段上带 `kind: "normal" | "overlap"`）；
 * 每个 item 自己也有 `segments`（重叠段只列其它分配的名字），便于冒烟断言。
 */
function assignmentItemName(item) {
  const row = item || {};
  return String(row.name || row.display_name || row.identity_label || row.character_name || "").trim();
}

/** 新条目与泳道内已有条目的实际重叠区间（按日期合并），只用于并道 / 拆道判定。 */
function laneOverlapSegments(item, lane) {
  const raw = [];
  for (const other of lane.items || []) {
    const start = item.start > other.start ? item.start : other.start;
    const end = item.end < other.end ? item.end : other.end;
    if (start > end) continue;
    const days = inclusiveDays(start, end);
    if (days <= 0) continue;
    raw.push({
      start, end, days,
      names: [assignmentItemName(other)].filter(Boolean),
    });
  }
  raw.sort((a, b) => (a.start < b.start ? -1 : a.start > b.start ? 1
    : a.end < b.end ? -1 : a.end > b.end ? 1 : 0));
  const merged = [];
  for (const range of raw) {
    const last = merged[merged.length - 1];
    if (last && dayNumber(range.start) <= dayNumber(last.end) + 1) {
      if (range.end > last.end) last.end = range.end;
      for (const name of range.names) {
        if (!last.names.includes(name)) last.names.push(name);
      }
      last.days = inclusiveDays(last.start, last.end);
      continue;
    }
    merged.push({ start: range.start, end: range.end, days: range.days,
      names: [...range.names] });
  }
  return merged;
}

/** 日序号 → YYYY-MM-DD（用 UTC，避免本地夏令时让日期偏移一天）。 */
function isoFromDayNumber(number) {
  const date = new Date(number * 86_400_000);
  const pad = (value) => String(value).padStart(2, "0");
  return `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(date.getUTCDate())}`;
}

/**
 * 重叠段是**整条泳道**一起切的，不按「后一条分配」重复叠加：
 * 先收集泳道里所有开始 / 结束次日作为边界，再逐个区间统计同时生效的分配数。
 * - 只有 1 条生效 → 普通段（带 item，颜色 / 名字仍来自该分配）；
 * - 2 条以上 → 一个重叠段（带 items / names），斜纹只画一次，不再让前一条
 *   普通段继续覆盖重叠日期，也不会出现两条重叠块互相盖住。
 */
function intervalSegmentsForItems(items) {
  const valid = (items || []).filter((item) => item
    && Number.isFinite(dayNumber(item.start)) && Number.isFinite(dayNumber(item.end))
    && item.start <= item.end);
  if (!valid.length) return [];
  const boundaries = new Set();
  for (const item of valid) {
    boundaries.add(dayNumber(item.start));
    boundaries.add(dayNumber(item.end) + 1);
  }
  const numbers = [...boundaries].sort((a, b) => a - b);
  const segments = [];
  for (let index = 0; index < numbers.length - 1; index += 1) {
    const startNumber = numbers[index];
    const endNumber = numbers[index + 1] - 1;
    if (endNumber < startNumber) continue;
    const active = valid.filter((item) =>
      dayNumber(item.start) <= startNumber && dayNumber(item.end) >= startNumber);
    if (!active.length) continue;
    const start = isoFromDayNumber(startNumber);
    const end = isoFromDayNumber(endNumber);
    if (active.length === 1) {
      segments.push({ start, end, kind: "normal", item: active[0] });
      continue;
    }
    const names = [...new Set(active.map(assignmentItemName).filter(Boolean))];
    segments.push({ start, end, kind: "overlap", items: active, names });
  }
  return segments;
}

/** 某个分配在泳道段里的视角：普通段 / 重叠段（重叠段只带其它分配的名字）。 */
function assignmentSegmentsForLane(segments, item) {
  const own = assignmentItemName(item);
  const result = [];
  for (const segment of segments || []) {
    if (segment.kind === "normal") {
      if (segment.item === item) {
        result.push({ start: segment.start, end: segment.end, kind: "normal" });
      }
      continue;
    }
    if (Array.isArray(segment.items) && segment.items.includes(item)) {
      const names = [...new Set((segment.names || []).filter((name) => name && name !== own))];
      result.push({
        start: segment.start, end: segment.end, kind: "overlap", overlap_names: names,
      });
    }
  }
  return result.length ? result : [{ start: item.start, end: item.end, kind: "normal" }];
}

export function buildAssignmentLanes(items, overlapDays = TIMELINE_OVERLAP_DEFAULT) {
  const clip = normalizeOverlapDays(overlapDays);
  const lanes = [];
  // 第一步：按阈值决定并道 / 拆道。超过阈值的重叠仍走独立泳道。
  for (const item of items || []) {
    let target = null;
    for (const lane of lanes) {
      const laneOverlaps = laneOverlapSegments(item, lane);
      if (!laneOverlaps.length) { target = lane; break; }
      if (laneOverlaps.every((range) => range.days <= clip)) { target = lane; break; }
    }
    if (!target) {
      target = { index: lanes.length, start: item.start, end: item.end, items: [], segments: [] };
      lanes.push(target);
    }
    item.striped = false;
    target.items.push(item);
    if (item.start < target.start) target.start = item.start;
    if (item.end > target.end) target.end = item.end;
  }
  // 第二步：整条泳道按区间统一切段，保证每个重叠区间只画一次。
  for (const lane of lanes) {
    lane.segments = intervalSegmentsForItems(lane.items);
    for (const item of lane.items) {
      item.segments = assignmentSegmentsForLane(lane.segments, item);
    }
  }
  return lanes;
}

/**
 * 名册时间线（分配口径）：
 * 一条 allocation = 一个块；只按分配的开始 / 结束日期绘制，不再使用在队区间。
 * 块内容只保留职业图标 + 角色名，颜色来自 assignmentColor（同一条分配永远同色）。
 * 没有分配数据时返回 null，调用方回退到旧的在队时间线，避免老项目空白。
 */
export function buildAssignmentTimeline(timeline, roster = [], assignments = [],
  overlapDays = TIMELINE_OVERLAP_DEFAULT) {
  const list = normalizeAssignments(assignments).filter((row) => !assignmentInactive(row));
  if (!list.length) return null;
  const today = toIsoDay(timeline && timeline.today) || todayIso();
  let dayOne = toIsoDay(timeline && timeline.day_one);
  if (!dayOne) {
    const starts = list.map(assignmentStartDay).filter(Boolean).sort();
    dayOne = starts[0] || today;
  }
  if (dayOne > today) dayOne = today;
  const clip = normalizeOverlapDays(overlapDays);
  const displayNames = identityDisplayNames(roster);
  const rows = POSITION_ORDER.map((position) => {
    const items = [];
    for (const assignment of list) {
      const identity = assignmentIdentityId(assignment);
      const character = assignmentCharacterId(assignment);
      const member = findRosterMember(roster, identity, character);
      const ownerPosition = String(assignment.position || (member && member.position) || "");
      if (ownerPosition !== position) continue;
      const rawStart = assignmentStartDay(assignment);
      const rawEnd = assignmentEndDay(assignment);
      const start = rawStart && rawStart > dayOne ? rawStart : dayOne;
      const end = rawEnd && rawEnd < today ? rawEnd : today;
      if (start > today || end < dayOne || start > end) continue;
      const name = displayNameOf(displayNames, member || assignment)
        || assignmentDisplayName(assignment) || "—";
      const job = (assignment && (assignment.job || assignment.job_label))
        || (member && (member.job || member.job_label)) || "";
      const rangeText = `${rawStart || "最初"} → ${rawEnd || "至今"}`;
      const jobText = job ? ` · ${job}` : "";
      const server = String((member && member.server) || assignment.server || "").trim();
      items.push({
        id: assignment.id == null ? null : assignment.id,
        assignment_id: assignment.id == null ? null : assignment.id,
        identity_id: identity,
        character_id: character,
        name,
        server,
        job,
        position,
        start,
        end,
        start_on: rawStart,
        end_on: rawEnd,
        open: !rawEnd,
        color: assignmentColor(assignment),
        striped: false,
        tooltip: `${position} · ${nameWithServer(name, server)}${jobText}\n分配：${rangeText}`,
      });
    }
    items.sort((a, b) => (a.start < b.start ? -1 : a.start > b.start ? 1
      : Number(a.assignment_id || 0) - Number(b.assignment_id || 0)));
    return { position, lanes: buildAssignmentLanes(items, clip) };
  });
  return {
    day_one: dayOne,
    today,
    rows,
    assignment_based: true,
    overlap_days: clip,
  };
}

/** 没有分配数据时的空时间轴：仍保持 8 行位置，但不再回退到在队区间。 */
export function emptyAssignmentTimeline(timeline, overlapDays = TIMELINE_OVERLAP_DEFAULT) {
  const today = toIsoDay(timeline && timeline.today) || todayIso();
  const dayOne = toIsoDay(timeline && timeline.day_one) || today;
  return {
    day_one: dayOne,
    today,
    rows: POSITION_ORDER.map((position) => ({ position, lanes: [] })),
    assignment_based: true,
    overlap_days: normalizeOverlapDays(overlapDays),
    empty: true,
  };
}

function assignmentLabelFor(assignment, roster, displayNames) {
  const identity = assignmentIdentityId(assignment);
  const character = assignmentCharacterId(assignment);
  const member = findRosterMember(roster, identity, character);
  // 质量提示按角色称呼，不使用 identity 的 #1/#2 后缀（0.5.0 已移除后缀）。
  const raw = (member && member.name)
    || (assignment && assignment.name)
    || assignmentDisplayName(assignment)
    || (character != null ? `角色 ${character}` : "同一角色");
  // 后端 identity_label 可能带「名字 · 职业 · 位置」或历史 #1 后缀；警告只要角色名。
  const name = String(raw).split(" · ")[0].replace(/#\d+/g, "").trim();
  const server = String((member && member.server) || (assignment && assignment.server) || "").trim();
  return name ? nameWithServer(name, server) : "同一角色";
}

/**
 * 非阻塞数据质量提示（名册 / 排班共用）：
 * - 正式分配超过 8 人；
 * - 同一角色有多条生效分配；
 * - 同一身份的相邻分配重叠 / 间隔超过时间轴并道阈值。
 * 返回 [{ code, text }]；空数组 = 没有提示。
 */
export function assignmentQualityWarnings(assignments, roster = [],
  overlapDays = TIMELINE_OVERLAP_DEFAULT, now = new Date()) {
  const list = normalizeAssignments(assignments).filter((row) => !assignmentInactive(row));
  if (!list.length) return [];
  const clip = normalizeOverlapDays(overlapDays);
  const today = todayIso(now);
  const active = list.filter((row) => assignmentActiveOn(row, today));
  const displayNames = identityDisplayNames(roster);
  const warnings = [];

  const formal = active.filter((row) => assignmentKindOf(row) === "formal");
  if (formal.length > POSITION_ORDER.length) {
    warnings.push({
      code: "regular-over",
      text: `正式名单 ${formal.length} 人，超过 ${POSITION_ORDER.length} 人满编`,
    });
  }

  const byCharacter = new Map();
  for (const row of active) {
    const character = assignmentCharacterId(row);
    if (character == null || character === "") continue;
    const key = String(character);
    if (!byCharacter.has(key)) byCharacter.set(key, []);
    byCharacter.get(key).push(row);
  }
  for (const group of byCharacter.values()) {
    if (group.length <= 1) continue;
    const kinds = [...new Set(group.map((row) => assignmentKindLabel(assignmentKindOf(row))
      || "未分类"))].join(" / ");
    warnings.push({
      code: "duplicate-active",
      text: `${assignmentLabelFor(group[0], roster, displayNames)} 有 ${group.length} 条生效分配（${kinds}）`,
    });
  }

  const byIdentity = new Map();
  for (const row of list) {
    const identity = assignmentIdentityId(row);
    const character = assignmentCharacterId(row);
    const key = identity != null && identity !== "" ? `identity:${identity}`
      : character != null && character !== "" ? `character:${character}` : "";
    if (!key) continue;
    if (!byIdentity.has(key)) byIdentity.set(key, []);
    byIdentity.get(key).push(row);
  }
  for (const group of byIdentity.values()) {
    const sorted = group.slice().sort((a, b) => {
      const sa = assignmentStartDay(a);
      const sb = assignmentStartDay(b);
      return sa < sb ? -1 : sa > sb ? 1 : Number(a.id || 0) - Number(b.id || 0);
    });
    for (let index = 1; index < sorted.length; index += 1) {
      const previousEnd = assignmentEndDay(sorted[index - 1]);
      const nextStart = assignmentStartDay(sorted[index]);
      if (!previousEnd || !nextStart) continue;
      const label = assignmentLabelFor(sorted[index], roster, displayNames);
      if (nextStart <= previousEnd) {
        const overlap = inclusiveDays(nextStart, previousEnd);
        if (overlap > clip) {
          warnings.push({
            code: "assignment-overlap",
            text: `${label} 的分配区间重叠 ${overlap} 天，超过时间轴阈值 ${clip} 天`,
          });
        }
      } else {
        const gap = gapDays(previousEnd, nextStart);
        if (gap > clip) {
          warnings.push({
            code: "assignment-gap",
            text: `${label} 的分配区间间隔 ${gap} 天，超过时间轴阈值 ${clip} 天`,
          });
        }
      }
    }
  }
  return warnings.slice(0, 12);
}

/** 数据质量提示 DOM（纯字符串，non-blocking）；exported 给冒烟脚本断言。 */
export function qualityWarningsHTML(warnings, className = "") {
  const list = (Array.isArray(warnings) ? warnings : []).filter((row) => row && row.text);
  if (!list.length) return "";
  return `<div class="quality-warn${className ? ` ${esc(className)}` : ""}" role="status">
    <div class="quality-warn-head"><b>数据质量提示</b>
      <span class="muted sm">不影响操作</span></div>
    <ul>${list.map((row) => `<li>${esc(row.text)}</li>`).join("")}</ul>
  </div>`;
}

/** 名册头部四项计数：按生效分配的身份去重（同身份同类型只算一次）。 */
function activeAssignmentCounts(assignments, roster) {
  const counts = { regular: 0, substitute: 0, alt: 0, trial: 0 };
  const active = (assignments || []).filter((row) => assignmentActiveOn(row, todayIso()));
  if (active.length) {
    const seen = new Set();
    for (const row of active) {
      const kind = assignmentKindOf(row);
      if (!kind || counts[kind] == null) continue;
      const target = assignmentIdentityId(row) ?? assignmentCharacterId(row) ?? row.id;
      const key = `${kind}:${target}`;
      if (seen.has(key)) continue;
      seen.add(key);
      counts[kind] += 1;
    }
    return counts;
  }
  counts.regular = roster.filter((row) => row && row.in_team).length;
  return counts;
}


/* beta4-B1：时间轴收起状态为模块内缓存（沙箱无 LocalStorage），本次会话有效。 */
const TIMELINE_LABEL_WIDTH = 62; // 位置列 56px + 与图表的 6px 间距
let timelineCollapsedCache = null;

export function readTimelineCollapsed() {
  if (timelineCollapsedCache != null) return timelineCollapsedCache;
  timelineCollapsedCache = false; // AstrBot 视图沙箱无 LocalStorage，仅本次会话记住
  return timelineCollapsedCache;
}

export function setTimelineCollapsed(collapsed) {
  timelineCollapsedCache = Boolean(collapsed);
}

/** 收起后的一行摘要：`时间轴已收起 · Day1 2026-10-30 → 今天`。 */
export function timelineCollapsedSummary(data) {
  if (!data || !data.day_one) return "时间轴已收起 · 暂无时间线";
  return `时间轴已收起 · Day1 ${data.day_one} → 今天`;
}

/* ------------------------------------------------------------ 入口 */

export async function renderRosterPage(el, project, me) {
  // 分配接口 / prefs 都可能还没上线（404/405 / 旧后端），失败时按空数据降级。
  const [roster, timeline, assignmentPayload, prefs] = await Promise.all([
    api.roster(project.id),
    api.timeline(project.id).catch(() => null),
    api.assignments(project.id).catch(() => null),
    api.prefs(project.id).catch(() => null),
  ]);
  let assignments = normalizeAssignments(assignmentPayload);
  if (!assignments.length) {
    // 旧后端 / 分配接口缺失时，名册行本身就带 starts_on / ends_on / kind，
    // 直接当作 assignment 使用，时间轴仍然是分配口径而不是在队区间口径。
    assignments = roster.map((row) => ({
      ...row,
      id: row.assignment_id ?? row.identity_id ?? row.id,
      starts_on: row.starts_on || row.joined_on || "",
      ends_on: row.ends_on ?? (row.left_on ? shiftDay(String(row.left_on).slice(0, 10), -1) : null),
    })).filter((row) => row.starts_on);
  }
  const overlapDays = getProjectOverlapDays(prefs, project.id);
  const assignmentTimeline = buildAssignmentTimeline(timeline, roster, assignments, overlapDays);
  // 时间轴只按分配绘制；没有分配时保留 8 行空轨道并提示，不回退到在队区间。
  const timelineView = assignmentTimeline || emptyAssignmentTimeline(timeline, overlapDays);
  const noAssignments = !assignmentTimeline;
  const canEdit = !!me && !project.read_only && !project.archived;
  if (rosterFilter.project !== project.id) {
    rosterFilter = { project: project.id, q: "", position: "", job: "" };
  }

  const jobSet = new Map();
  for (const row of roster) {
    for (const info of identityJobInfos(row)) {
      if (!jobSet.has(info.full)) jobSet.set(info.full, info.full);
    }
  }
  const jobOptions = [...jobSet.keys()].sort((a, b) => a.localeCompare(b, "zh"));
  // 阵容取每个角色的当前生效分配，避免同一角色的历史分配挤占同一位置。
  const characterGroups = rosterCharacterGroups(roster, assignments);
  const lineup = lineupSlots(characterGroups.map((group) => group.current).filter(Boolean));
  const displayNames = identityDisplayNames(roster);
  const collapsed = readTimelineCollapsed();
  const summaryText = timelineCollapsedSummary(timelineView);
  // B2-A：一行一个身份；头部 N 人 = 去重后的角色数，四项计数 = 生效分配。
  const characterCount = characterGroups.length || new Set(roster.map((row) => row && row.character_id).filter(
    (id) => id !== null && id !== undefined && id !== "",
  )).size;
  const kindCounts = activeAssignmentCounts(assignments, roster);
  const warnings = assignmentQualityWarnings(assignments, roster, overlapDays);

  el.innerHTML = `
    <div class="section roster-section">
      <div class="section-head">
        <div class="row roster-head-main">
          <h2>名册 · ${characterCount} 人 <span class="muted sm">现役 ${kindCounts.regular} · 替补 ${kindCounts.substitute} · 小号 ${kindCounts.alt} · 试用 ${kindCounts.trial}</span></h2>
        </div>
        ${canEdit ? `<div class="row">
          <button class="btn sm" id="from-logs" data-tip="从日志里选择角色加入名册">从日志导入</button>
          <button class="btn sm" id="add-char" data-tip="创建新角色">＋ 添加角色</button>
        </div>` : ""}
      </div>
      <div class="lineup" id="roster-lineup">${lineupHTML(lineup, displayNames)}</div>
      ${qualityWarningsHTML(warnings, "roster-quality")}
      <div class="tl-toolbar">
        <b class="sm">分配时间线</b>
        <span class="muted sm">Day1 → 今天 · 重叠 ≤ ${overlapDays} 天并道，重叠段拆成斜纹</span>
        <span class="grow"></span>
        <button class="btn ghost sm" id="tl-collapse" type="button"
          aria-expanded="${collapsed ? "false" : "true"}">${collapsed ? "展开时间轴" : "收起时间轴"}</button>
        <span class="row tl-zoom${collapsed ? " hidden" : ""}" id="tl-zoom-controls" style="gap:8px">
          <button class="btn ghost sm" id="tl-zoom-out" aria-label="缩小时间线">－</button>
          <span class="muted sm mono" id="tl-zoom-label">${timelineZoom.toFixed(1)}×</span>
          <button class="btn ghost sm" id="tl-zoom-in" aria-label="放大时间线">＋</button>
          <button class="btn ghost sm" id="tl-zoom-reset">重置</button>
        </span>
      </div>
      <div class="tl-scroll${collapsed ? " hidden" : ""}" id="tl-scroll">${collapsed ? "" : timelineBoxHTML(timelineView, 640, roster, assignments)}</div>
      <div class="tl-collapsed${collapsed ? "" : " hidden"}" id="tl-collapsed"
        data-tip="${esc(summaryText)}">${esc(summaryText)}</div>
      ${noAssignments ? `<div class="muted sm" style="margin-top:6px">还没有名单分配：用角色行的「+ 添加身份」创建，时间轴才会出现色块。</div>` : ""}
    </div>

    <div class="section">
      <div class="roster-filters">
        <input id="roster-q" type="search" placeholder="搜索角色 / 区服 / 职业 / 位置" value="${esc(rosterFilter.q)}">
        <select id="roster-pos-filter">
          <option value="">全部位置</option>
          ${POSITION_ORDER.map((position) =>
            `<option value="${position}" ${rosterFilter.position === position ? "selected" : ""}>${position}</option>`).join("")}
          <option value="__none" ${rosterFilter.position === "__none" ? "selected" : ""}>未分配</option>
        </select>
        <select id="roster-job-filter">
          <option value="">全部职业</option>
          ${jobOptions.map((label) =>
            `<option value="${esc(label)}" ${rosterFilter.job === label ? "selected" : ""}>${esc(label)}</option>`).join("")}
        </select>
        <span class="muted sm" id="roster-filter-count"></span>
      </div>
      ${roster.length ? rosterTableHTML(roster, canEdit, assignments) : `<div class="empty">名册还是空的${canEdit ? "，点右上角添加" : ""}</div>`}
    </div>`;

  bindTimeline(el, timelineView, project, roster, me, assignments);
  bindFilter(el);
  bindRosterToggles(el);
  if (!canEdit) return;
  bindRosterActions(el, project, roster, me, assignments);
}

function jobList(row) {
  return ((row.jobs && row.jobs.length) ? row.jobs : (row.job ? [row.job] : [])).filter(Boolean);
}

/**
 * beta4-B1 / B2-A：时间线块内沿用名册行的职业图标。
 * 新后端按身份返回行：优先用 `identity:<identity_id>` 命中，同一角色不同身份不会
 * 互相串图标；老后端只有 `character_id`，仍用 `character:<id>` 兜底。
 */
function timelineMemberMap(roster, assignments = []) {
  const map = new Map();
  for (const row of roster || []) {
    if (!row) continue;
    // B2-A / B2-B：图标跟「这个身份的职业」走，而不是角色全部历史职业的合并图标。
    const rawJob = (row && row.job) || jobList(row)[0] || "";
    const record = {
      icon: identityIconFile(row),
      rawJob,
      job: jobInfo(rawJob),
      assignmentKind: rosterAssignmentKind(row, assignments),
    };
    const identity = trueIdentityIdOf(row);
    if (identity != null) map.set(`identity:${identity}`, record);
    if (row.character_id != null && row.character_id !== "") {
      map.set(`character:${Number(row.character_id)}`, record);
    }
  }
  return map;
}

function timelineIconHTML(members, memberOrKey) {
  if (!members) return "";
  let key = "";
  if (memberOrKey && typeof memberOrKey === "object") {
    key = memberKeyOf(memberOrKey);
    if (!key && memberOrKey.character_id != null) key = `character:${Number(memberOrKey.character_id)}`;
  } else if (memberOrKey != null && memberOrKey !== "") {
    const text = String(memberOrKey);
    key = text.includes(":") ? text : `character:${Number(text)}`;
  }
  const member = key ? members.get(key) : null;
  // B2-B：已知职业用该身份职业图标；未知职业 / 找不到名册行用中性单图标。
  return jobIconHTML(member ? member.rawJob : "", "job-ico tl-ico");
}

/* ------------------------------------------------------------ 8 坑位阵容 */

function lineupSlots(roster) {
  const slots = new Map(POSITION_ORDER.map((position) => [position, null]));
  for (const row of roster) {
    if (!row || !row.in_team || !row.position || !slots.has(row.position)) continue;
    const key = row.joined_on || row.starts_on || "";
    const current = slots.get(row.position);
    if (!current || key < (current.joined_on || current.starts_on || "") ||
        (key === (current.joined_on || current.starts_on || "") && row.name < current.name)) {
      slots.set(row.position, row);
    }
  }
  return slots;
}

function lineupHTML(slots, displayNames = null) {
  const names = displayNames
    || identityDisplayNames([...slots.values()].filter(Boolean));
  const cell = (position) => {
    const row = slots.get(position);
    if (!row) return `<div class="lineup-cell empty" data-tip="${esc(`${position} · 缺`)}">
      <div class="lineup-top"><span class="lu-meta"><span class="lu-pos">${position}</span> —</span></div>
      <div class="lineup-bottom"><span class="lu-name">—</span></div></div>`;
    const info = identityJobInfos(row)[0] || jobInfo(row.job);
    const displayName = displayNameOf(names, row);
    const server = String(row.server || "").trim();
    const fullName = nameWithServer(displayName, server);
    const inferred = positionInferredVisible(row) ? " · 位置为默认推断，可修改" : "";
    const tip = `${position} · ${fullName} · ${info.full}${row.joined_on ? ` · 入队 ${row.joined_on}` : ""}${inferred}`;
    return `<div class="lineup-cell" data-tip="${esc(tip)}">
      <div class="lineup-top">
        <span class="lu-meta"><span class="lu-pos">${position}</span> ${esc(info.full || info.short || info.abbr)}</span>
        <span class="lu-server">${esc(server)}</span>
      </div>
      <div class="lineup-bottom">
        ${jobIconHTML(row, "job-ico")}
        <span class="lu-name">${displayNameHTML(displayName)}</span>
      </div>
    </div>`;
  };
  const groups = [["MT", "ST"], ["H1", "H2"], ["D1", "D2", "D3", "D4"]];
  return groups.map((group) => `<div class="lineup-group">${group.map(cell).join("")}</div>`)
    .join(`<span class="lineup-sep"></span>`);
}

/* ------------------------------------------------------------ 时间线 */

function timelineAxisStep(total, trackWidth) {
  // 日期轴自适应：能全显示就全显示，否则按 3 / 7 天等间隔抽稀，最后一天单独补上。
  // beta4-A：刻度标签带四位年份（yyyy-mm-dd），按 64px 估算。
  const maxTicks = Math.max(3, Math.floor(Math.max(220, trackWidth) / 64));
  for (const step of [1, 3, 7, 14, 30, 60, 90, 180, 365]) {
    if (Math.ceil(total / step) + 1 <= maxTicks) return step;
  }
  return Math.max(1, Math.ceil(total / maxTicks));
}

/**
 * 时间线 DOM（纯字符串，无 DOM 依赖）。
 * 导出给无浏览器冒烟脚本直接断言块内职业图标 / 3 人以上并块。
 */
export function timelineBoxHTML(data, trackWidth = 640, roster = [],
  assignments = [], zoom = timelineZoom) {
  if (!data || !data.rows) {
    return `<div class="empty">时间线需要项目 Day1 或至少一场战斗记录</div>`;
  }
  // beta4-B1：块内职业图标来自名册行（icon），取不到就不画；文字名字保留。
  const members = timelineMemberMap(roster, assignments);
  // B2-A：同一角色多条身份时，块文字 / 悬停都用稳定后缀名（名字#1、名字#2）。
  const displayNames = identityDisplayNames(roster);
  const dayOne = data.day_one;
  const total = Math.max(1, dayIndex(dayOne, data.today) + 1);
  // 用百分比定位：容器多宽就铺多宽，1× 时正好占满，只有放大后才横向滚动。
  const pct = (days) => (Math.max(0, Math.min(total, days)) / total) * 100;
  const step = timelineAxisStep(total, trackWidth * zoom);

  const picked = [];
  for (let i = 0; i < total; i += step) picked.push(i);
  const last = total - 1;
  if (picked[picked.length - 1] !== last) {
    while (picked.length > 1 && last - picked[picked.length - 1] < step) picked.pop();
    picked.push(last);
  }
  const ticks = picked.map((i) => {
    const day = shiftDay(dayOne, i);
    const edge = total === 1 ? "" : i === 0 ? " first" : i === last ? " last" : "";
    const label = total === 1 ? "Day1 / 今天"
      : i === 0 ? "Day1"
      : i === last ? "今天"
      : day;
    const left = total === 1 ? 50 : i === 0 ? 0 : i === last ? 100 : ((i + 0.5) / total) * 100;
    return `<span class="tl-tick${edge}" style="left:${left.toFixed(4)}%" data-tip="${esc(day)}">${esc(label)}</span>`;
  });

  // B2-A：绘图坐标用后端返回的 start / end（可能已裁掉 1 天重叠）；
  // 悬停提示用 start_on / end_on（或 actual_* / display_*）的真实区间。
  const drawRange = (item) => {
    const source = item && typeof item === "object" ? item : {};
    const startDay = source.start || dayOne;
    const endDay = source.end || data.today || startDay;
    const start = Math.max(0, Math.min(last, dayIndex(dayOne, startDay)));
    const end = Math.max(start, Math.min(last, dayIndex(dayOne, endDay)));
    return { start, end };
  };
  const tooltipRangeText = (item) => {
    const range = timelineTooltipRange(item);
    return `${range.start || "最初"} → ${range.end || (range.openEnd ? "至今" : "—")}`;
  };
  const clusterRangeText = (cluster) => {
    const range = timelineClusterRange(cluster);
    return `${range.start || "最初"} → ${range.end || (range.openEnd ? "至今" : "—")}`;
  };

  const rows = data.rows.map((row) => {
    const lanes = row.lanes || [];
    const blocks = [];
    for (const lane of lanes) {
      const laneTop = lanes.length > 1 ? lane.index * 22 : 0;
      if (data.assignment_based) {
        // 分配口径：lane.segments 已按日期区间并集切好，每个区间只出现一次。
        // 普通段画颜色 + 名字；>=2 条同时生效的区间只画一个斜纹块，
        // 悬停列出全部名字和各自分配日期，不再让前一条普通段压住重叠区。
        const segments = Array.isArray(lane.segments) && lane.segments.length
          ? lane.segments
          : (lane.items || []).map((item) => ({
            start: item.start, end: item.end, kind: "normal", item,
          }));
        for (const segment of segments) {
          const { start, end } = drawRange(segment);
          const left = pct(start);
          const width = Math.max(0.35, pct(end + 1) - left);
          if (segment.kind === "overlap") {
            const active = Array.isArray(segment.items) ? segment.items
              : (segment.item ? [segment.item] : []);
            const names = [...new Set(active.map((entry) => nameWithServer(
              entry.name || displayNameOf(displayNames, entry), entry.server)).filter(Boolean))];
            const ranges = active.map((entry) => {
              const entryName = nameWithServer(
                entry.name || displayNameOf(displayNames, entry) || "—", entry.server);
              const endText = entry.end_on || (entry.open ? "至今" : "—");
              return `${entryName}：${entry.start_on || "最初"} → ${endText}`;
            });
            const tip = `${row.position} · ${names.join(" / ") || "—"}`
              + `\n重叠：${segment.start} → ${segment.end}`
              + (ranges.length ? `\n${ranges.join("\n")}` : "");
            const anchor = active[active.length - 1] || {};
            const identity = trueIdentityIdOf(anchor);
            const character = anchor.character_id == null ? "" : anchor.character_id;
            const assignment = anchor.assignment_id == null ? "" : esc(anchor.assignment_id);
            blocks.push(`<div class="tl-block tl-striped tl-overlap-seg" style="left:${left.toFixed(4)}%;width:${width.toFixed(4)}%;top:${laneTop}px;--tl-color:${anchor.color || "var(--accent)"}"
              data-segment="overlap" data-start="${segment.start}" data-end="${segment.end}"
              data-tip="${esc(tip)}" aria-label="${esc(tip)}"
              data-identity="${identity == null ? "" : identity}"
              data-assignment="${assignment}" data-cid="${character}"
              data-name="${esc(names.join(" / "))}"></div>`);
            continue;
          }
          const item = segment.item || {};
          const identity = trueIdentityIdOf(item);
          const member = members.get(memberKeyOf(item));
          const job = item.job || (member && member.rawJob) || "";
          const jobText = job ? jobInfo(job).full : "";
          const name = item.name || displayNameOf(displayNames, item);
          const server = String(item.server || (member && member.server) || "").trim();
          const fullName = nameWithServer(name, server);
          const assignment = item.assignment_id == null ? "" : esc(item.assignment_id);
          const character = item.character_id == null ? "" : item.character_id;
          // 普通段：块内只有职业图标 + 角色名；类型文字 / 类型配色全部移除。
          // 不用后端自由文本 tooltip，避免把英文职业名带进提示；职业按本地表显示中文。
          const tip = `${row.position} · ${fullName}${jobText && jobText !== "未知职业" ? ` · ${jobText}` : ""}`
            + `\n分配：${item.start_on || "最初"} → ${item.end_on || "至今"}`;
          blocks.push(`<div class="tl-block" data-segment="normal" data-start="${segment.start}" data-end="${segment.end}" style="left:${left.toFixed(4)}%;width:${width.toFixed(4)}%;top:${laneTop}px;background:${item.color}"
            data-tip="${esc(tip)}" data-identity="${identity == null ? "" : identity}"
            data-assignment="${assignment}" data-cid="${character}" data-name="${esc(fullName)}">
            ${jobIconHTML(job, "job-ico tl-ico")}<span class="tl-text">${displayNameHTML(fullName)}</span></div>`);
        }
        continue;
      }
      for (const item of lane.items || []) {
        const { start, end } = drawRange(item);
        const left = pct(start);
        const width = Math.max(0.35, pct(end + 1) - left);
        const identity = trueIdentityIdOf(item);
        const member = members.get(memberKeyOf(item));
        const jobLabel = member && member.job && member.job.full && member.job.full !== "未知"
          ? ` · ${member.job.full}` : "";
        const displayName = displayNameOf(displayNames, item);
        const server = String(item.server || (member && member.server) || "").trim();
        const fullName = nameWithServer(displayName, server);
        const assigned = (assignments || []).find((row) => Number(row.identity_id) === Number(identity)
          && assignmentActiveOn(row, data.today || todayIso()));
        const rangeText = assigned
          ? `分配：${esc(assigned.starts_on || "—")} → ${esc(assigned.ends_on || "至今")}`
          : tooltipRangeText(item);
        const tip = `${row.position} · ${fullName}${jobLabel}\n${rangeText}`;
        blocks.push(`<div class="tl-block" style="left:${left.toFixed(4)}%;width:${width.toFixed(4)}%;top:${laneTop}px;background:${item.color}"
          data-tip="${esc(tip)}" data-identity="${identity == null ? "" : identity}"
          data-cid="${item.character_id == null ? "" : item.character_id}" data-name="${esc(fullName)}">
          ${timelineIconHTML(members, item)}<span class="tl-text">${displayNameHTML(fullName)}</span></div>`);
      }
      for (const cluster of lane.clusters || []) {
        const { start, end } = drawRange(cluster);
        const left = pct(start);
        const width = Math.max(0.5, pct(end + 1) - left);
        const inside = cluster.items || [];
        const displayList = inside.map((item) => nameWithServer(
          displayNameOf(displayNames, item), item.server));
        const names = displayList.join(" / ");
        const clusterLabel = displayList.slice(0, 3).join("/")
          + (displayList.length > 3 ? ` +${displayList.length - 3}` : "");
        // 3 人以上并块：小图标叠层 + 人数；高度固定 22px，不因图标变高。
        const stack = inside.slice(0, 3)
          .map((item) => timelineIconHTML(members, item))
          .filter(Boolean);
        blocks.push(`<div class="tl-block tl-cluster" style="left:${left.toFixed(4)}%;width:${width.toFixed(4)}%;top:0"
          data-tip="${esc(`${row.position} · 同时 ${cluster.count} 人\n${names}\n${clusterRangeText(cluster)}`)}"
          data-cluster="${esc(names)}">
          ${stack.length ? `<span class="tl-stack" aria-hidden="true">${stack.join("")}</span>` : ""}
          <span class="tl-count">×${cluster.count}</span>
          <span class="tl-text">${esc(clusterLabel || cluster.label)}</span></div>`);
      }
    }
    const height = Math.max(26, lanes.length * 22 + 4);
    return `<div class="tl-row" data-position="${esc(row.position)}">
      <div class="tl-label"><b>${esc(row.position)}</b></div>
      <div class="tl-track" style="height:${height}px">
        ${blocks.join("")}
      </div>
    </div>`;
  }).join("");

  return `<div class="tl-body" style="width:${(zoom * 100).toFixed(2)}%">
    <div class="tl-axis">${ticks.join("")}</div>
    ${rows}
    <div class="tl-days">
      <div class="tl-day1" data-tip="Day1 ${esc(dayOne)}"></div>
      <div class="tl-today" data-tip="今天 ${esc(data.today)}"></div>
    </div>
  </div>`;
}

function measureTimelineTrack(box) {
  if (!box) return 640;
  const style = getComputedStyle(box);
  const pad = (parseFloat(style.paddingLeft) || 0) + (parseFloat(style.paddingRight) || 0);
  return Math.max(220, box.clientWidth - pad - TIMELINE_LABEL_WIDTH);
}

function bindTimelineBlocks(el, roster, project, me, assignments = []) {
  const displayNames = identityDisplayNames(roster);
  const reload = () => { if (el.isConnected) renderRosterPage(el, project, me); };
  el.querySelectorAll(".tl-block").forEach((block) => {
    block.onclick = () => {
      if (block.dataset.cluster) {
        modal({
          title: "同时多人在队",
          body: `<p class="muted sm">${esc(block.dataset.tip || "")}</p>`,
          actions: [{ label: "关闭", onClick: (_, close) => close() }],
        });
        return;
      }
      const identity = block.dataset.identity || null;
      const characterId = block.dataset.cid === "" || block.dataset.cid == null
        ? null : Number(block.dataset.cid);
      const member = findRosterMember(roster, identity, characterId);
      if (!member || !project) return;
      // 分配口径的块直接编辑这一条分配；旧在队时间线仍打开在队区间。
      if (block.dataset.assignment) {
        openAssignmentDialog(project, member, roster, reload,
          displayNameOf(displayNames, member), assignments,
          { assignmentId: Number(block.dataset.assignment) });
        return;
      }
      openTenureDialog(project, member, reload, displayNameOf(displayNames, member));
    };
  });
}

function bindTimeline(el, timeline, project = null, roster = [], me = false, assignments = []) {
  const zoomIn = el.querySelector("#tl-zoom-in");
  const zoomOut = el.querySelector("#tl-zoom-out");
  const reset = el.querySelector("#tl-zoom-reset");
  const label = el.querySelector("#tl-zoom-label");
  const collapseBtn = el.querySelector("#tl-collapse");
  const zoomControls = el.querySelector("#tl-zoom-controls");
  const box = el.querySelector("#tl-scroll");
  const summary = el.querySelector("#tl-collapsed");
  const draw = () => {
    if (readTimelineCollapsed()) return;
    if (!box) return;
    if (!timeline) {
      box.innerHTML = timelineBoxHTML(null, measureTimelineTrack(box), roster, assignments);
      return;
    }
    box.innerHTML = timelineBoxHTML(timeline, measureTimelineTrack(box), roster, assignments);
    if (label) label.textContent = `${timelineZoom.toFixed(1)}×`;
    if (zoomOut) zoomOut.disabled = timelineZoom <= 1;
    bindTimelineBlocks(el, roster, project, me, assignments);
  };
  const drawCollapsed = (collapsed) => {
    if (box) box.classList.toggle("hidden", collapsed);
    if (zoomControls) zoomControls.classList.toggle("hidden", collapsed);
    if (summary) {
      const text = collapsed ? timelineCollapsedSummary(timeline) : "";
      summary.textContent = text;
      summary.classList.toggle("hidden", !collapsed);
      if (collapsed) summary.setAttribute("data-tip", text);
      else summary.removeAttribute("data-tip");
    }
    if (collapseBtn) {
      collapseBtn.textContent = collapsed ? "展开时间轴" : "收起时间轴";
      collapseBtn.setAttribute("aria-expanded", String(!collapsed));
    }
  };
  if (collapseBtn) {
    collapseBtn.onclick = () => {
      const next = !readTimelineCollapsed();
      setTimelineCollapsed(next);
      drawCollapsed(next);
      if (!next) draw();
    };
  }
  if (zoomIn) zoomIn.onclick = () => { timelineZoom = Math.min(6, +(timelineZoom + 0.25).toFixed(2)); draw(); };
  if (zoomOut) zoomOut.onclick = () => { timelineZoom = Math.max(1, +(timelineZoom - 0.25).toFixed(2)); draw(); };
  if (reset) reset.onclick = () => { timelineZoom = 1; draw(); };

  // 窗口 / 容器宽度变化时重新抽稀日期轴，避免标签挤压重叠；收起时不重绘。
  if (timeline && typeof ResizeObserver === "function") {
    if (timelineResizeObserver) timelineResizeObserver.disconnect();
    if (box) {
      let lastWidth = measureTimelineTrack(box);
      timelineResizeObserver = new ResizeObserver(() => {
        const width = measureTimelineTrack(box);
        if (Math.abs(width - lastWidth) < 1) return;
        lastWidth = width;
        draw();
      });
      timelineResizeObserver.observe(box);
    }
  }
  drawCollapsed(readTimelineCollapsed());
  draw();
}

/* ------------------------------------------------------------ 排序 */

const POSITION_RANK = new Map(POSITION_ORDER.map((position, index) => [position, index]));

/**
 * beta4-B1 / B2-A 名册排序（纯函数，冒烟测试直接覆盖）：
 * 1. 位置固定 MT ST H1 H2 D1 D2 D3 D4，未分配 / 未知位置排最后；
 * 2. 同位置内「今天在队」在前，已离队在后；
 * 3. 两个分组内部都按 joined_on 升序（缺失按最早处理），再按名字稳定兜底；
 * 4. 同一角色多个身份（位置 / 入队 / 名字都相同）时按 identity_id 兜底，保证稳定。
 * 只影响展示顺序，不修改传入数组，也不改写入参顺序。
 */
export function sortRosterRows(rows) {
  const rank = (row) => (POSITION_RANK.has(row && row.position)
    ? POSITION_RANK.get(row.position) : POSITION_ORDER.length);
  const teamRank = (row) => (row && row.in_team ? 0 : 1);
  const joined = (row) => (row && row.joined_on ? String(row.joined_on) : "");
  const name = (row) => String((row && row.name) || "");
  const identity = (row) => {
    const value = identityIdOf(row);
    return value == null ? Number.MAX_SAFE_INTEGER : value;
  };
  return [...(rows || [])].sort((a, b) => (
    rank(a) - rank(b)
    || teamRank(a) - teamRank(b)
    || (joined(a) < joined(b) ? -1 : joined(a) > joined(b) ? 1 : 0)
    || name(a).localeCompare(name(b), "zh")
    || identity(a) - identity(b)
  ));
}

/* ------------------------------------------------------------ 名册表 */

/** 角色分组键：优先 character_id，老后端退回「名字 + 区服」。 */
function characterGroupKey(row) {
  const value = row && (row.character_id ?? row.characterId);
  if (value != null && value !== "") return `character:${Number(value)}`;
  return `name:${String((row && row.name) || "").trim()}\u0000${String((row && row.server) || "").trim()}`;
}

/* ------------------------------------------------------------ 角色展开状态 */

/**
 * 角色展开状态（按 character_id；老后端没有 id 时退回「名字 + 区服」）。
 * 模块内 Set 内存缓存（AstrBot 视图沙箱无 LocalStorage）：新增 / 编辑分配后
 * 整页重绘仍保持展开；刷新页面后不恢复。
 */
let expandedCharacterCache = null;

/** 父子行共用的展开键：角色 ID 字符串；无 ID 时用名字 + 区服兜底。 */
function characterExpandKey(group) {
  const source = group || {};
  if (source.character_id != null && source.character_id !== "") {
    return String(source.character_id);
  }
  return `name:${String(source.name || "").trim()}::${String(source.server || "").trim()}`;
}

function readExpandedCharacterSet() {
  if (expandedCharacterCache) return expandedCharacterCache;
  expandedCharacterCache = new Set(); // 沙箱无 LocalStorage：只用本次会话内存
  return expandedCharacterCache;
}

/** 当前展开的角色键（character_id 字符串；冒烟 / 调试可直接读取）。 */
export function readExpandedCharacterIds() {
  return [...readExpandedCharacterSet()];
}

/** 某角色是否展开；key 与 rosterTableHTML 的 data-roster-expand 一致。 */
export function isCharacterExpanded(key) {
  return readExpandedCharacterSet().has(String(key ?? ""));
}

/** 记住某个角色的展开 / 收起（模块内 Set，本次会话有效）。 */
export function setCharacterExpanded(key, expanded) {
  const value = String(key ?? "");
  if (!value) return;
  const set = readExpandedCharacterSet();
  if (expanded) set.add(value);
  else set.delete(value);
}

/** 一条分配 / 身份行的行键（0.5.0 assignment id 与 identity_id 同值）。 */
function assignmentRowId(row) {
  const value = row && (row.assignment_id ?? row.identity_id ?? row.id);
  if (value == null || value === "") return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

/** 子行统一成 assignment 闭区间口径（老行用 joined_on / left_on 兼容换算）。 */
function childAssignmentRow(source, extra = null) {
  const row = { ...(source || {}) };
  if (extra && typeof extra === "object") {
    // 名册行是权威数据；独立 assignments 列表只补缺失字段，不能用 null 覆盖已有值。
    for (const [key, value] of Object.entries(extra)) {
      if (row[key] == null || row[key] === "") row[key] = value;
    }
  }
  row.starts_on = row.starts_on || row.start_on || row.joined_on || "";
  if (row.ends_on == null && row.left_on) {
    row.ends_on = shiftDay(String(row.left_on).slice(0, 10), -1);
  }
  return row;
}

function assignmentRangeText(assignment) {
  const row = assignment || {};
  const start = String(row.starts_on || row.start_on || row.joined_on || "").slice(0, 10);
  const end = String(row.ends_on || row.end_on || "").slice(0, 10);
  return { start, end, text: `${start || "最初"} → ${end || "至今"}` };
}

function assignmentSortDesc(a, b) {
  const sa = assignmentStartDay(a);
  const sb = assignmentStartDay(b);
  if (sa !== sb) return sa < sb ? 1 : -1;
  return Number(assignmentRowId(b) || 0) - Number(assignmentRowId(a) || 0);
}

/**
 * 名册按角色分组（纯函数，冒烟可直接断言）：
 * - 父项 = 一个角色；`current` = 今天生效的分配（多条生效取最晚开始 / 最大 id），
 *   没有生效分配时退回最新一条分配；
 * - `rows` = 该角色的全部 assignment，按开始日期倒序；
 * - 父项顺序沿用 `sortRosterRows`（位置 MT..D4、在队优先、joined_on、名字）。
 */
export function rosterCharacterGroups(roster, assignments = [], dateIso = todayIso()) {
  const assignmentById = new Map();
  for (const item of normalizeAssignments(assignments)) {
    const id = assignmentRowId(item);
    if (id != null) assignmentById.set(id, item);
  }
  const groups = new Map();
  for (const source of Array.isArray(roster) ? roster : []) {
    if (!source || typeof source !== "object") continue;
    const key = characterGroupKey(source);
    if (!groups.has(key)) {
      groups.set(key, {
        key, character_id: null, name: "", server: "", rows: new Map(),
      });
    }
    const group = groups.get(key);
    const id = assignmentRowId(source);
    const row = childAssignmentRow(source, id == null ? null : assignmentById.get(id));
    const rowKey = id == null ? `row:${group.rows.size}` : `assignment:${id}`;
    group.rows.set(rowKey, row);
    if (group.character_id == null && source.character_id != null && source.character_id !== "") {
      group.character_id = Number(source.character_id);
    }
    if (!group.name) group.name = String(source.name || "");
    if (!group.server) group.server = String(source.server || "");
  }

  const order = new Map();
  for (const row of sortRosterRows(roster)) {
    const key = characterGroupKey(row);
    if (!order.has(key)) order.set(key, order.size);
  }

  return [...groups.values()].map((group) => {
    const rows = [...group.rows.values()].sort(assignmentSortDesc);
    const active = rows.filter((row) => assignmentActiveOn(row, dateIso));
    const pool = active.length ? active : rows;
    const current = pool.slice().sort(assignmentSortDesc)[0] || rows[0] || null;
    return {
      key: group.key,
      character_id: group.character_id,
      name: group.name || (current && current.name) || "",
      server: group.server || (current && current.server) || "",
      current,
      rows,
      in_team: active.some((row) => row.in_team !== false),
    };
  }).sort((a, b) => (order.get(a.key) ?? Number.MAX_SAFE_INTEGER)
    - (order.get(b.key) ?? Number.MAX_SAFE_INTEGER));
}

/** 名册表 DOM（纯字符串）：父行 = 角色，子行 = 可折叠的分配；导出给冒烟脚本断言。 */
export function rosterTableHTML(roster, canEdit, assignments = [], options = {}) {
  // 报告导出需要静态展开全部子行（PDF 里没有展开按钮），用 expandedAll 覆盖本地状态。
  const expandedAll = Boolean(options && options.expandedAll);
  const expandedCharacters = expandedAll ? null : readExpandedCharacterSet();
  const groups = rosterCharacterGroups(roster, assignments);
  const body = groups.map((group, index) => {
    const expandKey = characterExpandKey(group);
    const expanded = expandedAll || expandedCharacters.has(expandKey);
    const current = group.current || {};
    const currentKind = assignmentKindOf(current) || rosterAssignmentKind(current, assignments);
    const infos = identityJobInfos(current);
    const displayName = String(group.name || current.name || "—").trim() || "—";
    const range = assignmentRangeText(current);
    const currentPosition = String(current.position || "").trim();
    const positions = new Set();
    const jobs = new Set();
    const searchParts = [displayName, group.server, "当前分配", range.text];
    for (const row of group.rows) {
      if (row.position) positions.add(String(row.position));
      for (const info of identityJobInfos(row)) {
        if (info.full) jobs.add(info.full);
        searchParts.push(info.full);
      }
      const kind = assignmentKindOf(row);
      if (kind) searchParts.push(assignmentKindLabel(kind));
      searchParts.push(row.position || "未分配", assignmentRangeText(row).text);
    }
    if (currentPosition) positions.add(currentPosition);
    const search = [...searchParts, displayName].join(" ").toLowerCase();
    const jobText = infos.length ? infos[0].full : "未知职业";
    const parentStatus = group.in_team
      ? `<span class="badge ok">在队</span>`
      : `<span class="badge">不在队</span>`;
    // 未登记身份：该角色有名册身份，但部分战斗记录落不到任何身份
    // （当天不在队 / 职业不一致）；同角色多条 assignment 取最大值。
    const unregisteredFights = group.rows.reduce(
      (max, row) => Math.max(max, Number(row.unregistered_fights) || 0), 0);
    const unregisteredDetail = ((group.rows.find(
      (row) => (Number(row.unregistered_fights) || 0) === unregisteredFights) || {})
      .unregistered_detail) || [];
    const unregisteredBadge = unregisteredFights > 0
      ? `<button type="button" class="badge warn roster-unregistered-toggle"
          data-unregistered-toggle="${index}"
          data-tip="有 ${unregisteredFights} 场战斗未匹配到名册身份（当天不在队或职业不一致），点击展开明细">未登记 ×${unregisteredFights} ▾</button>`
      : "";
    const parent = `<tr class="roster-parent-row" data-roster-row data-roster-group="${index}"
      data-search="${esc(search)}" data-positions="${esc([...positions].join(" "))}"
      data-jobs="${esc([...jobs].join(","))}">
      <td class="roster-character-cell">
        <span class="roster-character">
          ${jobIconHTML(current, "job-ico lg")}
          <button class="roster-toggle" type="button" data-roster-toggle="${index}"
            data-roster-expand="${esc(expandKey)}" data-roster-name="${esc(displayName)}"
            aria-expanded="${expanded ? "true" : "false"}"
            aria-label="${expanded ? "收起" : "展开"} ${esc(displayName)} 的分配">${expanded ? "▾" : "▸"}</button>
          <span class="roster-name-cell">
            <span class="roster-name">${displayNameHTML(displayName)}</span>
            ${group.server || current.server
              ? `<span class="muted sm roster-server">${esc(group.server || current.server)}</span>` : ""}
            ${canEdit ? `<button class="btn sm ghost roster-add-identity"
              data-add-identity="${esc(group.character_id == null ? "" : group.character_id)}"
              data-roster-group="${index}"
              aria-label="添加身份" data-tip="添加身份">+</button>` : ""}
          </span>
        </span>
      </td>
      <td class="roster-position-cell">${currentPosition
        ? `<span class="roster-position-text">${esc(currentPosition)}</span>`
        : `<span class="muted">—</span>`}</td>
      <td class="roster-current-assignment">
        <div class="roster-current-assignment-inner">
          ${currentKind ? assignmentBadgeHTML(current) : `<span class="muted">—</span>`}
          <span class="muted sm">${esc(jobText)}</span>
          <span class="mono sm">${esc(range.text)}</span>
        </div>
      </td>
      <td class="roster-status-cell">
        <span class="roster-status-inline">${parentStatus}${unregisteredBadge}
          ${canEdit && group.character_id != null ? `<button class="btn sm ghost roster-member-edit"
            type="button" data-member-edit="${esc(group.character_id)}" data-roster-group="${index}"
            aria-label="编辑在队状态" data-tip="编辑在队状态 / 时间 / 删除角色"><svg class="btn-ico" viewBox="0 0 16 16"
              width="12" height="12" aria-hidden="true" focusable="false"><path
              d="M12.1 1.3a1.4 1.4 0 0 1 2 2l-.9.9-2-2 .9-.9zM10.6 2.8l2 2-8.3 8.3-2.8.8.8-2.8 8.3-8.3z"
              fill="currentColor"/></svg></button>` : ""}
        </span>
      </td>
    </tr>`;
    const children = group.rows.map((row) => {
      const childInfos = identityJobInfos(row);
      const childRange = assignmentRangeText(row);
      const childPosition = String(row.position || "").trim();
      const id = assignmentRowId(row);
      const identity = trueIdentityIdOf(row);
      const childKind = assignmentKindOf(row);
      const childSearch = [displayName, row.position || "未分配",
        ...childInfos.map((info) => info.full), childKind ? assignmentKindLabel(childKind) : "",
        childRange.text].join(" ").toLowerCase();
      const childJob = childInfos.length ? childInfos[0].full : "未知职业";
      const line = `${childJob} · ${childPosition || "未分配"} · ${childRange.start || "最初"} → ${childRange.end || "至今"}`;
      return `<tr class="roster-child-row" data-roster-child="${index}" data-roster-group="${index}"
        data-assignment-id="${id == null ? "" : id}" data-search="${esc(childSearch)}"
        data-positions="${esc(childPosition)}" data-jobs="${esc(childInfos.map((info) => info.full).join(","))}"
        data-assignment-kind="${esc(childKind)}"${expanded ? "" : " hidden"}>
        <td class="roster-child-line" colspan="4">
          <div class="roster-child-content">
            ${canEdit && id != null ? `<button class="btn sm ghost" data-assignment-edit="${id}"
              data-roster-group="${index}" data-identity="${identity == null ? "" : identity}"
              aria-label="编辑分配" data-tip="编辑分配"><svg class="btn-ico" viewBox="0 0 16 16"
                width="12" height="12" aria-hidden="true" focusable="false"><path
                d="M12.1 1.3a1.4 1.4 0 0 1 2 2l-.9.9-2-2 .9-.9zM10.6 2.8l2 2-8.3 8.3-2.8.8.8-2.8 8.3-8.3z"
                fill="currentColor"/></svg></button>` : ""}
            <span class="roster-child-text">${esc(line)}</span>
          </div>
        </td>
      </tr>`;
    }).join("");
    const unregisteredRow = unregisteredDetail.length
      ? `<tr class="roster-unregistered-row" data-unregistered-row="${index}" hidden>
        <td colspan="4">
          <div class="roster-unregistered-list">
            ${unregisteredDetail.slice(0, 10).map((item) => {
              const job = item.job ? jobInfo(item.job).full : "未知职业";
              return `<span class="roster-unregistered-item">${esc(item.label)} · ${esc(job)}</span>`;
            }).join("")}
            ${unregisteredDetail.length > 10
              ? `<span class="muted sm">……等 ${unregisteredDetail.length} 场（可在场次页核对）</span>` : ""}
          </div>
        </td>
      </tr>` : "";
    return `${parent}${children}${unregisteredRow}`;
  }).join("");
  return `<div class="table-wrap"><table class="list roster-table"><thead><tr>
      <th>角色</th><th>位置</th><th>当前分配</th><th>状态</th>
    </tr></thead><tbody>${body}</tbody></table></div>`;
}

function positionOptionsHTML(selected, blankLabel = "—") {
  const options = [`<option value="">${esc(blankLabel)}</option>`];
  for (const position of POSITION_ORDER) {
    options.push(`<option value="${position}" ${position === selected ? "selected" : ""}>${position}</option>`);
  }
  return options.join("");
}

function bindFilter(el) {
  const rows = [...el.querySelectorAll("[data-roster-row]")];
  const children = [...el.querySelectorAll("[data-roster-child]")];
  const countEl = el.querySelector("#roster-filter-count");
  const applyFilter = () => {
    const q = rosterFilter.q.trim().toLowerCase();
    const position = rosterFilter.position;
    const job = rosterFilter.job;
    const filtering = Boolean(q || position || job);
    let shown = 0;
    for (const row of rows) {
      const matchQ = !q || (row.dataset.search || "").includes(q);
      const rowPositions = (row.dataset.positions || "").split(/\s+/).filter(Boolean);
      const matchPosition = !position
        || (position === "__none" ? !rowPositions.length : rowPositions.includes(position));
      const jobs = (row.dataset.jobs || "").split(",").filter(Boolean);
      const matchJob = !job || jobs.includes(job);
      const visible = matchQ && matchPosition && matchJob;
      row.style.display = visible ? "" : "none";
      if (visible) shown += 1;
      const group = row.dataset.rosterGroup;
      const toggle = row.querySelector("[data-roster-toggle]");
      const expanded = toggle && toggle.getAttribute("aria-expanded") === "true";
      for (const child of children) {
        if (child.dataset.rosterGroup !== group) continue;
        const show = visible && (expanded || filtering);
        child.hidden = !show;
      }
    }
    if (countEl) countEl.textContent = `显示 ${shown}/${rows.length} 人`;
  };
  const qInput = el.querySelector("#roster-q");
  if (qInput) qInput.oninput = () => { rosterFilter.q = qInput.value; applyFilter(); };
  const posFilter = el.querySelector("#roster-pos-filter");
  if (posFilter) posFilter.onchange = () => { rosterFilter.position = posFilter.value; applyFilter(); };
  const jobFilter = el.querySelector("#roster-job-filter");
  if (jobFilter) jobFilter.onchange = () => { rosterFilter.job = jobFilter.value; applyFilter(); };
  applyFilter();
}

/** 老后端没有身份接口时返回 404/405；只在这种情况下退回整体替换。 */
function isMissingEndpoint(error) {
  return Boolean(error) && (error.status === 404 || error.status === 405);
}

/** 旧接口：整体替换名册来改位置 / 删人（只在没有身份字段或身份接口不可用时使用）。 */
async function putRosterPatch(projectId, roster, row, mutate) {
  const items = roster.map(toRosterItem);
  const index = roster.indexOf(row);
  if (index >= 0) mutate(items[index]);
  await api.putRoster(projectId, items);
}

/** 折叠 / 展开某个角色的分配子行（只读访客也可用）；状态写回并跨重绘 / 刷新保留。 */
function bindRosterToggles(el) {
  el.querySelectorAll("[data-roster-toggle]").forEach((btn) => {
    btn.onclick = () => {
      const group = btn.dataset.rosterToggle;
      const expandKey = btn.dataset.rosterExpand || "";
      const expanded = btn.getAttribute("aria-expanded") === "true";
      const next = !expanded;
      btn.setAttribute("aria-expanded", String(next));
      btn.setAttribute("aria-label",
        `${next ? "收起" : "展开"} ${btn.dataset.rosterName || ""} 的分配`.replace(/\s+/g, " ").trim());
      btn.textContent = next ? "▾" : "▸";
      setCharacterExpanded(expandKey, next);
      el.querySelectorAll(`[data-roster-child="${group}"]`).forEach((row) => {
        row.hidden = !next;
      });
    };
  });
  // 未登记身份徽标：点击展开 / 收起明细行（列出每场的时间与参战职业）。
  el.querySelectorAll("[data-unregistered-toggle]").forEach((btn) => {
    btn.onclick = () => {
      const row = el.querySelector(
        `[data-unregistered-row="${btn.dataset.unregisteredToggle}"]`);
      if (row) row.hidden = !row.hidden;
    };
  });
}

function bindRosterActions(el, project, roster, me, assignments = []) {
  const reload = () => renderRosterPage(el, project, me);
  const addChar = el.querySelector("#add-char");
  if (addChar) addChar.onclick = () => addMemberDialog(project, roster, reload);
  const fromLogs = el.querySelector("#from-logs");
  if (fromLogs) fromLogs.onclick = () => addFromLogsDialog(project, roster, reload);
  el.querySelectorAll("[data-add-identity]").forEach((btn) => {
    btn.onclick = () => {
      const cid = btn.dataset.addIdentity;
      const member = roster.find((row) => String(row.character_id) === String(cid))
        || findRosterMember(roster, null, cid);
      addMemberDialog(project, roster, reload, member ? { character: member } : {});
    };
  });
  el.querySelectorAll("[data-member-edit]").forEach((btn) => {
    btn.onclick = () => {
      const cid = btn.dataset.memberEdit;
      const member = roster.find((row) => String(row.character_id) === String(cid))
        || findRosterMember(roster, null, cid);
      if (!member) return toast("找不到该角色", true);
      openTenureDialog(project, member, reload, displayNameOf(identityDisplayNames(roster), member));
    };
  });
  el.querySelectorAll("[data-assignment-edit]").forEach((btn) => {
    btn.onclick = () => {
      const id = Number(btn.dataset.assignmentEdit);
      const member = roster.find((row) =>
        Number(assignmentRowId(row)) === id || Number(row.identity_id) === id)
        || findRosterMember(roster, id, null);
      if (!member) return toast("找不到要编辑的名册分配", true);
      openAssignmentDialog(project, member, roster, reload,
        String(member.name || ""), assignments, { assignmentId: id });
    };
  });
}

/** B2-A：整体替换名册时带回 identity_id；老后端只认 character_id 时多出的键会被忽略。 */
function toRosterItem(row) {
  const source = row || {};
  const item = {
    character_id: source.character_id,
    role: source.role || "unknown",
    job: source.job || null,
    position: source.position || null,
    joined_on: source.joined_on || null,
    left_on: source.left_on || null,
    note: source.note || null,
  };
  const identity = trueIdentityIdOf(source);
  if (identity != null) item.identity_id = identity;
  return item;
}

/* ------------------------------------------------------------ 在队区间弹窗 */

export async function openTenureDialog(project, member, reload, displayName = "") {
  // B2-A：同一角色可能有多条身份；这里的区间 / 写操作都优先按身份区分。
  // 页面只显示稳定后缀名（名字#1 / 名字#2），identity id 仅用于 API 与 data-*。
  const identity = trueIdentityIdOf(member);
  const characterId = member.character_id == null || member.character_id === ""
    ? null : Number(member.character_id);
  const titleName = nameWithServer(displayName || member.name, member.server);
  const identityPayload = identity == null ? {} : { identity_id: identity };
  const sameMemberSpan = (row) => {
    const spanIdentity = trueIdentityIdOf(row);
    if (identity != null && spanIdentity != null) return spanIdentity === identity;
    return characterId != null && Number(row.character_id) === characterId;
  };
  const m = modal({
    title: `在队区间 · ${titleName}`,
    body: `<div class="muted sm">加载中…</div>`,
    actions: [{ label: "关闭", onClick: (_, close) => close() }],
  });
  const box = m.bodyEl;
  let spans = [];
  let busy = false;

  const draw = () => {
    const mine = spans.filter(sameMemberSpan);
    const primary = mine.find((row) => row.source === "primary") || { start_on: null, end_on: null };
    box.innerHTML = `
      <div class="row tenure-status" style="gap:8px">
        <span class="badge ${member.in_team ? "ok" : ""}" data-tip="${member.in_team ? "今天在队" : "今天不在队"}">${member.in_team ? "在队" : "离队"}</span>
        <span class="muted sm">${esc(member.server || "")}${member.position ? ` · ${esc(member.position)}` : ""}${member.job ? ` · ${esc(jobInfo(member.job).full)}` : ""}</span>
      </div>
      <p class="muted sm tenure-help">第一段用「入队 / 离队」时间；离队后再次入队会追加一段新区间。
        开始留空 = 从最初起，结束留空 = 一直生效。</p>
      <div class="tenure-dates">
        <div class="field"><label>入队 / 开始</label>
          <input id="tn-start" type="date" value="${esc(primary.start_on || "")}"></div>
        <div class="field"><label>离队 / 结束</label>
          <input id="tn-end" type="date" value="${esc(primary.end_on || "")}"></div>
      </div>
      <div class="tenure-actions">
        <button class="btn sm" id="tn-save-primary">保存第一段</button>
        <button class="btn sm" id="tn-leave">今天离队</button>
        <input id="tn-rejoin-date" type="date" value="${new Date().toISOString().slice(0, 10)}" aria-label="再次入队日期">
        <button class="btn sm primary" id="tn-rejoin">再次入队</button>
      </div>
      <div class="tenure-spans-head"><b class="sm">全部区间</b></div>
      ${mine.length ? `<div class="table-wrap"><table class="list tenure-table"><thead><tr>
          <th>类型</th><th>开始</th><th>结束</th><th class="tenure-span-actions">操作</th></tr></thead><tbody>
        ${mine.map((row) => `<tr>
          <td>${row.source === "primary" ? "第一段" : "再次入队"}</td>
          <td>${row.start_on ? esc(row.start_on) : "最初"}</td>
          <td>${row.end_on ? esc(row.end_on) : "一直生效"}</td>
          <td class="tenure-span-actions"><div class="cell-actions">${row.source === "primary"
            ? `<button class="btn sm ghost danger" data-del-primary="${identity == null ? characterId : identity}" aria-label="删除第一段记录" data-tip="删除第一段记录，恢复默认全时段">✕</button>`
            : `<button class="btn sm ghost danger" data-del="${row.id}" aria-label="删除这段区间" data-tip="删除这段区间">✕</button>`}</div></td>
        </tr>`).join("")}
        </tbody></table></div>` : `<div class="muted sm">还没有区间记录（视为全时段在队）。</div>`}
      ${characterId != null ? `<div class="tenure-danger-zone">
        <button class="btn sm ghost danger" id="tn-delete-character" type="button">删除角色</button>
        <span class="muted sm">从当前项目删除该角色，并清理本项目内的名册 / 分配 / 出勤记录；
          若角色仍被其它项目引用，后端会拒绝删除。</span>
      </div>` : ""}`;

    const startEl = box.querySelector("#tn-start");
    const endEl = box.querySelector("#tn-end");

    box.querySelector("#tn-save-primary").onclick = async () => {
      if (busy) return;
      busy = true;
      try {
        await api.putTenure(project.id, {
          character_id: characterId, ...identityPayload, primary: true,
          start_on: startEl.value || null, end_on: endEl.value || null,
        });
        spans = await api.tenure(project.id);
        toast("第一段已保存");
        draw();
        reload();
      } catch (e) { toast(e.message, true); } finally { busy = false; }
    };
    box.querySelector("#tn-leave").onclick = async () => {
      if (busy) return;
      busy = true;
      try {
        spans = await api.leaveMember(project.id, { character_id: characterId, ...identityPayload });
        toast("已记录离队");
        draw();
        reload();
      } catch (e) { toast(e.message, true); } finally { busy = false; }
    };
    box.querySelector("#tn-rejoin").onclick = async () => {
      if (busy) return;
      const start = (box.querySelector("#tn-rejoin-date").value || "").trim();
      if (!start) return toast("先选再次入队日期", true);
      busy = true;
      try {
        spans = await api.putTenure(project.id, {
          character_id: characterId, ...identityPayload, start_on: start, end_on: null,
        });
        toast("已记录再次入队");
        draw();
        reload();
      } catch (e) { toast(e.message, true); } finally { busy = false; }
    };
    box.querySelectorAll("[data-del-primary]").forEach((btn) => {
      btn.onclick = async () => {
        if (busy) return;
        const ok = await confirmDialog({
          title: "删除第一段在队记录",
          message: `删除 ${titleName} 的第一段在队记录？恢复为默认全时段。`,
          confirmLabel: "删除",
          danger: true,
        });
        if (!ok) return;
        busy = true;
        try {
          await api.clearPrimaryTenure(project.id,
            characterId != null ? characterId : identity, identity);
          spans = await api.tenure(project.id);
          toast("已删除第一段记录");
          draw();
          reload();
        } catch (e) { toast(e.message, true); }
        finally { busy = false; }
      };
    });
    box.querySelectorAll("[data-del]").forEach((btn) => {
      btn.onclick = async () => {
        if (busy) return;
        const ok = await confirmDialog({
          title: "删除在队区间",
          message: `删除 ${titleName} 的这段在队区间？`,
          confirmLabel: "删除",
          danger: true,
        });
        if (!ok) return;
        busy = true;
        try {
          await api.deleteTenure(project.id, Number(btn.dataset.del));
          spans = await api.tenure(project.id);
          toast("已删除");
          draw();
          reload();
        } catch (e) { toast(e.message, true); } finally { busy = false; }
      };
    });
    // 0.6.0：角色属于项目 —— 在队区间弹窗底部提供项目级「删除角色」。
    // 删除会清理本项目内的名册 / 分配 / 出勤；跨项目引用时后端返回 409。
    const deleteCharacterBtn = box.querySelector("#tn-delete-character");
    if (deleteCharacterBtn) {
      deleteCharacterBtn.onclick = async () => {
        if (busy || characterId == null) return;
        const ok = await confirmDialog({
          title: "删除角色",
          message: `从当前项目删除「${titleName}」？\n`
            + "该角色在本项目的名册、分配、在队区间与出勤记录会一起删除；"
            + "其它项目的数据不受影响。此操作不可撤销。",
          confirmLabel: "删除角色",
          danger: true,
        });
        if (!ok) return;
        busy = true;
        deleteCharacterBtn.disabled = true;
        try {
          await api.deleteCharacter(project.id, characterId);
          toast("角色已删除");
          m.close();
          reload();
        } catch (e) {
          if (e.status === 409) {
            toast(`无法删除角色：${e.message}`, true);
          } else {
            toast(e.message, true);
          }
        } finally {
          busy = false;
          if (deleteCharacterBtn.isConnected) deleteCharacterBtn.disabled = false;
        }
      };
    }
  };

  try {
    spans = await api.tenure(project.id);
  } catch (e) {
    box.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    return;
  }
  draw();
}

/* ------------------------------------------------------------ 编辑分配弹窗 */

/**
 * 编辑一条名单分配：弹窗里只保留这条分配本身的卡片（职业 / 位置 / 类型 /
 * 起止日期 / 归属角色），不再重复角色 / 身份卡片，也不列全部历史分配；
 * 备注字段已移除，保存时也不发送 note。
 */
export async function openAssignmentDialog(project, member, roster, reload,
  displayName = "", initialAssignments = [], options = {}) {
  const titleName = nameWithServer(displayName || member.name, member.server) || "该分配";
  // 归属角色候选项：同一角色多身份只列一次，值写 character_id。
  const ownerMap = new Map();
  for (const row of roster || []) {
    if (row.character_id == null || row.character_id === "") continue;
    if (!ownerMap.has(Number(row.character_id))) {
      ownerMap.set(Number(row.character_id), {
        id: Number(row.character_id),
        name: displayNameOf(identityDisplayNames(roster), row) || row.name || `角色 ${row.character_id}`,
        server: row.server || "",
      });
    }
  }
  const owners = [...ownerMap.values()];
  const ownerOptionsHTML = owners.map((owner) =>
    `<option value="${owner.id}">${esc(owner.name)}${owner.server ? ` · ${esc(owner.server)}` : ""}（${owner.id}）</option>`)
    .join("");

  let assignments = normalizeAssignments(initialAssignments);
  const focusId = options && options.assignmentId != null && options.assignmentId !== ""
    ? Number(options.assignmentId) : null;
  let busy = false;
  let apiMissing = false;

  const m = modal({
    title: `编辑分配 · ${titleName}`,
    body: `<div class="muted sm">加载中…</div>`,
    actions: [{ label: "关闭", onClick: (_, close) => close() }],
  });
  m.mask.classList.add("assignment-modal");
  const box = m.bodyEl;

  const editingRow = () => {
    const rows = assignments.filter((item) => assignmentMatchesRow(item, member));
    if (Number.isFinite(focusId)) {
      const hit = rows.find((row) => Number(row.id) === Number(focusId));
      if (hit) return hit;
      const all = assignments.find((row) => Number(row.id) === Number(focusId));
      if (all) return all;
    }
    return rows.slice().sort((a, b) => {
      const sa = assignmentStartDay(a);
      const sb = assignmentStartDay(b);
      if (sa !== sb) return sa < sb ? 1 : -1;
      return Number(b.id || 0) - Number(a.id || 0);
    })[0] || null;
  };

  const draw = () => {
    const editing = editingRow();
    if (!editing) {
      box.innerHTML = `<div class="empty">找不到这条分配，可能已被删除。</div>`;
      return;
    }
    const currentKind = assignmentKindOf(editing) || "formal";
    const currentJob = jobInfo(editing.job || member.job).key || "";
    const start = assignmentStartDay(editing);
    const end = assignmentEndDay(editing);
    const ownerValue = editing.owner_character_id ?? editing.ownerCharacterId ?? null;
    const owner = ownerValue != null && ownerValue !== "" ? String(ownerValue) : "";

    box.innerHTML = `
      ${apiMissing ? `<div class="badge warn assn-api-warn">当前后端未提供名单分配接口，暂时无法保存</div>` : ""}
      <div class="assn-card">
        <div class="assn-form-head">
          <b class="sm">分配详情</b>
        </div>
        <div class="assn-grid">
          <div class="field"><label>职业</label>
            <select id="as-job" aria-label="职业"><option value="">请选择职业</option>${jobOptionsHTML(currentJob)}</select></div>
          <div class="field"><label>位置</label>
            <select id="as-position">${positionOptionsHTML(editing.position || member.position || "")}</select></div>
          <div class="field"><label>类型</label>
            <select id="as-kind">${Object.entries(ASSIGNMENT_KINDS).map(([value, info]) =>
              `<option value="${value}" ${value === currentKind ? "selected" : ""}>${info.label}</option>`).join("")}</select></div>
          <div class="field"><label>归属角色（可选）</label>
            <input id="as-owner" type="text" inputmode="numeric" list="as-owner-list"
              placeholder="不指定，或填角色 ID" value="${esc(owner)}">
            <datalist id="as-owner-list">${ownerOptionsHTML}</datalist></div>
          <div class="field"><label>开始日期</label>
            <input id="as-starts" type="date" value="${esc(start)}"></div>
          <div class="field"><label>结束日期</label>
            <input id="as-ends" type="date" value="${esc(end)}"></div>
        </div>
        <div class="row assn-form-actions">
          <button class="btn sm primary" id="as-save" type="button" ${apiMissing ? "disabled" : ""}>保存修改</button>
          <button class="btn sm ghost danger" id="as-del" type="button" ${apiMissing ? "disabled" : ""}>删除分配</button>
          <span class="muted sm">开始日期必填；结束留空表示一直生效。归属角色用于小号 / 代练关系。</span>
        </div>
      </div>`;

    const saveBtn = box.querySelector("#as-save");
    const delBtn = box.querySelector("#as-del");
    if (saveBtn) {
      saveBtn.onclick = async () => {
        if (busy) return;
        const kind = normalizeAssignmentKind(box.querySelector("#as-kind").value);
        const jobKey = box.querySelector("#as-job").value;
        const jobEn = jobInfo(jobKey).en || "";
        const position = box.querySelector("#as-position").value || null;
        const startsOn = box.querySelector("#as-starts").value || "";
        const endsOn = box.querySelector("#as-ends").value || null;
        const ownerText = (box.querySelector("#as-owner").value || "").trim();
        if (!kind) return toast("先选择分配类型", true);
        if (!jobKey || !jobEn) return toast("先选择职业", true);
        if (!startsOn) return toast("开始日期必填", true);
        if (endsOn && startsOn > endsOn) return toast("结束日期不能早于开始日期", true);
        let ownerCharacterId = null;
        if (ownerText) {
          if (!/^\d+$/.test(ownerText)) return toast("归属角色请填写角色 ID", true);
          ownerCharacterId = Number(ownerText);
        }
        const body = {
          job: jobEn, position, kind: assignmentApiKind(kind),
          starts_on: startsOn, ends_on: endsOn,
          owner_character_id: ownerCharacterId,
        };
        busy = true;
        saveBtn.disabled = true;
        try {
          await api.assignmentUpdate(editing.id, body);
          toast("分配已保存");
          m.close();
          if (reload) reload();
        } catch (e) {
          if (isMissingEndpoint(e)) apiMissing = true;
          toast(isMissingEndpoint(e) ? "当前后端未提供名单分配接口" : e.message, true);
        } finally {
          busy = false;
          if (saveBtn) saveBtn.disabled = apiMissing;
        }
      };
    }
    if (delBtn) {
      delBtn.onclick = async () => {
        if (busy) return;
        const ok = await confirmDialog({
          title: "删除名单分配",
          message: `删除 ${titleName} 的这条分配？`,
          confirmLabel: "删除",
          danger: true,
        });
        if (!ok) return;
        busy = true;
        delBtn.disabled = true;
        try {
          await api.assignmentDelete(editing.id);
          toast("分配已删除");
          m.close();
          if (reload) reload();
        } catch (e) {
          if (isMissingEndpoint(e)) apiMissing = true;
          toast(isMissingEndpoint(e) ? "当前后端未提供名单分配接口" : e.message, true);
        } finally {
          busy = false;
          if (delBtn) delBtn.disabled = apiMissing;
        }
      };
    }
  };

  try {
    assignments = normalizeAssignments(await api.assignments(project.id));
  } catch (e) {
    if (isMissingEndpoint(e)) apiMissing = true;
    else toast(e.message, true);
  }
  draw();
}

/* ------------------------------------------------------------ 添加角色 / 身份 */

function jobOptionsHTML(selected = "") {
  return JOB_GROUPS.map((group) => `<optgroup label="${esc(group.label)}">${
    group.keys.map((key) => {
      const info = JOB_TABLE[key];
      return `<option value="${key}" ${key === selected ? "selected" : ""}>${esc(info.full)}</option>`;
    }).join("")
  }</optgroup>`).join("");
}

/**
 * 新增表单（纯 HTML，导出给冒烟脚本）：
 * - 已有角色 → 角色 / 区服以纯文本展示，只填职业、位置与分配起止日期；
 * - 新角色 → 填游戏 ID / 区服、职业、位置、入队日期；入队日即第一条分配开始日，
 *   结束日固定为空（一直生效），不再额外填分配起止。
 */
export function addIdentityFormHTML(startDefault = "", options = {}) {
  const character = options && options.character ? options.character : null;
  const fixedCharacter = Boolean(character && character.name);
  const name = fixedCharacter ? String(character.name || "") : "";
  const server = fixedCharacter ? String(character.server || "") : "";
  const existingCount = Number(options.existingCount) || 0;
  const identityHeader = fixedCharacter ? `<div class="assn-identity-row assn-fixed-identity">
      <span class="assn-identity-label">角色</span>
      <b>${esc(name)}</b>
      <span class="muted sm">${esc(server)}</span>
      <span class="muted sm">已有 ${existingCount} 个身份</span>
    </div>` : "";
  const nameFields = fixedCharacter ? "" : `
    <div class="field"><label>游戏 ID</label>
      <input id="nc-name" placeholder="例如：小明" autocomplete="off"></div>
    <div class="field"><label>区服</label>
      <input id="nc-server" placeholder="例如：幻影群岛" autocomplete="off"></div>`;
  const dateFields = fixedCharacter ? `
    <div class="assn-date-row">
      <div class="field"><label>分配开始</label>
        <input id="nc-start" type="date" value="${esc(startDefault)}"></div>
      <div class="field"><label>分配结束</label>
        <input id="nc-end" type="date"></div>
    </div>
    <span class="muted sm">开始日期必填；结束留空表示一直生效。</span>` : `
    <div class="field"><label>入队日期</label>
      <input id="nc-joined" type="date" value="${esc(startDefault)}">
      <span class="muted sm">入队当天开始第一条分配，结束默认为至今；之后可在名册里调整。</span></div>`;
  return `${identityHeader}
    ${nameFields}
    <div class="field"><label>职业</label>
      <select id="nc-job" aria-label="职业"><option value="">请选择职业</option>${jobOptionsHTML()}</select>
      <span class="muted sm">职责由职业决定；同一角色可以添加多个身份（不同职业 / 位置）。</span></div>
    <div class="field"><label>位置</label>
      <select id="nc-position" aria-label="位置">${positionOptionsHTML("", "按职业默认")}</select>
      <span class="muted sm">默认按职业推断（坦克 ST/MT、治疗 H1/H2、远程 D3、法系 D4、近战 D1，D2 手动改），可以手动修改。</span></div>
    ${dateFields}
    <p class="muted sm">${fixedCharacter ? "同一个角色可以添加多个身份（不同职业 / 位置）。" : "角色按“名字 + 区服”唯一；添加后可在名册里继续调整分配。"}</p>`;
}

/**
 * 批量添加（从日志）的默认位置：按职业默认（与后端同口径，近战统一 D1）。
 * ``roster`` 参数保留：调用方传入当前名册，便于以后按占用情况微调默认值。
 */
export function batchDefaultPositions(roster, items) {
  return (items || []).map((item) => {
    const rawJob = (item && (item.job || item.job_label)) || "";
    const position = defaultPositionForJob(rawJob) || "";
    const info = jobInfo(rawJob);
    return {
      name: item && item.name,
      server: item && item.server,
      job: info.en || String(rawJob || ""),
      position,
    };
  });
}

function sameRosterPerson(row, item) {
  if (!row || !item) return false;
  return String(row.name || "").trim().toLowerCase()
      === String(item.name || "").trim().toLowerCase()
    && String(row.server || "").trim().toLowerCase()
      === String(item.server || "").trim().toLowerCase();
}

/**
 * 批量从日志加人后，把后端按职责自动补的位置改成「按职业默认」。
 * 只处理本次选中的角色；PATCH 冲突 / 旧后端不支持时静默保留后端位置，
 * 不阻塞流程（用户仍可逐条手动改位置，不做硬校验）。
 */
async function applyBatchDefaultPositions(projectId, plan) {
  const wanted = (plan || []).filter((item) => item && item.position);
  if (!wanted.length) return;
  let fresh = null;
  try { fresh = await api.roster(projectId); } catch { return; }
  for (const item of wanted) {
    const rows = (fresh || []).filter((row) => sameRosterPerson(row, item)
      && trueIdentityIdOf(row) != null);
    if (!rows.length) continue;
    const jobMatch = item.job
      ? rows.find((row) => jobInfo(row.job).en === item.job)
      : null;
    const picked = jobMatch || rows[0];
    if (!picked || picked.position === item.position) continue;
    try {
      await api.assignmentUpdate(trueIdentityIdOf(picked), {
        job: picked.job || item.job || null,
        position: item.position,
      });
    } catch { /* 旧后端 / 冲突：保留后端位置，用户可手动改 */ }
  }
}

async function addMemberDialog(project, roster, reload, options = {}) {
  // 用户是否亲手改过位置：没改 = 保留职业默认（后端标记默认推断）。
  let positionEdited = false;
  let defaults = { joined_on: "" };
  try {
    defaults = await api.rosterDefaults(project.id);
  } catch { /* 回退到今天 */ }
  const prefilled = options && options.character ? options.character : null;
  const fixedCharacter = Boolean(prefilled && prefilled.name);
  const prefilledRows = prefilled
    ? roster.filter((row) => Number(row.character_id) === Number(prefilled.character_id))
    : [];
  // 新角色用「入队日期」作为第一条分配开始日；已有角色默认今天。
  const startDefault = fixedCharacter
    ? todayIso()
    : ((defaults && (defaults.starts_on || defaults.joined_on)) || todayIso());
  const m = modal({
    title: fixedCharacter ? `添加身份 · ${nameWithServer(prefilled.name, prefilled.server)}` : "添加角色",
    body: addIdentityFormHTML(startDefault, {
      character: prefilled, existingCount: prefilledRows.length,
    }),
    actions: [
      { label: "取消", onClick: (_, close) => close() },
      {
        label: "添加", primary: true,
        onClick: async (mask, close) => {
          const name = fixedCharacter
            ? String(prefilled.name || "").trim()
            : mask.querySelector("#nc-name").value.trim();
          const server = fixedCharacter
            ? String(prefilled.server || "").trim()
            : mask.querySelector("#nc-server").value.trim();
          const jobKey = mask.querySelector("#nc-job").value;
          const info = jobInfo(jobKey);
          const job = info.en || null;
          const role = info.role || "unknown";
          const chosenPosition = mask.querySelector("#nc-position").value || null;
          // 没手动改位置 = 交给后端按职业默认补，并标记 position_inferred；
          // 手动改过就把显式位置原样提交（不校验），后端会清掉推断标记。
          const fallbackPosition = positionEdited
            ? chosenPosition
            : (defaultPositionForJob(jobKey) || null);
          // 已有角色填分配起止；新角色只填入队日期，开始 = 入队日，结束一直生效。
          const startsOn = fixedCharacter
            ? (mask.querySelector("#nc-start").value || "")
            : (mask.querySelector("#nc-joined").value || startDefault);
          const assignmentEnd = fixedCharacter
            ? (mask.querySelector("#nc-end").value || null) : null;
          if (!name || !server) return toast("名字和区服都要填", true);
          if (!jobKey) return toast("先选职业", true);
          if (!startsOn) return toast(fixedCharacter ? "开始日期必填" : "入队日期必填", true);
          if (assignmentEnd && startsOn > assignmentEnd) {
            return toast("结束日期不能早于开始日期", true);
          }
          try {
            let candidates = await api.characters(project.id, name);
            let character = candidates.find((c) =>
              c.name.toLowerCase() === name.toLowerCase() && c.server.toLowerCase() === server.toLowerCase());
            if (!character) {
              // project_id 由路由携带：角色只在当前项目内创建 / 查重。
              try { character = await api.createCharacter(project.id, { name, server, job }); }
              catch (e) {
                if (e.status !== 409) throw e;
                candidates = await api.characters(project.id, name);
                character = candidates.find((c) =>
                  c.name.toLowerCase() === name.toLowerCase() && c.server.toLowerCase() === server.toLowerCase());
              }
            }
            if (!character) throw new Error("找不到角色");
            const existingRows = roster.filter((r) => Number(r.character_id) === Number(character.id));
            // 0.5.0：一条 assignment 就是一条名册成员；新增身份 / 角色 = 新建 assignment。
            const assignmentPayload = {
              character_id: character.id,
              job,
              position: fallbackPosition,
              kind: assignmentApiKind("formal"),
              starts_on: startsOn,
              ends_on: assignmentEnd,
              owner_character_id: null,
              note: null,
            };
            await api.assignmentCreate(project.id, assignmentPayload);
            close();
            toast(existingRows.length ? "已添加新身份" : "已添加");
            reload();
          } catch (e) { toast(e.message, true); }
        },
      },
    ],
  });
  const jobSelect = m.bodyEl.querySelector("#nc-job");
  const positionSelect = m.bodyEl.querySelector("#nc-position");
  // 手动改位置后不再被职业默认覆盖；换职业时重新套用默认。
  positionSelect.onchange = () => { positionEdited = true; };
  const syncJobDefaults = () => {
    positionEdited = false;
    positionSelect.value = jobSelect.value
      ? defaultPositionForJob(jobSelect.value)
      : "";
  };
  jobSelect.onchange = syncJobDefaults;
  syncJobDefaults();
}

/** beta4-B1：候选职业优先用后端 `job_label`；未知英文键不再直接展示原始值。 */
function candidateJobLabel(candidate) {
  if (!candidate) return "未知";
  const label = String(candidate.job_label || "").trim();
  if (label && /[\u4e00-\u9fff]/.test(label)) return label;
  const info = jobInfo(candidate.job || label);
  return /[\u4e00-\u9fff]/.test(info.full) ? info.full : "未知";
}

function candidateKey(candidate) {
  if (candidate && candidate.character_id != null) return `id:${candidate.character_id}`;
  // 不能把 \u0000 放进 HTML data-* 属性：浏览器会丢弃/替换，导致勾选后
  // dataset.key 与候选 key 不相等，表现为「已勾选但已选 0 人」。
  return JSON.stringify([String(candidate && candidate.name || ""),
    String(candidate && candidate.server || "")]);
}

/**
 * beta4-B1 从日志选择角色：
 * - 搜索框（服务端 q；旧后端返回裸数组时本地过滤）+ 每页 20 的翻页；
 * - 职业只显示中文（job_label / 本地职业表兜底）；
 * - 确认后**立即关闭弹窗**，启动异步名册拉取任务（顶栏任务胶囊可见），任务完成后刷新名册；
 * - busy 标记防止重复提交。
 */
async function addFromLogsDialog(project, roster, reload) {
  const PAGE_SIZE = 20;
  let view = { items: [], total: 0, page: 1, pages: 1 };
  let allItems = [];
  let serverPaged = true;
  let q = "";
  let page = 1;
  let busy = false;
  let loadToken = 0;
  const selected = new Map();

  const m = modal({
    title: "从日志选择角色",
    body: `<p class="muted sm">这些是日志里出现、但还不在名册里的角色；勾选后按「名字 + 区服」加入，
      入队时间按现役人数自动取 Day1 或今天，位置先按职业默认填（近战统一 D1，D2 需手动改）。
      加完后可在名册里逐条手动改位置。确认后会立即关闭本弹窗，在后台拉取名册，顶栏显示任务进度。</p>
      <div class="cand-toolbar">
        <input id="cand-q" type="search" placeholder="搜索角色 / 区服 / 职业" autocomplete="off">
        <span class="muted sm" id="cand-total"></span>
      </div>
      <div id="cand-list" class="cand-list"><span class="muted sm">加载中…</span></div>`,
    actions: [
      { label: "取消", onClick: (_, close) => close() },
      {
        label: "添加所选", primary: true,
        onClick: async (mask, close) => {
          if (busy) return; // 双击 / 重复点击只提交一次
          const chosen = [...selected.values()];
          const items = chosen.map((c) => ({
            name: c.name, server: c.server, job: c.job || null,
          }));
          if (!items.length) return toast("先勾选角色", true);
          // 批量默认位置：按本次选择顺序套用职业默认（近战统一 D1，重复位置允许）。
          const positionPlan = batchDefaultPositions(roster, chosen);
          busy = true;
          const okBtn = mask.querySelector(".modal-actions .btn.primary");
          if (okBtn) okBtn.disabled = true;
          close(); // 立即关闭，后续全部异步
          toast(`已开始拉取 ${items.length} 名角色…`);
          let lastProgress = "";
          try {
            let res = null;
            try {
              res = await api.addRosterFromLogsAsync(project.id, items);
            } catch (e) {
              // 旧后端没有 /async：回退同步接口，行为与之前一致。
              if (e.status !== 404 && e.status !== 405) throw e;
              res = await api.addRosterFromLogs(project.id, items);
            }
            const job = jobFromResponse(res);
            if (job && job.id) {
              try { window.dispatchEvent(new CustomEvent("ffxivsp:jobs-changed")); } catch { /* 非浏览器环境 */ }
              const final = await api.waitForJob(job.id, {
                maxWaitMs: 15 * 60_000,
                onProgress: (progress) => {
                  const text = jobProgressText(progress);
                  const line = text ? `名册拉取… ${text}` : "名册拉取中…";
                  if (line !== lastProgress) { lastProgress = line; toast(line); }
                },
              });
              if (!final || final.status === "gone") toast("名册拉取已结束，名册已刷新");
              else if (final.status === "error") toast(final.error || "名册拉取失败", true);
              else if (final.status === "timeout") toast("名册拉取仍在后台进行，稍后刷新名册");
              else {
                const added = Number(final.added ?? (final.meta && final.meta.added) ?? 0);
                const rawBackfilled = final.backfilled;
                const backfilled = rawBackfilled && typeof rawBackfilled === "object"
                  ? Number(rawBackfilled.characters ?? rawBackfilled.participants ?? 0)
                  : Number(rawBackfilled ?? 0);
                toast(`名册拉取完成 · 新增 ${added} 人${Number.isFinite(backfilled) && backfilled > 0
                  ? ` · 回填 ${backfilled} 人` : ""}`);
              }
            } else {
              const added = res && res.added != null ? res.added : items.length;
              toast(`已添加 ${added} 人`);
            }
          } catch (e) {
            toast(e.message, true);
          } finally {
            busy = false;
            // 批量加人后把「按职责自动补」的位置校正成「按职业默认」；失败不阻塞。
            try { await applyBatchDefaultPositions(project.id, positionPlan); } catch { /* 忽略 */ }
            try { reload(); } catch { /* 页面已切走时忽略 */ }
          }
        },
      },
    ],
  });
  m.mask.classList.add("wide", "candidate-picker");

  const box = () => m.mask.querySelector("#cand-list");
  const totalEl = () => m.mask.querySelector("#cand-total");

  const draw = () => {
    const el = box();
    if (!el) return;
    const rows = view.items.map((c) => {
      const key = candidateKey(c);
      return `<tr>
        <td class="c"><input type="checkbox" data-key="${esc(key)}" ${selected.has(key) ? "checked" : ""}></td>
        <td>${esc(c.name || "未知")}</td>
        <td class="muted">${esc(c.server || "—")}</td>
        <td>${esc(candidateJobLabel(c))}</td>
        <td class="num">${esc(c.count ?? 0)}</td>
        <td class="muted sm">${c.last_seen ? esc(fmtShortDate(c.last_seen)) : "—"}</td>
      </tr>`;
    }).join("");
    el.innerHTML = `
      <div class="row cand-tools">
        <button class="btn sm ghost" id="cand-all" type="button">全选本页</button>
        <button class="btn sm ghost" id="cand-none" type="button">清空选择</button>
        <span class="muted sm">第 ${view.page}/${view.pages} 页 · 本页 ${view.items.length} 人 · 共 ${view.total} 人
          · 已选 <b>${selected.size}</b> 人</span>
      </div>
      ${rows.length ? `<div class="rp-scroll"><table class="list candidate-table"><thead><tr>
          <th class="c" style="width:34px"></th><th>角色</th><th>区服</th><th>职业</th>
          <th class="num">出现次数</th><th>最近出现</th>
        </tr></thead><tbody>${rows}</tbody></table></div>`
        : `<div class="empty">${q ? "没有匹配的候选角色" : "日志里没有可添加的新角色（都已经在名册里了）"}</div>`}
      <div class="pager">
        <button class="btn sm ghost" id="cand-prev" ${view.page <= 1 ? "disabled" : ""}>上一页</button>
        <span class="muted sm">第 ${view.page}/${view.pages} 页 · 每页 ${PAGE_SIZE}</span>
        <button class="btn sm ghost" id="cand-next" ${view.page >= view.pages ? "disabled" : ""}>下一页</button>
      </div>`;
    if (totalEl()) totalEl().textContent = `共 ${view.total} 人`;
    el.querySelectorAll("[data-key]").forEach((cb) => {
      cb.onchange = () => {
        const candidate = [...view.items, ...allItems].find((c) => candidateKey(c) === cb.dataset.key);
        if (!candidate) return;
        if (cb.checked) selected.set(cb.dataset.key, candidate);
        else selected.delete(cb.dataset.key);
        const counter = el.querySelector(".cand-tools .muted");
        if (counter) {
          counter.innerHTML = `第 ${view.page}/${view.pages} 页 · 本页 ${view.items.length} 人 · 共 ${view.total} 人 · 已选 <b>${selected.size}</b> 人`;
        }
      };
    });
    el.querySelector("#cand-all")?.addEventListener("click", () => {
      el.querySelectorAll("[data-key]").forEach((cb) => {
        if (cb.checked) return;
        const candidate = view.items.find((c) => candidateKey(c) === cb.dataset.key);
        if (!candidate) return;
        cb.checked = true;
        selected.set(cb.dataset.key, candidate);
      });
      draw();
    });
    el.querySelector("#cand-none")?.addEventListener("click", () => {
      selected.clear();
      draw();
    });
    el.querySelector("#cand-prev")?.addEventListener("click", () => {
      if (view.page > 1) load(view.page - 1);
    });
    el.querySelector("#cand-next")?.addEventListener("click", () => {
      if (view.page < view.pages) load(view.page + 1);
    });
  };

  const localView = () => {
    const needle = q.trim().toLowerCase();
    const filtered = needle
      ? allItems.filter((c) => [c.name, c.server, candidateJobLabel(c), c.job]
        .map((v) => String(v || "").toLowerCase()).join(" ").includes(needle))
      : allItems;
    const pages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
    page = Math.min(Math.max(1, page), pages);
    view = {
      items: filtered.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE),
      total: filtered.length,
      page,
      pages,
    };
    draw();
  };

  const load = async (targetPage = 1) => {
    page = Math.max(1, targetPage);
    const token = ++loadToken;
    const el = box();
    if (el) el.innerHTML = `<div class="cand-loading muted sm">加载中…</div>`;
    try {
      const res = await api.rosterCandidates(project.id, { q, page, pageSize: PAGE_SIZE });
      if (token !== loadToken || !m.mask.isConnected) return;
      const normalized = normalizeListPayload(res, ["items", "candidates", "rows"]);
      serverPaged = normalized.paged;
      if (!serverPaged) {
        // 旧后端：裸数组 + 忽略 q/page，前端本地筛选与分页。
        allItems = normalized.items || [];
        localView();
        return;
      }
      view = {
        items: normalized.items, total: normalized.total,
        page: normalized.page, pages: normalized.pages,
      };
      page = view.page;
      draw();
    } catch (e) {
      if (token !== loadToken) return;
      if (el) el.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    }
  };

  const input = m.mask.querySelector("#cand-q");
  let debounce = null;
  if (input) {
    input.addEventListener("input", () => {
      q = input.value;
      clearTimeout(debounce);
      debounce = setTimeout(() => load(1), 220);
    });
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); clearTimeout(debounce); load(1); }
    });
    input.focus();
  }
  await load(1);
}

/** `last_seen` 是毫秒时间戳；候选表只显示完整日期。 */
function fmtShortDate(ms) {
  const date = new Date(Number(ms));
  if (!Number.isFinite(date.getTime())) return "—";
  const pad = (n) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}
