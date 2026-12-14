/**
 * 0.2.0 DPS 视图：只读缓存 + 从最新 pull 补缺（每把补齐全部已完成阶段）。
 * 页面不直接请求 FFLogs；所有数据来自 /projects/{id}/dps。
 */
import { api } from "./api.js";
import { esc, fmtDate, toast, nameWithServer } from "./ui.js";
import { jobInfo } from "./roster.js";

const METRICS = [
  ["ndps", "nDPS", "个人原始输出，扣除团队增伤；只比较同一阶段窗口。"],
  ["rdps", "rDPS", "把团队增伤/减伤贡献算回个人；更接近团队视角。"],
  ["adps", "aDPS", "按个人活跃时长折算；活跃时间越短，aDPS 越容易偏高。"],
  ["active", "活跃率", "个人 activeTime ÷ 同窗口有效时长；看走位/死亡/机制的损失。"],
];
const RANGES = [["14", "近 2 周"], ["30", "近 1 月"], ["90", "近 3 月"], ["all", "全部"]];
const DAY = 86_400_000;

let state = null;

function fmtNum(value, digits = 0) {
  if (value == null || Number.isNaN(Number(value))) return "—";
  return Number(value).toLocaleString("zh-CN", {
    minimumFractionDigits: digits, maximumFractionDigits: digits,
  });
}

function fmtPct(value, digits = 1) {
  if (value == null || Number.isNaN(Number(value))) return "—";
  return `${Number(value).toFixed(digits)}%`;
}

function fmtClock(ms) {
  const total = Math.max(0, Math.round(Number(ms || 0) / 1000));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

function median(values) {
  const nums = values.filter((v) => v != null && !Number.isNaN(Number(v))).map(Number).sort((a, b) => a - b);
  if (!nums.length) return null;
  const mid = Math.floor(nums.length / 2);
  return nums.length % 2 ? nums[mid] : (nums[mid - 1] + nums[mid]) / 2;
}

function phaseLabel(phases, phase) {
  const list = phases && phases.length ? phases : [];
  const last = list.length ? list[list.length - 1].phase : phase;
  return phase === last ? `P${phase} 击杀` : `P${phase}`;
}

function rangeCutoff(pulls, range) {
  if (!pulls.length || range === "all") return 0;
  const latest = Math.max(...pulls.map((p) => Number(p.date) || 0));
  return latest - (Number(range) - 1) * DAY;
}

function pullsInRange(data, range) {
  const rows = data.pulls || [];
  const cutoff = rangeCutoff(rows, range);
  return cutoff ? rows.filter((p) => Number(p.date) >= cutoff) : rows.slice();
}

function metricValue(pull, metric, identityKey) {
  if (!pull || !pull.values) return null;
  return pull.values[identityKey] ?? null;
}

export async function renderDpsPage(el, project, me) {
  if (!state || state.projectId !== project.id) {
    state = {
      projectId: project.id, phase: 1, metric: "ndps", identity: null,
      data: null, skills: {}, syncLimit: 50, range: "30", castRange: "30",
      abilityKey: null, skillVersion: "", showTeam: true, searchError: "",
      searchText: "", castAuto: {},
    };
  }
  el.innerHTML = `<div class="dps-page"><div class="empty">加载 DPS 缓存…</div></div>`;
  await load(el, project, me);
}

async function load(el, project, me) {
  const root = el.querySelector(".dps-page") || el;
  try {
    const query = new URLSearchParams({ phase: String(state.phase), metric: state.metric });
    if (state.identity != null) query.set("identity", state.identity);
    const data = await api.get(`/projects/${project.id}/dps?${query.toString()}`);
    state.data = data;
    if (data.phases && data.phases.length
      && !data.phases.some((p) => p.phase === state.phase)) {
      state.phase = data.phases[0].phase;
      return load(el, project, me);
    }
    const players = data.players || [];
    if (!state.identity || !players.some((p) => p.key === state.identity)) {
      state.identity = data.identity || (players[0] && players[0].key) || null;
    }
    if (data.duty_level && !state.skills[data.duty_level]) {
      try {
        const skills = await api.get(`/skills/${data.duty_level}`);
        state.skills[data.duty_level] = skills.skills || skills || [];
      } catch { state.skills[data.duty_level] = []; }
    }
    if (!state.skillVersion) {
      try {
        const manifest = await api.get("/skills/manifest");
        state.skillVersion = manifest.game_version || "";
      } catch { state.skillVersion = ""; }
    }
    render(el, project, me);
    void ensureCasts(el, project, me);
  } catch (error) {
    root.innerHTML = `<div class="empty">${esc(error.message)}</div>`;
  }
}

function metricInfo() {
  return METRICS.find((m) => m[0] === state.metric) || METRICS[0];
}

function teamMinMax(data) {
  const values = (data.pulls || []).filter((p) => p.cached && Number(p.team_damage) > 0)
    .map((p) => Number(p.team_damage));
  if (!values.length) return "";
  return `最高 ${fmtNum(Math.max(...values))} / 最低 ${fmtNum(Math.min(...values))}`;
}

function render(el, project, me) {
  const data = state.data;
  const phases = data.phases || [];
  const duty = data.duty_level ? `Lv.${data.duty_level}` : "等级未设置";
  const versionBits = [state.skillVersion ? `数据版本 ${state.skillVersion}` : "", duty].filter(Boolean);
  const phaseText = phaseLabel(phases, data.phase);
  const player = (data.players || []).find((p) => p.key === state.identity);
  const abilityRows = data.abilities || [];
  if (!state.abilityKey || !abilityRows.some((row) => row.key === state.abilityKey)) {
    state.abilityKey = abilityRows.length ? abilityRows[0].key : null;
  }
  const metric = metricInfo();
  const coverage = data.roster_count
    ? `${data.covered_count || 0}/${data.roster_count}` : `${data.covered_count || 0}`;
  const cacheText = `${data.phase_cached || 0}/${data.phase_completed || 0}`;
  const missing = data.phase_missing || 0;
  const teamHint = teamMinMax(data) || "同窗口全队合计";
  const teamCardLabel = `团队中位团伤（${state.metric === "active" ? "nDPS" : data.metric_label} 合计）`;
  const barHint = state.metric === "active"
    ? "下方百分比 = 个人中位 ÷ 团队个人中位（相对团队）"
    : "下方百分比 = 个人中位 ÷ 团队中位团伤（团队贡献占比）";

  el.innerHTML = `<div class="dps-page">
    <div class="dps-head">
      <div><h2>DPS 视图</h2><p class="muted sm">${esc(data.encounter_display || project.name)} · ${esc(duty)} · 仅统计已完成阶段 P</p></div>
      <div class="dps-head-right"><span class="dps-version">${esc(versionBits.join(" · "))}</span>${state.skillVersion ? "" : `<span class="badge ${data.duty_level ? "ok" : "warn"}">${esc(duty)}</span>`}</div>
    </div>
    <section class="card dps-filters">
      <div class="dps-filter-row">
        <div class="dps-filter-group">
          <span class="dps-filter-label">阶段</span>
          <div class="dps-seg" data-dps-phases role="group" aria-label="阶段">
            ${phases.map((p) => `<button type="button" class="${p.phase === data.phase ? "active" : ""}"
              data-dps-phase="${p.phase}" title="${p.phase === phases[phases.length - 1].phase ? "最后一阶段，仅统计击杀" : `P${p.phase}`}">${esc(phaseLabel(phases, p.phase))}</button>`).join("")}
          </div>
        </div>
        <div class="dps-filter-group">
          <span class="dps-filter-label">口径</span>
          <div class="dps-seg" data-dps-metrics role="group" aria-label="口径">
            ${METRICS.map(([key, label]) =>
            `<button type="button" class="${key === state.metric ? "active" : ""}" data-dps-metric="${key}">${label}</button>`).join("")}</div>
        </div>
        <div class="dps-filter-group dps-sync-group">
          <span class="dps-filter-label">本次补拉上限</span>
          <div class="dps-cap-line">
            <input type="number" min="1" max="200" step="1" value="${state.syncLimit}" data-dps-limit aria-label="单次补拉上限">
            <button class="btn sm primary" data-dps-sync ${me ? "" : "disabled"}>从最新补缺</button>
          </div>
          <div class="dps-sync-meta">
            <span>${esc(phaseText)} · 已缓存 ${data.phase_cached || 0} / 已完成 ${data.phase_completed || 0} 把 · 缺口 ${missing}</span>
            ${data.job ? `<span class="badge warn">补缺 ${data.job.done || 0}/${data.job.total || 0} 把</span>` : ""}
          </div>
        </div>
        <div class="dps-filter-group dps-search-group">
          <label class="dps-filter-label" for="dps-char-input">角色快捷查询</label>
          <div class="dps-search-line">
            <input id="dps-char-input" list="dps-char-list" autocomplete="off"
              placeholder="角色名 / 服务器 / 职业" value="${esc(state.searchText)}" data-dps-search>
            <datalist id="dps-char-list">${(data.players || []).map((p) =>
              `<option value="${esc(nameWithServer(p.name, p.server))}">${esc(jobInfo(p.job).full)} · ${esc(p.position || "")}</option>`).join("")}</datalist>
            <button class="btn sm" data-dps-query>查询</button>
          </div>
          ${state.searchError ? `<span class="dps-search-error">${esc(state.searchError)}</span>` : ""}
        </div>
      </div>
    </section>
    <div class="dps-cards">
      <div class="dps-card"><span>已完成把数</span><b>${data.phase_completed || 0}</b><small>已缓存 ${data.phase_cached || 0} 把</small></div>
      <div class="dps-card"><span>覆盖身份</span><b>${esc(coverage)}</b><small>按名册身份统计</small></div>
      <div class="dps-card"><span>团队个人中位 ${esc(data.metric_label)}</span><b>${state.metric === "active" ? fmtPct(data.median) : fmtNum(data.median)}</b><small>${esc(metric[2])}</small></div>
      <div class="dps-card"><span>${esc(teamCardLabel)}</span><b>${fmtNum(data.team_median)}</b><small>${esc(teamHint)}</small></div>
      <div class="dps-card"><span>缓存覆盖</span><b>${esc(cacheText)}</b><small>缺口 ${missing} 把</small></div>
    </div>
    <div class="dps-grid">
      <section class="card dps-bars-card"><div class="panel-head"><h3>角色对比</h3><span class="muted sm">${esc(phaseText)} · ${esc(data.metric_label)}</span></div>
        <div class="dps-bars">${barsHTML(data)}</div>
        <div class="muted sm dps-bars-note">${esc(barHint)}</div></section>
      <section class="card dps-trend-card"><div class="panel-head"><h3>个人趋势</h3>
        <div class="row" style="gap:8px;align-items:center"><span class="muted sm">${esc(phaseText)} · ${pullsInRange(data, state.range).length} 把</span>
          <select class="dps-range" data-dps-range aria-label="趋势时间范围">
            ${RANGES.map(([v, l]) => `<option value="${v}" ${v === state.range ? "selected" : ""}>${l}</option>`).join("")}
          </select>
          <label class="dps-team-toggle"><input type="checkbox" data-dps-team ${state.showTeam ? "checked" : ""}> 叠加团伤</label></div></div>
        <div class="dps-trend-wrap"><svg class="dps-trend" viewBox="0 0 720 300" preserveAspectRatio="none"></svg>
          <div class="dps-trend-tip" hidden></div>
        </div>
        <div class="dps-trend-legend">
          <span><i class="dot kill"></i>击杀</span><span><i class="dot wipe"></i>未过本</span>
          <span><i class="line median"></i>7 把移动中位</span><span><i class="line trend"></i>Theil–Sen 趋势</span>
          ${state.showTeam ? `<span><i class="line team"></i>团伤（${state.metric === "active" ? "nDPS" : data.metric_label} 合计）</span>` : ""}
        </div>
        <div class="muted sm">${esc(data.encounter_display || "")} · ${esc(duty)} · ${player ? esc(nameWithServer(player.name, player.server)) : "未选择角色"}</div></section>
    </div>
    <section class="card dps-ability-card">
      <div class="panel-head"><h3>技能施法</h3><span class="muted sm">${esc(phaseText)} · ${player ? esc(nameWithServer(player.name, player.server)) : ""} · 按每把次数中位降序</span></div>
      <div class="dps-ability-split">
        <div class="dps-abilities">${abilitiesHTML(data)}</div>
        <div class="dps-cast-trend">
          <div class="dps-cast-head"><b data-dps-cast-title>施法次数趋势</b>
            <span class="row" style="gap:6px;align-items:center"><span class="muted sm" data-dps-cast-sub></span>
              <select class="dps-range" data-dps-cast-range aria-label="施法时间范围">
                ${RANGES.map(([v, l]) => `<option value="${v}" ${v === state.castRange ? "selected" : ""}>${l}</option>`).join("")}
              </select></span></div>
          <svg class="dps-cast-chart" viewBox="0 0 560 280" preserveAspectRatio="none"></svg>
        </div>
      </div>
      <div class="dps-skill-tip" hidden></div>
    </section>
  </div>`;
  bind(el, project, me);
  drawTrend(el.querySelector(".dps-trend"), data);
  drawCastChart(el, data);
  bindSkillTips(el);
}

function barsHTML(data) {
  const players = data.players || [];
  const max = Math.max(1, ...players.map((p) => Number(p.median) || 0));
  return players.map((p) => {
    const selected = p.key === state.identity ? " selected" : "";
    const value = state.metric === "active" ? fmtPct(p.median) : fmtNum(p.median);
    const share = p.share == null ? "" : `<small>${fmtPct(p.share)}</small>`;
    const meta = [jobInfo(p.job).full, p.position].filter(Boolean).join(" · ");
    return `<button type="button" class="dps-bar${selected}" data-dps-identity="${esc(p.key)}">
      <span class="dps-bar-name"><b>${esc(nameWithServer(p.name, p.server))}</b><small>${esc(meta)}</small></span>
      <span class="dps-bar-track"><i style="width:${Math.max(2, (Number(p.median) / max) * 100)}%"></i></span>
      <span class="dps-bar-value">${value}${share}</span></button>`;
  }).join("") || '<div class="empty">该阶段还没有已缓存 DPS 数据；点“从最新补缺”。</div>';
}

function skillMap() {
  const level = state.data && state.data.duty_level;
  const rows = (state.skills[level] || []);
  return new Map(rows.map((row) => [Number(row.action_id), row]));
}

function abilityDisplayName(row, meta = {}) {
  if (Number(row.action_id) === 7 || /^(?:attack|攻击)$/i.test(String(row.name || ""))
      || /^(?:attack|攻击)$/i.test(String(meta.name || ""))) {
    return "普通攻击";
  }
  return meta.name || row.name;
}

function abilitiesHTML(data) {
  if (!data.abilities || !data.abilities.length) {
    return '<div class="empty">该角色暂无已缓存施法数据。</div>';
  }
  const info = skillMap();
  return data.abilities.map((row) => {
    const meta = info.get(Number(row.action_id)) || {};
    const icon = meta.icon_id
      ? `<img class="dps-skill-ico" src="./skill-icons/${meta.icon_id}.png" alt="">`
      : '<span class="dps-skill-ico placeholder" aria-hidden="true"></span>';
    const selected = state.abilityKey === row.key ? " selected" : "";
    const casts = row.median_casts == null ? "—" : `${fmtNum(row.median_casts, 1)} 次`;
    const share = row.median_share == null ? "—" : fmtPct(row.median_share);
    return `<button type="button" class="dps-ability${selected}" data-dps-ability-key="${esc(row.key)}">
      ${icon}<b>${esc(abilityDisplayName(row, meta))}</b><span>${casts}</span>
      <span class="muted">${share}</span></button>`;
  }).join("");
}

function rollingMedian(values, size = 7) {
  const half = Math.floor(size / 2);
  return values.map((_, index) => {
    const slice = values.slice(Math.max(0, index - half), Math.min(values.length, index + half + 1))
      .filter((v) => v != null);
    return slice.length ? median(slice) : null;
  });
}

function theilSen(values) {
  const points = values.map((v, i) => ({ i, v })).filter((p) => p.v != null);
  if (points.length < 2) return values.map(() => null);
  const slopes = [];
  for (let a = 0; a < points.length; a += 1) {
    for (let b = a + 1; b < points.length; b += 1) {
      slopes.push((points[b].v - points[a].v) / (points[b].i - points[a].i));
    }
  }
  const slope = median(slopes);
  const intercept = median(points.map((p) => p.v - slope * p.i));
  return values.map((v, i) => (v == null ? null : intercept + slope * i));
}

function pathFor(values, xfn, yfn) {
  let d = "";
  let pen = false;
  values.forEach((value, index) => {
    if (value == null) { pen = false; return; }
    d += `${pen ? "L" : "M"}${xfn(index).toFixed(1)},${yfn(value).toFixed(1)}`;
    pen = true;
  });
  return d;
}

function drawTrend(svg, data) {
  if (!svg) return;
  const pulls = pullsInRange(data, state.range);
  const player = (data.players || []).find((p) => p.key === state.identity);
  const tip = svg.parentElement.querySelector(".dps-trend-tip");
  if (!player || pulls.length < 2) {
    svg.innerHTML = '<text x="360" y="150" text-anchor="middle" class="dps-empty">该范围暂无足够趋势数据</text>';
    return;
  }
  const W = 720, H = 300, L = 46, R = state.showTeam ? 58 : 16, T = 18, B = 28;
  const pw = W - L - R, ph = H - T - B;
  const values = pulls.map((p) => metricValue(p, state.metric, state.identity));
  const teamValues = pulls.map((p) => (p.cached ? Number(p.team_damage) || 0 : null));
  const nums = values.filter((v) => v != null);
  if (!nums.length) {
    svg.innerHTML = '<text x="360" y="150" text-anchor="middle" class="dps-empty">该范围暂无可用样本</text>';
    return;
  }
  const maxV = Math.max(...nums);
  const minV = Math.min(...nums);
  const pad = Math.max(1, (maxV - minV) * 0.15);
  const hi = maxV + pad;
  const lo = Math.max(0, minV - pad);
  const teamNums = teamValues.filter((v) => v != null);
  const teamHi = teamNums.length ? Math.max(...teamNums) * 1.12 : 1;
  const x = (i) => L + (pulls.length <= 1 ? pw / 2 : (i / (pulls.length - 1)) * pw);
  const y = (v) => T + (1 - (v - lo) / (hi - lo || 1)) * ph;
  const ty = (v) => T + (1 - v / teamHi) * ph;
  const parts = [];
  for (let i = 0; i <= 4; i += 1) {
    const v = lo + ((hi - lo) * i) / 4;
    const yy = y(v);
    parts.push(`<line x1="${L}" y1="${yy}" x2="${L + pw}" y2="${yy}" class="dps-grid-line"/>`);
    parts.push(`<text x="${L - 7}" y="${yy + 4}" text-anchor="end" class="dps-axis">${state.metric === "active" ? fmtPct(v) : fmtNum(v)}</text>`);
  }
  if (state.showTeam) {
    for (let i = 0; i <= 2; i += 1) {
      const v = (teamHi * i) / 2;
      const yy = ty(v);
      parts.push(`<text x="${L + pw + 7}" y="${yy + 4}" text-anchor="start" class="dps-axis team-axis">${fmtNum(v)}</text>`);
    }
  }
  const active = values.map((v, i) => ({ i, value: v, pull: pulls[i] }))
    .filter((p) => p.value != null);
  if (state.showTeam) {
    parts.push(`<path d="${pathFor(teamValues, x, ty)}" class="dps-team-line"/>`);
  }
  const trend = theilSen(values);
  parts.push(`<path d="${pathFor(trend, x, y)}" class="dps-trend-line"/>`);
  active.forEach((p) => {
    const cls = p.pull.is_kill ? "kill" : "wipe";
    parts.push(`<circle cx="${x(p.i).toFixed(1)}" cy="${y(p.value).toFixed(1)}" r="1.5" class="dps-dot ${cls}"/>`);
  });
  const moving = rollingMedian(values);
  parts.push(`<path d="${pathFor(moving, x, y)}" class="dps-median dps-moving-median"/>`);
  parts.push(`<line class="dps-guide" x1="${L}" y1="${T}" x2="${L}" y2="${T + ph}" hidden/>`);
  parts.push(`<circle class="dps-guide-dot" r="4" hidden/>`);
  const step = Math.max(1, Math.ceil((pulls.length - 1) / 5));
  for (let i = 0; i < pulls.length; i += step) {
    parts.push(`<text x="${x(i).toFixed(1)}" y="${H - 8}" text-anchor="middle" class="dps-axis">${esc(fmtDate(pulls[i].date)).slice(5)}</text>`);
  }
  svg.innerHTML = parts.join("");
  const guide = svg.querySelector(".dps-guide");
  const guideDot = svg.querySelector(".dps-guide-dot");
  const hide = () => { if (tip) tip.hidden = true; if (guide) guide.hidden = true; if (guideDot) guideDot.hidden = true; };
  svg.onmouseleave = hide;
  svg.onmousemove = (event) => {
    const box = svg.getBoundingClientRect();
    const px = ((event.clientX - box.left) / Math.max(1, box.width)) * W;
    const idx = Math.max(0, Math.min(pulls.length - 1, Math.round(((px - L) / pw) * (pulls.length - 1))));
    const point = pulls.reduce((best, pull, i) =>
      (Math.abs(i - idx) < Math.abs(best.i - idx) ? { i, pull } : best),
    { i: idx, pull: pulls[idx] });
    if (!point || !guide || !guideDot) return;
    const gx = x(point.i);
    guide.hidden = false;
    guide.setAttribute("x1", gx); guide.setAttribute("x2", gx);
    const value = point.pull.cached ? values[point.i] : null;
    if (value == null) {
      guideDot.hidden = true;
    } else {
      guideDot.hidden = false;
      guideDot.setAttribute("cx", gx); guideDot.setAttribute("cy", y(value));
    }
    if (tip) {
      const pull = point.pull;
      if (value == null) {
        tip.innerHTML = `<b>${esc(fmtDate(pull.date))}</b><span>该把未缓存 DPS</span>
          <span>${pull.is_kill ? "击杀" : "未过本"}</span>
          <span>P${data.phase} 窗口 ${fmtClock(pull.window_ms)} · 总时长 ${fmtClock(pull.dur_ms)}</span>`;
      } else {
        const diff = player.median ? (value / player.median - 1) * 100 : null;
        const activePct = pull.active_values ? pull.active_values[state.identity] : null;
        const teamText = state.showTeam
          ? `<span>团伤 ${fmtNum(pull.team_damage)}（${state.metric === "active" ? "nDPS" : data.metric_label} 合计）</span>` : "";
        tip.innerHTML = `<b>${esc(fmtDate(pull.date))}</b>
          <span>${esc(data.metric_label)} ${state.metric === "active" ? fmtPct(value) : fmtNum(value)}</span>
          <span>较中位 ${diff == null ? "—" : `${diff >= 0 ? "+" : ""}${diff.toFixed(1)}%`} · ${pull.is_kill ? "击杀" : "未过本"}</span>
          <span>P${data.phase} 窗口 ${fmtClock(pull.window_ms)} · 总时长 ${fmtClock(pull.dur_ms)}</span>
          <span>活跃率 ${fmtPct(activePct)}</span>
          ${teamText}`;
      }
      tip.hidden = false;
      // 靠近右侧时把悬浮窗翻到光标左边，避免遮住当前点。
      const tipWidth = tip.offsetWidth || 190;
      const anchorX = (gx / W) * box.width;
      let tipLeft = anchorX + 10;
      if (tipLeft + tipWidth > box.width - 4) {
        tipLeft = anchorX - tipWidth - 10;
      }
      tipLeft = Math.max(4, Math.min(box.width - tipWidth - 4, tipLeft));
      tip.style.left = `${tipLeft}px`;
      tip.style.top = "12px";
    }
  };
}

function currentAbility(data) {
  const rows = data.abilities || [];
  if (!rows.length) return null;
  return rows.find((row) => row.key === state.abilityKey) || rows[0];
}

function drawCastChart(el, data) {
  const svg = el.querySelector(".dps-cast-chart");
  const title = el.querySelector("[data-dps-cast-title]");
  const sub = el.querySelector("[data-dps-cast-sub]");
  if (!svg) return;
  const ability = currentAbility(data);
  if (!ability) {
    svg.innerHTML = '<text x="280" y="140" text-anchor="middle" class="dps-empty">暂无施法趋势</text>';
    if (title) title.textContent = "施法次数趋势";
    if (sub) sub.textContent = "";
    return;
  }
  state.abilityKey = ability.key;
  const meta = skillMap().get(Number(ability.action_id)) || {};
  const displayName = abilityDisplayName(ability, meta);
  const pulls = pullsInRange(data, state.castRange);
  const series = pulls.map((pull) => {
    const row = (data.cast_series || []).find((item) => item.fight_id === pull.fight_id);
    const value = row && row.values ? row.values[ability.key] : null;
    return value == null ? null : { pull, value: Number(value) };
  }).filter(Boolean);
  if (title) title.textContent = `${displayName} · 每把施法次数`;
  if (sub) sub.textContent = `${phaseLabel(data.phases || [], data.phase)} · ${series.length} 把`;
  if (series.length < 2) {
    svg.innerHTML = '<text x="280" y="140" text-anchor="middle" class="dps-empty">该范围暂无足够施法数据</text>';
    return;
  }
  const W = 560, H = 280, L = 44, R = 14, T = 14, B = 26;
  const pw = W - L - R, ph = H - T - B;
  const values = series.map((s) => s.value);
  const maxV = Math.max(...values);
  const minV = Math.min(...values);
  const pad = Math.max(1, (maxV - minV) * 0.2);
  const hi = maxV + pad;
  const lo = Math.max(0, minV - pad);
  const x = (i) => L + (series.length <= 1 ? pw / 2 : (i / (series.length - 1)) * pw);
  const y = (v) => T + (1 - (v - lo) / (hi - lo || 1)) * ph;
  const parts = [];
  for (let i = 0; i <= 3; i += 1) {
    const v = lo + ((hi - lo) * i) / 3;
    const yy = y(v);
    parts.push(`<line x1="${L}" y1="${yy}" x2="${L + pw}" y2="${yy}" class="dps-grid-line"/>`);
    parts.push(`<text x="${L - 7}" y="${yy + 4}" text-anchor="end" class="dps-axis">${fmtNum(v)}</text>`);
  }
  const med = median(values);
  if (med != null) parts.push(`<line x1="${L}" y1="${y(med)}" x2="${L + pw}" y2="${y(med)}" class="dps-median"/>`);
  const d = series.map((s, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(s.value).toFixed(1)}`).join(" ");
  parts.push(`<path d="${d}" class="dps-line"/>`);
  series.forEach((s, i) => parts.push(`<circle cx="${x(i).toFixed(1)}" cy="${y(s.value).toFixed(1)}" r="2.5" class="dps-dot"><title>${esc(fmtDate(s.pull.date))} ${fmtNum(s.value)} 次</title></circle>`));
  const step = Math.max(1, Math.ceil((series.length - 1) / 4));
  for (let i = 0; i < series.length; i += step) {
    parts.push(`<text x="${x(i).toFixed(1)}" y="${H - 8}" text-anchor="middle" class="dps-axis">${esc(fmtDate(series[i].pull.date)).slice(5)}</text>`);
  }
  svg.innerHTML = parts.join("");
}

function skillDescHTML(text) {
  return esc(text || "")
    .replace(/(威力[:：]\s*\d+)/g, '<b class="dps-kw">$1</b>')
    .replace(/(连击条件[:：][^\n<]*)/g, '<b class="dps-kw">$1</b>')
    .replace(/(连击中威力[:：]\s*\d+)/g, '<b class="dps-kw">$1</b>')
    .replace(/(连击成功[:：][^\n<]*)/g, '<b class="dps-kw">$1</b>');
}

function bindSkillTips(el) {
  const tip = el.querySelector(".dps-skill-tip");
  if (!tip) return;
  const info = skillMap();
  const rows = [...el.querySelectorAll("[data-dps-ability-key]")];
  const show = (node, row) => {
    const meta = info.get(Number(row.action_id)) || {};
    const icon = meta.icon_id
      ? `<img src="./skill-icons/${meta.icon_id}.png" alt="">`
      : '<span class="dps-skill-tip-ico placeholder" aria-hidden="true"></span>';
    const potencyText = String(meta.potency_text || "").trim();
    const description = String(meta.description || "");
    const bodyText = potencyText && description.startsWith(potencyText)
      ? description.slice(potencyText.length).trim() : description;
    const potency = potencyText
      ? `<div class="dps-skill-tip-power">${skillDescHTML(potencyText)}</div>` : "";
    const brief = [meta.action_type, meta.range_text ? `距离 ${meta.range_text}` : "",
      meta.radius_text ? `范围 ${meta.radius_text}` : ""].filter(Boolean).join(" · ");
    const times = [meta.cast_text ? `咏唱 ${meta.cast_text}` : "",
      meta.recast_text ? `复唱 ${meta.recast_text}` : "",
      meta.learned_level ? `Lv.${meta.learned_level}` : ""].filter(Boolean).join(" · ");
    const foot = [row.action_id != null ? `Action ${row.action_id}` : "",
      state.skillVersion ? `数据版本 ${state.skillVersion}` : "",
      state.data.duty_level ? `副本 Lv.${state.data.duty_level}` : ""].filter(Boolean).join(" · ");
    tip.innerHTML = `<div class="dps-skill-tip-head">${icon}<div><b>${esc(abilityDisplayName(row, meta))}</b><span>${esc(brief)}</span></div></div>
      <div class="dps-skill-tip-meta">${esc(times)}</div>
      ${potency}
      <p>${skillDescHTML(bodyText || "本地技能库暂无额外说明。")}</p>
      <div class="dps-skill-tip-foot">${esc(foot)}</div>`;
    tip.hidden = false;
    const rect = node.getBoundingClientRect();
    const tipHeight = Math.max(120, tip.offsetHeight || 240);
    const below = rect.bottom + 8;
    const above = rect.top - tipHeight - 8;
    const top = (below + tipHeight <= window.innerHeight - 8 || above < 8)
      ? below : above;
    tip.style.left = `${Math.min(window.innerWidth - 400, Math.max(8, rect.left))}px`;
    tip.style.top = `${Math.max(8, Math.min(window.innerHeight - tipHeight - 8, top))}px`;
  };
  rows.forEach((node) => {
    const row = (state.data.abilities || []).find((item) => item.key === node.dataset.dpsAbilityKey);
    if (!row) return;
    node.onmouseenter = () => show(node, row);
    node.onmousemove = () => show(node, row);
    node.onmouseleave = () => { tip.hidden = true; };
    node.onfocus = () => show(node, row);
    node.onblur = () => { tip.hidden = true; };
  });
}

function searchPlayer(query) {
  const text = String(query || "").trim().toLowerCase();
  if (!text) return null;
  const players = state.data.players || [];
  return players.find((p) => {
    const name = String(p.name || "").toLowerCase();
    const server = String(p.server || "").toLowerCase();
    const job = String(jobInfo(p.job).full || "").toLowerCase();
    return `${name} · ${server}`.includes(text) || name.includes(text)
      || server.includes(text) || job.includes(text);
  }) || null;
}

function bind(el, project, me) {
  el.querySelectorAll("[data-dps-phase]").forEach((btn) => {
    btn.onclick = async () => {
      state.phase = Number(btn.dataset.dpsPhase);
      state.identity = null;
      state.abilityKey = null;
      state.searchError = "";
      state.searchText = "";
      await load(el, project, me);
    };
  });
  el.querySelectorAll("[data-dps-metric]").forEach((btn) => {
    btn.onclick = async () => {
      state.metric = btn.dataset.dpsMetric;
      state.abilityKey = null;
      await load(el, project, me);
    };
  });
  el.querySelectorAll("[data-dps-identity]").forEach((btn) => {
    btn.onclick = async () => {
      state.identity = btn.dataset.dpsIdentity;
      state.abilityKey = null;
      state.searchError = "";
      state.searchText = "";
      await load(el, project, me);
    };
  });
  el.querySelectorAll("[data-dps-ability-key]").forEach((node) => {
    node.onclick = () => {
      state.abilityKey = node.dataset.dpsAbilityKey;
      render(el, project, me);
    };
  });
  const limit = el.querySelector("[data-dps-limit]");
  if (limit) {
    limit.oninput = () => {
      state.syncLimit = Math.max(1, Math.min(200, Number(limit.value) || 50));
    };
  }
  const range = el.querySelector("[data-dps-range]");
  if (range) {
    range.onchange = () => {
      state.range = range.value;
      render(el, project, me);
    };
  }
  const castRange = el.querySelector("[data-dps-cast-range]");
  if (castRange) {
    castRange.onchange = () => {
      state.castRange = castRange.value;
      render(el, project, me);
    };
  }
  const team = el.querySelector("[data-dps-team]");
  if (team) {
    team.onchange = () => {
      state.showTeam = team.checked;
      render(el, project, me);
    };
  }
  const search = el.querySelector("[data-dps-search]");
  const query = el.querySelector("[data-dps-query]");
  const applySearch = async () => {
    if (search) state.searchText = search.value;
    const found = searchPlayer(search ? search.value : "");
    if (!found) {
      state.searchError = "没有匹配的角色；可输入角色名、服务器或职业。";
      render(el, project, me);
      return;
    }
    state.identity = found.key;
    state.abilityKey = null;
    state.searchError = "";
    await load(el, project, me);
  };
  if (query) query.onclick = applySearch;
  if (search) {
    search.oninput = () => { state.searchText = search.value; };
    search.onkeydown = (event) => {
      if (event.key === "Enter") { event.preventDefault(); applySearch(); }
    };
  }
  const sync = el.querySelector("[data-dps-sync]");
  if (sync) sync.onclick = async () => {
    if (!me) return;
    sync.disabled = true;
    try {
      const result = await api.post(`/projects/${project.id}/dps/sync`, {
        limit: state.syncLimit, include_casts: false,
      });
      if (result.job) {
        toast(`补缺任务已启动：${result.job.id}`);
        window.ffxivspRefreshJobs?.();
        await waitJob(project.id, result.job.id, el, project, me);
      } else {
        toast(result.message || "没有缺口");
      }
    } catch (error) { toast(error.message, true); }
    finally { sync.disabled = false; }
  };
}

async function ensureCasts(el, project, me) {
  const data = state.data;
  if (!data || !me || !data.casts_missing || state.castAuto[state.phase]) return;
  state.castAuto[state.phase] = true;
  try {
    const result = await api.post(`/projects/${project.id}/dps/casts`, {
      limit: 50,
    });
    if (!result.job) return;
    toast("正在补拉技能施法数据（按把补齐全部阶段）…");
    window.ffxivspRefreshJobs?.();
    for (let i = 0; i < 180; i += 1) {
      await new Promise((resolve) => setTimeout(resolve, 1000));
      const job = await api.get(`/projects/${project.id}/dps/jobs/${result.job.id}`);
      if (job.status === "done" || job.status === "error") break;
    }
    window.ffxivspRefreshJobs?.();
    await load(el, project, me);
  } catch (error) {
    // 不把一次失败变成无限重试；下次刷新页面再试。
    toast(`施法数据补拉失败：${error.message}`, true);
  }
}


async function waitJob(projectId, jobId, el, project, me) {
  for (let i = 0; i < 180; i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 1000));
    window.ffxivspRefreshJobs?.();
    const job = await api.get(`/projects/${projectId}/dps/jobs/${jobId}`);
    if (job.status === "done") {
      const failed = Number(job.failed || 0);
      const pulls = Number(job.done || 0);
      toast(`补缺完成：${job.filled || 0} 个阶段窗口（${pulls} 把）${failed ? `，失败 ${failed} 个窗口` : ""}`);
      break;
    }
    if (job.status === "error") { toast(job.error || "补缺失败", true); break; }
  }
  window.ffxivspRefreshJobs?.();
  await load(el, project, me);
}
