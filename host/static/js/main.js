import { $, el, fmtNum, formatTime, iconHtml, iconLabel, toast, openModal, closeModal, closeLightbox,
  unlockInput, lockInput, lockInputReadonly, showReadonlyBar, autoGrowInput, scrollBottom, updateScrollBottomBtn,
  setChatAutoFollow, positionScrollBtn, resetTokenStats, setSessionTokens, setSpeedDisplay, showStopButton,
} from "./util.js";
import { apiGet, apiPost, apiPatch, apiDelete, readSseStream } from "./api.js";
import { createInitialTaskState, reduceTaskEvent } from "./core/reducer.js";
import { normalizeRailItem, historyOutcome } from "./core/workflow.js";
import { initWorkflow } from "./workflow.js";
import { initTrace } from "./trace.js";
import { configureForms, openFormModal, openCheckpointItem, openCheckpointFromState, handleFormDraftEvent,
  notifyFormClosedByCp, closeTaskInputModal, closeTaskFormForSessionSwitch, dismissTaskInputModal } from "./forms.js";
import { initChat, welcomeHTML } from "./chat.js";
import { initManager } from "./manager.js";
import { initSettings } from "./settings.js";
import { initHandoff, renderLineageBanner } from "./handoff.js";
import { initAuth, isAdmin } from "./auth.js";

let sessionId = null;
let sessionCache = [];
let maxSuspended = 1;
let suspendedFromServer = null;
let taskMode = false;
let taskLive = false;
let taskState = null;
let taskContextStats = null;
let currentLineage = [];
let prevChatSid = null;
let streamGen = 0;
let taskAbortCtrl = null;
let taskReconnectTimer = null;
let taskReconnectDelay = 1500;
let watchdogTimer = null;
let lastByteAt = 0;
let lastReattachAt = 0;
let sseCursor = 0;
let sessionPollTimer = null;
let lastSessionSig = "";
let enteringApp = false;
let lastReconcileAt = 0;
const autoOpenedCp = new Set();

const workflow = initWorkflow({
  getTaskState: () => taskState,
  isTaskLive: () => taskLive,
  isTaskTerminal: () => !!(taskState?.outcome) || !taskLive,
  onOpenInput: (item) => openCheckpointItem(item),
  onUseDefaults: (item) => useDefaults(item),
  onHandoff: () => handoff.open(sessionId),
  onReturnChat: () => returnToChat(),
  onAbort: () => abortTask(),
});

const trace = initTrace({
  getTaskState: () => taskState,
  onOpenCheckpoint: (cpId) => openCheckpointFromState(taskState, cpId),
  onUseDefaults: () => useDefaults(null),
  onAbort: () => abortTask(),
  onRespondText: (text) => respondText(text),
});

const chat = initChat({
  getSessionId: () => sessionId,
  isTaskMode: () => taskMode,
  refreshSessions: () => loadSessionList(),
});

const manager = initManager({ getSessionId: () => sessionId });
const settings = initSettings({ isAdmin: () => isAdmin() });
const handoff = initHandoff({
  getSessionId: () => sessionId,
  getTaskState: () => taskState,
  canStartCurrent: () => canRestartCurrent(),
  onHandoffDone: async (res) => {
    if (res?.lineage) currentLineage = [...(Array.isArray(currentLineage) ? currentLineage : []), res.lineage].slice(-20);
    renderLineageBanner(currentLineage);
    if (res?.restarted && sessionId) {
      await openSession(sessionId);
      return;
    }
    await loadSessionList();
  },
});
const auth = initAuth({ onAuthenticated: () => enterApp() });

function taskStateOf(s) {
  const st = s?.task_state;
  return st && (st.status === "running" || st.status === "waiting") ? st : null;
}

function suspendedTaskSession() {
  return sessionCache.find((s) => taskStateOf(s)) || null;
}

function suspendedMessage(s) {
  const st = s.task_state || {};
  return `已有未完成任务「${st.task_name || s.title || ""}」（会话 ${s.id}）${st.status === "waiting" ? "正挂在检查点等回答" : "还在后台执行"}。同时最多允许挂起 ${maxSuspended} 个任务，请先完成或中止它。`;
}

function formatTaskStatusText(outcome) {
  if (outcome === "done") return "任务已完成（只读回看）";
  if (outcome === "not_delivered") return "未交付收束：确认环节选择不交付，已保留既有结果（只读）";
  if (outcome === "stopped") return "任务已停止（只读）";
  return "任务已结束（只读）";
}

function applyTaskReadonly(state, fallbackText) {
  taskLive = false;
  trace.closeQuestionCard();
  workflow.refreshStatus(state, false);
  lockInputReadonly(fallbackText || formatTaskStatusText(state.outcome));
}

function renderSessionList(items) {
  const list = $("sessionList");
  if (!list) return;
  list.textContent = "";
  if (!items.length) {
    list.innerHTML = '<div class="session-empty muted">暂无对话</div>';
    return;
  }
  for (const s of items) {
    const row = el("div", "session-item" + (s.id === sessionId ? " active" : "") + (s.kind === "task" ? " is-task" : ""));
    row.dataset.sid = s.id;
    row.title = `${s.title || "新对话"}\n创建：${formatTime(s.created_at)}`;
    row.setAttribute("role", "button");
    row.tabIndex = 0;
    if (s.id === sessionId) row.setAttribute("aria-current", "true");
    const open = () => openSession(s.id);
    row.addEventListener("click", open);
    row.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); open(); } });

    const main = el("div", "session-item-main");
    const title = el("div", "session-item-title");
    if (s.kind === "task") title.innerHTML = iconHtml("i-clipboard", 12) + " ";
    title.appendChild(document.createTextNode(s.title || "新对话"));
    const meta = el("div", "session-item-meta");
    meta.textContent = `${s.message_count || 0} ${s.kind === "task" ? "事件" : "轮"}`;
    main.append(title, meta);
    row.appendChild(main);

    const st = taskStateOf(s);
    if (st) {
      const dot = el("span", "session-task-dot" + (st.status === "waiting" ? " waiting" : ""));
      dot.title = st.status === "waiting" ? `任务「${st.task_name}」挂起中：等待应答` : `任务「${st.task_name}」执行中`;
      row.appendChild(dot);
    }
    const actions = el("div", "session-item-actions");
    const ren = el("button", "session-item-action"); ren.type = "button"; ren.title = "重命名";
    ren.innerHTML = iconHtml("i-pen", 13);
    ren.addEventListener("click", (e) => { e.stopPropagation(); renameSession(s.id, s.title); });
    const del = el("button", "session-item-action"); del.type = "button"; del.title = "删除";
    del.innerHTML = iconHtml("i-trash", 13);
    del.addEventListener("click", (e) => { e.stopPropagation(); deleteSession(s.id); });
    actions.append(ren, del);
    row.appendChild(actions);
    list.appendChild(row);
  }
}

async function loadSessionList(forceRender = false) {
  try {
    const data = await apiGet("/api/sessions");
    const items = Array.isArray(data.sessions) ? data.sessions : [];
    sessionCache = items;
    maxSuspended = Number(data.max_suspended) || 1;
    suspendedFromServer = data.suspended_task || null;
    const sig = items.map((s) => `${s.id}|${s.title}|${s.kind}|${s.message_count}|${s.task_state?.status || ""}`).join(";");
    if (forceRender || sig !== lastSessionSig) {
      lastSessionSig = sig;
      renderSessionList(items);
    }
    if (items.some(taskStateOf) && !sessionPollTimer) sessionPollTimer = setInterval(() => { if (!document.hidden) loadSessionList(); }, 5000);
    else if (!items.some(taskStateOf) && sessionPollTimer) { clearInterval(sessionPollTimer); sessionPollTimer = null; }
    manager.refreshManagerState().catch(() => {});
  } catch { /* offline */ }
}

async function renameSession(sid, oldTitle) {
  const title = prompt("重命名会话：", oldTitle || "");
  if (title === null || !title.trim()) return;
  try { await apiPatch(`/api/session/${encodeURIComponent(sid)}`, { title: title.trim() }); await loadSessionList(true); }
  catch (e) { toast("重命名失败：" + e.message, { kind: "error" }); }
}

async function deleteSession(sid) {
  const target = sessionCache.find((s) => s.id === sid);
  const warn = taskStateOf(target || {}) ? "任务还未结束，删除会一并中止且不可恢复。" : "删除后不可恢复。";
  if (!confirm(`确定要删除这个会话吗？${warn}`)) return;
  try {
    await apiDelete(`/api/session/${encodeURIComponent(sid)}`);
    if (sessionId === sid) {
      detachTaskStream();
      sessionId = null;
      await loadSessionList(true);
      const next = sessionCache[0];
      if (next) await openSession(next.id);
      else await createAndOpenChatSession();
    } else await loadSessionList(true);
  } catch (e) { toast("删除失败：" + e.message, { kind: "error" }); }
}

async function createChatSession() {
  const data = await apiPost("/api/session", { kind: "chat" });
  return data.session_id;
}

async function createAndOpenChatSession() {
  const sid = await createChatSession();
  await loadSessionList(true);
  await openSession(sid);
}

async function openSession(sid) {
  if (!sid) return;
  detachTaskStream();
  closeTaskFormForSessionSwitch();
  trace.clear();
  workflow.consoleShow(false);
  sessionId = sid;
  renderSessionList(sessionCache);
  try {
    const s = await apiGet(`/api/session/${encodeURIComponent(sid)}`);
    if (s.kind === "task") await renderTaskSession(s, sid);
    else await renderChatSession(s, sid);
  } catch (e) {
    toast("打开会话失败：" + e.message, { kind: "error" });
  }
}

async function renderChatSession(s, sid) {
  taskMode = false;
  taskLive = false;
  taskState = null;
  workflow.showTaskRail(false);
  workflow.refreshConsoleEntry(null, false);
  $("consoleFab")?.classList.add("hidden");
  showReadonlyBar(false);
  chat.loadChatSession(s, sid);
  await loadSessionList();
  manager.refreshManagerState().catch(() => {});
}

function fillFallbackFromSnapshot(state, st, data, terminal) {
  const flow = st.flow || {};
  if (!state.taskId) state.taskId = st.task_id || "";
  if (!state.taskName) state.taskName = st.task_name || data.title || "任务";
  if (!state.plan.steps.length && Array.isArray(flow.steps)) {
    state.plan.steps = flow.steps.map(String);
    state.plan.meta = Array.isArray(flow.meta) ? flow.meta.slice() : [];
    state.plan.index = typeof flow.index === "number" ? flow.index : -1;
  }
  if (!state.railItems.length && Array.isArray(st.rail)) {
    state.railItems = st.rail.map((r) => normalizeRailItem(r, terminal));
  }
  if (!state.cards.length && Array.isArray(st.cards)) state.cards = st.cards.slice();
  if (!state.usage.calls && st.usage) Object.assign(state.usage, st.usage);
  if (!state.consoleState.lines.length && Array.isArray(st.console) && st.console.length) {
    state.consoleState.lines = st.console.map(String);
    state.consoleState.total = st.console.length;
    state.consoleState.meta = Object.assign({}, st.console_meta || {});
  }
  if (!state.timeline.length && Array.isArray(st.progress)) {
    for (const line of st.progress.slice(-120)) {
      const text = typeof line === "object" ? line.text : line;
      reduceTaskEvent(state, { type: "task_progress", content: text || "", kind: typeof line === "object" ? line.kind : undefined });
    }
  }
  if (!state.outcome && terminal) {
    const mapped = historyOutcome(st.status);
    if (mapped) { state.outcome = mapped; state.status = mapped; }
  }
}

async function renderTaskSession(s, sid) {
  taskMode = true;
  taskState = createInitialTaskState(sid);
  const events = Array.isArray(s.events) ? s.events : [];
  for (const ev of events) reduceTaskEvent(taskState, ev);
  sseCursor = events.length;
  const st = s.task_state || {};
  const liveExpected = !!s.task_live && !taskState.outcome
    && (!st.status || st.status === "running" || st.status === "waiting");
  taskLive = liveExpected;
  fillFallbackFromSnapshot(taskState, st, s, !liveExpected);
  if (!taskState.taskName) taskState.taskName = st.task_name || s.title || "任务";
  taskContextStats = st.context_stats || null;
  currentLineage = Array.isArray(s.lineage) ? s.lineage : (s.lineage ? [s.lineage] : []);

  resetTokenStats();
  setSpeedDisplay(0, null);
  chat.setZwcadBindings([], 3);
  workflow.renderAll(taskState, { taskLive: liveExpected, terminal: !liveExpected, taskName: taskState.taskName, contextStats: taskContextStats });
  trace.renderFull(taskState);
  renderLineageBanner(currentLineage);
  if (liveExpected) {
    trace.renderActiveCheckpoint(taskState, true);
    attachTaskStream(sid, sseCursor);
    maybeAutoOpenForm(taskState.checkpoint);
  } else {
    applyTaskReadonly(taskState);
  }
  const u = taskState.usage || {};
  if (u.prompt || u.completion) setSessionTokens(u.prompt, u.completion, false);
  workflow.paintUsage(taskState);
  fetchContextStats(sid);
  await loadSessionList();
  manager.refreshManagerState().catch(() => {});
}

async function fetchContextStats(sid) {
  try {
    const st = await apiGet(`/api/task/${encodeURIComponent(sid)}/state`);
    if (sessionId !== sid) return;
    if (st?.context_stats) { taskContextStats = st.context_stats; workflow.setContextStats(taskContextStats); }
  } catch { /* optional */ }
}

function maybeAutoOpenForm(cp) {
  if (!cp || cp.resolved || cp.mode !== "form") return;
  const key = `${sessionId}:${cp.cp_id ?? cp.checkpoint_id}`;
  if (autoOpenedCp.has(key)) return;
  autoOpenedCp.add(key);
  const sid = sessionId;
  setTimeout(() => {
    if (sessionId !== sid || !taskState?.checkpoint || taskState.checkpoint.resolved) return;
    if (taskState.checkpoint.cp_id !== cp.cp_id) return;
    openFormModal(taskState.checkpoint);
  }, 80);
}

function detachTaskStream() {
  streamGen += 1;
  if (taskAbortCtrl) { try { taskAbortCtrl.abort(); } catch { /* ignore */ } taskAbortCtrl = null; }
  if (taskReconnectTimer) { clearTimeout(taskReconnectTimer); taskReconnectTimer = null; }
  if (watchdogTimer) { clearInterval(watchdogTimer); watchdogTimer = null; }
}

function streamAlive(gen, sid) {
  return gen === streamGen && sessionId === sid && taskMode && taskLive;
}

function scheduleTaskReconnect(sid, gen, reason) {
  if (!streamAlive(gen, sid) || taskState?.outcome) return;
  clearTimeout(taskReconnectTimer);
  const wait = taskReconnectDelay;
  taskReconnectDelay = Math.min(taskReconnectDelay * 2, 15000);
  workflow.setStatus(`事件流断开（${reason}），${(wait / 1000).toFixed(1)}s 后重连…`);
  taskReconnectTimer = setTimeout(() => {
    taskReconnectTimer = null;
    if (streamAlive(gen, sid)) connectTaskStreamOnce(sid, gen);
  }, wait);
}

async function handleStreamEndedCleanly(sid, gen) {
  if (!streamAlive(gen, sid)) return;
  try {
    const st = await apiGet(`/api/task/${encodeURIComponent(sid)}/state`);
    if (st?.context_stats) { taskContextStats = st.context_stats; workflow.setContextStats(taskContextStats); }
  } catch { /* ignore */ }
  if (!streamAlive(gen, sid)) return;
  const s = await apiGet(`/api/session/${encodeURIComponent(sid)}`).catch(() => null);
  if (!s || !streamAlive(gen, sid)) return;
  const stStatus = s.task_state?.status || "";
  const stillLive = !!s.task_live && (stStatus === "running" || stStatus === "waiting" || !stStatus);
  if (stillLive) scheduleTaskReconnect(sid, gen, "服务端提前结束事件流");
  else await renderTaskSession(s, sid);
}

async function connectTaskStreamOnce(sid, gen) {
  if (!streamAlive(gen, sid)) return;
  const ctrl = new AbortController();
  taskAbortCtrl = ctrl;
  lastByteAt = Date.now();
  let endedCleanly = false;
  try {
    const resp = await fetch(`/api/task/${encodeURIComponent(sid)}/events?since=${sseCursor}`, {
      signal: ctrl.signal, credentials: "same-origin",
    });
    if (resp.status === 404) {
      taskLive = false;
      if (sessionId === sid) workflow.setStatus("服务端已无内存中的运行流（可能重启过），以持久化记录为准");
      const s = await apiGet(`/api/session/${encodeURIComponent(sid)}`).catch(() => null);
      if (s && sessionId === sid) await renderTaskSession(Object.assign({}, s, { task_live: false }), sid);
      return;
    }
    if (!resp.ok || !resp.body) throw new Error(`HTTP ${resp.status}`);
    taskReconnectDelay = 1500;
    await readSseStream(resp.body, (ev) => {
      if (!streamAlive(gen, sid)) return;
      if (ev.type === "task_stream_end") { endedCleanly = true; return; }
      sseCursor += 1;
      applyLiveTaskEvent(ev);
    }, () => { lastByteAt = Date.now(); });
    if (!streamAlive(gen, sid)) return;
    if (endedCleanly) await handleStreamEndedCleanly(sid, gen);
    else scheduleTaskReconnect(sid, gen, "连接被关闭");
  } catch (e) {
    if (e?.name === "AbortError" || !streamAlive(gen, sid)) return;
    scheduleTaskReconnect(sid, gen, e.message || "网络错误");
  }
}

function attachTaskStream(sid, since) {
  detachTaskStream();
  taskLive = true;
  sseCursor = typeof since === "number" ? since : 0;
  taskReconnectDelay = 1500;
  const gen = streamGen;
  connectTaskStreamOnce(sid, gen);
  watchdogTimer = setInterval(() => {
    if (!streamAlive(gen, sid)) { clearInterval(watchdogTimer); watchdogTimer = null; return; }
    const now = Date.now();
    if (now - lastByteAt > 45000 && now - lastReattachAt > 20000) {
      lastReattachAt = now;
      workflow.setStatus("事件流 45s 无响应，正在重连并对账…");
      if (taskAbortCtrl) taskAbortCtrl.abort();
      connectTaskStreamOnce(sid, gen);
    }
  }, 5000);
}

function applyLiveTaskEvent(ev) {
  if (!taskState) return;
  const type = ev.type;
  reduceTaskEvent(taskState, ev);

  if (type === "task_start") {
    taskLive = true;
    closeTaskInputModal(true);
    trace.clear();
    resetTokenStats();
    workflow.renderAll(taskState, { taskLive: true, taskName: taskState.taskName || "任务" });
    trace.renderFull(taskState);
    trace.renderActiveCheckpoint(taskState, true);
    return;
  }
  if (type === "task_usage") workflow.paintUsage(taskState, true);
  else if (type === "task_card") workflow.renderCards(taskState);
  else if (type === "task_artifact") {
    workflow.renderRail(taskState, false);
    trace.sync(taskState, ev);
  } else if (type === "task_progress" || type === "task_reasoning") {
    trace.sync(taskState, ev);
  } else if (type === "task_plan") {
    workflow.renderRail(taskState, false);
    workflow.refreshConsoleEntry(taskState, true);
  } else if (type === "task_step") {
    trace.closeQuestionCard();
    workflow.renderRail(taskState, false);
  } else if (type === "checkpoint") {
    trace.sync(taskState, ev);
    workflow.renderRail(taskState, false);
    trace.renderActiveCheckpoint(taskState, true);
    maybeAutoOpenForm(taskState.checkpoint);
  } else if (type === "checkpoint_resolved") {
    notifyFormClosedByCp(ev.cp_id ?? ev.checkpoint_id);
    trace.closeQuestionCard();
    trace.sync(taskState, ev);
    workflow.renderRail(taskState, false);
    trace.renderActiveCheckpoint(taskState, true);
  } else if (type === "form_draft") {
    handleFormDraftEvent(ev);
    workflow.renderRail(taskState, false);
  } else if (type === "task_abort") {
    workflow.renderRail(taskState, false);
    trace.markAborting();
  } else if (type === "task_done" || type === "task_error") {
    const wasLive = taskLive;
    trace.sync(taskState, ev);
    closeTaskInputModal(true);
    trace.closeQuestionCard();
    workflow.renderRail(taskState, true);
    workflow.renderCards(taskState);
    workflow.paintUsage(taskState, false);
    workflow.refreshConsoleEntry(taskState, true);
    applyTaskReadonly(taskState);
    detachTaskStream();
    if (wasLive) loadSessionList(true);
  } else if (type === "task_console_begin" || type === "task_console" || type === "task_console_end") {
    workflow.refreshConsoleEntry(taskState, true);
    if (workflow.isConsoleOpen() || type !== "task_console") workflow.renderConsole(taskState);
  }
  workflow.refreshStatus(taskState, taskLive);
  workflow.updateHeaderActions(taskState);
}

async function reconcileTaskNow() {
  if (!taskMode || !sessionId || !taskLive || !taskState) return;
  const sid = sessionId;
  try {
    const st = await apiGet(`/api/task/${encodeURIComponent(sid)}/state`);
    if (sessionId !== sid || !taskLive) return;
    if (st.context_stats) { taskContextStats = st.context_stats; workflow.setContextStats(taskContextStats); }
    if (st.usage) { Object.assign(taskState.usage, st.usage); workflow.paintUsage(taskState, false); }
    const terminal = st.status === "done" || st.status === "failed" || st.status === "stopped" || st.status === "not_delivered";
    if (terminal || st.alive === false) {
      const s = await apiGet(`/api/session/${encodeURIComponent(sid)}`).catch(() => null);
      if (s && sessionId === sid) { detachTaskStream(); await renderTaskSession(s, sid); }
    }
  } catch { /* offline */ }
}

async function respondTask(body) {
  const sid = sessionId;
  return apiPost(`/api/task/${encodeURIComponent(sid)}/respond`, body);
}

async function respondText(text) {
  try {
    const res = await respondTask({ text: String(text == null ? "" : text) });
    if (res && res.ok === false) return false;
    return true;
  } catch (e) {
    toast("提交未成功：" + e.message, { kind: "error" });
    return false;
  }
}

async function useDefaults() {
  try {
    const res = await respondTask({ use_defaults: true });
    if (res && res.ok === false) {
      toast("默认值提交未通过校验，请打开参数表单查看具体提示", { kind: "warn" });
      if (taskState?.checkpoint) openFormModal(taskState.checkpoint);
      return false;
    }
    return true;
  } catch (e) {
    toast("提交默认值失败：" + e.message, { kind: "error" });
    return false;
  }
}

async function abortTask() {
  if (!sessionId || !taskMode) return;
  if (!confirm("确定中止这个任务吗？已生成的产物仍然保留并可下载。")) return;
  try {
    await apiPost(`/api/task/${encodeURIComponent(sessionId)}/stop`);
    if (taskState) {
      taskState.plan.aborting = true;
      workflow.renderRail(taskState, false);
      workflow.refreshStatus(taskState, true);
      trace.markAborting();
    }
  } catch (e) { toast("中止失败：" + e.message, { kind: "error" }); }
}

function canRestartCurrent() {
  return !!(taskState?.taskId && !taskLive);
}

async function startTaskInSession(taskId, taskName) {
  closeModal("taskModal");
  const fromSid = sessionId;
  const fromIsTask = (sessionCache.find((s) => s.id === fromSid) || {}).kind === "task";
  const susp = suspendedTaskSession();
  if (susp) {
    toast(suspendedMessage(susp), { kind: "warn", duration: 12000 });
    return;
  }
  try {
    const created = await apiPost("/api/session", { kind: "task" });
    const taskSid = created.session_id;
    prevChatSid = fromSid && fromSid !== taskSid && !fromIsTask ? fromSid : prevChatSid;
    const res = await apiPost(`/api/task/${encodeURIComponent(taskSid)}/start`, { task_id: taskId });
    const targetSid = res.session_id || taskSid;
    await loadSessionList(true);
    await openSession(targetSid);
  } catch (e) {
    toast("任务启动失败：" + e.message, { kind: "error" });
    await loadSessionList(true);
  }
}

async function restartCurrentWithHandoff() {
  const taskId = taskState?.taskId;
  const sid = sessionId;
  if (!taskId || !sid) return;
  try {
    await apiPost(`/api/task/${encodeURIComponent(sid)}/start`, { task_id: taskId });
    await loadSessionList(true);
    await openSession(sid);
  } catch (e) { toast("启动失败：" + e.message, { kind: "error" }); }
}

async function openTaskPicker() {
  if (chat.isBusy()) { toast("对话正在生成回复，请先停止或等它结束。", { kind: "warn" }); return; }
  openModal("taskModal");
  const box = $("taskList");
  box.innerHTML = '<div class="task-empty muted">加载中…</div>';
  try {
    const data = await apiGet("/api/tasks");
    const tasks = data.tasks || [];
    box.textContent = "";
    if (!tasks.length) { box.innerHTML = '<div class="task-empty muted">没有可用任务</div>'; return; }
    for (const t of tasks) {
      const item = el("div", "task-item");
      item.setAttribute("role", "button");
      item.tabIndex = 0;
      item.innerHTML = `<div class="task-item-name"></div><div class="task-item-desc"></div>`;
      item.querySelector(".task-item-name").textContent = t.name || t.id;
      item.querySelector(".task-item-desc").textContent = t.description || "";
      if (t.skill) { const sk = el("div", "task-item-skill"); sk.textContent = "skill: " + t.skill; item.appendChild(sk); }
      if (t.has_inputs || (Array.isArray(t.inputs) && t.inputs.length) || (t.inputs && typeof t.inputs === "object" && (t.inputs.files?.length || t.inputs.patterns?.length))) {
        const badge = el("span", "task-handoff-badge");
        badge.textContent = "支持上游产物接续（声明了输入）";
        item.appendChild(badge);
      }
      const start = () => startTaskInSession(t.id, t.name || t.id);
      item.addEventListener("click", start);
      item.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); start(); } });
      box.appendChild(item);
    }
  } catch (e) { box.innerHTML = `<div class="task-empty muted">加载失败：${String(e.message).replace(/[<>]/g, "")}</div>`; }
}

async function returnToChat() {
  detachTaskStream();
  closeTaskFormForSessionSwitch();
  trace.clear();
  workflow.consoleShow(false);
  workflow.showTaskRail(false);
  taskMode = false;
  taskLive = false;
  taskState = null;
  let target = prevChatSid && sessionCache.find((s) => s.id === prevChatSid && s.kind !== "task") ? prevChatSid : null;
  prevChatSid = null;
  if (!target) target = (sessionCache.find((s) => s.kind !== "task") || {}).id || null;
  if (target) await openSession(target);
  else await createAndOpenChatSession();
}

async function handleComposerSend() {
  const input = $("msgInput");
  if (!taskMode) { await chat.sendChat(); return; }
  const text = String(input.value || "").trim();
  const cp = taskState?.checkpoint && !taskState.checkpoint.resolved && !taskState.outcome ? taskState.checkpoint : null;
  if (!cp) {
    toast("当前任务没有待答的文本检查点；如需补充指示可点右上角 Manager 转达。", { kind: "warn" });
    return;
  }
  if (cp.mode === "form") {
    if (/用默认值|使用默认值|默认参数|全部默认/.test(text)) {
      input.value = ""; autoGrowInput();
      await useDefaults();
    } else {
      toast("这一问请在参数表单里填写；如要整张沿用现值可输入「用默认值」或点右栏按钮。", { kind: "warn" });
      openCheckpointFromState(taskState, cp.cp_id);
    }
    return;
  }
  if (!text && cp.mode !== "text") return;
  input.value = "";
  autoGrowInput();
  const ok = await respondText(text);
  if (ok) input.placeholder = "已提交，任务继续执行…";
}

async function enterApp() {
  if (enteringApp) return;
  enteringApp = true;
  try {
    await loadSessionList(true);
    if (sessionId && sessionCache.some((s) => s.id === sessionId)) await openSession(sessionId);
    else if (sessionCache.length) await openSession(sessionCache[0].id);
    else await createAndOpenChatSession();
    manager.refreshManagerState().catch(() => {});
  } catch (e) {
    toast(`初始化失败：${e.message}`, { kind: "error", duration: 8000 });
  } finally { enteringApp = false; }
}

function bindGlobalUi() {
  configureForms({
    getSessionId: () => sessionId, getTaskState: () => taskState,
    isTaskTerminal: () => !!(taskState?.outcome) || !taskLive,
    respondTask, onAbort: abortTask,
  });
  workflow.bind();
  chat.bind();
  manager.bind();
  settings.bind();
  handoff.bind();
  handoff.setStartAction(() => restartCurrentWithHandoff());

  $("sendBtn")?.addEventListener("click", handleComposerSend);
  $("msgInput")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); handleComposerSend(); }
  });
  $("msgInput")?.addEventListener("input", autoGrowInput);
  $("stopBtn")?.addEventListener("click", () => taskMode ? abortTask() : chat.stopChat());
  $("newSessionBtn")?.addEventListener("click", async () => {
    if (chat.isBusy()) { toast("正在生成回复，请先停止。", { kind: "warn" }); return; }
    try { await createAndOpenChatSession(); } catch (e) { toast("创建新对话失败：" + e.message, { kind: "error" }); }
  });
  $("newTaskBtn")?.addEventListener("click", openTaskPicker);
  $("readonlyNewTaskBtn")?.addEventListener("click", openTaskPicker);
  $("taskModalCloseBtn")?.addEventListener("click", () => closeModal("taskModal"));
  $("taskModal")?.addEventListener("click", (e) => { if (e.target.id === "taskModal") closeModal("taskModal"); });

  $("sidebarToggleBtn")?.addEventListener("click", (e) => {
    const c = $("sidebar").classList.toggle("collapsed");
    e.currentTarget.innerHTML = iconHtml(c ? "i-chev-right" : "i-chev-left", 16);
  });
  $("chatScroll")?.addEventListener("scroll", () => {
    setChatAutoFollow(true);
    const box = $("chatScroll");
    if (box.scrollHeight - box.scrollTop - box.clientHeight >= 120) setChatAutoFollow(false);
    updateScrollBottomBtn();
  }, { passive: true });
  $("scrollBottomBtn")?.addEventListener("click", () => {
    setChatAutoFollow(true);
    const box = $("chatScroll");
    box.scrollTo({ top: box.scrollHeight, behavior: "smooth" });
    updateScrollBottomBtn();
  });
  window.addEventListener("resize", positionScrollBtn);
  if (window.ResizeObserver && $("chatScroll")) new ResizeObserver(positionScrollBtn).observe($("chatScroll"));

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if ($("imageLightbox") && !$("imageLightbox").classList.contains("hidden")) { closeLightbox(); return; }
    if ($("zwcadModal") && !$("zwcadModal").classList.contains("hidden")) { closeModal("zwcadModal"); return; }
    if ($("taskInputModal") && !$("taskInputModal").classList.contains("hidden")) { dismissTaskInputModal(); return; }
    if ($("handoffModal") && !$("handoffModal").classList.contains("hidden")) { closeModal("handoffModal"); return; }
    if ($("taskModal") && !$("taskModal").classList.contains("hidden")) { closeModal("taskModal"); return; }
    if ($("settingsModal") && !$("settingsModal").classList.contains("hidden")) settings.closeSettingsGuarded();
  });
  const maybeReconcile = () => {
    const now = Date.now();
    if (now - lastReconcileAt < 4000) return;
    lastReconcileAt = now;
    reconcileTaskNow();
  };
  window.addEventListener("focus", maybeReconcile);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) { loadSessionList(); maybeReconcile(); } });
}

bindGlobalUi();
auth.boot();
