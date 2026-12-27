import { classifyProgress } from "./trace.js";
import { consoleReduce } from "./trace.js";
import { fieldLabels } from "./forms.js";
import { historyOutcome } from "./workflow.js";

const internals = new WeakMap();
const internal = (state) => {
  let x = internals.get(state);
  if (!x) { x = { noteGroup: 0 }; internals.set(state, x); }
  return x;
};

function clone(v) {
  if (Array.isArray(v)) return v.map(clone);
  if (v && typeof v === "object") {
    const out = {};
    for (const k of Object.keys(v)) out[k] = clone(v[k]);
    return out;
  }
  return v;
}

function freshConsole() {
  return { lines: [], meta: {}, total: 0, dropped: 0, follow: true };
}

export function createInitialTaskState(sid = "") {
  return {
    sid,
    taskId: "",
    taskName: "",
    status: "running",
    outcome: "",
    plan: { steps: [], meta: [], index: -1, aborting: false, effectiveAt: "" },
    railItems: [],
    railToggled: {},
    cards: [],
    usage: { prompt: 0, completion: 0, calls: 0, last_prompt: 0, last_completion: 0 },
    checkpoint: null,
    consoleState: freshConsole(),
    timeline: [],
    eventsSeen: 0,
  };
}

function cpOf(ev) {
  return ev && ev.cp_id !== undefined && ev.cp_id !== null ? ev.cp_id
    : (ev && ev.checkpoint_id !== undefined ? ev.checkpoint_id : null);
}

function sameCp(item, ev) {
  if (!item) return false;
  const numeric = ev.cp_id !== undefined && ev.cp_id !== null ? ev.cp_id : null;
  const str = ev.checkpoint_id !== undefined && ev.checkpoint_id !== null ? ev.checkpoint_id : null;
  const id = cpOf(ev);
  if (numeric !== null && item.cp !== undefined && item.cp !== null && String(item.cp) === String(numeric)) return true;
  if (str !== null && item.checkpoint_id !== undefined && item.checkpoint_id !== null
      && String(item.checkpoint_id) === String(str)) return true;
  if (id !== null && String(item.cp) === String(id)) return true;
  if (id !== null && item.checkpoint_id !== undefined && String(item.checkpoint_id) === String(id)) return true;
  return false;
}

function pushProgress(state, text, kind, iconOverride, clsOverride) {
  const c = classifyProgress(text, kind);
  const item = {
    kind: "progress",
    text: iconOverride ? text : c.text,
    traceKind: c.kind,
    action: c.action,
    cls: clsOverride !== undefined ? clsOverride : c.cls,
    iconId: iconOverride || c.iconId,
    group: internal(state).noteGroup,
  };
  state.timeline.push(item);
  return item;
}

function resetRunData(state, ev) {
  const sid = state.sid;
  const fresh = createInitialTaskState(sid);
  for (const key of Object.keys(state)) delete state[key];
  Object.assign(state, fresh, {
    taskId: String(ev.task_id || ""),
    taskName: String(ev.name || ev.task_name || ev.title || ""),
  });
  internals.set(state, { noteGroup: 0 });
}

function findTimelineCheckpoint(state, ev) {
  for (let i = state.timeline.length - 1; i >= 0; i--) {
    const it = state.timeline[i];
    if (it.kind !== "checkpoint") continue;
    if (sameCp({ cp: it.cp_id, checkpoint_id: it.checkpoint_id }, ev)) return it;
  }
  return null;
}

function findRailInput(state, ev) {
  for (let i = state.railItems.length - 1; i >= 0; i--) {
    const it = state.railItems[i];
    if (it.kind === "input" && sameCp(it, ev)) return it;
  }
  return null;
}

function artifactRailItem(state, ev) {
  const filename = String(ev.filename || "");
  const url = ev.url || `/download/${state.sid}/${filename}`;
  const sizeBytes = ev.size_bytes;
  return {
    kind: "artifact",
    step: typeof ev.step === "number" ? ev.step : (state.plan.index >= 0 ? state.plan.index : -1),
    step_label: String(ev.step_label || ""),
    filename,
    url,
    label: String(ev.label || ""),
    size_bytes: sizeBytes,
    size: Number(sizeBytes) > 0 ? `${(Number(sizeBytes) / 1024).toFixed(1)} KB` : "",
  };
}

export function reduceTaskEvent(state, ev) {
  if (!state || !ev || typeof ev.type !== "string") return state;
  const type = ev.type;
  if (type === "task_start") {
    resetRunData(state, ev);
  } else if (type === "task_plan") {
    state.plan.steps = (ev.steps || []).map((s) => String(s && typeof s === "object" ? (s.label || s.name || "") : s));
    state.plan.meta = Array.isArray(ev.meta) ? ev.meta.slice() : [];
    if (typeof ev.index === "number") state.plan.index = ev.index;
  } else if (type === "task_step") {
    if (typeof ev.index === "number") state.plan.index = ev.index;
    else if (state.plan.steps.length) state.plan.index += 1;
    if (ev.label && !state.plan.steps.length) state.plan.steps = [String(ev.label)];
    if (!state.outcome) state.status = "running";
    internal(state).noteGroup += 1;
  } else if (type === "task_progress") {
    pushProgress(state, String(ev.content || ""), ev.kind);
  } else if (type === "task_reasoning") {
    const channel = ev.channel || "content";
    const content = String(ev.content || "");
    const done = ev.done === true;
    const round = Number(ev.round) || 1;
    let target = null;
    for (let i = state.timeline.length - 1; i >= 0; i--) {
      const it = state.timeline[i];
      if (it.kind !== "reasoning") continue;
      if (it.channel === channel && Number(it.round) === round && !it.done) {
        target = it;
        break;
      }
    }
    if (target) {
      target.text += content;
      if (done) target.done = true;
    } else if (content) {
      state.timeline.push({
        kind: "reasoning", round, channel,
        text: content, done, startedAt: ev.ts ? Number(ev.ts) * 1000 : 0,
      });
    }
  } else if (type === "task_artifact") {
    if (ev.filename) {
      const item = artifactRailItem(state, ev);
      state.railItems.push(item);
      state.timeline.push({
        kind: "artifact", filename: item.filename, url: item.url,
        size_bytes: item.size_bytes, label: item.label,
      });
    }
  } else if (type === "task_card") {
    const id = String(ev.id || "params");
    const idx = state.cards.findIndex((c) => String(c.id || "params") === id);
    const next = Object.assign({}, ev, { id });
    if (idx >= 0) state.cards[idx] = next; else state.cards.push(next);
  } else if (type === "task_usage") {
    if (ev.usage && typeof ev.usage === "object") {
      Object.assign(state.usage, ev.usage);
      if (ev.usage.completion != null) state.usage.last_completion = ev.usage.completion;
    }
  } else if (type === "checkpoint") {
    const cp = cpOf(ev);
    const mode = ev.mode || "text";
    const step = typeof ev.step === "number" ? ev.step : state.plan.index;
    const values = clone(ev.values || {});
    state.checkpoint = Object.assign({}, ev, {
      cp_id: cp, checkpoint_id: ev.checkpoint_id, mode,
      options: Array.isArray(ev.options) ? ev.options : [],
      values, resolved: false, content: "", step,
    });
    state.timeline.push({
      kind: "checkpoint", cp_id: cp, checkpoint_id: ev.checkpoint_id, mode,
      prompt: String(ev.prompt || ""), options: state.checkpoint.options,
      form_schema: ev.form_schema || null, values: clone(values), step,
      resolved: false, content: "",
    });
    if (mode === "form") {
      state.railItems.push({
        kind: "input", cp, checkpoint_id: ev.checkpoint_id, step, mode,
        prompt: String(ev.prompt || ""), form_schema: ev.form_schema || null,
        labels: fieldLabels(ev.form_schema || {}), resolved: false,
        values: clone(values), content: "", dead: false,
      });
    }
    if (!state.outcome) state.status = "waiting";
  } else if (type === "form_draft") {
    const patch = ev.values && typeof ev.values === "object" ? ev.values : {};
    if (state.checkpoint && sameCp({ cp: state.checkpoint.cp_id, checkpoint_id: state.checkpoint.checkpoint_id }, ev)) {
      state.checkpoint.values = Object.assign({}, state.checkpoint.values || {}, clone(patch));
    }
    const ri = findRailInput(state, ev);
    if (ri && !ri.resolved) ri.values = Object.assign({}, ri.values || {}, clone(patch));
    const ti = findTimelineCheckpoint(state, ev);
    if (ti) ti.values = Object.assign({}, ti.values || {}, clone(patch));
  } else if (type === "checkpoint_resolved") {
    if (state.checkpoint && sameCp({ cp: state.checkpoint.cp_id, checkpoint_id: state.checkpoint.checkpoint_id }, ev)) {
      state.checkpoint.resolved = true;
      state.checkpoint.value = ev.value;
      state.checkpoint.content = String(ev.content != null ? ev.content : "");
    }
    const ri = findRailInput(state, ev);
    if (ri) {
      ri.resolved = true;
      ri.dead = false;
      ri.content = String(ev.content != null ? ev.content : "");
      if (ev.value && typeof ev.value === "object" && !Array.isArray(ev.value)) ri.values = clone(ev.value);
    }
    const ti = findTimelineCheckpoint(state, ev);
    if (ti) {
      ti.resolved = true;
      ti.content = String(ev.content != null ? ev.content : "");
      ti.value = ev.value;
    }
    if (!state.outcome) state.status = "running";
    const shown = String(ev.content || (typeof ev.value === "string" ? ev.value : "已提交参数")).trim();
    if (shown) pushProgress(state, shown, "human", "i-user", "");
  } else if (type === "task_abort") {
    state.plan.aborting = true;
    state.plan.effectiveAt = ev.effective_at || "下一步";
  } else if (type === "task_done") {
    const outcome = historyOutcome(ev.status) || "done";
    state.outcome = outcome;
    state.status = outcome;
    state.checkpoint = null;
    state.plan.aborting = false;
    const text = outcome === "done" ? "任务完成"
      : outcome === "not_delivered" ? "未交付收束：确认环节选择不交付，已保留既有结果" : "任务已停止";
    const ico = outcome === "done" ? "i-sparkle" : (outcome === "not_delivered" ? "i-flag" : "i-stop");
    state.timeline.push({
      kind: "progress", text, traceKind: outcome === "not_delivered" ? "note" : "round",
      action: "result", cls: "tr-result-row", iconId: ico, group: internal(state).noteGroup,
    });
  } else if (type === "task_error") {
    const outcome = ev.status === "not_delivered" ? "not_delivered" : (ev.status === "stopped" ? "stopped" : "failed");
    state.outcome = outcome;
    state.status = outcome;
    state.checkpoint = null;
    for (const a of (Array.isArray(ev.artifacts) ? ev.artifacts : [])) {
      if (!a || !a.filename) continue;
      if (state.railItems.some((r) => r.kind === "artifact" && r.filename === a.filename)) continue;
      const item = artifactRailItem(state, a);
      state.railItems.push(item);
      state.timeline.push({
        kind: "artifact", filename: item.filename, url: item.url,
        size_bytes: item.size_bytes, label: item.label,
      });
    }
    const text = outcome === "stopped" ? "任务已中止"
      : outcome === "not_delivered" ? "未交付收束：已保留既有结果"
      : `任务失败：${ev.content || "未知错误"}`;
    state.timeline.push({
      kind: "progress", text, traceKind: outcome === "failed" ? "problem" : "round",
      action: "row", cls: outcome === "failed" ? "is-bad" : "", iconId: outcome === "failed" ? "i-x" : "i-stop",
      group: internal(state).noteGroup,
    });
  } else if (type === "task_console_begin" || type === "task_console" || type === "task_console_end") {
    state.consoleState = consoleReduce(state.consoleState, ev);
  }
  state.eventsSeen += 1;
  return state;
}
