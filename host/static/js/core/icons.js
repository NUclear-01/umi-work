export const TRACE_ICON_IDS = {
  "⚠": "i-warn", "❗": "i-warn", "📐": "i-scale",
  "❌": "i-x", "✖": "i-x",
  "✔": "i-check", "☑": "i-check",
  "✅": "i-check-circle",
  "ℹ": "i-info",
  "⏳": "i-hourglass", "⏱": "i-hourglass", "⌛": "i-hourglass",
  "⏹": "i-stop", "⏸": "i-pause", "▶": "i-play",
  "🔁": "i-repeat", "🔂": "i-repeat", "↩": "i-undo",
  "🤖": "i-bot", "🧩": "i-layers", "⚖": "i-scale",
  "✍": "i-pen", "🏁": "i-flag", "👤": "i-user", "💡": "i-bulb",
  "📈": "i-trend", "📊": "i-chart", "🖥": "i-monitor", "🛠": "i-wrench",
  "🤔": "i-think", "🧮": "i-calc", "📦": "i-box", "🧾": "i-doc", "🎉": "i-sparkle",
  "↻": "i-repeat", "⤵": "i-import",
  "♻": "i-repeat", "🔍": "i-search", "🧠": "i-cpu",
};

export const TRACE_KINDS = ["step", "round", "tool", "problem", "human", "output", "note"];

export const LOGO_LIVE_HTML = '<img src="/umi-logo-orbit-gray.svg" width="14" height="14" alt="" />';
export const LOGO_STILL_HTML = '<img src="/umi-logo-still-gray.svg" width="14" height="14" alt="" />';

function escapeHtml(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

export function traceIconFor(text) {
  const raw = String(text == null ? "" : text);
  const lead = raw.length - raw.replace(/^\s+/, "").length;
  const body = raw.slice(lead);
  for (const mark in TRACE_ICON_IDS) {
    if (!body.startsWith(mark)) continue;
    let cut = mark.length;
    if (body.charCodeAt(cut) === 0xFE0F) cut += 1;
    while (cut < body.length && /\s/.test(body[cut])) cut += 1;
    return { id: TRACE_ICON_IDS[mark], rest: body.slice(cut) };
  }
  return { id: "", rest: raw };
}

export function maskServerPaths(text) {
  if (!text) return text;
  const toName = (m) => {
    const clean = m.replace(/[，。；、,;)）\]】]+$/, "");
    const parts = clean.split(/[\\/]+/).filter(Boolean);
    return parts.length ? parts[parts.length - 1] : clean;
  };
  return String(text)
    .replace(/\b[A-Za-z]:[\\/][^\s"'<>|]*/g, toName)
    .replace(/\\\\[^\s"'<>|]*/g, toName);
}

export function iconHtml(id, size = 14) {
  const s = size || 14;
  const safeId = escapeHtml(String(id || ""));
  return `<svg class="ui-ico" width="${s}" height="${s}" aria-hidden="true"><use href="#${safeId}"></use></svg>`;
}

export function iconLabel(id, text, size = 14) {
  return iconHtml(id, size) + " " + escapeHtml(text);
}
