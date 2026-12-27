import { TRACE_KINDS, traceIconFor, maskServerPaths } from "./icons.js";

const RESULT_RE = /^\s*(结论：|✔|✅|❌|📐|🧾|🎉)/;
const HEARTBEAT_RE = /^\s*(✍️|🤖\s*正在|⏹)/;
const MODEL_BEAT_RE = /^\s*✍️\s*\S*\s*生成中/;
const LEGACY_TOOL_RE = /^\s*(🛠️|🤖\s*(正在|只读回答))/;
const CONSOLE_MAX_LINES = 4000;

function effectiveKind(kind, text) {
  if (TRACE_KINDS.includes(kind)) return kind;
  if (/^\s*👤\s*用户[：:]/.test(text)) return "human";
  return LEGACY_TOOL_RE.test(text) ? "tool" : "note";
}

export function classifyProgress(text, kind) {
  const raw = String(text == null ? "" : text);
  const k = effectiveKind(kind, raw);
  const ico = traceIconFor(raw);
  const clean = maskServerPaths(ico.rest);
  if (k === "round" && MODEL_BEAT_RE.test(raw)) {
    return { action: "beat", kind: k, cls: "", text: clean, iconId: ico.id };
  }
  if (k === "tool" || (k === "round" && HEARTBEAT_RE.test(raw))) {
    return { action: "live", kind: k, cls: "", text: clean, iconId: ico.id };
  }
  if (k === "problem") {
    const cls = /^\s*(❌|Traceback|异常)/.test(raw) ? "is-bad" : "is-warn";
    return { action: "row", kind: k, cls, text: clean, iconId: ico.id };
  }
  if (k === "note") {
    const hit = RESULT_RE.test(raw);
    return { action: hit ? "result" : "note", kind: k, cls: hit ? "tr-result-row" : "", text: clean, iconId: ico.id };
  }
  return { action: "row", kind: k, cls: "", text: clean, iconId: ico.id };
}

function ingestLines(st, incoming) {
  const lines = (Array.isArray(incoming) ? incoming : []).map((x) => String(x == null ? "" : x));
  if (!lines.length) return;
  st.lines = st.lines.concat(lines);
  st.total += lines.length;
  if (st.lines.length > CONSOLE_MAX_LINES) {
    const drop = st.lines.length - CONSOLE_MAX_LINES;
    st.lines = st.lines.slice(drop);
    st.dropped += drop;
  }
}

export function consoleReduce(state, ev) {
  const prev = state || {};
  const next = {
    lines: Array.isArray(prev.lines) ? prev.lines.slice() : [],
    meta: Object.assign({}, prev.meta || {}),
    total: Number(prev.total) || 0,
    dropped: Number(prev.dropped) || 0,
    follow: prev.follow !== false,
  };
  const type = ev && ev.type;
  if (type === "task_console_begin") {
    next.meta = {
      cmdline: (ev.cmdline || []).map(String),
      cwd: String(ev.cwd || ""),
      label: String(ev.label || ""),
      step: typeof ev.step === "number" ? ev.step : -1,
      step_label: String(ev.step_label || ""),
      state: "running",
      exit_code: null,
      elapsed: 0,
    };
    if (next.lines.length) ingestLines(next, ["", `── ${next.meta.label || "新程序"} ──`]);
  } else if (type === "task_console") {
    ingestLines(next, ev.lines);
    if (typeof ev.total === "number") next.total = ev.total;
  } else if (type === "task_console_end") {
    next.meta = Object.assign({}, next.meta, {
      state: ev.timed_out ? "timed_out" : (ev.stopped ? "stopped" : "exit"),
      exit_code: typeof ev.exit_code === "number" ? ev.exit_code : null,
      elapsed: Number(ev.elapsed) || 0,
    });
    if (typeof ev.total === "number") next.total = ev.total;
  }
  return next;
}

export function speedFromUsage(prevUsage, prevAt, usage, nowAt) {
  if (!prevUsage || !usage || !prevAt || !nowAt) return null;
  const c0 = Number(prevUsage.completion);
  const c1 = Number(usage.completion);
  if (!Number.isFinite(c0) || !Number.isFinite(c1)) return null;
  const dc = c1 - c0;
  const dt = (Number(nowAt) - Number(prevAt)) / 1000;
  if (!(dc > 0) || !(dt > 0.5)) return null;
  return {
    tps: dc / dt,
    gen_sec: dt,
    output_tokens: dc,
    prompt_tokens: Number(usage.prompt != null ? usage.prompt : usage.last_prompt) || 0,
  };
}
