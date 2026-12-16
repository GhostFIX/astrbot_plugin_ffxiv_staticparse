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
      projectId: project.id, phase: 1, metric: null, identity: null,
      data: null, skills: {}, syncLimit: 50, range: "30", castRange: "30",
      abilityKey: null, skillVersion: "", showTeam: true, searchError: "",
      searchText: "", itemMap: null,
      gcd: null, gaps: null, potionData: null, potionGroupSel: {},
    };
  }
  el.innerHTML = `<div class="dps-page"><div class="empty">加载 DPS 缓存…</div></div>`;
  await load(el, project, me);
}

async function load(el, project, me) {
  const root = el.querySelector(".dps-page") || el;
  try {
    const query = new URLSearchParams({ phase: String(state.phase) });
    // 未点选口径时不传：由后端按项目默认口径解析（dps_metric）。
    if (state.metric) query.set("metric", state.metric);
    if (state.identity != null) query.set("identity", state.identity);
    const data = await api.get(`/projects/${project.id}/dps?${query.toString()}`);
    state.data = data;
    if (!state.metric) state.metric = data.dps_metric || "ndps";
    if (data.potions && (data.potions.items || []).length && !state.itemMap) {
      try {
        const ids = data.potions.items.map((item) => item.item_id).join(",");
        const res = await api.get(`/skills/items/lookup?ids=${ids}`);
        state.itemMap = new Map((res.items || []).map((row) => [Number(row.item_id), row]));
      } catch { state.itemMap = new Map(); }
    }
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
    // 主数据已到先出页面（GCD/断档/爆发药区块显示加载中）， extras 到达后再补渲染。
    render(el, project, me, true);
    await loadCastsExtras(project);
    render(el, project, me, false);
  } catch (error) {
    root.innerHTML = `<div class="empty">${esc(error.message)}</div>`;
  }
}

function metricInfo() {
  return METRICS.find((m) => m[0] === state.metric) || METRICS[0];
}

/** 拉二期施法分析数据（全部本地缓存，失败不阻断页面）。 */
async function loadCastsExtras(project) {
  const jobs = [];
  state.gcd = null;
  if (state.identity) {
    const query = new URLSearchParams({ phase: String(state.phase), identity: state.identity });
    jobs.push(api.get(`/projects/${project.id}/casts/gcd?${query.toString()}`)
      .then((d) => { state.gcd = d; }).catch(() => { state.gcd = null; }));
  }
  jobs.push(api.get(`/projects/${project.id}/casts/gaps?phase=${state.phase}`)
    .then((d) => { state.gaps = d && d.data ? d.data : null; }).catch(() => { state.gaps = null; }));
  if (!state.potionData) {
    jobs.push(api.get(`/projects/${project.id}/potions`)
      .then((d) => { state.potionData = d && d.identities ? d : null; })
      .catch(() => { state.potionData = null; }));
  }
  await Promise.allSettled(jobs);
}

function teamMinMax(data) {
  const values = (data.pulls || []).filter((p) => p.cached && Number(p.team_damage) > 0)
    .map((p) => Number(p.team_damage));
  if (!values.length) return "";
  return `最高 ${fmtNum(Math.max(...values))} / 最低 ${fmtNum(Math.min(...values))}`;
}

function render(el, project, me, extrasPending = false) {
  // 选中技能等局部变化也会走整页重建：先记住施法列表滚动位置，渲染后恢复。
  const scroller = el.querySelector(".dps-abilities");
  const scrollTop = scroller ? scroller.scrollTop : 0;
  const data = state.data;
  const phases = data.phases || [];
  const duty = data.duty_level ? `Lv.${data.duty_level}` : "等级未设置";
  const versionBits = [state.skillVersion ? `数据版本 ${state.skillVersion}` : "", duty].filter(Boolean);
  const phaseText = phaseLabel(phases, data.phase);
  const player = (data.players || []).find((p) => p.key === state.identity);
  const abilityRows = data.abilities || [];
  const abilityKeyValid = state.abilityKey === GCD_KEY
    ? !!state.gcd
    : state.abilityKey === POTION_KEY
      ? !!data.potions
      : abilityRows.some((row) => row.key === state.abilityKey);
  if (!state.abilityKey || !abilityKeyValid) {
    state.abilityKey = state.gcd ? GCD_KEY
      : (abilityRows.length ? abilityRows[0].key : null);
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
  const gcdBadge = state.gcd && state.gcd.median != null
    ? `<span class="dps-gcd-badge" title="GCD 利用率 = GCD 占用时长 ÷（窗口时长 − 无敌/无法行动），细粒度时长口径（对齐 xivanalysis）；断档 = 相邻 GCD 间隔 ≥6s，粗粒度事件口径">GCD ${fmtPct(state.gcd.median)}</span>` : "";
  const gcdSub = state.gcd && state.gcd.median != null
    ? (state.gcd.lowest
      ? `中位 · 最低 ${fmtPct(state.gcd.lowest.util_pct)}（${esc(state.gcd.lowest.label)}）`
      : "中位")
    : `${esc(phaseText)} · ${player ? esc(nameWithServer(player.name, player.server)) : ""} · 按每把次数中位降序`;
  const hiddenTotal = Object.values(data.hidden_unknown || {})
    .reduce((sum, n) => sum + Number(n), 0);
  const hiddenNote = hiddenTotal
    ? `<span class="muted sm" title="技能库无法识别、已排除出列表的施法（原始数据仍在）：${
        esc(Object.entries(data.hidden_unknown)
          .map(([k, v]) => `#${k} ×${v}`).join("、"))}">已隐藏未识别 ${fmtNum(hiddenTotal, 0)} 次</span>` : "";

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
            <button class="btn sm" data-dps-casts-sync ${me ? "" : "disabled"}
              title="按把补齐缺失的施法数据（events），进度见顶栏任务胶囊">补施法数据</button>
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
      ${(data.unregistered && data.unregistered.length)
        ? `<div class="dps-unregistered-note">⚠ ${data.unregistered.map((u) =>
            `${esc(u.name)} 有 ${u.fights} 把未登记身份未计入`).join("；")}
            <span class="muted">（当天不在队 / 职业不一致，名册页可核对）</span></div>` : ""}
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
      <div class="panel-head"><h3>技能施法</h3>${gcdBadge}<span class="muted sm">${gcdSub}</span>${hiddenNote}</div>
      <div class="dps-ability-split">
        <div class="dps-abilities">${abilitiesHTML(data)}</div>
        <div class="dps-cast-trend">
          <div class="dps-cast-head"><b data-dps-cast-title>施法次数趋势</b>
            <span class="row" style="gap:6px;align-items:center"><span class="muted sm" data-dps-cast-sub></span>
              <select class="dps-range" data-dps-cast-range aria-label="施法时间范围">
                ${RANGES.map(([v, l]) => `<option value="${v}" ${v === state.castRange ? "selected" : ""}>${l}</option>`).join("")}
              </select></span></div>
          <svg class="dps-cast-chart" viewBox="0 0 560 280" preserveAspectRatio="none"></svg>
          <div class="muted sm dps-cast-foot">${esc(castFootText())}</div>
        </div>
      </div>
      <div class="dps-skill-tip" hidden></div>
    </section>
    ${gapsSectionHTML(phaseText, extrasPending)}
    ${potionSectionHTML(extrasPending)}
  </div>`;
  bind(el, project, me);
  drawTrend(el.querySelector(".dps-trend"), data);
  drawCastChart(el, data);
  bindSkillTips(el);
  const scroller2 = el.querySelector(".dps-abilities");
  if (scroller2 && scrollTop) scroller2.scrollTop = scrollTop;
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

/** GCD 利用率伪行 key：选中后右侧画每把 GCD 利用率散点。 */
const GCD_KEY = "__gcd__";
/** 爆发药伪行 key：选中后画药窗 GCD 数趋势。 */
const POTION_KEY = "__potions__";

function potionRowHTML(data) {
  const p = data.potions;
  if (!p || !p.pulls) return "";
  const items = p.items || [];
  const top = items.length && state.itemMap
    ? state.itemMap.get(Number(items[0].item_id)) : null;
  const icon = top && top.icon_id
    ? `<img class="dps-skill-ico" src="./skill-icons/${top.icon_id}.png" alt="">`
    : '<span class="dps-skill-ico placeholder" aria-hidden="true"></span>';
  const selected = state.abilityKey === POTION_KEY ? " selected" : "";
  const label = top ? `爆发药（${top.name}）` : "爆发药";
  return `<button type="button" class="dps-ability potion${selected}" data-dps-ability-key="${POTION_KEY}">
    ${icon}<b>${esc(label)}</b><span>${fmtNum(p.median, 1)} 瓶/把</span>
    <span class="muted">共 ${fmtNum(p.total)} 瓶</span></button>`;
}

function abilitiesHTML(data) {
  const rows = [];
  if (state.gcd && state.gcd.median != null) {
    const selected = state.abilityKey === GCD_KEY ? " selected" : "";
    rows.push(`<button type="button" class="dps-ability gcd${selected}" data-dps-ability-key="${GCD_KEY}">
      <span class="dps-gcd-ico" aria-hidden="true">G</span><b>GCD 利用率</b>
      <span>${fmtPct(state.gcd.median)}</span><span class="muted">每把</span></button>`);
  }
  if (!data.abilities || !data.abilities.length) {
    rows.push('<div class="empty">该角色暂无已缓存施法数据。</div>');
    return rows.join("");
  }
  const info = skillMap();
  data.abilities.forEach((row) => {
    const meta = info.get(Number(row.action_id)) || {};
    const icon = meta.icon_id
      ? `<img class="dps-skill-ico" src="./skill-icons/${meta.icon_id}.png" alt="">`
      : '<span class="dps-skill-ico placeholder" aria-hidden="true"></span>';
    const selected = state.abilityKey === row.key ? " selected" : "";
    const casts = row.median_casts == null ? "—" : `${fmtNum(row.median_casts, 1)} 次`;
    const share = row.median_share == null ? "—" : fmtPct(row.median_share);
    rows.push(`<button type="button" class="dps-ability${selected}" data-dps-ability-key="${esc(row.key)}">
      ${icon}<b>${esc(abilityDisplayName(row, meta))}</b><span>${casts}</span>
      <span class="muted">${share}</span></button>`);
  });
  const potion = potionRowHTML(data);
  if (potion) rows.push(potion);
  return rows.join("");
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
  if (state.abilityKey === GCD_KEY && state.gcd) {
    return { key: GCD_KEY, name: "GCD 利用率", action_id: null };
  }
  if (state.abilityKey === POTION_KEY && data.potions) {
    return { key: POTION_KEY, name: "爆发药", action_id: null };
  }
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
  if (ability.key === GCD_KEY) { drawGcdChart(el); return; }
  if (ability.key === POTION_KEY && drawPotionWindowChart(el)) return;
  const meta = skillMap().get(Number(ability.action_id)) || {};
  const displayName = abilityDisplayName(ability, meta);
  const pulls = pullsInRange(data, state.castRange);
  const series = pulls.map((pull) => {
    const row = (data.cast_series || []).find((item) => item.fight_id === pull.fight_id);
    if (ability.key === POTION_KEY) {
      const value = row && row.potions != null ? Number(row.potions) : null;
      return value == null ? null : { pull, value };
    }
    const value = row && row.values ? row.values[ability.key] : null;
    return value == null ? null : { pull, value: Number(value) };
  }).filter(Boolean);
  if (title) {
    title.textContent = ability.key === POTION_KEY
      ? "爆发药 · 每把使用次数" : `${displayName} · 每把施法次数`;
  }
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

function castFootText() {
  if (state.abilityKey === GCD_KEY) {
    return state.gcd
      ? "悬停散点显示该把断档明细；红圈 = 最低那把"
      : "";
  }
  if (state.abilityKey === POTION_KEY) return "每个点 = 一次喝药（30s 药窗），纵轴 = 窗内 GCD 数";
  return "";
}

/** GCD 利用率伪行：每把散点 + 中位折线 + 最低把红圈。 */
function drawGcdChart(el) {
  const svg = el.querySelector(".dps-cast-chart");
  const title = el.querySelector("[data-dps-cast-title]");
  const sub = el.querySelector("[data-dps-cast-sub]");
  if (!svg) return;
  const gcd = state.gcd;
  const series = gcd && gcd.series
    ? gcd.series.filter((s) => s && s.util_pct != null)
      .sort((a, b) => Number(a.date) - Number(b.date))
    : [];
  if (title) title.textContent = "GCD 利用率 · 每把（%）";
  if (sub) {
    sub.textContent = gcd && series.length
      ? `${series.length} 把 · 断档 ${gcd.gap_pulls} 把 · 共 ${(Number(gcd.gap_total_ms || 0) / 1000).toFixed(0)}s`
      : "";
  }
  if (!series.length) {
    svg.innerHTML = '<text x="280" y="140" text-anchor="middle" class="dps-empty">暂无 GCD 利用率数据</text>';
    return;
  }
  const W = 560, H = 280, L = 44, R = 14, T = 14, B = 26;
  const pw = W - L - R, ph = H - T - B;
  const values = series.map((s) => Number(s.util_pct));
  let hi = Math.min(100, Math.max(...values) + 2);
  let lo = Math.max(0, Math.min(...values) - 2);
  if (hi - lo < 4) {
    const mid = (hi + lo) / 2;
    hi = Math.min(100, mid + 2);
    lo = Math.max(0, mid - 2);
  }
  const x = (i) => L + (series.length <= 1 ? pw / 2 : (i / (series.length - 1)) * pw);
  const y = (v) => T + (1 - (v - lo) / (hi - lo || 1)) * ph;
  const parts = [];
  for (let i = 0; i <= 3; i += 1) {
    const v = lo + ((hi - lo) * i) / 3;
    const yy = y(v);
    parts.push(`<line x1="${L}" y1="${yy}" x2="${L + pw}" y2="${yy}" class="dps-grid-line"/>`);
    parts.push(`<text x="${L - 7}" y="${yy + 4}" text-anchor="end" class="dps-axis">${v.toFixed(1)}</text>`);
  }
  const minVal = Math.min(...values);
  const minIdx = values.indexOf(minVal);
  const d = series.map((s, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(Number(s.util_pct)).toFixed(1)}`).join(" ");
  parts.push(`<path d="${d}" class="dps-line"/>`);
  series.forEach((s, i) => {
    const isLow = i === minIdx;
    const gapLines = (s.gaps || [])
      .map((g) => `断档 +${fmtClock(g.start_rel_ms)} 起 ${(Number(g.dur_ms) / 1000).toFixed(1)}s`)
      .join("；");
    const tip = `${s.label} · ${Number(s.util_pct).toFixed(1)}%${s.is_kill ? " · 击杀" : ""}`
      + (gapLines ? `\n${gapLines}` : "\n无断档");
    parts.push(`<circle cx="${x(i).toFixed(1)}" cy="${y(Number(s.util_pct)).toFixed(1)}" r="${isLow ? 4.5 : 2.5}"`
      + ` class="dps-dot${isLow ? " lowest" : ""}"><title>${esc(tip)}</title></circle>`);
  });
  const step = Math.max(1, Math.ceil((series.length - 1) / 4));
  for (let i = 0; i < series.length; i += step) {
    parts.push(`<text x="${x(i).toFixed(1)}" y="${H - 8}" text-anchor="middle" class="dps-axis">${esc(fmtDate(series[i].date)).slice(5)}</text>`);
  }
  svg.innerHTML = parts.join("");
}

function potionIdentity() {
  const list = state.potionData && state.potionData.identities
    ? state.potionData.identities : [];
  return list.find((item) => item.identity_key === state.identity) || null;
}

/** 该身份全部药窗（组内 detail + 未分组）平铺。 */
function potionWindowsOf(item) {
  if (!item) return [];
  const rows = [];
  (item.groups || []).forEach((g) => (g.detail || []).forEach((d) => rows.push(d)));
  (item.ungrouped || []).forEach((d) => rows.push(d));
  return rows;
}

/** 逐药窗趋势（右侧图）：按时间排序的药窗 + 所属组标签。 */
function potionWindowRows() {
  const info = potionIdentity();
  if (!info) return [];
  const rows = [];
  (info.groups || []).forEach((g) => (g.detail || []).forEach((d) => rows.push({ ...d, groupLabel: g.label })));
  (info.ungrouped || []).forEach((d) => rows.push({ ...d, groupLabel: "未分组" }));
  return rows.sort((a, b) => (Number(a.date) - Number(b.date)) || (Number(a.t_ms) - Number(b.t_ms)));
}

/** 爆发药伪行：每个药窗一个点，纵轴 = 窗内 GCD 数。有数据返回 true。 */
function drawPotionWindowChart(el) {
  const rows = potionWindowRows();
  if (!rows.length) return false;
  const svg = el.querySelector(".dps-cast-chart");
  const title = el.querySelector("[data-dps-cast-title]");
  const sub = el.querySelector("[data-dps-cast-sub]");
  if (!svg) return true;
  if (title) title.textContent = "爆发药 · 药窗内 GCD 数";
  if (sub) sub.textContent = `${rows.length} 个药窗`;
  const W = 560, H = 280, L = 44, R = 14, T = 14, B = 26;
  const pw = W - L - R, ph = H - T - B;
  const values = rows.map((r) => Number(r.gcd));
  const hi = Math.max(...values, 2) + 1;
  const x = (i) => L + (rows.length <= 1 ? pw / 2 : (i / (rows.length - 1)) * pw);
  const y = (v) => T + (1 - v / (hi || 1)) * ph;
  const parts = [];
  for (let i = 0; i <= 3; i += 1) {
    const v = Math.round((hi * i) / 3);
    const yy = y(v);
    parts.push(`<line x1="${L}" y1="${yy}" x2="${L + pw}" y2="${yy}" class="dps-grid-line"/>`);
    parts.push(`<text x="${L - 7}" y="${yy + 4}" text-anchor="end" class="dps-axis">${v}</text>`);
  }
  const med = median(values);
  if (med != null) parts.push(`<line x1="${L}" y1="${y(med)}" x2="${L + pw}" y2="${y(med)}" class="dps-median"/>`);
  const d = rows.map((r, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(Number(r.gcd)).toFixed(1)}`).join(" ");
  parts.push(`<path d="${d}" class="dps-line"/>`);
  rows.forEach((r, i) => {
    const tip = `${r.label} ${r.groupLabel} +${fmtClock(r.t_ms)} · 药内 ${r.gcd} GCD / ${r.ogcd} 能力技`
      + ` · 威力 ${fmtNum(r.potency)}${r.trunc_ms ? ` · 截断 -${(Number(r.trunc_ms) / 1000).toFixed(0)}s` : ""}`;
    parts.push(`<circle cx="${x(i).toFixed(1)}" cy="${y(Number(r.gcd)).toFixed(1)}" r="2.5" class="dps-dot"><title>${esc(tip)}</title></circle>`);
  });
  svg.innerHTML = parts.join("");
  return true;
}

// ---------------------------------------------------------------------------
// 断档对比（15s 桶热图）
// ---------------------------------------------------------------------------

function gapsSectionHTML(phaseText, pending = false) {
  const head = `<div class="panel-head"><h3>断档对比 · ${esc(phaseText)}</h3>
    <span class="muted sm">每格 = 该玩家在该 15 秒里出现 ≥6s GCD 断档的把数 · 出勤把数做分母 · 该阶段 ≥5 把才显示</span></div>`;
  const gaps = state.gaps;
  if (pending && !gaps) {
    return `<section class="card dps-gaps-card">${head}<div class="empty">断档对比加载中…</div></section>`;
  }
  if (!gaps || !gaps.rows || !gaps.rows.length || !gaps.players || !gaps.players.length) {
    return `<section class="card dps-gaps-card">${head}<div class="empty">该阶段把数不足（≥5 把）或暂无断档数据。</div></section>`;
  }
  const players = gaps.players;
  const alerts = gaps.alerts || [];
  const alertCells = new Set(alerts.map((a) => `${a.identity_key}:${a.bucket}`));
  const alertLine = alerts.length ? `<div class="dps-gaps-alerts">${alerts.map((a) => {
    const from = Number(a.bucket) * 15;
    const to = from + 15;
    const absText = a.abs_label ? `（副本 ${esc(a.abs_label)} 起）` : "";
    return `<div class="dps-gaps-alert"><span class="badge warn">提醒</span>
      <span><b>${esc(a.name)}（${esc(a.position || "?")}）</b> 在 ${esc(phaseText)}开始后 ${from}~${to} 秒${absText}`
      + ` 有 ${a.own}/${a.attended} 把断档，同段队友中位 ${a.mates_median} 把——疑似个人循环或该机制处理</span></div>`;
  }).join("")}</div>` : "";
  const grid = [`<div class="dps-gaps-grid" style="grid-template-columns: 86px repeat(${players.length}, minmax(0,1fr))">`,
    `<span class="dps-gaps-corner muted sm">${esc(phaseText)}内 / 副本</span>`];
  players.forEach((p) => {
    grid.push(`<span class="dps-gaps-head"><b>${esc(p.position || "?")}</b><small>${esc(p.name)}</small></span>`);
  });
  gaps.rows.forEach((row) => {
    const mech = row.is_mechanism ? " mech" : "";
    const absLine = row.abs_label
      ? `<small class="dps-gaps-abs" title="副本绝对时间（进本起算），对照外部 boss 时间轴">${esc(row.abs_label)}</small>` : "";
    grid.push(`<span class="dps-gaps-label${mech}">${esc(row.label)}${absLine}`
      + `${row.is_mechanism ? '<i class="dps-gaps-mech" title="机制行：全团集体断档，仅参考不提醒">◆</i>' : ""}</span>`);
    players.forEach((p) => {
      const count = Number(row.counts ? row.counts[p.identity_key] : 0) || 0;
      const attended = Math.max(1, Number(p.attended) || 0);
      const alpha = (0.16 + 0.7 * Math.min(1, count / attended)).toFixed(2);
      const alert = alertCells.has(`${p.identity_key}:${row.bucket}`);
      const style = count > 0 ? ` style="--gaps-a:${alpha}"` : "";
      grid.push(`<span class="dps-gaps-cell${count > 0 ? " on" : ""}${alert ? " alert" : ""}${row.is_mechanism ? " mech" : ""}"${style}`
        + ` title="${esc(p.name)} ${esc(row.label)}：${count}/${attended} 把断档">${count > 0 ? count : ""}</span>`);
    });
  });
  grid.push("</div>");
  const legend = `<div class="dps-gaps-legend muted sm">
    <span><i class="dps-gaps-swatch"></i>颜色越深 = 断档把数越多</span>
    <span><i class="dps-gaps-swatch alert"></i>黄框 = 个人断档集中（本人 ≥3 把且队友中位 ≤1，触发提醒）</span>
    <span>◆ 机制行 = 全团集体断档，仅参考不提醒</span></div>`;
  return `<section class="card dps-gaps-card">${head}${alertLine}${grid.join("")}${legend}</section>`;
}

// ---------------------------------------------------------------------------
// 爆发药（战斗级）
// ---------------------------------------------------------------------------

function panelSkillMeta(aid) {
  const level = state.data && state.data.duty_level;
  const row = (state.skills[level] || []).find((r) => Number(r.action_id) === Number(aid));
  if (row) {
    const cat = Number(row.action_category) || 0;
    return {
      name: row.name, icon_id: row.icon_id || 0,
      kind: cat === 2 || cat === 3 ? "gcd" : cat === 4 ? "ogcd" : null,
    };
  }
  // 事件流里道具 guid = item_id + 1000000（与后端 potion_info 同口径），两种都试。
  const item = state.itemMap
    ? (state.itemMap.get(Number(aid)) || state.itemMap.get(Number(aid) - 1000000))
    : null;
  if (item) return { name: item.name, icon_id: item.icon_id || 0, kind: "ogcd" };
  return { name: `#${aid}`, icon_id: 0, kind: null };
}

function icoHTML(aid, sm, size) {
  const meta = (sm && sm[aid]) || panelSkillMeta(aid);
  const title = esc(meta.name || `#${aid}`);
  if (meta.icon_id) {
    return `<img class="dps-axis-ico ${size}" src="./skill-icons/${meta.icon_id}.png" alt="" title="${title}">`;
  }
  return `<span class="dps-axis-ico ${size} placeholder" title="${title}"></span>`;
}

function sameSeq(a, b) {
  if (!a || !b || a.length !== b.length) return false;
  return a.every((v, i) => Number(v) === Number(b[i]));
}

/** 紧凑轴条（xivanalysis 式）：GCD 大图标，两个 GCD 之间固定 2 个能力技空位（单个居中）。 */
function axisStripHTML(sequence, sm, potionIcon, truncMs) {
  const parts = [];
  if (potionIcon) {
    parts.push(`<img class="dps-axis-ico potion" src="./skill-icons/${potionIcon}.png" alt="" title="爆发药">`);
  }
  let pending = [];
  const flush = () => {
    if (!pending.length) return;
    const slots = pending.slice(0, 2);
    parts.push(`<span class="dps-axis-ogcd n${slots.length}">${slots.map((a) => icoHTML(a, sm, "sm")).join("")}</span>`);
    pending = [];
  };
  (sequence || []).forEach((aid) => {
    const kind = ((sm && sm[aid]) || panelSkillMeta(aid)).kind;
    if (kind === "gcd") {
      flush();
      parts.push(icoHTML(aid, sm, "lg"));
    } else {
      pending.push(aid);
    }
  });
  flush();
  if (Number(truncMs) > 0) {
    parts.push(`<span class="dps-axis-trunc">截断 -${(Number(truncMs) / 1000).toFixed(0)}s</span>`);
  }
  return `<div class="dps-axis-strip">${parts.join("")}</div>`;
}

/** 轴下方统计行：GCD 技能 ×N 依次列出，能力技归为一组。 */
function axisCountsHTML(sequence, sm) {
  const order = [];
  const counts = new Map();
  (sequence || []).forEach((aid) => {
    const key = Number(aid);
    if (!counts.has(key)) { counts.set(key, 0); order.push(key); }
    counts.set(key, counts.get(key) + 1);
  });
  const gcdParts = [];
  const ogcdParts = [];
  order.forEach((aid) => {
    const meta = (sm && sm[aid]) || panelSkillMeta(aid);
    const text = `${esc(meta.name || `#${aid}`)}×${counts.get(aid)}`;
    if (meta.kind === "gcd") gcdParts.push(text);
    else ogcdParts.push(text);
  });
  const bits = gcdParts.join(" · ");
  const ogcdText = ogcdParts.length ? `能力技 ${ogcdParts.join(" · ")}` : "";
  return [bits, ogcdText].filter(Boolean).join("　");
}

function detailOf(group, entry) {
  if (!entry) return null;
  return (group.detail || []).find((d) => Number(d.fight_id) === Number(entry.fight_id)) || null;
}

function axisCardHTML(opts) {
  return `<div class="dps-axis-card">
    <div class="dps-axis-card-head"><b>${esc(opts.title)}</b><span class="muted sm">${opts.value || ""}</span></div>
    <div class="dps-axis-card-sub muted sm">${opts.sub || ""}</div>
    ${axisStripHTML(opts.sequence, opts.sm, opts.potionIcon, opts.truncMs)}
    <div class="dps-axis-counts muted">${axisCountsHTML(opts.sequence, opts.sm) || ""}</div>
  </div>`;
}

function axisCompareHTML(group) {
  const sm = group.skill_map || {};
  const modal = group.modal || {};
  const potionIcon = (() => {
    const match = (group.detail || []).find((d) => sameSeq(d.sequence, modal.sequence));
    const pid = match ? match.potion_id
      : (group.detail && group.detail[0] ? group.detail[0].potion_id : 0);
    const meta = pid ? ((sm && sm[pid]) || panelSkillMeta(pid)) : null;
    return meta && meta.icon_id ? meta.icon_id : 0;
  })();
  const cards = [];
  cards.push(axisCardHTML({
    title: "众数轴", value: modal.agree != null ? `${modal.agree}/${modal.of} 把一致` : "—",
    sub: `完整施法序列口径 · 基准威力 ${fmtNum(modal.potency)}`,
    sequence: modal.sequence || [], sm, potionIcon, truncMs: 0,
  }));
  ["best", "worst"].forEach((which) => {
    const entry = group[which];
    if (!entry) return;
    const d = detailOf(group, entry) || entry;
    const label = which === "best" ? "组内基准威力最高" : "组内基准威力最低";
    const cardsub = `${label} · 药内 ${d.gcd} GCD + ${d.ogcd} 能力技`
      + `${Number(d.trunc_ms) > 0 ? ` · 窗口被截 ${(Number(d.trunc_ms) / 1000).toFixed(0)}s` : " · 未截断"}`;
    cards.push(axisCardHTML({
      title: `${which === "best" ? "最好" : "最坏"} · ${fmtNum(entry.potency)}`,
      value: esc(entry.label || ""), sub: cardsub,
      sequence: entry.sequence || [], sm, potionIcon, truncMs: d.trunc_ms,
    }));
  });
  return `<div class="dps-axis-box"><div class="dps-axis-box-head muted sm">
    参照轴对比 · xivanalysis 式紧凑轴条 · GCD 大图标 · 两个 GCD 间固定 2 个能力技空位（单个居中）</div>
    ${cards.join("")}</div>`;
}

function potionDetailList(detail, group) {
  if (!detail || !detail.length) return "";
  const modalSeq = group && group.modal ? group.modal.sequence : null;
  const sm = (group && group.skill_map) || null;
  const rows = detail.map((d, i) => {
    const matchText = modalSeq
      ? (d.modal_match ? "与众数轴一致" : "与众数轴不一致") : "";
    const t = `P${d.phase} +${fmtClock(d.t_ms)}`;
    const trunc = Number(d.trunc_ms) > 0 ? `-${(Number(d.trunc_ms) / 1000).toFixed(0)}s` : "—";
    const potMeta = d.potion_id ? ((sm && sm[d.potion_id]) || panelSkillMeta(d.potion_id)) : null;
    return `<div class="dps-pot-win" data-dps-win="${i}">
      <button type="button" class="dps-pot-win-row" data-dps-win-toggle>
        <span class="dps-pot-win-label">${esc(d.label)}</span>
        <span class="${d.is_kill ? "dps-kill" : "dps-wipe"}">${d.is_kill ? "击杀" : "未过本"}</span>
        <span>${esc(t)}</span>
        <span>${fmtNum(d.gcd)} / ${fmtNum(d.ogcd)}</span>
        <span>${fmtNum(d.potency)}</span><span>${trunc}</span>
        <span class="dps-pot-win-caret" aria-hidden="true">▸</span>
      </button>
      <div class="dps-pot-win-body" hidden>
        <div class="muted sm">${matchText ? `该把药窗 · ${matchText}` : "该把药窗"}</div>
        ${axisStripHTML(d.sequence, sm, potMeta && potMeta.icon_id ? potMeta.icon_id : 0, d.trunc_ms)}
      </div>
    </div>`;
  }).join("");
  return `<div class="dps-pot-wins"><div class="dps-pot-wins-head muted sm">
    <span>把</span><span>结果</span><span>喝药时刻</span><span>GCD/能力技</span><span>基准威力</span><span>截断</span><span></span></div>
    ${rows}</div>`;
}

function potionSummaryTable(pd) {
  const rows = pd.identities.map((item) => {
    const wins = potionWindowsOf(item);
    const trunc = wins.filter((w) => Number(w.trunc_ms) > 0).length;
    const sel = item.identity_key === state.identity ? " selected" : "";
    const phaseBits = Object.entries(item.phase_counts || {})
      .sort(([a], [b]) => String(a).localeCompare(String(b)))
      .map(([p, n]) => `${esc(p)}×${n}`).join(" · ");
    const gcdMed = wins.length ? median(wins.map((w) => Number(w.gcd))) : null;
    const ogcdMed = wins.length ? median(wins.map((w) => Number(w.ogcd))) : null;
    return `<tr class="dps-pot-row${sel}" data-dps-potion-identity="${esc(item.identity_key)}">
      <td><b>${esc(item.name)}</b><span class="muted sm"> ${esc(item.position || "")}${item.job ? ` · ${esc(jobInfo(item.job).full)}` : ""}</span></td>
      <td>${item.potion_pulls}/${item.attended}</td>
      <td>${item.avg_bottles != null ? `${fmtNum(item.avg_bottles, 1)}（${fmtNum(item.bottles)} 瓶）` : "—"}</td>
      <td>${phaseBits || "—"}</td>
      <td>${gcdMed != null ? fmtNum(gcdMed, 1) : "—"}</td>
      <td>${ogcdMed != null ? fmtNum(ogcdMed, 1) : "—"}</td>
      <td>${trunc || "—"}</td></tr>`;
  }).join("");
  return `<div class="dps-pot-table-wrap"><table class="dps-pot-table">
    <thead><tr><th>身份</th><th>喝药把数</th><th>均瓶/把</th><th>瓶落 P</th><th>药内 GCD 中位</th><th>能力技中位</th><th>截断把数</th></tr></thead>
    <tbody>${rows}</tbody></table></div>`;
}

function potionIdentityBlock() {
  const item = potionIdentity();
  if (!item) {
    return '<div class="empty">点上方表格一行，查看该身份的参照轴对比与逐把药窗。</div>';
  }
  const groups = item.groups || [];
  const ungrouped = item.ungrouped || [];
  const totalChips = groups.length + (ungrouped.length ? 1 : 0);
  let sel = Number(state.potionGroupSel[state.identity] || 0);
  if (!(sel >= 0 && sel < Math.max(1, totalChips))) sel = 0;
  const chips = groups.map((g, i) => `<button type="button" class="dps-pot-chip${sel === i ? " active" : ""}" data-dps-pgroup="${i}">${esc(g.label)} 组 · ${g.windows} 把</button>`).join("")
    + (ungrouped.length
      ? `<button type="button" class="dps-pot-chip${sel === groups.length ? " active" : ""}" data-dps-pgroup="${groups.length}">未分组 · ${ungrouped.length} 把（样本不足，仅列表）</button>`
      : "");
  let body;
  if (sel < groups.length) {
    body = axisCompareHTML(groups[sel]) + potionDetailList(groups[sel].detail, groups[sel]);
  } else {
    body = potionDetailList(ungrouped, null);
  }
  return `<div class="dps-pot-detail">
    <div class="dps-pot-head"><b>${esc(item.name)}</b>
      <span class="muted sm">${esc(item.position || "")} · ${item.potion_pulls}/${item.attended} 把喝药 · 共 ${item.bottles} 瓶</span></div>
    ${chips ? `<div class="dps-pot-chips">${chips}</div>` : '<div class="muted sm">喝药把数不足（≥3 把才排名），仅列表展示。</div>'}
    ${body}</div>`;
}

function potionSectionHTML(pending = false) {
  const head = `<div class="panel-head"><h3>爆发药（战斗级）</h3>
    <span class="muted sm">按喝药时刻自动分组 · 间隔 >20s 切组 · 组内 ≥3 把才排名 · 仅统计阶段缓存齐全的把</span></div>`;
  const pd = state.potionData;
  if (pending && !pd) {
    return `<section class="card dps-potion-card">${head}<div class="empty">爆发药数据加载中…</div></section>`;
  }
  if (!pd || !pd.identities || !pd.identities.length) {
    return `<section class="card dps-potion-card">${head}<div class="empty">暂无可分析的爆发药数据；需要 v4 施法缓存覆盖完整战斗。</div></section>`;
  }
  return `<section class="card dps-potion-card">${head}
    ${potionSummaryTable(pd)}
    ${potionIdentityBlock()}
    <div class="muted sm dps-potion-note">口径：威力 = 基准威力合计，不含暴击/直击/连击/团辅增伤（同组同职业对比自洽）·
    众数轴 = 完整施法序列出现次数最多的药窗轴（技能顺序一致才算同一轴）· 截断 = 喝药起 30s 窗口未打满
    （战斗结束/灭团/阶段强制停机），截断把不参与最好/最坏排名 · 未分组样本不参与排名，仅列表展示</div>
  </section>`;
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
    const key = node.dataset.dpsAbilityKey;
    if (key === POTION_KEY) {
      const showPotion = () => {
        const p = (state.data && state.data.potions) || null;
        if (!p) return;
        const breakdown = (p.items || []).map((item) => {
          const meta = state.itemMap ? state.itemMap.get(Number(item.item_id)) : null;
          return `${esc(meta ? meta.name : `#${item.item_id}`)} × ${fmtNum(item.casts)}`;
        }).join("<br>");
        // 逐把明细只保留最近 10 把：全部平铺会让悬浮窗超出屏幕。
        const pullRows = (state.data.cast_series || [])
          .filter((row) => row && row.potions != null);
        const shown = pullRows.slice(-10);
        const perPull = shown
          .map((row) => `${esc(fmtDate(row.date))}：${fmtNum(row.potions)} 瓶`).join("<br>")
          + (pullRows.length > shown.length
            ? `<br><span class="muted">… 仅显示最近 ${shown.length} 把，共 ${pullRows.length} 把</span>` : "");
        tip.innerHTML = `<div class="dps-skill-tip-head"><div><b>爆发药</b>
            <span>道具不计入技能循环占比</span></div></div>
          <div class="dps-skill-tip-meta">中位 ${fmtNum(p.median, 1)} 瓶/把 · 共 ${fmtNum(p.total)} 瓶（${p.pulls} 把）</div>
          <p>${breakdown || "本地道具库暂无明细。"}</p>
          <div class="dps-skill-tip-foot">${perPull || ""}</div>`;
        tip.hidden = false;
        const rect = node.getBoundingClientRect();
        const tipHeight = Math.max(120, tip.offsetHeight || 240);
        const below = rect.bottom + 8;
        const above = rect.top - tipHeight - 8;
        const top = (below + tipHeight <= window.innerHeight - 8 || above < 8) ? below : above;
        tip.style.left = `${Math.min(window.innerWidth - 400, Math.max(8, rect.left))}px`;
        tip.style.top = `${Math.max(8, Math.min(window.innerHeight - tipHeight - 8, top))}px`;
      };
      node.onmouseenter = showPotion;
      node.onmousemove = showPotion;
      node.onmouseleave = () => { tip.hidden = true; };
      node.onfocus = showPotion;
      node.onblur = () => { tip.hidden = true; };
      return;
    }
    const row = (state.data.abilities || []).find((item) => item.key === key);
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

/** 点击后即时反馈：立刻按当前 state 刷新左侧高亮，右侧图表区盖「加载中」遮罩，再发起加载。
 *  加载完成 render 会重建 DOM，遮罩随之消失；失败时 load 会用错误页替换整页，也不会残留。 */
function feedbackAndLoad(el, project, me) {
  el.querySelectorAll("[data-dps-identity]").forEach((b) =>
    b.classList.toggle("selected", b.dataset.dpsIdentity === state.identity));
  el.querySelectorAll("[data-dps-phase]").forEach((b) =>
    b.classList.toggle("active", Number(b.dataset.dpsPhase) === state.phase));
  el.querySelectorAll("[data-dps-metric]").forEach((b) =>
    b.classList.toggle("active", b.dataset.dpsMetric === state.metric));
  el.querySelectorAll(".dps-trend-wrap, .dps-ability-split, .dps-cast-trend, .dps-gaps-card, .dps-potion-card")
    .forEach((node) => node.classList.add("dps-loading"));
  return load(el, project, me);
}

function bind(el, project, me) {
  el.querySelectorAll("[data-dps-phase]").forEach((btn) => {
    btn.onclick = async () => {
      state.phase = Number(btn.dataset.dpsPhase);
      state.identity = null;
      state.abilityKey = null;
      state.searchError = "";
      state.searchText = "";
      await feedbackAndLoad(el, project, me);
    };
  });
  el.querySelectorAll("[data-dps-metric]").forEach((btn) => {
    btn.onclick = async () => {
      state.metric = btn.dataset.dpsMetric;
      state.abilityKey = null;
      await feedbackAndLoad(el, project, me);
    };
  });
  el.querySelectorAll("[data-dps-identity]").forEach((btn) => {
    btn.onclick = async () => {
      state.identity = btn.dataset.dpsIdentity;
      state.abilityKey = null;
      state.searchError = "";
      state.searchText = "";
      await feedbackAndLoad(el, project, me);
    };
  });
  el.querySelectorAll("[data-dps-ability-key]").forEach((node) => {
    node.onclick = () => {
      state.abilityKey = node.dataset.dpsAbilityKey;
      render(el, project, me);
    };
  });
  el.querySelectorAll("[data-dps-potion-identity]").forEach((row) => {
    row.onclick = async () => {
      state.identity = row.dataset.dpsPotionIdentity;
      state.abilityKey = null;
      state.searchError = "";
      state.searchText = "";
      await feedbackAndLoad(el, project, me);
    };
  });
  el.querySelectorAll("[data-dps-pgroup]").forEach((chip) => {
    chip.onclick = () => {
      state.potionGroupSel[state.identity] = Number(chip.dataset.dpsPgroup) || 0;
      render(el, project, me);
    };
  });
  el.querySelectorAll("[data-dps-win-toggle]").forEach((btn) => {
    btn.onclick = () => {
      const body = btn.parentElement.querySelector(".dps-pot-win-body");
      if (body) body.hidden = !body.hidden;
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
    await feedbackAndLoad(el, project, me);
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
  const castsSync = el.querySelector("[data-dps-casts-sync]");
  if (castsSync) castsSync.onclick = async () => {
    if (!me) return;
    castsSync.disabled = true;
    try {
      const result = await api.post(`/projects/${project.id}/dps/casts`, {
        limit: state.syncLimit,
      });
      if (result.job) {
        toast(`施法补拉任务已启动：${result.job.id}（进度见顶栏任务胶囊）`);
        window.ffxivspRefreshJobs?.();
        await waitJob(project.id, result.job.id, el, project, me);
      } else {
        toast(result.message || "没有需要补拉的施法数据");
      }
    } catch (error) { toast(error.message, true); }
    finally { castsSync.disabled = false; }
  };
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
  state.potionData = null;
  await load(el, project, me);
}
