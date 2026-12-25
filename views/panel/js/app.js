import { api } from "./api.js";
import {
  esc, fmtDateTime, fmtRel, modal, toast, projectStatusLine, encounterDisplayName,
  activeSpanText, clearSpanText, jobKindLabel, jobStatusLabel, jobProgressText, jobPercent,
  isActiveJob, ACTIVE_JOB_KINDS, setPageTitle, hmToMm, nameWithServer, confirmDialog,
  currentHash, downloadJson,
} from "./ui.js";
import { installTips } from "./tooltip.js";
import { jobIconHTML, jobInfo } from "./roster.js";
import { logViewerDialog, renderProject } from "./project.js";

const app = document.getElementById("app");
window.ffxivspRefreshJobs = () => refreshJobs();
const state = {
  me: false, view: "other", version: "", projectNames: null,
  desktop: false, guestOnly: false,
};

const ACCESS = { public: "公开", password: "口令访问", admin: "仅管理员" };

/* ---------------- 版本显示（/api/v1/health → 顶栏版本徽标；beta4 起移除页脚） ---------------- */
async function loadVersion() {
  try {
    const health = await api.health();
    state.version = health && health.version ? String(health.version) : "";
    state.desktop = !!(health && health.desktop);
    state.guestOnly = !!(health && health.guest_only);
  } catch {
    state.version = "";
  }
  const chip = document.getElementById("app-version");
  if (chip) {
    chip.textContent = state.version ? `v${state.version}` : "";
    chip.classList.toggle("hidden", !state.version);
    chip.dataset.tip = state.version ? `当前版本 ${state.version}` : "";
  }
}

/* ---------------- 主题：跟随 AstrBot Dashboard ----------------
   AstrBot 视图桥会自动维护 <html data-theme> 与 color-scheme（跟随面板亮暗），
   SPA 自身的 data-theme 样式表继续生效，无需也不应再自管主题切换。 */

/* ---------------- 路由：/manage 与 /p/{id}（存于 location.hash） ---------------- */

function currentRoute() {
  const path = currentHash().replace(/\/+$/, "") || "/";
  if (path === "/manage") return { view: "manage", id: null, tab: null };
  const project = /^\/p\/(\d+)(\?.*)?$/.exec(path);
  if (project) {
    const tab = new URLSearchParams(project[2] || "").get("tab") || "kanban";
    return { view: "project", id: Number(project[1]), tab };
  }
  return { view: "unknown", id: null, tab: null };
}

function syncBrand(isManage) {
  const brand = document.getElementById("brand");
  if (!brand) return;
  if (isManage || state.me) {
    brand.classList.add("clickable");
    brand.setAttribute("href", "/manage");
    brand.dataset.tip = "回到固定队列表";
    brand.setAttribute("aria-label", "回到固定队列表");
  } else {
    brand.classList.remove("clickable");
    brand.removeAttribute("href");
    brand.removeAttribute("data-tip");
    brand.removeAttribute("aria-label");
  }
}

function syncTopbar() {
  const isManage = state.view === "manage";
  const isProject = state.view === "project";
  const chrome = isManage || isProject;
  const me = state.me && chrome;

  // 插件形态无登录态：顶栏不渲染登录 / 退出按钮（元素已从 index.html 移除，这里兜底）。
  const settingsBtn = document.getElementById("settings-btn");
  if (settingsBtn) settingsBtn.classList.toggle("hidden", !me);

  // 0.2.0 LOGO 规则：只有 /manage 列表页可点击（回到列表 / 刷新）；
  // 项目页对所有人（含管理员）都不可点，避免误跳转丢掉当前 Tab。
  syncBrand(isManage);

  const who = document.getElementById("who");
  if (me) {
    who.textContent = "管理模式";
    who.classList.remove("hidden");
  } else if (state.guestOnly && chrome) {
    who.textContent = "游客模式";
    who.classList.remove("hidden");
  } else {
    who.textContent = "";
    who.classList.add("hidden");
  }

  if (me) {
    refreshPoints();
    refreshJobs();
  } else {
    document.getElementById("api-points").classList.add("hidden");
    document.getElementById("jobs-wrap").classList.add("hidden");
    closeJobsMenu();
  }
}

async function refreshPoints() {  const chip = document.getElementById("api-points");
  try {
    const s = await api.fflogsStatus();
    if (!s.configured) {
      chip.classList.add("hidden");
      return;
    }
    chip.classList.remove("hidden");
    const warn = Number.isFinite(Number(s.points_warn)) ? Number(s.points_warn) : 200;
    const danger = Number.isFinite(Number(s.points_danger)) ? Number(s.points_danger) : 50;
    chip.textContent = `API ${s.remaining}/${s.limit_per_hour}`;
    chip.className = "badge " + (s.remaining < danger ? "err" : s.remaining < warn ? "warn" : "ok");
    chip.title = `已用 ${s.spent} · 每小时 ${s.limit_per_hour} · ${Math.round((s.reset_in || 0) / 60)} 分钟后重置`
      + ` · 阈值 ${warn}/${danger}`;
  } catch {
    chip.classList.add("hidden");
  }
  setTimeout(() => { if (state.me) refreshPoints(); }, 60000);
}

/* ---------------- 顶栏任务胶囊：当前任务 N + 展开列表（beta4） ---------------- */

function closeJobsMenu() {
  const menu = document.getElementById("jobs-menu");
  const chip = document.getElementById("jobs-chip");
  if (menu) menu.classList.add("hidden");
  if (chip) chip.setAttribute("aria-expanded", "false");
}

async function projectNameMap() {
  if (state.projectNames) return state.projectNames;
  try {
    const projects = await api.projects();
    state.projectNames = new Map((projects || []).map((p) => [Number(p.id), p.name]));
  } catch {
    state.projectNames = new Map();
  }
  return state.projectNames;
}

function jobProjectName(job) {
  const direct = job.project_name
    || (job.meta && (job.meta.project_name || job.meta.project));
  if (direct) return String(direct);
  const names = state.projectNames;
  const hit = names && names.get(Number(job.project_id));
  return hit || (job.project_id != null ? `#${job.project_id}` : "—");
}

function jobMenuHTML(jobs) {
  if (!jobs.length) return `<div class="job-menu-empty muted sm">没有任务</div>`;
  return jobs.map((job) => {
    const kind = jobKindLabel(job);
    const status = job.status || "unknown";
    const statusLabel = jobStatusLabel(job);
    const tone = status === "running" || status === "queued"
      ? "warn" : status === "done" ? "ok" : status === "error" ? "err" : "";
    const done = Number(job.done) || 0;
    const total = Number(job.total) || 0;
    const pct = jobPercent(job);
    const detail = jobProgressText(job);
    const error = job.error
      ? `<div class="job-item-error sm">${esc(job.error)}</div>` : "";
    return `<div class="job-item" role="menuitem">
      <div class="job-item-top"><b>${esc(kind)}</b><span class="badge ${tone}">${esc(statusLabel)}</span></div>
      <div class="job-item-project muted sm">${esc(jobProjectName(job))}</div>
      <div class="job-item-meta">
        <span class="mono">${total ? `${done}/${total}` : done}</span>
        <span class="job-bar" aria-hidden="true"><i style="width:${pct}%"></i></span>
        ${detail ? `<span class="job-item-detail">${esc(detail)}</span>` : ""}
      </div>${error}
    </div>`;
  }).join("");
}

async function refreshJobs() {
  const wrap = document.getElementById("jobs-wrap");
  const chip = document.getElementById("jobs-chip");
  const menu = document.getElementById("jobs-menu");
  if (!state.me || !wrap || !chip) return;
  try {
    const all = await api.jobs();
    // beta4-B1：顶栏任务胶囊显示导入 + 名册拉取等后台任务（运行中或刚完成）。
    const jobs = (Array.isArray(all) ? all : []).filter(
      (job) => job && ACTIVE_JOB_KINDS.includes(job.kind) && isActiveJob(job));
    if (!jobs.length) {
      wrap.classList.add("hidden");
      if (menu) menu.classList.add("hidden");
      chip.setAttribute("aria-expanded", "false");
      setTimeout(() => { if (state.me) refreshJobs(); }, 15000);
      return;
    }
    await projectNameMap();
    if (!state.me) return;
    wrap.classList.remove("hidden");
    chip.textContent = `当前任务 ${jobs.length}`;
    chip.className = "badge jobs-chip" + (jobs.some((job) => job.status === "running") ? " warn" : "");
    chip.title = jobs.some((job) => job.status === "running")
      ? "有后台任务正在运行" : "最近的后台任务";
    if (menu) menu.innerHTML = jobMenuHTML(jobs);
    const running = jobs.some((job) => job.status === "running" || job.status === "queued");
    setTimeout(() => { if (state.me) refreshJobs(); }, running ? 2000 : 15000);
  } catch {
    wrap.classList.add("hidden");
    setTimeout(() => { if (state.me) refreshJobs(); }, 15000);
  }
}

/* 未登录的 /manage：只渲染登录卡片（没有项目列表 / 管理提示）。 */
function renderLoginGate() {
  app.innerHTML = `<div class="login-gate">
    <div class="card login-card">
      <h2>管理员登录</h2>
      <div class="field" style="margin-top:14px"><label>口令</label>
        <input id="gate-pw" type="password" autocomplete="current-password"></div>
      <div class="row" style="margin-top:14px"><button class="btn primary" id="gate-login">登录</button></div>
      <div id="gate-error" class="muted sm" style="margin-top:8px"></div>
    </div>
  </div>`;
  const input = document.getElementById("gate-pw");
  const submit = async () => {
    const button = document.getElementById("gate-login");
    const error = document.getElementById("gate-error");
    button.disabled = true;
    error.textContent = "";
    try {
      await api.login(input.value);
      state.me = true;
      syncTopbar();
      toast("已登录");
      await route();
    } catch (e) {
      error.textContent = e.message;
    } finally {
      button.disabled = false;
    }
  };
  document.getElementById("gate-login").onclick = submit;
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); submit(); }
  });
  input.focus();
}


function projectProgressPct(summary) {
  if (!summary) return "—";
  const value = summary.best_total_progress ?? summary.best_fight_pct
    ?? summary.furthest_total_progress;
  if (value == null || !Number.isFinite(Number(value))) return "—";
  return `${Math.round(Number(value))}%`;
}

/** 0.2.0 项目卡片：固定 8 坑位，分两行（TH / DPS），显示职业图标 + 短名；坑位 / 全名 / 角色名放浮动提示。 */
function cardJobsHTML(slots) {
  const list = Array.isArray(slots) ? slots : [];
  const byPosition = new Map(list.map((slot) => [slot && slot.position, slot]));
  const chip = (position) => {
    const slot = byPosition.get(position);
    if (!slot || slot.missing || !slot.job_abbr) {
      return `<span class="job-chip empty" data-tip="${esc(`${position} · 缺`)}">—</span>`;
    }
    const rawJob = slot.job || slot.job_label || "";
    const info = jobInfo(rawJob);
    const label = info.full;
    const shortSource = String(slot.job_short || slot.job_abbr || "");
    const short = /[\u4e00-\u9fff]/.test(shortSource) ? shortSource : info.abbr;
    const tip = `${position} · ${label} · ${nameWithServer(slot.name || "未知", slot.server)}`;
    // B2-B：一个坑位一个身份，只画该身份的职业图标；未知职业用中性单图标，
    // 不再使用后端的双色 / 三色多修图标。
    return `<span class="job-chip" data-tip="${esc(tip)}" data-position="${esc(position)}">
      ${jobIconHTML(rawJob, "job-ico")}
      <span class="job-abbr">${esc(short)}</span></span>`;
  };
  const thRow = [chip("MT"), chip("ST"), chip("H1"), chip("H2")].join("");
  const dpsRow = ["D1", "D2", "D3", "D4"].map(chip).join("");
  return `<div class="card-job-row card-job-th">${thRow}</div>
    <div class="card-job-row card-job-dps">${dpsRow}</div>`;
}

/** beta4 名册人数：后端若给出按 (名字, 区服) 去重后的计数则优先使用，否则回退旧 roster_count。 */
function rosterCountOf(project, summary) {
  const keys = [
    "roster_distinct_count", "distinct_roster_count", "roster_count_distinct",
    "roster_unique_count", "unique_roster_count", "roster_name_server_count",
    "name_server_count", "distinct_count",
  ];
  for (const source of [summary, project]) {
    if (!source) continue;
    for (const key of keys) {
      const value = source[key];
      if (value != null && Number.isFinite(Number(value))) return Number(value);
    }
  }
  const fallback = (summary && summary.roster_count) ?? (project && project.roster_count);
  return fallback != null && Number.isFinite(Number(fallback)) ? Number(fallback) : "—";
}

function projectCard(p, s) {
  const next = s && s.next_occurrence_at
    ? `下次上班 ${fmtDateTime(s.next_occurrence_at)} <span class="muted">(${fmtRel(s.next_occurrence_at)})</span>`
    : "还没有排班";
  // beta4：6 行信息卡（名称 / 副本·权限 / 下次上班 / 状态·最远 / 活跃跨度 / 首次过本）。
  const active = activeSpanText(p);
  const clear = clearSpanText(p);
  const rosterCount = rosterCountOf(p, s);
  const accessText = p.access_label || ACCESS[p.access_mode] || p.access_mode || "";
  return `<a class="card project-card" href="/p/${p.id}">
    <h2>${esc(p.name)}</h2>
    <div class="card-line">${esc(encounterDisplayName(p))}${accessText ? ` · ${esc(accessText)}` : ""}</div>
    <div class="card-line">${next}</div>
    <div class="card-line card-status">${esc(projectStatusLine(p))}</div>
    ${active ? `<div class="card-line card-active">活跃 ${esc(active)}</div>` : ""}
    ${clear ? `<div class="card-line card-clear">${esc(clear)}</div>` : ""}
    <div class="card-roster">
      <div class="card-roster-count"><b>${esc(rosterCount)}</b><span>名册</span></div>
      <div class="card-roster-divider" aria-hidden="true"></div>
      <div class="card-jobs">${cardJobsHTML(p.card_jobs)}</div>
    </div>
    <div class="stat-row">
      <div class="stat"><div class="v">${s ? s.fight_count : "—"}</div><div class="k">总尝试</div></div>
      <div class="stat"><div class="v">${p.kill_count ?? (s ? s.kill_count : "—")}</div><div class="k">过本</div></div>
      <div class="stat"><div class="v">${projectProgressPct(p)}</div><div class="k">最远总进度</div></div>
    </div>
  </a>`;
}

async function renderOverview() {
  app.innerHTML = `<div class="muted">加载中…</div>`;
  let projects = [];
  try {
    projects = await api.projects();
  } catch (e) {
    if (e.status === 401 || e.status === 403) {
      state.me = false;
      syncTopbar();
      renderLoginGate();
      return;
    }
    app.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    return;
  }
  const summaries = await Promise.all(projects.map((p) => api.summary(p.id).catch(() => null)));
  const cards = projects.map((p, i) => projectCard(p, summaries[i])).join("");
  app.innerHTML = `
    <div class="page-head">
      <div><div class="t">固定队记录</div>
        <div class="d">共 ${projects.length} 个项目</div></div>
      <div class="head-actions"><button class="btn primary" id="new-project">＋ 新建项目</button></div>
    </div>
    ${projects.length ? `<div class="cards">${cards}</div>` : `<div class="empty">还没有项目，点右上角新建一个</div>`}
    <p class="muted sm" style="margin-top:18px">数据存在服务端；项目访问权限在各自项目的设置里管理。</p>`;

  const btn = document.getElementById("new-project");
  if (btn) btn.onclick = newProjectDialog;
}

/** 网页服务器的游客首页：只列出 public 项目，不提供任何管理入口。 */
async function renderGuestOverview() {
  app.innerHTML = `<div class="muted">加载中…</div>`;
  let projects = [];
  try {
    projects = await api.publicProjects();
  } catch (e) {
    app.innerHTML = `<div class="empty">${esc(e.message)}</div>`;
    return;
  }
  const summaries = await Promise.all(projects.map((p) => api.summary(p.id).catch(() => null)));
  const cards = projects.map((p, i) => projectCard(p, summaries[i])).join("");
  app.innerHTML = `
    <div class="page-head">
      <div><div class="t">固定队记录</div>
        <div class="d">共 ${projects.length} 个公开项目 · 游客模式</div></div>
    </div>
    ${projects.length ? `<div class="cards">${cards}</div>` : `<div class="empty">暂无可访问的公开项目</div>`}
    <p class="muted sm" style="margin-top:18px">游客模式仅能查看公开项目；管理功能请在桌面客户端中使用。</p>`;
}

/** beta4-A：新建项目 Day1 用文本框，显式提示 yyyy/mm/dd，接受 / 或 - 分隔。 */
function normalizeDayInput(value) {
  const text = String(value || "").trim();
  if (!text) return "";
  const match = /^(\d{4})[/-](\d{1,2})[/-](\d{1,2})$/.exec(text);
  if (!match) return null;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const date = new Date(year, month - 1, day);
  if (date.getFullYear() !== year || date.getMonth() !== month - 1 || date.getDate() !== day) {
    return null;
  }
  const pad = (n) => String(n).padStart(2, "0");
  return `${year}-${pad(month)}-${pad(day)}`;
}

function newProjectDialog() {
  const weekdayNames = ["一", "二", "三", "四", "五", "六", "日"];
  modal({
    title: "新建项目",
    body: `
      <div class="field"><label>项目名称</label><input id="np-name" placeholder="例如：零式 M1S–M4S"></div>
      <div class="field"><label>类型</label><select id="np-type">
        <option value="savage">零式</option><option value="ultimate">绝境</option>
        <option value="criterion">异闻</option><option value="other">其他</option></select></div>
      <div class="field"><label>Day 1（可选，项目起始日）</label>
        <input id="np-day-one" type="text" inputmode="numeric" maxlength="10"
          placeholder="yyyy/mm/dd" autocomplete="off">
        <span class="muted sm">格式 yyyy/mm/dd（也接受 yyyy-mm-dd）；不填也能用：日历会拿最早一场战斗的日期当 Day 1。</span></div>
      <div class="settings-sub new-project-schedule">
        <h3 class="settings-subhead">默认上班方案</h3>
        <p class="muted sm">可选：勾选星期后，按同一组起止时间生成「默认上班方案」排班版本。不勾选也能创建项目；
          创建后可在「排班」页随时添加或修改。</p>
        <div class="version-days">
          <div class="day-segs" role="group" aria-label="默认上班星期">
            ${weekdayNames.map((name, index) => `<label class="day-seg" data-tip="周${name}">
              <input type="checkbox" data-np-day="${index + 1}"><span>${name}</span></label>`).join("")}
          </div>
          <div class="rule-time">
            <input id="np-start" type="time" value="20:00" aria-label="默认上班开始时间">
            <span class="time-sep">–</span>
            <input id="np-end" type="time" value="22:00" aria-label="默认上班结束时间">
          </div>
        </div>
      </div>`,
    actions: [
      { label: "取消", onClick: (_, close) => close() },
      {
        label: "创建", primary: true,
        onClick: async (mask, close) => {
          const name = mask.querySelector("#np-name").value.trim();
          if (!name) return toast("请填项目名", true);
          const body = { name, content_type: mask.querySelector("#np-type").value };
          const rawDayOne = mask.querySelector("#np-day-one").value.trim();
          if (rawDayOne) {
            const dayOne = normalizeDayInput(rawDayOne);
            if (!dayOne) return toast("Day 1 格式应为 yyyy/mm/dd", true);
            body.day_one = dayOne;
          }
          const weekdays = [...mask.querySelectorAll("[data-np-day]:checked")]
            .map((input) => Number(input.dataset.npDay))
            .filter((day) => Number.isInteger(day) && day >= 1 && day <= 7);
          if (weekdays.length) {
            const startMinute = hmToMm(mask.querySelector("#np-start").value || "20:00");
            const endMinute = hmToMm(mask.querySelector("#np-end").value || "22:00");
            if (!Number.isFinite(startMinute) || !Number.isFinite(endMinute)) {
              return toast("默认上班时间格式不正确", true);
            }
            if (startMinute === endMinute) return toast("默认上班开始和结束不能相同", true);
            body.default_schedule = {
              weekdays,
              start_minute: startMinute,
              end_minute: endMinute,
            };
          }
          try {
            const p = await api.createProject(body);
            close();
            history.pushState({}, "", `#/p/${p.id}`);
            await route();
          } catch (e) { toast(e.message, true); }
        },
      },
    ],
  });
}

/* ---------------- 顶部系统设置（全局设置都收在这里） ---------------- */

/* beta4-B1 收尾：上传者预览并发请求数（后端 preview_concurrency；旧后端缺失时回退 3）。 */
const PREVIEW_CONCURRENCY_MIN = 1;
const PREVIEW_CONCURRENCY_MAX = 6;
const PREVIEW_CONCURRENCY_DEFAULT = 3;

function previewConcurrencyInfo(settings) {
  const raw = settings && settings.preview_concurrency;
  const nested = raw && typeof raw === "object" ? raw : null;
  const parsed = Number(nested ? nested.value : raw);
  const value = Number.isFinite(parsed)
    ? Math.min(PREVIEW_CONCURRENCY_MAX, Math.max(PREVIEW_CONCURRENCY_MIN, Math.round(parsed)))
    : PREVIEW_CONCURRENCY_DEFAULT;
  const label = (settings && settings.preview_concurrency_label)
    || (nested && nested.label) || "并发请求";
  const hint = (settings && settings.preview_concurrency_hint)
    || (nested && nested.hint)
    || "同时查询上传者报告的最大请求数（1–6），默认 3；并发越高越快，也越容易触发 FFLogs 限流。";
  return { value, label: String(label), hint: String(hint) };
}

function desktopSettingsHTML() {
  if (!window.ffxivDesktop) return "";
  return `<div class="section card" id="desktop-settings">
    <h2>桌面端 · 网页服务器</h2>
    <p class="muted sm">Electron 窗口内自动使用管理员模式；网页访问者只能以游客模式查看公开项目。</p>
    <label class="row sm" style="margin-top:10px;gap:6px;cursor:pointer">
      <input type="checkbox" id="desktop-web-enabled"> 开启网页服务器（允许局域网访问）
    </label>
    <div class="muted sm" id="desktop-web-state"></div>
    <p class="muted sm">默认关闭；开启后会监听局域网并请求 UAC 添加防火墙规则。关闭时仅 Electron 内部可访问。</p>
    <div class="row" style="margin-top:10px;align-items:flex-end">
      <div class="field"><label>网页端口</label>
        <input id="desktop-port" type="number" min="1024" max="65535" step="1" style="width:120px">
      </div>
      <button class="btn primary sm" id="desktop-save">保存并应用</button>
    </div>
    <div class="field" style="margin-top:10px">
      <label>自定义域名（可选）</label>
      <input id="desktop-domain" placeholder="https://ffxiv.example.com 或 http://example.com:18095">
      <span class="muted sm">留空 = 使用局域网 IP；域名需要自行解析 / 反向代理到本机网页端口。</span>
    </div>
    <label class="row sm" style="margin-top:12px;gap:6px;cursor:pointer">
      <input type="checkbox" id="desktop-autostart"> 开机自启（Windows 登录后自动打开桌面端）
    </label>
    <div class="muted sm" id="desktop-autostart-state"></div>
    <div class="row" style="margin-top:12px">
      <button class="btn sm" id="desktop-firewall">申请防火墙放行</button>
      <button class="btn sm" id="desktop-open-web">打开网页地址</button>
    </div>
    <div class="muted sm" id="desktop-web-urls" style="margin-top:8px"></div>
    <div class="muted sm" id="desktop-data-dir" style="margin-top:4px"></div>
    <div class="row" style="margin-top:8px">
      <button class="btn sm" id="desktop-open-data">打开数据目录</button>
    </div>
    <p class="muted sm" style="margin-top:6px">升级：用新版 exe 覆盖旧 exe 即可，data 目录和数据库会保留；启动检测到版本变化时会自动备份到 data/backup。也可以在本页「数据备份」里导出 / 恢复。</p>
  </div>`;
}

function settingsDialog() {
  const m = modal({
    title: "系统设置",
    body: `
      ${desktopSettingsHTML()}
      <div class="section card">
        <h2>FFLogs API</h2>
        <div class="field" style="margin-top:10px"><label>Client ID</label>
          <input id="set-cid" placeholder="CLIENT_ID"></div>
        <div class="field"><label>Client Secret</label>
          <div class="row secret-row">
            <span id="set-secret-state" class="badge">读取中…</span>
            <button type="button" class="btn sm" id="set-secret-btn">设置 Client Secret</button>
          </div>
          <span class="muted sm">仅保存在服务端；网页不会回显已配置的 Secret。</span></div>
        <div class="field"><label>服务器</label>
          <select id="set-host"><option value="cn">国服 cn</option><option value="global">国际服 global</option></select></div>
        <p class="muted sm" id="set-source">读取中…</p>
        <div class="row" style="margin-top:10px"><button class="btn primary sm" id="save-api">保存 API</button></div>
      </div>

      <div class="section card" id="concurrency-settings">
        <h2>并发请求</h2>
        <div class="field" style="margin-top:10px">
          <label id="preview-concurrency-label">并发请求</label>
          <input id="preview-concurrency" type="number" min="1" max="6" step="1" value="3" style="width:104px">
          <span class="muted sm" id="preview-concurrency-hint">同时查询上传者报告的最大请求数（1–6），默认 3；并发越高越快，也越容易触发 FFLogs 限流。</span>
        </div>
        <div class="row" style="margin-top:12px">
          <button class="btn primary sm" id="save-concurrency">保存</button>
        </div>
      </div>

      <div class="section card" id="render-browser-settings">
        <h2>渲染组件（聊天出图）</h2>
        <p class="muted sm">排班 / 进度 / DPS / 近况等命令的图片由本机 Chromium 渲染；
          未安装时相关命令自动降级为纯文字。下载约 150MB，装到插件数据目录，升级插件不丢失。</p>
        <div class="row secret-row" style="margin-top:10px">
          <span id="rb-state" class="badge">检测中…</span>
          <span id="rb-progress" class="muted sm"></span>
        </div>
        <div class="row" style="margin-top:10px;align-items:center;gap:12px">
          <label class="row sm" style="margin-bottom:0;gap:6px;cursor:pointer">
            <input type="checkbox" id="rb-mirror" checked> 使用国内镜像下载
          </label>
          <button type="button" class="btn sm" id="rb-install">下载并安装 Chromium</button>
          <button type="button" class="btn sm" id="rb-probe">检测启动</button>
        </div>
        <div class="muted sm" id="rb-path" style="margin-top:8px"></div>
        <div class="sm" id="rb-error" style="margin-top:6px;display:none;color:#d05555"></div>
      </div>

      <div class="section card">
        <h2>配额与日志</h2>
        <div class="row" style="margin-top:10px;align-items:flex-end">
          <div class="field"><label>黄色阈值（剩余点数）</label>
            <input id="points-warn" type="number" min="0" step="10" value="200" style="width:130px"></div>
          <div class="field"><label>红色阈值（剩余点数）</label>
            <input id="points-danger" type="number" min="0" step="10" value="50" style="width:130px"></div>
        </div>
        <div class="row" style="margin-top:12px;align-items:flex-end">
          <div class="field"><label>日志级别</label>
            <select id="log-level-setting" style="width:120px">
              <option value="DEBUG">DEBUG</option><option value="INFO">INFO</option>
              <option value="WARNING">WARNING</option><option value="ERROR">ERROR</option>
            </select></div>
          <div class="field"><label>单文件上限（MB）</label>
            <input id="log-max-mb" type="number" min="1" max="100" value="5" style="width:104px"></div>
          <div class="field"><label>保留份数</label>
            <input id="log-backup-count" type="number" min="1" max="20" value="3" style="width:104px"></div>
          <label class="row sm" style="margin-bottom:8px;gap:6px;cursor:pointer">
            <input type="checkbox" id="log-access"> 记录访问日志
          </label>
        </div>
        <div class="row" style="margin-top:12px">
          <button class="btn primary sm" id="save-quota">保存</button>
          <button class="btn sm" id="open-logs">查看运行日志</button>
        </div>
      </div>

      <div class="section card">
        <h2>数据备份</h2>
        <p class="muted sm">全量备份包含全部项目与系统设置（不含管理员口令）；分项目备份在对应项目设置页下载。恢复时上传备份文件即可。</p>
        <div class="row" style="margin-top:10px">
          <button class="btn primary sm" id="backup-full">下载全量备份</button>
          <label class="btn sm" style="cursor:pointer">从备份恢复
            <input type="file" id="backup-file" accept=".json,application/json" class="hidden">
          </label>
        </div>
        <div class="muted sm" style="margin-top:10px" id="backup-result"></div>
      </div>`,
    actions: [{ label: "关闭", onClick: (_, close) => close() }],
  });
  m.mask.classList.add("wide", "settings-modal");

  const mask = m.mask;
  const q = (sel) => mask.querySelector(sel);

  /* 渲染组件卡片：状态展示 + 一键下载（后台安装，轮询进度）。 */
  let rbPollTimer = null;
  const stopRbPoll = () => {
    if (rbPollTimer) { clearInterval(rbPollTimer); rbPollTimer = null; }
  };
  const refreshRenderBrowser = async () => {
    const stateEl = q("#rb-state");
    if (!stateEl) return;
    const progressEl = q("#rb-progress");
    const pathEl = q("#rb-path");
    const errorEl = q("#rb-error");
    const installBtn = q("#rb-install");
    const probeBtn = q("#rb-probe");
    let s;
    try {
      s = await api.renderBrowserStatus();
    } catch {
      stateEl.textContent = "状态读取失败";
      stateEl.className = "badge warn";
      return;
    }
    const installing = !!s.installing;
    const probing = !!s.probe_running;
    if (!s.playwright_importable) {
      stateEl.textContent = "缺少 Playwright 包";
      stateEl.className = "badge warn";
    } else if (installing) {
      stateEl.textContent = "安装中";
      stateEl.className = "badge warn";
    } else if (probing) {
      stateEl.textContent = "启动自检中…";
      stateEl.className = "badge warn";
    } else if (!s.installed) {
      stateEl.textContent = "未安装";
      stateEl.className = "badge warn";
    } else if (s.error) {
      stateEl.textContent = "已安装但无法启动";
      stateEl.className = "badge err";
    } else {
      stateEl.textContent = "已就绪";
      stateEl.className = "badge ok";
    }
    if (progressEl) {
      progressEl.textContent = installing
        ? `${s.percent != null ? ` ${s.percent}%` : ""}${s.line ? ` · ${s.line}` : ""}` : "";
    }
    if (pathEl) pathEl.textContent = (s.installed && s.path) ? `Chromium：${s.path}` : "";
    if (errorEl) {
      errorEl.textContent = s.error || "";
      errorEl.style.display = s.error ? "" : "none";
    }
    if (installBtn) {
      installBtn.disabled = installing || probing || (!!s.installed && !s.error);
      installBtn.textContent = installing ? "安装中…"
        : ((s.installed && !s.error) ? "已安装" : "下载并安装 Chromium");
    }
    if (probeBtn) {
      probeBtn.disabled = installing || probing;
      probeBtn.textContent = probing ? "检测中…" : "检测启动";
    }
    return installing || probing;
  };
  if (q("#rb-install")) {
    refreshRenderBrowser();
    rbPollTimer = setInterval(async () => {
      if (!mask.isConnected) { stopRbPoll(); return; }
      await refreshRenderBrowser();
    }, 1500);
    const probeBtn = q("#rb-probe");
    if (probeBtn) {
      probeBtn.onclick = async () => {
        probeBtn.disabled = true;
        try {
          await api.probeRenderBrowser();
        } catch (e) {
          toast(e.message, true);
        }
        await refreshRenderBrowser();
      };
    }
    q("#rb-install").onclick = async () => {
      const btn = q("#rb-install");
      btn.disabled = true;
      try {
        await api.installRenderBrowser(q("#rb-mirror") ? q("#rb-mirror").checked : true);
      } catch (e) {
        toast(e.message, true);
      }
      await refreshRenderBrowser();
    };
  }

  /* beta4：Client Secret 只显示「已配置 / 未配置」，通过内置弹窗设置，永不回显。 */
  const updateSecretState = (configured) => {
    const node = q("#set-secret-state");
    if (!node) return;
    node.textContent = configured ? "已配置" : "未配置";
    node.className = "badge " + (configured ? "ok" : "warn");
  };

  function clientSecretDialog() {
    const dialog = modal({
      title: "设置 FFLogs Client Secret",
      body: `<div class="field"><label>Client Secret</label>
          <input id="secret-input" type="password" autocomplete="new-password"
            placeholder="粘贴新的 Client Secret"></div>
        <p class="muted sm">保存后服务端只返回「已配置」，网页不会再显示 Secret 内容。</p>`,
      actions: [
        { label: "取消", onClick: (_, close) => close() },
        {
          label: "保存", primary: true,
          onClick: async (dialogMask, close) => {
            const value = dialogMask.querySelector("#secret-input").value.trim();
            if (!value) return toast("请输入 Client Secret", true);
            const button = dialogMask.querySelector(".modal-actions .btn.primary");
            if (button) button.disabled = true;
            try {
              await api.saveAdminSettings({ fflogs_client_secret: value });
              close();
              updateSecretState(true);
              toast("Client Secret 已保存");
            } catch (e) {
              if (button) button.disabled = false;
              toast(e.message, true);
            }
          },
        },
      ],
    });
    dialog.bodyEl.querySelector("#secret-input").focus();
  }

  /* FFLogs API */
  api.adminSettings().then((s) => {
    q("#set-cid").value = s.fflogs_client_id || "";
    q("#set-host").value = s.fflogs_host || "cn";
    q("#set-source").textContent =
      `来源：${s.source === "db" ? "网页配置" : "环境变量"}`;
    updateSecretState(!!s.secret_set);
    q("#points-warn").value = s.points_warn ?? 200;
    q("#points-danger").value = s.points_danger ?? 50;
    q("#log-level-setting").value = String(s.log_level || "INFO").toUpperCase();
    q("#log-max-mb").value = s.log_max_mb ?? 5;
    q("#log-backup-count").value = s.log_backup_count ?? 3;
    q("#log-access").checked = s.log_access === true;
    const concurrency = previewConcurrencyInfo(s);
    q("#preview-concurrency").value = concurrency.value;
    q("#preview-concurrency-label").textContent = concurrency.label;
    q("#preview-concurrency-hint").textContent = concurrency.hint;
  }).catch((e) => toast(e.message, true));

  q("#set-secret-btn").onclick = () => clientSecretDialog();

  q("#save-api").onclick = async () => {
    const body = {
      fflogs_client_id: q("#set-cid").value.trim(),
      fflogs_host: q("#set-host").value,
    };
    try {
      await api.saveAdminSettings(body);
      toast("FFLogs 设置已保存");
    } catch (e) { toast(e.message, true); }
  };

  q("#save-quota").onclick = async () => {
    const num = (sel, fallback) => {
      const raw = q(sel).value.trim();
      if (raw === "") return fallback;
      const v = Number(raw);
      return Number.isFinite(v) && v >= 0 ? Math.round(v) : fallback;
    };
    const body = {
      points_warn: num("#points-warn", 200),
      points_danger: num("#points-danger", 50),
      log_level: q("#log-level-setting").value,
      log_max_mb: num("#log-max-mb", 5),
      log_backup_count: num("#log-backup-count", 3),
      log_access: q("#log-access").checked,
    };
    const button = q("#save-quota");
    button.disabled = true;
    try {
      await api.saveAdminSettings(body);
      toast("配额与日志设置已保存");
    } catch (e) {
      toast(e.message, true);
    } finally {
      button.disabled = false;
    }
  };

  q("#save-concurrency").onclick = async () => {
    const raw = Number(q("#preview-concurrency").value);
    const value = Number.isFinite(raw)
      ? Math.min(PREVIEW_CONCURRENCY_MAX, Math.max(PREVIEW_CONCURRENCY_MIN, Math.round(raw)))
      : PREVIEW_CONCURRENCY_DEFAULT;
    q("#preview-concurrency").value = value;
    const button = q("#save-concurrency");
    button.disabled = true;
    try {
      const saved = await api.saveAdminSettings({ preview_concurrency: value });
      const info = previewConcurrencyInfo(
        saved && saved.preview_concurrency != null ? saved : { preview_concurrency: value },
      );
      q("#preview-concurrency").value = info.value;
      q("#preview-concurrency-label").textContent = info.label;
      q("#preview-concurrency-hint").textContent = info.hint;
      toast("并发请求设置已保存");
    } catch (e) {
      toast(e.message, true);
    } finally {
      button.disabled = false;
    }
  };

  q("#open-logs").onclick = () => logViewerDialog();

  /* 数据备份 / 恢复 */
  q("#backup-full").onclick = async () => {
    try {
      const data = await api.backupFull();
      downloadJson(`ffxivsp-backup-full-${new Date().toISOString().slice(0, 10)}.json`, data);
    } catch (e) { toast(e.message || "备份导出失败", true); }
  };
  q("#backup-file").onchange = async (e) => {
    const file = e.target.files && e.target.files[0];
    if (!file) return;
    const note = q("#backup-result");
    try {
      const data = JSON.parse(await file.text());
      const ok = await confirmDialog({
        title: "从备份恢复",
        message: data.kind === "full"
          ? "将用备份文件覆盖当前全部数据（管理员口令保持不变）。确定继续？"
          : "将把备份项目作为新项目导入。确定继续？",
        confirmLabel: "恢复",
        danger: true,
      });
      if (!ok) return;
      const result = await api.restoreBackup(data);
      note.textContent = result.kind === "full"
        ? `已恢复全量备份（${result.projects} 个项目）`
        : `已导入项目（新项目 #${result.project_id}）`;
      toast("备份已恢复");
      renderOverview();
    } catch (err) {
      toast(err.message, true);
    }
    e.target.value = "";
  };

  /* Electron 桌面端：网页服务器端口 / 开机自启 / 防火墙放行。 */
  const desktop = window.ffxivDesktop;
  if (desktop) {
    const dq = (sel) => mask.querySelector(sel);
    const setBusy = (busy) => {
      const btn = dq("#desktop-save");
      if (btn) btn.disabled = busy;
    };
    const paintState = (st) => {
      if (!st) return;
      dq("#desktop-port").value = st.port || "";
      dq("#desktop-domain").value = st.customDomain || "";
      dq("#desktop-web-enabled").checked = !!st.webServerEnabled;
      dq("#desktop-web-state").textContent = st.webServerEnabled
        ? "当前：已开启，同网络可访问游客页面"
        : "当前：仅本机（Electron 内部）";
      dq("#desktop-firewall").disabled = !st.webServerEnabled;
      dq("#desktop-autostart").checked = !!st.autoStart;
      dq("#desktop-autostart").disabled = !st.autoStartSupported;
      dq("#desktop-autostart-state").textContent = st.autoStartSupported
        ? (st.autoStart ? `已加入开机启动：${st.autoStartPath || ""}` : "当前未开机自启")
        : "开发模式不支持开机自启（打包后可用）";
      const urls = Array.isArray(st.webUrls) ? st.webUrls : [];
      dq("#desktop-web-urls").innerHTML = urls.length
        ? `网页地址：${urls.map((u) =>
          `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer">${esc(u)}</a>`).join(" · ")}`
        : "网页地址：未获取到局域网地址";
      dq("#desktop-data-dir").textContent = st.dataDir ? `数据目录：${st.dataDir}` : "";
    };
    desktop.getState().then(paintState).catch((e) => toast(e.message, true));

    dq("#desktop-save").onclick = async () => {
      const port = Number(dq("#desktop-port").value);
      if (!Number.isInteger(port) || port < 1024 || port > 65535) {
        return toast("端口需要是 1024–65535 的整数", true);
      }
      setBusy(true);
      try {
        const saved = await desktop.saveSettings({
          port,
          autoStart: dq("#desktop-autostart").checked,
          customDomain: dq("#desktop-domain").value.trim(),
          webServerEnabled: dq("#desktop-web-enabled").checked,
          ensureFirewall: true,
        });
        if (saved && saved.error) {
          toast(saved.error, true);
          setBusy(false);
          return;
        }
        paintState(saved);
        const message = saved && saved.reload
          ? `已保存，正在用端口 ${saved.port} 重启网页服务…`
          : "桌面设置已保存";
        toast(saved && saved.warning ? `${message}；${saved.warning}` : message,
          !!(saved && saved.warning));
        if (!(saved && saved.reload)) setBusy(false);
      } catch (e) {
        toast(e.message, true);
        setBusy(false);
      }
    };

    dq("#desktop-firewall").onclick = async () => {
      const btn = dq("#desktop-firewall");
      btn.disabled = true;
      try {
        const result = await desktop.ensureFirewall();
        const ok = !!(result && result.ok);
        toast(ok ? "防火墙已放行" : ((result && result.error) || "放行失败"), !ok);
      } catch (e) {
        toast(e.message, true);
      } finally {
        btn.disabled = false;
      }
    };

    dq("#desktop-open-web").onclick = () => desktop.openWeb();
    dq("#desktop-open-data").onclick = async () => {
      try {
        const result = await desktop.openDataDir();
        if (!result || !result.ok) toast((result && result.error) || "打开数据目录失败", true);
      } catch (e) { toast(e.message, true); }
    };
  }
}

/* ---------------- 路由分发 ---------------- */

async function route() {
  const r = currentRoute();
  state.view = r.view;
  syncTopbar();
  document.body.dataset.view = r.view;
  // 项目页由 renderProject 把标题改成项目名；管理 / 其它页恢复产品名。
  setPageTitle("");

  if (r.view === "manage") {
    if (!state.me) {
      if (state.guestOnly) {
        await renderGuestOverview();
        return;
      }
      renderLoginGate();
      return;
    }
    await renderOverview();
    return;
  }
  if (r.view === "project") {
    await renderProject(app, r.id, r.tab, state.me);
    return;
  }
  app.innerHTML = `<div class="empty">页面不存在</div>`;
}

/* 站内链接统一走 hash 路由（#/manage、#/p/{id}），刷新/前进后退均不依赖服务端。 */
document.addEventListener("click", (ev) => {
  if (ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
  const anchor = ev.target.closest && ev.target.closest("a[href]");
  if (!anchor || anchor.target === "_blank" || anchor.hasAttribute("download")) return;
  const href = anchor.getAttribute("href") || "";
  if (!(href === "/manage" || /^\/p\/\d+(\?.*)?$/.test(href))) return;
  ev.preventDefault();
  if (href === currentHash()) {
    route();
    return;
  }
  history.pushState({}, "", `#${href}`);
  route();
});

const brand = document.getElementById("brand");
if (brand) {
  brand.onclick = () => {
    if (!state.me) return;
    if (currentHash() === "/manage") return;
    history.pushState({}, "", "#/manage");
    route();
  };
}

const jobsBtn = document.getElementById("jobs-chip");
if (jobsBtn) {
  jobsBtn.onclick = (ev) => {
    ev.stopPropagation();
    const menu = document.getElementById("jobs-menu");
    if (!menu) return;
    const open = menu.classList.contains("hidden");
    menu.classList.toggle("hidden", !open);
    jobsBtn.setAttribute("aria-expanded", open ? "true" : "false");
  };
}
document.addEventListener("click", (ev) => {
  const wrap = document.getElementById("jobs-wrap");
  if (wrap && !wrap.contains(ev.target)) closeJobsMenu();
});
document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape") closeJobsMenu();
});
// beta4-B1：名册拉取 / 批量导入启动后立即刷新顶栏任务胶囊，不必等下一轮轮询。
window.addEventListener("ffxivsp:jobs-changed", () => {
  if (state.me) refreshJobs();
});
document.getElementById("settings-btn").onclick = settingsDialog;
window.addEventListener("hashchange", route);

(async () => {
  installTips();
  await loadVersion();
  try {
    const me = await api.me();
    state.me = !!me.authenticated;
  } catch { state.me = false; }
  syncTopbar();
  await route();
})();
