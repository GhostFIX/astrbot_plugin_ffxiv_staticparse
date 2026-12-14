/** 出图页公共逻辑：完成信号、错误信号、页头三行、常用请求封装。 */

export function params() {
  return new URLSearchParams(location.search);
}

/** 渲染完成后调用：Playwright 侧等待 window.__render_done === true。 */
export function done() {
  requestAnimationFrame(() => requestAnimationFrame(() => {
    window.__render_done = true;
  }));
}

/** 渲染失败：把错误画进图里，同时置 __render_error 供插件侧判定。 */
export function fail(message) {
  window.__render_error = String(message || "渲染失败");
  document.getElementById("app").innerHTML =
    `<div class="error-box">出图失败：${escapeHtml(window.__render_error)}</div>`;
  done();
}

export function escapeHtml(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

const BASE = "/api/v1";

export async function fetchJSON(path) {
  const res = await fetch(BASE + path, { credentials: "same-origin" });
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  if (!res.ok) {
    const detail = data && data.detail ? data.detail : `HTTP ${res.status}`;
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return data;
}

/** 页头三行（项目名 DAY1 / 副本·下次上班 / 状态行），与前端项目页同口径。 */
import {
  projectStatusLine, encounterDisplayName, activeSpanText, clearSpanText,
  fmtDateTime, fmtRel,
} from "/static/js/ui.js";

export function headerBlock(project, summary, prefs) {
  const dayOne = (prefs && prefs.day_one) || project.day_one || "";
  const active = activeSpanText(project);
  const clear = clearSpanText(project);
  const next = summary && summary.next_occurrence_at
    ? `下次上班 ${fmtDateTime(summary.next_occurrence_at)}（${fmtRel(summary.next_occurrence_at)}）`
    : "下次上班 —";
  return `
    <div class="card">
      <div class="rh-title">${escapeHtml(project.name)}<span class="day-one">DAY1 ${escapeHtml(dayOne || "—")}</span></div>
      <div class="rh-meta">${escapeHtml(encounterDisplayName(project))} · ${escapeHtml(next)}</div>
      <div class="rh-status">${escapeHtml(projectStatusLine(project))}${active ? ` 活跃 ${escapeHtml(active)}` : ""}${clear ? ` <span class="clear-span">（${escapeHtml(clear)}）</span>` : ""}</div>
    </div>`;
}

/** 项目 + 摘要 + 偏好三个并发请求（页头需要）。 */
export async function fetchProjectBundle(projectId) {
  const [project, summary, prefs] = await Promise.all([
    fetchJSON(`/projects/${projectId}`),
    fetchJSON(`/projects/${projectId}/summary`),
    fetchJSON(`/projects/${projectId}/prefs`),
  ]);
  return { project, summary, prefs };
}
