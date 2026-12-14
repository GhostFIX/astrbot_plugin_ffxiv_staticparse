import {
  esc, fmtDateFull, fmtMonthDay, fmtTime, heatColor, killColor,
} from "./ui.js";

/** 总进度 % = 100 - fightPercentage；击杀恒为 100；缺失返回 null。 */
function totalProgress(fight) {
  if (!fight) return null;
  if (fight.is_kill) return 100;
  const raw = Number(fight.fight_pct);
  if (fight.fight_pct == null || !Number.isFinite(raw)) return null;
  return clampPct(100 - raw);
}

/**
 * beta4 分阶段进度%：针对目标阶段 P 计算——
 * - 已进入下一阶段或击杀 = 100%；
 * - 当前停在 P = 100 - bossPercentage；
 * - 还没到达 P（更早阶段 / 无阶段数据）= 无数据；
 * 全站（散点、tooltip）共用这一处口径。
 */
export function phaseProgressPct(fight, phase) {
  if (!fight) return null;
  let target = Math.floor(Number(phase));
  if (!Number.isFinite(target)) target = phaseIndexFromLabel(phase);
  if (!Number.isFinite(target) || target <= 0) return null;
  if (fight.is_kill) return 100;
  const reached = fightPhaseIndex(fight);
  if (reached == null) return null;
  if (reached > target) return 100;
  if (reached < target) return null;
  const raw = Number(fight.boss_pct);
  if (fight.boss_pct == null || !Number.isFinite(raw)) return null;
  return clampPct(100 - raw);
}

function clampPct(value) {
  return Math.max(0, Math.min(100, value));
}

/**
 * 阶段标签：0.1.9 起优先用后端 canonical `phase_label`（已过滤 FFLogs intermission，
 * 例如 `P1: Living Liquid`），旧报告没有元数据时回退 `P{last_phase}`。
 */
export function fightPhaseLabel(fight) {
  if (!fight) return "—";
  if (fight.phase_label) return fight.phase_label;
  if (Number(fight.last_phase) > 0) return `P${fight.last_phase}`;
  return fight.phase || "全程";
}

/** 热力图列头只显示 P1..P4；完整 canonical 名称放在 th title。 */
function phaseColumnLabel(label) {
  const match = /^P(\d+)/.exec(String(label || ""));
  return match ? `P${match[1]}` : (label || "—");
}

/** 战斗最远 canonical 阶段号（1-based）；旧数据从 `P{n}` 标签兜底。 */
function fightPhaseIndex(fight) {
  const raw = Number(fight && fight.last_phase);
  if (Number.isFinite(raw) && raw > 0) return Math.floor(raw);
  const match = /^P(\d+)/.exec(String(fightPhaseLabel(fight) || ""));
  return match ? Number(match[1]) : null;
}

/** 下拉框里的阶段标签（如 `P3: ...`）→ 阶段号；无编号返回 null。 */
function phaseIndexFromLabel(label) {
  const match = /^P(\d+)/.exec(String(label || ""));
  return match ? Number(match[1]) : null;
}

/**
 * canonical 阶段列：优先用 `/phases` 的 `phase_label`（已过滤 intermission，含最后一阶段），
 * 再用每场战斗自己的 label / last_phase 补齐。绝不按 phaseTransitions 的长度推断。
 */
export function phaseColumns(fights, phases = [], phaseCount = 0) {
  const labels = new Map();
  (phases || []).forEach((row, position) => {
    if (typeof row === "string") {
      if (row.trim()) labels.set(position + 1, row.trim());
      return;
    }
    const index = Math.floor(Number(row && (row.phase ?? row.index)));
    if (!Number.isFinite(index) || index <= 0) return;
    labels.set(index, String(row.phase_label || row.label || `P${index}`));
  });
  let max = Math.max(0, Math.floor(Number(phaseCount) || 0));
  for (const index of labels.keys()) max = Math.max(max, index);
  for (const fight of fights || []) {
    const index = fightPhaseIndex(fight);
    if (index && index > max) max = index;
  }
  const columns = [];
  for (let index = 1; index <= max; index += 1) {
    columns.push({ phase: index, label: labels.get(index) || `P${index}` });
  }
  return columns;
}

const X_LABEL_FULL_PX = 64;
const X_LABEL_SHORT_PX = 44;
const X_LABEL_ROTATE_PX = 30;

/**
 * 分类日期轴的标签计划：只有「有战斗记录的日期」参与，日期等距排列。
 * - 放得下时显示全部标签；
 * - 放不下时按 N 天抽稀，且永远保留最后一天（最新战斗日期）；
 * - 仍太密时改用 M-DD 短标签，极窄时旋转 -30°；保证标签间距不小于字宽。
 */
export function dateLabelPlan(dayCount, plotWidth) {
  const count = Math.max(0, Math.floor(Number(dayCount) || 0));
  const width = Math.max(1, Number(plotWidth) || 1);
  if (!count) return { indices: [], short: false, rotate: false, step: 1, minGapPx: 0 };
  if (count === 1) return { indices: [0], short: false, rotate: false, step: 1, minGapPx: 0 };
  const capacity = (unit) => Math.max(2, Math.floor(width / unit) + 1);
  const fullCapacity = capacity(X_LABEL_FULL_PX);
  let short = count > fullCapacity;
  let limit = Math.min(count, short ? capacity(X_LABEL_SHORT_PX) : fullCapacity);
  let rotate = width / Math.max(1, limit - 1) < X_LABEL_ROTATE_PX;
  if (rotate && !short) {
    short = true;
    limit = Math.min(count, capacity(X_LABEL_SHORT_PX));
    rotate = width / Math.max(1, limit - 1) < X_LABEL_ROTATE_PX;
  }
  if (limit >= count) {
    return {
      indices: Array.from({ length: count }, (_, index) => index),
      short, rotate, step: 1, minGapPx: width / (count - 1),
    };
  }
  const step = Math.max(1, Math.ceil((count - 1) / (limit - 1)));
  const indices = [];
  for (let index = 0; index < count - 1; index += step) indices.push(index);
  const last = count - 1;
  if (indices[indices.length - 1] !== last) {
    // 最后一天和上一个标签的间距不足一个 step 时丢掉上一个，避免文字重叠。
    if (last - indices[indices.length - 1] < step) indices.pop();
    indices.push(last);
  }
  return { indices, short, rotate, step, minGapPx: (step * width) / (count - 1) };
}

function pctText(value, digits = 0) {
  if (value == null || !Number.isFinite(Number(value))) return "—";
  return `${Number(value).toFixed(digits)}%`;
}

function median(values) {
  if (!values.length) return 0;
  const sorted = [...values].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
}

/** 本地日期键：按浏览器时区把战斗归到同一天。 */
function localDayKey(ms) {
  const date = new Date(ms);
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

/**
 * 7 把移动中位（按天采样）：同一天只输出一个点。
 * 取「截至当天最后一把」的最近 7 把（含当天最后一把）的中位数；
 * x 用当天在分类日期轴上的等距位置，和散点 / 趋势线共用同一坐标系。
 */
function dailyMedianPoints(points, dayIndexByKey, x, y) {
  const buckets = [];
  for (let index = 0; index < points.length; index += 1) {
    const point = points[index];
    const key = localDayKey(point.fight.start_at);
    const last = buckets[buckets.length - 1];
    if (!last || last.key !== key) {
      buckets.push({ key, end: index, count: 1 });
    } else {
      last.end = index;
      last.count += 1;
    }
  }
  return buckets.map((bucket) => {
    const window = points.slice(Math.max(0, bucket.end - 6), bucket.end + 1).map((item) => item.value);
    const value = median(window);
    const dayIndex = dayIndexByKey.get(bucket.key);
    return {
      key: bucket.key, value, count: bucket.count,
      cx: x(dayIndex), cy: y(value),
    };
  }).filter((sample) => Number.isFinite(sample.cx));
}

/**
 * 单调三次 Hermite（Fritsch–Carlson）转 SVG 三次贝塞尔：
 * 每个采样点只出现一次，控制点 x 落在相邻采样点之间，不会产生重复 x 的竖直跳变。
 */
function smoothPath(samples) {
  if (samples.length < 2) return "";
  const xs = samples.map((sample) => sample.cx);
  const ys = samples.map((sample) => sample.cy);
  const count = xs.length;
  const widths = [];
  const slopes = [];
  for (let index = 0; index < count - 1; index += 1) {
    const dx = xs[index + 1] - xs[index];
    widths.push(dx);
    slopes.push(dx > 0 ? (ys[index + 1] - ys[index]) / dx : 0);
  }
  const tangents = new Array(count);
  tangents[0] = slopes[0];
  tangents[count - 1] = slopes[count - 2];
  for (let index = 1; index < count - 1; index += 1) {
    const before = slopes[index - 1];
    const after = slopes[index];
    if (before * after <= 0) {
      tangents[index] = 0;
    } else {
      const limit = 3 * Math.min(Math.abs(before), Math.abs(after));
      const slope = (before + after) / 2;
      tangents[index] = Math.sign(slope) * Math.min(Math.abs(slope), limit);
    }
  }
  const round = (value) => value.toFixed(1);
  let d = `M${round(xs[0])},${round(ys[0])}`;
  for (let index = 0; index < count - 1; index += 1) {
    const third = widths[index] / 3;
    const c1x = xs[index] + third;
    const c1y = ys[index] + tangents[index] * third;
    const c2x = xs[index + 1] - third;
    const c2y = ys[index + 1] - tangents[index + 1] * third;
    d += ` C${round(c1x)},${round(c1y)} ${round(c2x)},${round(c2y)} ${round(xs[index + 1])},${round(ys[index + 1])}`;
  }
  return d;
}

/**
 * Theil–Sen 稳健趋势：所有两两斜率的中位数 + 残差中位数作为截距。
 * x 用分类日期轴上的「第几天」（同一天多把时 dx = 0 跳过），与散点坐标一致。
 */
function theilSenPath(points, x, y) {
  if (points.length < 2) return "";
  const slopes = [];
  for (let i = 0; i < points.length; i += 1) {
    for (let j = i + 1; j < points.length; j += 1) {
      const dx = points[j].dayIndex - points[i].dayIndex;
      if (dx > 0) slopes.push((points[j].value - points[i].value) / dx);
    }
  }
  if (!slopes.length) return "";
  const slope = median(slopes);
  const intercept = median(points.map((point) => point.value - slope * point.dayIndex));
  const first = Math.min(...points.map((point) => point.dayIndex));
  const last = Math.max(...points.map((point) => point.dayIndex));
  if (last <= first) return "";
  const y0 = y(slope * first + intercept);
  const y1 = y(slope * last + intercept);
  return `M${x(first).toFixed(1)},${y0.toFixed(1)} L${x(last).toFixed(1)},${y1.toFixed(1)}`;
}

const HEATMAP_WEEK_THRESHOLD = 21;

/** 本地自然周起点（周一 00:00）；和 fmtDateFull 的天桶一样按浏览器时区。 */
function weekStartOf(ms) {
  const date = new Date(ms);
  date.setHours(0, 0, 0, 0);
  date.setDate(date.getDate() - ((date.getDay() + 6) % 7)); // 周一 = 0 … 周日 = 6
  return date.getTime();
}

/**
 * 天桶 → 自然周桶（周一~周日）：只改分组，不改格子口径。
 * 阶段计数 / 把数 / 击杀求和，最远总进度取最大。
 */
function groupHeatDaysByWeek(dayRows) {
  const buckets = new Map();
  for (const day of dayRows) {
    const start = weekStartOf(day.ts);
    let bucket = buckets.get(start);
    if (!bucket) {
      const end = new Date(start);
      end.setDate(end.getDate() + 6);
      end.setHours(0, 0, 0, 0);
      bucket = {
        key: fmtDateFull(start), ts: start, weekStart: start, weekEnd: end.getTime(),
        counts: {}, kills: 0, pulls: 0, best: null, activeDays: 0,
      };
      buckets.set(start, bucket);
    }
    bucket.activeDays += 1;
    bucket.pulls += day.pulls;
    bucket.kills += day.kills;
    for (const [phase, count] of Object.entries(day.counts)) {
      bucket.counts[phase] = (bucket.counts[phase] || 0) + count;
    }
    if (day.best != null && (bucket.best == null || day.best > bucket.best)) bucket.best = day.best;
  }
  return [...buckets.values()].sort((a, b) => a.weekStart - b.weekStart);
}

/**
 * 日期 × canonical 阶段热力图（转置版）：
 * - 列 = 有战斗记录的日期（x 轴，底部标签）；行 = 击杀 + Pn，最高阶段在最上、击杀行更在其上；
 * - 格子 = 当天「停在该阶段」的把数（未通过该阶段，不含击杀），橙色 heatColor；
 *   击杀行数字 = 当天击杀次数，绿色 killColor；不再有单独的击杀列；
 * - 表头两行 = 每列把数 / 每列最远总进度（表头不带百分号）；
 * - 不同战斗日 >14 时按自然周（周一~周日）压缩为 7 天/列，仅改分组，格子仍是 16×16；
 * - 阶段行来自后端 `/phases` 的 canonical `phase_label`（含最后一阶段），
 *   不会因为最后一阶段只有击杀就缺列。
 */
export function heatmapHTML(fights, { phases = [], phaseCount = 0, compressed = false, dayWindow = 0 } = {}) {
  if (!fights || !fights.length) return `<div class="empty">还没有导入日志</div>`;
  let phaseCols = phaseColumns(fights, phases, phaseCount);
  // 极端旧数据：连 last_phase / 标签都没有时至少保留 P1（所有战斗都到达过 P1）。
  if (!phaseCols.length) phaseCols = [{ phase: 1, label: "P1" }];
  const maxPhase = phaseCols[phaseCols.length - 1].phase;
  const days = new Map();

  for (const f of fights) {
    if (!f || !Number.isFinite(Number(f.start_at))) continue;
    const key = fmtDateFull(f.start_at);
    if (!days.has(key)) days.set(key, { key, ts: f.start_at, counts: {}, kills: 0, pulls: 0, best: null });
    const day = days.get(key);
    day.ts = Math.min(day.ts, f.start_at);
    day.pulls += 1;
    if (f.is_kill) day.kills += 1;
    // 停在该阶段的把数：一把只记一个阶段（最远到达阶段）；击杀单独记击杀行。
    if (!f.is_kill) {
      const reached = fightPhaseIndex(f);
      const stoppedIndex = reached ? Math.min(reached, maxPhase) : 1;
      day.counts[stoppedIndex] = (day.counts[stoppedIndex] || 0) + 1;
    }
    const best = totalProgress(f);
    if (best != null && (day.best == null || best > day.best)) day.best = best;
  }

  const dayRows = [...days.values()].sort((a, b) => a.ts - b.ts);
  if (!dayRows.length) return `<div class="empty">还没有导入日志</div>`;

  // 看板只画「最近 N 天」：补齐中间没有战斗的日期，最多 N 列；
  // 项目本身不足 N 天时从最早一场开始，不伪造项目开始前的空格。
  if (dayWindow > 0 && dayRows.length < dayWindow) {
    const dayStart = (ms) => {
      const date = new Date(ms);
      date.setHours(0, 0, 0, 0);
      return date.getTime();
    };
    const last = dayStart(dayRows[dayRows.length - 1].ts);
    const first = dayStart(dayRows[0].ts);
    const start = Math.max(first, last - (dayWindow - 1) * 86_400_000);
    const filled = [];
    for (let ts = start; ts <= last; ts += 86_400_000) {
      const key = fmtDateFull(ts);
      filled.push(days.get(key) || { key, ts, counts: {}, kills: 0, pulls: 0, best: null });
    }
    dayRows.splice(0, dayRows.length, ...filled);
  }

  // >21 个不同战斗日才提供自然周压缩；默认仍 1:1，横向滚动。
  const weekly = !!compressed && dayRows.length > HEATMAP_WEEK_THRESHOLD;
  const cols = weekly ? groupHeatDaysByWeek(dayRows) : dayRows;
  cols.forEach((column, index) => {
    // 1:1：≤4 列每列标；5–8 列隔列标（避免 18px 格子挤满 5 字日期）；更多时每 7 列。
    // 压缩：第N周（CSS 旋转 90°）。
    const every = cols.length <= 4 ? 1 : (cols.length <= 8 ? 2 : 7);
    column.axisLabel = weekly
      ? `第${index + 1}周`
      : (index % every === 0 ? fmtMonthDay(column.ts) : "");
  });
  // 行序：击杀 → 最高阶段 … P1（击杀行在最上，高阶在上）。
  const phaseRows = [...phaseCols].reverse();
  const max = Math.max(1, ...cols.flatMap((column) =>
    phaseCols.map((phase) => column.counts[phase.phase] || 0)));
  const maxKills = Math.max(1, ...cols.map((column) => column.kills));
  // 3 位数按 18×18 正方形；4 位数允许列宽拉到 24，仍保持 18 高。
  const colWidths = cols.map((column) => {
    const largest = Math.max(column.pulls, column.kills,
      ...phaseCols.map((phase) => column.counts[phase.phase] || 0));
    return Math.max(18, String(Math.max(0, largest)).length * 6);
  });
  // 列宽放不下 MM-DD（约 30px）时旋转 -30°，避免相邻标签叠字（出图页与窄面板共用）。
  const rotateAxis = !weekly && cols.some((column, index) => colWidths[index] < 34);
  const tableWidth = 44 + colWidths.reduce((sum, width) => sum + width, 0)
    + (cols.length + 1) * 2;

  const dateTextOf = (column) => fmtDateFull(column.ts);
  const weekRangeOf = (column) => `${fmtDateFull(column.weekStart)} ~ ${fmtDateFull(column.weekEnd)}`;
  const totalsTip = (column) => (weekly
    ? `${weekRangeOf(column)} · 当周把数 ${column.pulls} · 当周击杀 ${column.kills}`
      + ` · 最远总进度 ${pctText(column.best)} · 活跃 ${column.activeDays} 天`
    : `${dateTextOf(column)} · 当天把数 ${column.pulls} · 当天击杀 ${column.kills}`
      + ` · 最远总进度 ${pctText(column.best)}`);
  const cellTip = (column, phase, count) => (weekly
    ? `${weekRangeOf(column)} · 停在 ${phase.label} ${count} 把（未通过） · 当周击杀 ${column.kills}`
      + ` · 当周把数 ${column.pulls} · 最远总进度 ${pctText(column.best)}`
    : `${dateTextOf(column)} · 停在 ${phase.label} ${count} 把（未通过） · 当天击杀 ${column.kills}`
      + ` · 当天把数 ${column.pulls} · 最远总进度 ${pctText(column.best)}`);
  const killTip = (column) => (weekly
    ? `${weekRangeOf(column)} · 当周击杀 ${column.kills} 把 · 当周把数 ${column.pulls}`
      + ` · 最远总进度 ${pctText(column.best)}`
    : `${dateTextOf(column)} · 击杀 ${column.kills} 把 · 当天把数 ${column.pulls}`
      + ` · 最远总进度 ${pctText(column.best)}`);
  const bestText = (value) => (value == null || !Number.isFinite(Number(value))
    ? "—" : String(Math.round(value)));

  const head = `<thead>
    <tr class="heat-head-pulls">
      <th class="rowlabel" scope="col">把数</th>
      ${cols.map((column, index) => `<th class="meta" scope="col" data-col="${index}" data-key="${esc(column.key)}" data-pulls="${column.pulls}" title="${esc(totalsTip(column))}"><span class="heat-head-value">${column.pulls}</span></th>`).join("")}
    </tr>
    <tr class="heat-head-best">
      <th class="rowlabel" scope="col">总进度%</th>
      ${cols.map((column, index) => `<th class="meta best" scope="col" data-col="${index}" data-key="${esc(column.key)}" data-best="${column.best == null ? "" : Math.round(column.best)}" title="${esc(weekly ? `${weekRangeOf(column)} · 当周最远总进度` : `${dateTextOf(column)} · 当天最远总进度`)}"><span class="heat-head-value">${bestText(column.best)}</span></th>`).join("")}
    </tr>
  </thead>`;
  const killRow = `<tr class="heat-kill-row">
    <th class="rowlabel kill" scope="row">击杀</th>
    ${cols.map((column, index) => `<td class="cell kill${column.kills ? " got" : " zero"}" data-col="${index}" data-kills="${column.kills}"${column.kills ? ` style="${killColor(column.kills, maxKills)}"` : ""} title="${esc(killTip(column))}">${column.kills || ""}</td>`).join("")}
  </tr>`;
  const body = `${killRow}
    ${phaseRows.map((phase) => `<tr class="heat-phase-row" data-phase="${phase.phase}">
      <th class="rowlabel" scope="row" title="${esc(phase.label)}">${esc(phaseColumnLabel(phase.label))}</th>
      ${cols.map((column, index) => {
    const count = column.counts[phase.phase] || 0;
    return `<td class="cell${count ? " reached" : " zero"}" data-col="${index}" data-phase="${phase.phase}" data-count="${count}"${count ? ` style="${heatColor(count, max)}"` : ""} title="${esc(cellTip(column, phase, count))}">${count || ""}</td>`;
  }).join("")}
    </tr>`).join("")}`;
  const axis = `<tfoot>
    <tr class="heat-x-axis">
      <th class="rowlabel axis" scope="row" aria-hidden="true"></th>
      ${cols.map((column, index) => `<td class="x-label ${weekly ? "week" : "day"}${!weekly && rotateAxis ? " rot" : ""}" data-col="${index}" data-key="${esc(column.key)}"><span class="x-label-text">${esc(column.axisLabel)}</span></td>`).join("")}
    </tr>
  </tfoot>`;
  // 图例固定 0/1/2/3/4+ 五档橙色（heatColor 原样，最大值 4）。
  const legendSwatches = [0, 1, 2, 3, 4].map((count) => {
    const label = count === 4 ? "4+" : String(count);
    return `<span class="heat-swatch${count ? "" : " zero"}" data-count="${count}" title="停在阶段 ${label} 把"${count ? ` style="${heatColor(count, 4)}"` : ""}>${label}</span>`;
  }).join("");

  return `<div class="progress-heat-wrap" data-heat-mode="${weekly ? "week" : "day"}" data-days="${dayRows.length}" data-columns="${cols.length}">
    <div class="progress-heat-body">
      <div class="table-wrap"><table class="heat progress-heat${weekly ? " is-weekly" : ""}" style="width:${tableWidth}px">
        <colgroup><col class="heat-col-label">${colWidths.map((width) => `<col class="heat-col-cell" style="width:${width}px">`).join("")}</colgroup>
        ${head}
        <tbody>${body}</tbody>
        ${axis}
      </table></div>
      <div class="heat-axis-caption">${weekly ? "自然周（7天/列）" : ""}</div>
    </div>
    <div class="heat-legend">
      <span class="muted sm">停留把数</span>
      <span class="heat-legend-scale">${legendSwatches}</span>
      <span class="muted sm">· 格子 = 停在该阶段的把数（未通过该阶段，不含击杀）</span>
      <span class="kill-legend"><i aria-hidden="true"></i>击杀</span>
    </div>
  </div>`;
}

/**
 * 进度散点 + 两条线：x = 有战斗记录的日期（等距分类轴），y = 总进度 / 分阶段进度 / 时长。
 * 总进度使用 100 - fightPercentage（击杀恒为 100），缺失时跳过（不借用 bossPercentage）；
 * 分阶段进度按目标阶段 P：进入下一阶段或击杀 = 100%，停在 P = 100 - bossPercentage，
 * 未到达 P = 无数据（由 phaseProgressPct 统一口径）。
 * 中位线按天采样、Theil–Sen 也按分类日期坐标拟合；击杀点最后绘制，盖在同日未过本点之上。
 */
export function progressScatterHTML(fights, { mode = "total", phase = null, links = {}, emptyHint = null } = {}) {
  const isDuration = mode === "duration";
  const isPhase = mode === "phase";
  const phaseTarget = isPhase ? phaseIndexFromLabel(phase) : null;
  const valueOf = (fight) => {
    if (isDuration) {
      const duration = Number(fight.dur_ms);
      return Number.isFinite(duration) ? Math.max(0, duration / 60_000) : null;
    }
    return isPhase ? phaseProgressPct(fight, phaseTarget) : totalProgress(fight);
  };

  const rows = (fights || [])
    .filter((fight) => fight && Number.isFinite(Number(fight.start_at)))
    .slice()
    .sort((a, b) => a.start_at - b.start_at);
  if (!rows.length) {
    return `<div class="empty">${esc(emptyHint || "还没有导入日志")}</div>`;
  }

  // 分类日期轴：只取有战斗记录的日期，排序后等距排列；不补空日历天。
  const dayKeys = [];
  const dayMs = new Map();
  const dayIndexByKey = new Map();
  for (const fight of rows) {
    const key = localDayKey(fight.start_at);
    if (!dayIndexByKey.has(key)) {
      dayIndexByKey.set(key, dayKeys.length);
      dayKeys.push(key);
      dayMs.set(key, fight.start_at);
    } else if (fight.start_at < dayMs.get(key)) {
      dayMs.set(key, fight.start_at);
    }
  }
  const dayCount = dayKeys.length;

  // 分阶段进度不再只保留「正好停在该阶段」的战斗：更晚阶段 / 击杀也会以 100% 参与。
  const candidates = rows.map((fight) => ({
    fight,
    value: valueOf(fight),
    dayIndex: dayIndexByKey.get(localDayKey(fight.start_at)),
  }));
  const points = candidates.filter((point) => point.value != null && Number.isFinite(point.value));
  const missing = candidates.length - points.length;

  if (!points.length) {
    const hint = isPhase
      ? "这个阶段没有可绘制的分阶段进度（未到达该阶段或缺少 bossPercentage）"
      : isDuration ? "还没有导入日志" : "还没有可绘制的总进度（缺少 fightPercentage），请重新同步报告";
    return `<div class="empty">${esc(hint)}</div>`;
  }

  const W = 960, H = 360, PL = 66, PR = 22, PT = 20, PB = 46;
  const plotW = W - PL - PR;
  const lo = 0;
  let hi = isDuration ? Math.max(1, ...points.map((point) => point.value)) * 1.12 : 100;
  if (hi === lo) hi = lo + 1;

  const x = (dayIndex) => dayCount <= 1 ? PL + plotW / 2 : PL + (dayIndex / (dayCount - 1)) * plotW;
  const y = (value) => {
    const raw = PT + (1 - (value - lo) / (hi - lo)) * (H - PT - PB);
    return Math.max(PT, Math.min(H - PB, raw));
  };
  const unit = isDuration ? "m" : "%";

  let grid = "";
  for (let i = 0; i <= 4; i += 1) {
    const value = lo + ((hi - lo) * i) / 4;
    const yy = y(value);
    grid += `<line x1="${PL}" y1="${yy}" x2="${W - PR}" y2="${yy}" stroke="#2a2e37" stroke-width="1"/>
      <text x="${PL - 8}" y="${yy + 4}" fill="#9aa1ad" font-size="11" text-anchor="end">${Math.round(value)}${unit}</text>`;
  }

  // 自适应日期标签：放得下显示全部，放不下按 N 天抽稀；最后一天（最新战斗日期）必保留。
  const plan = dateLabelPlan(dayCount, plotW);
  const xlabels = plan.indices.map((dayIndex) => {
    const cx = x(dayIndex);
    const ms = dayMs.get(dayKeys[dayIndex]);
    const label = plan.short ? fmtMonthDay(ms) : fmtDateFull(ms);
    // 首尾标签贴边对齐：最右侧日期居中会超出 SVG 视口被裁掉（进度页 / 看板共用）。
    const anchor = dayIndex === dayCount - 1 ? "end" : (dayIndex === 0 ? "start" : "middle");
    const rotate = plan.rotate
      ? ` transform="rotate(-30 ${cx.toFixed(1)} ${H - 12})"` : "";
    return `<text class="x-label" data-day="${dayIndex}" x="${cx.toFixed(1)}" y="${H - 12}"
      fill="#9aa1ad" font-size="11" text-anchor="${anchor}"${rotate}>${esc(label)}</text>`;
  }).join("");

  const medianPoints = dailyMedianPoints(points, dayIndexByKey, x, y);
  const medianPath = smoothPath(medianPoints);
  const trendPath = theilSenPath(points, x, y);
  const medianHits = medianPoints.map((sample) =>
    `<circle class="chart-hit" cx="${sample.cx.toFixed(1)}" cy="${sample.cy.toFixed(1)}" r="8" fill="rgba(0,0,0,0.001)"
      pointer-events="all" data-tip="${esc(`7 把移动中位 · ${sample.key} · ${Math.round(sample.value)}${unit}`)}"></circle>`).join("");

  const coverLabels = { full: "全员", partial: "缺员", none: "无核心" };
  const drawPoint = ({ fight, value, dayIndex }) => {
    const kill = !!fight.is_kill;
    const color = kill ? "#5cb87a" : "#d8b25c";
    const total = totalProgress(fight);
    const ownPhase = fightPhaseIndex(fight);
    const stage = isPhase
      ? phaseProgressPct(fight, phaseTarget)
      : (ownPhase ? phaseProgressPct(fight, ownPhase) : null);
    const phaseText = fightPhaseLabel(fight);
    const boss = fight.boss_pct == null ? "—" : `${Number(fight.boss_pct).toFixed(1)}%`;
    const duration = Number.isFinite(Number(fight.dur_ms)) ? (Number(fight.dur_ms) / 60_000).toFixed(1) : "—";
    const cover = coverLabels[fight.roster_cover] || fight.roster_cover || "—";
    const tip = `${fmtDateFull(fight.start_at)} ${fmtTime(fight.start_at)}`
      + ` · 时长 ${duration} 分钟 · 总进度 ${pctText(total, 1)} · 分阶段 ${pctText(stage, 1)}`
      + ` · 最远 ${phaseText} 剩余 ${boss} · 参战 ${cover}${kill ? " · 击杀" : ""}`;
    const circle = `<circle class="chart-hit" cx="${x(dayIndex).toFixed(1)}" cy="${y(value).toFixed(1)}" r="9"
      fill="rgba(0,0,0,0.001)" pointer-events="all" data-tip="${esc(tip)}"></circle>
      <circle class="${kill ? "kill-point" : "wipe-point"}" data-kill="${kill ? 1 : 0}" data-day="${dayIndex}"
      cx="${x(dayIndex).toFixed(1)}" cy="${y(value).toFixed(1)}" r="${kill ? 4.6 : 3.2}"
      fill="${color}" pointer-events="none" ${kill ? 'stroke="#fff" stroke-width="1.2"' : ""}></circle>`;
    const href = links[fight.id] ?? links[String(fight.id)];
    return href
      ? `<a href="${esc(href)}" target="_blank" rel="noopener">${circle}</a>`
      : circle;
  };
  // 击杀点后绘制（SVG 后画的在上层），避免同日未过本点盖住击杀点。
  const wipes = points.filter((point) => !point.fight.is_kill).map(drawPoint).join("");
  const kills = points.filter((point) => point.fight.is_kill).map(drawPoint).join("");

  const axisLabel = isDuration ? "时长（分钟）" : isPhase ? "分阶段进度%" : "总进度 %";
  const missingHint = missing
    ? (isPhase
      ? ` · ${missing} 场未到达该阶段或缺少 bossPercentage，未绘制`
      : ` · ${missing} 场缺少${isDuration ? "时长" : " fightPercentage"}，未绘制`)
    : "";
  return `<div class="chart-wrap">
    <svg viewBox="0 0 ${W} ${H}" class="chart" data-days="${dayCount}" preserveAspectRatio="xMidYMid meet">
      <g>${grid}</g><g>${xlabels}</g>
      ${medianPath ? `<path d="${medianPath}" class="median-line" data-days="${medianPoints.length}"
        fill="none" stroke="#e8734a" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round" opacity=".95"/>` : ""}
      ${trendPath ? `<path d="${trendPath}" class="trend-line" fill="none" stroke="#6aa8e0" stroke-width="1.8"
        stroke-linejoin="round" stroke-linecap="round" stroke-dasharray="6 5" opacity=".85"/>` : ""}
      <g class="median-hits">${medianHits}</g>
      <g class="wipes">${wipes}</g><g class="kills">${kills}</g>
    </svg>
    <div class="legend">
      <span class="legend-item"><i style="background:#5cb87a"></i>击杀</span>
      <span class="legend-item"><i style="background:#d8b25c"></i>未过本</span>
      <span class="legend-item"><i class="legend-line"></i>7 把移动中位（按天采样）</span>
      <span class="legend-item"><i class="legend-line dashed"></i>Theil–Sen 趋势</span>
      <span class="muted sm">横轴：有战斗记录的日期（等距 ${dayCount} 天） · 纵轴：${axisLabel}${missingHint}${Object.keys(links).length ? " · 点击圆点打开报告" : ""}</span>
    </div>
  </div>`;
}
