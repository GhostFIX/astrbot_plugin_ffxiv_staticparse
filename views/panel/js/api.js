/* AstrBot Dashboard 桥适配层。
   SPA 由 AstrBot 同源托管，不再直连后端：所有请求经 window.AstrBotPluginView
   转发到插件注册的 API 隧道端点（bridge 仅支持 GET/POST，原始 HTTP 方法由
   请求体显式携带，隧道再向容器内回环的 FastAPI 实例转发）。
   响应信封为 {data, _sp: 1}：bridge 对非空 data 自动解包，空响应（204/空体）
   在前端手动拆信封；错误消息带 [状态码] 前缀，用于还原 err.status。 */
const getBridge = () => (typeof window !== "undefined"
  ? (window.AstrBotPluginView || window.AstrBotPluginPage || null) : null);

let bridgeReadyPromise = null;
function ensureBridge() {
  if (!bridgeReadyPromise) {
    const b = getBridge();
    if (!b || typeof b.apiPost !== "function") {
      return Promise.reject(new Error("AstrBot 桥不可用：请从 AstrBot 面板打开本页面"));
    }
    bridgeReadyPromise = Promise.resolve()
      .then(() => (typeof b.ready === "function" ? b.ready() : null))
      .then(() => b);
  }
  return bridgeReadyPromise;
}

function splitQuery(path) {
  const idx = path.indexOf("?");
  if (idx === -1) return [path, {}];
  const query = {};
  for (const [key, value] of new URLSearchParams(path.slice(idx + 1))) {
    if (query[key] === undefined) query[key] = value;
    else if (Array.isArray(query[key])) query[key].push(value);
    else query[key] = [query[key], value];
  }
  return [path.slice(0, idx), query];
}

/** 错误文案里的接口字段名换成人话，避免用户看到 starts_on / schedule_grace_minutes。 */
const FIELD_COPY = [
  [/\bschedule_grace_minutes\b/g, "排班宽限"],
  [/\bgrace_minutes\b/g, "宽限"],
  [/\bstarts_on\b/g, "开始日期"],
  [/\bends_on\b/g, "结束日期"],
  [/\bjoined_on\b/g, "入队日期"],
  [/\bleft_on\b/g, "离队日期"],
];

function friendlyErrorText(text) {
  let out = String(text || "");
  for (const [pattern, label] of FIELD_COPY) out = out.replace(pattern, label);
  return out;
}

async function request(path, { method = "GET", body } = {}) {
  const b = await ensureBridge();
  const [p, query] = splitQuery(path);
  let result;
  try {
    result = await b.apiPost("api", { method, path: p, query, body: body ?? null });
  } catch (err) {
    const raw = (err && err.message) ? err.message : "请求失败";
    const m = /^\[(\d{3})\]\s?/.exec(raw);
    const e = new Error(friendlyErrorText(m ? raw.slice(m[0].length) : raw));
    e.status = m ? Number(m[1]) : 0;
    throw e;
  }
  if (result && typeof result === "object" && !Array.isArray(result) && result._sp === 1) {
    return result.data !== undefined ? result.data : null;
  }
  return result;
}

export const api = {
  get: (p) => request(p),
  post: (p, body) => request(p, { method: "POST", body }),
  patch: (p, body) => request(p, { method: "PATCH", body }),

  me: () => request("/admin/me"),
  login: (password) => request("/admin/login", { method: "POST", body: { password } }),
  logout: () => request("/admin/logout", { method: "POST" }),
  adminSettings: () => request("/admin/settings"),
  saveAdminSettings: (body) => request("/admin/settings", { method: "PUT", body }),
  changePassword: (password) => request("/admin/password", { method: "POST", body: { password } }),

  projects: () => request("/projects"),
  publicProjects: () => request("/projects/public"),
  project: (id) => request(`/projects/${id}`),
  // 项目信息（名称 / 备注）保存；看板「项目备注」和设置页共用。
  patchProject: (id, body) => request(`/projects/${id}`, { method: "PATCH", body }),
  summary: (id) => request(`/projects/${id}/summary`),
  // 0.6.0 看板：项目自定义链接（文本 + 地址），仅管理员可增删。
  links: (id) => request(`/projects/${id}/links`),
  addLink: (id, body) => request(`/projects/${id}/links`, { method: "POST", body }),
  deleteLink: (id, linkId) => request(`/projects/${id}/links/${encodeURIComponent(linkId)}`, {
    method: "DELETE",
  }),
  createProject: (body) => request("/projects", { method: "POST", body }),
  deleteProject: (id) => request(`/projects/${id}`, { method: "DELETE" }),
  setAccess: (id, body) => request(`/projects/${id}/access`, { method: "PUT", body }),
  unlock: (id, password) => request(`/projects/${id}/access`, { method: "POST", body: { password } }),

  // B1-1 固定队生命周期：归档 / 取消归档；归档后项目只读，未来未执行的计划隐藏（后端不再删除）。
  endProject: (id, endedOn) => request(`/projects/${id}/end`, {
    method: "POST", body: { ended_on: endedOn || null },
  }),
  reopenProject: (id) => request(`/projects/${id}/reopen`, { method: "POST" }),
  // 0.1.8 历史班次补齐；dry_run=true 只预览不写库。
  backfillOccurrences: (id, body = {}) => request(`/projects/${id}/backfill`, { method: "POST", body }),

  roster: (id) => request(`/projects/${id}/roster`),
  putRoster: (id, items) => request(`/projects/${id}/roster`, { method: "PUT", body: { items } }),
  // 0.2.0 新增成员默认入队时间（现役 0–7 人 → Day1；满 8 人 → 今天）
  rosterDefaults: (id) => request(`/projects/${id}/roster/defaults`),
  // 0.2.0 在队区间（再次入队）：GET 全部区间，PUT 新增 / 关闭，POST 离队。
  tenure: (id) => request(`/projects/${id}/tenure`),
  putTenure: (id, body) => request(`/projects/${id}/tenure`, { method: "PUT", body }),
  leaveMember: (id, body) => request(`/projects/${id}/tenure/leave`, { method: "POST", body }),
  deleteTenure: (id, spanId) => request(`/projects/${id}/tenure/${spanId}`, { method: "DELETE" }),
  // B2-A：第一段删除仍是 character 路径，追加 identity_id 区分同一角色的多个身份。
  clearPrimaryTenure: (id, characterId, identityId = null) => {
    const q = identityId != null && identityId !== ""
      ? `?identity_id=${encodeURIComponent(identityId)}` : "";
    return request(`/projects/${id}/tenure/primary/${encodeURIComponent(characterId)}${q}`, {
      method: "DELETE",
    });
  },
  // P0 名单分配：一个身份可以有多条「正式 / 试用 / 替补 / 小号」生效区间。
  // 后端未完成时 GET 可能 404，调用方按空列表降级，不影响名册主流程。
  // assignments(id) = GET 列表；assignments(id, body) = POST 新建（兼容两种调用约定）。
  assignments: (id, body) => (body === undefined
    ? request(`/projects/${id}/assignments`)
    : request(`/projects/${id}/assignments`, { method: "POST", body })),
  assignmentCreate: (id, body) => request(`/projects/${id}/assignments`, {
    method: "POST", body,
  }),
  assignmentUpdate: (assignmentId, body) => request(
    `/assignments/${encodeURIComponent(assignmentId)}`,
    { method: "PATCH", body },
  ),
  assignmentDelete: (assignmentId) => request(
    `/assignments/${encodeURIComponent(assignmentId)}`,
    { method: "DELETE" },
  ),
  // 0.2.0 名册时间线：8 条固定位置行，x = Day1 → 今天
  timeline: (id, start = "", end = "") => {
    const q = new URLSearchParams();
    if (start) q.set("start", start);
    if (end) q.set("end", end);
    const query = q.toString();
    return request(`/projects/${id}/timeline${query ? `?${query}` : ""}`);
  },
  health: () => request("/health"),
  // 0.1.9 项目已导入报告里出现过的副本（设置页「副本」下拉框）。
  encounters: (id) => request(`/projects/${id}/encounters`),
  // beta4-B1：候选名册分页 + 搜索；后端始终返回 {items,total,page,page_size,pages,has_more}，
  // 旧后端可能返回裸数组，页面侧用 normalizeListPayload 兼容两种形状。
  rosterCandidates: (id, { q = "", page = 1, pageSize = 50 } = {}) => {
    const params = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
    if (q) params.set("q", String(q));
    return request(`/projects/${id}/candidates?${params.toString()}`);
  },
  // 同步拉取（旧）：一次性把勾选的角色加进名册并回填历史。
  addRosterFromLogs: (id, items) => request(`/projects/${id}/roster/from-logs`, { method: "POST", body: { items } }),
  // beta4-B1 异步拉取：立即返回 job 对象，前端轮询 /jobs/{id} 直到 done / error。
  addRosterFromLogsAsync: (id, items) => request(`/projects/${id}/roster/from-logs/async`, {
    method: "POST", body: { items },
  }),
  // 0.6.0 角色属于项目：主接口全部走 /projects/{id}/characters。
  // 旧 /characters 现在必须带 project_id；前端不再使用。
  characters: (projectId, q = "") => request(
    `/projects/${encodeURIComponent(projectId)}/characters${q ? `?q=${encodeURIComponent(q)}` : ""}`,
  ),
  createCharacter: (projectId, body) => request(
    `/projects/${encodeURIComponent(projectId)}/characters`, { method: "POST", body },
  ),
  patchCharacter: (projectId, characterId, body) => request(
    `/projects/${encodeURIComponent(projectId)}/characters/${encodeURIComponent(characterId)}`,
    { method: "PATCH", body },
  ),
  deleteCharacter: (projectId, characterId) => request(
    `/projects/${encodeURIComponent(projectId)}/characters/${encodeURIComponent(characterId)}`,
    { method: "DELETE" },
  ),

  // B1-1：带 week=YYYY-MM-DD 读取本周有效规则（有覆盖返回覆盖行，否则全局）；
  // 不带 week 仍是全局规则。响应行额外带 week_start / override。
  rules: (id, week = "") => request(`/projects/${id}/schedule/rules${week
    ? `?week=${encodeURIComponent(week)}` : ""}`),
  // 带 week 的 PUT 只替换该周覆盖（空数组 = 删除覆盖回退全局），并只重生成该周。
  putRules: (id, rules, week = "") => request(`/projects/${id}/schedule/rules${week
    ? `?week=${encodeURIComponent(week)}` : ""}`, { method: "PUT", body: { rules } }),
  regenerateWeek: (id, week) => request(`/projects/${id}/schedule/regenerate?week=${encodeURIComponent(week)}`, {
    method: "POST", body: { week_start: week },
  }),
  occurrences: (id, start, end) => request(`/projects/${id}/occurrences?start=${start}&end=${end}`),
  // P0 规则版本：按周覆盖的具名版本（label / starts_on / ends_on / 星期时间规则）。
  scheduleVersions: (id) => request(`/projects/${id}/schedule-versions`),
  scheduleVersionCreate: (id, body) => request(`/projects/${id}/schedule-versions`, {
    method: "POST", body,
  }),
  scheduleVersionUpdate: (versionId, body, projectId = null) => request(
    projectId != null
      ? `/projects/${encodeURIComponent(projectId)}/schedule-versions/${encodeURIComponent(versionId)}`
      : `/schedule-versions/${encodeURIComponent(versionId)}`,
    { method: "PATCH", body },
  ),
  scheduleVersionDelete: (versionId, projectId = null) => request(
    projectId != null
      ? `/projects/${encodeURIComponent(projectId)}/schedule-versions/${encodeURIComponent(versionId)}`
      : `/schedule-versions/${encodeURIComponent(versionId)}`,
    { method: "DELETE" },
  ),
  calendar: (id, start, end) => {
    const q = new URLSearchParams({ start, end });
    return request(`/projects/${id}/calendar?${q.toString()}`);
  },
  createExtra: (id, start, end) => request(`/projects/${id}/occurrences`, {
    method: "POST", body: { action: "extra", start_at: start, end_at: end },
  }),

  // 0.1.6 统一「调整」：正常上班 / 加练 / 调班 / 取消本次 + 人员；恢复默认清空调整。
  occurrenceGet: (id) => request(`/occurrences/${id}`),
  adjustOccurrence: (id, body) => request(`/occurrences/${id}/adjust`, { method: "POST", body }),
  resetOccurrence: (id) => request(`/occurrences/${id}/reset`, { method: "POST" }),
  // 0.2.0-beta4-A：删除临时加练（kind=extra）。
  deleteOccurrence: (id) => request(`/occurrences/${id}`, { method: "DELETE" }),
  // P0 交接：本班次是否含交接；PUT 同时兼容 { enabled } / { has_handover } 两种后端口径。
  occurrenceHandover: (id, body) => request(`/occurrences/${id}/handover`, {
    method: "PUT", body,
  }),
  // 0.5.0 无记录确认：显式确认「这班没有记录」（空人员 = 只落确认状态）。
  confirmOccurrence: (id, body = { expected: [], actual: [], leave: [] }) => request(
    `/occurrences/${id}/confirm`, { method: "POST", body },
  ),
  // 日备注：GET 读取 / PUT { text } 保存 / DELETE 清除；后端未上线时调用方按 404 降级。
  dayNote: (id, date) => request(
    `/projects/${id}/day-notes/${encodeURIComponent(date)}`,
  ),
  // 后端口径：PUT { text }；空文本 = 删除该日备注。
  saveDayNote: (id, date, text) => request(
    `/projects/${id}/day-notes/${encodeURIComponent(date)}`,
    { method: "PUT", body: { text } },
  ),
  deleteDayNote: (id, date) => request(
    `/projects/${id}/day-notes/${encodeURIComponent(date)}`,
    { method: "DELETE" },
  ),

  // 0.1.4：场次分页；默认返回 {items,total,page,pages,page_size}，legacy=1 才返回旧数组。
  sessions: (id, { page = 1, pageSize = 20, legacy = false, start = null, end = null } = {}) => {
    const q = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
    if (legacy) q.set("legacy", "1");
    if (start != null) q.set("start", String(start));
    if (end != null) q.set("end", String(end));
    return request(`/projects/${id}/sessions?${q.toString()}`);
  },
  // 绑定本项目的群列表（插件 Store 数据，经内部 API 提供）。
  bindings: (id) => request(`/projects/${id}/bindings`),
  // 向绑定群发送一条测试提醒；返回 {sent: 送达群数}。
  reminderTest: (id) => request(`/projects/${id}/reminder-test`, { method: "POST" }),
  patchSession: (id, kind) => request(`/sessions/${id}`, { method: "PATCH", body: { kind } }),
  // 0.1.8 单场位置覆盖：GET 返回有效位置，PUT 整体替换（空 = 回到名册默认）。
  sessionPositions: (id) => request(`/sessions/${id}/positions`),
  putSessionPositions: (id, items) => request(`/sessions/${id}/positions`, { method: "PUT", body: { items } }),
  fights: (id, sessionId, { limit = null, offset = 0, since = null, recentDays = null } = {}) => {
    const q = new URLSearchParams();
    if (sessionId) q.set("session_id", String(sessionId));
    if (limit != null) q.set("limit", String(limit));
    if (offset) q.set("offset", String(offset));
    // 0.6.0 看板：只看某个时间点之后的战斗（UTC 毫秒），减少长项目拉取量。
    if (since != null) q.set("since", String(since));
    // 0.6.0 看板：以最后一场战斗为基准的最近 N 天（后端算，空项目不报错）。
    if (recentDays != null) q.set("recent_days", String(recentDays));
    const query = q.toString();
    return request(`/projects/${id}/fights${query ? `?${query}` : ""}`);
  },
  fight: (id) => request(`/fights/${id}`),
  // 0.2.0-beta4-B2-B：单场位置覆盖（按身份；GET 返回有效位置 + 身份默认位置）。
  // 老后端没有该接口时返回 404/405，页面按只读降级。
  fightPositions: (id) => request(`/fights/${id}/positions`),
  putFightPositions: (id, items) => request(`/fights/${id}/positions`, {
    method: "PUT", body: { items },
  }),

  // 0.1.6：已导入报告分页；默认返回 {items,total,page,pages,page_size}，legacy=1 才返回旧数组。
  reports: (id, { page = 1, pageSize = 20, legacy = false } = {}) => {
    const q = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
    if (legacy) q.set("legacy", "1");
    return request(`/projects/${id}/reports?${q.toString()}`);
  },
  attendanceSummary: (id) => request(`/projects/${id}/attendance-summary`),
  importReports: (id, inputs) => request(`/projects/${id}/reports`, { method: "POST", body: { inputs } }),
  syncReport: (id) => request(`/reports/${id}/sync`, { method: "POST" }),
  deleteReport: (id) => request(`/reports/${id}`, { method: "DELETE" }),

  // scope=all（全部战斗，默认）/ range（from/to）。
  reportData: (id, { from = "", to = "", phases = "all", scope = "" } = {}) => {
    const q = new URLSearchParams({ phases });
    if (scope) q.set("scope", scope);
    if (from) q.set("from", from);
    if (to) q.set("to", to);
    return request(`/projects/${id}/report-data?${q.toString()}`);
  },
  prefs: (id) => request(`/projects/${id}/prefs`),
  savePrefs: (id, body) => request(`/projects/${id}/prefs`, { method: "PUT", body }),
  // 0.1.8：上传者预览支持日期区间（from/to，ISO 日期）、FFLogs 分页（page）与
  // 1..200 的 limit；encounterId 为项目副本筛选（数字 encounterID）。
  // beta4-B1：按「最近份数」count 一次拉取；填了自定义日期区间就带 from/to（YYYY-MM-DD）
  // 一次查询；标题 / 副本筛选再在前端本地做。encounterId 默认 0 = 本次不按项目副本过滤
  // （显式 0 是后端既有约定）。
  previewReports: (id, { userId = "", count = 50, days = 365, limit = null, page = 1,
                         from = "", to = "", encounterId = 0 } = {}) => {
    const size = limit != null ? limit : count;
    const q = new URLSearchParams({
      days: String(days), limit: String(size), page: String(page),
    });
    if (userId) q.set("user_id", String(userId));
    if (from) q.set("from", String(from));
    if (to) q.set("to", String(to));
    if (encounterId !== null && encounterId !== undefined && encounterId !== "") {
      q.set("encounter_id", String(encounterId));
    }
    return request(`/projects/${id}/reports/preview?${q.toString()}`);
  },
  bulkImport: (id, codes) => request(`/projects/${id}/reports/bulk`, { method: "POST", body: { codes } }),

  restoreBackup: (data) => request("/admin/backup/restore", { method: "POST", body: data }),
  backupFull: () => request("/admin/backup/full"),
  backupProject: (id) => request(`/projects/${id}/backup`),

  watches: (id) => request(`/projects/${id}/watches`),
  createWatch: (id, body) => request(`/projects/${id}/watches`, { method: "POST", body }),
  // beta4-B1：一次添加多个 FFLogs 用户（每个用户一行监控）。
  createWatchesBulk: (id, body) => request(`/projects/${id}/watches/bulk`, { method: "POST", body }),
  patchWatch: (watchId, body) => request(`/watches/${watchId}`, { method: "PATCH", body }),
  deleteWatch: (watchId) => request(`/watches/${watchId}`, { method: "DELETE" }),

  fflogsStatus: () => request("/system/fflogs-status"),
  renderBrowserStatus: () => request("/system/render-browser"),
  probeRenderBrowser: () => request("/system/render-browser/probe", { method: "POST", body: {} }),
  installRenderBrowser: (mirror) => request("/system/render-browser/install", {
    method: "POST", body: { mirror: !!mirror },
  }),
  logs: ({ limit = 300, level = "", q = "" } = {}) => {
    const params = new URLSearchParams({ limit: String(limit) });
    if (level) params.set("level", level);
    if (q) params.set("q", q);
    return request(`/system/logs?${params.toString()}`);
  },
  jobs: () => request("/jobs"),
  /**
   * beta4-B1 后台任务轮询（报告导入 / 名册拉取共用）。
   * 返回最终 job；`{status:"gone"}` 表示任务已从注册表淘汰，`{status:"timeout"}` 表示超时，
   * `{status:"error", error}` 表示轮询本身失败。调用方自行 toast / 刷新。
   */
  waitForJob: (jobId, { interval = 1500, maxWaitMs = 15 * 60_000, onProgress } = {}) => {
    const deadline = Date.now() + maxWaitMs;
    return new Promise((resolve) => {
      const tick = async () => {
        if (Date.now() > deadline) { resolve({ status: "timeout" }); return; }
        let job = null;
        try {
          const jobs = await request("/jobs");
          job = (Array.isArray(jobs) ? jobs : []).find((row) => row && String(row.id) === String(jobId)) || null;
        } catch (e) {
          resolve({ status: "error", error: e.message });
          return;
        }
        if (!job) { resolve({ status: "gone" }); return; }
        if (job.status === "done" || job.status === "error") { resolve(job); return; }
        if (onProgress) {
          try { onProgress(job); } catch { /* 进度展示失败不影响任务本身 */ }
        }
        setTimeout(tick, interval);
      };
      setTimeout(tick, interval);
    });
  },
  // 阶段元数据（进度页读取 canonical 阶段）。
  phases: (id) => request(`/projects/${id}/phases`),
};
