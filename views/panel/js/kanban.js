/**
 * 0.6.0 项目看板：一屏汇总
 *
 * 第一行：项目备注 · 自定义超链接 · 最近 5 次上班
 * 第二行：最近两周进度散点 + 中位/趋势线 · 当前主要 8 人
 *
 * 数据全部复用现有接口：项目详情（card_jobs / note）、/sessions（分页 5 条）、
 * /fights?recent_days=14（以最后一场战斗为基准的最近两周）、/links（自定义链接）。
 * 不做额外聚合表，看板只负责“把已有事实放在一屏”，写入只发生在备注和链接两处。
 */

import { api } from "./api.js";
import {
  esc, fmtDate, fmtDateFull, fmtTime, fmtDur, modal, toast, kindBadge, coverBadge,
  nameWithServer,
} from "./ui.js";
import { jobIconHTML } from "./roster.js";
import { progressScatterHTML, heatmapHTML } from "./charts.js";

const RECENT_SESSION_COUNT = 5;
const CHART_DAYS = 14;
const DAY_MS = 24 * 60 * 60 * 1000;
const FIGHT_FETCH_PAGE = 500;
const FIGHT_FETCH_PAGES = 4;
const LINK_LABEL_MAX = 60;
const LINK_URL_MAX = 500;
const MAX_LINKS = 30;

/** 浏览器本地日 00:00 的时间戳；与进度页 / 散点图的日期分桶同口径。 */
function localDayStart(ms) {
  const date = new Date(ms);
  return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
}

/** 只允许 http(s) 链接进入 href，避免历史脏数据 / 手填 javascript: 被点开。 */
function safeHttpURL(raw) {
  const text = String(raw || "").trim();
  if (!/^https?:\/\//i.test(text)) return "";
  try {
    const parsed = new URL(text);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? parsed.href : "";
  } catch {
    return "";
  }
}

function hostOf(raw) {
  const safe = safeHttpURL(raw);
  if (!safe) return "";
  try {
    return new URL(safe).host;
  } catch {
    return "";
  }
}

function clampText(value, max) {
  return String(value == null ? "" : value).trim().slice(0, max);
}

/* 同一容器（#tab-content）会反复渲染看板：每次渲染自增 token，异步回调只写自己的那次。 */
let kanbanRenderSeq = 0;

const PENCIL_SVG = `<svg class="btn-ico" viewBox="0 0 16 16" width="14" height="14"
  aria-hidden="true" focusable="false"><path
  d="M11.3 2.1a1.6 1.6 0 0 1 2.3 0l.3.3a1.6 1.6 0 0 1 0 2.3l-8 8-3.2.9.9-3.2 8-8Z"
  fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"/></svg>`;

function pencilButton(id, label) {
  return `<button type="button" class="btn sm ghost icon-only kanban-edit-btn" id="${id}"
    aria-label="${esc(label)}" aria-pressed="false"
    data-tip="${esc(label)}">${PENCIL_SVG}</button>`;
}

/** 拉最近两周战斗：后端以「最后一场战斗」为基准过滤（暂停中的项目也能看到最后一段活动），
 *  客户端再兜底过滤掉少量越界数据，并按开始时间升序返回。 */
async function fetchRecentFights(projectId) {
  const rows = [];
  let offset = 0;
  for (let page = 0; page < FIGHT_FETCH_PAGES; page += 1) {
    const data = await api.fights(projectId, null, {
      limit: FIGHT_FETCH_PAGE, offset, recentDays: CHART_DAYS,
    });
    const list = Array.isArray(data) ? data : ((data && data.items) || []);
    rows.push(...list);
    if (list.length < FIGHT_FETCH_PAGE) break;
    offset += list.length;
  }
  const seen = new Set();
  const valid = rows.filter((fight) => fight && Number.isFinite(Number(fight.start_at)))
    .filter((fight) => {
      const key = String(fight.id ?? `${fight.start_at}:${fight.fight_id}`);
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
  // 双保险：即使后端忽略 recent_days（旧版本），也按“最后一场战斗往前 14 天”裁剪。
  const latest = valid.reduce((max, fight) => Math.max(max, Number(fight.start_at)), 0);
  const cutoff = latest ? localDayStart(latest) - (CHART_DAYS - 1) * DAY_MS : 0;
  return valid
    .filter((fight) => Number(fight.start_at) >= cutoff)
    .sort((a, b) => Number(a.start_at) - Number(b.start_at));
}

function shellHTML(project, canEdit, token) {
  return `<div class="kanban-grid" data-kanban-root="${esc(token)}">
    <div class="kanban-row kanban-row-1">
      <div class="kanban-col kanban-col-stack">
        <section class="kanban-panel kanban-note-panel" aria-labelledby="kanban-note-title">
          <div class="kanban-panel-head">
            <h2 id="kanban-note-title">项目备注</h2>
          </div>
          <div id="kanban-note-body" class="kanban-panel-body"><div class="muted sm">加载中…</div></div>
        </section>

        <section class="kanban-panel kanban-links-panel" aria-labelledby="kanban-links-title">
          <div class="kanban-panel-head">
            <h2 id="kanban-links-title">自定义超链接</h2>
            ${canEdit ? pencilButton("kanban-links-edit", "编辑自定义超链接") : ""}
          </div>
          <div id="kanban-links-body" class="kanban-panel-body"><div class="muted sm">加载中…</div></div>
        </section>
      </div>

      <section class="kanban-panel kanban-roster-panel" aria-labelledby="kanban-roster-title">
        <div class="kanban-panel-head">
          <h2 id="kanban-roster-title">主要 8 人</h2>
          <a class="kanban-more" href="/p/${project.id}?tab=roster">名册 →</a>
        </div>
        <div id="kanban-roster-body" class="kanban-panel-body"><div class="muted sm">加载中…</div></div>
      </section>

      <section class="kanban-panel" aria-labelledby="kanban-sessions-title">
        <div class="kanban-panel-head">
          <h2 id="kanban-sessions-title">最近 ${RECENT_SESSION_COUNT} 次上班</h2>
          <a class="kanban-more" href="/p/${project.id}?tab=schedule">全部排班 →</a>
        </div>
        <div id="kanban-sessions-body" class="kanban-panel-body"><div class="muted sm">加载中…</div></div>
      </section>
    </div>

    <div class="kanban-row kanban-row-2">
      <section class="kanban-panel" aria-labelledby="kanban-chart-title">
        <div class="kanban-panel-head">
          <div>
            <h2 id="kanban-chart-title">最近 14 天进度</h2>
            <div class="kanban-panel-sub" id="kanban-chart-meta">加载中…</div>
          </div>
          <a class="kanban-more" href="/p/${project.id}?tab=progress">完整进度 →</a>
        </div>
        <div id="kanban-chart-body" class="kanban-panel-body"><div class="muted sm">加载中…</div></div>
      </section>

      <section class="kanban-panel" aria-labelledby="kanban-heat-title">
        <div class="kanban-panel-head">
          <div>
            <h2 id="kanban-heat-title">最近 14 天热力图</h2>
            <div class="kanban-panel-sub" id="kanban-heat-meta">日期 × 阶段 · 到达把数</div>
          </div>
        </div>
        <div id="kanban-heat-body" class="kanban-panel-body"><div class="muted sm">加载中…</div></div>
      </section>
    </div>
  </div>`;
}

function sessionDuration(session) {
  const start = Number(session && session.start_at);
  const end = Number(session && session.end_at);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return "";
  return fmtDur(end - start);
}

function sessionsHTML(items) {
  if (!items.length) {
    return `<div class="kanban-empty">最近还没有上班记录。导入日志后会自动生成场次。</div>`;
  }
  return `<ol class="kanban-sessions">${items.map((session) => {
    const fights = Number(session.fight_count) || 0;
    const kills = Number(session.kill_count) || 0;
    const progress = session.best_total_progress != null
      && Number.isFinite(Number(session.best_total_progress))
      ? `${Math.round(Number(session.best_total_progress))}%` : "—";
    const furthest = session.furthest_phase != null ? `最远 P${session.furthest_phase}` : "";
    const people = Number(session.participant_count) || 0;
    return `<li class="kanban-session">
      <div class="kanban-session-main">
        <div class="kanban-session-top">
          <span class="kanban-session-date">${esc(fmtDate(session.start_at))}</span>
          ${kindBadge(session.kind)}
          ${coverBadge(session.cover, session.cover_label)}
        </div>
        <div class="kanban-session-line">
          <span class="mono">${esc(fmtTime(session.start_at))}–${esc(fmtTime(session.end_at))}</span>
          <span>${esc(sessionDuration(session))}</span>
          <span>${fights} 把 · ${kills} 击杀</span>
          <span>${esc(progress)}${furthest ? ` · ${esc(furthest)}` : ""}</span>
        </div>
      </div>
      <div class="kanban-session-side"><b>${people}</b><span>人</span></div>
    </li>`;
  }).join("")}</ol>`;
}

function rosterHTML(slots) {
  const rows = Array.isArray(slots) ? slots : [];
  if (!rows.length) {
    return `<div class="kanban-empty">名册还没有队员；先在「名册」页添加 8 个坑位。</div>`;
  }
  return `<div class="kanban-roster">${rows.map((slot) => {
    const position = clampText(slot && slot.position, 8) || "—";
    if (!slot || slot.missing) {
      return `<div class="kanban-member empty">
        <span class="kanban-member-ico empty" aria-hidden="true">—</span>
        <span class="kanban-member-name">空缺</span>
        <span class="kanban-member-job">—</span>
        <span class="kanban-pos">${esc(position)}</span>
      </div>`;
    }
    const jobLabel = slot.job_label || slot.job_abbr || "未知职业";
    const server = String(slot.server || "").trim();
    return `<div class="kanban-member">
      ${jobIconHTML(slot.job || slot.job_label, "job-ico kanban-member-ico")}
      <span class="kanban-member-name">${esc(slot.name || "—")}${
        server ? `<span class="kanban-server"> · ${esc(server)}</span>` : ""}</span>
      <span class="kanban-member-job">${esc(jobLabel)}</span>
      <span class="kanban-pos">${esc(position)}</span>
    </div>`;
  }).join("")}</div>`;
}

function linksHTML(links, canEdit, editing = false) {
  const rows = Array.isArray(links) ? links : [];
  if (!rows.length) {
    if (editing) return "";
    return `<div class="kanban-empty">没有自定义链接，点右上角铅笔进入编辑模式。</div>`;
  }
  return `<div class="kanban-links">${rows.map((link) => {
    const label = clampText(link && link.label, LINK_LABEL_MAX) || "未命名链接";
    const rawURL = String((link && link.url) || "");
    const href = safeHttpURL(rawURL);
    const host = hostOf(rawURL);
    const main = href
      ? `<a class="kanban-link-main" href="${esc(href)}" target="_blank"
          rel="noopener noreferrer" data-tip="${esc(rawURL)}">
          <span class="kanban-link-label">${esc(label)}</span>
          <span class="kanban-link-host">${esc(host)}</span>
        </a>`
      : `<span class="kanban-link-main invalid" data-tip="${esc(rawURL)}">
          <span class="kanban-link-label">${esc(label)}</span>
          <span class="kanban-link-host">地址无效</span>
        </span>`;
    const remove = editing
      ? `<button type="button" class="kanban-link-del" data-link-del="${esc(link.id)}"
          aria-label="删除 ${esc(label)}" data-tip="删除这条链接"
          data-link-label="${esc(label)}">×</button>`
      : "";
    return `<div class="kanban-link-row">${main}${remove}</div>`;
  }).join("")}</div>`;
}

function noteHTML(note, canEdit) {
  const text = String(note || "");
  if (text.trim()) return `<div class="kanban-note">${esc(text)}</div>`;
  return `<div class="kanban-empty">${canEdit
    ? "点击这里写一条项目备注（目标、分工、注意事项都行）。"
    : "还没有项目备注。"}</div>`;
}

function chartStats(fights) {
  let kills = 0;
  let best = null;
  for (const fight of fights) {
    if (fight.is_kill) kills += 1;
    let value = null;
    if (fight.is_kill) value = 100;
    else if (fight.total_progress != null && Number.isFinite(Number(fight.total_progress))) {
      value = Number(fight.total_progress);
    } else if (fight.fight_pct != null && Number.isFinite(Number(fight.fight_pct))) {
      value = 100 - Number(fight.fight_pct);
    }
    if (value != null && (best == null || value > best)) best = value;
  }
  return {
    fights: fights.length,
    kills,
    best: best == null ? "—" : `${Math.round(best)}%`,
  };
}

function attendanceHTML(payload) {
  const rows = (payload && Array.isArray(payload.characters)) ? payload.characters : [];
  if (!rows.length) return `<div class="kanban-empty">还没有可统计的考勤记录。</div>`;
  return `<div class="kanban-attendance">
    <div class="kanban-att-head"><span>角色</span><span>实到 / 应到</span><span>请假</span><span>缺席</span></div>
    ${rows.map((row) => {
    const name = nameWithServer(row.name, row.server);
    const leave = Number(row.leave) || 0;
    const absent = Number(row.absent) || 0;
    const leaveBtn = leave
      ? `<button type="button" class="kanban-att-count warn" data-att-dates="${esc((row.leave_dates || []).join(","))}"
          data-att-title="${esc(name)} · 请假">${leave}</button>`
      : `<span class="kanban-att-count">0</span>`;
    const absentBtn = absent
      ? `<button type="button" class="kanban-att-count err" data-att-dates="${esc((row.absent_dates || []).join(","))}"
          data-att-title="${esc(name)} · 缺席">${absent}</button>`
      : `<span class="kanban-att-count">0</span>`;
    return `<div class="kanban-att-row">
      <span class="kanban-att-name">${esc(name)}</span>
      <span class="kanban-att-ratio"><b>${Number(row.actual) || 0}</b> / ${Number(row.expected) || 0}</span>
      ${leaveBtn}${absentBtn}
    </div>`;
  }).join("")}</div>`;
}

let attendancePop = null;
function closeAttendancePop() {
  if (attendancePop) { attendancePop.remove(); attendancePop = null; }
  document.removeEventListener("click", closeAttendancePop, true);
}
function openAttendancePop(anchor, title, dates) {
  closeAttendancePop();
  const pop = document.createElement("div");
  pop.className = "popover kanban-att-pop";
  pop.innerHTML = `<b>${esc(title)}</b><div>${dates.map((d) => `<span>${esc(d)}</span>`).join("")}</div>`;
  document.body.appendChild(pop);
  attendancePop = pop;
  const rect = anchor.getBoundingClientRect();
  pop.style.left = `${Math.min(window.innerWidth - 180, rect.left)}px`;
  pop.style.top = `${rect.bottom + 6}px`;
  setTimeout(() => document.addEventListener("click", closeAttendancePop, true), 0);
  pop.addEventListener("click", (event) => event.stopPropagation());
}

/**
 * 渲染看板 Tab。调用方已确保 project 是当前项目详情（含 card_jobs / note）。
 * 切换 Tab 时 DOM 会被替换，所有异步回调都先检查宿主节点是否还在。
 */
export async function renderKanban(el, project, me) {
  if (!el || !project) return;
  const readOnly = !!(project.read_only || project.archived);
  const canEdit = !!me && !readOnly;
  const token = String(++kanbanRenderSeq);
  const state = {
    note: String(project.note || ""),
    links: [],
    linksError: false,
    sessions: [],
    fights: [],
    phaseLabels: [],
    phaseCount: 0,
    editLinks: false,
  };

  el.innerHTML = shellHTML(project, canEdit, token);
  const q = (selector) => el.querySelector(selector);
  // 切到别的 Tab 后 #tab-content 会被整体替换，根节点标记随之消失；
  // 用它判断“这次渲染是否还属于当前页面”，比只比 token 更可靠。
  const stillMine = () => el.isConnected && !!q(`[data-kanban-root="${token}"]`);

  /* ---------------- 项目备注 ---------------- */

  const drawNote = () => {
    const body = q("#kanban-note-body");
    if (!body) return;
    // 项目备注只读；管理员统一在「设置」Tab 修改。
    body.innerHTML = noteHTML(state.note, false);
    body.classList.remove("kanban-note-entry");
    body.onclick = null;
    body.removeAttribute("title");
  };

  /* ---------------- 自定义链接 ---------------- */

  const drawLinks = () => {
    const body = q("#kanban-links-body");
    const button = q("#kanban-links-edit");
    if (button) {
      button.classList.toggle("on", state.editLinks);
      button.setAttribute("aria-pressed", state.editLinks ? "true" : "false");
      button.dataset.tip = state.editLinks ? "退出编辑" : "编辑自定义超链接";
    }
    if (!body) return;
    if (state.linksError) {
      body.innerHTML = `<div class="kanban-empty">当前后端未提供自定义链接接口。</div>`;
      return;
    }
    body.innerHTML = linksHTML(state.links, canEdit, canEdit && state.editLinks);
    if (!(canEdit && state.editLinks)) return;
    body.insertAdjacentHTML("beforeend",
      `<button type="button" class="kanban-link-add" id="kanban-link-add"
        aria-label="添加链接">＋ 添加链接</button>`);
    body.querySelector("#kanban-link-add").onclick = () => openAddLinkDialog();
    body.querySelectorAll("[data-link-del]").forEach((node) => {
      node.onclick = async () => {
        const linkId = node.dataset.linkDel;
        const label = node.dataset.linkLabel || "链接";
        node.disabled = true;
        try {
          await api.deleteLink(project.id, linkId);
          state.links = state.links.filter((link) => String(link.id) !== String(linkId));
          if (stillMine()) drawLinks();
          toast(`已删除「${label}」`);
        } catch (e) {
          node.disabled = false;
          toast(e.message, true);
        }
      };
    });
  };

  function openAddLinkDialog() {
    if (state.links.length >= MAX_LINKS) {
      return toast(`自定义链接最多 ${MAX_LINKS} 条`, true);
    }
    const dialog = modal({
      title: "添加自定义链接",
      body: `<div class="field"><label>链接文本</label>
          <input id="kanban-link-label" maxlength="${LINK_LABEL_MAX}"
            placeholder="例如：队伍攻略文档" autocomplete="off"></div>
        <div class="field" style="margin-top:10px"><label>链接地址</label>
          <input id="kanban-link-url" maxlength="${LINK_URL_MAX}"
            placeholder="https://…" autocomplete="off" inputmode="url"></div>
        <p class="muted sm" style="margin-top:8px">只支持 http(s) 链接；没写 https:// 会自动补全。</p>`,
      actions: [
        { label: "取消", onClick: (_, close) => close() },
        {
          label: "添加", primary: true,
          onClick: async (mask, close) => {
            const labelInput = mask.querySelector("#kanban-link-label");
            const urlInput = mask.querySelector("#kanban-link-url");
            const label = clampText(labelInput && labelInput.value, LINK_LABEL_MAX);
            const url = clampText(urlInput && urlInput.value, LINK_URL_MAX);
            if (!label) {
              labelInput.focus();
              return toast("请填写链接文本", true);
            }
            if (!url) {
              urlInput.focus();
              return toast("请填写链接地址", true);
            }
            const okButton = mask.querySelector(".modal-actions .btn.primary");
            if (okButton) okButton.disabled = true;
            try {
              const created = await api.addLink(project.id, { label, url });
              state.links = [...state.links, created];
              state.linksError = false;
              close();
              if (stillMine()) drawLinks();
              toast("链接已添加");
            } catch (e) {
              if (okButton) okButton.disabled = false;
              toast(e.message, true);
            }
          },
        },
      ],
    });
    const labelInput = dialog.bodyEl.querySelector("#kanban-link-label");
    if (labelInput) labelInput.focus();
  }

  /* ---------------- 最近 5 次上班 / 图表 / 八人 ---------------- */

  const drawSessions = () => {
    const body = q("#kanban-sessions-body");
    if (body) body.innerHTML = sessionsHTML(state.sessions);
  };

  const drawChart = () => {
    const box = q("#kanban-chart-body");
    const meta = q("#kanban-chart-meta");
    if (!box) return;
    if (meta) {
      if (!state.fights.length) {
        meta.textContent = `最近两周（截至最后一场战斗）没有战斗记录`;
      } else {
        const stats = chartStats(state.fights);
        const first = Number(state.fights[0].start_at);
        const last = Number(state.fights[state.fights.length - 1].start_at);
        meta.innerHTML = `${esc(fmtDateFull(first))} – ${esc(fmtDateFull(last))}`
          + ` · ${stats.fights} 把 · ${stats.kills} 击杀 · 最远 ${esc(stats.best)}`;
      }
    }
    if (!state.fights.length) {
      box.innerHTML = `<div class="empty">最近两周没有战斗记录</div>`;
      return;
    }
    box.innerHTML = progressScatterHTML(state.fights, {
      mode: "total",
      emptyHint: "最近两周没有可绘制的总进度，请重新同步报告",
    });
  };

  /** 右下角：最近两周「日期 × 阶段」热力图，复用进度页的 heatmapHTML。 */
  const drawHeat = () => {
    const box = q("#kanban-heat-body");
    const meta = q("#kanban-heat-meta");
    if (!box) return;
    if (!state.fights.length) {
      if (meta) meta.textContent = "最近两周没有战斗记录";
      box.innerHTML = `<div class="empty">最近两周没有战斗记录</div>`;
      return;
    }
    const stats = chartStats(state.fights);
    const days = new Set(state.fights.map((fight) => new Date(fight.start_at).toDateString())).size;
    if (meta) {
      meta.textContent = `${stats.fights} 把 · ${stats.kills} 击杀 · ${days} 个战斗日`
        + ` · 停留把数（不含击杀）`;
    }
    box.innerHTML = heatmapHTML(state.fights, {
      phases: state.phaseLabels,
      phaseCount: state.phaseCount,
    });
  };

  const drawRoster = () => {
    const body = q("#kanban-roster-body");
    if (body) body.innerHTML = rosterHTML(project.card_jobs);
  };

  drawNote();
  drawRoster();

  const linksButton = q("#kanban-links-edit");
  if (linksButton) {
    linksButton.onclick = () => {
      state.editLinks = !state.editLinks;
      drawLinks();
    };
  }

  const [sessionsResult, linksResult, fightsResult, phasesResult] = await Promise.allSettled([
    api.sessions(project.id, { page: 1, pageSize: RECENT_SESSION_COUNT }),
    api.links(project.id),
    fetchRecentFights(project.id),
    api.phases(project.id).catch(() => null),
  ]);
  if (!stillMine()) return;

  if (phasesResult.status === "fulfilled" && phasesResult.value) {
    const payload = phasesResult.value;
    state.phaseLabels = Array.isArray(payload.phases) ? payload.phases : [];
    state.phaseCount = Math.max(0, Number(payload.phase_count) || state.phaseLabels.length);
  }

  if (sessionsResult.status === "fulfilled") {
    const payload = sessionsResult.value;
    state.sessions = Array.isArray(payload) ? payload.slice(0, RECENT_SESSION_COUNT)
      : ((payload && Array.isArray(payload.items)) ? payload.items : []);
  } else {
    const body = q("#kanban-sessions-body");
    if (body) body.innerHTML = `<div class="kanban-empty">${esc(sessionsResult.reason.message)}</div>`;
  }

  if (linksResult.status === "fulfilled") {
    state.links = Array.isArray(linksResult.value) ? linksResult.value
      : ((linksResult.value && linksResult.value.items) || []);
    state.linksError = false;
  } else {
    state.links = [];
    state.linksError = linksResult.reason && linksResult.reason.status === 404;
    if (!state.linksError) {
      const body = q("#kanban-links-body");
      if (body) body.innerHTML = `<div class="kanban-empty">${esc(linksResult.reason.message)}</div>`;
    }
  }

  if (fightsResult.status === "fulfilled") {
    state.fights = fightsResult.value;
  } else {
    const box = q("#kanban-chart-body");
    const meta = q("#kanban-chart-meta");
    if (meta) meta.textContent = "战斗记录加载失败";
    if (box) box.innerHTML = `<div class="kanban-empty">${esc(fightsResult.reason.message)}</div>`;
    const heatBox = q("#kanban-heat-body");
    if (heatBox) heatBox.innerHTML = `<div class="kanban-empty">战斗记录加载失败</div>`;
  }

  drawSessions();
  drawLinks();
  if (fightsResult.status === "fulfilled") {
    drawChart();
    drawHeat();
  }
}
