import { fieldLabels } from "./forms.js";

export function historyOutcome(status) {
  if (status === "done") return "done";
  if (status === "stopped") return "stopped";
  if (status === "not_delivered") return "not_delivered";
  if (status === "running" || status === "waiting" || !status) return "";
  return "failed";
}

export function groupRailItems(items, steps, opts = {}) {
  const current = typeof opts.current === "number" ? opts.current : -1;
  const toggled = opts.toggled || {};
  const outcome = opts.outcome || "";
  const metas = Array.isArray(opts.meta) ? opts.meta : [];
  const labels = (steps || []).map((s) => String(s && typeof s === "object" ? (s.label || s.name || "") : s));

  const head = {
    step: -1, state: "head", label: "准备阶段",
    items: [], artifacts: 0, inputs: 0,
    deliverable: false, console: false, kind: "",
  };
  const buckets = { "-1": head };
  labels.forEach((label, i) => {
    const m = (metas[i] && typeof metas[i] === "object") ? metas[i] : {};
    buckets[String(i)] = {
      step: i, state: "pending", label,
      items: [], artifacts: 0, inputs: 0,
      deliverable: !!m.deliverable, console: !!m.console, kind: String(m.kind || ""),
    };
  });

  for (const raw of (items || [])) {
    if (!raw || typeof raw !== "object") continue;
    if (raw.kind !== "artifact" && raw.kind !== "input") continue;
    if (raw.kind === "artifact" && !raw.url) continue;
    const key = buckets[String(raw.step)] ? String(raw.step) : "-1";
    const g = buckets[key];
    g.items.push(raw);
    if (raw.kind === "artifact") g.artifacts += 1;
    else g.inputs += 1;
  }

  return [head, ...labels.map((_, i) => buckets[String(i)])]
    .map((g) => {
      const forced = Object.prototype.hasOwnProperty.call(toggled, String(g.step))
        ? !!toggled[String(g.step)] : null;
      g.expandable = (g.step >= 0 ? !!g.deliverable : false) || g.artifacts > 0;
      g.open = g.expandable
        ? (forced !== null ? forced : (g.step === current || g.items.length > 0))
        : (g.items.length > 0);
      if (g.step === -1) g.state = "head";
      else if (outcome === "done") g.state = "done";
      else g.state = g.step === current ? "current" : (g.step < current ? "done" : "pending");
      return g;
    });
}

export function normalizeRailItem(r, terminal = false) {
  const src = r && typeof r === "object" ? r : {};
  if (src.kind === "artifact") {
    const sizeBytes = src.size_bytes;
    const size = src.size || (Number(sizeBytes) > 0 ? `${(Number(sizeBytes) / 1024).toFixed(1)} KB` : "");
    return {
      kind: "artifact",
      step: typeof src.step === "number" ? src.step : -1,
      step_label: src.step_label || "",
      filename: String(src.filename || ""),
      url: src.url || "",
      label: String(src.label || ""),
      size_bytes: sizeBytes,
      size,
    };
  }
  const schema = src.form_schema || src.schema || null;
  return {
    kind: "input",
    step: typeof src.step === "number" ? src.step : -1,
    cp: src.cp !== undefined ? src.cp : (src.cp_id !== undefined ? src.cp_id : src.checkpoint_id),
    checkpoint_id: src.checkpoint_id,
    mode: src.mode || "form",
    prompt: String(src.prompt || ""),
    form_schema: schema,
    labels: src.labels || (schema ? fieldLabels(schema) : {}),
    values: src.values || {},
    content: String(src.content || ""),
    resolved: !!src.resolved,
    dead: !!terminal && !src.resolved,
  };
}
