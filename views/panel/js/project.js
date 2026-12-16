import { api } from "./api.js";
import {
  esc, fmtDate, fmtDateFull, fmtTime, fmtDateTime, fmtDur, fmtRel, mmToHm, hmToMm,
  toLocalInput, fromLocalInput, weekRange, weekOffsetOfIso, modal, toast, coverBadge,
  weekdayName, navigate, sortPhases, POSITION_ORDER, projectStatusLine, encounterDisplayName,
  activeSpanText, clearSpanText, confirmDialog,
  ATTENDANCE_DIALOG_STATES, dialogAttendanceState, isRestStatus,
  isActualStatus, jobKindLabel, jobStatusLabel, jobProgressText, jobPercent, jobCodes, jobTotal,
  jobFromResponse, isActiveJob, setPageTitle, nameWithServer, currentHash, downloadJson,
  copyText,
} from "./ui.js";
import {
  heatmapHTML, progressScatterHTML, fightPhaseLabel, phaseProgressPct,
} from "./charts.js";
import { renderKanban } from "./kanban.js";
import { renderDpsPage } from "./dps.js";
import { openReportExport } from "./report.js";
import { renderAttendanceSummary } from "./attendance-summary.js";
import {
  renderRosterPage, identityDisplayNames, displayNameOf, displayNameHTML, trueIdentityIdOf,
  assignmentQualityWarnings, qualityWarningsHTML, getProjectOverlapDays,
  normalizeOverlapDays, rememberOverlapDays,
} from "./roster.js";

const ACCESS = { public: "公开", password: "口令访问", admin: "仅管理员" };

/* 英文职业 -> 中文全名 / 单字缩写；与后端 services/jobs.py 保持一致。 */
const JOB_TABLE = {
  paladin: ["骑士", "骑", "Paladin"],
  warrior: ["战士", "战", "Warrior"],
  darkknight: ["暗黑骑士", "暗", "Dark Knight"],
  gunbreaker: ["绝枪战士", "枪", "Gunbreaker"],
  whitemage: ["白魔法师", "白", "White Mage"],
  scholar: ["学者", "学", "Scholar"],
  astrologian: ["占星术士", "占", "Astrologian"],
  sage: ["贤者", "贤", "Sage"],
  monk: ["武僧", "僧", "Monk"],
  dragoon: ["龙骑士", "龙", "Dragoon"],
  ninja: ["忍者", "忍", "Ninja"],
  samurai: ["武士", "侍", "Samurai"],
  reaper: ["钐镰客", "镰", "Reaper"],
  viper: ["蝰蛇剑士", "蛇", "Viper"],
  bard: ["吟游诗人", "诗", "Bard"],
  machinist: ["机工士", "机", "Machinist"],
  dancer: ["舞者", "舞", "Dancer"],
  blackmage: ["黑魔法师", "黑", "Black Mage"],
  summoner: ["召唤师", "召", "Summoner"],
  redmage: ["赤魔法师", "赤", "Red Mage"],
  pictomancer: ["绘灵法师", "绘", "Pictomancer"],
  bluemage: ["青魔法师", "青", "Blue Mage"],
};
const JOB_ALIASES = {
  pld: "paladin", war: "warrior", drk: "darkknight", gnb: "gunbreaker",
  whm: "whitemage", sch: "scholar", ast: "astrologian", sge: "sage",
  mnk: "monk", drg: "dragoon", nin: "ninja", sam: "samurai",
  rpr: "reaper", vpr: "viper", brd: "bard", mch: "machinist",
  dnc: "dancer", blm: "blackmage", smn: "summoner", rdm: "redmage",
  pct: "pictomancer", blu: "bluemage",
  骑士: "paladin", 战士: "warrior", 暗黑骑士: "darkknight", 绝枪战士: "gunbreaker",
  白魔法师: "whitemage", 学者: "scholar", 占星术士: "astrologian", 贤者: "sage",
  武僧: "monk", 龙骑士: "dragoon", 忍者: "ninja", 武士: "samurai",
  钐镰客: "reaper", 蝰蛇剑士: "viper", 吟游诗人: "bard", 机工士: "machinist",
  舞者: "dancer", 黑魔法师: "blackmage", 召唤师: "summoner", 赤魔法师: "redmage",
  绘灵法师: "pictomancer", 青魔法师: "bluemage",
};

function jobInfo(raw) {
  const compact = String(raw || "").trim().toLowerCase().replace(/[^a-z0-9\u4e00-\u9fff]/g, "");
  const key = JOB_ALIASES[compact] || compact;
  const hit = JOB_TABLE[key];
  if (hit) return { full: hit[0], abbr: hit[1], job: hit[2] };
  const text = String(raw || "").trim();
  // 未知英文职业不直接回显：界面只展示中文职业名，查不到时统一「未知职业」。
  const display = /[\u4e00-\u9fff]/.test(text) ? text : "未知职业";
  return { full: display, abbr: (display || "?").slice(0, 1), job: text || null };
}

const PROJECT_TABS = [
  ["kanban", "看板"], ["schedule", "排班"], ["progress", "进度"], ["dps", "DPS"], ["roster", "名册"],
];

/** 界面 / 浮层里的职业文案：优先中文标签，英文键一律翻成中文，未知不回显英文。 */
function jobLabelText(source) {
  const row = source && typeof source === "object" ? source : {};
  const label = String(row.job_label || "").trim();
  if (label) return /[\u4e00-\u9fff]/.test(label) ? label : jobInfo(label).full;
  return row.job ? jobInfo(row.job).full : "未知职业";
}

function projectTabs(me) {
  return me ? [...PROJECT_TABS, ["settings", "设置"]] : [...PROJECT_TABS];
}

function syncActiveTab(root, tab) {
  root.querySelectorAll(".tabs .tab").forEach((link) => {
    link.classList.toggle("active", link.dataset.tab === tab);
  });
}

/* beta4-B1 收尾：项目壳 / 页头按项目缓存，切换 Tab 只重绘 #tab-content。
   页头只在显式触发（设置保存 / 备注 / 访问控制 / 生命周期 / 导入完成 / 切项目）
   或每 5 分钟可见 / 聚焦时刷新；「下次上班」相对时间每分钟本地更新，不打 API。 */
const HEADER_REFRESH_MS = 5 * 60_000;
const HEADER_CLOCK_MS = 60_000;
let projectHeaderToken = 0;
let projectShell = null;
let headerClockTimer = null;
let headerClockBound = false;

function projectShellAlive(shell) {
  return Boolean(shell && shell.root && shell.root.isConnected
    && shell.root.querySelector(`[data-project-shell="${shell.id}"]`));
}

async function renderProjectTab(el, root, id, project, tab, me) {
  try {
    if (tab === "kanban") await renderKanban(el, project, me);
    else if (tab === "schedule") await renderSchedule(el, project, me);
    else if (tab === "progress") await renderProgress(el, project, me);
    else if (tab === "dps") await renderDpsPage(el, project, me);
    else if (tab === "roster") await renderRoster(el, project, me);
    else await renderSettings(el, project, me);
  } catch (e) {
    if (e.status === 401) {
      projectShell = null;
      return unlockDialog(root, id, me);
    }
    el.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
}

export async function renderProject(root, id, tab, me) {
  // 0.5.0：战斗记录不再是独立 Tab，旧链接 ?tab=sessions 直接重定向到进度页。
  if (tab === "sessions") {
    tab = "progress";
    try {
      if (typeof history !== "undefined" && history.replaceState) {
        history.replaceState({}, "", `#/p/${id}?tab=progress`);
      }
    } catch { /* 非浏览器 / 隐私模式：只改本次渲染目标 */ }
  }
  const tabs = projectTabs(me);
  if (!tabs.some(([k]) => k === tab)) tab = "kanban";
  const projectId = Number(id);
  const signedIn = !!me;
  const reuse = projectShell
    && projectShell.root === root
    && projectShell.id === projectId
    && projectShell.me === signedIn
    && projectShellAlive(projectShell);

  if (!reuse) {
    // 换项目 / 换登录态：旧壳作废，重新拉一次项目并画一次页头。
    projectShell = null;
    const token = ++projectHeaderToken;

    // beta4-A：页头 / Tab 先出现；不再让摘要 / 偏好请求阻塞页面。
    root.innerHTML = `
      <span class="hidden" data-project-shell="${projectId}"></span>
      <div class="page-head">
        <div>
          <div class="t" id="project-title">加载中…</div>
          <div class="d" id="project-meta"></div>
          <div class="d pstatus" id="project-status"></div>
        </div>
        <div class="head-actions" id="project-actions"></div>
      </div>
      <div class="tabs">${tabs.map(([k, label]) =>
        `<a class="tab ${k === tab ? "active" : ""}" data-tab="${k}" href="/p/${id}?tab=${k}">${label}</a>`).join("")}</div>
      <div id="tab-content"></div>`;

    const el = root.querySelector("#tab-content");
    el.innerHTML = `<div class="muted">加载中…</div>`;

    let project;
    try {
      project = await api.project(id);
    } catch (e) {
      if (e.status === 401) return unlockDialog(root, id, me);
      el.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
      const title = root.querySelector("#project-title");
      if (title) title.textContent = "项目不可用";
      setPageTitle("");
      return;
    }
    if (token !== projectHeaderToken || !root.isConnected) return;

    setPageTitle(project.name);
    projectShell = {
      root, id: projectId, me: signedIn, project,
      summary: null, prefs: null, refreshedAt: Date.now(),
    };
    paintProjectHeader(root, project, me, id);
    startHeaderClock();

    // 摘要 / 偏好只用于页头的 DAY1 与“下次上班”，后台补齐，不阻塞任何 Tab。
    Promise.all([
      api.summary(id).catch(() => null),
      api.prefs(id).catch(() => null),
    ]).then(([summary, prefs]) => {
      if (token !== projectHeaderToken || !projectShell || projectShell.root !== root) return;
      projectShell.summary = summary;
      projectShell.prefs = prefs;
      patchProjectHeaderExtras(root, project, summary, prefs, token);
    });
    await renderProjectTab(el, root, id, project, tab, me);
    return;
  }

  // 同项目切换 Tab：只更新高亮 + #tab-content，不重新请求 / 重画页头。
  if (projectShell && projectShell.project) setPageTitle(projectShell.project.name);
  syncActiveTab(root, tab);
  const el = root.querySelector("#tab-content");
  if (!el) return;
  el.innerHTML = `<div class="muted">加载中…</div>`;
  await renderProjectTab(el, root, id, projectShell.project, tab, me);
}

/** 填充页头并绑定导入 / 导出；摘要 / 偏好由调用方后台补齐。 */
function paintProjectHeader(root, project, me, id) {
  const dayOne = project.day_one || "";
  const active = activeSpanText(project);
  const clear = clearSpanText(project);
  const detailLine = [
    esc(projectStatusLine(project)),
    active ? `活跃 ${esc(active)}` : "",
    clear ? `<span class="clear-span">（${esc(clear)}）</span>` : "",
  ].filter(Boolean).join(" ");
  const title = root.querySelector("#project-title");
  if (title) {
    title.innerHTML = `${esc(project.name)}<span class="day-one">DAY1 <span id="project-day-one-value">${esc(dayOne || "—")}</span></span>`;
  }
  const meta = root.querySelector("#project-meta");
  if (meta) {
    meta.innerHTML = `${esc(encounterDisplayName(project))}<span id="project-next-occurrence"> · 下次上班 —</span>`;
  }
  const status = root.querySelector("#project-status");
  if (status) status.innerHTML = detailLine;
  const actions = root.querySelector("#project-actions");
  if (actions) {
    // beta4-A：访客不显示「只读 / 访客只读」徽标；归档项目隐藏导入入口（只读）。
    // pid 徽标：群命令「FF14固定队绑定」使用 8 位随机 ID，点击复制。
    actions.innerHTML = `${project.pid
        ? `<button class="btn sm ghost" id="copy-pid" title="项目 ID（群命令 FF14固定队绑定 用），点击复制">${esc(String(project.pid).toUpperCase())}</button>`
        : ""}
      <button class="btn sm" id="export-report" title="导出 PDF / PNG / JSON 报告">导出</button>
      ${me && !project.read_only && !project.archived
        ? `<button class="btn sm" id="import-logs-btn" title="去设置页导入日志">导入</button>` : ""}`;
    actions.querySelector("#copy-pid")?.addEventListener("click", async () => {
      const ok = await copyText(String(project.pid || "").toUpperCase());
      toast(ok ? "项目 ID 已复制，可发到群里执行「FF14固定队绑定」" : "复制失败，请手动选择复制", !ok);
    });
    actions.querySelector("#import-logs-btn")?.addEventListener("click", () => {
      navigate(`/p/${id}?tab=settings`);
      scrollToIdWhenReady("import-logs");
    });
    actions.querySelector("#export-report")?.addEventListener("click", () => {
      openReportExport(project);
    });
  }
}

function patchProjectHeaderExtras(root, project, summary, prefs, token) {
  if (token !== projectHeaderToken || !root.isConnected) return;
  const dayOne = (prefs && prefs.day_one) || project.day_one || "";
  const dayOneEl = root.querySelector("#project-day-one-value");
  if (dayOneEl) dayOneEl.textContent = dayOne || "—";
  const next = root.querySelector("#project-next-occurrence");
  if (next) {
    next.innerHTML = summary && summary.next_occurrence_at
      ? ` · 下次上班 ${esc(fmtDateTime(summary.next_occurrence_at))}（<span id="project-next-rel">${esc(fmtRel(summary.next_occurrence_at))}</span>）`
      : " · 下次上班 —";
  }
}

/** 每分钟本地更新「下次上班」相对时间，并按 5 分钟节流刷新页头。 */
function updateHeaderRelativeText() {
  if (!projectShellAlive(projectShell)) return;
  const nextAt = projectShell.summary && projectShell.summary.next_occurrence_at;
  const rel = projectShell.root.querySelector("#project-next-rel");
  if (rel && nextAt) rel.textContent = fmtRel(nextAt);
}

function headerRefreshDue() {
  if (!projectShellAlive(projectShell)) return false;
  if (document.visibilityState && document.visibilityState !== "visible") return false;
  return Date.now() - (projectShell.refreshedAt || 0) >= HEADER_REFRESH_MS;
}

function startHeaderClock() {
  updateHeaderRelativeText();
  if (headerClockTimer) return;
  headerClockTimer = setInterval(() => {
    if (!projectShellAlive(projectShell)) return;
    updateHeaderRelativeText();
    if (headerRefreshDue()) refreshProjectHeader(true);
  }, HEADER_CLOCK_MS);
  if (headerClockBound || typeof document === "undefined") return;
  headerClockBound = true;
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible") return;
    updateHeaderRelativeText();
    if (headerRefreshDue()) refreshProjectHeader(true);
  });
  window.addEventListener("focus", () => {
    updateHeaderRelativeText();
    if (headerRefreshDue()) refreshProjectHeader(true);
  });
}

/**
 * 页头刷新入口：设置保存 / 备注 / 访问控制 / 生命周期 / 导入完成 / 切项目时显式调用；
 * force=false 时只有超过 5 分钟才请求。刷新会重画页头，但不动 #tab-content。
 */
async function refreshProjectHeader(force = false) {
  const shell = projectShell;
  if (!projectShellAlive(shell)) return;
  if (!force && Date.now() - (shell.refreshedAt || 0) < HEADER_REFRESH_MS) {
    updateHeaderRelativeText();
    return;
  }
  const token = ++projectHeaderToken;
  try {
    const [project, summary, prefs] = await Promise.all([
      api.project(shell.id),
      api.summary(shell.id).catch(() => null),
      api.prefs(shell.id).catch(() => null),
    ]);
    if (token !== projectHeaderToken || projectShell !== shell || !projectShellAlive(shell)) return;
    shell.project = project;
    // 摘要 / 偏好失败时保留旧值，避免「下次上班」被临时错误清空。
    shell.summary = summary ?? shell.summary;
    shell.prefs = prefs ?? shell.prefs;
    shell.refreshedAt = Date.now();
    paintProjectHeader(shell.root, project, shell.me, shell.id);
    patchProjectHeaderExtras(shell.root, project, shell.summary, shell.prefs, token);
    updateHeaderRelativeText();
  } catch {
    /* 页头刷新失败时保留旧内容，不阻塞页面 */
  }
}

function requestHeaderRefresh() {
  refreshProjectHeader(true).catch(() => {});
}

/** beta4「导入」按钮：切到设置页后等 #import-logs 渲染出来再滚到视口中间。 */
function scrollToIdWhenReady(id, tries = 120) {
  const tick = () => {
    const target = document.getElementById(id);
    if (target) {
      target.scrollIntoView({ behavior: "smooth", block: "center" });
      target.classList.add("flash-target");
      setTimeout(() => target.classList.remove("flash-target"), 1600);
      return;
    }
    if (tries > 0) {
      tries -= 1;
      setTimeout(tick, 50);
    }
  };
  tick();
}

function unlockDialog(root, id, me) {
  projectShell = null;
  root.innerHTML = `<div class="empty">该项目需要访问口令</div>`;
  const m = modal({
    title: "该项目需要访问口令",
    body: `<div class="field"><label>口令</label><input id="unlock-pw" type="password"></div>`,
    actions: [
      {
        label: "进入", primary: true,
        onClick: async (mask, close) => {
          try {
            const res = await api.unlock(id, mask.querySelector("#unlock-pw").value);
            if (!res || res.access_mode !== "password") {
              close();
              toast("该项目仅管理员可访问", true);
              return;
            }
            close();
            const hashQuery = /(\?.*)$/.exec(currentHash());
            const tab = new URLSearchParams(hashQuery ? hashQuery[1] : "").get("tab") || "kanban";
            renderProject(root, id, tab, me);
          } catch (e) { toast(e.message, true); }
        },
      },
    ],
  });
  m.bodyEl.querySelector("#unlock-pw").focus();
}

/* ------------------------------------------------------------ 排班 */

function rulesText(rules) {
  if (!rules.length) return "还没有设置周规则";
  return rules.map((r) =>
    `${weekdayName(r.weekday)} ${mmToHm(r.start_minute)}–${mmToHm(r.end_minute)}`).join("　·　");
}

/* ---------------- 规则版本 ---------------- */

function versionListFromPayload(payload) {
  if (Array.isArray(payload)) return payload;
  if (!payload || typeof payload !== "object") return [];
  for (const key of ["versions", "schedule_versions", "items", "rows", "data"]) {
    if (Array.isArray(payload[key])) return payload[key];
    if (payload[key] && typeof payload[key] === "object") {
      const nested = versionListFromPayload(payload[key]);
      if (nested.length) return nested;
    }
  }
  return [];
}

/** 兼容裸数组 / {versions} / {items} / {data:{...}}。 */
export function normalizeScheduleVersions(payload) {
  return versionListFromPayload(payload).filter((row) => row && typeof row === "object");
}

function ruleMinutes(value) {
  if (value == null || value === "") return null;
  if (typeof value === "number" && Number.isFinite(value)) return value;
  const text = String(value).trim();
  if (/^\d{1,2}:\d{2}$/.test(text)) return hmToMm(text);
  if (/^\d+$/.test(text)) return Number(text);
  return null;
}

/** 从版本行里抽出星期时间规则（兼容 rules / weekday_rules / weekdays + 起止时间）。 */
export function versionRuleRows(version) {
  const row = version || {};
  for (const key of ["rules", "weekday_rules", "version_rules", "schedule_rules"]) {
    if (Array.isArray(row[key]) && row[key].length) {
      return row[key].filter((item) => item && typeof item === "object").map((item) => ({
        weekday: Number(item.weekday),
        start_minute: ruleMinutes(item.start_minute ?? item.start ?? item.start_time),
        end_minute: ruleMinutes(item.end_minute ?? item.end ?? item.end_time),
      })).filter((item) => Number.isFinite(item.weekday)
        && Number.isFinite(item.start_minute) && Number.isFinite(item.end_minute));
    }
  }
  const weekdays = Array.isArray(row.weekdays) ? row.weekdays
    : (Array.isArray(row.days) ? row.days : []);
  const start = ruleMinutes(row.start_minute ?? row.start ?? row.start_time);
  const end = ruleMinutes(row.end_minute ?? row.end ?? row.end_time);
  if (weekdays.length && start != null && end != null) {
    return weekdays.map((weekday) => ({
      weekday: Number(weekday), start_minute: start, end_minute: end,
    })).filter((item) => Number.isFinite(item.weekday));
  }
  return [];
}

/** 后端 ScheduleVersionIn.rules 的上限（backend/app/schemas.py max_length=50）。 */
export const MAX_SCHEDULE_VERSION_RULES = 50;

/**
 * 把版本规则回填成「多时段编辑行」：同一组起止时间合并成一行，weekdays 放勾选星期。
 * 编辑已有版本时用它载入 version.rules；没有规则时返回空数组，由编辑器补一个空行。
 */
export function versionRuleEditorRows(version) {
  const groups = new Map();
  for (const rule of versionRuleRows(version)) {
    const key = `${rule.start_minute}-${rule.end_minute}`;
    if (!groups.has(key)) {
      groups.set(key, {
        weekdays: [], start_minute: rule.start_minute, end_minute: rule.end_minute,
      });
    }
    const row = groups.get(key);
    if (!row.weekdays.includes(rule.weekday)) row.weekdays.push(rule.weekday);
  }
  return [...groups.values()].map((row) => ({
    ...row, weekdays: row.weekdays.slice().sort((a, b) => a - b),
  }));
}

/**
 * 校验多时段编辑行并展开成后端 rules：
 * - 每一行至少勾选一个星期；
 * - 开始 != 结束（跨夜按次日处理）；
 * - 同一星期的时段不能重叠（也检查跨夜占用到次日清晨的部分）；
 * - 展开后的规则数不能超过 50。
 * 返回 { ok, errors, error, rules }，编辑器直接 toast 第一条错误。
 */
export function validateScheduleVersionRows(rows) {
  const errors = [];
  const rules = [];
  for (const row of Array.isArray(rows) ? rows : []) {
    const weekdays = [...new Set((Array.isArray(row && row.weekdays) ? row.weekdays : [])
      .map((day) => Number(day))
      .filter((day) => Number.isInteger(day) && day >= 1 && day <= 7))].sort((a, b) => a - b);
    if (!weekdays.length) {
      errors.push("每个时段至少勾选一个星期");
      continue;
    }
    const start = Number(row.start_minute);
    const end = Number(row.end_minute);
    if (!Number.isFinite(start) || !Number.isFinite(end)) {
      errors.push("时段开始 / 结束时间无效");
      continue;
    }
    if (start === end) {
      errors.push("开始和结束不能相同");
      continue;
    }
    for (const weekday of weekdays) {
      rules.push({ weekday, start_minute: start, end_minute: end });
    }
  }
  if (rules.length > MAX_SCHEDULE_VERSION_RULES) {
    errors.push(`最多 ${MAX_SCHEDULE_VERSION_RULES} 条时段规则（多选星期会展开成多条）`);
  } else {
    errors.push(...versionRuleOverlapErrors(rules));
  }
  const unique = [...new Set(errors)];
  return { ok: unique.length === 0, errors: unique, error: unique[0] || "", rules };
}

/** 同一星期的时间重叠检测：把跨夜规则拆成当天 22:00–24:00 + 次日 00:00–02:00。 */
function versionRuleOverlapErrors(rules) {
  const byDay = new Map();
  for (let day = 1; day <= 7; day += 1) byDay.set(day, []);
  for (const rule of rules) {
    const start = Number(rule.start_minute);
    const end = Number(rule.end_minute);
    if (end > start) {
      byDay.get(Number(rule.weekday)).push({ start, end });
      continue;
    }
    byDay.get(Number(rule.weekday)).push({ start, end: 1440 });
    if (end > 0) byDay.get(rule.weekday === 7 ? 1 : Number(rule.weekday) + 1)
      .push({ start: 0, end });
  }
  const errors = [];
  for (const [day, list] of byDay.entries()) {
    list.sort((a, b) => a.start - b.start || a.end - b.end);
    for (let index = 1; index < list.length; index += 1) {
      const previous = list[index - 1];
      const current = list[index];
      if (current.start >= previous.end) continue;
      errors.push(`${weekdayName(day)} ${mmToHm(previous.start)}–${mmToHm(previous.end)}`
        + ` 与 ${mmToHm(current.start)}–${mmToHm(current.end)} 时间重叠`);
    }
  }
  return errors.slice(0, 6);
}

/** 版本规则文案：`周一/周三 20:00–22:00`；多组时间用「；」分隔。宽限由项目设置统一管。 */
export function versionRulesText(version) {
  const row = version || {};
  const rules = versionRuleRows(row);
  if (!rules.length) {
    return String(row.rules_text || row.rule_text || "").trim() || "—";
  }
  const groups = new Map();
  for (const rule of rules) {
    const key = `${rule.start_minute}-${rule.end_minute}`;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(rule.weekday);
  }
  return [...groups.entries()].map(([key, days]) => {
    const [start, end] = key.split("-").map(Number);
    const names = [...new Set(days)].sort((a, b) => a - b).map(weekdayName).join("/");
    return `${names} ${mmToHm(start)}–${mmToHm(end)}`;
  }).join("；");
}

function versionDay(value) {
  if (value == null || value === "") return "";
  if (typeof value === "number" && Number.isFinite(value)) {
    return new Date(value).toISOString().slice(0, 10);
  }
  return String(value).slice(0, 10);
}

function versionStartIso(version) {
  const row = version || {};
  return versionDay(row.starts_on || row.start_on || row.start_date);
}

function versionEndIso(version) {
  const row = version || {};
  return versionDay(row.ends_on || row.end_on || row.end_date);
}

function versionDateText(version) {
  return `${versionStartIso(version) || "自最初"} → ${versionEndIso(version) || "至今"}`;
}

function versionLabelText(version) {
  const row = version || {};
  return String(row.label || row.name || row.title || `版本 ${row.id ?? ""}`).trim() || "未命名版本";
}

/** 版本是否覆盖某一天（开始 / 结束都含当天；缺省 = 不限）。 */
export function versionCoversDate(version, dateIso) {
  const day = versionDay(dateIso);
  if (!day) return false;
  const start = versionStartIso(version);
  const end = versionEndIso(version);
  if (start && start > day) return false;
  if (end && end < day) return false;
  return true;
}

/** 某天生效的版本（多个命中时取开始日期最晚、id 最大的一个）。 */
export function effectiveScheduleVersion(versions, dateIso) {
  const rows = normalizeScheduleVersions(versions).filter((row) => versionCoversDate(row, dateIso));
  rows.sort((a, b) => {
    const sa = versionStartIso(a);
    const sb = versionStartIso(b);
    if (sa !== sb) return sa < sb ? 1 : -1;
    return Number(b.id || 0) - Number(a.id || 0);
  });
  return rows[0] || null;
}

/**
 * 版本预览（默认今天起 14 天）：按生效日期与星期规则列出生效的班次时间。
 * 返回 [{date, weekday, start_minute, end_minute}]，冒烟脚本可直接断言。
 */
export function versionPreviewRows(version, startIso = "", days = 14) {
  const start = versionDay(startIso) || isoDay(new Date());
  const span = Math.max(1, Math.min(60, Math.round(Number(days) || 14)));
  const rules = versionRuleRows(version);
  if (!rules.length) return [];
  const rows = [];
  const base = new Date(`${start}T00:00:00`);
  if (!Number.isFinite(base.getTime())) return [];
  for (let index = 0; index < span; index += 1) {
    const date = new Date(base.getFullYear(), base.getMonth(), base.getDate() + index);
    const dateIso = isoDay(date);
    if (!versionCoversDate(version, dateIso)) continue;
    const weekday = ((date.getDay() + 6) % 7) + 1;
    for (const rule of rules) {
      if (Number(rule.weekday) !== weekday) continue;
      rows.push({
        date: dateIso,
        weekday,
        start_minute: rule.start_minute,
        end_minute: rule.end_minute,
      });
    }
  }
  return rows.sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0)
    || a.start_minute - b.start_minute);
}

/** 版本预览列表 DOM（纯字符串）；14 天没有班次时给出明确空态。 */
export function versionPreviewHTML(rows, title = "未来 14 天预览") {
  const list = Array.isArray(rows) ? rows : [];
  const body = list.length
    ? `<div class="version-preview-list">${list.map((row) => `<div class="version-preview-row">
        <span class="mono">${esc(row.date)}</span>
        <span class="muted">${esc(weekdayName(row.weekday))}</span>
        <span class="mono">${esc(mmToHm(row.start_minute))}–${esc(mmToHm(row.end_minute))}</span>
      </div>`).join("")}</div>`
    : `<div class="muted sm">未来 14 天没有生效的班次（检查星期 / 生效日期）。</div>`;
  return `<div class="version-preview-box-inner">
    <div class="version-preview-head"><b class="sm">${esc(title)}</b>
      <span class="muted sm">${list.length} 个班次</span></div>
    ${body}</div>`;
}

/* ---------------- beta4 日历窗口 / 计划高亮边界 ---------------- */

/** 当前周 +1 的最后一天（周一为一周起点，即下周日）。 */
function nextWeekLastDay(now = new Date()) {
  const mondayOffset = (now.getDay() + 6) % 7;
  return new Date(now.getFullYear(), now.getMonth(), now.getDate() - mondayOffset + 13);
}

/** 计划高亮边界：current week+1 的最后一天（含当天）。 */
function planHorizonIso(now = new Date()) {
  return isoDay(nextWeekLastDay(now));
}

/* beta4-A：排班列表的周偏移复用 ui.js 的 weekOffsetOfIso（0 = 当前周，-1 = 上一周）。
   列表只能在 [Day1 所在周, 当前周+1] 之间翻页；日历高亮跟随列表周。 */

/** 三列月历的起始月：最右列固定为 current week+1 最后一天所在月。 */
function calendarWindowStart(now = new Date()) {
  const last = nextWeekLastDay(now);
  return new Date(last.getFullYear(), last.getMonth() - 2, 1);
}

/** 计划高亮只到当前周+1；边界之后仅保留实际场次 / 加练 / 已产生实际记录的班次。 */
function isActualCalendarEntry(entry) {
  if (!entry) return false;
  if (entry.type === "session") return true;
  if (entry.kind === "extra") return true;
  if (Number(entry.fights) > 0 || Number(entry.actual) > 0) return true;
  if (entry.recorded) return true;
  return false;
}

function visibleCalendarDay(data, dayIso, horizonIso) {
  if (!data) return null;
  if (!horizonIso || dayIso <= horizonIso) return data;
  // 边界之后：计划班次不再高亮，但实际场次（即使已挂到计划班次）与加练必须保留。
  const occurrences = (data.occurrences || []).filter(isActualCalendarEntry);
  const occIds = new Set(occurrences.map((occ) => occ.id));
  const sessions = (data.sessions || []).filter(
    (session) => !occIds.has(session.matched_occurrence_id));
  const entries = [...occurrences, ...sessions].sort(
    (a, b) => (Number(a.priority) || 0) - (Number(b.priority) || 0)
      || (Number(a.start_at) || 0) - (Number(b.start_at) || 0));
  if (!entries.length) return null;
  const primary = entries[0];
  return {
    ...data,
    entries,
    occurrences,
    sessions,
    state: primary.state,
    state_label: primary.state_label,
    short_label: primary.short_label,
  };
}

/** beta4-A：没有任何实际场次 / 实到记录的计划日，不把“缺员”画到日历格子上。 */
function calendarDisplayState(data, state) {
  if (state !== "short") return state;
  const entries = (data && data.entries) || [];
  const sawActual = entries.some((entry) => (entry.type === "session"
    ? Number(entry.fights) > 0
    : hasActualAttendance(entry)));
  return sawActual ? state : "scheduled";
}

/* 日历 / 出勤状态文案（与后端 services/attendance.py 的 code -> label 对齐；0.2.0 口径） */
const CAL_STATE_LABEL = {
  before_start: "未开始",
  canceled: "取消", rescheduled: "调班", all_leave: "全员请假", no_show: "缺勤",
  full: "全员", short: "缺员",
  practice_done: "计划加练完成", extra_actual: "临时加练",
  practice_missed: "计划加练未进行", practice_planned: "计划加练",
  confirmed: "已确认", no_record: "未出勤 / 无记录", scheduled: "待开始",
};
/* 日历格子只用两个字；后端有 short_label 时优先用后端。 */
const CAL_STATE_SHORT = {
  before_start: "未开", canceled: "取消", rescheduled: "调班", all_leave: "请假",
  no_show: "缺勤", full: "全员", short: "缺员", practice_done: "加练",
  extra_actual: "临时", practice_missed: "未出", practice_planned: "加练",
  confirmed: "确认", no_record: "未出", scheduled: "待开",
};
const CAL_LEGEND = [
  ["scheduled", "待开始"], ["confirmed", "已确认"], ["full", "全员"],
  ["short", "缺员"], ["practice_planned", "加练"], ["extra_actual", "临时加练"],
  ["all_leave", "全员请假"], ["no_record", "未出勤 / 无记录"], ["no_show", "缺勤"],
  ["canceled", "取消"], ["rescheduled", "调班"], ["before_start", "未开始"],
];

function stateShort(code) {
  return CAL_STATE_SHORT[code] || calStateLabel(code).slice(0, 2) || code || "";
}

function hasActualAttendance(occ) {
  return Number(occ && occ.actual) > 0 || Boolean(occ && occ.has_actual);
}

/* ---------------- 日历日备注（GET/PUT/DELETE /projects/{id}/day-notes/{date}） ---------------- */

/**
 * 兼容后端可能的几种返回形状：字符串 / `{text}` / `{note}` / `{day_note}` / `{items:[...]}`。
 *
 * 关键点（0.5.0）：
 * - `text` / `note` 是备注本体，命中就**立即返回**，空字符串也返回空，绝不能继续
 *   往下找别的字段；
 * - 后端 DayNoteOut 同时带 `date` / `day`（同一天的 ISO 字符串），因此它们只能在
 *   明确是对象包装层时继续递归，绝不能把字符串日期当成备注；
 * - 读不到一律按空备注处理，页面不因为备注接口失败而崩。
 */
export function dayNoteText(payload) {
  if (payload == null) return "";
  if (typeof payload === "string") return payload;
  if (typeof payload === "number" || typeof payload === "boolean") return String(payload);
  if (Array.isArray(payload)) {
    for (const row of payload) {
      if (!row || typeof row !== "object") continue;
      const text = dayNoteText(row);
      if (text) return text;
    }
    return "";
  }
  if (typeof payload !== "object") return "";
  // 备注本体：命中即返回（空文本 = 没有备注）。
  for (const key of ["text", "note", "day_note", "day_note_text", "content"]) {
    if (!Object.prototype.hasOwnProperty.call(payload, key)) continue;
    const value = payload[key];
    if (value == null) continue;
    return typeof value === "object" ? dayNoteText(value) : String(value);
  }
  // 包装层：只递归对象 / 数组；`date` / `day` 的字符串形式是日期，不是备注。
  for (const key of ["data", "item", "result", "items", "rows", "notes", "day_notes",
    "day", "date"]) {
    const value = payload[key];
    if (value == null || typeof value !== "object") continue;
    const nested = dayNoteText(value);
    if (nested) return nested;
  }
  return "";
}

/** 从日历 day 行里取后端可能一并返回的备注字段。 */
function dayNoteFromCalendarDay(day) {
  if (!day || typeof day !== "object") return "";
  for (const key of ["note", "day_note", "day_note_text"]) {
    if (day[key] != null) {
      const value = day[key];
      return typeof value === "object" ? dayNoteText(value) : String(value);
    }
  }
  return "";
}

/* beta4-A：没有实际场次 / 实到记录的“计划”班次不按缺员展示。 */
export function occurrenceStateCode(occ) {
  const code = (occ && occ.state) || "scheduled";
  if (code === "short" && !hasActualAttendance(occ)) return "scheduled";
  return code;
}

function occurrenceShort(occ) {
  const code = occurrenceStateCode(occ);
  if (code !== ((occ && occ.state) || "scheduled")) return stateShort(code);
  return occ.short_label || stateShort(code);
}

function occurrenceStateBadge(occ) {
  const raw = (occ && occ.state) || "scheduled";
  const code = occurrenceStateCode(occ);
  const label = code === raw
    ? (occ.state_label || CAL_STATE_LABEL[code] || code)
    : (CAL_STATE_LABEL[code] || code);
  return `<span class="badge state-${esc(code)}" title="${esc(label)}">${esc(label)}</span>`;
}

/** 列表 / 日历的类型 badge：计划班次 / 实际班次 / 加练 / 临时加练。 */
function occurrenceKindBadge(occ) {
  const kind = (occ && occ.kind) || "";
  const label = occurrenceKindText(occ);
  const cls = kind === "canceled" ? "canceled"
    : kind === "rescheduled" ? "rescheduled"
      : kind === "extra" ? "extra"
        : (occ && (occ.plan_kind === "practice" || kind === "practice")) ? "practice"
          : label === "实际班次" ? "raid" : "";
  return `<span class="badge ${cls}">${esc(label)}</span>`;
}

/** 场次类型 badge：优先后端 kind_label（实际班次 / 加练 / 混合 / 未判定）。 */
function sessionKindBadge(session) {
  const kind = (session && session.kind) || "";
  const label = (session && String(session.kind_label || "").trim())
    || { raid: "实际班次", practice: "加练", mixed: "混合", unknown: "未判定" }[kind]
    || "实际班次";
  const cls = kind === "practice" ? "practice" : kind === "raid" ? "raid" : "";
  return `<span class="badge ${cls}">${esc(label)}</span>`;
}

/**
 * beta4-B1 收尾：「调整」弹窗 / 日历卡片的类型文案。
 * 计划班次 / 实际班次 / 加练 / 临时加练；已产生实际记录或真实场次按实际班次展示。
 */
export function occurrenceKindText(occ) {
  const row = occ || {};
  const backend = String(row.kind_label || "").trim();
  if (row.kind === "extra") return "临时加练";
  if (row.plan_kind === "practice" || row.kind === "practice") return "加练";
  // 已经产生实际记录 / 日志的班次按「实际班次」展示；还没打的是「计划班次」。
  if (row.status === "confirmed" || row.recorded === true || hasActualAttendance(row)) {
    return "实际班次";
  }
  if (row.type === "session" || row.session_id != null) {
    return ["计划班次", "实际班次", "加练", "临时加练"].includes(backend) ? backend : "实际班次";
  }
  if (["计划班次", "实际班次", "加练", "临时加练"].includes(backend)) return backend;
  return "计划班次";
}

/** 弹窗头部的生命周期状态：待开始 / 已结束 / 已取消 / 调班。 */
export function occurrenceStateText(occ, now = Date.now()) {
  const row = occ || {};
  // 后端 B1 清理后的 state_label / status_label 优先；full / short 这类覆盖态
  // 不再直接进状态列，而是按时间收敛成「待开始 / 已结束」。
  const backend = String(row.state_label || row.status_label || "").trim();
  if (row.kind === "canceled" || backend === "取消" || backend === "已取消") return "已取消";
  if (row.kind === "rescheduled" || backend === "调班") return "调班";
  if (backend === "已结束") return "已结束";
  const end = Number(row.end_at);
  if (Number.isFinite(end) && end <= now) return "已结束";
  if (backend === "待开始") return "待开始";
  return "待开始";
}

/** 8 位置覆盖的一行文案：全员 8/8 / 缺员 6/8 / 无人 0/8。 */
export function coverSummaryText(cover, actualCount = 0) {
  if (!cover || Number(actualCount) <= 0) return "无人 0/8";
  const missing = Array.isArray(cover.missing) ? cover.missing.length : 0;
  const covered = Math.max(0, POSITION_ORDER.length - missing);
  if (cover.full || covered >= POSITION_ORDER.length) return "全员 8/8";
  if (!cover.expected) return "无人 0/8";
  return `缺员 ${covered}/8`;
}

/**
 * B1-1 列表 / 日历覆盖文案。
 * 优先用后端 `cover_label`（无队员统一写成无人）；旧后端缺失时用
 * `covered_positions` / `missing_positions` / `covered` / `cover` 本地兜底。
 */
export function occurrenceCoverText(occ) {
  const row = occ || {};
  const backend = String(row.cover_label || "").trim().replace(/^无队员/, "无人");
  if (backend) return backend;
  const counts = occurrenceCounts(row);
  const cover = String(row.cover || "").trim();
  if (row.full === true || cover === "full" || cover === "全员") return "全员 8/8";
  if (cover === "none" || cover === "无人") return "无人 0/8";
  let covered = null;
  if (Array.isArray(row.covered_positions)) covered = row.covered_positions.length;
  else if (Array.isArray(row.missing_positions)) {
    covered = Math.max(0, POSITION_ORDER.length - row.missing_positions.length);
  } else if (row.covered != null && Number.isFinite(Number(row.covered))) {
    covered = Number(row.covered);
  }
  if (covered != null) {
    const count = Math.max(0, Math.min(8, Number(covered)));
    if (count >= 8) return "全员 8/8";
    if (count <= 0) return "无人 0/8";
    return `缺员 ${count}/8`;
  }
  if (counts.actual >= 8) return "全员 8/8";
  if (counts.actual > 0) return `缺员 ${Math.min(7, counts.actual)}/8`;
  return "无人 0/8";
}

/** 覆盖 badge：全员 / 缺员 / 无人，文案只出现一次。 */
function occurrenceCoverBadge(occ) {
  const text = occurrenceCoverText(occ);
  const cls = text.startsWith("全员") ? "full" : text.startsWith("缺员") ? "short" : "none";
  return `<span class="badge ${cls}">${esc(text)}</span>`;
}

/** 状态列 badge：待开始 / 已结束 / 已取消 / 调班，不再叠加 state-short。 */
function occurrenceLifecycleBadge(occ) {
  const label = occurrenceStateText(occ);
  const cls = label === "已取消" ? "canceled" : label === "调班" ? "rescheduled"
    : label === "已结束" ? "ended" : "scheduled";
  const raw = String((occ && (occ.state_label || occ.status_label)) || "").trim();
  // 只把生命周期四态放进 tooltip；「全员 / 缺员」属于覆盖列，不混进状态列。
  const tip = ["待开始", "已结束", "已取消", "调班"].includes(raw) ? raw : "";
  return `<span class="badge state-${cls}"${tip ? ` data-tip="${esc(tip)}"` : ""}>${esc(label)}</span>`;
}

/* ------------------------------------------------------------ 交接（班次级标记） */

/** 本班次交接的候选人数需求：固定 8 人位。 */
export const HANDOVER_REQUIRED = 8;

// 后端暂时没回显 handover 时，用本地缓存保证本轮页面操作立刻可见。
const occurrenceHandoverCache = new Map();

function flagValue(value) {
  if (value === true || value === 1) return true;
  if (typeof value === "string") {
    return ["1", "true", "yes"].includes(value.trim().toLowerCase());
  }
  if (value && typeof value === "object") {
    return value.enabled === true || value.active === true
      || flagValue(value.state) || flagValue(value.kind);
  }
  return false;
}

/** 本班次是否含交接（兼容 handover 对象 / has_handover / 交接候选字段）。 */
export function occurrenceHasHandover(occ) {
  if (!occ) return false;
  if (occ.id != null && occurrenceHandoverCache.has(occ.id)) {
    return occurrenceHandoverCache.get(occ.id);
  }
  const handover = occ.handover;
  if (handover && typeof handover === "object") {
    if (handover.enabled === false || handover.active === false) return false;
    if (handover.enabled === true || handover.active === true) return true;
    if (Array.isArray(handover.candidates)) return handover.candidates.length > 0;
    if (handover.candidate_count != null) return Number(handover.candidate_count) > 0;
    if (handover.from || handover.to || handover.in || handover.out) return true;
    return Object.keys(handover).length > 0;
  }
  if (flagValue(handover)) return true;
  if (flagValue(occ.has_handover) || flagValue(occ.is_handover) || flagValue(occ.handover_enabled)) {
    return true;
  }
  if (Array.isArray(occ.handover_candidates)) return occ.handover_candidates.length > 0;
  if (Array.isArray(occ.handover_candidate_ids)) return occ.handover_candidate_ids.length > 0;
  if (occ.handover_candidate_count != null) return Number(occ.handover_candidate_count) > 0;
  return false;
}

function handoverCandidateNumber(source) {
  if (!source || typeof source !== "object") return null;
  const handover = source.handover && typeof source.handover === "object" ? source.handover : null;
  const candidates = [
    Array.isArray(source.handover) ? source.handover : null,
    handover && handover.candidates,
    handover && handover.candidate_ids,
    source.handover_candidates,
    source.handover_candidate_ids,
    source.candidate_ids,
  ];
  for (const value of candidates) {
    if (Array.isArray(value)) return value.length;
  }
  const counts = [
    handover && handover.candidate_count,
    handover && handover.count,
    handover && handover.expected,
    source.handover_candidate_count,
    source.handover_count,
    source.candidate_count,
  ];
  for (const value of counts) {
    if (value != null && value !== "" && Number.isFinite(Number(value))) {
      return Math.max(0, Number(value));
    }
  }
  return null;
}

/**
 * 交接候选人数 vs 需求 8：优先读后端交接对象，缺失时退回本班次应到人数。
 * 返回 { candidates, required, enough }。
 */
export function occurrenceHandoverInfo(occ, detail = null) {
  const sources = [occ, detail && detail.occurrence, detail];
  let candidates = null;
  for (const source of sources) {
    const value = handoverCandidateNumber(source);
    if (value != null) { candidates = value; break; }
  }
  if (candidates == null) {
    const expected = occurrenceCounts(occ).expected;
    candidates = expected > 0 ? expected : null;
  }
  return {
    candidates,
    required: HANDOVER_REQUIRED,
    enough: candidates != null && candidates >= HANDOVER_REQUIRED,
  };
}

function occurrenceHandoverBadge(occ, detail = null) {
  if (!occurrenceHasHandover(occ)) return "";
  const info = occurrenceHandoverInfo(occ, detail);
  const text = info.candidates == null
    ? `交接 · 需求 ${info.required}`
    : `交接 ${info.candidates}/${info.required}`;
  return `<span class="badge handover" data-tip="${esc(
    `本班次含交接 · 候选 ${info.candidates == null ? "—" : info.candidates} / 需求 ${info.required}`,
  )}">${esc(text)}</span>`;
}

/**
 * B1-1 出勤整体语义（用于排班列表行）：
 * 全员请假 / 全员缺席 → 整行灰 / 浅红；全员休息 → 只划出勤摘要，不整行变灰。
 */
export function occurrenceAttendanceTone(occ) {
  const row = occ || {};
  const state = String(row.state || "").trim();
  if (state === "all_leave" || state === "leave") return "leave";
  if (state === "no_show" || state === "absent") return "absent";
  const counts = occurrenceCounts(row);
  if (counts.expected > 0 && counts.leave >= counts.expected) return "leave";
  if (counts.expected > 0 && counts.absent >= counts.expected) return "absent";
  if (counts.expected === 0 && counts.rest > 0) return "rest";
  return "";
}

export function scheduleRowClass(occ) {
  const tone = occurrenceAttendanceTone(occ);
  return tone ? `att-${tone}` : "";
}

/** 班次备注：`备注：...`，最多 3 行由 CSS 截断，完整内容放 data-tip；空备注不渲染。 */
export function occurrenceNoteHTML(occ, className = "occ-note") {
  const note = String((occ && occ.note) || "").trim();
  if (!note) return "";
  return `<div class="${esc(className)}" data-tip="${esc(note)}">备注：${esc(note)}</div>`;
}

/** 排班列表的备注行：整行跨列，无备注时不输出。 */
export function occurrenceNoteRow(occ, colspan = 6) {
  const note = String((occ && occ.note) || "").trim();
  if (!note) return "";
  return `<tr class="occ-note-row"><td colspan="${Number(colspan) || 6}">
    <div class="occ-note" data-tip="${esc(note)}">备注：${esc(note)}</div></td></tr>`;
}

/**
 * beta4-B1 班次出勤计数（六项）：应到 / 实到 / 请假 / 缺席 / 休息 / 额外。
 * - `expected` = 应到（含请假、缺席，不含休息）；后端 B1 的 `rest` 单独计数；
 * - `actual` = 实到（来自战斗日志 / 匹配场次，`present` 为旧字段别名）；
 * - `extra` = 实到里不在应到名单的人（旧后端的 `sub` 同义）。
 * 字段缺失时全部按 0 处理，旧后端也能安全展示。
 */
export function occurrenceCounts(occ) {
  const source = occ || {};
  const num = (value) => (value == null || !Number.isFinite(Number(value)) ? 0 : Number(value));
  // B2-B：如果后端把身份名单直接放在班次行里，优先按身份数组长度计数
  // （同一角色两条身份分别计数），否则退回原来的数字计数字段。
  const identityLength = (names) => {
    for (const name of names) {
      if (Array.isArray(source[name])) return source[name].length;
    }
    return null;
  };
  const expected = identityLength(["expected_identity_ids", "expected_identities"])
    ?? num(source.expected);
  const actual = identityLength(["actual_identity_ids", "actual_identities", "present_identity_ids"])
    ?? num(source.actual ?? source.present);
  const leave = identityLength(["leave_identity_ids", "leave_identities"]) ?? num(source.leave);
  const absent = identityLength(["absent_identity_ids", "absent_identities"]) ?? num(source.absent);
  const rest = identityLength(["rest_identity_ids", "rest_identities"]) ?? num(source.rest);
  let extra;
  if (Array.isArray(source.extra_identity_ids) || Array.isArray(source.extra_identities)) {
    extra = identityLength(["extra_identity_ids", "extra_identities"]);
  } else if (source.extra != null) extra = num(source.extra);
  else if (source.sub != null) extra = num(source.sub);
  else extra = Math.max(0, actual - expected);
  return { expected, actual, leave, absent, rest, extra };
}

/** 名册 / 应到超过标准 8 人位的部分（B1 允许 >8 人，不按缺员处理）。 */
export function occurrenceOverflow(occ) {
  return Math.max(0, occurrenceCounts(occ).expected - POSITION_ORDER.length);
}

/**
 * 临时加练的「固定队参与」人数（B2-B）。
 * 只数实际参战的固定队成员（is_member / 非 guest）；没有实际日志时返回 null，
 * 页面显示「固定队参与 —」。不把缺席人数算进来，也不影响满编 / 缺员判定。
 */
export function occurrenceFixedMemberCount(occ) {
  const source = occ || {};
  const num = (value) => (value == null || value === "" || !Number.isFinite(Number(value))
    ? null : Number(value));
  const participants = Array.isArray(source.participants) ? source.participants : null;
  const memberIds = Array.isArray(source.member_ids) ? source.member_ids
    : (Array.isArray(source.present_members) ? source.present_members : null);
  const hasEvidence = hasActualAttendance(source)
    || Boolean(participants && participants.length)
    || Boolean(memberIds && memberIds.length);
  const countKeys = ["fixed_member_count", "roster_member_count", "participant_member_count",
                     "member_count"];
  const hasPositiveCount = countKeys.some((key) => num(source[key]) > 0);
  if (hasEvidence || hasPositiveCount) {
    for (const key of countKeys) {
      const value = num(source[key]);
      if (value != null && (value > 0 || hasEvidence)) return Math.max(0, value);
    }
  }
  if (participants && participants.length) {
    return participants.filter((person) => person && person.is_guest !== true
      && person.is_member !== false).length;
  }
  if (memberIds && memberIds.length) return memberIds.length;
  if (hasActualAttendance(source)) {
    const actual = num(source.actual ?? source.present);
    if (actual != null) return Math.max(0, actual);
  }
  return null;
}

/** 临时加练卡片 / 详情文案：`固定队参与 N 人`；没有实际日志时 `固定队参与 —`。 */
export function extraMemberText(occ) {
  const count = occurrenceFixedMemberCount(occ);
  return count == null ? "固定队参与 —" : `固定队参与 ${count} 人`;
}

export function occurrenceCountsText(occ) {
  const counts = occurrenceCounts(occ);
  const parts = [
    `应到${counts.expected}`, `实到${counts.actual}`, `请假${counts.leave}`,
    `缺席${counts.absent}`, `休息${counts.rest}`,
  ];
  if (counts.extra > 0) parts.push(`额外${counts.extra}`);
  return parts.join(" ");
}

function occurrenceCountsButton(occ) {
  // 覆盖单独一列（occurrenceCoverBadge），这里只显示人数计数，避免「全员 全员」。
  return `<button type="button" class="counts-btn" data-counts="${occ.id}"
    title="点击查看名单">${occurrenceCountsText(occ)}</button>`;
}

/** 排班列表表格 DOM（纯字符串）；导出给冒烟脚本断言交接 / 未记录状态。 */
export function occurrenceTable(occs, me) {
  const colspan = me ? 7 : 6;
  return `<div class="table-wrap"><table class="list schedule-list"><thead><tr>
    <th class="col-date">日期</th><th class="col-time">时间</th><th class="col-kind">类型</th>
    <th class="col-state">状态</th><th class="col-cover">覆盖</th><th class="col-att">出勤</th>
    ${me ? `<th class="col-actions">操作</th>` : ""}
  </tr></thead><tbody>${occs.map((o) => {
    const handover = occurrenceHasHandover(o);
    const noRecord = occurrenceStateCode(o) === "no_record";
    return `<tr class="${scheduleRowClass(o)}" data-handover="${handover ? "1" : ""}">
    <td class="col-date">${fmtDate(o.start_at)}</td>
    <td class="num col-time">${fmtTime(o.start_at)}–${fmtTime(o.end_at)}
      ${o.moved_from_start ? `<span class="muted sm">（原 ${fmtDate(o.moved_from_start)} ${fmtTime(o.moved_from_start)}）</span>` : ""}</td>
    <td class="col-kind">${occurrenceKindBadge(o)}
      ${handover ? occurrenceHandoverBadge(o) : ""}</td>
    <td class="col-state">${occurrenceLifecycleBadge(o)}</td>
    <td class="col-cover">${occurrenceCoverBadge(o)}</td>
    <td class="col-att">${occurrenceCountsButton(o)}</td>
    ${me ? `<td class="row col-actions">
      <button class="btn sm" data-act="adjust" data-id="${o.id}">调整</button>
      ${o.kind === "extra" ? `<button class="btn sm danger" data-act="delete-extra" data-id="${o.id}">删除</button>` : ""}
      ${noRecord ? `<button class="btn sm ghost" data-act="confirm-no-record" data-id="${o.id}"
        data-tip="确认这天没有出勤记录（不会写入出勤人员）">确认无记录</button>` : ""}
    </td>` : ""}
  </tr>${occurrenceNoteRow(o, colspan)}`;
  }).join("")}</tbody></table></div>`;
}

async function renderSchedule(el, project, me) {
  const now = new Date();
  // beta4：完整三个月视图，最右列 = current week+1 最后一天所在月；周一开头。
  let weekOffset = 0;
  let monthStart = calendarWindowStart(now);
  let dayOne = null;
  let days = new Map();
  let selected = null;
  let weekOccs = [];
  const detailCache = new Map();
  // 日备注：按日期缓存；GET/PUT/DELETE /projects/{id}/day-notes/{date}。
  const dayNoteCache = new Map();
  let dayNoteMissing = false;
  // 规则版本 / 分配 / 名册 / 时间轴阈值：进入排班页与显式刷新时读取一次。
  let scheduleMeta = { versions: [], assignments: [], roster: [], overlapDays: 1 };
  const loadScheduleMeta = async () => {
    const [versionPayload, assignmentPayload, rosterRows, prefs] = await Promise.all([
      api.scheduleVersions(project.id).catch(() => null),
      api.assignments(project.id).catch(() => null),
      api.roster(project.id).catch(() => []),
      api.prefs(project.id).catch(() => null),
    ]);
    scheduleMeta = {
      versions: normalizeScheduleVersions(versionPayload),
      assignments: Array.isArray(assignmentPayload) ? assignmentPayload
        : ((assignmentPayload && (assignmentPayload.assignments || assignmentPayload.items)) || []),
      roster: Array.isArray(rosterRows) ? rosterRows : [],
      overlapDays: getProjectOverlapDays(prefs, project.id),
    };
  };
  // 0.1.8：归档后项目只读，隐藏所有写操作入口（后端仍会 409）
  const canEdit = !!me && !project.read_only && !project.archived;

  el.innerHTML = `
    <div class="section card cal-card">
      <div class="section-head">
        <h2>排班日历</h2>
        <div class="row">
          <button class="btn sm ghost" id="cal-prev">‹ 上个月</button>
          <button class="btn sm ghost" id="cal-next">下个月 ›</button>
          <span class="muted sm" id="cal-range"></span>
          <button class="btn sm ghost" id="cal-refresh">刷新</button>
        </div>
      </div>
      <div class="cal-legend">${CAL_LEGEND.map(([code, label]) =>
        `<span class="cal-legend-item"><i class="cal-swatch cal-st-${code}"></i>${esc(label)}</span>`).join("")}</div>
      <div id="cal-grids"><div class="muted sm">加载中…</div></div>
      <div id="cal-detail" class="cal-detail"></div>
    </div>
    <div class="section" id="week-section"><div class="muted sm">加载中…</div></div>
    <div class="section card" id="schedule-attendance">
      <div class="section-head"><h2>考勤名单</h2></div>
      <div id="schedule-attendance-body"><div class="muted sm">加载中…</div></div>
    </div>`;

  renderAttendanceSummary(el.querySelector("#schedule-attendance-body"), project.id);

  const gridBox = () => el.querySelector("#cal-grids");
  const detailBox = () => el.querySelector("#cal-detail");
  // beta4-A：列表周边界。min = Day1 所在周（dayOne 未知时退回当前周），max = 当前周+1。
  const minWeekOffset = () => (dayOne ? Math.min(0, weekOffsetOfIso(dayOne)) : 0);
  const clampWeekOffset = (value) => Math.max(minWeekOffset(), Math.min(1, value));
  // 允许的月份范围：Day1 所在月 .. 右列固定为 current week+1 最后一天所在月。
  const minMonth = () => {
    const fallback = calendarWindowStart(now);
    if (!dayOne) return fallback;
    const [year, month] = dayOne.split("-").map(Number);
    const start = new Date(year, (month || 1) - 1, 1);
    return start.getTime() < fallback.getTime() ? start : fallback;
  };
  const maxMonth = () => calendarWindowStart(now);

  const syncArrows = () => {
    const prev = el.querySelector("#cal-prev");
    const next = el.querySelector("#cal-next");
    if (prev) prev.disabled = monthStart.getTime() <= minMonth().getTime();
    if (next) next.disabled = monthStart.getTime() >= maxMonth().getTime();
  };

  const bindCountsButtons = () => {
    el.querySelectorAll("[data-counts]").forEach((btn) => {
      btn.onclick = (ev) => {
        ev.stopPropagation();
        openAttendancePopover(btn, Number(btn.dataset.counts), detailCache);
      };
    });
  };

  const noteEntry = (key) => {
    if (!dayNoteCache.has(key)) {
      dayNoteCache.set(key, { loaded: false, loading: false, missing: false, note: "", error: "" });
    }
    return dayNoteCache.get(key);
  };

  /**
   * 保存 / 删除后统一回写三处：日备注缓存、日历 days 行、日历圆点。
   * drawGrids 的圆点优先读缓存，但 days 行仍可能被其它逻辑读取，所以两边都同步。
   */
  const applyDayNote = (key, text) => {
    const note = noteEntry(key);
    note.note = text;
    note.loaded = true;
    note.loading = false;
    note.missing = false;
    note.error = "";
    const day = days.get(key);
    if (day && typeof day === "object") {
      day.note = text;
      if (text) day.has_note = true;
      else delete day.has_note;
    }
    return note;
  };

  const loadDayNote = async (key) => {
    const entry = noteEntry(key);
    if (!key || entry.loaded || entry.loading) return;
    entry.loading = true;
    try {
      entry.note = dayNoteText(await api.dayNote(project.id, key));
      entry.missing = false;
      entry.error = "";
    } catch (e) {
      entry.missing = isMissingEndpoint(e);
      if (!entry.missing) entry.error = e.message;
      dayNoteMissing = entry.missing;
    } finally {
      entry.loaded = true;
      entry.loading = false;
      if (selected === key) drawDetail();
    }
  };

  const drawDetail = () => {
    const box = detailBox();
    if (!box) return;
    if (!selected) {
      box.innerHTML = `<div class="muted sm">点选日期查看当天的班次与实际活动</div>`;
      return;
    }
    const raw = days.get(selected) || { occurrences: [], sessions: [], entries: [] };
    const data = visibleCalendarDay(raw, selected, planHorizonIso()) || { occurrences: [], sessions: [], entries: [] };
    const offset = dayOne ? dayOffsetFrom(dayOne, selected) : null;
    const note = noteEntry(selected);
    if (!note.loaded && !note.loading) loadDayNote(selected);
    const rows = [];
    for (const occ of data.occurrences || []) {
      const noRecord = occurrenceStateCode(occ) === "no_record";
      rows.push(`<div class="cal-detail-card" data-handover="${occurrenceHasHandover(occ) ? "1" : ""}">
        <div class="row" style="gap:8px">
          <span class="mono">${fmtTime(occ.start_at)}–${fmtTime(occ.end_at)}</span>
          ${occurrenceKindBadge(occ)} ${occurrenceStateBadge(occ)}
          ${occurrenceHasHandover(occ) ? occurrenceHandoverBadge(occ) : ""}
        </div>
        <div class="row" style="gap:8px;margin-top:6px">
          ${occurrenceCountsButton(occ)}
          ${canEdit ? `<span class="row" style="gap:6px">
            <button class="btn sm" data-day-act="adjust" data-id="${occ.id}">调整</button>
            ${occ.kind === "extra" ? `<button class="btn sm danger" data-day-act="delete-extra" data-id="${occ.id}">删除</button>` : ""}
            ${noRecord ? `<button class="btn sm ghost" data-day-act="confirm-no-record" data-id="${occ.id}"
              data-tip="确认这天没有出勤记录（不会写入出勤人员）">确认无记录</button>` : ""}
          </span>` : ""}
        </div>
        ${occ.kind === "extra"
          ? `<div class="cal-extra-members" data-tip="只数实际参战的固定队成员，不含缺席">${esc(extraMemberText(occ))}</div>`
          : ""}
        ${occurrenceNoteHTML(occ)}
      </div>`);
    }
    for (const sess of data.sessions || []) {
      const extraMembers = sess.state === "extra_actual";
      rows.push(`<div class="cal-detail-card">
        <div class="row" style="gap:8px">
          <span class="mono">${fmtTime(sess.start_at)}–${fmtTime(sess.end_at)}</span>
          ${sessionKindBadge(sess)}
          ${extraMembers
            ? `<button class="btn ghost sm" type="button" data-extra-members="${sess.id}">
                固定队参与 ${sess.fixed_member_count != null ? `${sess.fixed_member_count} 人` : "—"}</button>`
            : ""}
          <span class="badge ${sess.fights ? "ok" : ""}">${sess.fights || 0} 场战斗</span>
          <span class="muted sm">${sess.matched_occurrence_id ? "已挂到班次" : "无对应计划"}</span>
        </div>
      </div>`);
    }
    const selectedDate = new Date(`${selected}T00:00:00`);
    // beta4-A：选中日期只展示一次完整日期（四位年份 + 星期），不再重复 MM-DD / ISO。
    const dateText = fmtDate(selectedDate.getTime());
    let noteBody = "";
    if (note.loading) noteBody = `<div class="muted sm">日备注加载中…</div>`;
    else if (note.missing) {
      noteBody = `<div class="badge warn">当前后端未提供日备注接口</div>`;
    } else if (canEdit) {
      noteBody = `<div class="cal-day-note-edit">
        <textarea id="day-note-input" rows="3" maxlength="2000"
          placeholder="给这一天写备注（可留空）">${esc(note.note || "")}</textarea>
        <div class="row">
          <button class="btn sm primary" id="day-note-save" type="button">保存日备注</button>
          <button class="btn sm ghost danger" id="day-note-delete" type="button"
            ${note.note ? "" : "disabled"}>删除</button>
          <span class="muted sm" id="day-note-status">${note.error ? esc(note.error) : "只影响这一天，不写项目备注"}</span>
        </div></div>`;
    } else if (note.note) {
      noteBody = `<div class="cal-day-note-text">${esc(note.note)}</div>`;
    } else {
      noteBody = `<div class="muted sm">暂无日备注</div>`;
    }
    box.innerHTML = `<div class="cal-detail-head">
      <b>${esc(dateText)}</b>
      ${offset != null ? `<span class="badge">${offset >= 0 ? `D+${offset}` : `D${offset}`}</span>` : ""}
      ${note.note ? `<span class="day-note-dot" data-tip="这一天有日备注"></span>` : ""}
    </div>
    <div class="cal-day-note">
      <div class="cal-day-note-head"><b>日备注</b><span class="muted sm">仅选中日期</span></div>
      ${noteBody}
    </div>
    ${rows.length ? rows.join("") : `<div class="muted sm">这天没有排班或活动</div>`}`;
    box.querySelectorAll("[data-extra-members]").forEach((btn) => {
      btn.onclick = () => {
        const session = (data.sessions || []).find((item) => item.id === Number(btn.dataset.extraMembers));
        if (session) openSessionPopover(btn, session, project, me, { membersOnly: true });
      };
    });
    box.querySelectorAll("[data-day-act]").forEach((btn) => {
      btn.onclick = () => {
        const occId = Number(btn.dataset.id);
        const occ = (data.occurrences || []).find((item) => item.id === occId)
          || weekOccs.find((item) => item.id === occId);
        if (!occ) return;
        if (btn.dataset.dayAct === "delete-extra") {
          deleteExtraOccurrence(occ, detailCache, refreshAll);
          return;
        }
        if (btn.dataset.dayAct === "confirm-no-record") {
          confirmNoRecordOccurrence(occ, refreshAll);
          return;
        }
        adjustDialog(project, occ, detailCache, refreshAll);
      };
    });
    const noteInput = box.querySelector("#day-note-input");
    const saveNoteBtn = box.querySelector("#day-note-save");
    if (saveNoteBtn && noteInput) {
      saveNoteBtn.onclick = async () => {
        const value = noteInput.value;
        saveNoteBtn.disabled = true;
        try {
          let nextNote = "";
          if (value.trim()) {
            const saved = await api.saveDayNote(project.id, selected, value);
            nextNote = dayNoteText(saved) || value.trim();
          } else {
            await api.deleteDayNote(project.id, selected);
          }
          applyDayNote(selected, nextNote);
          toast(nextNote ? "日备注已保存" : "日备注已删除");
          drawGrids();
          drawDetail();
        } catch (e) {
          if (isMissingEndpoint(e)) {
            note.missing = true;
            toast("当前后端未提供日备注接口", true);
            drawDetail();
          } else {
            toast(e.message, true);
            saveNoteBtn.disabled = false;
          }
        }
      };
    }
    const deleteNoteBtn = box.querySelector("#day-note-delete");
    if (deleteNoteBtn) {
      deleteNoteBtn.onclick = async () => {
        if (deleteNoteBtn.disabled) return;
        const okNote = await confirmDialog({
          title: "删除日备注",
          message: `删除 ${dateText} 的日备注？`,
          confirmLabel: "删除",
          danger: true,
        });
        if (!okNote) return;
        deleteNoteBtn.disabled = true;
        try {
          await api.deleteDayNote(project.id, selected);
          applyDayNote(selected, "");
          toast("日备注已删除");
          drawGrids();
          drawDetail();
        } catch (e) {
          if (isMissingEndpoint(e)) {
            note.missing = true;
            toast("当前后端未提供日备注接口", true);
            drawDetail();
          } else {
            toast(e.message, true);
            deleteNoteBtn.disabled = false;
          }
        }
      };
    }
    bindCountsButtons();
  };

  const drawGrids = () => {
    const box = gridBox();
    if (!box) return;
    const todayIso = isoDay(new Date());
    const [startIso, endIso] = calWindow(monthStart);
    const [listWeekStart, listWeekEnd] = weekRange(weekOffset);
    const listWeekStartIso = isoDay(new Date(listWeekStart));
    const listWeekEndIso = isoDay(new Date(listWeekEnd));
    const range = el.querySelector("#cal-range");
    if (range) {
      range.textContent = `${startIso} ~ ${endIso} · 计划高亮至 ${planHorizonIso()}${dayOne ? ` · Day1 ${dayOne}` : ""}`;
    }
    const months = [0, 1, 2].map((i) => calMonthStart(monthStart, i));
    const horizonIso = planHorizonIso();
    box.innerHTML = `<div class="cal-months">${months.map((month) => {
      const year = month.getFullYear();
      const mon = month.getMonth();
      const lastDate = new Date(year, mon + 1, 0).getDate();
      const lead = (new Date(year, mon, 1).getDay() + 6) % 7;
      const cells = [];
      for (let i = 0; i < lead; i += 1) cells.push(`<div class="cal-day blank"></div>`);
      for (let d = 1; d <= lastDate; d += 1) {
        const key = isoDay(new Date(year, mon, d));
        const data = visibleCalendarDay(days.get(key), key, horizonIso);
        const entries = (data && data.entries) || [];
        const primary = entries[0];
        const rawState = (data && data.state) || "";
        const state = calendarDisplayState(data, rawState);
        const stateLabel = state === rawState
          ? ((data && data.state_label) || calStateLabel(state))
          : calStateLabel(state);
        const stateBrief = state === rawState
          ? ((data && data.short_label) || occurrenceShort(primary || {}))
          : stateShort(state);
        const offset = dayOne && entries.length ? dayOffsetFrom(dayOne, key) : null;
        // B2-B：临时加练（有 logs、无计划）是 session，不是 extra occurrence。
        // 一天可能有多场，人数取固定队成员并集，避免同一人重复计算。
        const extraSessions = entries.filter((entry) =>
          entry && entry.type === "session" && entry.state === "extra_actual");
        const extraMemberIds = new Set();
        for (const entry of extraSessions) {
          for (const id of entry.fixed_member_ids || []) extraMemberIds.add(String(id));
        }
        const extraEntry = entries.find((entry) =>
          entry && entry.type === "occurrence" && entry.kind === "extra");
        const counters = extraSessions.length
          ? (extraMemberIds.size
            ? `${extraMemberIds.size} 人`
            : (extraSessions[0].fixed_member_count != null
              ? `${extraSessions[0].fixed_member_count} 人` : "—"))
          : extraEntry ? extraMemberText(extraEntry) : !primary ? ""
          : primary.type === "session" ? `${primary.fights || 0} 场`
          : `应${primary.expected ?? 0} 实${primary.actual ?? 0}`;
        // 交接标记 + 日备注圆点：日备注点紧跟在两字状态右侧（无排班时放在日期行）。
        const occEntries = entries.filter((entry) => entry && entry.type === "occurrence");
        const hasHandover = occEntries.some((entry) => occurrenceHasHandover(entry));
        const noteEntryRow = dayNoteCache.get(key);
        const noteText = noteEntryRow
          ? (noteEntryRow.note || "")
          : dayNoteFromCalendarDay(days.get(key));
        const noteDot = noteText
          ? `<span class="day-note-dot" data-tip="这一天有日备注" aria-label="有日备注"></span>` : "";
        const flags = hasHandover
          ? `<span class="cal-flag cal-flag-handover" data-tip="本班次含交接">交接</span>` : "";
        const classes = ["cal-day"];
        if (entries.length) classes.push("has-data", `cal-st-${state}`);
        if (hasHandover) classes.push("has-handover");
        if (noteText) classes.push("has-note");
        if (key >= listWeekStartIso && key < listWeekEndIso) classes.push("in-week");
        if (key === todayIso) classes.push("today");
        if (key === selected) classes.push("selected");
        cells.push(`<div class="${classes.join(" ")}" data-date="${key}"${entries.length ? ` title="${esc(stateLabel)}"` : ""}>
          <div class="cal-day-head"><span>${d}${noteDot && !entries.length ? noteDot : ""}</span>
            ${offset != null ? `<span class="cal-d">${offset >= 0 ? `D+${offset}` : `D${offset}`}</span>` : ""}</div>
          ${entries.length ? `<div class="cal-cell-state" title="${esc(stateLabel)}">${esc(stateBrief)}${noteDot}</div>
            <div class="cal-cell-sub">${esc(counters)}</div>` : ""}
          ${flags ? `<div class="cal-flags">${flags}</div>` : ""}
          ${entries.length > 1 ? `<span class="cal-more">+${entries.length - 1}</span>` : ""}
        </div>`);
      }
      return `<div class="cal-month">
        <div class="cal-month-title">${year} 年 ${mon + 1} 月</div>
        <div class="cal-weekdays">${["一", "二", "三", "四", "五", "六", "日"].map((w) => `<span>${w}</span>`).join("")}</div>
        <div class="cal-grid">${cells.join("")}</div>
      </div>`;
    }).join("")}</div>`;

    box.querySelectorAll(".cal-day[data-date]").forEach((cell) => {
      cell.onclick = async () => {
        selected = cell.dataset.date;
        // beta4-A：点日历任意一天 → 排班列表同步到该天所在周（限制在 Day1 周..当前周+1）。
        const target = clampWeekOffset(weekOffsetOfIso(selected));
        if (target !== weekOffset) {
          weekOffset = target;
          await drawWeek();
        }
        drawGrids();
        drawDetail();
      };
    });
    syncArrows();
  };

  const loadCalendar = async () => {
    const box = gridBox();
    if (box) box.innerHTML = `<div class="muted sm">加载中…</div>`;
    const [startIso, endIso] = calWindow(monthStart);
    try {
      const cal = await api.calendar(project.id, startIso, endIso);
      dayOne = cal.day_one || null;
      const dayList = Array.isArray(cal.days) ? cal.days
        : Object.values(cal.days && typeof cal.days === "object" ? cal.days : {});
      days = new Map(dayList.filter((day) => day && day.date).map((day) => [day.date, day]));
      // 后端若在日历里返回了日备注，直接进缓存，避免逐日 GET；没有就点选时再拉。
      for (const day of days.values()) {
        const text = dayNoteFromCalendarDay(day);
        if (!text) continue;
        const entry = dayNoteCache.get(day.date)
          || { loaded: false, loading: false, missing: false, note: "", error: "" };
        entry.note = text;
        entry.loaded = true;
        dayNoteCache.set(day.date, entry);
      }
    } catch (e) {
      if (box) box.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
      return;
    }
    drawGrids();
    drawDetail();
    bindCountsButtons();
  };

  const drawWeek = async () => {
    const section = el.querySelector("#week-section");
    if (!section) return;
    weekOffset = clampWeekOffset(weekOffset);
    const [start, end] = weekRange(weekOffset);
    const weekStartIso = isoDay(new Date(start));
    const weekEndIso = isoDay(new Date(end - 1));
    let rules = [];
    let occurrencePayload = null;
    try {
      [rules, occurrencePayload] = await Promise.all([
        // B1-1：带 week 读取本周有效规则（有覆盖用覆盖，否则回退全局）。
        api.rules(project.id, weekStartIso).catch(() => []),
        api.occurrences(project.id, start, end),
      ]);
    } catch (e) {
      section.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
      return;
    }
    weekOccs = Array.isArray(occurrencePayload) ? occurrencePayload
      : ((occurrencePayload && (occurrencePayload.occurrences || occurrencePayload.items)) || []);
    if (!Array.isArray(weekOccs)) weekOccs = [];
    if (!Array.isArray(rules)) rules = [];
    const versions = scheduleMeta.versions;
    const effective = effectiveScheduleVersion(versions, weekStartIso);
    const prevDisabled = weekOffset <= minWeekOffset();
    const nextDisabled = weekOffset >= 1;
    const noRecordCount = weekOccs.filter((occ) => occurrenceStateCode(occ) === "no_record").length;
    const warnings = [];
    if (!versions.length) {
      warnings.push({
        code: "missing-version",
        text: "未配置排班规则版本：点「规则版本」创建生效版本，之后才会按时生成计划班次",
      });
    }
    warnings.push(...assignmentQualityWarnings(
      scheduleMeta.assignments, scheduleMeta.roster, scheduleMeta.overlapDays,
    ));
    const rulesLine = effective
      ? `规则版本「${versionLabelText(effective)}」 · ${rulesText(rules)}`
      : rulesText(rules);
    section.innerHTML = `
      <div class="section-head">
        <h2>排班列表</h2>
        <div class="row week-list-tools">
          <span class="muted sm mono week-range" id="week-range">${weekStartIso} ~ ${weekEndIso}</span>
          <button class="btn sm ghost" id="week-prev" ${prevDisabled ? "disabled" : ""}
            title="${prevDisabled ? "已经是 Day1 所在周" : "上一周"}">‹ 上一周</button>
          <button class="btn sm ghost" id="week-next" ${nextDisabled ? "disabled" : ""}
            title="${nextDisabled ? "最多翻到当前周 +1" : "下一周"}">下一周 ›</button>
          <button class="btn sm ghost" id="schedule-versions"
            data-tip="规则版本：列表 / 新建 / 编辑 / 预览未来 14 天">规则版本</button>
          ${canEdit ? `<button class="btn sm ghost" id="copy-last-week"
                    data-tip="把上周同一星期几的应到 / 请假 / 缺席 / 休息复制到本周；实到仍以日志为准">复制上周</button>
                  <button class="btn sm ghost" id="bulk-expected"
                    data-tip="本周所有计划班次设为全部应到（跳过加练 / 取消）">批量应到</button>
                  <button class="btn sm ghost" id="bulk-rest"
                    data-tip="本周所有计划班次设为全员休息（跳过加练 / 取消）">批量休息</button>
                  <button class="btn sm ghost" id="confirm-no-record"${noRecordCount ? "" : " disabled"}
                    data-tip="确认本周所有「未出勤 / 无记录」的班次">确认未记录${noRecordCount ? ` (${noRecordCount})` : ""}</button>
                  <button class="btn sm primary" id="add-extra">＋ 临时加练</button>` : ""}
        </div>
      </div>
      <div class="muted sm week-rules week-rules-line" style="margin-bottom:12px">
        <span>${esc(rulesLine)}</span>
      </div>
      ${qualityWarningsHTML(warnings, "schedule-quality")}
      ${weekOccs.length ? occurrenceTable(weekOccs, canEdit) : `<div class="empty">这一周还没有班次${canEdit ? "，先在「规则版本」里创建生效版本" : ""}</div>`}`;

    section.querySelector("#week-prev").onclick = async () => {
      if (weekOffset <= minWeekOffset()) return;
      weekOffset -= 1;
      await drawWeek();
      drawGrids();
    };
    section.querySelector("#week-next").onclick = async () => {
      if (weekOffset >= 1) return;
      weekOffset += 1;
      await drawWeek();
      drawGrids();
    };
    const versionsBtn = section.querySelector("#schedule-versions");
    if (versionsBtn) {
      versionsBtn.onclick = () => scheduleVersionsDialog(project, canEdit, refreshAll);
    }
    if (canEdit) {
      section.querySelector("#add-extra").onclick = () => createExtraDialog(project, refreshAll);
      section.querySelector("#copy-last-week").onclick = (ev) => copyLastWeek(
        project, weekStartIso, weekOccs, refreshAll, ev.currentTarget,
      );
      section.querySelector("#bulk-expected").onclick = (ev) => bulkAttendance(
        project, weekOccs, "expected", refreshAll, ev.currentTarget,
      );
      section.querySelector("#bulk-rest").onclick = (ev) => bulkAttendance(
        project, weekOccs, "rest", refreshAll, ev.currentTarget,
      );
      section.querySelector("#confirm-no-record").onclick = (ev) => confirmNoRecordWeek(
        project, weekOccs, refreshAll, ev.currentTarget,
      );
    }
    section.querySelectorAll("[data-act]").forEach((btn) => {
      if (!canEdit) return;
      btn.onclick = () => {
        const occ = weekOccs.find((item) => item.id === Number(btn.dataset.id));
        if (!occ) return;
        if (btn.dataset.act === "delete-extra") {
          deleteExtraOccurrence(occ, detailCache, refreshAll);
          return;
        }
        if (btn.dataset.act === "confirm-no-record") {
          confirmNoRecordOccurrence(occ, refreshAll);
          return;
        }
        adjustDialog(project, occ, detailCache, refreshAll);
      };
    });
    bindCountsButtons();
  };

  const refreshAll = async () => {
    closeAttendancePopover();
    detailCache.clear();
    // 规则版本 / 分配 / 项目设置可能变化；先重读元数据，再刷新日历与列表。
    await loadScheduleMeta();
    await loadCalendar();
    await drawWeek();
    // 请假 / 缺席 / 休息调整后，底部考勤名单也要立即刷新。
    await renderAttendanceSummary(el.querySelector("#schedule-attendance-body"), project.id);
  };

  const shiftMonth = async (delta) => {
    const next = calMonthStart(monthStart, delta);
    if (next.getTime() < minMonth().getTime() || next.getTime() > maxMonth().getTime()) return;
    monthStart = next;
    await loadCalendar();
  };

  el.querySelector("#cal-prev").onclick = () => shiftMonth(-1);
  el.querySelector("#cal-next").onclick = () => shiftMonth(1);
  el.querySelector("#cal-refresh").onclick = () => refreshAll();

  // 先读版本 / 分配 / 设置，再拿日历得到 Day1（决定列表最早可翻到哪一周），最后画周列表。
  await loadScheduleMeta();
  await loadCalendar();
  await drawWeek();
}

/** 项目备注只在设置页编辑；保存后同步设置页输入框（排班页不再显示周备注块）。 */
function syncProjectNote(note) {
  const settingsField = document.getElementById("proj-note");
  if (settingsField) settingsField.value = String(note ?? "");
}

function isoDay(date) {
  const pad = (n) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

function dayOffsetFrom(startIso, dateIso) {
  const [y1, m1, d1] = startIso.split("-").map(Number);
  const [y2, m2, d2] = dateIso.split("-").map(Number);
  return Math.round((Date.UTC(y2, m2 - 1, d2) - Date.UTC(y1, m1 - 1, d1)) / 86_400_000);
}

/* ---------------- 0.1.4：内嵌三个月日历 + 出勤确认 ---------------- */

function calMonthStart(base, offset) {
  return new Date(base.getFullYear(), base.getMonth() + offset, 1);
}

function calWindow(monthStart) {
  const first = new Date(monthStart.getFullYear(), monthStart.getMonth(), 1);
  const last = new Date(monthStart.getFullYear(), monthStart.getMonth() + 3, 0);
  return [isoDay(first), isoDay(last)];
}

function calStateLabel(code) {
  return CAL_STATE_LABEL[code] || code || "";
}

/* ---------------- B2-B 身份级出勤（一行 = 一个身份） ---------------- */

function characterIdOfRow(row) {
  const value = row && row.character_id;
  if (value == null || value === "") return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

function identityIdOfRow(row) {
  return trueIdentityIdOf(row);
}

/**
 * 出勤行 key：
 * - 有 identity_id → `identity:<id>`，同一角色的两条身份各占一行、互不覆盖；
 * - 老后端只有 character_id → 数字角色 ID（保持旧行为）。
 */
export function attendanceRowKey(row) {
  const identity = identityIdOfRow(row);
  if (identity != null) return `identity:${identity}`;
  const cid = characterIdOfRow(row);
  return cid == null ? "" : cid;
}

function parseAttendanceKey(key) {
  if (typeof key === "string" && key.startsWith("identity:")) {
    const id = Number(key.slice("identity:".length));
    return Number.isFinite(id) ? { kind: "identity", id } : null;
  }
  if (typeof key === "string" && key.startsWith("character:")) {
    const id = Number(key.slice("character:".length));
    return Number.isFinite(id) ? { kind: "character", id } : null;
  }
  const value = Number(key);
  return Number.isFinite(value) ? { kind: "character", id: value } : null;
}

function numberSet(values) {
  const set = new Set();
  for (const value of Array.isArray(values) ? values : []) {
    if (value == null || value === "") continue;
    const number = Number(value);
    if (Number.isFinite(number)) set.add(number);
  }
  return set;
}

function firstArray(source, keys) {
  for (const key of keys) {
    if (Array.isArray(source[key])) return source[key];
  }
  return null;
}

/**
 * 判断后端是否已按身份返回出勤：
 * 1. 显式 `identity_attendance` / `identity_ids`；
 * 2. attendance 行带 identity_id；
 * 3. 新命名的 `*_identity_ids` / `*_identities` 数组；
 * 4. 旧数组里的 ID 只命中身份、不命中角色；或同一角色有多身份且 ID 命中身份。
 * 没有任何出勤记录（计划班次）时，只要名册按身份返回（B2-A+）就按身份处理。
 */
function attendanceIdentityMode(source, roster) {
  const members = Array.isArray(roster) ? roster : [];
  if (source.identity_attendance === true || source.identity_ids === true) return true;
  const explicitKeys = [
    "expected_identity_ids", "leave_identity_ids", "absent_identity_ids",
    "rest_identity_ids", "actual_identity_ids", "present_identity_ids",
    "expected_identities", "leave_identities", "absent_identities",
    "rest_identities", "actual_identities", "present_identities",
  ];
  if (explicitKeys.some((key) => Array.isArray(source[key]))) return true;
  if (Array.isArray(source.attendance)
      && source.attendance.some((row) => row && row.identity_id != null)) return true;
  const values = [];
  for (const key of ["expected", "leave", "absent", "rest", "actual", "present", "extra", "sub"]) {
    if (Array.isArray(source[key])) values.push(...source[key]);
  }
  if (!values.length) return members.some((row) => identityIdOfRow(row) != null);
  const identityIds = new Set(members.map(identityIdOfRow).filter((id) => id != null));
  const charIds = new Set(members.map(characterIdOfRow).filter((id) => id != null));
  const numeric = values.map(Number).filter(Number.isFinite);
  if (!numeric.length) return false;
  const allIdentity = numeric.every((id) => identityIds.has(id));
  const allCharacter = numeric.every((id) => charIds.has(id));
  if (allIdentity && !allCharacter) return true;
  if (allIdentity && allCharacter) {
    // 身份 ID 与角色 ID 碰巧相同：同一角色有多身份时优先按身份解释。
    const counts = new Map();
    for (const id of members.map(characterIdOfRow).filter((id) => id != null)) {
      counts.set(id, (counts.get(id) || 0) + 1);
    }
    return [...counts.values()].some((count) => count > 1);
  }
  return false;
}

/** 统一整理身份 / 角色两套出勤集合与 attendance 行索引。 */
function attendanceSets(source, roster) {
  const members = Array.isArray(roster) ? roster : [];
  const rows = Array.isArray(source.attendance) ? source.attendance : [];
  const identityMode = attendanceIdentityMode(source, members);
  const readIdentity = (identityKeys, legacyKeys) => {
    const explicit = firstArray(source, identityKeys);
    if (explicit) return numberSet(explicit);
    if (identityMode) return numberSet(firstArray(source, legacyKeys));
    return new Set();
  };
  const identity = {
    expected: readIdentity(["expected_identity_ids", "expected_identities"], ["expected"]),
    leave: readIdentity(["leave_identity_ids", "leave_identities"], ["leave"]),
    absent: readIdentity(["absent_identity_ids", "absent_identities"], ["absent"]),
    rest: readIdentity(["rest_identity_ids", "rest_identities", "rest_ids"], ["rest"]),
    // 实到来自日志：优先显式身份数组；否则只能按角色回退。
    actual: numberSet(firstArray(source,
      ["actual_identity_ids", "actual_identities", "present_identity_ids", "present_identities"])),
    extra: readIdentity(["extra_identity_ids", "extra_identities"], ["extra", "sub"]),
  };
  const legacy = {
    expected: numberSet(source.expected),
    leave: numberSet(source.leave),
    absent: numberSet(source.absent),
    rest: numberSet(source.rest),
    actual: numberSet(firstArray(source, ["actual", "present"])),
    extra: numberSet(firstArray(source, ["extra", "substitute", "sub"])),
  };
  const rowsByIdentity = new Map();
  const rowsByCharacter = new Map();
  for (const row of rows) {
    if (!row) continue;
    const identityId = Number(row.identity_id);
    const hasIdentity = row.identity_id != null && row.identity_id !== ""
      && Number.isFinite(identityId);
    const cid = characterIdOfRow(row);
    if (hasIdentity) rowsByIdentity.set(identityId, row);
    else if (cid != null) rowsByCharacter.set(cid, row);
    const target = hasIdentity ? identity : legacy;
    const value = hasIdentity ? identityId : cid;
    if (value == null) continue;
    const status = String(row.status || "");
    if (isRestStatus(status) || row.is_rest === true) target.rest.add(value);
    else if (status === "leave") target.leave.add(value);
    else if (status === "absent") target.absent.add(value);
    else if (dialogAttendanceState(status) === "expected" && row.is_expected !== false) {
      target.expected.add(value);
    }
    if (row.is_actual === true || row.actual === true) target.actual.add(value);
    if ((row.in_expected === false || row.is_expected === false)
        && (isActualStatus(status) || row.is_actual === true || row.actual === true)) {
      target.extra.add(value);
    }
  }
  return { identityMode, identity, legacy, rowsByIdentity, rowsByCharacter, members };
}

/**
 * 班次详情 → 弹窗初始四状态。
 * 一行 = 一个身份：同一角色的两条身份分别取自己的状态，不再按 character_id 覆盖。
 * 未记录的计划班次默认在队身份为「应到」。
 */
export function attendanceStatusMap(detail, roster) {
  const source = detail || {};
  const members = Array.isArray(roster) ? roster
    : (Array.isArray(source.roster) ? source.roster : []);
  const sets = attendanceSets(source, members);
  const recorded = sets.rowsByIdentity.size > 0 || sets.rowsByCharacter.size > 0
    || ["identity", "legacy"].some((bucket) => ["expected", "leave", "absent", "rest", "actual", "extra"]
      .some((key) => sets[bucket][key].size > 0));
  const map = new Map();
  for (const member of members) {
    const identity = identityIdOfRow(member);
    const cid = characterIdOfRow(member);
    const key = attendanceRowKey(member);
    if (key === "") continue;
    const row = (identity != null ? sets.rowsByIdentity.get(identity) : null)
      || (cid != null ? sets.rowsByCharacter.get(cid) : null);
    const bucket = identity != null ? sets.identity : sets.legacy;
    const value = identity != null ? identity : cid;
    if (value == null) {
      map.set(key, "rest");
      continue;
    }
    if (bucket.rest.has(value) || isRestStatus(row && row.status) || (row && row.is_rest === true)) {
      map.set(key, "rest");
    } else if (bucket.leave.has(value) || (row && String(row.status) === "leave")) {
      map.set(key, "leave");
    } else if (bucket.absent.has(value) || (row && String(row.status) === "absent")) {
      map.set(key, "absent");
    } else if (bucket.expected.has(value)
        || (row && dialogAttendanceState(row.status) === "expected" && row.is_expected !== false)) {
      map.set(key, "expected");
    } else if (!recorded && member.in_team !== false) {
      map.set(key, "expected");
    } else {
      map.set(key, "rest");
    }
  }
  return map;
}

/** 实到（日志）key 集合：一行 = 一个身份；没有身份实到数据时按角色回退。 */
export function attendanceActualKeys(detail, roster) {
  const source = detail || {};
  const members = Array.isArray(roster) ? roster
    : (Array.isArray(source.roster) ? source.roster : []);
  const sets = attendanceSets(source, members);
  const keys = new Set();
  for (const member of members) {
    const identity = identityIdOfRow(member);
    const cid = characterIdOfRow(member);
    const key = attendanceRowKey(member);
    if (key === "") continue;
    const row = (identity != null ? sets.rowsByIdentity.get(identity) : null)
      || (cid != null ? sets.rowsByCharacter.get(cid) : null);
    let actual = false;
    if (identity != null) {
      actual = sets.identity.actual.has(identity);
      // 后端只给了按角色的 actual 时，按角色回退（旧口径）。
      if (!actual && sets.identity.actual.size === 0 && cid != null) {
        actual = sets.legacy.actual.has(cid);
      }
    } else if (cid != null) {
      actual = sets.legacy.actual.has(cid);
    }
    if (row && (row.is_actual === true || row.actual === true)) actual = true;
    if (actual) keys.add(key);
  }
  return keys;
}

/**
 * beta4-B1 四状态 → 后端调整载荷。
 * `expected` 包含请假 / 缺席（它们仍算应到），不包含休息；`rest` 始终回传（后端据此切四状态）。
 * B2-B：身份行用 `identity:<id>` key 时，主数组回传身份 ID；旧角色行继续回传角色 ID。
 */
export function attendanceSelectionFromStatuses(statuses) {
  const identity = { expected: [], leave: [], absent: [], rest: [] };
  const legacy = { expected: [], leave: [], absent: [], rest: [] };
  let sawIdentity = false;
  for (const [key, rawState] of statuses instanceof Map ? statuses : Object.entries(statuses || {})) {
    const parsed = parseAttendanceKey(key);
    if (!parsed) continue;
    if (parsed.kind === "identity") sawIdentity = true;
    const bucket = parsed.kind === "identity" ? identity : legacy;
    // B2-B 后端接受 "identity:N" / "character:N" 与纯数字；身份行显式带前缀，
    // 避免 identity id 与 character id 撞号时被旧口径解析成另一个身份。
    const id = parsed.kind === "identity" ? `identity:${parsed.id}` : parsed.id;
    const state = String(rawState || "expected");
    if (state === "rest") bucket.rest.push(id);
    else {
      bucket.expected.push(id);
      if (state === "leave") bucket.leave.push(id);
      else if (state === "absent") bucket.absent.push(id);
    }
  }
  const byId = (a, b) => {
    const parsedA = parseAttendanceKey(a);
    const parsedB = parseAttendanceKey(b);
    return (parsedA ? parsedA.id : 0) - (parsedB ? parsedB.id : 0);
  };
  for (const bucket of [identity, legacy]) {
    bucket.expected.sort(byId);
    bucket.leave.sort(byId);
    bucket.absent.sort(byId);
    bucket.rest.sort(byId);
  }
  if (!sawIdentity) return legacy;
  const result = {
    expected: identity.expected, leave: identity.leave,
    absent: identity.absent, rest: identity.rest,
  };
  // 同一张表里混有老角色行时才附带 character_* 名单；纯身份表不产生多余字段。
  if (legacy.expected.length || legacy.leave.length || legacy.absent.length || legacy.rest.length) {
    result.character_expected = legacy.expected;
    result.character_leave = legacy.leave;
    result.character_absent = legacy.absent;
    result.character_rest = legacy.rest;
  }
  return result;
}

/** 按当前四状态选择统计：e=应到 / a=实到（日志）/ l=请假 / b=缺席 / r=休息 / s=额外。 */
export function adjustCounts(selection, actualIds = []) {
  const expected = new Set(selection.expected || []);
  const list = actualIds instanceof Set ? [...actualIds]
    : (Array.isArray(actualIds) ? actualIds : []);
  const normalize = (value) => (typeof value === "string" ? value : Number(value));
  const comparable = (value) => {
    if (typeof value !== "string") return value;
    const parsed = parseAttendanceKey(value);
    return parsed ? parsed.id : value;
  };
  const expectedIds = new Set([...expected].map(comparable));
  const actual = [...new Set(list.map(normalize))]
    .filter((value) => (typeof value === "string" ? value.length > 0 : Number.isFinite(value)));
  return {
    e: expected.size,
    a: actual.length,
    l: (selection.leave || []).length,
    b: (selection.absent || []).length,
    r: (selection.rest || []).length,
    s: actual.filter((value) => !expectedIds.has(comparable(value))).length,
  };
}

/** 按名册位置算 8 坑覆盖（仅用于弹窗预览，权威判定在后端）。 */
function coveragePreview(roster, selection, actualIds = []) {
  const positions = new Map();
  for (const row of roster || []) {
    const key = attendanceRowKey(row);
    if (key !== "") positions.set(key, row.position);
    const cid = characterIdOfRow(row);
    if (cid != null) positions.set(cid, row.position);
    const identity = identityIdOfRow(row);
    if (identity != null) positions.set(identity, row.position);
  }
  const expectedSet = new Set(selection.expected || []);
  const covered = new Set();
  // 与后端一致：覆盖看「实际参战的人有没有覆盖 8 个位置」，多出来的应到 / 路人不会让覆盖变差。
  for (const id of actualIds || []) {
    const position = positions.get(id) || positions.get(Number(id));
    if (position) covered.add(position);
  }
  const missing = POSITION_ORDER.filter((position) => !covered.has(position));
  return { expected: expectedSet.size, full: missing.length === 0, missing };
}

/** 读取弹窗每行的四态下拉（应到 / 请假 / 缺席 / 休息）。 */
export function readAdjustStatuses(mask) {
  const statuses = new Map();
  (mask ? mask.querySelectorAll("tr[data-cid], tr[data-att-key]") : []).forEach((tr) => {
    const rawKey = tr.dataset.attKey;
    const key = rawKey != null && rawKey !== "" ? rawKey : Number(tr.dataset.cid);
    const parsed = parseAttendanceKey(key);
    if (!parsed) return;
    const picked = tr.querySelector("select.att-select");
    statuses.set(key, picked ? picked.value : "expected");
  });
  return statuses;
}

async function occurrenceDetailCached(cache, occId) {
  if (!cache.has(occId)) {
    const pending = api.occurrenceGet(occId).catch((err) => {
      cache.delete(occId);
      throw err;
    });
    cache.set(occId, pending);
  }
  return cache.get(occId);
}

/* 自绘人员浮层（替代原生 title） */
let attendancePopover = null;

function closeAttendancePopover() {
  if (attendancePopover) {
    attendancePopover.remove();
    attendancePopover = null;
  }
  document.removeEventListener("click", closeAttendancePopover, true);
  document.removeEventListener("keydown", attendancePopoverEsc, true);
}

function attendancePopoverEsc(ev) {
  if (ev.key === "Escape") closeAttendancePopover();
}

async function openAttendancePopover(anchor, occId, cache) {
  closeAttendancePopover();
  const pop = document.createElement("div");
  pop.className = "popover attendance-popover";
  pop.innerHTML = `<div class="muted sm">加载中…</div>`;
  document.body.append(pop);
  attendancePopover = pop;
  const rect = anchor.getBoundingClientRect();
  const width = Math.min(340, Math.max(260, window.innerWidth - 16));
  pop.style.left = `${Math.max(8, Math.min(rect.left + window.scrollX, window.innerWidth - width - 8))}px`;
  pop.style.top = `${rect.bottom + window.scrollY + 6}px`;
  setTimeout(() => {
    document.addEventListener("click", closeAttendancePopover, true);
    document.addEventListener("keydown", attendancePopoverEsc, true);
  }, 0);

  let detail;
  try {
    detail = await occurrenceDetailCached(cache, occId);
  } catch (e) {
    pop.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    return;
  }
  if (!pop.isConnected) return;
  const occ = detail.occurrence || {};
  const groups = attendanceGroups(detail);
  const rows = [];
  for (const group of groups) {
    rows.push(`<div class="pop-title">${esc(group.label)} <span class="muted">${group.ids.length}</span></div>`);
    for (const id of group.ids) {
      const person = attendancePerson(detail, id);
      rows.push(`<div class="pop-row" data-status="${esc(group.key)}">
        <span class="pop-name">${esc(nameWithServer(person.name, person.server))}</span>
        <span class="muted sm pop-job">${esc(person.job)}</span>
        <span class="badge ${group.tone}">${esc(group.label)}</span>
      </div>`);
    }
  }
  if (!rows.length) {
    rows.push(`<div class="muted sm" style="margin-bottom:6px">还没有出勤记录，下面是名册</div>`);
    const names = identityDisplayNames(detail.roster || []);
    for (const row of detail.roster || []) {
      rows.push(`<div class="pop-row"><span class="pop-name">${esc(
        nameWithServer(displayNameOf(names, row), row.server))}</span>
        <span class="muted sm">${esc(jobLabelText(row))}</span></div>`);
    }
  }
  let counts = occurrenceCounts(occ);
  // B2-B：身份级出勤按身份计数（同一角色两条身份分别计数），不再按 character_id 去重。
  const identityCounts = attendanceCountsByIdentity(detail);
  if (identityCounts) counts = identityCounts;
  const overflow = Math.max(0, counts.expected - POSITION_ORDER.length);
  const overflowNote = overflow > 0
    ? `<div class="pop-note">应到 ${counts.expected} 人：标准 8 人位之外额外 ${overflow} 人（仍按名册应到，不计缺员）</div>`
    : "";
  const extraMembers = occ.kind === "extra"
    ? `<div class="pop-note extra-members">${esc(extraMemberText({
      ...occ, member_ids: Array.isArray(detail.actual_identities)
        ? detail.actual_identities : occ.member_ids,
    }))}</div>` : "";
  const countText = `应到${counts.expected} 实到${counts.actual} 请假${counts.leave}`
    + ` 缺席${counts.absent} 休息${counts.rest} 额外${counts.extra}`;
  pop.innerHTML = `<div class="pop-head"><b>${fmtDate(occ.start_at)}</b>
      <span class="muted sm">${fmtTime(occ.start_at)}–${fmtTime(occ.end_at)}</span></div>
    <div class="pop-counts">${countText}</div>
    ${overflowNote}
    ${extraMembers}
    ${rows.join("")}`;
}

/** 身份级浮层计数；老后端 / 角色级详情返回 null（调用方继续用 occurrence 计数）。 */
export function attendanceCountsByIdentity(detail) {
  const source = detail || {};
  const roster = Array.isArray(source.roster) ? source.roster : [];
  if (!attendanceIdentityMode(source, roster)
      || !roster.some((row) => identityIdOfRow(row) != null)) return null;
  const groups = attendanceGroups(source);
  const countOf = (key) => {
    const group = groups.find((item) => item.key === key);
    return group ? group.ids.length : 0;
  };
  const statuses = attendanceStatusMap(source, roster);
  // 应到 = 所有非休息身份（请假 / 缺席仍算应到，实到的人也仍算应到）。
  const expected = [...statuses.values()].filter((state) => state !== "rest").length;
  return {
    expected,
    actual: countOf("present"),
    leave: countOf("leave"),
    absent: countOf("absent"),
    rest: countOf("rest"),
    extra: countOf("extra"),
  };
}

/** 名册 / 出勤行里的展示信息：一行 = 一个身份（有身份用后缀名，老数据按角色）。 */
function attendancePerson(detail, key) {
  const source = detail || {};
  const roster = Array.isArray(source.roster) ? source.roster : [];
  const parsed = parseAttendanceKey(key);
  if (!parsed) return { name: "未知", job: "" };
  if (parsed.kind === "identity") {
    const member = roster.find((row) => identityIdOfRow(row) === parsed.id);
    const row = (source.attendance || []).find((item) => Number(item.identity_id) === parsed.id);
    const base = member || row || {};
    const name = member
      ? displayNameOf(identityDisplayNames(roster), member)
      : (base.name || `身份 #${parsed.id}`);
    const job = jobLabelText(base);
    return { name, server: base.server || "", job };
  }
  const cid = parsed.id;
  const member = roster.find((row) => characterIdOfRow(row) === cid);
  const row = (source.attendance || []).find((item) => characterIdOfRow(item) === cid);
  const guest = (source.guests || []).find((item) => Number(item && item.character_id) === cid);
  const base = member || row || guest || {};
  const job = jobLabelText(base);
  return { name: base.name || `角色 #${cid}`, server: base.server || "", job };
}

function identityGroupKeySort(a, b) {
  const parsedA = parseAttendanceKey(a);
  const parsedB = parseAttendanceKey(b);
  return (parsedA ? parsedA.id : 0) - (parsedB ? parsedB.id : 0);
}

/**
 * beta4-B1 浮层分组：应到 / 实到 / 请假 / 缺席 / 休息 / 额外。
 * B2-B：按身份分组（同一角色两条身份各算各的）；没有身份字段的老响应保持角色分组。
 * 实到来自战斗日志（detail.actual），不参与手动编辑；休息不计入应到。
 */
export function attendanceGroups(detail) {
  const source = detail || {};
  const roster = Array.isArray(source.roster) ? source.roster : [];
  const identityMode = attendanceIdentityMode(source, roster)
    && roster.some((row) => identityIdOfRow(row) != null);
  if (identityMode) {
    const sets = attendanceSets(source, roster);
    const identityMembers = roster.filter((row) => identityIdOfRow(row) != null);
    const identityIds = new Set(identityMembers.map(identityIdOfRow));
    const charToIdentityKeys = new Map();
    for (const row of identityMembers) {
      const cid = characterIdOfRow(row);
      const key = `identity:${identityIdOfRow(row)}`;
      if (cid == null) continue;
      if (!charToIdentityKeys.has(cid)) charToIdentityKeys.set(cid, []);
      charToIdentityKeys.get(cid).push(key);
    }
    const asKeys = (values) => [...values].filter((id) => identityIds.has(id))
      .map((id) => `identity:${id}`);
    const expected = asKeys(sets.identity.expected);
    const leave = asKeys(sets.identity.leave);
    const absent = asKeys(sets.identity.absent);
    const rest = asKeys(sets.identity.rest);
    const extra = asKeys(sets.identity.extra);
    let actual = asKeys(sets.identity.actual);
    // 后端只给按角色的实到时，同一角色的所有身份都按这一场的角色实到展示。
    if (!sets.identity.actual.size && sets.legacy.actual.size) {
      actual = [];
      for (const [cid, keys] of charToIdentityKeys) {
        if (sets.legacy.actual.has(cid)) actual.push(...keys);
      }
    }
    // 路人 / 非身份实到：保留为 character:<id> 的额外行，不并进身份。
    for (const guest of source.guests || []) {
      const cid = Number(guest && guest.character_id);
      if (!Number.isFinite(cid)) continue;
      const key = `character:${cid}`;
      if (!charToIdentityKeys.has(cid) && !extra.includes(key)) extra.push(key);
    }
    for (const key of actual) if (!expected.includes(key)) extra.push(key);
    const actualSet = new Set(actual);
    for (const key of extra) actualSet.delete(key);
    const done = new Set([...leave, ...absent, ...rest, ...actualSet, ...extra]);
    const remainingExpected = expected.filter((key) => !done.has(key));
    const groups = [
      { key: "expected", label: "应到", tone: "", ids: remainingExpected },
      { key: "present", label: "实到", tone: "ok", ids: [...actualSet] },
      { key: "leave", label: "请假", tone: "warn", ids: leave },
      { key: "absent", label: "缺席", tone: "err", ids: absent },
      { key: "rest", label: "休息", tone: "rest", ids: rest },
      { key: "extra", label: "额外", tone: "practice", ids: extra },
    ];
    return groups.filter((group) => group.ids.length).map((group) => ({
      ...group, ids: [...new Set(group.ids)].sort(identityGroupKeySort),
    }));
  }

  const toSet = (values) => new Set((values || []).map((value) => Number(value)));
  const expected = toSet(source.expected);
  const leave = toSet(source.leave);
  const absent = toSet(source.absent);
  const rest = toSet(source.rest);
  const actual = toSet(source.actual ?? source.present);
  const extra = toSet(source.extra ?? source.substitute);
  for (const row of source.attendance || []) {
    const cid = Number(row.character_id);
    if (isRestStatus(row.status)) rest.add(cid);
    else if (String(row.status) === "leave") leave.add(cid);
    else if (String(row.status) === "absent") absent.add(cid);
    else if (isActualStatus(row.status) && row.is_expected !== false) actual.add(cid);
    if (row.is_actual === true || row.actual === true) actual.add(cid);
    if (row.is_rest === true) rest.add(cid);
    if (row.in_expected === false && row.is_expected === false
        && (isActualStatus(row.status) || row.is_actual === true || row.actual === true)) extra.add(cid);
  }
  for (const guest of source.guests || []) {
    if (guest && guest.character_id != null) extra.add(Number(guest.character_id));
  }
  for (const cid of actual) if (!expected.has(cid)) extra.add(cid);
  for (const cid of extra) actual.delete(cid);
  const done = new Set([...leave, ...absent, ...rest, ...actual, ...extra]);
  const remainingExpected = [...expected].filter((cid) => !done.has(cid));
  const groups = [
    { key: "expected", label: "应到", tone: "", ids: remainingExpected },
    { key: "present", label: "实到", tone: "ok", ids: [...actual] },
    { key: "leave", label: "请假", tone: "warn", ids: [...leave] },
    { key: "absent", label: "缺席", tone: "err", ids: [...absent] },
    { key: "rest", label: "休息", tone: "rest", ids: [...rest] },
    { key: "extra", label: "额外", tone: "practice", ids: [...extra] },
  ];
  return groups.filter((group) => group.ids.length).map((group) => ({
    ...group, ids: group.ids.sort((a, b) => a - b),
  }));
}

/** beta4：临时加练的默认时段（下一个整点起 2 小时）。 */
function defaultExtraRange() {
  const now = new Date();
  const start = new Date(now.getFullYear(), now.getMonth(), now.getDate(), now.getHours() + 1, 0, 0, 0);
  const end = new Date(start.getTime() + 2 * 3_600_000);
  return [start.getTime(), end.getTime()];
}

async function adjustDialog(project, occ, cache, onDone, options = {}) {
  const create = !!options.create;
  let roster = [];
  let detail = null;
  let actualIds = new Set();
  let statuses = new Map();
  let past = false;
  let recordedBefore = false;
  if (create) {
    let list;
    try {
      list = await api.roster(project.id);
    } catch (e) {
      return toast(e.message, true);
    }
    roster = Array.isArray(list) ? list : ((list && list.items) || []);
    if (!roster.length) return toast("名册还是空的，先到名册页添加角色", true);
    // 新加练默认：在队身份「应到」，已离队身份「休息」（休息不计入应到）。
    // B2-B：key 用身份 ID，同一角色的两条身份各占一行。
    statuses = new Map(roster.map((row) => [
      attendanceRowKey(row), row.in_team !== false ? "expected" : "rest",
    ]));
    actualIds = new Set();
    const [startAt, endAt] = defaultExtraRange();
    occ = {
      id: null, start_at: startAt, end_at: endAt, kind: "extra",
      plan_kind: "practice", state: "practice_planned", state_label: "计划加练",
    };
  } else {
    let loaded;
    try {
      loaded = await occurrenceDetailCached(cache, occ.id);
    } catch (e) {
      return toast(e.message, true);
    }
    detail = loaded;
    roster = detail.roster || [];
    if (!roster.length) return toast("名册还是空的，先到名册页添加角色", true);
    // B2-B：实到按身份集合；后端未给身份实到时按角色回退（legacy）。
    actualIds = attendanceActualKeys(detail, roster);
    statuses = attendanceStatusMap(detail, roster);
    past = occ.end_at < Date.now();
    recordedBefore = Boolean(detail.occurrence && detail.occurrence.recorded);
  }
  const handoverSource = create ? null : ((detail && detail.occurrence) || occ);
  const handoverBefore = !create && (occurrenceHasHandover(handoverSource)
    || occurrenceHasHandover(detail));
  const handoverInfo = create
    ? { candidates: null, required: HANDOVER_REQUIRED, enough: false }
    : occurrenceHandoverInfo(handoverSource, detail);
  const displayNames = identityDisplayNames(roster);
  const initialSelection = attendanceSelectionFromStatuses(statuses);
  const selectionSignature = (selection) => JSON.stringify(selection);
  const initialSignature = selectionSignature(initialSelection);
  const modes = create
    ? [["extra", "加练"]]
    : [["normal", "正常上班"], ["extra", "加练"],
      ["reschedule", "调班"], ["cancel", "取消本次"]];
  const checkedMode = create ? "extra" : "normal";

  const rowHTML = (r) => {
    const key = attendanceRowKey(r);
    const cid = characterIdOfRow(r);
    const identity = identityIdOfRow(r);
    const displayName = displayNameOf(displayNames, r);
    const isActual = actualIds.has(key);
    // 已有实到日志的人不能标「休息」（后端会因 rest 与 actual 重叠返回 422）。
    const state = isActual && statuses.get(key) === "rest"
      ? "expected" : (statuses.get(key) || "expected");
    const meta = [r.server, r.job ? jobInfo(r.job).full : "", r.position].filter(Boolean);
    const options = ATTENDANCE_DIALOG_STATES.map((option) => {
      const blocked = option.value === "rest" && isActual;
      return `<option value="${option.value}" ${option.value === state ? "selected" : ""}
        ${blocked ? "disabled" : ""}>${option.label}</option>`;
    }).join("");
    const attValue = identity != null ? identity : (cid == null ? "" : cid);
    return `<tr data-cid="${cid == null ? "" : cid}" data-identity="${identity == null ? "" : identity}"
      data-att-key="${esc(String(key))}" class="att-row state-${state}">
      <td class="att-member"><div class="roster-name">${displayNameHTML(displayName)}${meta.length
        ? ` <span class="muted sm att-member-meta">${esc(meta.join(" · "))}</span>` : ""}</div></td>
      <td class="c att-log-cell">${isActual
        ? `<span class="badge ok" data-tip="来自战斗日志 / 匹配场次，只读">实到</span>`
        : `<span class="muted" data-tip="没有匹配到战斗日志">—</span>`}</td>
      <td class="c att-state-cell">
        <select class="att-select" data-att="${attValue}" aria-label="${esc(displayName)} 出勤状态"
          ${isActual ? `data-tip="已有实到日志，不能标记休息"` : ""}>${options}</select>
      </td>
    </tr>`;
  };

  const m = modal({
    title: create
      ? "新建加练"
      : `调整 · ${fmtDate(occ.start_at)} ${fmtTime(occ.start_at)}–${fmtTime(occ.end_at)}`,
    body: `
      <div class="row adj-head" style="gap:8px">
        <span class="badge kind-${esc(occ.kind || "scheduled")}">${esc(occurrenceKindText(occ))}</span>
        <span class="badge state-${esc(occ.kind || "scheduled")}">${esc(occurrenceStateText(occ))}</span>
      </div>
      ${create ? "" : `<div class="handover-box">
        <label class="handover-check"><input type="checkbox" id="adj-handover"
          ${handoverBefore ? "checked" : ""}> 本班次含交接</label>
        <span class="muted sm handover-count" data-tip="候选人数 / 固定 8 人需求">
          候选 ${handoverInfo.candidates == null ? "—" : handoverInfo.candidates} / 需求 ${handoverInfo.required}</span>
        ${handoverInfo.candidates != null && !handoverInfo.enough
          ? `<span class="badge warn">候选不足 ${handoverInfo.required}</span>` : ""}
        ${handoverBefore ? occurrenceHandoverBadge(handoverSource, detail) : ""}
      </div>`}
      ${occ.kind === "extra" ? `<div class="adj-extra-members">${esc(extraMemberText(
        detail && Array.isArray(detail.actual_identities)
          ? { ...occ, member_ids: detail.actual_identities } : occ))}</div>` : ""}
      <div class="field"><label>班次</label>
        <div class="adjust-modes">${modes.map(([value, label]) => `<label class="adjust-mode">
          <input type="radio" name="adj-mode" value="${value}" ${value === checkedMode ? "checked" : ""}>${label}</label>`).join("")}</div>
      </div>
      <div class="row${create ? "" : " hidden"}" id="adj-time" style="gap:10px">
        <div class="field"><label>开始</label>
          <input id="adj-start" type="datetime-local" value="${toLocalInput(occ.start_at)}"></div>
        <div class="field"><label>结束</label>
          <input id="adj-end" type="datetime-local" value="${toLocalInput(occ.end_at)}"></div>
      </div>
      <p class="muted sm adjust-actual-note">每人只能选一个状态：应到 / 请假 / 缺席 / 休息。
        实到只按战斗日志显示，不能手动选择；休息不计入应到与 8 人覆盖，请假 / 缺席仍算应到。</p>
      <div class="table-wrap confirm-table"><table class="list att-table">
        <thead><tr><th>成员</th><th class="c att-log-col">实到（日志）</th><th class="c">状态</th></tr></thead>
        <tbody>${roster.map(rowHTML).join("")}</tbody>
      </table></div>
      <div class="confirm-summary hidden" id="adj-summary"></div>
      <div class="muted sm adjust-hint" id="adj-hint"></div>
      <div class="field"><label>备注</label>
        <input id="adj-note" type="text" maxlength="2000" placeholder="可留空" value="${esc(occ.note || "")}"></div>`,
    actions: [
      { label: "取消", onClick: (_, close) => close() },
      ...(create ? [] : [{
        label: "恢复默认",
        onClick: async (mask, close) => {
          const ok = await confirmDialog({
            title: "恢复默认",
            message: "恢复默认会清空这次调整的人员记录，并把调班改过的时间还原，确定？",
            confirmLabel: "恢复默认",
            danger: true,
          });
          if (!ok) return;
          try {
            await api.resetOccurrence(occ.id);
            cache.delete(occ.id);
            close();
            toast("已恢复默认");
            onDone();
          } catch (e) { toast(e.message, true); }
        },
      }]),
      {
        label: create ? "创建" : "保存", primary: true,
        onClick: async (mask, close) => {
          const mode = modeOf();
          const startAt = fromLocalInput(mask.querySelector("#adj-start").value);
          const endAt = fromLocalInput(mask.querySelector("#adj-end").value);
          if (create || mode === "reschedule") {
            if (!startAt || !endAt) return toast("时间格式不对", true);
            if (endAt <= startAt) return toast("结束时间必须晚于开始时间", true);
          }
          const note = mask.querySelector("#adj-note").value.trim();
          const handoverEl = mask.querySelector("#adj-handover");
          const handover = handoverEl ? handoverEl.checked : handoverBefore;
          const handoverChanged = !create && handover !== handoverBefore;
          const selection = attendanceSelectionFromStatuses(readAdjustStatuses(mask));
          const okBtn = mask.querySelector(".modal-actions .btn.primary");
          if (okBtn) okBtn.disabled = true;
          let handoverWarning = "";
          try {
            const selectionChanged = selectionSignature(selection) !== initialSignature;
            if (create) {
              // 先建加练；只有相对默认状态有改动（请假 / 缺席 / 休息）时才写人员，
              // 避免把还没打的加练写满记录。
              const created = await api.createExtra(project.id, startAt, endAt);
              const createdId = created && (created.id ?? (created.occurrence && created.occurrence.id));
              if (!createdId) throw new Error("创建加练失败：服务端没有返回班次 ID");
              if (selectionChanged) {
                // B2-B：身份行回传身份 ID（selection 已按 key 类型拆分），旧行回退角色 ID。
                await api.adjustOccurrence(createdId, {
                  mode: "extra",
                  expected: selection.expected, leave: selection.leave,
                  absent: selection.absent, rest: selection.rest, note,
                });
              }
              close();
              toast("已创建加练");
              onDone();
              return;
            }
            const body = { mode, note };
            if (handoverChanged || handover) body.handover = handover;
            if (mode === "reschedule") {
              // 时间没变时不要触发“调班”写入；否则某些老数据会在同一时间上
              // 被唯一约束误判为与自身冲突。
              const timeChanged = Number(startAt) !== Number(occ.start_at)
                || Number(endAt) !== Number(occ.end_at);
              if (timeChanged) {
                body.start_at = startAt;
                body.end_at = endAt;
              } else {
                body.mode = "normal";
              }
            }
            if (mode !== "cancel") {
              // 尚未产生记录 + 没有任何改动：不写人员，保持计划 / 未记录（新旧后端都适用）。
              // 有改动或已有记录时写入完整四状态选择，rest 始终回传（B1 用 rest 切换四状态）。
              const skipNoop = !recordedBefore && !selectionChanged;
              if (skipNoop) {
                body.expected = [];
                body.leave = [];
                body.absent = [];
                body.rest = [];
              } else {
                // B2-B：只回传四组名单；身份模式 = 身份 ID，legacy = 角色 ID。
                body.expected = selection.expected;
                body.leave = selection.leave;
                body.absent = selection.absent;
                body.rest = selection.rest;
              }
            }
            await api.adjustOccurrence(occ.id, body);
            if (handoverChanged) {
              // 交接单独走 PUT；老后端没有该接口时，上面的 adjust 载荷已经带了 handover。
              try {
                await api.occurrenceHandover(occ.id, { handover });
              } catch (e) {
                if (!isMissingEndpoint(e)) {
                  handoverWarning = `人员已保存，交接标记保存失败：${e.message}`;
                }
              }
              occurrenceHandoverCache.set(occ.id, handover);
            }
            cache.delete(occ.id);
            close();
            const doneText = mode === "cancel" ? "已取消本次"
              : mode === "reschedule" ? "已调班"
              : mode === "extra" ? "已标记加练" : "调整已保存";
            toast(handoverWarning || doneText, Boolean(handoverWarning));
            onDone();
          } catch (e) {
            if (okBtn) okBtn.disabled = false;
            toast(e.message, true);
          }
        },
      },
    ],
  });
  m.mask.classList.add("wide");

  function modeOf() {
    const picked = m.mask.querySelector('input[name="adj-mode"]:checked');
    return picked ? picked.value : "normal";
  }

  /** 当前四状态选择（纯函数，便于冒烟测试）。 */
  const currentSelection = () => attendanceSelectionFromStatuses(readAdjustStatuses(m.mask));

  const syncRow = (tr) => {
    const picked = tr.querySelector("select.att-select");
    const state = picked ? picked.value : "expected";
    tr.classList.remove("state-expected", "state-leave", "state-absent", "state-rest");
    tr.classList.add(`state-${state}`);
  };

  const drawSummary = () => {
    const box = m.mask.querySelector("#adj-summary");
    const hintBox = m.mask.querySelector("#adj-hint");
    if (!box) return;
    const mode = modeOf();
    const selection = currentSelection();
    const counts = adjustCounts(selection, actualIds);
    const cover = coveragePreview(roster, selection, actualIds);
    const hint = create
      ? "创建加练：默认在队成员应到；创建后可继续在日历里调整。"
      : mode === "cancel"
        ? "取消本次：保留历史人员记录，状态改为「取消」。"
        : mode === "reschedule"
          ? "调班：原先的时间会被记住，「恢复默认」时可还原。"
          : mode === "extra"
            ? "加练：计划类型记为加练，未到时间显示「计划加练」。"
            : "正常上班：应到 = 当天在队且未休息的成员；请假 / 缺席仍算应到。";
    const absentHint = !create && mode !== "cancel" && past && counts.b > 0 && counts.a === 0
      ? " 没有对应实到日志：标记为「缺席」的成员会按缺席记录，其余应到成员保持未记录。"
      : "";
    const coverText = coverSummaryText(cover, counts.a);
    const line = `应到 ${counts.e} · 实到（日志） ${counts.a} · 请假 ${counts.l}`
      + ` · 缺席 ${counts.b} · 休息 ${counts.r}`
      + (counts.s > 0 ? ` · 额外 ${counts.s}` : "")
      + ` · 覆盖 ${coverText}`;
    // 只有有内容时才显示这一行摘要；空摘要不保留空盒子。
    box.textContent = line;
    box.classList.toggle("hidden", !line);
    if (line) box.setAttribute("data-tip", line);
    else box.removeAttribute("data-tip");
    if (hintBox) {
      hintBox.textContent = `${hint} 实到只读（战斗日志），手动只设应到 / 请假 / 缺席 / 休息。${absentHint}`;
    }
  };

  const syncMode = () => {
    const mode = modeOf();
    const timeBox = m.mask.querySelector("#adj-time");
    if (timeBox) timeBox.classList.toggle("hidden", !(create || mode === "reschedule"));
    const canceling = mode === "cancel";
    const table = m.mask.querySelector(".confirm-table");
    if (table) table.classList.toggle("is-disabled", canceling);
    m.mask.querySelectorAll(".adjust-mode").forEach((label) => {
      const input = label.querySelector("input");
      label.classList.toggle("on", Boolean(input && input.checked));
    });
    m.mask.querySelectorAll("tr[data-cid]").forEach((tr) => {
      tr.querySelectorAll("select.att-select").forEach((select) => {
        select.disabled = canceling;
      });
      syncRow(tr);
    });
    drawSummary();
  };

  m.mask.querySelectorAll('input[name="adj-mode"]').forEach((radio) => {
    radio.onchange = syncMode;
  });
  m.mask.querySelectorAll("tr[data-cid]").forEach((tr) => {
    tr.querySelectorAll("select.att-select").forEach((select) => {
      select.onchange = () => { syncRow(tr); drawSummary(); };
    });
  });
  syncMode();
}

/** beta4：临时加练复用「调整」弹窗的创建模式（默认 kind=extra），去掉旧的开始+时长表单。 */
function createExtraDialog(project, reload) {
  adjustDialog(project, null, new Map(), reload, { create: true });
}

/** beta4-A：删除临时加练（仅 kind=extra；计划班次不能删除）。 */
async function deleteExtraOccurrence(occ, cache, reload) {
  const ok = await confirmDialog({
    title: "删除临时加练",
    message: `删除 ${fmtDate(occ.start_at)} ${fmtTime(occ.start_at)}–${fmtTime(occ.end_at)} 的临时加练？该班次的出勤记录会一起删除。`,
    confirmLabel: "删除",
    danger: true,
  });
  if (!ok) return;
  try {
    await api.deleteOccurrence(occ.id);
    if (cache) cache.delete(occ.id);
    occurrenceHandoverCache.delete(occ.id);
    toast("已删除临时加练");
    if (reload) reload();
  } catch (e) { toast(e.message, true); }
}

/* ------------------------------------------------------------ P1 手动批量操作 */

/** 批量操作目标：非加练 / 非取消的计划班次（0.5.0 没有额外的跳过条件）。 */
function bulkTargets(occs) {
  return (Array.isArray(occs) ? occs : []).filter((occ) => occ
    && occ.id != null && occ.kind !== "extra" && occ.kind !== "canceled");
}

function occurrenceWeekday(occ) {
  const date = new Date(Number(occ && occ.start_at));
  return Number.isFinite(date.getTime()) ? (date.getDay() + 6) % 7 : -1;
}

function occurrenceClock(occ) {
  const date = new Date(Number(occ && occ.start_at));
  return Number.isFinite(date.getTime())
    ? `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}` : "";
}

/**
 * P1「复制上周」：按星期几把上周同一档班次的应到 / 请假 / 缺席 / 休息复制到本周。
 * 实到（actual）不复制——实到仍由日志匹配；所有写入都走 adjust API，且必须手动确认。
 */
async function copyLastWeek(project, weekStartIso, weekOccs, reload, button) {
  const targets = bulkTargets(weekOccs);
  if (!targets.length) return toast("本周没有可复制的计划班次", true);
  const monday = new Date(`${weekStartIso}T00:00:00`);
  if (!Number.isFinite(monday.getTime())) return toast("周起始日期无效", true);
  const lastStart = new Date(monday.getFullYear(), monday.getMonth(), monday.getDate() - 7);
  const lastEnd = new Date(monday.getFullYear(), monday.getMonth(), monday.getDate());
  let lastOccs = [];
  try {
    const payload = await api.occurrences(project.id, lastStart.getTime(), lastEnd.getTime());
    lastOccs = Array.isArray(payload) ? payload
      : ((payload && (payload.occurrences || payload.items)) || []);
  } catch (e) {
    toast(e.message, true);
    return;
  }
  const buckets = new Map();
  for (const occ of lastOccs) {
    const weekday = occurrenceWeekday(occ);
    if (weekday < 0) continue;
    if (!buckets.has(weekday)) buckets.set(weekday, []);
    buckets.get(weekday).push(occ);
  }
  if (!buckets.size) return toast("上周没有可复制的班次", true);
  const ok = await confirmDialog({
    title: "复制上周",
    message: `把上周同一星期几的应到 / 请假 / 缺席 / 休息复制到本周 ${targets.length} 个计划班次？\n实到仍以日志为准；只处理计划班次（跳过加练 / 取消）。`,
    confirmLabel: "复制",
  });
  if (!ok) return;
  if (button) button.disabled = true;
  let done = 0;
  let failed = 0;
  let skipped = 0;
  for (const target of targets) {
    const weekday = occurrenceWeekday(target);
    const bucket = buckets.get(weekday) || [];
    const clock = occurrenceClock(target);
    const source = bucket.find((occ) => occurrenceClock(occ) === clock) || bucket[0] || null;
    if (!source) { skipped += 1; continue; }
    try {
      const detail = await api.occurrenceGet(source.id);
      const expected = Array.isArray(detail.expected_identities) ? detail.expected_identities : [];
      const leave = Array.isArray(detail.leave_identities) ? detail.leave_identities : [];
      const absent = Array.isArray(detail.absent_identities) ? detail.absent_identities : [];
      const rest = Array.isArray(detail.rest_identities) ? detail.rest_identities : [];
      if (!expected.length && !rest.length) { skipped += 1; continue; }
      await api.adjustOccurrence(target.id, {
        mode: "normal", expected, leave, absent, rest,
      });
      done += 1;
    } catch {
      failed += 1;
    }
  }
  if (button) button.disabled = false;
  toast(`复制上周：成功 ${done}${skipped ? ` · 跳过 ${skipped}` : ""}${failed ? ` · 失败 ${failed}` : ""}`,
    failed > 0);
  if (reload) reload();
}

/**
 * 当日全体应到身份（assignment 闭区间）：优先 detail.roster 的日期范围，
 * 避免沿用上一次 rest 记录导致「批量应到」漏掉被标休息的人。
 */
function occurrenceActiveMembers(detail, occ) {
  const rows = Array.isArray(detail && detail.roster) ? detail.roster : [];
  const day = String((occ && occ.occ_date) || "").slice(0, 10)
    || (occ && occ.start_at ? isoDay(new Date(Number(occ.start_at))) : "");
  const ids = [];
  for (const row of rows) {
    if (!row) continue;
    const start = String(row.starts_on || row.joined_on || "");
    const end = String(row.ends_on || "");
    const left = String(row.left_on || "");
    if (day && start && start > day) continue;
    if (day && end && end < day) continue;
    if (day && left && day >= left) continue;
    const id = row.identity_id ?? row.assignment_id ?? row.id;
    if (id != null) ids.push(id);
  }
  if (ids.length) return [...new Set(ids.map(Number).filter(Number.isFinite))];
  return (Array.isArray(detail && detail.expected_identities)
    ? detail.expected_identities : []).map(Number).filter(Number.isFinite);
}

/**
 * P1 批量应到 / 批量休息（全部走 adjust API）：
 * - 先读当天 detail 的 assignment 成员，显式写 expected / rest，避免沿用旧休息记录；
 * - expected：expected=全体应到 + rest=[]；
 * - rest：expected=[] + rest=全体应到。
 */
async function bulkAttendance(project, weekOccs, mode, reload, button) {
  const targets = bulkTargets(weekOccs);
  const rest = mode === "rest";
  if (!targets.length) return toast("本周没有可调整的计划班次", true);
  const ok = await confirmDialog({
    title: rest ? "批量休息" : "批量应到",
    message: rest
      ? `把本周 ${targets.length} 个计划班次设为全员休息？\n只处理计划班次（跳过加练 / 取消）。`
      : `把本周 ${targets.length} 个计划班次设为全部应到？\n已有请假 / 缺席 / 休息会被覆盖；只处理计划班次（跳过加练 / 取消）。`,
    confirmLabel: rest ? "全部休息" : "全部应到",
  });
  if (!ok) return;
  if (button) button.disabled = true;
  let done = 0;
  let failed = 0;
  for (const target of targets) {
    try {
      const detail = await api.occurrenceGet(target.id);
      const members = occurrenceActiveMembers(detail, target);
      if (!members.length) { failed += 1; continue; }
      if (!rest) {
        await api.adjustOccurrence(target.id, {
          mode: "normal", expected: members, rest: [],
        });
      } else {
        await api.adjustOccurrence(target.id, {
          mode: "normal", expected: [], rest: members,
        });
      }
      done += 1;
    } catch {
      failed += 1;
    }
  }
  if (button) button.disabled = false;
  toast(`批量${rest ? "休息" : "应到"}：成功 ${done}${failed ? ` · 失败 ${failed}` : ""}`, failed > 0);
  if (reload) reload();
}

/** 单个「未记录确认」：空人员确认，只把状态落到已确认，不写出勤记录。 */
async function confirmNoRecordOccurrence(occ, reload) {
  if (!occ || occ.id == null) return;
  const ok = await confirmDialog({
    title: "确认无记录",
    message: `确认 ${fmtDate(occ.start_at)} 这班没有出勤记录？\n不会写入任何应到 / 实到成员。`,
    confirmLabel: "确认无记录",
  });
  if (!ok) return;
  try {
    await api.confirmOccurrence(occ.id, { expected: [], actual: [], leave: [] });
    toast("已确认无记录");
    if (reload) reload();
  } catch (e) {
    toast(isMissingEndpoint(e) ? "当前后端未提供无记录确认接口" : e.message, true);
  }
}

/** P1 批量「确认未记录」：只处理状态为 no_record 的班次。 */
async function confirmNoRecordWeek(project, weekOccs, reload, button) {
  const targets = (Array.isArray(weekOccs) ? weekOccs : []).filter((occ) => occ
    && occ.id != null && occurrenceStateCode(occ) === "no_record");
  if (!targets.length) return toast("本周没有待确认的未记录班次", true);
  const ok = await confirmDialog({
    title: "确认未记录",
    message: `本周有 ${targets.length} 个「未出勤 / 无记录」的班次。\n全部确认没有出勤记录？不会写入任何成员。`,
    confirmLabel: "全部确认",
  });
  if (!ok) return;
  if (button) button.disabled = true;
  let done = 0;
  let failed = 0;
  for (const occ of targets) {
    try {
      await api.confirmOccurrence(occ.id, { expected: [], actual: [], leave: [] });
      done += 1;
    } catch {
      failed += 1;
    }
  }
  if (button) button.disabled = false;
  toast(`确认未记录：成功 ${done}${failed ? ` · 失败 ${failed}` : ""}`, failed > 0);
  if (reload) reload();
}

/* ------------------------------------------------------------ P0 规则版本 */

/**
 * 规则版本弹窗：列出 label / 生效日期 / 星期时间规则，并支持新建 / 编辑 / 删除。
 * 后端形状未定时按 rules / weekday_rules / weekdays 三种写法读取；保存优先发嵌套 rules，
 * 422 时退回 weekdays + 单组起止时间的扁平写法。
 */
export function scheduleVersionsDialog(project, canEdit, reload) {
  const W = ["", "周一", "周二", "周三", "周四", "周五", "周六", "周日"];
  let versions = [];
  let editingId = null;
  let busy = false;
  let apiMissing = false;

  const m = modal({
    title: "规则版本",
    body: `<div class="muted sm">加载中…</div>`,
    actions: [{ label: "关闭", onClick: (_, close) => close() }],
  });
  m.mask.classList.add("versions-modal");
  const box = m.bodyEl;

  // 结束小时允许 24（= 当天 24:00），用于回填后端 end_minute=1440 的规则。
  const hours = (sel, include24 = false) => Array.from({ length: include24 ? 25 : 24 }, (_, i) =>
    `<option value="${i}" ${i === sel ? "selected" : ""}>${String(i).padStart(2, "0")}</option>`).join("");
  const mins = (sel) => Array.from({ length: 60 }, (_, i) =>
    `<option value="${i}" ${i === sel ? "selected" : ""}>${String(i).padStart(2, "0")}</option>`).join("");

  const versionLabel = (version) => versionLabelText(version);

  const DEFAULT_RULE = { weekdays: [], start_minute: 20 * 60, end_minute: 22 * 60 };
  const emptyDraft = () => ({
    label: "", starts_on: "", ends_on: "",
    rows: [{ ...DEFAULT_RULE, weekdays: [] }],
  });
  const draftFromVersion = (version) => {
    const editorRows = versionRuleEditorRows(version);
    return {
      label: versionLabel(version),
      starts_on: String(version && (version.starts_on || version.start_on
        || version.start_date) || "").slice(0, 10),
      ends_on: String(version && (version.ends_on || version.end_on
        || version.end_date) || "").slice(0, 10),
      rows: editorRows.length ? editorRows : [{ ...DEFAULT_RULE, weekdays: [] }],
    };
  };
  let draft = emptyDraft();

  /** 把当前表单读回 draft（标签 / 日期 / 每个时段的星期与起止）。 */
  const readDraftFromDOM = () => {
    const labelEl = box.querySelector("#sv-label");
    if (!labelEl) return;
    const startsEl = box.querySelector("#sv-starts");
    const endsEl = box.querySelector("#sv-ends");
    draft = {
      label: labelEl.value || "",
      starts_on: startsEl ? startsEl.value || "" : "",
      ends_on: endsEl ? endsEl.value || "" : "",
      rows: [...box.querySelectorAll("[data-sv-row]")].map((rowEl) => {
        const startH = rowEl.querySelector("[data-sv-start-h]");
        const startM = rowEl.querySelector("[data-sv-start-m]");
        const endH = rowEl.querySelector("[data-sv-end-h]");
        const endM = rowEl.querySelector("[data-sv-end-m]");
        return {
          weekdays: [...rowEl.querySelectorAll("[data-sv-day]:checked")]
            .map((input) => Number(input.dataset.svDay))
            .filter((day) => Number.isInteger(day) && day >= 1 && day <= 7),
          start_minute: Number(startH ? startH.value : 20) * 60 + Number(startM ? startM.value : 0),
          end_minute: Number(endH ? endH.value : 22) === 24
            ? 1440
            : Number(endH ? endH.value : 22) * 60 + Number(endM ? endM.value : 0),
        };
      }),
    };
  };

  const showPreview = (rows, title) => {
    const previewBox = box.querySelector("#sv-preview-box");
    if (previewBox) previewBox.innerHTML = versionPreviewHTML(rows, title);
  };

  const ruleRowsHTML = () => {
    if (!draft.rows.length) {
      return `<div class="muted sm version-rule-empty">还没有时段；点下面「＋ 添加时段」新增。</div>`;
    }
    const toMinute = (value, fallback) => {
      const number = Number(value);
      return Number.isFinite(number) && number >= 0 ? Math.round(number) : fallback;
    };
    return draft.rows.map((row, index) => {
      const selectedDays = new Set((row.weekdays || []).map((day) => Number(day)));
      const startMinute = Math.max(0, Math.min(1439, toMinute(row.start_minute, 20 * 60)));
      const rawEnd = Math.max(0, Math.min(1440, toMinute(row.end_minute, 22 * 60)));
      const endH = rawEnd === 1440 ? 24 : Math.floor(rawEnd / 60);
      const endM = rawEnd === 1440 ? 0 : rawEnd % 60;
      const startH = Math.floor(startMinute / 60);
      const startM = startMinute % 60;
      return `<div class="version-days version-rule-row" data-sv-row="${index}">
        <div class="day-segs" role="group" aria-label="星期">
          ${[1, 2, 3, 4, 5, 6, 7].map((day) =>
            `<label class="day-seg" data-tip="${W[day]}"><input type="checkbox" data-sv-day="${day}"
              ${selectedDays.has(day) ? "checked" : ""}><span>${W[day].slice(1)}</span></label>`).join("")}
        </div>
        <div class="rule-time">
          <select data-sv-start-h aria-label="开始小时">${hours(startH)}</select>
          <span class="time-colon">:</span>
          <select data-sv-start-m aria-label="开始分钟">${mins(startM)}</select>
          <span class="time-sep">–</span>
          <select data-sv-end-h aria-label="结束小时">${hours(endH, true)}</select>
          <span class="time-colon">:</span>
          <select data-sv-end-m aria-label="结束分钟" ${endH === 24 ? "disabled" : ""}>${mins(endM)}</select>
        </div>
        <button class="btn sm ghost danger version-rule-del" type="button"
          data-sv-del-row="${index}" aria-label="删除该时段" data-tip="删除该时段">✕</button>
      </div>`;
    }).join("");
  };

  const draw = () => {
    const editing = editingId == null ? null
      : versions.find((version) => Number(version.id) === Number(editingId)) || null;
    const rows = versions.length ? versions.map((version) => {
      const id = version.id;
      const buttons = id != null ? `<span class="row">
        <button class="btn sm ghost" data-version-preview="${esc(id)}">预览 14 天</button>
        ${canEdit ? `<button class="btn sm ghost" data-version-edit="${esc(id)}">编辑</button>
        <button class="btn sm ghost danger" data-version-del="${esc(id)}">删除</button>` : ""}
      </span>` : "";
      return `<div class="version-row${editingId != null && Number(editingId) === Number(id) ? " editing" : ""}"
        data-version="${esc(id == null ? "" : id)}">
        <div class="version-row-main">
          <b>${esc(versionLabel(version))}</b>
          <span class="muted sm mono">${esc(versionDateText(version))}</span>
        </div>
        <div class="muted sm version-row-rules">${esc(versionRulesText(version))}</div>
        ${buttons}
      </div>`;
    }).join("") : `<div class="muted sm">还没有规则版本。</div>`;

    box.innerHTML = `
      ${apiMissing ? `<div class="badge warn">当前后端未提供规则版本接口，只能查看</div>` : ""}
      <div class="version-list">${rows}</div>
      ${canEdit ? `<div class="version-form">
        <div class="version-form-head">
          <b class="sm">${editing ? "编辑版本" : "新建版本"}</b>
          <span class="row" style="gap:8px">
            <button class="btn sm primary" id="sv-save" type="button" ${apiMissing ? "disabled" : ""}>
              ${editing ? "保存修改" : "创建版本"}</button>
            <button class="btn sm ghost" id="sv-cancel-edit" type="button">取消</button>
          </span>
        </div>
        <div class="version-grid">
          <div class="field"><label>版本名称</label>
            <input id="sv-label" type="text" maxlength="80" placeholder="例如：开荒期 / 稳定期" value="${esc(draft.label)}"></div>
          <div class="field"><label>开始日期（可选）</label>
            <input id="sv-starts" type="date" value="${esc(draft.starts_on)}">
            <span class="muted sm">留空 = Day1 / 最早日期，由后端解析；结束留空 = 一直生效。</span></div>
          <div class="field"><label>结束日期</label>
            <input id="sv-ends" type="date" value="${esc(draft.ends_on)}"></div>
        </div>
        <div class="version-rule-head">
          <b class="sm">时段</b>
          <span class="muted sm">每个时段可勾选多个星期；同一星期不能重叠。</span>
        </div>
        <div class="version-rule-rows" id="sv-rule-rows">${ruleRowsHTML()}</div>
        <div class="version-rule-actions">
          <button class="btn sm ghost" id="sv-add-row" type="button">＋ 添加时段</button>
          <span class="row" style="gap:8px">
            <button class="btn sm ghost" id="sv-preview" type="button">预览未来 14 天</button>
            ${editing ? `<button class="btn sm ghost" id="sv-reset" type="button">新建</button>` : ""}
          </span>
        </div>
        <div id="sv-preview-box" class="version-preview" aria-live="polite"></div>
        <p class="muted sm version-help">每个时段单独设置星期与起止时间；开始 = 结束会拒绝，同一星期内不能重叠，
          最多 ${MAX_SCHEDULE_VERSION_RULES} 条规则（多选星期会展开）。跨夜按次日处理。
          保存后按生效区间重建尚未执行的计划班次，已有出勤 / 实际场次保留。</p>
      </div>` : ""}`;

    box.querySelectorAll("[data-version-edit]").forEach((btn) => {
      btn.onclick = () => {
        const version = versions.find((row) => Number(row.id) === Number(btn.dataset.versionEdit));
        editingId = Number(btn.dataset.versionEdit);
        // 编辑已有版本：按 version.rules 载入多个时段（同一时间合并成一行）。
        draft = version ? draftFromVersion(version) : emptyDraft();
        draw();
      };
    });
    box.querySelectorAll("[data-version-preview]").forEach((btn) => {
      btn.onclick = () => {
        const version = versions.find((row) => Number(row.id) === Number(btn.dataset.versionPreview));
        if (!version) return;
        showPreview(versionPreviewRows(version, isoDay(new Date()), 14),
          `「${versionLabel(version)}」未来 14 天`);
      };
    });
    const formPreviewBtn = box.querySelector("#sv-preview");
    if (formPreviewBtn) {
      formPreviewBtn.onclick = () => {
        readDraftFromDOM();
        const checked = validateScheduleVersionRows(draft.rows);
        if (!checked.ok) return toast(checked.error, true);
        const draftVersion = {
          starts_on: draft.starts_on || null,
          ends_on: draft.ends_on || null,
          rules: checked.rules,
        };
        showPreview(versionPreviewRows(draftVersion, isoDay(new Date()), 14), "当前表单 · 未来 14 天");
      };
    }
    // 多时段：添加 / 删除行。先读回当前表单，避免重绘时丢掉未保存的标签 / 日期。
    const addRowBtn = box.querySelector("#sv-add-row");
    if (addRowBtn) {
      addRowBtn.onclick = () => {
        readDraftFromDOM();
        if (draft.rows.length >= MAX_SCHEDULE_VERSION_RULES) {
          return toast(`最多 ${MAX_SCHEDULE_VERSION_RULES} 个时段`, true);
        }
        draft.rows.push({ ...DEFAULT_RULE, weekdays: [] });
        draw();
      };
    }
    box.querySelectorAll("[data-sv-del-row]").forEach((btn) => {
      btn.onclick = () => {
        readDraftFromDOM();
        const index = Number(btn.dataset.svDelRow);
        if (!Number.isInteger(index) || index < 0 || index >= draft.rows.length) return;
        draft.rows.splice(index, 1);
        draw();
      };
    });
    // 结束小时选 24:00 时分钟固定为 00 并禁用，避免出现 24:30 这类越界时间。
    box.querySelectorAll("[data-sv-end-h]").forEach((select) => {
      const minute = select.closest("[data-sv-row]")
        ? select.closest("[data-sv-row]").querySelector("[data-sv-end-m]") : null;
      if (!minute) return;
      const syncEndMinute = () => {
        const is24 = select.value === "24";
        if (is24) minute.value = "0";
        minute.disabled = is24;
      };
      select.onchange = syncEndMinute;
      syncEndMinute();
    });
    box.querySelectorAll("[data-version-del]").forEach((btn) => {
      btn.onclick = async () => {
        if (busy) return;
        const version = versions.find((row) => Number(row.id) === Number(btn.dataset.versionDel));
        const ok = await confirmDialog({
          title: "删除规则版本",
          message: `删除「${version ? versionLabel(version) : "这条版本"}」？`,
          confirmLabel: "删除",
          danger: true,
        });
        if (!ok) return;
        busy = true;
        try {
          try {
            await api.scheduleVersionDelete(btn.dataset.versionDel);
          } catch (e) {
            if (!isMissingEndpoint(e)) throw e;
            // 兼容把资源放在项目路径下的后端：/projects/{id}/schedule-versions/{vid}。
            await api.scheduleVersionDelete(btn.dataset.versionDel, project.id);
          }
          if (editingId != null && Number(editingId) === Number(btn.dataset.versionDel)) {
            editingId = null;
            draft = emptyDraft();
          }
          toast("规则版本已删除");
          await refreshVersions();
          if (reload) reload();
        } catch (e) {
          if (isMissingEndpoint(e)) apiMissing = true;
          toast(isMissingEndpoint(e) ? "当前后端未提供规则版本接口" : e.message, true);
          draw();
        } finally { busy = false; }
      };
    });
    const resetForm = () => { editingId = null; draft = emptyDraft(); draw(); };
    const cancelEdit = box.querySelector("#sv-cancel-edit");
    if (cancelEdit) cancelEdit.onclick = resetForm;
    const resetBtn = box.querySelector("#sv-reset");
    if (resetBtn) resetBtn.onclick = resetForm;
    const saveBtn = box.querySelector("#sv-save");
    if (saveBtn) {
      saveBtn.onclick = async () => {
        if (busy) return;
        readDraftFromDOM();
        const labelValue = String(draft.label || "").trim();
        const startsValue = draft.starts_on || null;
        const endsValue = draft.ends_on || null;
        if (!labelValue) return toast("先填写版本名称", true);
        if (startsValue && endsValue && startsValue > endsValue) {
          return toast("结束日期不能早于开始日期", true);
        }
        // 多时段校验：每行至少一个星期、开始 != 结束、同一星期不重叠、展开后 <= 50 条。
        const checked = validateScheduleVersionRows(draft.rows);
        if (!checked.ok) return toast(checked.error, true);
        const rulesBody = checked.rules;
        // 开始日期可选：留空 / 清空 = 不限开始日期（自最初生效）。
        // 新建时不发该字段，编辑清空时显式发 null，两者后端都落为 NULL。
        const startsField = startsValue || (editingId != null ? null : undefined);
        const nestedBody = { label: labelValue, ends_on: endsValue, rules: rulesBody };
        if (startsField !== undefined) {
          nestedBody.starts_on = startsField;
        }
        busy = true;
        saveBtn.disabled = true;
        try {
          const send = (body) => {
            if (editingId == null) return api.scheduleVersionCreate(project.id, body);
            return api.scheduleVersionUpdate(editingId, body).catch((e) => {
              if (!isMissingEndpoint(e)) throw e;
              // 兼容把资源放在项目路径下的后端：/projects/{id}/schedule-versions/{vid}。
              return api.scheduleVersionUpdate(editingId, body, project.id);
            });
          };
          await send(nestedBody);
          editingId = null;
          draft = emptyDraft();
          apiMissing = false;
          toast("规则版本已保存");
          await refreshVersions();
          if (reload) reload();
        } catch (e) {
          if (isMissingEndpoint(e)) apiMissing = true;
          toast(isMissingEndpoint(e) ? "当前后端未提供规则版本接口" : e.message, true);
          // 保存失败时保留已填的版本表单，只恢复按钮状态。
        } finally {
          busy = false;
          if (saveBtn) saveBtn.disabled = apiMissing;
        }
      };
    }
  };

  const refreshVersions = async () => {
    try {
      versions = normalizeScheduleVersions(await api.scheduleVersions(project.id));
      apiMissing = false;
    } catch (e) {
      if (isMissingEndpoint(e)) apiMissing = true;
      else toast(e.message, true);
    }
    draw();
  };

  (async () => {
    try {
      versions = normalizeScheduleVersions(await api.scheduleVersions(project.id));
    } catch (e) {
      if (isMissingEndpoint(e)) apiMissing = true;
      else toast(e.message, true);
    }
    draw();
  })();
}

/** 后端没有对应接口时返回 404/405；用于把「未上线」降级成提示而不是控制台异常。 */
function isMissingEndpoint(error) {
  return Boolean(error) && (error.status === 404 || error.status === 405);
}

/* ------------------------------------------------------------ 战斗记录 */

function sessionCoverBadge(cover, session) {
  if (!cover) return `<span class="muted sm">—</span>`;
  const map = {
    full: ["全员", "full"], short: ["缺员", "short"], none: ["无人", "none"],
    partial: ["缺员", "short"],
    "全员": ["全员", "full"], "缺员": ["缺员", "short"], "无人": ["无人", "none"],
  };
  const [base, cls] = map[cover] || [cover, ""];
  // 后端 cover_label 带位置计数：全员 8/8 / 缺员 6/8 / 无人 0/8。
  const text = ((session && String(session.cover_label || "").trim()) || base)
    .replace(/^无队员/, "无人");
  const list = session && Array.isArray(session.participants) ? session.participants : null;
  const count = list ? list.length : (Number(session && session.participant_count) || 0);
  const suffix = count ? ` · ${count} 人` : "";
  return `<span class="badge ${cls}">${esc(text)}${suffix}</span>`;
}

/** 参战名单自绘浮层：点击场次覆盖 badge 打开，视口内定位，点外部 / Esc 关闭。 */
let sessionPopover = null;

function closeSessionPopover() {
  if (sessionPopover) {
    sessionPopover.remove();
    sessionPopover = null;
  }
  document.removeEventListener("click", sessionPopoverClick, true);
  document.removeEventListener("keydown", sessionPopoverEsc, true);
}

function sessionPopoverClick(ev) {
  // 点浮层内部（选中文字 / 滚动）不关闭，只有点外部才关。
  if (sessionPopover && sessionPopover.contains(ev.target)) return;
  closeSessionPopover();
}

function sessionPopoverEsc(ev) {
  if (ev.key === "Escape") closeSessionPopover();
}

function placePopover(pop, anchor) {
  const margin = 8;
  const rect = anchor.getBoundingClientRect();
  const width = pop.offsetWidth || 340;
  const height = pop.offsetHeight || 260;
  const maxLeft = Math.max(margin, window.innerWidth - width - margin);
  const left = Math.max(margin, Math.min(rect.left, maxLeft)) + window.scrollX;
  let top = rect.bottom + window.scrollY + 6;
  if (rect.bottom + height + 6 > window.innerHeight && rect.top - height - 6 > 0) {
    top = rect.top + window.scrollY - height - 6;
  }
  const maxTop = window.scrollY + Math.max(margin, window.innerHeight - height - margin);
  pop.style.left = `${left}px`;
  pop.style.top = `${Math.max(window.scrollY + margin, Math.min(top, maxTop))}px`;
}

/**
 * B2-B 单场位置接口的响应归一化：接受裸数组 / {items:[...]} / {positions:[...]}。
 * item 里的 `position` = 有效位置，`identity_position` / `roster_position` = 身份默认位置，
 * `override`（字符串或 true + position）表示本场覆盖。
 */
export function normalizeFightPositions(data) {
  const list = Array.isArray(data) ? data
    : ((data && (data.items || data.positions || data.rows || data.participants)) || []);
  if (!Array.isArray(list)) return [];
  const positionOf = (value) => {
    const text = String(value || "").trim().toUpperCase();
    return POSITION_ORDER.includes(text) ? text : null;
  };
  return list.filter((row) => row && typeof row === "object").map((row) => {
    const identityRaw = row.identity_id ?? row.identityId
      ?? (row.identity && row.identity.id);
    const characterRaw = row.character_id ?? row.characterId
      ?? (row.character && row.character.id);
    const identityId = identityRaw == null || identityRaw === "" ? null : Number(identityRaw);
    const characterId = characterRaw == null || characterRaw === "" ? null : Number(characterRaw);
    const overrideRaw = row.override ?? row.override_position ?? row.fight_position;
    let override = positionOf(typeof overrideRaw === "string" ? overrideRaw : "");
    if (override == null && (overrideRaw === true || row.has_override === true
        || row.is_override === true)) {
      override = positionOf(row.position ?? row.effective_position ?? row.effective);
    }
    const identityPosition = positionOf(row.identity_position ?? row.roster_position
      ?? row.default_position ?? (row.identity && row.identity.position));
    const position = positionOf(row.position ?? row.effective_position ?? row.effective)
      || override || identityPosition;
    return {
      identity_id: Number.isFinite(identityId) ? identityId : null,
      character_id: Number.isFinite(characterId) ? characterId : null,
      assignment_id: row.assignment_id ?? row.assignmentId ?? null,
      assignment_label: String(row.assignment_label || row.assignmentLabel || "").trim(),
      assignment_status: String(row.assignment_status || row.assignmentStatus || "").trim(),
      name: String(row.name || (row.identity && row.identity.name) || "").trim(),
      server: row.server ?? (row.identity && row.identity.server) ?? "",
      identity_label: String(row.identity_label || "").trim(),
      job: row.job ?? (row.identity && row.identity.job) ?? null,
      job_label: row.job_label ?? null,
      role: row.role ?? null,
      position,
      identity_position: identityPosition,
      session_position: positionOf(row.session_position),
      override,
      is_primary: row.is_primary === true,
      in_team: row.in_team === true,
      is_participant: Object.prototype.hasOwnProperty.call(row, "is_participant")
        ? row.is_participant === true : undefined,
      is_member: row.is_member !== false,
      is_guest: row.is_guest === true,
    };
  });
}

/** 参战名单 + 单场位置覆盖 → 浮层行；位置接口缺字段时回落身份 / 名册位置。 */
export function fightPositionRows(participants, positions) {
  const participantList = Array.isArray(participants) ? participants : [];
  const posRows = normalizeFightPositions(positions);
  const byIdentity = new Map();
  const byCharacter = new Map();
  for (const row of posRows) {
    if (row.identity_id != null) byIdentity.set(row.identity_id, row);
    if (row.character_id != null) byCharacter.set(row.character_id, row);
  }
  const rows = [];
  const used = new Set();
  for (const person of participantList) {
    if (!person || typeof person !== "object") continue;
    const identity = person.identity_id ?? person.identityId ?? null;
    const character = person.character_id ?? person.characterId ?? null;
    const rawIdentity = identity == null || identity === "" ? null : Number(identity);
    const rawCharacter = character == null || character === "" ? null : Number(character);
    const identityId = Number.isFinite(rawIdentity) ? rawIdentity : null;
    const characterId = Number.isFinite(rawCharacter) ? rawCharacter : null;
    const hit = (identityId != null ? byIdentity.get(identityId) : null)
      || (characterId != null ? byCharacter.get(characterId) : null)
      || null;
    if (hit) used.add(hit);
    rows.push({
      identity_id: identityId ?? (hit ? hit.identity_id : null),
      character_id: characterId ?? (hit ? hit.character_id : null),
      assignment_id: person.assignment_id ?? (hit ? hit.assignment_id : null),
      assignment_label: person.assignment_label ?? (hit ? hit.assignment_label : ""),
      assignment_status: person.assignment_status ?? (hit ? hit.assignment_status : ""),
      name: person.name || (hit && hit.name) || "",
      server: person.server || (hit && hit.server) || "",
      identity_label: person.identity_label || (hit && hit.identity_label) || "",
      job: person.job ?? (hit && hit.job) ?? null,
      job_label: person.job_label ?? (hit && hit.job_label) ?? null,
      role: person.role ?? (hit && hit.role) ?? null,
      position: (hit && hit.position) || person.position || null,
      identity_position: (hit && hit.identity_position) || person.identity_position || null,
      session_position: (hit && hit.session_position) || person.session_position || null,
      override: hit ? hit.override : null,
      is_primary: person.is_primary ?? (hit ? hit.is_primary : false),
      in_team: person.in_team ?? (hit ? hit.in_team : false),
      is_participant: true,
      is_member: person.is_member ?? (hit ? hit.is_member : true),
      is_guest: person.is_guest === true || (hit ? hit.is_guest : false),
    });
  }
  // 参战名单为空（详情接口失败）时，从位置接口里只取 is_participant 的身份，
  // 不再把整个名册目录塞进浮层。
  if (!participantList.length) {
    for (const row of posRows) {
      if (used.has(row)) continue;
      if (row.is_participant === false) continue;
      rows.push(row);
    }
  }
  return rows;
}

/**
 * 参战者的名册匹配状态（后端 0.5.0 字段）：
 * - `matched` → 名册已匹配，展示完整身份（含位置）；
 * - `unassigned` / `no_roster` → 不展示位置，只展示名字 / 服务器 / 职业；
 * 分组仍用 `no_roster` 区分队员与路人；没有新字段的旧后端按
 * is_guest / identity_id / assignment_id 降级。
 */
function participantAssignmentInfo(p) {
  const row = p || {};
  const raw = String(row.assignment_status || row.assignmentStatus || "").trim().toLowerCase()
    .replace(/-/g, "_");
  const label = String(row.assignment_label || row.assignmentLabel || row.identity_label || "").trim();
  if (raw === "no_roster" || raw === "noroster" || raw === "guest"
      || raw === "not_in_roster" || raw === "no_roster_member") {
    return { status: "no_roster", text: "路人", cls: "warn" };
  }
  if (raw === "unassigned" || raw === "unmatched" || raw === "un_matched"
      || raw === "no_assignment" || raw === "no_match" || raw === "not_matched") {
    return { status: "unassigned", text: "无对应分配", cls: "warn" };
  }
  if (raw === "matched" || raw === "assigned" || raw === "member"
      || raw === "in_roster") {
    return { status: "matched", text: label || "已匹配分配", cls: "ok" };
  }
  if (row.is_guest || row.is_member === false) {
    return { status: "no_roster", text: "路人", cls: "warn" };
  }
  if (row.assignment_id != null || row.identity_id != null) {
    return { status: "matched", text: label || "已匹配分配", cls: "ok" };
  }
  // 旧场次接口没有 identity_id 时，角色在名册里但当天没有对应成员 → 未分配。
  return { status: "unassigned", text: "无对应分配", cls: "" };
}

function participantIsGuest(p) {
  return participantAssignmentInfo(p).status === "no_roster";
}

/**
 * 参战者只显示一条身份记录，不再重复姓名 / 职业 / 分配徽标：
 * - 名册已匹配：`名字 · 服务器 · 位置 · 职业`；
 * - 路人或身份未匹配：`名字 · 服务器 · 职业`（不显示位置）。
 */
function participantIdentityText(p, displayName) {
  const name = nameWithServer(displayName || p.name || "未知", p.server || "");
  const matched = participantAssignmentInfo(p).status === "matched";
  const position = matched ? String(p.position || "").trim() : "";
  const job = jobLabelText(p);
  return [name, position, job].filter(Boolean).join(" · ");
}

function participantRowHTML(p, key, displayName) {
  return `<div class="pop-row" data-status="${key}">
    <span class="pop-name">${esc(participantIdentityText(p, displayName))}</span>
  </div>`;
}

/** 单场参战浮层的人员表（0.5.0 只读）：只展示身份记录，不能在这里改。 */
export function fightParticipantsHTML(rows) {
  if (!rows || !rows.length) {
    return `<div class="muted sm" style="margin-top:8px">这场战斗还没有参战记录</div>`;
  }
  const displayNames = identityDisplayNames(rows);
  const groups = [
    ["member", "队员", (p) => !participantIsGuest(p)],
    ["guest", "路人", (p) => participantIsGuest(p)],
  ];
  const blocks = [];
  for (const [key, label, match] of groups) {
    const groupRows = rows.filter(match);
    if (!groupRows.length) continue;
    blocks.push(`<div class="pop-title">${label} <span class="muted">${groupRows.length}</span></div>`);
    for (const p of groupRows) {
      const displayName = displayNameOf(displayNames, p) || p.name || "未知";
      blocks.push(participantRowHTML(p, key, displayName));
    }
  }
  return blocks.join("");
}

export function sessionParticipantsHTML(session) {
  const participants = session.participants || [];
  if (!participants.length) {
    const count = session.fixed_member_count != null ? Number(session.fixed_member_count) : null;
    return `<div class="muted sm" style="margin-top:8px">${Number.isFinite(count)
      ? `固定队参与 ${count} 人（当前接口未返回参战明细）`
      : "这场活动还没有参战记录"}</div>`;
  }
  const groups = [
    ["member", "队员", (p) => !participantIsGuest(p)],
    ["guest", "路人", (p) => participantIsGuest(p)],
  ];
  const blocks = [];
  for (const [key, label, match] of groups) {
    const rows = participants.filter(match);
    if (!rows.length) continue;
    blocks.push(`<div class="pop-title">${label} <span class="muted">${rows.length}</span></div>`);
    for (const p of rows) {
      blocks.push(participantRowHTML(p, key, p.name));
    }
  }
  // 兜底：后端未给 is_member / is_guest 时不让名单消失。
  if (!blocks.length) {
    for (const p of participants) {
      blocks.push(participantRowHTML(p, "member", p.name));
    }
  }
  return blocks.join("");
}

function openSessionPopover(anchor, session, project = null, me = false, options = {}) {
  closeSessionPopover();
  closeAttendancePopover();
  const membersOnly = !!options.membersOnly;
  const pop = document.createElement("div");
  pop.className = "popover session-popover";
  pop.dataset.session = String(session.id);
  pop.innerHTML = `<div class="muted sm">加载中…</div>`;
  document.body.append(pop);
  sessionPopover = pop;
  placePopover(pop, anchor);
  setTimeout(() => {
    document.addEventListener("click", sessionPopoverClick, true);
    document.addEventListener("keydown", sessionPopoverEsc, true);
  }, 0);

  // 0.5.0：参战浮层只读。位置来自后端参与者行，分配信息来自
  // assignment_status / assignment_label；这里不再提供任何位置覆盖编辑。
  const draw = () => {
    if (!pop.isConnected) return;
    let participants = session.participants || [];
    if (membersOnly) participants = participants.filter((p) => !participantIsGuest(p));
    const fallbackMembers = Number(session.fixed_member_count);
    const members = participants.length
      ? participants.filter((p) => !participantIsGuest(p)).length
      : (Number.isFinite(fallbackMembers) ? fallbackMembers : 0);
    const guests = participants.filter(participantIsGuest).length;
    const total = participants.length || members;
    const missing = membersOnly ? "" : (session.missing_positions || []).join(" / ");
    const countLine = membersOnly
      ? `固定队参与 ${members} 人`
      : `参战 ${total} 人 · 队员 ${members} · 路人 ${guests}`;
    pop.innerHTML = `<div class="pop-head"><b>${fmtDate(session.start_at)}</b>
        <span class="muted sm">${fmtTime(session.start_at)}–${fmtTime(session.end_at)}</span></div>
      <div class="pop-counts">${countLine}
        ${missing ? ` · 缺 ${esc(missing)}` : ""}</div>
      ${sessionParticipantsHTML({ ...session, participants })}`;
    if (pop.isConnected) placePopover(pop, anchor);
  };
  draw();
  if (pop.isConnected) placePopover(pop, anchor);
}

/**
 * 单场「参战」浮层（0.5.0 只读）。
 * 位置 / 分配信息全部来自后端 participants；不再读写 /fights/{id}/positions。
 */
async function openFightPopover(anchor, fight, project = null, me = false) {
  closeSessionPopover();
  closeAttendancePopover();
  const pop = document.createElement("div");
  pop.className = "popover session-popover fight-popover";
  pop.dataset.fight = String(fight.id);
  pop.innerHTML = `<div class="muted sm">加载中…</div>`;
  document.body.append(pop);
  sessionPopover = pop;
  placePopover(pop, anchor);
  setTimeout(() => {
    document.addEventListener("click", sessionPopoverClick, true);
    document.addEventListener("keydown", sessionPopoverEsc, true);
  }, 0);

  let detail = fight || {};
  try {
    const loaded = await api.fight(fight.id).catch(() => null);
    if (loaded && typeof loaded === "object") detail = loaded;
  } catch { /* 详情失败时用列表行兜底 */ }
  if (!pop.isConnected) return;
  const participantSource = (detail.participants && detail.participants.length)
    ? detail.participants : (fight.participants || []);
  const rows = fightPositionRows(participantSource, null);

  const draw = () => {
    if (!pop.isConnected) return;
    const members = rows.filter((p) => !participantIsGuest(p)).length;
    const guests = rows.filter(participantIsGuest).length;
    const missing = (detail.missing_positions || fight.missing_positions || []).join(" / ");
    const cover = detail.cover || detail.roster_cover || fight.cover || fight.roster_cover;
    const coverLabel = detail.cover_label || fight.cover_label;
    pop.innerHTML = `<div class="pop-head"><b>${fmtDate(detail.start_at || fight.start_at)}</b>
        <span class="muted sm">${fmtTime(detail.start_at || fight.start_at)}–${fmtTime(detail.end_at || fight.end_at)}
          · ${esc(fmtDur(detail.dur_ms ?? fight.dur_ms))}</span></div>
      <div class="pop-counts">参战 ${rows.length} 人 · 队员 ${members} · 路人 ${guests}
        · 覆盖 ${coverBadge(cover, coverLabel)}${missing ? ` · 缺 ${esc(missing)}` : ""}</div>
      ${fightParticipantsHTML(rows)}`;
    if (pop.isConnected) placePopover(pop, anchor);
  };
  draw();
}

const SESSION_PAGE_SIZE = 20;

function sessionPagerHTML(data) {
  const page = Number(data.page) || 1;
  const pages = Number(data.pages) || 1;
  const total = Number(data.total) || 0;
  if (!total) return "";
  return `<div class="pager">
    <button class="btn sm ghost" data-page="prev" ${page <= 1 ? "disabled" : ""}>上一页</button>
    <span class="muted sm">第 ${page}/${pages} 页</span>
    <button class="btn sm ghost" data-page="next" ${page >= pages ? "disabled" : ""}>下一页</button>
    <span class="muted sm">共 ${total} 场活动</span>
  </div>`;
}

/**
 * 战斗记录列表（0.5.0：不再单独占一个 Tab，挂在进度页图表下方）。
 * 仍然支持分页 / 展开单场 / 点击参战名单；导入入口留在设置页。
 */
async function renderBattleRecords(host, project, me, expanded = new Set(), page = 1, logLinks = {}) {
  const data = await api.sessions(project.id, { page, pageSize: SESSION_PAGE_SIZE });
  const sessions = (data && data.items) || [];
  const total = Number(data && data.total) || 0;
  // 0.1.8：战斗记录不再展示「上班/加练」标记列；kind 仍保留在 API / 日历 / 出勤里。
  const cols = 6;

  host.innerHTML = `
    <div class="section-head">
      <h2>战斗记录</h2>
      <div class="row">
        <span class="muted sm">共 ${total} 场活动</span>
      </div>
    </div>
    ${sessions.length ? `<div class="table-wrap"><table class="list session-table"><thead><tr>
      <th>日期</th><th>时间</th><th>场次</th><th>参战</th><th>日志</th><th class="actions-col">操作</th>
    </tr></thead><tbody>${sessions.map((s) => `<tr data-session="${s.id}">
      <td>${fmtDate(s.start_at)}</td>
      <td class="num">${fmtTime(s.start_at)}–${fmtTime(s.end_at)}</td>
      <td class="num">${s.fight_count} 场 / ${s.kill_count} 击杀</td>
      <td class="cover-cell cell-clickable" data-session-pop="${s.id}" title="查看参战名单" role="button" tabindex="0">${sessionCoverBadge(s.cover, s)}</td>
      <td class="num">${s.report_code
        ? `<a href="${esc(fflogsReportUrl({ host: s.report_host, code: s.report_code }))}" target="_blank" rel="noopener noreferrer">报告 ↗</a>`
        : "—"}</td>
      <td class="actions"><div class="cell-actions">
        <button class="btn sm ghost" data-expand="${s.id}">展开</button>
      </div></td>
    </tr>`).join("")}</tbody></table></div>` : `<div class="empty">还没有导入日志，去「设置」贴 logs 链接</div>`}
    ${sessionPagerHTML(data)}`;

  host.querySelectorAll("[data-expand]").forEach((btn) => {
    btn.onclick = () => toggleSessionFights(
      host, project, me, Number(btn.dataset.expand), btn, cols, expanded, page, logLinks,
    );
  });
  // beta4：整个「参战」单元格可点击，打开同一参战名单浮层。
  host.querySelectorAll("[data-session-pop]").forEach((cell) => {
    const open = () => {
      const session = sessions.find((s) => s.id === Number(cell.dataset.sessionPop));
      if (session) openSessionPopover(cell, session, project, me);
    };
    cell.onclick = open;
    cell.onkeydown = (ev) => {
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        open();
      }
    };
  });
  host.querySelectorAll("[data-page]").forEach((btn) => {
    btn.onclick = () => {
      const next = btn.dataset.page === "prev" ? (Number(data.page) || 1) - 1 : (Number(data.page) || 1) + 1;
      if (next < 1 || next > (Number(data.pages) || 1) || next === Number(data.page)) return;
      closeSessionPopover();
      renderBattleRecords(host, project, me, expanded, next, logLinks).catch((e) => {
        if (host.isConnected) host.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
      });
    };
  });

  for (const sessionId of expanded) {
    const btn = host.querySelector(`[data-expand="${sessionId}"]`);
    if (btn) toggleSessionFights(host, project, me, sessionId, btn, cols, expanded, page, logLinks);
  }
}

async function toggleSessionFights(el, project, me, sessionId, btn, colspan = 6,
                                    expanded = new Set(), page = 1, logLinks = {}) {
  const projectId = project.id;
  const existing = el.querySelector(`tr[data-detail="${sessionId}"]`);
  if (existing) {
    existing.remove();
    btn.textContent = "展开";
    expanded.delete(sessionId);
    return;
  }
  btn.disabled = true;
  try {
    const fights = await api.fights(projectId, sessionId);
    // 0.1.9：阶段列用 canonical P1..Pn（击杀也显示它真正打到的阶段）。
    // beta4：阶段列不再挂 title / tooltip；列顺序 时间 | 时长 | 阶段 | boss% | 参战 | 结果。
    const rows = fights.map((f) => {
      const phaseText = Number(f.last_phase) > 0 ? `P${f.last_phase}` : (f.phase || "—");
      const log = logLinks[f.id]
        ? `<a href="${esc(logLinks[f.id])}" target="_blank" rel="noopener noreferrer">FFLogs ↗</a>`
        : "—";
      return `<tr>
      <td>${fmtTime(f.start_at)}</td>
      <td class="num">${fmtDur(f.dur_ms)}</td>
      <td>${esc(phaseText)}</td>
      <td class="num">${f.is_kill ? "—" : (f.boss_pct != null ? f.boss_pct.toFixed(1) + "%" : "—")}</td>
      <td class="cover-cell cell-clickable" data-fight-pop="${f.id}" title="查看该场参战名单" role="button" tabindex="0">${coverBadge(f.cover || f.roster_cover, f.cover_label)}</td>
      <td>${f.is_kill ? `<span class="badge ok">击杀</span>` : `<span class="badge">未过本</span>`}</td>
      <td>${log}</td>
    </tr>`;
    }).join("");
    const row = document.createElement("tr");
    row.dataset.detail = String(sessionId);
    row.innerHTML = `<td colspan="${colspan}" style="background:rgba(255,255,255,.02)">
      <table class="list"><thead><tr><th>时间</th><th>时长</th><th>阶段</th><th>boss%</th><th>参战</th><th>结果</th><th>日志</th></tr></thead>
      <tbody>${rows}</tbody></table></td>`;
    const fightById = new Map((fights || []).map((fight) => [Number(fight.id), fight]));
    row.querySelectorAll("[data-fight-pop]").forEach((cell) => {
      const open = () => {
        const fight = fightById.get(Number(cell.dataset.fightPop));
        if (fight) {
          // 0.5.0：单场参战浮层只读，不再有保存后重拉列表的操作。
          openFightPopover(cell, fight, project, me);
        }
      };
      cell.onclick = open;
      cell.onkeydown = (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          open();
        }
      };
    });
    btn.closest("tr").after(row);
    btn.textContent = "收起";
    expanded.add(sessionId);
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
  }
}

/* ------------------------------------------------------------ 进度 */

function fflogsReportUrl(report) {
  const isGlobal = ["global", "www", "intl"].includes(report.host);
  const base = isGlobal ? "https://www.fflogs.com" : "https://cn.fflogs.com";
  return `${base}/reports/${encodeURIComponent(report.code)}`;
}

function fightReportLinks(fights, reports) {
  const rows = (reports || []).filter((r) => r && r.code && r.start_at)
    .slice().sort((a, b) => a.start_at - b.start_at);
  const links = {};
  if (!rows.length) return links;
  for (const fight of fights || []) {
    let hit = null;
    for (const report of rows) {
      if (report.start_at <= fight.start_at) hit = report;
      else break;
    }
    if (hit && fight.start_at - hit.start_at <= 24 * 3_600_000) {
      links[fight.id] = fflogsFightUrl(hit, fight.fight_id);
    }
  }
  return links;
}

function fflogsFightUrl(report, fightId) {
  const base = fflogsReportUrl(report);
  return fightId != null ? `${base}#fight=${encodeURIComponent(fightId)}` : base;
}

function fightLogLinks(fights, reports) {
  const rows = (reports || []).filter((r) => r && r.code && r.start_at)
    .slice().sort((a, b) => a.start_at - b.start_at);
  const links = {};
  if (!rows.length) return links;
  for (const fight of fights || []) {
    let hit = null;
    for (const report of rows) {
      if (report.start_at <= fight.start_at) hit = report;
      else break;
    }
    if (hit && fight.start_at - hit.start_at <= 24 * 3_600_000) {
      links[fight.id] = fflogsFightUrl(hit, fight.fight_id);
    }
  }
  return links;
}

function progressPct(value) {
  if (value == null || !Number.isFinite(Number(value))) return "—";
  return `${Math.round(Number(value))}%`;
}

/** 最远总进度标签：`总进度 42% · 最远 P3 剩余 40%`。 */
function bestProgressLabel(summary) {
  const total = summary && (summary.best_total_progress ?? summary.best_fight_pct);
  const phase = summary ? summary.furthest_phase : null;
  const boss = summary ? summary.boss_remaining : null;
  const hasTotal = total != null && Number.isFinite(Number(total));
  if (!hasTotal && phase == null) return "—";
  const head = `总进度 ${hasTotal ? progressPct(total) : "—"}`;
  if (phase == null) return head;
  return `${head} · 最远 P${phase} 剩余 ${progressPct(boss)}`;
}

/**
 * 只保留有 bossPercentage 或击杀的 canonical 阶段，用于“分阶段进度”下拉。
 * 0.1.9 起 label 形如 `P1: Living Liquid`；同时收集短名供 tooltip 使用。
 * 选项始终来自项目全部战斗，不受时间范围筛选影响。
 */
function progressPhaseOptions(fights) {
  const phases = new Set();
  const names = new Map();
  for (const fight of fights || []) {
    if (!fight) continue;
    if (fight.is_kill || fight.boss_pct != null) {
      const label = fightPhaseLabel(fight);
      phases.add(label);
      if (fight.phase_name && !names.has(label)) names.set(label, fight.phase_name);
    }
  }
  return { options: sortPhases([...phases]), names };
}

/** 下拉里只显示 P1..P4；完整 canonical 标签放 option title。 */
function phaseOptionText(label) {
  const match = /^P(\d+)/.exec(String(label || ""));
  return match ? `P${match[1]}` : String(label || "—");
}

const DAY_MS = 24 * 60 * 60 * 1000;
const FIGHT_FETCH_PAGE = 500;
const PROGRESS_RANGES = [
  ["all", "全部"],
  ["7", "最近一周"],
  ["14", "最近两周"],
  ["30", "30天"],
];
const PROGRESS_RANGE_TITLES = {
  all: "项目内全部战斗",
  "7": "以最后一场战斗为基准的最近 7 天",
  "14": "以最后一场战斗为基准的最近 14 天",
  "30": "以最后一场战斗为基准的最近 30 天",
};

/** 分类日期轴 / 时间筛选都以浏览器本地日为准。 */
function localDayStart(ms) {
  const date = new Date(ms);
  return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
}

function parseDayInput(value) {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(value || ""));
  if (!match) return null;
  const stamp = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3])).getTime();
  return Number.isFinite(stamp) ? stamp : null;
}

/** 时间范围筛选：全部 / 最近 N 天（以最后一场战斗为基准）/ 自定义日期（含端点）。 */
export function filterFightsByRange(fights, { range = "all", from = "", to = "" } = {}) {
  const rows = fights || [];
  if (range === "all") return rows.slice();
  if (range === "custom") {
    let start = parseDayInput(from);
    let end = parseDayInput(to);
    if (start == null && end == null) return rows.slice();
    if (start != null && end != null && start > end) [start, end] = [end, start];
    return rows.filter((fight) => {
      const stamp = Number(fight && fight.start_at);
      if (!Number.isFinite(stamp)) return false;
      if (start != null && stamp < start) return false;
      if (end != null && stamp >= end + DAY_MS) return false;
      return true;
    });
  }
  const days = Number(range);
  if (!Number.isFinite(days) || days <= 0) return rows.slice();
  const stamps = rows.map((fight) => Number(fight && fight.start_at)).filter(Number.isFinite);
  if (!stamps.length) return [];
  const latest = Math.max(...stamps);
  const end = localDayStart(latest) + DAY_MS;
  const start = localDayStart(latest) - (days - 1) * DAY_MS;
  return rows.filter((fight) => {
    const stamp = Number(fight.start_at);
    return Number.isFinite(stamp) && stamp >= start && stamp < end;
  });
}

/** 单场总进度（100 - fight_pct，击杀 100）；API 已提供 total_progress 时优先使用。 */
function totalProgressOf(fight) {
  if (!fight) return null;
  if (fight.is_kill) return 100;
  const direct = Number(fight.total_progress);
  if (fight.total_progress != null && Number.isFinite(direct)) {
    return Math.max(0, Math.min(100, direct));
  }
  const raw = Number(fight.fight_pct);
  if (fight.fight_pct == null || !Number.isFinite(raw)) return null;
  return Math.max(0, Math.min(100, 100 - raw));
}

/** canonical 阶段号（1-based），用于筛选后的“最远阶段”。 */
function progressPhaseNumber(fight) {
  const raw = Number(fight && fight.last_phase);
  if (Number.isFinite(raw) && raw > 0) return Math.floor(raw);
  const match = /^P(\d+)/.exec(String((fight && (fight.phase_label || fight.phase)) || ""));
  return match ? Number(match[1]) : null;
}

/** 当前筛选范围内的统计口径，和散点 / 热力图同源。 */
export function summarizeProgressFights(fights) {
  const rows = fights || [];
  let kills = 0;
  let best = null;
  let furthest = null;
  let last = null;
  for (const fight of rows) {
    if (fight.is_kill) kills += 1;
    const value = totalProgressOf(fight);
    if (value != null && (best == null || value > best)) best = value;
    const phase = progressPhaseNumber(fight);
    if (phase != null && (furthest == null || phase > furthest)) furthest = phase;
    const stamp = Number(fight.start_at);
    if (Number.isFinite(stamp) && (last == null || stamp > last)) last = stamp;
  }
  let boss = null;
  if (furthest != null) {
    for (const fight of rows) {
      if (progressPhaseNumber(fight) !== furthest || fight.boss_pct == null) continue;
      const raw = Number(fight.boss_pct);
      if (Number.isFinite(raw) && (boss == null || raw < boss)) boss = raw;
    }
  }
  return {
    fight_count: rows.length,
    kill_count: kills,
    best_total_progress: best,
    furthest_phase: furthest,
    boss_remaining: boss,
    last_session_at: last,
  };
}

/** 战斗记录接口默认只返回第一页；进度页按 offset 循环取回项目内全部战斗。 */
async function fetchAllFights(projectId) {
  const all = [];
  let offset = 0;
  for (;;) {
    const page = await api.fights(projectId, null, { limit: FIGHT_FETCH_PAGE, offset });
    const rows = Array.isArray(page) ? page : (Array.isArray(page && page.items) ? page.items : []);
    all.push(...rows);
    if (rows.length < FIGHT_FETCH_PAGE) break;
    offset += rows.length;
    if (offset >= 20_000) break; // 防御性上限，避免后端异常时死循环
  }
  return all;
}

async function renderProgress(el, project, me) {
  const [summary, fights, reportsRaw, phasePayload] = await Promise.all([
    api.summary(project.id),
    fetchAllFights(project.id),
    api.reports(project.id, { legacy: true }).catch(() => []),
    api.phases(project.id).catch(() => null),
  ]);
  const reports = Array.isArray(reportsRaw) ? reportsRaw : ((reportsRaw && reportsRaw.items) || []);
  const state = { yMode: "total", phase: null, range: "all", from: "", to: "", heatCompressed: false };
  const links = fightReportLinks(fights, reports);
  const logLinks = fightLogLinks(fights, reports);
  const { options: phaseOptions, names: phaseNames } = progressPhaseOptions(fights);
  // canonical 阶段列（含最后一阶段）来自 `/phases`；旧后端没有该接口时回退战斗自身标签。
  const phaseLabels = phasePayload && Array.isArray(phasePayload.phases) ? phasePayload.phases : [];
  const phaseCount = Math.max(0, Number(phasePayload && phasePayload.phase_count) || phaseLabels.length);

  el.innerHTML = `
    <div class="section">
      <div class="section-head">
        <h2>进度</h2>
      </div>
      <div class="progress-filter" role="group" aria-label="时间范围筛选">
        <span class="muted sm">时间范围</span>
        ${PROGRESS_RANGES.map(([value, label]) => `<button type="button" class="btn sm"
          data-progress-range="${value}" title="${esc(PROGRESS_RANGE_TITLES[value] || label)}">${label}</button>`).join("")}
        <span class="muted sm" id="progress-filter-count"></span>
      </div>
      <div class="stat-row progress-stats">
        <div class="stat"><div class="v" data-progress-stat="fights">—</div><div class="k">总尝试</div></div>
        <div class="stat"><div class="v" data-progress-stat="kills">—</div><div class="k">过本</div></div>
        <div class="stat best"><div class="v" data-progress-stat="best">—</div><div class="k">最远总进度</div></div>
        <div class="stat"><div class="v" data-progress-stat="reports">—</div><div class="k">份报告</div></div>
        <div class="stat"><div class="v" data-progress-stat="last">—</div><div class="k">最近活动</div></div>
      </div>
      <div class="progress-grid">
        <div class="progress-panel">
          <div class="section-head progress-chart-head">
            <h2>进度散点</h2>
            <div class="row progress-controls">
              <div class="field"><label>纵轴</label>
                <select id="progress-y" style="width:150px">
                  <option value="total">总进度 %</option>
                  <option value="phase">分阶段进度%</option>
                  <option value="duration">时长（分钟）</option>
                </select></div>
              <div class="field" id="progress-phase-wrap"><label>阶段</label>
                <select id="progress-phase" style="width:110px"></select></div>
            </div>
          </div>
          <div id="progress-scatter"></div>
        </div>
        <aside class="progress-panel progress-heat-panel">
          <div class="section-head"><h2>日期 × 阶段</h2>
            <div class="row" style="gap:8px;align-items:center">
              <span class="muted sm">格子 = 停在该阶段的把数（未通过该阶段，不含击杀）</span>
              <button class="btn sm ghost" type="button" id="heat-compress" hidden>按自然周压缩</button>
            </div>
          </div>
          <div id="progress-heat"></div>
        </aside>
      </div>
    </div>
    <div class="section" id="battle-records-host">
      <div class="muted sm">战斗记录加载中…</div>
    </div>`;

  el.querySelector("#heat-compress")?.addEventListener("click", () => {
    state.heatCompressed = !state.heatCompressed;
    draw();
  });

  const draw = () => {
    const scatterBox = el.querySelector("#progress-scatter");
    const heatBox = el.querySelector("#progress-heat");
    if (!scatterBox || !heatBox) return;
    if (state.yMode === "phase" && !phaseOptions.includes(state.phase)) {
      state.phase = phaseOptions[0] || null;
    }

    // 筛选后同一份数据同时驱动散点、热力图和顶部统计，切换范围立即重算。
    const filtered = filterFightsByRange(fights, state);
    const stats = summarizeProgressFights(filtered);
    const setStat = (name, text, title = "") => {
      const node = el.querySelector(`[data-progress-stat="${name}"]`);
      if (!node) return;
      node.textContent = text;
      node.title = title;
    };
    setStat("fights", String(stats.fight_count), `当前筛选 ${stats.fight_count} 场 / 全部 ${fights.length} 场`);
    setStat("kills", String(stats.kill_count), "当前筛选范围内的击杀次数");
    setStat("best", bestProgressLabel(stats), "当前筛选范围内的最远总进度");
    setStat("reports", String(summary.report_count ?? "—"), "项目全部已导入报告数（不随时间范围变化）");
    setStat("last", stats.last_session_at ? fmtDateFull(stats.last_session_at) : "—", "当前筛选范围内最近一场战斗");

    const countHint = el.querySelector("#progress-filter-count");
    if (countHint) {
      countHint.textContent = state.range === "all"
        ? `共 ${fights.length} 场`
        : `筛选后 ${stats.fight_count} / ${fights.length} 场`;
    }

    const emptyHint = state.range === "all" ? null : "该时间范围内没有战斗记录";
    if (!filtered.length) {
      scatterBox.innerHTML = `<div class="empty">${esc(emptyHint || "还没有导入日志")}</div>`;
      heatBox.innerHTML = `<div class="empty">${esc(emptyHint || "还没有导入日志")}</div>`;
    } else {
      scatterBox.innerHTML = progressScatterHTML(filtered, {
        mode: state.yMode, phase: state.yMode === "phase" ? state.phase : null, links, emptyHint,
      });
      const heatDayCount = new Set(filtered.map((f) => new Date(f.start_at).toDateString())).size;
      const canCompress = heatDayCount > 21;
      if (!canCompress) state.heatCompressed = false;
      const compressBtn = el.querySelector("#heat-compress");
      if (compressBtn) {
        compressBtn.hidden = !canCompress;
        compressBtn.textContent = state.heatCompressed ? "恢复 1:1" : "按自然周压缩";
      }
      heatBox.innerHTML = heatmapHTML(filtered, {
        phases: phaseLabels,
        phaseCount,
        compressed: state.heatCompressed,
      });
    }

    const ySelect = el.querySelector("#progress-y");
    const phaseWrap = el.querySelector("#progress-phase-wrap");
    const phaseSelect = el.querySelector("#progress-phase");
    if (ySelect) {
      ySelect.value = state.yMode;
      ySelect.onchange = () => {
        state.yMode = ySelect.value;
        if (state.yMode === "phase" && !state.phase) state.phase = phaseOptions[0] || null;
        draw();
      };
    }
    if (phaseWrap) phaseWrap.style.display = state.yMode === "phase" ? "" : "none";
    if (phaseSelect) {
      phaseSelect.innerHTML = phaseOptions.length
        ? phaseOptions.map((phase) => {
          const tip = phaseNames.get(phase) || phase;
          return `<option value="${esc(phase)}" title="${esc(tip)}" ${phase === state.phase ? "selected" : ""}>${esc(phaseOptionText(phase))}</option>`;
        }).join("")
        : `<option value="">—</option>`;
      phaseSelect.disabled = !phaseOptions.length;
      phaseSelect.onchange = () => {
        state.phase = phaseSelect.value || null;
        draw();
      };
    }

    el.querySelectorAll("[data-progress-range]").forEach((button) => {
      const value = button.dataset.progressRange;
      const active = value === state.range;
      button.classList.toggle("on", active);
      button.setAttribute("aria-pressed", active ? "true" : "false");
      button.onclick = () => {
        if (state.range === value) return;
        state.range = value;
        draw();
      };
    });
  };

  draw();

  // 0.5.0：战斗记录列表挂在进度页图表下方（不再是独立 Tab）。
  const battleHost = el.querySelector("#battle-records-host");
  if (battleHost) {
    renderBattleRecords(battleHost, project, me, new Set(), 1, logLinks).catch((e) => {
      if (battleHost.isConnected) {
        battleHost.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
      }
    });
  }
}

/* ------------------------------------------------------------ 名册 */

/* 0.2.0：名册页（8 坑位卡片 + 8 行时间线 + 图标表）整体在 roster.js，这里只转发。 */
async function renderRoster(el, project, me) {
  return renderRosterPage(el, project, me);
}
/* ------------------------------------------------------------ 设置 */

const REPORT_PAGE_SIZE = 20;

function reportPagerHTML(data) {
  const page = Number(data && data.page) || 1;
  const pages = Number(data && data.pages) || 1;
  const total = Number(data && data.total) || 0;
  if (!total) return "";
  return `<div class="pager">
    <button class="btn sm ghost" data-rpage="prev" ${page <= 1 ? "disabled" : ""}>上一页</button>
    <span class="muted sm">第 ${page}/${pages} 页</span>
    <button class="btn sm ghost" data-rpage="next" ${page >= pages ? "disabled" : ""}>下一页</button>
    <span class="muted sm">共 ${total} 份</span>
  </div>`;
}

/* ---------------- beta4-B1：已导入日志的异步导入队列 ---------------- */

/** 刚提交、后端 job 还没返回时的本地占位任务（id 以 local- 开头）。 */
const pendingImportJobs = new Map();
let settingsPollTimer = null;

function stopSettingsPolling() {
  if (settingsPollTimer) {
    clearTimeout(settingsPollTimer);
    settingsPollTimer = null;
  }
}

function isRunningJob(job) {
  return Boolean(job) && (job.status === "running" || job.status === "queued");
}

/** 合并「本地占位任务 + 后端任务列表」，按 id 去重，只保留本项目、最近可见的导入任务。 */
function projectImportJobs(projectId, jobs) {
  const map = new Map();
  const all = [...pendingImportJobs.values(), ...(Array.isArray(jobs) ? jobs : [])];
  for (const job of all) {
    if (!job || job.kind !== "import_reports") continue;
    if (projectId != null && Number(job.project_id) !== Number(projectId)) continue;
    map.set(String(job.id), job);
  }
  return [...map.values()].filter((job) => isActiveJob(job));
}

/**
 * 队列行：有 codes 列表时逐份展示（与已导入报告按 code 去重），否则用一条汇总行。
 * 全部 code 已出现在报告列表里时该任务行自动消失，避免与报告表重复。
 */
export function importQueueRows(jobs, reports, projectId) {
  const imported = new Set((reports || []).map((row) => String(row.code || "").toUpperCase()));
  const rows = [];
  for (const job of jobs || []) {
    if (!job || job.kind !== "import_reports") continue;
    if (projectId != null && Number(job.project_id) !== Number(projectId)) continue;
    if (!isActiveJob(job)) continue;
    const running = isRunningJob(job);
    const tone = running ? "warn" : job.status === "error" ? "err" : "ok";
    const label = running ? (job.status_label || "导入中") : jobStatusLabel(job);
    const progress = jobProgressText(job);
    const pct = jobPercent(job);
    const codes = jobCodes(job);
    if (codes.length && running) {
      // 运行中：逐份显示待导入行；已出现在报告表里的 code 跳过，避免重复。
      for (const code of codes) {
        if (imported.has(code.toUpperCase())) continue;
        rows.push({
          key: `${job.id}:${code}`, code, title: jobKindLabel(job),
          started_at: job.started_at, label, tone, progress, pct, running, job,
        });
      }
    } else if (codes.length) {
      // 已完成 / 失败：收成一条结果行（不再逐份重复报告表里已有的 code）。
      const missing = codes.filter((code) => !imported.has(code.toUpperCase())).length;
      rows.push({
        key: String(job.id), code: `#${String(job.id).slice(0, 8)}`,
        title: `${jobKindLabel(job)} · ${codes.length} 份${missing ? ` · 未导入 ${missing}` : ""}`,
        started_at: job.started_at, label, tone, progress, pct, running, job,
      });
    } else {
      rows.push({
        key: String(job.id), code: `#${String(job.id).slice(0, 8)}`,
        title: `${jobKindLabel(job)}${jobTotal(job) ? ` · ${jobTotal(job)} 份` : ""}`,
        started_at: job.started_at, label, tone, progress, pct, running, job,
      });
    }
  }
  return rows;
}

/** 报告表行 = 待导入 / 导入中的队列行 + 已导入报告行（同表合并且不重复）。 */
export function reportRowsHTML(reports, queueRows) {
  const queueHTML = (queueRows || []).map((row) => `<tr class="import-queue-row" data-job="${esc(row.key)}">
    <td class="mono">${esc(row.code)}</td>
    <td><div>${esc(row.title || "—")}</div>${row.progress ? `<div class="muted sm">${esc(row.progress)}</div>` : ""}</td>
    <td class="muted">${row.started_at ? fmtDateTime(row.started_at) : "—"}</td>
    <td><span class="badge ${row.tone}">${esc(row.label)}</span></td>
    <td class="queue-progress">${row.running
      ? `<span class="job-bar sm" aria-hidden="true"><i style="width:${row.pct}%"></i></span>`
      : ""}</td>
  </tr>`).join("");
  const reportHTML = (reports || []).map((r) => `<tr>
    <td class="mono">${esc(r.code)}</td><td>${esc(r.title || "—")}</td>
    <td class="muted">${r.start_at ? fmtDate(r.start_at) : "—"}</td>
    <td>${r.sync_status === "ok" ? `<span class="badge ok">已同步</span>` : `<span class="badge err">${esc(r.sync_status)}</span>`}</td>
    <td><div class="cell-actions">
      <button class="btn sm ghost" data-sync="${r.id}">重新同步</button>
      <button class="btn sm ghost danger" data-del="${r.id}">删除</button>
    </div></td>
  </tr>`).join("");
  return queueHTML + reportHTML;
}

/** 把 unified_msg_origin（如 aiocqhttp:GroupMessage:12345）转成可读的会话标签。 */
function umoLabel(umo) {
  const parts = String(umo || "").split(":");
  if (parts.length >= 3) {
    const [, type, id] = parts;
    const typeLabel = type === "GroupMessage" ? "群"
      : type === "PrivateMessage" ? "私聊" : type;
    return `${parts[0]} · ${typeLabel} ${id}`;
  }
  return String(umo || "—");
}

async function renderSettings(el, project, me, reportPage = 1) {
  stopSettingsPolling();  const [reportData, prefs, encounterData, jobData, bindingsData] = await Promise.all([
    api.reports(project.id, { page: reportPage, pageSize: REPORT_PAGE_SIZE }).catch(() => ({
      items: [], total: 0, page: 1, pages: 1, page_size: REPORT_PAGE_SIZE,
    })),
    api.prefs(project.id).catch(() => null),
    api.encounters(project.id).catch(() => []),
    api.jobs().catch(() => []),
    api.bindings(project.id).catch(() => ({ items: [] })),
  ]);
  const reports = (reportData && reportData.items) || [];
  const currentReportPage = Number(reportData && reportData.page) || 1;
  const queueJobs = projectImportJobs(project.id, jobData);
  const queueRows = importQueueRows(queueJobs, reports, project.id);
  const runningJobIds = new Set(queueJobs.filter(isRunningJob).map((job) => String(job.id)));
  const dayOneValue = prefs && prefs.day_one ? prefs.day_one : "";
  const encounterIdValue = prefs && prefs.encounter_id != null ? Number(prefs.encounter_id) : null;
  const encounterLabel = prefs && prefs.encounter_name ? String(prefs.encounter_name) : "";
  const encounterOptions = Array.isArray(encounterData)
    ? encounterData.filter((item) => item && item.id != null) : [];
  if (encounterIdValue != null
      && !encounterOptions.some((item) => Number(item.id) === encounterIdValue)) {
    // 从上传者预览里刚选中、项目里还没有对应报告时也保持可选项。
    encounterOptions.push({
      id: encounterIdValue, name: encounterLabel,
    });
  }
  // 0.2.0-beta3：自定义副本显示名（空 = 回退副本原名 / 内容类型）。
  const encounterDisplayValue = prefs && prefs.encounter_display_name
    ? String(prefs.encounter_display_name) : "";
  const encounterOriginalName = encounterLabel
    || ((encounterOptions.find((item) => Number(item.id) === encounterIdValue) || {}).name || "");
  const dutyLevelAuto = prefs && prefs.duty_level_auto != null
    ? Number(prefs.duty_level_auto) : null;
  const dutyLevelCustom = prefs && prefs.duty_level_custom != null
    ? Number(prefs.duty_level_custom) : null;
  const dutyLevelValue = dutyLevelAuto || dutyLevelCustom;
  const overlapValue = getProjectOverlapDays(prefs, project.id);
  const graceValue = prefs && prefs.schedule_grace_minutes != null
    ? Number(prefs.schedule_grace_minutes) : 30;
  const dpsMetricValue = prefs && ["ndps", "rdps", "adps"].includes(String(prefs.dps_metric))
    ? String(prefs.dps_metric) : "ndps";
  const reminderEnabled = !(prefs && prefs.reminder_enabled === false);
  const reminderHours = prefs && Number.isFinite(Number(prefs.reminder_hours_before))
    ? Math.max(1, Math.min(72, Number(prefs.reminder_hours_before))) : 2;
  const reminderAtAll = !!(prefs && prefs.reminder_at_all);
  const bindings = (bindingsData && Array.isArray(bindingsData.items)) ? bindingsData.items : [];
  const readOnly = !!(project.read_only || project.archived);
  const todayValue = isoDay(new Date());
  el.innerHTML = `
    <div class="section card">
      <h2>项目信息</h2>
      <div class="settings-two-col">
        <div class="settings-col project-info-left">
          <div class="settings-sub">
            <div class="field"><h3 class="settings-subhead">项目名称</h3>
              <input id="proj-name" value="${esc(project.name)}" maxlength="80"></div>
            <div class="field" style="margin-top:12px"><h3 class="settings-subhead">备注</h3>
              <textarea id="proj-note" placeholder="可选的备注">${esc(project.note || "")}</textarea></div>
            <div class="row" style="margin-top:10px"><button class="btn primary sm" id="save-project-info">保存</button></div>
          </div>
          <div class="settings-sub" id="access-control-card">
            <h3 class="settings-subhead">访问控制</h3>
            <p class="muted sm">AstrBot 插件形态已移除访问口令：能打开本页面即为管理员，项目对所有访问者可见。</p>
          </div>
        </div>
        <div class="settings-col project-info-right">
          <div class="settings-sub" id="lifecycle-card">
            <h3 class="settings-subhead">固定队状态</h3>
            <div class="lifecycle-row">
              <label class="lifecycle-field" for="day-one-input"><span>开始</span>
                <input id="day-one-input" type="date" value="${esc(dayOneValue)}"
                  data-tip="Day1（项目起始日）" ${readOnly ? "disabled" : ""}></label>
              ${readOnly ? "" : `<button class="btn sm ghost icon-only" id="sync-day-one" type="button"
                aria-label="同步最早战斗日" data-tip="同步最早战斗日"><svg class="btn-ico" viewBox="0 0 16 16"
                  width="13" height="13" aria-hidden="true" focusable="false"><path
                  d="M13.5 8a5.5 5.5 0 1 1-1.6-3.9L13.5 2.5V6H10" fill="none" stroke="currentColor"
                  stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg></button>`}
              <div class="lifecycle-field">
                <span>归档</span>
                ${readOnly
                  ? `<span class="lifecycle-end lifecycle-archived mono">${esc(project.ended_on || "—")}</span>`
                  : `<input id="end-on-input" type="date" value="${esc(todayValue)}"
                       aria-label="归档日期" data-tip="归档日期（默认今天）">`}
              </div>
              ${readOnly
                ? `<button class="btn primary sm" id="reopen-project">取消归档</button>`
                : `<button class="btn danger sm" id="end-project">归档</button>`}
            </div>
            <p class="muted sm lifecycle-note">${readOnly
              ? `项目已归档，当前只读：归档日之后尚未执行的计划班次不再显示；已有出勤 / 实际场次与历史记录保留。排班、名册、报告导入、日志监控等写操作都会被拒绝；查看与导出不受影响，可随时取消归档。`
              : `开始日期即 Day1（不填则用最早战斗日期兜底）。归档固定队后：归档日之后尚未执行的计划班次不再显示，已有出勤 / 实际场次保留；项目转为只读，可随时取消归档。`}</p>
            <div class="row" style="margin-top:10px;align-items:flex-end">
              <button class="btn sm" id="backfill-occurrences" ${readOnly ? "disabled" : ""}>补齐历史班次</button>
              <span class="muted sm" id="backfill-note">按周规则从 Day1（或最早战斗日期）补到未来 8 周，只补缺失、不覆盖已有班次。</span>
            </div>
          </div>
          <div class="settings-sub">
            <h3 class="settings-subhead">副本与显示名</h3>
            <p class="muted sm">来自本项目已导入报告的副本。选中后：报告列表、日志监控自动导入、批量导入与直接导入都只使用该副本；进度、DPS 等统计也只统计该副本的战斗（所有战斗始终全量保留，切换副本只是调整显示范围，不消耗点数，切回来立即恢复）。留空 = 不过滤。在「从上传者选择」弹窗里选择副本也会保存到这里。</p>
            <div class="row" style="margin-top:10px;align-items:center">
              <select id="encounter-select" style="min-width:260px">
                <option value="">不过滤（全部副本）</option>
                ${encounterOptions.map((item) => {
                  const label = item.name || `#${item.id}`;
                  return `<option value="${item.id}" ${encounterIdValue != null && Number(item.id) === encounterIdValue ? "selected" : ""}>${esc(label)}</option>`;
                }).join("")}
              </select>
              <button class="btn sm ghost" id="clear-encounter">清除</button>
              <span id="encounter-note" class="sm">当前：${encounterIdValue != null
                ? esc(encounterLabel || `#${encounterIdValue}`)
                : "未设置（不过滤）"}</span>
            </div>
            <div class="settings-enc-row" style="margin-top:14px">
              <div class="field"><label>自定义显示名</label>
                <input id="encounter-display-name" maxlength="120" value="${esc(encounterDisplayValue)}"
                  placeholder="${esc(encounterOriginalName || "原始副本名（未设置）")}">
                <span class="muted sm">留空 = 回退副本原名，再回退内容类型。</span></div>
              <div class="field"><label>副本等级</label>
                <select id="duty-level" ${dutyLevelAuto != null ? "disabled" : ""}>
                  <option value="">未设置</option>
                  ${[70, 80, 90, 100].map((level) => `<option value="${level}" ${dutyLevelValue === level ? "selected" : ""}>Lv.${level}</option>`).join("")}
                </select></div>
            </div>
            <div class="row" style="margin-top:10px">
              <button class="btn sm primary" id="save-encounter-display">保存副本设置</button>
              <span class="muted sm" id="encounter-display-note">当前：${encounterDisplayValue
                ? esc(encounterDisplayValue) : "未自定义（用副本原名）"}</span>
            </div>
          </div>
        </div>
      </div>
    </div>

    <div class="section card" id="reminder-settings">
      <h2>上班提醒</h2>
      <p class="muted sm">班次开始前 N 小时向<strong>绑定本项目</strong>的群发送文字提醒，同一班次只提醒一次；
        提醒内容：项目名 + 班次日期时间。</p>
      <div class="row" style="margin-top:12px;align-items:center;gap:16px;flex-wrap:wrap">
        <label class="row" style="gap:6px;align-items:center">
          <input type="checkbox" id="reminder-enabled" ${reminderEnabled ? "checked" : ""}>
          开启提醒</label>
        <label class="row" style="gap:6px;align-items:center">提前
          <input id="reminder-hours" type="number" min="1" max="72" step="1"
            value="${reminderHours}" style="width:90px">
          小时</label>
        <label class="row" style="gap:6px;align-items:center" data-tip="尽力而为：OneBot（NapCat 等）协议端生效且有每日次数限制；不支持的平台自动降级为纯文本。">
          <input type="checkbox" id="reminder-at-all" ${reminderAtAll ? "checked" : ""}>
          尝试 @全体成员</label>
        <button class="btn primary sm" id="save-reminder" ${readOnly ? "disabled" : ""}>保存提醒设置</button>
        <button class="btn sm ghost" id="test-reminder" ${bindings.length ? "" : "disabled"}
          data-tip="向下方列出的所有绑定群立即发送一条测试提醒；@全体成员取已保存的项目设置。">发送测试提醒</button>
        <span class="muted sm" id="reminder-note"></span>
      </div>
      <div style="margin-top:16px">
        <h3 class="settings-subhead">绑定的群 <span class="muted sm">共 ${bindings.length} 个</span></h3>
        ${bindings.length ? `<div class="rows">${bindings.map((b) => `
          <div class="row-line"><div class="grow"><b>${esc(umoLabel(b.umo))}</b>
            <div class="muted" style="font-size:12px">绑定名称：${esc(b.name || "—")} · 项目 ID：${esc((b.pid || "").toUpperCase())}</div>
          </div></div>`).join("")}</div>`
        : `<div class="muted sm">还没有群绑定本项目。在群里发送 <code>/FF14固定队绑定 &lt;项目id&gt;</code> 即可绑定（项目 ID 见项目页页头）。</div>`}
      </div>
    </div>

    <div class="section card" id="advanced-settings">
      <h2>高级</h2>
      <div class="settings-two-col">
        <div class="settings-col">
          <div class="field"><label>日志匹配宽限（分钟）</label>
            <input id="schedule-grace" type="number" min="0" max="180" step="1"
              value="${graceValue}" style="width:120px">
            <span class="muted sm">默认 30；修改后立即影响日志匹配，历史出勤记录不会自动重写。</span></div>
          <div class="field" style="margin-top:12px"><label>时间轴重叠天数</label>
            <input id="timeline-overlap" type="number" min="0" step="1"
              value="${overlapValue}" style="width:120px">
            <span class="muted sm">默认 1；不设上限。同一位置重叠不超过 N 天并道，超过则拆成独立泳道。</span></div>
          <div class="field" style="margin-top:12px"><label>DPS 默认口径</label>
            <select id="dps-metric" style="width:120px" ${readOnly ? "disabled" : ""}>
              ${[["ndps", "nDPS"], ["rdps", "rDPS"], ["adps", "aDPS"]].map(([key, label]) =>
                `<option value="${key}" ${dpsMetricValue === key ? "selected" : ""}>${label}</option>`).join("")}
            </select>
            <span class="muted sm">默认 nDPS；面板 DPS 页与「FF14固定队DPS」命令未指定口径时使用。</span></div>
          <div class="row" style="margin-top:12px">
            <button class="btn primary sm" id="save-advanced">保存高级设置</button>
            <span class="muted sm" id="advanced-note">仅管理员可见</span>
          </div>
        </div>
      </div>
    </div>

    <div class="section card" id="import-logs">
      <h2>日志导入</h2>
      <div class="import-head">
        <h3 class="import-subhead">导入日志</h3>
        <h3 class="import-subhead">日志监控</h3>
      </div>
      <div class="import-grid">
        <textarea id="import-input" placeholder="每行一个 logs 链接或报告码，例如：&#10;https://cn.fflogs.com/reports/AbCd1234"></textarea>
        <div class="import-watch-row">
          <input id="watch-user" placeholder="FFLogs 用户 ID，可一次填多个" inputmode="numeric">
          <select id="watch-mode"><option value="wildcard">通配符</option><option value="regex">正则</option></select>
        </div>
        <textarea id="watch-patterns" placeholder="监控规则，一行一个：&#10;绝伊甸_*&#10;!*野队*"></textarea>
        <div class="row settings-actions import-actions">
          <button class="btn primary sm settings-action-btn" id="do-import">开始导入</button>
          <button class="btn sm settings-action-btn" id="pick-reports">从上传者选择</button>
        </div>
        <div class="import-watch-actions">
          <button class="btn sm settings-action-btn" id="watch-add">添加监控</button>
        </div>
      </div>
      <p class="muted sm import-help">同一报告重复导入不会重复计数；私有报告需要在 FFLogs 设为公开。
        右侧输入为日志监控：用户 ID 可一次填多个（逗号 / 空格分隔），每个用户一行；
        通配符 <b>*</b> 任意多字符、<b>?</b> 单字符，一行一个；<b>!</b> 开头是排除，也可以切正则。</p>
      <div id="import-result" class="sm"></div>
    </div>

    <div class="section card" id="monitor-list">
      <h2>监控日志列表</h2>
      <p class="muted sm">每个 FFLogs 用户一行监控：后台定时检查公开报告并自动导入，可启用 / 暂停、编辑匹配规则或删除。</p>
      <div id="watch-list" class="watch-list"><div class="muted sm">加载中…</div></div>
    </div>

    <div class="section card" id="report-block">
      <h2>已导入日志 <span class="muted sm">共 ${Number(reportData && reportData.total) || 0} 份${queueRows.length
        ? ` · 队列 ${queueRows.length}` : ""}${encounterIdValue != null
        ? ` · 仅 ${esc(encounterLabel || `#${encounterIdValue}`)}` : ""}</span></h2>
      ${(reports.length || queueRows.length) ? `<table class="list report-table"><thead><tr>
          <th>代码</th><th>标题</th><th>日期</th><th>状态</th><th></th>
        </tr></thead><tbody id="report-rows">${reportRowsHTML(reports, queueRows)}</tbody></table>${reportPagerHTML(reportData)}`
        : `<div class="empty">还没有导入任何报告</div>`}
    </div>

    <div class="section card">
      <h2>项目备份</h2>
      <p class="muted sm">下载本项目完整数据（不含系统设置）；可在另一个实例里从「设置 → 数据备份」恢复为新项目。</p>
      <div class="row" style="margin-top:10px">
        <button class="btn" id="export-json">下载项目备份</button>
        <span class="muted sm" id="legacy-result"></span>
      </div>
    </div>

    <div class="section card">
      <h2>危险操作</h2>
      <p class="muted sm">删除项目会连同报告、战斗、名册一起删除，不能恢复。</p>
      <button class="btn danger" id="del-project" style="margin-top:10px">删除项目</button>
    </div>`;

  const reloadSettings = () => renderProject(el.parentElement, project.id, "settings", me);

  el.querySelector("#end-project")?.addEventListener("click", async () => {
    const input = el.querySelector("#end-on-input");
    const endedOn = input ? input.value.trim() : "";
    if (!endedOn) return toast("先选择归档日期", true);
    const okArchive = await confirmDialog({
      title: "归档固定队",
      message: `归档「${project.name}」？\n归档日期：${endedOn}\n归档日之后尚未执行的计划班次会隐藏，已有出勤 / 实际场次保留；项目转为只读，可随时取消归档。`,
      confirmLabel: "归档",
      danger: true,
    });
    if (!okArchive) return;
    try {
      const saved = await api.endProject(project.id, endedOn);
      if (projectShell && projectShell.project) {
        projectShell.project.read_only = true;
        projectShell.project.archived = true;
        projectShell.project.ended_on = endedOn;
      }
      const hidden = saved && saved.hidden_occurrences != null
        ? `，隐藏了 ${saved.hidden_occurrences} 个未执行的计划班次` : "";
      toast(`已归档固定队${hidden}`);
      await refreshProjectHeader(true);
      reloadSettings();
    } catch (e) { toast(e.message, true); }
  });

  el.querySelector("#reopen-project")?.addEventListener("click", async () => {
    const okReopen = await confirmDialog({
      title: "取消归档",
      message: "取消归档固定队？会清除归档标记并恢复未来计划的生成（已有记录不受影响）。",
      confirmLabel: "取消归档",
    });
    if (!okReopen) return;
    try {
      const saved = await api.reopenProject(project.id);
      if (projectShell && projectShell.project) {
        projectShell.project.read_only = false;
        projectShell.project.archived = false;
        projectShell.project.ended_on = null;
      }
      toast(`已取消归档，补回 ${saved.regenerated ?? 0} 个班次`);
      await refreshProjectHeader(true);
      reloadSettings();
    } catch (e) { toast(e.message, true); }
  });

  el.querySelector("#backfill-occurrences")?.addEventListener("click", async () => {
    if (readOnly) return;
    const note = el.querySelector("#backfill-note");
    try {
      const preview = await api.backfillOccurrences(project.id, { dry_run: true });
      if (!preview.added) {
        if (note) note.textContent = "没有需要补齐的历史班次。";
        toast("没有需要补齐的历史班次");
        return;
      }
      const dates = (preview.dates || []).slice(0, 8).join("、");
      const more = (preview.dates || []).length > 8 ? " …" : "";
      const okBackfill = await confirmDialog({
        title: "补齐历史班次",
        message: `将补齐 ${preview.added} 个历史班次（${preview.from} ~ ${preview.to}）。\n例如：${dates}${more}\n\n继续？`,
        confirmLabel: "补齐",
      });
      if (!okBackfill) return;
      const done = await api.backfillOccurrences(project.id, {});
      if (note) note.textContent = `本次补齐 ${done.added} 个班次（${done.from} ~ ${done.to}）。`;
      toast(`已补齐 ${done.added} 个历史班次`);
    } catch (e) { toast(e.message, true); }
  });

  el.querySelector("#save-project-info").onclick = async () => {
    const name = el.querySelector("#proj-name").value.trim();
    const note = el.querySelector("#proj-note").value;
    if (!name) return toast("项目名称不能为空", true);
    try {
      const saved = await api.patch(`/projects/${project.id}`, { name, note });
      project.name = saved.name;
      project.note = saved.note ?? note;
      if (projectShell && projectShell.project) {
        projectShell.project.name = project.name;
        projectShell.project.note = project.note;
      }
      syncProjectNote(project.note);
      setPageTitle(saved.name);
      const title = document.querySelector(".page-head .t");
      if (title) {
        const dayTag = title.querySelector(".day-one");
        title.textContent = saved.name;
        if (dayTag) title.append(dayTag);
      }
      toast("项目信息已保存");
      requestHeaderRefresh();
    } catch (e) { toast(e.message, true); }
  };

  el.querySelector("#save-advanced").onclick = async () => {
    const overlapInput = el.querySelector("#timeline-overlap");
    const graceInput = el.querySelector("#schedule-grace");
    const metricSelect = el.querySelector("#dps-metric");
    const button = el.querySelector("#save-advanced");
    if (!overlapInput || !graceInput || !button) return;
    const overlap = normalizeOverlapDays(overlapInput.value);
    const graceRaw = Number(graceInput.value);
    const grace = Number.isFinite(graceRaw) ? Math.max(0, Math.min(180, Math.round(graceRaw))) : 30;
    const metricRaw = metricSelect ? String(metricSelect.value || "") : "";
    const metric = ["ndps", "rdps", "adps"].includes(metricRaw) ? metricRaw : "ndps";
    overlapInput.value = String(overlap);
    graceInput.value = String(grace);
    button.disabled = true;
    try {
      const saved = await api.savePrefs(project.id, {
        timeline_overlap_days: overlap,
        schedule_grace_minutes: grace,
        dps_metric: metric,
      });
      if (prefs && typeof prefs === "object" && saved) {
        prefs.dps_metric = saved.dps_metric || metric;
      }
      const nextOverlap = saved && saved.timeline_overlap_days != null
        ? normalizeOverlapDays(saved.timeline_overlap_days) : overlap;
      const nextGrace = saved && saved.schedule_grace_minutes != null
        ? Number(saved.schedule_grace_minutes) : grace;
      rememberOverlapDays(project.id, nextOverlap);
      if (prefs && typeof prefs === "object") {
        prefs.timeline_overlap_days = nextOverlap;
        prefs.schedule_grace_minutes = nextGrace;
      }
      overlapInput.value = String(nextOverlap);
      graceInput.value = String(nextGrace);
      toast("高级设置已保存");
    } catch (e) {
      toast(e.message, true);
    } finally {
      button.disabled = false;
    }
  };

  el.querySelector("#save-reminder").onclick = async () => {
    const enabledBox = el.querySelector("#reminder-enabled");
    const hoursInput = el.querySelector("#reminder-hours");
    const atAllBox = el.querySelector("#reminder-at-all");
    const button = el.querySelector("#save-reminder");
    if (!enabledBox || !hoursInput || !atAllBox || !button) return;
    const hoursRaw = Number(hoursInput.value);
    const hours = Number.isFinite(hoursRaw) ? Math.max(1, Math.min(72, Math.round(hoursRaw))) : 2;
    hoursInput.value = String(hours);
    button.disabled = true;
    try {
      const saved = await api.savePrefs(project.id, {
        reminder_enabled: enabledBox.checked,
        reminder_hours_before: hours,
        reminder_at_all: atAllBox.checked,
      });
      if (prefs && typeof prefs === "object") {
        prefs.reminder_enabled = !!(saved && saved.reminder_enabled);
        prefs.reminder_hours_before = saved && saved.reminder_hours_before != null
          ? Number(saved.reminder_hours_before) : hours;
        prefs.reminder_at_all = !!(saved && saved.reminder_at_all);
      }
      toast("上班提醒设置已保存");
    } catch (e) {
      toast(e.message, true);
    } finally {
      button.disabled = false;
    }
  };

  el.querySelector("#test-reminder")?.addEventListener("click", async (ev) => {
    const button = ev.currentTarget;
    button.disabled = true;
    try {
      const result = await api.reminderTest(project.id);
      const sent = result && Number(result.sent) || 0;
      toast(sent > 0 ? `已向 ${sent} 个绑定的群发送测试提醒` : "没有绑定的群，请先绑定", sent === 0);
    } catch (e) {
      toast(e.message, true);
    } finally {
      button.disabled = false;
    }
  });

  const accessSaveButton = el.querySelector("#save-access");
  if (accessSaveButton) {
    accessSaveButton.onclick = async () => {
      toast("插件形态已移除访问控制，无需保存", true);
    };
  }

  const dayOneInput = el.querySelector("#day-one-input");
  const saveDayOne = async (value) => {
    try {
      const saved = await api.savePrefs(project.id, { day_one: value });
      const next = saved && saved.day_one ? saved.day_one : "";
      if (dayOneInput) dayOneInput.value = next;
      toast(next ? "开始日期（Day1）已保存" : "开始日期已清除");
      requestHeaderRefresh();
    } catch (e) { toast(e.message, true); }
  };
  if (dayOneInput) {
    dayOneInput.onchange = () => saveDayOne(dayOneInput.value.trim() || null);
  }
  const syncDayOne = el.querySelector("#sync-day-one");
  if (syncDayOne) {
    syncDayOne.onclick = async () => {
      const first = project.first_fight_at;
      if (!first) return toast("项目还没有战斗记录，无法同步", true);
      const value = isoDay(new Date(first));
      const ok = await confirmDialog({
        title: "同步最早战斗日",
        message: `把 Day1 设置为 ${value}？已生成的班次不会自动删除，可在排班页补齐历史。`,
        confirmLabel: "同步",
      });
      if (ok) await saveDayOne(value);
    };
  }

  const saveEncounter = async (value) => {
    const picked = encounterOptions.find((item) => String(item.id) === String(value));
    const body = value
      ? { encounter_id: Number(value), encounter_name: (picked && picked.name) || "" }
      : { encounter_id: null };
    try {
      const saved = await api.savePrefs(project.id, body);
      if (!saved || saved.encounter_id == null) {
        toast("副本筛选已清除，报告列表恢复全部副本");
      } else {
        const label = saved.encounter_name || `#${saved.encounter_id}`;
        toast(`已保存副本筛选：${label}`);
      }
      requestHeaderRefresh();
      if (el.isConnected) await renderSettings(el, project, me, 1);
    } catch (e) { toast(e.message, true); }
  };
  const encounterSelect = el.querySelector("#encounter-select");
  if (encounterSelect) encounterSelect.onchange = () => saveEncounter(encounterSelect.value);
  el.querySelector("#clear-encounter")?.addEventListener("click", () => saveEncounter(""));

  /* beta4：自定义副本显示名。空 = 清除，回退副本原名 / 内容类型。
     prefs 接口是按字段部分更新，这里只提交 display name，不碰其他偏好。 */
  const saveEncounterDisplayName = async () => {
    const input = el.querySelector("#encounter-display-name");
    if (!input) return;
    const value = input.value.trim();
    const body = { encounter_display_name: value };
    const dutySelect = el.querySelector("#duty-level");
    if (dutySelect && !dutySelect.disabled) {
      body.duty_level = dutySelect.value ? Number(dutySelect.value) : null;
    }
    input.disabled = true;
    try {
      const saved = await api.savePrefs(project.id, body);
      const next = saved && typeof saved.encounter_display_name === "string"
        ? saved.encounter_display_name : value;
      const oldName = encounterDisplayName(project);
      project.encounter_display_name = next;
      if (projectShell) projectShell.project.encounter_display_name = next;
      input.value = next;
      const note = el.querySelector("#encounter-display-note");
      if (note) note.textContent = `当前：${next || "未自定义（用副本原名）"}`;
      // 页头副标题第一段是副本名，保存后原地更新，不重绘整页。
      const subtitle = document.querySelector(".page-head .d:not(.pstatus)");
      if (subtitle && subtitle.textContent.startsWith(`${oldName} ·`)) {
        subtitle.textContent = `${encounterDisplayName(project)}${subtitle.textContent.slice(oldName.length)}`;
      }
      toast(next ? "自定义显示名已保存" : "已清除自定义显示名，恢复副本原名");
    } catch (e) {
      toast(e.message, true);
    } finally {
      input.disabled = false;
    }
  };
  el.querySelector("#save-encounter-display")?.addEventListener("click", saveEncounterDisplayName);
  el.querySelector("#encounter-display-name")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); saveEncounterDisplayName(); }
  });

  el.querySelector("#do-import").onclick = async () => {
    const text = el.querySelector("#import-input").value;
    const inputs = text.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
    if (!inputs.length) return toast("先贴 logs 链接", true);
    const box = el.querySelector("#import-result");
    box.innerHTML = `<span class="muted">导入中…（每份报告需要几秒）</span>`;
    try {
      const results = await api.importReports(project.id, inputs);
      box.innerHTML = results.map((r) => r.ok
        ? `<div><span class="badge ok">成功</span> ${esc(r.code)} · 新增 ${r.new_fights} 场 · ${r.kills} 击杀</div>`
        : r.skipped
          ? `<div><span class="badge">跳过</span> ${esc(r.code || "")} · ${esc(r.error || "副本不匹配")}</div>`
          : `<div><span class="badge err">失败</span> ${esc(r.code || "")} · ${esc(r.error || "")}</div>`).join("");
      if (results.some((r) => r.ok)) {
        toast("导入完成");
        requestHeaderRefresh();
      }
      setTimeout(() => renderSettings(el, project, me, 1), 900);
    } catch (e) { box.innerHTML = ""; toast(e.message, true); }
  };

  const reportBlock = el.querySelector("#report-block");
  if (reportBlock) {
    reportBlock.addEventListener("click", async (ev) => {
      const syncBtn = ev.target.closest && ev.target.closest("[data-sync]");
      if (syncBtn) {
        try {
          await api.syncReport(Number(syncBtn.dataset.sync));
          toast("已同步");
          renderSettings(el, project, me, currentReportPage);
        } catch (e) { toast(e.message, true); }
        return;
      }
      const delBtn = ev.target.closest && ev.target.closest("[data-del]");
      if (delBtn) {
        const okDeleteReport = await confirmDialog({
          title: "删除报告",
          message: "删除这份报告及其战斗记录？",
          confirmLabel: "删除",
          danger: true,
        });
        if (!okDeleteReport) return;
        try {
          await api.deleteReport(Number(delBtn.dataset.del));
          toast("已删除");
          renderSettings(el, project, me, currentReportPage);
        } catch (e) { toast(e.message, true); }
        return;
      }
      const pageBtn = ev.target.closest && ev.target.closest("[data-rpage]");
      if (pageBtn) {
        const pages = Number(reportData && reportData.pages) || 1;
        const next = pageBtn.dataset.rpage === "prev" ? currentReportPage - 1 : currentReportPage + 1;
        if (next < 1 || next > pages) return;
        renderSettings(el, project, me, next).catch((e) => toast(e.message, true));
      }
    });
  }

  /* beta4-B1：导入任务轮询。运行中只重绘队列表行；完成 / 失败时整块刷新报告页。 */
  const refreshQueueRows = (jobs) => {
    const tbody = el.querySelector("#report-rows");
    if (!tbody) return;
    const rows = importQueueRows(projectImportJobs(project.id, jobs), reports, project.id);
    tbody.innerHTML = reportRowsHTML(reports, rows);
  };
  const scheduleJobPoll = () => {
    stopSettingsPolling();
    settingsPollTimer = setTimeout(async () => {
      if (!el.isConnected) return;
      let jobs = [];
      try { jobs = await api.jobs(); } catch { scheduleJobPoll(); return; }
      const merged = projectImportJobs(project.id, jobs);
      const stillRunning = merged.filter(isRunningJob);
      const finished = [...runningJobIds].some((id) => {
        const job = merged.find((row) => String(row.id) === id);
        return !job || !isRunningJob(job);
      });
      if (finished) {
        requestHeaderRefresh(); // 导入完成：页头击杀 / 进度 / 下次上班可能变化
        renderSettings(el, project, me, 1).catch(() => {});
        return;
      }
      refreshQueueRows(jobs);
      if (stillRunning.length) scheduleJobPoll();
    }, 2500);
  };
  if (runningJobIds.size) scheduleJobPoll();
  el.querySelector("#export-json").onclick = async () => {
    try {
      const data = await api.backupProject(project.id);
      downloadJson(`ffxivsp-project-${project.id}-backup.json`, data);
    } catch (e) { toast(e.message || "导出失败", true); }
  };
  el.querySelector("#del-project").onclick = async () => {
    const okDelete = await confirmDialog({
      title: "删除项目",
      message: `确定删除项目「${project.name}」？\n报告、战斗、名册会一起删除，数据不可恢复。`,
      confirmLabel: "删除项目",
      danger: true,
    });
    if (!okDelete) return;
    try {
      await api.deleteProject(project.id);
      toast("项目已删除");
      navigate("/manage");
    } catch (e) { toast(e.message, true); }
  };

  const pickBtn = el.querySelector("#pick-reports");
  if (pickBtn) {
    pickBtn.onclick = () => reportPickerDialog(project, () => {
      if (el.isConnected) renderSettings(el, project, me, 1);
    });
  }

  await renderWatches(el, project);
  if (readOnly) applyReadOnlySettings(el);
}

/** 归档后只读：禁用设置页所有写操作控件，只留取消归档 / 导出 / 报告分页。 */
function applyReadOnlySettings(el) {
  el.querySelectorAll("input, select, textarea").forEach((node) => { node.disabled = true; });
  el.querySelectorAll("button").forEach((btn) => {
    if (["reopen-project", "export-json"].includes(btn.id)) return;
    if (btn.dataset.rpage) return;
    btn.disabled = true;
  });
}

/** beta4-B1：监控类型标签（通配符 / 正则）。 */
function watchModeLabel(mode) {
  return mode === "regex" ? "正则" : "通配符";
}

/** 监控上次检查结果 → 一行摘要。 */
function watchSummaryText(watch) {
  let res = {};
  try { res = JSON.parse(watch.last_result || "{}"); } catch { res = {}; }
  if (res.error) return `错误：${res.error}`;
  if (res.imported != null) {
    return `检查 ${res.checked || 0} · 匹配 ${res.matched || 0} · 导入 ${res.imported || 0}`;
  }
  return "还没检查过";
}

/** beta4-B1：编辑单个监控用户的类型 / 规则 / 启用状态（多用户由列表逐行管理）。 */
function watchDialog(project, watch, onSaved) {
  const editing = !!watch;
  const m = modal({
    title: editing ? `编辑监控 · 用户 ${watchUserText(watch)}` : "添加监控",
    body: `
      ${editing
        ? `<div class="muted sm">FFLogs 用户 ID：<span class="mono">${esc(watchUserText(watch))}</span></div>`
        : `<div class="field"><label>FFLogs 用户 ID</label>
             <input id="watch-dialog-user" inputmode="numeric" placeholder="数字 ID，多个用逗号分隔"></div>`}
      <div class="field"><label>类型</label>
        <select id="watch-dialog-mode">
          <option value="wildcard">通配符</option><option value="regex">正则</option>
        </select></div>
      <div class="field"><label>匹配规则</label>
        <textarea id="watch-dialog-patterns" placeholder="绝伊甸_*&#10;!*野队*"></textarea>
        <span class="muted sm">通配符 <b>*</b> 任意多字符、<b>?</b> 单字符，一行一个；<b>!</b> 开头排除。正则按整段多行匹配。</span></div>
      <label class="row sm" style="gap:6px;cursor:pointer">
        <input type="checkbox" id="watch-dialog-enabled" checked> 启用（关闭后定时任务不再检查）</label>`,
    actions: [
      { label: "取消", onClick: (_, close) => close() },
      {
        label: editing ? "保存" : "添加", primary: true,
        onClick: async (mask, close) => {
          let source = "";
          if (!editing) {
            source = mask.querySelector("#watch-dialog-user").value.trim();
            if (!/^\d+$/.test(source)) return toast("填 FFLogs 用户 ID（数字）", true);
          }
          const mode = mask.querySelector("#watch-dialog-mode").value;
          const patterns = mask.querySelector("#watch-dialog-patterns").value;
          const enabled = mask.querySelector("#watch-dialog-enabled").checked;
          const button = mask.querySelector(".modal-actions .btn.primary");
          if (button) button.disabled = true;
          try {
            if (editing) {
              await api.patchWatch(watch.id, { patterns, mode, enabled });
            } else {
              await api.createWatch(project.id, {
                source_type: "user", source_value: source, patterns, mode, enabled,
              });
            }
            close();
            toast(editing ? "监控已更新" : "监控已添加");
            if (onSaved) await onSaved();
          } catch (e) {
            if (button) button.disabled = false;
            toast(e.message, true);
          }
        },
      },
    ],
  });
  const modeEl = m.bodyEl.querySelector("#watch-dialog-mode");
  const patternsEl = m.bodyEl.querySelector("#watch-dialog-patterns");
  const enabledEl = m.bodyEl.querySelector("#watch-dialog-enabled");
  if (modeEl) modeEl.value = editing ? (watch.mode === "regex" ? "regex" : "wildcard") : "wildcard";
  if (patternsEl) patternsEl.value = editing ? (watch.patterns || "") : "";
  if (enabledEl) enabledEl.checked = editing ? watch.enabled !== false : true;
  const userEl = m.bodyEl.querySelector("#watch-dialog-user");
  if (userEl) userEl.focus();
}

function watchUserText(watch) {
  if (!watch) return "—";
  if (Array.isArray(watch.source_values) && watch.source_values.length) {
    return watch.source_values.map(String).join(" / ");
  }
  return String(watch.source_value || "—");
}

/**
 * beta4-B1 批量添加监控用户：优先 `/watches/bulk`（B1），旧后端 404/405 时逐个创建。
 * 每个用户一行监控；已存在的用户由调用方先过滤。
 */
async function createWatchRows(projectId, ids, { patterns = "", mode = "wildcard", enabled = true } = {}) {
  if (!ids.length) return [];
  try {
    const res = await api.createWatchesBulk(projectId, {
      user_ids: ids, patterns, mode, enabled,
    });
    if (Array.isArray(res)) return res;
    if (res && Array.isArray(res.items)) return res.items;
    return [];
  } catch (e) {
    if (e.status !== 404 && e.status !== 405) throw e;
    const created = [];
    for (const id of ids) {
      created.push(await api.createWatch(projectId, {
        source_type: "user", source_value: id, patterns, mode, enabled,
      }));
    }
    return created;
  }
}

async function renderWatches(el, project) {
  const box = el.querySelector("#watch-list");
  if (!box) return;
  let watches = [];

  const load = async () => {
    try {
      watches = await api.watches(project.id);
    } catch (e) {
      box.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
      return;
    }
    if (!watches.length) {
      box.innerHTML = `<div class="empty">还没有监控用户</div>`;
      return;
    }
    // beta4-B1：多用户监控列表 —— 用户 ID / 类型 / 规则 / 启用 / 编辑·删除，每个用户一行。
    box.innerHTML = `<div class="table-wrap"><table class="list watch-table">
      <thead><tr><th>用户 ID</th><th>类型</th><th>匹配规则</th><th class="watch-enabled-col">启用</th>
        <th class="watch-actions-col">操作</th></tr></thead>
      <tbody>${watches.map((w) => `<tr data-watch="${w.id}">
        <td class="mono watch-user">${esc(watchUserText(w))}</td>
        <td class="watch-mode"><span class="badge">${esc(watchModeLabel(w.mode))}</span></td>
        <td>
          <div class="mono watch-patterns">${esc(w.patterns || "（全部）")}</div>
          <div class="muted sm">${esc(watchSummaryText(w))}${w.last_checked_at ? ` · 最近 ${esc(fmtDateTime(w.last_checked_at))}` : ""}</div>
        </td>
        <td class="watch-enabled">
          <label class="switch-inline"><input type="checkbox" data-wenabled="${w.id}" ${w.enabled ? "checked" : ""}>
            <span>${w.enabled ? "启用" : "已暂停"}</span></label>
        </td>
        <td class="watch-actions"><div class="cell-actions">
          <button class="btn sm ghost" data-wedit="${w.id}">编辑</button>
          <button class="btn sm ghost danger" data-wdel="${w.id}">删除</button>
        </div></td>
      </tr>`).join("")}</tbody></table></div>`;

    box.querySelectorAll("[data-wenabled]").forEach((cb) => {
      cb.onchange = async () => {
        const watchId = Number(cb.dataset.wenabled);
        const enabled = cb.checked;
        cb.disabled = true;
        try {
          await api.patchWatch(watchId, { enabled });
          toast(enabled ? "监控已启用" : "监控已暂停");
          await load();
        } catch (e) {
          cb.checked = !enabled;
          cb.disabled = false;
          toast(e.message, true);
        }
      };
    });
    box.querySelectorAll("[data-wedit]").forEach((btn) => {
      btn.onclick = () => {
        const watch = watches.find((item) => item.id === Number(btn.dataset.wedit));
        if (watch) watchDialog(project, watch, load);
      };
    });
    box.querySelectorAll("[data-wdel]").forEach((btn) => {
      btn.onclick = async () => {
        const ok = await confirmDialog({
          title: "删除监控",
          message: "删除这个监控用户？之后不会再自动导入该用户的报告。",
          confirmLabel: "删除",
          danger: true,
        });
        if (!ok) return;
        try {
          await api.deleteWatch(Number(btn.dataset.wdel));
          toast("已删除监控");
          await load();
        } catch (e) { toast(e.message, true); }
      };
    });
  };

  const inlineAdd = el.querySelector("#watch-add");
  if (inlineAdd) {
    inlineAdd.onclick = async () => {
      const input = el.querySelector("#watch-user");
      const raw = (input.value || "").trim();
      const ids = [...new Set(raw.split(/[\s,，;；、]+/).map((item) => item.trim())
        .filter((item) => /^\d+$/.test(item)))];
      if (!ids.length) return toast("填 FFLogs 用户 ID（数字，可多个）", true);
      const existing = new Set(watches.map((w) => watchUserText(w)));
      const missing = ids.filter((id) => !existing.has(id));
      if (!missing.length) return toast("这些用户已经在监控列表里了", true);
      const patterns = el.querySelector("#watch-patterns").value;
      const mode = el.querySelector("#watch-mode").value;
      inlineAdd.disabled = true;
      try {
        await createWatchRows(project.id, missing, { patterns, mode, enabled: true });
        el.querySelector("#watch-user").value = "";
        el.querySelector("#watch-patterns").value = "";
        toast(`已添加 ${missing.length} 个监控${ids.length > missing.length
          ? `（${ids.length - missing.length} 个已存在）` : ""}`);
        await load();
      } catch (e) {
        toast(e.message, true);
      } finally {
        inlineAdd.disabled = false;
      }
    };
  }

  await load();
}

/* ------------------------------------------------------------ 从上传者选择报告 */

const PREVIEW_CACHE_TTL_MS = 5 * 60_000;
/**
 * key = 项目|用户|份数[|from|to] → {at, data}；
 * 同一用户 + 份数 + 日期区间只请求一次 FFLogs（5 分钟内命中缓存）。
 */
const previewCache = new Map();
/** 同一个 key 的并发请求合并成一个：避免双击 / 多入口重复打 FFLogs。 */
const previewInflight = new Map();

/** 预览日期统一成 YYYY-MM-DD；`yyyy/mm/dd`、`yyyy.mm.dd` 也接受，非法返回 ""。 */
export function normalizePreviewDate(value) {
  const text = String(value || "").trim().replace(/[/.]/g, "-");
  const match = /^(\d{4})-(\d{1,2})-(\d{1,2})$/.exec(text);
  if (!match) return "";
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const iso = `${match[1]}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
  const date = new Date(`${iso}T00:00:00`);
  if (!Number.isFinite(date.getTime())
      || date.getFullYear() !== year || date.getMonth() + 1 !== month || date.getDate() !== day) {
    return "";
  }
  return iso;
}

export function previewCacheKey(projectId, userId, count, from = "", to = "") {
  const base = `${Number(projectId) || 0}|${String(userId || "").trim()}|${Number(count) || 50}`;
  const start = normalizePreviewDate(from);
  const end = normalizePreviewDate(to);
  // 没填日期时保持旧的 key 形状（7|123|50），只有日期区间才追加段。
  return start || end ? `${base}|${start}|${end}` : base;
}

/** 5 分钟内的缓存命中（stale 视为未命中）；导出给无浏览器冒烟脚本断言缓存。 */
export function previewCachePeek(key) {
  const hit = previewCache.get(key);
  return hit && Date.now() - hit.at < PREVIEW_CACHE_TTL_MS ? hit : null;
}

/** 缓存 + in-flight 合并：同一 key 只发一次预览请求；成功后写入 5 分钟缓存。 */
export function fetchPreviewData(key, projectId, params) {
  const hit = previewCachePeek(key);
  if (hit) return Promise.resolve(hit.data);
  const running = previewInflight.get(key);
  if (running) return running;
  const task = api.previewReports(projectId, params).then((data) => {
    const now = Date.now();
    // 写新结果前清掉过期条目，避免长时间会话里按「用户 + 份数 + 日期区间」堆积大响应。
    for (const [oldKey, entry] of previewCache) {
      if (now - entry.at >= PREVIEW_CACHE_TTL_MS) previewCache.delete(oldKey);
    }
    previewCache.set(key, { at: now, data });
    return data;
  }).finally(() => {
    if (previewInflight.get(key) === task) previewInflight.delete(key);
  });
  previewInflight.set(key, task);
  return task;
}

/** 预览请求 / 缓存的摘要，用于弹窗底部的「查询 / 点数」提示。 */
export function previewQueryHint(data, { count = 50, from = "", to = "", fromCache = false } = {}) {
  const rawQueries = Number(data && (data.queries ?? data.query_count ?? data.queryCount));
  const rawPoints = Number(data && (data.points ?? data.points_used ?? data.points_cost ?? data.cost));
  const listQueries = Math.max(1, Math.ceil((Number(count) || 50) / 100));
  const parts = [];
  if (fromCache) {
    parts.push("缓存命中（5 分钟内不重复查询）");
    parts.push("本次 0 次查询 · 0 点");
  } else {
    parts.push(from || to ? `已按日期区间查询 ${from || "最早"} ~ ${to || "今天"}（最多 ${count} 份）`
      : `已拉取最近 ${count} 份`);
    if (Number.isFinite(rawQueries) && rawQueries > 0) parts.push(`${rawQueries} 次查询`);
    else parts.push(`列表查询 ≈${listQueries} 次 + 副本识别 ≤20 次`);
    if (Number.isFinite(rawPoints) && rawPoints > 0) parts.push(`消耗 ${rawPoints} 点`);
    else parts.push("点数消耗以 FFLogs 计费为准");
  }
  parts.push("标题 / 副本筛选与翻页都在本地完成，不再请求 FFLogs");
  return parts.join(" · ");
}

/* AstrBot 视图沙箱无 LocalStorage：记住的 FFLogs 用户 ID 用模块内数组缓存，
   本次会话有效，刷新页面后不保留。 */
let previewUsersMemory = null;

function readPreviewUsers() {
  if (previewUsersMemory) return previewUsersMemory;
  previewUsersMemory = [];
  return previewUsersMemory;
}

function rememberPreviewUser(userId) {
  const id = String(userId || "").trim();
  if (!/^\d+$/.test(id)) return readPreviewUsers();
  previewUsersMemory = [id, ...readPreviewUsers().filter((value) => value !== id)].slice(0, 8);
  return previewUsersMemory;
}

/** 预览响应归一化：reports / items / rows / list 均可，逐项补 code / 副本 / 时间。 */
export function previewRowsFromResponse(res) {
  const payload = Array.isArray(res) ? { reports: res }
    : (res && typeof res === "object" ? res : {});
  const list = Array.isArray(payload.reports) ? payload.reports
    : Array.isArray(payload.items) ? payload.items
      : Array.isArray(payload.rows) ? payload.rows
        : Array.isArray(payload.list) ? payload.list : [];
  return list.map((row) => {
    const start = row && (row.start_time ?? row.startTime);
    const startMs = start == null || start === ""
      ? null
      : (Number.isFinite(Number(start)) ? Number(start) : Date.parse(String(start)));
    return {
      code: String((row && row.code) || "").trim(),
      title: String((row && row.title) || ""),
      start_time: Number.isFinite(startMs) ? startMs : null,
      encounter_id: row && row.encounter_id != null && Number.isFinite(Number(row.encounter_id))
        ? Number(row.encounter_id) : null,
      encounter_name: String((row && (row.encounter_name || row.encounter_name_cn || row.zone)) || ""),
      zone: String((row && row.zone) || ""),
      imported: Boolean(row && row.imported),
    };
  }).filter((row) => row.code);
}

/** 本地筛选：标题 / 报告码关键词 + 副本 ID（拿不到 ID 时按副本名 / zone 兜底）。 */
export function filterPreviewRows(rows, { q = "", encounterId = null, encounterName = "" } = {}) {
  const needle = String(q || "").trim().toLowerCase();
  const wanted = encounterId == null || encounterId === "" ? null : Number(encounterId);
  const wantedName = String(encounterName || "").trim();
  return (rows || []).filter((row) => {
    if (needle) {
      const haystack = `${row.title || ""} ${row.code || ""} ${row.encounter_name || ""} ${row.zone || ""}`
        .toLowerCase();
      if (!haystack.includes(needle)) return false;
    }
    if (wanted != null) {
      const idHit = Number(row.encounter_id) === wanted;
      const nameHit = !idHit && wantedName !== "" && [row.encounter_name, row.zone]
        .some((name) => String(name || "").trim() === wantedName);
      if (!idHit && !nameHit) return false;
    }
    return true;
  });
}

/** 本地分页（每页 20），页码越界时夹回有效范围。 */
export function paginateRows(rows, page = 1, pageSize = 20) {
  const total = (rows || []).length;
  const pages = Math.max(1, Math.ceil(total / Math.max(1, pageSize)));
  const current = Math.min(Math.max(1, Number(page) || 1), pages);
  return {
    items: (rows || []).slice((current - 1) * pageSize, current * pageSize),
    total,
    page: current,
    pages,
  };
}

function previewEncounterOptions(encounters, rows) {
  const seen = new Map();
  for (const item of encounters || []) {
    if (item && item.id != null) seen.set(Number(item.id), item.name || item.name_cn || `#${item.id}`);
  }
  for (const row of rows || []) {
    if (row.encounter_id != null && !seen.has(row.encounter_id)) {
      seen.set(row.encounter_id, row.encounter_name || `#${row.encounter_id}`);
    }
  }
  return seen;
}

function previewProgressDialog(count, from = "", to = "") {
  const scope = from || to ? `日期区间 ${from || "最早"} ~ ${to || "今天"}` : `最近 ${esc(count)} 份报告`;
  return modal({
    title: "查询上传者报告",
    body: `<p class="muted sm">正在查询${scope}（第一次查询可能较慢，只查这一次；并发请求数由系统设置控制）…</p>
      <div class="progress-bar indeterminate" role="progressbar" aria-label="查询中"><i></i></div>
      <p class="muted sm">结果缓存 5 分钟；查询完成后，标题搜索、副本筛选与翻页都在本地完成，不再请求 FFLogs。</p>`,
    actions: [],
  });
}

function reportPickerDialog(project, onDone) {
  const PAGE_SIZE = 20;
  const users = readPreviewUsers();
  const historyOptionsHTML = (list) => `<option value="">历史用户…</option>${list
    .map((id) => `<option value="${esc(id)}">${esc(id)}</option>`).join("")}`;
  let allRows = [];
  let encounters = [];
  let searched = false;
  let busy = false;
  const state = { q: "", encounterId: null, encounterName: "", page: 1, pageSize: PAGE_SIZE };
  const selected = new Set();

  const m = modal({
    title: "从上传者选择报告",
    body: `
      <div class="row rp-filter" style="gap:10px;align-items:flex-end">
        <div class="field rp-user-field"><label>FFLogs 用户 ID（可选历史或手填）</label>
          <div class="rp-user-control">
            <select id="rp-user-history" aria-label="历史用户 ID">${historyOptionsHTML(users)}</select>
            <input id="rp-user" inputmode="numeric" placeholder="数字 ID" autocomplete="off">
          </div></div>
        <div class="field"><label>最近份数</label>
          <select id="rp-count" style="width:96px">
            <option value="25">25</option><option value="50" selected>50</option>
            <option value="100">100</option><option value="200">200</option>
          </select></div>
        <div class="field"><label>开始日期</label>
          <input id="rp-from" type="date" data-tip="完整日期 YYYY-MM-DD（可留空）" style="width:150px"></div>
        <div class="field"><label>结束日期</label>
          <input id="rp-to" type="date" data-tip="完整日期 YYYY-MM-DD（可留空）" style="width:150px"></div>
        <button class="btn sm primary" id="rp-search">查询</button>
        <button class="btn sm ghost" id="rp-forget" type="button">清除用户记录</button>
      </div>
      <p class="muted sm rp-hint" id="rp-hint">第一次查询可能较慢（走 FFLogs），结果缓存 5 分钟；
        填开始 / 结束日期就按日期区间查一次（留空 = 最近份数）；并发请求数由「系统设置 → 并发请求」控制；
        标题 / 副本筛选与翻页都在本地完成，不再请求 FFLogs。</p>
      <div class="row rp-local-filter" style="gap:8px;align-items:center">
        <input id="rp-q" type="search" placeholder="搜索标题 / 报告码（本地）" style="flex:1 1 200px">
        <select id="rp-encounter" style="min-width:220px"><option value="">全部副本</option></select>
        <button class="btn sm ghost" id="rp-all" type="button">全选本页</button>
        <button class="btn sm ghost" id="rp-none" type="button">清空选择</button>
      </div>
      <div class="row rp-meta" style="gap:10px">
        <span class="muted sm" id="rp-stats"></span>
        <span class="grow"></span>
        <span class="muted sm" id="rp-api"></span>
      </div>
      <div id="rp-result" class="rp-result sm"><span class="muted">填用户 ID 后点查询</span></div>`,
    actions: [
      { label: "取消", onClick: (_, close) => close() },
      {
        label: "导入所选", primary: true,
        onClick: async (mask, close) => {
          if (busy) return; // 防止重复提交
          const codes = [...selected];
          if (!codes.length) return toast("先选择要导入的报告", true);
          busy = true;
          const okBtn = mask.querySelector(".modal-actions .btn.primary");
          if (okBtn) okBtn.disabled = true;
          close();
          // 本地占位任务：关闭弹窗后「已导入日志」立刻能看到待导入行。
          const localId = `local-${Date.now()}-${Math.random().toString(16).slice(2, 6)}`;
          pendingImportJobs.set(localId, {
            id: localId, kind: "import_reports", kind_label: "日志导入",
            project_id: project.id, status: "running", status_label: "导入中",
            done: 0, total: codes.length, meta: { codes }, started_at: Date.now(), local: true,
          });
          if (onDone) {
            onDone();
            // 设置页重绘后把「已导入日志」滚到视口中间，让待导入行立刻可见。
            scrollToIdWhenReady("report-block");
          }
          toast(`已开始导入 ${codes.length} 份报告…`);
          let lastText = "";
          let activeJobId = null;
          try {
            const res = await api.bulkImport(project.id, codes);
            const job = jobFromResponse(res);
            pendingImportJobs.delete(localId);
            if (job && job.id) {
              try { window.dispatchEvent(new CustomEvent("ffxivsp:jobs-changed")); } catch { /* 非浏览器环境 */ }
              activeJobId = String(job.id);
              pendingImportJobs.set(activeJobId, {
                ...job, meta: { ...(job.meta || {}), codes },
              });
              if (onDone) onDone();
              const final = await api.waitForJob(job.id, {
                maxWaitMs: 30 * 60_000,
                onProgress: (progress) => {
                  const text = jobProgressText(progress);
                  const line = `导入中… ${text || `${progress.done || 0}/${progress.total || codes.length}`}`;
                  if (line !== lastText) { lastText = line; toast(line); }
                },
              });
              if (!final || final.status === "gone") {
                toast("导入任务已结束，报告列表已刷新");
              } else if (final.status === "error") {
                toast(final.error || "导入失败", true);
              } else if (final.status === "timeout") {
                toast("导入仍在后台进行，稍后刷新查看");
              } else {
                const imported = final.imported ?? final.done ?? 0;
                const failed = final.failed || 0;
                const skipped = final.skipped || 0;
                toast(`导入完成 · 成功 ${imported}/${final.total || imported}`
                  + (failed ? ` · 失败 ${failed}` : "")
                  + (skipped ? ` · 跳过 ${skipped}` : ""));
              }
            } else {
              toast(`导入任务已提交（${codes.length} 份）`);
            }
          } catch (e) {
            pendingImportJobs.delete(localId);
            toast(e.message, true);
          } finally {
            if (activeJobId) pendingImportJobs.delete(activeJobId);
            requestHeaderRefresh(); // 导入完成：刷新页头统计
            if (onDone) onDone();
          }
        },
      },
    ],
  });
  m.mask.classList.add("wide", "report-picker");

  const node = (selector) => m.mask.querySelector(selector);

  const drawApiHint = () => {
    api.fflogsStatus().then((status) => {
      const target = node("#rp-api");
      if (!target) return;
      if (!status || !status.configured) {
        target.textContent = "FFLogs API 未配置";
        return;
      }
      const warn = Number.isFinite(Number(status.points_warn)) ? Number(status.points_warn) : 200;
      const danger = Number.isFinite(Number(status.points_danger)) ? Number(status.points_danger) : 50;
      const remaining = Number(status.remaining);
      target.textContent = `API 剩余 ${remaining}/${status.limit_per_hour}`
        + (remaining < danger ? "（低于红色阈值）" : remaining < warn ? "（低于黄色阈值）" : "");
    }).catch(() => { /* 提示失败不影响查询 */ });
  };

  const setBusy = (value) => {
    const btn = node("#rp-search");
    if (!btn) return;
    btn.disabled = value;
    btn.textContent = value ? "查询中…" : "查询";
  };

  const draw = () => {
    const box = node("#rp-result");
    if (!box) return;
    if (!searched) {
      box.innerHTML = `<span class="muted">填用户 ID 后点查询</span>`;
      return;
    }
    const filtered = filterPreviewRows(allRows, state);
    const paged = paginateRows(filtered, state.page, state.pageSize);
    state.page = paged.page;
    const encounterMap = previewEncounterOptions(encounters, allRows);
    const encounterSelect = node("#rp-encounter");
    if (encounterSelect) {
      const current = state.encounterId == null ? "" : String(state.encounterId);
      encounterSelect.innerHTML = `<option value="">全部副本</option>${[...encounterMap.entries()]
        .map(([id, name]) => `<option value="${id}" ${String(id) === current ? "selected" : ""}>${esc(name || `#${id}`)}</option>`)
        .join("")}`;
    }
    const stats = node("#rp-stats");
    if (stats) {
      stats.textContent = `共 ${allRows.length} 份 · 当前筛选 ${filtered.length} 份 · 已选 ${selected.size} 份`;
    }
    const rows = paged.items.map((row) => `<tr>
      <td><input type="checkbox" data-code="${esc(row.code)}" ${row.imported ? "disabled" : ""}
        ${selected.has(row.code) ? "checked" : ""}></td>
      <td><div>${esc(row.title || "—")}</div><div class="muted sm mono">${esc(row.code)}</div></td>
      <td class="muted sm">${row.start_time ? fmtDateTime(row.start_time) : "—"}</td>
      <td class="muted sm">${esc(row.encounter_name || row.zone || "—")}</td>
      <td>${row.imported ? `<span class="badge ok">已导入</span>` : `<span class="badge">未导入</span>`}</td>
    </tr>`).join("");
    box.innerHTML = `
      ${rows ? `<div class="rp-scroll"><table class="list"><thead><tr>
        <th style="width:34px"></th><th>标题</th><th style="width:150px">日期</th>
        <th>副本</th><th style="width:76px">状态</th>
      </tr></thead><tbody>${rows}</tbody></table></div>` : `<div class="empty">没有匹配的报告</div>`}
      <div class="pager" style="margin-top:8px">
        <button class="btn sm ghost" data-rppage="prev" ${paged.page <= 1 ? "disabled" : ""}>上一页</button>
        <span class="muted sm">第 ${paged.page}/${paged.pages} 页 · 每页 ${state.pageSize}</span>
        <button class="btn sm ghost" data-rppage="next" ${paged.page >= paged.pages ? "disabled" : ""}>下一页</button>
      </div>`;
    box.querySelectorAll("[data-code]").forEach((cb) => {
      cb.onchange = () => {
        if (cb.checked) selected.add(cb.dataset.code);
        else selected.delete(cb.dataset.code);
        // 只更新统计，不重建列表：重建会把 .rp-scroll 的滚动位置重置到顶部。
        const stats = node("#rp-stats");
        if (stats) {
          const filtered = filterPreviewRows(allRows, state);
          stats.textContent = `共 ${allRows.length} 份 · 当前筛选 ${filtered.length} 份 · 已选 ${selected.size} 份`;
        }
      };
    });
    const prev = box.querySelector('[data-rppage="prev"]');
    const next = box.querySelector('[data-rppage="next"]');
    if (prev) prev.onclick = () => { if (paged.page > 1) { state.page = paged.page - 1; draw(); } };
    if (next) next.onclick = () => { if (paged.page < paged.pages) { state.page = paged.page + 1; draw(); } };
  };

  /** 重绘结果区但保持列表滚动位置（全选 / 清空选择用）。 */
  const redrawKeepScroll = () => {
    const box = node("#rp-result");
    const old = box ? box.querySelector(".rp-scroll") : null;
    const top = old ? old.scrollTop : 0;
    draw();
    const next = box ? box.querySelector(".rp-scroll") : null;
    if (next) next.scrollTop = top;
  };

  const search = async () => {
    if (busy) return;
    const manualUser = (node("#rp-user").value || "").trim();
    const historyUser = (node("#rp-user-history").value || "").trim();
    const user = manualUser || historyUser;
    if (!/^\d+$/.test(user)) return toast("填 FFLogs 用户 ID（数字）", true);
    const count = Math.max(1, Math.min(200, Number(node("#rp-count").value) || 50));
    // type=date 的 value 天然是 YYYY-MM-DD；仍走 normalizePreviewDate 兼容手填 / 旧浏览器。
    const fromRaw = node("#rp-from") ? node("#rp-from").value.trim() : "";
    const toRaw = node("#rp-to") ? node("#rp-to").value.trim() : "";
    const from = normalizePreviewDate(fromRaw);
    const to = normalizePreviewDate(toRaw);
    if ((fromRaw && !from) || (toRaw && !to)) {
      return toast("日期请选择完整日期", true);
    }
    if (from && to && from > to) return toast("开始日期不能晚于结束日期", true);
    const key = previewCacheKey(project.id, user, count, from, to);
    const cached = previewCachePeek(key);
    const hitCache = Boolean(cached);
    let data = null;
    let fromCache = false;
    busy = true;
    setBusy(true);
    try {
      if (hitCache) {
        data = cached.data;
        fromCache = true;
      } else {
        const progress = previewProgressDialog(count, from, to);
        try {
          // 一次预览请求：limit=count；有日期就带 from/to（YYYY-MM-DD），否则按最近份数
          // 从 2000-01-01 起取。encounter_id=0 = 后端本轮不做项目副本过滤，
          // 副本 / 标题筛选全部由前端本地完成（不产生第二次 FFLogs 查询）。
          data = await fetchPreviewData(key, project.id, {
            userId: user, count, days: 365, limit: count, page: 1,
            from: from || "2000-01-01", to: to || "", encounterId: 0,
          });
        } finally {
          progress.close();
        }
      }
      const remembered = rememberPreviewUser(user);
      const history = node("#rp-user-history");
      if (history) {
        history.innerHTML = historyOptionsHTML(remembered);
        history.value = remembered.includes(user) ? user : "";
      }
      if (node("#rp-user")) node("#rp-user").value = user;
      allRows = previewRowsFromResponse(data);
      encounters = Array.isArray(data && data.encounters) ? data.encounters : [];
      searched = true;
      state.q = "";
      state.encounterId = null;
      state.encounterName = "";
      state.page = 1;
      const qInput = node("#rp-q");
      if (qInput) qInput.value = "";
      const hint = node("#rp-hint");
      if (hint) {
        hint.textContent = previewQueryHint(data, { count, from, to, fromCache });
      }
      // 真正的查询之后刷新一次剩余点数（/system/fflogs-status 服务端缓存 60 秒，
      // 与预览无关，也不会触发任何筛选请求）；缓存命中时点数没变，不重复请求。
      if (!fromCache) drawApiHint();
      draw();
    } catch (e) {
      toast(e.message, true);
    } finally {
      busy = false;
      setBusy(false);
    }
  };

  node("#rp-search").onclick = () => search();
  node("#rp-user").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); search(); }
  });
  // 份数 / 日期只在「查询」时发请求；改动本身只更新提示，不触发任何 FFLogs 查询。
  const fromInput = node("#rp-from");
  const toInput = node("#rp-to");
  const idleHint = () => {
    const hint = node("#rp-hint");
    if (!hint) return;
    const count = Math.max(1, Math.min(200, Number(node("#rp-count").value) || 50));
    const rawFrom = fromInput ? fromInput.value.trim() : "";
    const rawTo = toInput ? toInput.value.trim() : "";
    const from = normalizePreviewDate(rawFrom);
    const to = normalizePreviewDate(rawTo);
    if ((rawFrom && !from) || (rawTo && !to)) {
      hint.textContent = "日期请选择完整日期（留空 = 最近份数）；点「查询」只查一次。";
      return;
    }
    const scope = from || to
      ? `日期区间 ${from || "最早"} ~ ${to || "今天"}（最多 ${count} 份）`
      : `最近 ${count} 份`;
    hint.textContent = `${scope}，只查询一次；第一次查询可能较慢，结果缓存 5 分钟；`
      + "并发请求数由「系统设置 → 并发请求」控制；标题 / 副本筛选与翻页都在本地完成。";
  };
  node("#rp-count").onchange = idleHint;
  node("#rp-user-history").onchange = () => {
    const picked = node("#rp-user-history").value;
    if (picked && node("#rp-user")) node("#rp-user").value = picked;
    idleHint();
  };
  for (const input of [fromInput, toInput]) {
    if (!input) continue;
    input.addEventListener("change", idleHint);
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); search(); }
    });
  }
  node("#rp-forget").onclick = () => {
    previewUsersMemory = [];
    const history = node("#rp-user-history");
    if (history) history.innerHTML = historyOptionsHTML([]);
    toast("已清除记住的 FFLogs 用户 ID");
  };
  node("#rp-q").addEventListener("input", () => {
    state.q = node("#rp-q").value;
    state.page = 1;
    draw();
  });
  node("#rp-encounter").onchange = () => {
    const select = node("#rp-encounter");
    const value = select.value;
    state.encounterId = value ? Number(value) : null;
    const option = select.selectedOptions && select.selectedOptions[0];
    state.encounterName = value && option ? option.textContent.trim() : "";
    state.page = 1;
    draw(); // 纯本地筛选：不调用 api.previewReports
  };
  node("#rp-all").onclick = () => {
    const filtered = filterPreviewRows(allRows, state);
    const paged = paginateRows(filtered, state.page, state.pageSize);
    for (const row of paged.items) {
      if (!row.imported) selected.add(row.code);
    }
    redrawKeepScroll();
  };
  node("#rp-none").onclick = () => {
    selected.clear();
    redrawKeepScroll();
  };
  drawApiHint();
  draw();
  node("#rp-user").focus();
}

/* ------------------------------------------------------------ 运行日志 */

const LOG_LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR"];

function logRowClass(level) {
  const key = String(level || "").toLowerCase();
  if (key === "debug" || key === "trace") return "debug";
  if (key === "warning" || key === "warn") return "warning";
  if (key === "error" || key === "critical" || key === "fatal") return "error";
  return "info";
}

function logTime(value) {
  if (value == null || value === "") return "—";
  if (typeof value === "string") {
    // beta4-A：日志时间也显示四位年份；保持 YYYY-MM-DD HH:MM:SS 的紧凑列宽。
    const match = value.match(/^(\d{4})-(\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})/);
    if (match) return `${match[1]}-${match[2]} ${match[3]}`;
    const parsed = Date.parse(value);
    if (!Number.isFinite(parsed)) return value;
    return logTime(parsed);
  }
  const ms = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(ms)) return String(value);
  const d = new Date(ms);
  return `${fmtDateFull(ms)} ${fmtTime(ms)}:${String(d.getSeconds()).padStart(2, "0")}`;
}

export function logViewerDialog() {
  let entries = [];
  let logPath = "";
  let busy = false;
  let timer = null;
  let auto = false;

  const m = modal({
    title: "运行日志",
    body: `
      <div class="row" style="gap:10px;align-items:flex-end">
        <div class="field"><label>级别</label>
          <select id="log-level" style="width:112px">
            <option value="">全部</option>${LOG_LEVELS.map((lv) => `<option value="${lv}">${lv}</option>`).join("")}
          </select></div>
        <div class="field"><label>关键词</label>
          <input id="log-q" placeholder="模块或内容" style="min-width:150px"></div>
        <button class="btn sm" id="log-refresh">刷新</button>
        <label class="row sm" style="gap:6px;margin-bottom:8px;cursor:pointer">
          <input type="checkbox" id="log-auto"> 自动刷新（3 秒）
        </label>
        <button class="btn sm" id="log-download">下载</button>
      </div>
      <div class="muted sm mono" id="log-path"></div>
      <div id="log-box" class="table-wrap"><div class="muted sm">加载中…</div></div>`,
    actions: [{ label: "关闭", onClick: (_, close) => close() }],
    onClose: () => {
      auto = false;
      if (timer) { clearInterval(timer); timer = null; }
    },
  });
  m.mask.classList.add("wide", "log-modal");

  const box = m.mask.querySelector("#log-box");
  const pathEl = m.mask.querySelector("#log-path");

  const render = () => {
    if (!entries.length) {
      box.innerHTML = `<div class="empty">没有匹配的日志</div>`;
      return;
    }
    box.innerHTML = `<table class="list log-table"><thead><tr>
      <th style="width:142px">时间</th><th style="width:88px">级别</th><th style="width:132px">模块</th><th>内容</th>
    </tr></thead><tbody>${entries.map((e) => {
      const cls = logRowClass(e.level);
      const badge = cls === "warning" ? "warn" : cls === "error" ? "err" : "";
      return `<tr class="log-row ${cls}">
        <td class="num">${esc(logTime(e.time))}</td>
        <td><span class="badge ${badge}">${esc(e.level || "—")}</span></td>
        <td class="mono">${esc(e.module || "—")}</td>
        <td class="log-msg">${esc(e.message || "")}</td>
      </tr>`;
    }).join("")}</tbody></table>`;
  };

  const load = async () => {
    if (busy) return;
    busy = true;
    try {
      const level = m.mask.querySelector("#log-level").value;
      const q = m.mask.querySelector("#log-q").value.trim();
      const res = await api.logs({ limit: 300, level, q });
      entries = (res && res.entries) || [];
      logPath = (res && res.path) || "";
      pathEl.textContent = logPath ? `日志文件：${logPath}` : "";
      render();
    } catch (e) {
      box.innerHTML = `<div class="row"><span class="badge err">加载失败</span>
        <span class="muted sm">${esc(e.message)}</span></div>`;
    } finally {
      busy = false;
    }
  };

  const stopAuto = () => {
    auto = false;
    if (timer) { clearInterval(timer); timer = null; }
  };

  m.mask.querySelector("#log-refresh").onclick = () => load();
  m.mask.querySelector("#log-level").onchange = () => load();
  m.mask.querySelector("#log-q").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); load(); }
  });
  m.mask.querySelector("#log-auto").onchange = (e) => {
    stopAuto();
    auto = e.target.checked;
    if (!auto) return;
    timer = setInterval(() => {
      if (!auto || !m.mask.isConnected) { stopAuto(); return; }
      load();
    }, 3000);
  };
  m.mask.querySelector("#log-download").onclick = () => {
    if (!entries.length) return toast("没有可下载的日志", true);
    const text = (logPath ? `# ${logPath}\n` : "")
      + entries.map((e) => `[${logTime(e.time)}] ${e.level || "-"} ${e.module || "-"} ${e.message || ""}`).join("\r\n");
    const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `FFXIV_StaticParse-log-${Date.now()}.txt`;
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };

  load();
}
