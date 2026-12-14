import { api } from "./api.js";
import { esc, nameWithServer, toast } from "./ui.js";

let pop = null;
function closePop() {
  if (pop) { pop.remove(); pop = null; }
  document.removeEventListener("click", closePop, true);
}
function openPop(anchor, title, dates) {
  closePop();
  pop = document.createElement("div");
  pop.className = "popover attendance-summary-pop";
  pop.innerHTML = `<b>${esc(title)}</b><div>${dates.map((d) => `<span>${esc(d)}</span>`).join("")}</div>`;
  document.body.appendChild(pop);
  const rect = anchor.getBoundingClientRect();
  pop.style.left = `${Math.min(window.innerWidth - 190, rect.left)}px`;
  pop.style.top = `${rect.bottom + 6}px`;
  setTimeout(() => document.addEventListener("click", closePop, true), 0);
  pop.addEventListener("click", (event) => event.stopPropagation());
}

function html(payload) {
  const rows = (payload && Array.isArray(payload.characters)) ? payload.characters : [];
  if (!rows.length) return `<div class="kanban-empty">还没有可统计的考勤记录。</div>`;
  return `<div class="kanban-attendance">
    <div class="kanban-att-head"><span>角色</span><span>实到 / 应到</span><span>请假</span><span>缺席</span></div>
    ${rows.map((row) => {
    const name = nameWithServer(row.name, row.server);
    const leave = Number(row.leave) || 0;
    const absent = Number(row.absent) || 0;
    const leaveCell = leave
      ? `<button type="button" class="kanban-att-count warn" data-att-dates="${esc((row.leave_dates || []).join(","))}"
          data-att-title="${esc(name)} · 请假">${leave}</button>`
      : `<span class="kanban-att-count">0</span>`;
    const absentCell = absent
      ? `<button type="button" class="kanban-att-count err" data-att-dates="${esc((row.absent_dates || []).join(","))}"
          data-att-title="${esc(name)} · 缺席">${absent}</button>`
      : `<span class="kanban-att-count">0</span>`;
    return `<div class="kanban-att-row">
      <span class="kanban-att-name">${esc(name)}</span>
      <span class="kanban-att-ratio"><b>${Number(row.actual) || 0}</b> / ${Number(row.expected) || 0}</span>
      ${leaveCell}${absentCell}</div>`;
  }).join("")}</div>`;
}

export async function renderAttendanceSummary(host, projectId) {
  if (!host) return;
  host.innerHTML = `<div class="muted sm">考勤名单加载中…</div>`;
  try {
    const payload = await api.attendanceSummary(projectId);
    host.innerHTML = html(payload);
    host.querySelectorAll("[data-att-dates]").forEach((node) => {
      node.onclick = (event) => {
        event.stopPropagation();
        const dates = String(node.dataset.attDates || "").split(",").filter(Boolean);
        openPop(node, node.dataset.attTitle || "考勤", dates);
      };
    });
  } catch (error) {
    host.innerHTML = `<div class="kanban-empty">${esc(error.message)}</div>`;
    toast(error.message, true);
  }
}
