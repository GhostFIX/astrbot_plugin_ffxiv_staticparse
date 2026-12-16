const WEEKDAYS = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];
const WEEKDAYS_ISO = ["", "周一", "周二", "周三", "周四", "周五", "周六", "周日"];
const CONTENT_TYPE_LABEL = { savage: "零式", ultimate: "绝境", criterion: "异闻", other: "其他" };

/* 0.1.8 固定队位置（顺序固定：坦克 2 / 治疗 2 / 输出 4）。 */
export const POSITION_ORDER = ["MT", "ST", "H1", "H2", "D1", "D2", "D3", "D4"];

/** 产品展示名：页面品牌 / 标题统一用它；英文技术名只用于文件名等非展示场景。 */
export const APP_NAME = "FFXIV固定队工具";

/** 设置浏览器标题：项目页只显示项目名；管理页 / 基础页显示产品名。 */
export function setPageTitle(projectName = "") {
  if (typeof document === "undefined") return;
  const name = String(projectName || "").trim();
  document.title = name || APP_NAME;
}

export function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[c]);
}

/** 角色展示统一 `角色名 · 服务器名`；服务器为空时只留名字，避免出现孤立分隔符。 */
export function nameWithServer(name, server = "") {
  const cleanName = String(name ?? "").trim();
  const cleanServer = String(server ?? "").trim();
  if (!cleanName) return cleanServer || "—";
  return cleanServer ? `${cleanName} · ${cleanServer}` : cleanName;
}

/**
 * beta4-A 共享完整日期：所有展示日期都必须带四位年份。
 * `fmtDate` = `2026-10-30 周五`；需要紧凑列宽时用 `fmtDateFull` = `2026-10-30`。
 * 排序 / 接口 / data-* 里仍使用毫秒或 ISO 字符串，不走这里。
 */
export function fmtDate(ms) {
  if (!ms) return "—";
  const d = new Date(ms);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")} ${WEEKDAYS[d.getDay()]}`;
}

/** 共享紧凑完整日期：`2026-10-30`（四位年份，不带星期）。 */
export function fmtDateFull(ms) {
  if (!ms) return "—";
  const d = new Date(ms);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

export function fmtTime(ms) {
  if (!ms) return "—";
  const d = new Date(ms);
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

export function fmtDateTime(ms) {
  if (!ms) return "—";
  return `${fmtDate(ms)} ${fmtTime(ms)}`;
}

export function fmtDur(ms) {
  if (!ms && ms !== 0) return "—";
  const s = Math.round(ms / 1000);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (h) return `${h}h${String(m).padStart(2, "0")}m`;
  return `${m}m${String(s % 60).padStart(2, "0")}s`;
}

/** 仅进度图「密集日期轴」用的紧凑刻度（MM-DD）；其余展示日期一律用 fmtDate / fmtDateFull。 */
export function fmtMonthDay(ms) {
  if (!ms && ms !== 0) return "—";
  const d = new Date(ms);
  return `${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

/** 最快击杀用：M:SS（超过 60 分钟继续累加分钟）。 */
export function fmtMinSec(ms) {
  if (ms == null || !Number.isFinite(Number(ms))) return "—";
  const s = Math.max(0, Math.round(Number(ms) / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

const PROJECT_STATUS_LABEL = { progging: "开荒中", cleared: "已过本", paused: "暂停", archived: "归档" };

/** 0.1.8 项目状态行（派生指标 + 显式结束日期），总览卡片与项目详情页共用。 */
export function projectStatusLine(project) {
  if (!project) return "";
  const kills = Math.max(0, Number(project.kill_count) || 0);
  if (project.archived || project.read_only || project.ended_on || project.status === "archived") {
    // B1-1：结束固定队改为「归档」语义；旧数据只有 ended_on / read_only 也按归档展示。
    if (!project.ended_on) return `已归档 · 击杀 ${kills} 次`;
    const ended = String(project.ended_on);
    const full = ended.length >= 10 ? ended.slice(0, 10) : ended;
    return `已归档 · 击杀 ${kills} 次 · 归档于 ${full}`;
  }
  if (kills > 0) {
    const first = project.first_kill_at ? `首杀 ${fmtDateFull(project.first_kill_at)}` : "首杀 —";
    const fastest = project.fastest_kill_ms != null
      ? `最快 ${fmtMinSec(project.fastest_kill_ms)}` : "最快 —";
    return `已击杀 ${kills} 次 · ${first} · ${fastest}`;
  }
  const status = PROJECT_STATUS_LABEL[project.status] || project.status || "开荒中";
  const value = project.furthest_total_progress;
  const progress = value != null && Number.isFinite(Number(value))
    ? `${Math.round(Number(value))}%` : "—";
  let text = `${status} · 最远总进度 ${progress}`;
  if (project.furthest_phase != null) text += ` · P${project.furthest_phase}`;
  return text;
}

/**
 * 0.2.0-beta3 项目副标题的副本名：优先后端给的显示名，其次原始 encounter_name，
 * 最后才回退到内容类型（零式 / 绝境…）。副本名本身不做翻译。
 */
export function encounterDisplayName(project) {
  if (!project) return "";
  const raw = project.encounter_display_name || project.encounter_name;
  if (raw != null && String(raw).trim() !== "") return String(raw).trim();
  return CONTENT_TYPE_LABEL[project.content_type] || project.content_type || "";
}

/** beta4：自然日跨度 + 有效战斗时长 → `20 天 · 21 小时 10 分`。 */
export function fmtSpanDuration(days, ms) {
  const parts = [];
  if (days != null && Number.isFinite(Number(days))) {
    parts.push(`${Math.max(0, Math.round(Number(days)))} 天`);
  }
  if (ms != null && Number.isFinite(Number(ms))) {
    const totalMinutes = Math.max(0, Math.round(Number(ms) / 60_000));
    parts.push(`${Math.floor(totalMinutes / 60)} 小时 ${totalMinutes % 60} 分`);
  }
  return parts.join(" · ");
}

function localDayDiff(fromMs, toMs) {
  const from = new Date(Number(fromMs));
  const to = new Date(Number(toMs));
  if (!Number.isFinite(from.getTime()) || !Number.isFinite(to.getTime())) return null;
  const a = new Date(from.getFullYear(), from.getMonth(), from.getDate()).getTime();
  const b = new Date(to.getFullYear(), to.getMonth(), to.getDate()).getTime();
  return Math.max(0, Math.round((b - a) / 86_400_000));
}

/**
 * beta4 项目活跃跨度：优先使用后端 `active_span_days`；旧后端缺失时，
 * 已击杀回退 clear_span_days，未击杀按首战 → 今天计算。有效时长用 active_effective_ms。
 * 返回 `20 天 · 21 小时 10 分`（字段全缺时返回空串）。
 */
export function activeSpanText(project) {
  if (!project) return "";
  let days = project.active_span_days != null
    && Number.isFinite(Number(project.active_span_days))
    ? Math.max(0, Math.round(Number(project.active_span_days)))
    : null;
  if (days == null && project.clear_span_days != null
      && Number.isFinite(Number(project.clear_span_days))) {
    days = Math.max(0, Math.round(Number(project.clear_span_days)));
  }
  if (days == null && project.first_fight_at != null) {
    days = localDayDiff(project.first_fight_at, Date.now());
  }
  const ms = project.active_effective_ms != null
    && Number.isFinite(Number(project.active_effective_ms))
    ? Number(project.active_effective_ms)
    : (project.clear_effective_ms != null
      && Number.isFinite(Number(project.clear_effective_ms))
      ? Number(project.clear_effective_ms) : null);
  return fmtSpanDuration(days, ms);
}

/**
 * beta4 首次过本跨度：`首次过本 · 12 天 · 18 小时 32 分`；未击杀返回空串（不渲染）。
 * 使用后端 clear_span_days / clear_effective_ms；字段缺失时按首战 / 首杀日期兜底。
 */
export function clearSpanText(project) {
  if (!project) return "";
  const killed = Number(project.kill_count) > 0 || project.first_kill_at != null;
  if (!killed) return "";
  let days = project.clear_span_days != null
    && Number.isFinite(Number(project.clear_span_days))
    ? Math.max(0, Math.round(Number(project.clear_span_days)))
    : null;
  if (days == null && project.first_fight_at != null && project.first_kill_at != null) {
    days = localDayDiff(project.first_fight_at, project.first_kill_at);
  }
  const ms = project.clear_effective_ms != null
    && Number.isFinite(Number(project.clear_effective_ms))
    ? Number(project.clear_effective_ms) : null;
  const text = fmtSpanDuration(days, ms);
  return text ? `首次过本 · ${text}` : "首次过本";
}

export function fmtRel(ms) {
  if (!ms) return "";
  const diff = ms - Date.now();
  const abs = Math.abs(diff);
  const day = Math.floor(abs / 86400_000);
  const hour = Math.floor(abs / 3600_000);
  if (day >= 1) return diff > 0 ? `${day} 天后` : `${day} 天前`;
  if (hour >= 1) return diff > 0 ? `${hour} 小时后` : `${hour} 小时前`;
  return diff > 0 ? "即将开始" : "刚刚结束";
}

export function weekdayName(iso) {
  // 兼容两种入参：ISO 日期字符串（"2026-12-16"）或 FFLogs 周几编号（1–7，周一=1）。
  if (typeof iso === "string" && iso.includes("-")) {
    const day = new Date(`${iso}T00:00:00`).getDay();
    return WEEKDAYS[day] || "—";
  }
  return WEEKDAYS_ISO[iso] || "—";
}

export function mmToHm(minute) {
  if (minute === 1440) return "24:00";
  return `${String(Math.floor(minute / 60)).padStart(2, "0")}:${String(minute % 60).padStart(2, "0")}`;
}

export function hmToMm(value) {
  const [h, m] = String(value || "0:0").split(":").map(Number);
  return (h || 0) * 60 + (m || 0);
}

export function toLocalInput(ms) {
  const d = new Date(ms);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function fromLocalInput(value) {
  const t = new Date(value).getTime();
  return Number.isFinite(t) ? t : null;
}

export function weekRange(offsetWeeks = 0) {
  const now = new Date();
  const day = (now.getDay() + 6) % 7; // 周一 = 0
  const monday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - day + offsetWeeks * 7);
  const next = new Date(monday.getFullYear(), monday.getMonth(), monday.getDate() + 7);
  return [monday.getTime(), next.getTime()];
}

/** beta4-A：ISO 日期所在周相对 now 所在周的偏移（周一为一周起点；0 = 当前周）。 */
export function weekOffsetOfIso(iso, now = new Date()) {
  const date = new Date(`${iso}T00:00:00`);
  if (!Number.isFinite(date.getTime())) return 0;
  const day = (date.getDay() + 6) % 7;
  const monday = new Date(date.getFullYear(), date.getMonth(), date.getDate() - day);
  const today = (now.getDay() + 6) % 7;
  const currentMonday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - today);
  return Math.round((monday.getTime() - currentMonday.getTime()) / (7 * 86_400_000));
}

export function toast(message, isError = false) {
  const node = document.getElementById("toast");
  node.textContent = message;
  node.className = "toast" + (isError ? " err" : "");
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => node.classList.add("hidden"), 3200);
}

/* 0.1.5：站内路由（/manage、/p/{id}）。AstrBot 面板托管的单文件入口没有服务端路由，
   路由放 hash（#/manage、#/p/{id}?tab=x）；app.js 监听 hashchange 重绘。 */
export function currentHash() {
  return location.hash.replace(/^#/, "") || "/manage";
}

/* 触发浏览器下载 JSON 文件。插件形态下页面与 Dashboard 同源，/api/v1 属于
   Dashboard 自己的命名空间，不能跳转下载；改经桥取数后本地生成 Blob。 */
export function downloadJson(filename, data) {
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}

export function navigate(url) {
  if (!url) return;
  const target = String(url);
  if (target === currentHash()) {
    window.dispatchEvent(new Event("hashchange"));
    return;
  }
  location.hash = target; // 触发 hashchange → app.js 重绘
}

export function modal({ title, body = "", actions = [], onClose }) {
  const root = document.getElementById("modal-root");
  const mask = document.createElement("div");
  mask.className = "modal-mask";
  mask.innerHTML = `<div class="modal"><h3>${esc(title)}</h3><div class="body">${body}</div><div class="modal-actions"></div></div>`;
  const bar = mask.querySelector(".modal-actions");
  const close = () => { mask.remove(); if (onClose) onClose(); };
  for (const action of actions) {
    const btn = document.createElement("button");
    btn.className = "btn" + (action.primary ? " primary" : "");
    btn.textContent = action.label;
    btn.onclick = () => (action.onClick ? action.onClick(mask, close) : close());
    bar.append(btn);
  }
  // 点击遮罩空白处 / 按 Esc 都不关闭：避免误触丢失表单数据。
  // 只有显式操作按钮（以及调用方自己添加的关闭按钮）才会关闭。
  root.append(mask);
  return { mask, close, bodyEl: mask.querySelector(".body") };
}

/**
 * 0.2.0-beta3 通用确认弹窗：Promise<boolean>，复用现有 modal 组件。
 * 取消 / 点按钮以外的关闭路径都返回 false；danger 用于删除等不可恢复操作。
 */
export function confirmDialog({ title = "请确认", message = "", confirmLabel = "确定", danger = false } = {}) {
  return new Promise((resolve) => {
    let settled = false;
    const finish = (ok, close) => {
      if (settled) return;
      settled = true;
      close();
      resolve(ok);
    };
    const m = modal({
      title,
      body: `<p class="confirm-message">${esc(message)}</p>`,
      actions: [
        { label: "取消", onClick: (_, close) => finish(false, close) },
        { label: confirmLabel, primary: !danger, onClick: (_, close) => finish(true, close) },
      ],
      onClose: () => {
        if (settled) return;
        settled = true;
        resolve(false);
      },
    });
    if (danger) {
      const buttons = m.mask.querySelectorAll(".modal-actions .btn");
      const okButton = buttons[buttons.length - 1];
      if (okButton) {
        okButton.classList.remove("primary");
        okButton.classList.add("danger");
      }
    }
  });
}

export function kindBadge(kind) {
  const map = {
    raid: ["上班", "raid"], practice: ["加练", "practice"],
    mixed: ["混合", "warn"], unknown: ["未判定", "unknown"],
    scheduled: ["计划", "scheduled"], confirmed: ["已确认", "confirmed"],
    rescheduled: ["调班", "rescheduled"], extra: ["加练", "extra"], canceled: ["取消", "canceled"],
  };
  const [text, cls] = map[kind] || [kind || "—", ""];
  return `<span class="badge ${cls}">${esc(text)}</span>`;
}

export function coverBadge(cover, label = "") {
  // 0.2.0：覆盖按 8 个位置判定 —— full=全员，short=缺员，none=没有队员参战。
  // beta4-B1 收尾：后端 cover_label 带位置计数（全员 8/8 / 缺员 6/8 / 无人 0/8）时优先使用。
  const map = {
    full: ["全员", "full"], short: ["缺员", "short"], none: ["无人", "none"],
    // 0.1.x 老数据里的 partial 仍按「缺员」显示
    partial: ["缺员", "short"],
  };
  const [base, cls] = map[cover] || ["—", ""];
  // 后端 none 的默认文案是「无队员」；本轮清理统一显示「无人 0/8」。
  const text = String(label || "").trim().replace(/^无队员/, "无人") || base;
  return `<span class="badge ${cls}">${esc(text)}</span>`;
}

export function heatColor(count, max) {
  if (!count) return "";
  const ratio = Math.max(0.18, Math.min(1, count / Math.max(1, max)));
  return `background: rgba(232,115,74,${(0.10 + ratio * 0.62).toFixed(2)});`;
}

/** 击杀列 / 击杀点专用绿色标尺，和阶段列的橙色区分开。 */
export function killColor(count, max) {
  if (!count) return "";
  const ratio = Math.max(0.25, Math.min(1, count / Math.max(1, max)));
  return `background: rgba(92,184,122,${(0.16 + ratio * 0.58).toFixed(2)});`;
}

/* ------------------------------------------------ beta4-B1：出勤四状态 */

/**
 * 后端 `AttendanceOut.status` / 班次计数的中文标签。
 * 0.2.0-beta4-B1 规范四状态：expected=应到 / leave=请假 / absent=缺席 / rest=休息；
 * 旧数据里的 present=实到、substitute=替补 仍兼容展示。
 */
export const ATTENDANCE_STATE_LABELS = {
  expected: "应到",
  present: "实到",
  leave: "请假",
  absent: "缺席",
  rest: "休息",
  extra: "额外",
  substitute: "额外",
};

/** 「调整」弹窗里可选的四种互斥状态（顺序固定）。 */
export const ATTENDANCE_DIALOG_STATES = [
  { value: "expected", label: "应到", tone: "" },
  { value: "leave", label: "请假", tone: "warn" },
  { value: "absent", label: "缺席", tone: "err" },
  { value: "rest", label: "休息", tone: "rest" },
];

export function attendanceStatusLabel(status) {
  const key = String(status ?? "").trim().toLowerCase();
  return ATTENDANCE_STATE_LABELS[key] || key || "—";
}

/** 读取旧行 / 后端状态时收敛到弹窗四状态（实到 / 替补 / 额外都代表「应到里有人」）。 */
export function dialogAttendanceState(status) {
  const key = String(status ?? "").trim().toLowerCase();
  if (key === "leave") return "leave";
  if (key === "absent") return "absent";
  if (key === "rest") return "rest";
  return "expected";
}

export function isRestStatus(status) {
  return String(status ?? "").trim().toLowerCase() === "rest";
}

export function isActualStatus(status) {
  const key = String(status ?? "").trim().toLowerCase();
  return key === "present" || key === "actual";
}

/* ------------------------------------------------ beta4-B1：后台任务展示 */

export const JOB_KIND_LABELS = {
  import_reports: "日志导入",
  roster_pull: "名册拉取",
  dps_sync: "DPS 补缺",
  report_sync: "报告同步",
};
export const JOB_STATUS_LABELS = {
  running: "进行中",
  queued: "排队中",
  done: "已完成",
  error: "失败",
};
/** 顶栏任务胶囊 / 已导入日志队列关心的任务类型。 */
export const ACTIVE_JOB_KINDS = ["import_reports", "roster_pull", "report_sync", "dps_sync", "dps_casts"];

export function jobKindLabel(job) {
  if (!job) return "任务";
  return job.kind_label || JOB_KIND_LABELS[job.kind] || job.kind || "任务";
}

export function jobStatusLabel(job) {
  if (!job) return "";
  return job.status_label || JOB_STATUS_LABELS[job.status] || job.status || "";
}

export function jobDone(job) {
  const value = Number(job && job.done);
  return Number.isFinite(value) ? Math.max(0, value) : 0;
}

export function jobTotal(job) {
  const value = Number(job && job.total);
  return Number.isFinite(value) ? Math.max(0, value) : 0;
}

export function jobPercent(job) {
  const total = jobTotal(job);
  if (total > 0) return Math.min(100, Math.round((jobDone(job) / total) * 100));
  if (job && job.status === "done") return 100;
  return 0;
}

/** 一行任务进度文案：`3/10 · 成功 2 · 跳过 1`；失败任务优先显示错误。 */
export function jobProgressText(job) {
  if (!job) return "";
  if (job.status === "error" && job.error) return String(job.error);
  const parts = [];
  const total = jobTotal(job);
  const done = jobDone(job);
  if (total > 0) parts.push(`${Math.min(done, total)}/${total}`);
  else if (done > 0) parts.push(String(done));
  for (const [key, label] of [
    ["imported", "成功"], ["added", "新增"], ["skipped", "跳过"], ["failed", "失败"],
  ]) {
    const value = Number(job[key]);
    if (Number.isFinite(value) && value > 0) parts.push(`${label} ${value}`);
  }
  const errors = Array.isArray(job.errors) ? job.errors : [];
  // 有失败时透出第一条错误（截断），不然只剩「失败 N」看不出原因。
  if (errors.length && (Number(job.failed) > 0 || job.status === "error")) {
    const first = String(errors[0] || "");
    if (first) parts.push(first.length > 80 ? `${first.slice(0, 80)}…` : first);
  }
  if (!parts.length && errors.length) return errors[0];
  return parts.join(" · ");
}

/** 任务携带的报告码 / 候选人键；兼容数组、逗号分隔字符串与计数三种历史形状。 */
export function jobCodes(job) {
  const lists = [job && job.codes, job && job.meta && job.meta.codes,
    job && job.meta && job.meta.codes_list, job && job.meta && job.meta.items];
  for (const value of lists) {
    if (Array.isArray(value)) {
      return value.map((item) => {
        if (item && typeof item === "object") return String(item.code || item.key || "").trim();
        return String(item || "").trim();
      }).filter(Boolean);
    }
    if (typeof value === "string" && value.trim()) {
      return value.split(/[\s,，;；]+/).map((item) => item.trim()).filter(Boolean);
    }
  }
  return [];
}

/** 从各种「启动任务」响应里取出 job：`{job}` / `{job_id}` / `{task}` / job 本体。 */
export function jobFromResponse(res) {
  if (!res || typeof res !== "object") return null;
  if (res.job && typeof res.job === "object" && res.job.id != null) return res.job;
  if (res.job_id != null) return { ...(res.job || {}), id: String(res.job_id) };
  if (res.task && typeof res.task === "object" && res.task.id != null) return res.task;
  if (res.id != null && (res.kind || res.status)) return res;
  return null;
}

/** 任务是否还值得显示：运行中 / 排队中，或最近 10 分钟内完成（给结果一个可见窗口）。 */
export function isActiveJob(job, now = Date.now(), doneTtlMs = 600_000) {
  if (!job) return false;
  const status = String(job.status || "");
  if (status === "running" || status === "queued") return true;
  if (status !== "done" && status !== "error") return true;
  const finished = Number(job.finished_at);
  if (!Number.isFinite(finished)) return true;
  return now - finished <= doneTtlMs;
}

/**
 * beta4-B1 列表响应归一化：兼容裸数组与 `{items,total,page,pages,page_size,has_more}` 分页对象。
 * `keys` 允许候选 / 预览等接口使用不同的列表键（items / candidates / reports / rows）。
 */
export function normalizeListPayload(data, keys = ["items"]) {
  if (Array.isArray(data)) {
    return {
      items: data, total: data.length, page: 1, pages: 1,
      pageSize: data.length || 20, paged: false, hasMore: false,
    };
  }
  const obj = data && typeof data === "object" && !Array.isArray(data) ? data : {};
  let items = null;
  for (const key of keys) {
    if (Array.isArray(obj[key])) { items = obj[key]; break; }
  }
  if (!items) {
    return { items: [], total: 0, page: 1, pages: 1, pageSize: 20, paged: false, hasMore: false };
  }
  const pageSize = Number(obj.page_size ?? obj.pageSize) || items.length || 20;
  const total = Number.isFinite(Number(obj.total)) ? Number(obj.total) : items.length;
  const pages = Number.isFinite(Number(obj.pages))
    ? Math.max(1, Number(obj.pages))
    : Math.max(1, Math.ceil(total / Math.max(1, pageSize)));
  return {
    items,
    total,
    page: Number.isFinite(Number(obj.page)) ? Math.max(1, Number(obj.page)) : 1,
    pages,
    pageSize,
    paged: true,
    hasMore: obj.has_more === true,
  };
}

export function sortPhases(phases) {
  const key = (p) => {
    // 0.1.9 canonical 标签可能是 "P1: Living Liquid"，仍按 P 编号排序。
    const m = /^P(\d+)(?::|\s|$)/.exec(String(p || ""));
    if (m) return [0, Number(m[1])];
    if (p === "全程") return [1, 0];
    return [2, p];
  };
  return [...phases].sort((a, b) => {
    const [ga, va] = key(a);
    const [gb, vb] = key(b);
    return ga - gb || (typeof va === "number" ? va - vb : String(va).localeCompare(String(vb)));
  });
}

/** 复制文本：优先 Clipboard API，局域网 http 等非安全上下文回退到 execCommand。 */
export async function copyText(text) {
  const value = String(text || "");
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(value);
      return true;
    }
  } catch { /* 继续回退 */ }
  const area = document.createElement("textarea");
  area.value = value;
  area.setAttribute("readonly", "");
  area.style.position = "fixed";
  area.style.left = "-9999px";
  area.style.top = "0";
  document.body.appendChild(area);
  area.focus();
  area.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch { ok = false; }
  area.remove();
  return ok;
}
