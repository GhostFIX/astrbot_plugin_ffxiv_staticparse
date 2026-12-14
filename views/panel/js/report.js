import { api } from "./api.js";
import {
  esc, fmtDateFull, fmtDateTime, fmtDur, modal, toast,
} from "./ui.js";
import { heatmapHTML, progressScatterHTML } from "./charts.js";
import { rosterCharacterGroups, rosterTableHTML } from "./roster.js";

/*
 * 项目报告导出：报告 DOM 固定 A4 横版尺寸（1123 × 794 @96dpi），
 * 每个章节按固定页容器分页；PDF / PNG 由浏览器本地生成，JSON 直接下载
 * report-data，不经过任何服务器上传。
 */

const PAGE_WIDTH = 1123;
const PAGE_HEIGHT = 794;

export const SECTION_LABELS = [
  ["overview", "总览"],
  ["attendance", "考勤"],
  ["progress", "进度"],
  ["roster", "名册"],
  ["dps", "DPS"],
];

/* ------------------------------------------------------------ 小工具 */

function chunk(items, size) {
  const list = Array.isArray(items) ? items : [];
  const step = Math.max(1, size);
  if (!list.length) return [];
  const out = [];
  for (let index = 0; index < list.length; index += step) {
    out.push(list.slice(index, index + step));
  }
  return out;
}

function numberText(value, digits = 0) {
  const number = Number(value);
  if (value == null || !Number.isFinite(number)) return "—";
  return number.toFixed(digits);
}

function pctText(value, digits = 0) {
  const number = Number(value);
  if (value == null || !Number.isFinite(number)) return "—";
  return `${number.toFixed(digits)}%`;
}

function phaseText(value) {
  const number = Number(value);
  return value == null || !Number.isFinite(number) ? "—" : `P${number}`;
}

/** 全局只用 P1 / P2 / P3；不导出 Boss 或阶段名。 */
function phaseLabel(row, fallbackPhase) {
  const phase = fallbackPhase !== undefined ? fallbackPhase : (row && row.phase);
  return phaseText(phase);
}

function phaseLabelFor(data, phase) {
  if (phase == null) return "—";
  const row = ((data && data.phases) || [])
    .find((item) => Number(item.phase) === Number(phase));
  return row ? phaseLabel(row) : phaseText(phase);
}

function emptyBox(text) {
  return `<div class="rp-empty">${esc(text)}</div>`;
}

export function safeFilePart(value, fallback = "project") {
  const text = String(value ?? "").trim()
    .replace(/[\\/:*?"<>|\s]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .slice(0, 60);
  return text || fallback;
}

export function reportFileName(projectName, from, to, kind) {
  const base = `FFXIV_StaticParse_${safeFilePart(projectName)}_${from}_${to}`;
  if (kind === "png") return `${base}_png.zip`;
  if (kind === "json") return `${base}_report.json`;
  return `${base}.${kind || "pdf"}`;
}

/* ------------------------------------------------------------ 图表（前端同款） */

/** 有战斗记录的自然日数量（热力图 >21 天时按自然周压缩，和进度页按钮同口径）。 */
function reportDayCount(fights) {
  const days = new Set();
  for (const fight of fights || []) {
    if (!fight || !Number.isFinite(Number(fight.start_at))) continue;
    const stamp = new Date(Number(fight.start_at));
    days.add(`${stamp.getFullYear()}-${stamp.getMonth()}-${stamp.getDate()}`);
  }
  return days.size;
}

/** 进度散点 / 阶段热力图直接复用进度页的 charts.js，保证导出与网页一致。 */
function progressScatterBlock(fights) {
  return progressScatterHTML(fights, { mode: "total" });
}

function progressHeatBlock(data) {
  const fights = data.fights || [];
  return heatmapHTML(fights, {
    phases: data.phases || [],
    compressed: reportDayCount(fights) > 21,
  });
}

/** 角色分组（父行 = 角色，子行 = 该角色的全部分配），用于按页切分名单。 */
function reportRosterGroups(data) {
  return rosterCharacterGroups(data.roster || [], data.assignments || []);
}

function reportRosterTableHTML(groups, data) {
  const rows = groups.flatMap((group) => group.rows || []);
  if (!rows.length) return emptyBox("项目名册为空");
  return rosterTableHTML(rows, false, data.assignments || [], { expandedAll: true });
}

/** 按「父行 + 子行」行数切分角色组，避免名册表超过一页。 */
function chunkRosterGroups(groups, budget) {
  const chunks = [];
  let current = [];
  let used = 0;
  const cap = Math.max(1, budget);
  for (const group of groups || []) {
    const units = 1 + Math.max(1, (group.rows || []).length);
    if (current.length && used + units > cap) {
      chunks.push(current);
      current = [];
      used = 0;
    }
    current.push(group);
    used += units;
    if (used >= cap) {
      chunks.push(current);
      current = [];
      used = 0;
    }
  }
  if (current.length) chunks.push(current);
  return chunks;
}

/* ------------------------------------------------------------ 章节内容 */

function kpiHTML(label, value, hint = "") {
  return `<div class="rp-kpi"><div class="rp-kpi-label">${esc(label)}</div>`
    + `<div class="rp-kpi-value">${esc(value)}</div>`
    + `${hint ? `<div class="rp-kpi-hint">${esc(hint)}</div>` : ""}</div>`;
}

function overviewBody(data, options) {
  const project = data.project || {};
  const summary = data.summary || {};
  const range = data.range || {};
  const phasesMode = (options && options.phases) === "current" ? "仅当前最远阶段" : "全阶段";
  const note = [project.note].filter(Boolean).join(" · ");
  const recordedDays = summary.recorded_days == null
    ? (data.attendance || []).length : Number(summary.recorded_days);
  const noRecordDays = Number(summary.no_record_days) || 0;
  const rosterPeople = new Set((data.roster || []).map((row) => (
    row.character_id != null ? `c:${row.character_id}` : `n:${row.name || ""}@${row.server || ""}`
  ))).size;
  return `<div class="rp-cover">
    <div class="rp-eyebrow">项目报告 · FFXIV固定队工具</div>
    <h1>${esc(project.name || "未命名项目")}</h1>
    <div class="rp-cover-sub">${esc(range.from || "—")} → ${esc(range.to || "—")} · ${esc(phasesMode)}</div>
    ${note ? `<p class="rp-cover-note">${esc(note)}</p>` : ""}
    <div class="rp-kpis">
      ${kpiHTML("活动天数", numberText(summary.days), "有战斗的日期")}
      ${kpiHTML("总尝试", numberText(summary.pulls), "不含小怪战斗")}
      ${kpiHTML("击杀", numberText(summary.kills), summary.first_kill_at ? `首次 ${fmtDateFull(summary.first_kill_at)}` : "区间内未过本")}
      ${kpiHTML("最远总进度", pctText(summary.best_total_progress), "区间内最远单场")}
      ${kpiHTML("最远阶段", phaseLabelFor(data, summary.furthest_phase), summary.boss_remaining == null ? "无 boss 剩余数据" : `该阶段 boss 剩 ${pctText(summary.boss_remaining, 1)}`)}
      ${kpiHTML("出勤率", pctText(summary.attendance_rate, 1), "实到 / 应到（已记录日期）")}
    </div>
    <div class="rp-cover-meta">
      <span>名册 ${numberText(rosterPeople)} 人</span>
      <span>场次 ${numberText((data.sessions || []).length)} 场</span>
      <span>考勤 ${numberText(recordedDays)} 天${noRecordDays ? `（无记录 ${numberText(noRecordDays)} 天）` : ""}</span>
      <span>Day 1 ${esc(project.day_one || "未设置")}</span>
    </div>
  </div>`;
}

function attendanceTotals(rows) {
  return (rows || []).reduce((acc, row) => {
    for (const key of ["expected", "actual", "leave", "absent", "sub", "occurrences"]) {
      acc[key] += Number(row[key]) || 0;
    }
    return acc;
  }, { expected: 0, actual: 0, leave: 0, absent: 0, sub: 0, occurrences: 0 });
}

function attendancePeopleText(row) {
  const parts = [];
  const leave = (row.leave_people || []).filter(Boolean);
  const absent = (row.absent_people || []).filter(Boolean);
  if (leave.length) parts.push(`请假：${leave.join("、")}`);
  if (absent.length) parts.push(`缺席：${absent.join("、")}`);
  return parts.join("；");
}

function attendanceTable(rows) {
  if (!rows || !rows.length) return emptyBox("区间内没有班次记录");
  const body = rows.map((row) => {
    const people = attendancePeopleText(row);
    return `<tr>
      <td class="rp-nowrap">${esc(row.date)}</td>
      <td>${numberText(row.expected)}</td>
      <td>${numberText(row.actual)}</td>
      <td>${numberText(row.leave)}</td>
      <td>${numberText(row.absent)}</td>
    </tr>${people ? `<tr class="rp-att-people"><td colspan="5">
      <div class="rp-att-child"><span class="rp-att-arrow" aria-hidden="true">↳</span><span
        class="rp-att-text">${esc(people)}</span></div>
    </td></tr>` : ""}`;
  }).join("");
  return `<table class="rp-table rp-att-table"><thead><tr>
    <th>日期</th><th>应到</th><th>实到</th><th>请假</th><th>缺席</th>
  </tr></thead><tbody>${body}</tbody></table>`;
}

function attendanceBody(data, rows) {
  const totals = attendanceTotals(data.attendance || []);
  const rate = data.summary ? data.summary.attendance_rate : null;
  const recordedDays = data.summary && data.summary.recorded_days != null
    ? data.summary.recorded_days : (rows || []).length;
  const noRecordDays = data.summary ? Number(data.summary.no_record_days) || 0 : 0;
  return `<div class="rp-section">
    <div class="rp-kpis rp-kpis-4">
      ${kpiHTML("出勤率", pctText(rate, 1), "实到 / 应到（仅已记录）")}
      ${kpiHTML("应到 / 实到", `${totals.expected} / ${totals.actual}`, "仅已记录日期")}
      ${kpiHTML("请假 / 缺席", `${totals.leave} / ${totals.absent}`, "人工确认口径")}
      ${kpiHTML("班次", numberText(totals.occurrences), "仅已记录班次")}
    </div>
    <h2>按日期汇总</h2>
    ${attendanceTable(rows)}
    <p class="rp-fine">出勤率只统计有实际场次或人工调整的上班班次；计划中的未来 / 无记录日期不计入分母。本区间已记录 ${numberText(recordedDays)} 天，无记录 ${numberText(noRecordDays)} 天。</p>
  </div>`;
}

function phaseTable(phases) {
  if (!phases || !phases.length) return emptyBox("区间内还没有阶段数据");
  const body = phases.map((row) => {
    const reached = Number(row.reached) || 0;
    const completed = Number(row.completed) || 0;
    const rate = row.completion_rate != null
      ? row.completion_rate : (reached ? (completed * 100) / reached : null);
    return `<tr>
      <td class="rp-nowrap">${esc(phaseLabel(row))}</td>
      <td class="rp-num">${numberText(reached)}</td>
      <td class="rp-num">${numberText(completed)}</td>
      <td class="rp-num">${pctText(rate, 1)}</td>
      <td class="rp-num">${row.median_wipe_seconds == null ? "—" : fmtDur(Number(row.median_wipe_seconds) * 1000)}</td>
      <td class="rp-num">${pctText(row.best_total_progress, 1)}</td>
    </tr>`;
  }).join("");
  return `<table class="rp-table"><thead><tr>
    <th>阶段</th><th>到达</th><th>完成</th><th>完成率</th><th>中位灭团</th><th>最远总进度</th>
  </tr></thead><tbody>${body}</tbody></table>`;
}

function progressBody(data) {
  const summary = data.summary || {};
  const phases = data.phases || [];
  const sessions = (data.sessions || []).filter((item) => item.fights > 0);
  return `<div class="rp-section">
    <div class="rp-kpis rp-kpis-4">
      ${kpiHTML("最远总进度", pctText(summary.best_total_progress), "区间内最远单场")}
      ${kpiHTML("最远阶段", phaseLabelFor(data, summary.furthest_phase), summary.boss_remaining == null ? "无 boss 剩余" : `剩余 ${pctText(summary.boss_remaining, 1)}`)}
      ${kpiHTML("击杀 / 总尝试", `${numberText(summary.kills)} / ${numberText(summary.pulls)}`, "含全部非小怪战斗")}
      ${kpiHTML("场次", numberText(sessions.length), "有战斗的场次")}
    </div>
    <h2>阶段表</h2>
    ${phaseTable(phases)}
    <div class="rp-progress-grid">
      <div class="rp-progress-trend"><h2>进度散点</h2>${progressScatterBlock(data.fights || [])}</div>
      <div class="rp-progress-heat"><h2>日期 × 阶段</h2>${progressHeatBlock(data)}</div>
    </div>
  </div>`;
}

/* ------------------------------------------------------------ DPS */

function dpsBody(player) {
  const rows = (player.phases || []).map((row) => `<tr>
    <td>${esc(phaseText(row.phase))}</td>
    <td class="rp-num">${numberText(row.ndps)}</td>
    <td class="rp-num">${numberText(row.max_ndps)}</td>
    <td class="rp-num">${numberText(row.rdps)}</td>
    <td class="rp-num">${numberText(row.max_rdps)}</td>
    <td class="rp-num">${numberText(row.adps)}</td>
    <td class="rp-num">${numberText(row.max_adps)}</td>
    <td class="rp-num">${pctText(row.active_pct, 1)}</td>
  </tr>`).join("");
  if (!rows) return `<div class="rp-section rp-dps-page">${emptyBox("暂无阶段 DPS 缓存")}</div>`;
  return `<div class="rp-section rp-dps-page">
    <table class="rp-table rp-dps-table"><thead><tr>
      <th>阶段</th><th>中位ndps</th><th>最高ndps</th><th>中位rdps</th><th>最高rdps</th>
      <th>中位adps</th><th>最高adps</th><th>中位active</th>
    </tr></thead><tbody>${rows}</tbody></table>
  </div>`;
}

/* ------------------------------------------------------------ 章节数据 */

/** 该章节在当前报告数据里是否有内容（导出弹窗默认只勾选有数据的章节）。 */
export function sectionHasData(key, data) {
  if (!data) return false;
  const summary = data.summary || {};
  switch (key) {
    case "overview":
      return true;
    case "attendance":
      return (data.attendance || []).length > 0
        || Number(summary.recorded_days) > 0;
    case "progress":
      return (data.phases || []).length > 0 || Number(summary.pulls) > 0;
    case "roster":
      return (data.roster || []).length > 0;
    case "dps":
      return !!((data.dps && data.dps.players) || []).length;
    default:
      return false;
  }
}

/** 默认章节列表：只包含当前区间内真的有数据的章节。 */
export function defaultSections(data) {
  return SECTION_LABELS.map(([key]) => key).filter((key) => sectionHasData(key, data));
}

/* ------------------------------------------------------------ 分页组装 */

function pageDefinition(key, title, body, subtitle = "") {
  return { key, title, body, subtitle };
}

export function buildReportPageDefs(data, options = {}) {
  // 传了非空 sections 就是用户显式选择；否则按「有数据的章节」生成。
  // 已保存 / 旧版选择里被移除的章节键（如 dps）直接忽略。
  const explicit = Array.isArray(options.sections) && options.sections.length > 0;
  const wanted = explicit ? options.sections : defaultSections(data);
  const selected = new Set(wanted.filter((key) =>
    SECTION_LABELS.some(([known]) => known === key)));
  const defs = [];

  if (selected.has("overview")) {
    defs.push(pageDefinition("overview", "项目总览", overviewBody(data, options), "封面与关键指标"));
  }

  if (selected.has("attendance")) {
    const rows = data.attendance || [];
    const chunks = chunk(rows, 16);
    if (!chunks.length) {
      defs.push(pageDefinition("attendance", "考勤", attendanceBody(data, []), "按日期汇总"));
    } else {
      chunks.forEach((part, index) => {
        defs.push(pageDefinition("attendance", "考勤", attendanceBody(data, part),
          `按日期汇总${chunks.length > 1 ? `（${index + 1}/${chunks.length}）` : ""}`));
      });
    }
  }

  if (selected.has("progress")) {
    defs.push(pageDefinition("progress", "进度", progressBody(data), "阶段表与趋势"));
  }

  if (selected.has("roster")) {
    const groups = reportRosterGroups(data);
    if (!groups.length) {
      defs.push(pageDefinition("roster", "名册", `<div class="rp-section">${emptyBox("项目名册为空")}</div>`, ""));
    } else {
      const chunks = chunkRosterGroups(groups, 22);
      chunks.forEach((part, index) => {
        const body = `<div class="rp-section">${reportRosterTableHTML(part, data)}</div>`;
        const suffix = chunks.length > 1 ? `（${index + 1}/${chunks.length}）` : "";
        defs.push(pageDefinition("roster", "名册", body, `名单${suffix}`));
      });
    }
  }

  if (selected.has("dps")) {
    const players = (data.dps && data.dps.players) || [];
    players.forEach((player) => {
      defs.push(pageDefinition("dps", "DPS", dpsBody(player), player.name || ""));
    });
  }

  return defs;
}

function pageHTML(data, def, index, total) {
  const project = data.project || {};
  const range = data.range || {};
  return `<section class="report-page" data-page="${index + 1}" data-section="${esc(def.key)}">
    <header class="rp-head">
      <div class="rp-brand">FFXIV固定队工具 <span>· ${esc(project.name || "项目")}</span></div>
      <div class="rp-head-title">${esc(def.title)}${def.subtitle ? `<span>${esc(def.subtitle)}</span>` : ""}</div>
    </header>
    <div class="rp-body">${def.body}</div>
    <footer class="rp-foot">
      <span>${esc(project.name || "项目")} · ${esc(range.from || "—")} → ${esc(range.to || "—")}</span>
      <span>本地导出 · 生成于 ${esc(fmtDateTime(data.generated_at))}</span>
      <span>第 ${index + 1} / ${total} 页</span>
    </footer>
  </section>`;
}

export function buildReportHTML(data, options = {}) {
  const defs = buildReportPageDefs(data, options);
  const total = defs.length;
  return `<div class="report-doc" data-theme="light">${defs
    .map((def, index) => pageHTML(data, def, index, total)).join("")}</div>`;
}

/* ------------------------------------------------------------ 导出 */

function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
}

function todayIso() {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
}

function canvasToBlob(canvas) {
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => {
      if (blob) resolve(blob);
      else reject(new Error("生成 PNG 失败"));
    }, "image/png");
  });
}

function createReportHost(html) {
  const host = document.createElement("div");
  host.id = "report-render-host";
  host.setAttribute("aria-hidden", "true");
  host.style.cssText = "position:absolute;left:-20000px;top:0;width:1123px;z-index:-1;pointer-events:none;background:#fff;";
  host.innerHTML = html;
  document.body.append(host);
  return host;
}

async function capturePages(host, onProgress) {
  if (typeof window.html2canvas !== "function") {
    throw new Error("导出组件未加载（html2canvas），请刷新页面后重试");
  }
  const pages = [...host.querySelectorAll(".report-page")];
  if (!pages.length) throw new Error("没有可导出的报告页面");
  const canvases = [];
  for (let index = 0; index < pages.length; index += 1) {
    onProgress(`正在渲染第 ${index + 1}/${pages.length} 页…`);
    // 让浏览器先完成一次布局，保证分页 DOM 的字体 / 表格宽高稳定。
    await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    const canvas = await window.html2canvas(pages[index], {
      scale: 2,
      backgroundColor: "#ffffff",
      logging: false,
      useCORS: false,
      width: PAGE_WIDTH,
      height: PAGE_HEIGHT,
      windowWidth: PAGE_WIDTH,
      windowHeight: PAGE_HEIGHT,
      scrollX: 0,
      scrollY: 0,
    });
    canvases.push(canvas);
  }
  return canvases;
}

function exportPdf(canvases, filename) {
  const jspdf = window.jspdf;
  if (!jspdf || typeof jspdf.jsPDF !== "function") {
    throw new Error("PDF 组件未加载（jsPDF），请刷新页面后重试");
  }
  const pdf = new jspdf.jsPDF({ orientation: "landscape", unit: "mm", format: "a4", compress: true });
  const width = pdf.internal.pageSize.getWidth();
  const height = pdf.internal.pageSize.getHeight();
  canvases.forEach((canvas, index) => {
    if (index) pdf.addPage();
    pdf.addImage(canvas.toDataURL("image/jpeg", 0.92), "JPEG", 0, 0, width, height, undefined, "FAST");
  });
  pdf.save(filename);
}

async function exportPngZip(canvases, data, filename, onProgress) {
  if (!window.JSZip) throw new Error("ZIP 组件未加载（JSZip），请刷新页面后重试");
  const zip = new window.JSZip();
  const folder = zip.folder("pages");
  for (let index = 0; index < canvases.length; index += 1) {
    onProgress(`正在打包第 ${index + 1}/${canvases.length} 页…`);
    const blob = await canvasToBlob(canvases[index]);
    folder.file(`page-${String(index + 1).padStart(2, "0")}.png`, blob);
  }
  zip.file("report.json", JSON.stringify(data, null, 2));
  onProgress("正在压缩 zip…");
  const blob = await zip.generateAsync({ type: "blob", compression: "DEFLATE" });
  downloadBlob(blob, filename);
}

/* ------------------------------------------------------------ 弹窗 */

export async function openReportExport(project, options = {}) {
  options = options || {};
  let initial;
  try {
    initial = await api.reportData(project.id, { scope: "all" });
  } catch (e) {
    toast(e.message, true);
    return;
  }
  const range = initial.range || {};
  const defaultFrom = range.from || todayIso();
  const defaultTo = range.to || defaultFrom;
  const defaults = new Set(defaultSections(initial));
  // beta4：章节里无数据的禁用并标「无数据」。
  const sectionChoices = SECTION_LABELS.map(([key, label]) => {
    const hasData = sectionHasData(key, initial);
    const disabled = !hasData;
    const suffix = hasData ? "" : "（无数据）";
    return `<label class="rp-choice${disabled ? " disabled" : ""}"${disabled ? ' aria-disabled="true"' : ""}>
      <input type="checkbox" data-section="${key}"${!disabled && defaults.has(key) ? " checked" : ""}${disabled ? " disabled" : ""}> ${esc(label)}${suffix}</label>`;
  }).join("");

  const m = modal({
    title: `导出项目报告 · ${project.name}`,
    body: `<div class="rp-form">
      <div class="field"><label>日期范围</label>
        <div class="rp-choices">
          <label class="rp-choice"><input type="radio" name="rp-scope" value="all" checked> 全部战斗（默认）</label>
          <label class="rp-choice"><input type="radio" name="rp-scope" value="custom"> 自定义</label>
        </div>
      </div>
      <div class="rp-form-row">
        <div class="field"><label for="rp-from">日期从</label>
          <input id="rp-from" type="date" value="${esc(defaultFrom)}" disabled></div>
        <div class="field"><label for="rp-to">日期到</label>
          <input id="rp-to" type="date" value="${esc(defaultTo)}" disabled></div>
      </div>
      <div class="field"><label>阶段</label>
        <div class="rp-choices">
          <label class="rp-choice"><input type="radio" name="rp-phases" value="all" checked> 全阶段</label>
          <label class="rp-choice"><input type="radio" name="rp-phases" value="current"> 仅当前最远阶段</label>
        </div>
      </div>
      <div class="field"><label>章节</label>
        <div class="rp-choices" style="margin-bottom:6px">
          <button type="button" class="btn sm ghost" id="rp-sections-all">全选</button>
          <button type="button" class="btn sm ghost" id="rp-sections-none">全不选</button>
          <span class="muted sm">默认只勾选有数据的章节</span>
        </div>
        <div class="rp-sections">${sectionChoices}</div>
      </div>
      <div class="field"><label>格式</label>
        <div class="rp-choices rp-choices-col">
          <label class="rp-choice"><input type="radio" name="rp-format" value="pdf" checked> PDF（A4 横版多页）</label>
          <label class="rp-choice"><input type="radio" name="rp-format" value="png"> PNG（多张，打包 zip）</label>
          <label class="rp-choice"><input type="radio" name="rp-format" value="json"> JSON（报告结构化数据）</label>
        </div>
      </div>
      <p class="muted sm">导出完全在浏览器本地完成，不会上传项目数据。</p>
      <div id="rp-progress" class="rp-progress">准备就绪</div>
    </div>`,
    actions: [
      { label: "关闭", onClick: (_, close) => close() },
      {
        label: "导出", primary: true,
        onClick: async (mask) => {
          const scope = mask.querySelector('input[name="rp-scope"]:checked')?.value || "all";
          const selected = [...mask.querySelectorAll("[data-section]:checked")]
            .map((box) => box.dataset.section);
          if (!selected.length) return toast("至少选择一个章节", true);
          const phases = mask.querySelector('input[name="rp-phases"]:checked')?.value || "all";
          const format = mask.querySelector('input[name="rp-format"]:checked')?.value || "pdf";
          const status = mask.querySelector("#rp-progress");
          const buttons = [...mask.querySelectorAll(".modal-actions .btn")];
          const setStatus = (text, isError = false) => {
            if (!status) return;
            status.textContent = text;
            status.classList.toggle("err", isError);
          };
          const setBusy = (busy) => {
            buttons.forEach((button) => { button.disabled = busy; });
          };

          let params = { phases };
          let fromInput = "";
          let toInput = "";
          if (scope === "all") {
            params.scope = "all";
          } else {
            fromInput = mask.querySelector("#rp-from").value;
            toInput = mask.querySelector("#rp-to").value;
            if (!fromInput || !toInput) return toast("请选择日期范围", true);
            if (fromInput > toInput) return toast("开始日期不能晚于结束日期", true);
            params.scope = "range";
            params.from = fromInput;
            params.to = toInput;
          }

          let host = null;
          setBusy(true);
          try {
            setStatus("正在获取报告数据…");
            const data = await api.reportData(project.id, params);
            const resolvedFrom = (data.range || {}).from || fromInput || defaultFrom;
            const resolvedTo = (data.range || {}).to || toInput || resolvedFrom;
            const filenameBase = reportFileName(project.name, resolvedFrom, resolvedTo, format);

            if (format === "json") {
              downloadBlob(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }),
                filenameBase);
              setStatus(`已导出 ${filenameBase}`);
              toast("JSON 已导出");
              return;
            }

            const defs = buildReportPageDefs(data, { sections: selected, phases });
            if (!defs.length) throw new Error("没有可导出的章节");
            setStatus(`正在生成 ${defs.length} 页报告…`);
            host = createReportHost(buildReportHTML(data, { sections: selected, phases }));
            if (document.fonts && document.fonts.ready) await document.fonts.ready;
            const canvases = await capturePages(host, setStatus);

            if (format === "pdf") {
              setStatus("正在写入 PDF…");
              exportPdf(canvases, filenameBase);
            } else {
              await exportPngZip(canvases, data, filenameBase, setStatus);
            }
            setStatus(`已导出 ${filenameBase}`);
            toast("报告已导出");
          } catch (e) {
            setStatus(e.message || "导出失败", true);
            toast(e.message || "导出失败", true);
          } finally {
            if (host) host.remove();
            setBusy(false);
          }
        },
      },
    ],
  });
  m.mask.classList.add("report-export");

  const fromEl = m.bodyEl.querySelector("#rp-from");
  const toEl = m.bodyEl.querySelector("#rp-to");
  const syncScopeUI = () => {
    const scope = m.bodyEl.querySelector('input[name="rp-scope"]:checked')?.value || "all";
    if (scope === "all") {
      fromEl.value = defaultFrom;
      toEl.value = defaultTo;
      fromEl.disabled = true;
      toEl.disabled = true;
    } else {
      fromEl.disabled = false;
      toEl.disabled = false;
    }
  };
  m.bodyEl.querySelectorAll('input[name="rp-scope"]').forEach((input) => {
    input.onchange = syncScopeUI;
  });
  const allBox = m.bodyEl.querySelector("#rp-sections-all");
  if (allBox) {
    allBox.onclick = () => {
      m.bodyEl.querySelectorAll("[data-section]:not(:disabled)").forEach((box) => { box.checked = true; });
    };
  }
  const noneBox = m.bodyEl.querySelector("#rp-sections-none");
  if (noneBox) {
    noneBox.onclick = () => {
      m.bodyEl.querySelectorAll("[data-section]").forEach((box) => { box.checked = false; });
    };
  }
  syncScopeUI();
  const firstScope = m.bodyEl.querySelector('input[name="rp-scope"]');
  if (firstScope) firstScope.focus();
}
