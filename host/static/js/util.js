import { iconHtml, iconLabel } from "./core/icons.js";

export const $ = (id) => document.getElementById(id);
export { iconHtml, iconLabel };

export function el(tag, cls) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  return node;
}

export function escapeHtml(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

export function renderMarkdown(text) {
  if (typeof window.renderMarkdown === "function") {
    try { return window.renderMarkdown(String(text == null ? "" : text)); } catch { /* fallback */ }
  }
  return escapeHtml(text).replace(/\n/g, "<br>");
}

export function fmtNum(n) {
  return Number(n || 0).toLocaleString("zh-CN");
}

export function formatTime(ts) {
  if (!ts) return "";
  let d;
  if (typeof ts === "number") d = new Date(ts < 1e12 ? ts * 1000 : ts);
  else {
    d = new Date(ts);
    if (Number.isNaN(d.getTime()) && Number.isFinite(Number(ts))) d = new Date(Number(ts) * 1000);
  }
  if (!d || Number.isNaN(d.getTime())) return String(ts);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function humanFileSize(n) {
  if (n == null || n === "") return "";
  const v = Number(n);
  if (!Number.isFinite(v)) return String(n);
  if (v < 1024) return `${v} B`;
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`;
  return `${(v / 1024 / 1024).toFixed(1)} MB`;
}

export function toast(msg, opts = {}) {
  let wrap = $("toastWrap");
  if (!wrap) {
    wrap = el("div", "toast-wrap");
    wrap.id = "toastWrap";
    wrap.setAttribute("aria-live", "polite");
    document.body.appendChild(wrap);
  }
  const t = el("div", `toast toast-${opts.kind || "info"}`);
  t.textContent = msg;
  let gone = false;
  const dismiss = () => {
    if (gone) return;
    gone = true;
    t.classList.add("out");
    setTimeout(() => t.remove(), 300);
  };
  t.addEventListener("click", dismiss);
  wrap.appendChild(t);
  while (wrap.children.length > 5) wrap.firstElementChild.remove();
  const ms = opts.duration != null ? opts.duration : (opts.kind === "error" ? 6000 : 4200);
  if (ms > 0) setTimeout(dismiss, ms);
  return dismiss;
}

const modalReturnFocus = {};
export function openModal(id, focusSel) {
  const m = $(id);
  if (!m) return null;
  if (m.classList.contains("hidden")) modalReturnFocus[id] = document.activeElement || null;
  m.classList.remove("hidden");
  document.body.classList.add("modal-open");
  const target = (focusSel && m.querySelector(focusSel)) || m.querySelector(".modal-close");
  if (target && target.focus) setTimeout(() => target.focus(), 0);
  return m;
}

export function closeModal(id) {
  const m = $(id);
  if (!m || m.classList.contains("hidden")) return m;
  m.classList.add("hidden");
  if (!document.querySelector(".modal:not(.hidden)")) document.body.classList.remove("modal-open");
  const back = modalReturnFocus[id];
  if (back && back.isConnected && back.focus) back.focus();
  modalReturnFocus[id] = null;
  return m;
}

let lightboxFocus = null;
export function openLightbox(viewUrl, downloadUrl, filename) {
  if (!viewUrl) return;
  const lb = $("imageLightbox");
  if (!lb) return;
  lightboxFocus = document.activeElement || null;
  $("lightboxImg").src = viewUrl;
  $("lightboxImg").alt = filename ? `图片预览：${filename}` : "图片预览";
  const dl = $("lightboxDownload");
  dl.href = downloadUrl || viewUrl;
  dl.removeAttribute("aria-disabled");
  if (filename) dl.download = filename;
  lb.classList.remove("hidden");
  $("lightboxClose")?.focus();
}

export function closeLightbox() {
  const lb = $("imageLightbox");
  if (!lb || lb.classList.contains("hidden")) return;
  lb.classList.add("hidden");
  const img = $("lightboxImg");
  img.removeAttribute("src");
  img.alt = "";
  if (lightboxFocus && lightboxFocus.focus) lightboxFocus.focus();
  lightboxFocus = null;
}

let chatAutoFollow = true;
export function chatPinnedToBottom() {
  const box = $("chatScroll");
  if (!box) return true;
  return box.scrollHeight - box.scrollTop - box.clientHeight < 120;
}
export function isChatAutoFollow() { return chatAutoFollow; }
export function setChatAutoFollow(v) { chatAutoFollow = !!v; }
export function positionScrollBtn() {
  const btn = $("scrollBottomBtn");
  const main = document.querySelector(".main");
  const scroll = $("chatScroll");
  if (!btn || !main || !scroll) return;
  btn.style.bottom = Math.round(main.getBoundingClientRect().bottom - scroll.getBoundingClientRect().bottom + 14) + "px";
}
export function updateScrollBottomBtn() {
  const btn = $("scrollBottomBtn");
  if (!btn) return;
  positionScrollBtn();
  btn.classList.toggle("hidden", chatPinnedToBottom());
}
export function scrollBottom(force) {
  const box = $("chatScroll");
  if (!box) return;
  if (force) chatAutoFollow = true;
  if (chatAutoFollow) box.scrollTop = box.scrollHeight;
  updateScrollBottomBtn();
}
let scrollQueued = false;
export function queueScroll(force) {
  if (force) { scrollBottom(true); return; }
  if (scrollQueued) return;
  scrollQueued = true;
  requestAnimationFrame(() => { scrollQueued = false; scrollBottom(false); });
}

export function autoGrowInput() {
  const input = $("msgInput");
  if (!input) return;
  input.style.height = "auto";
  input.style.height = Math.min(input.scrollHeight, 200) + "px";
  $("sendBtn")?.classList.toggle("idle", !String(input.value || "").trim());
}

export function removeWelcome() { $("welcomeBlock")?.remove(); }

export function showStopButton() {
  const btn = $("stopBtn");
  if (btn) { btn.classList.remove("hidden"); btn.disabled = false; btn.innerHTML = iconLabel("i-stop", "停止"); }
  document.body.classList.add("is-generating");
}
export function hideStopButton() {
  const btn = $("stopBtn");
  if (btn) { btn.classList.add("hidden"); btn.disabled = false; btn.innerHTML = iconLabel("i-stop", "停止"); }
  document.body.classList.remove("is-generating");
}

export function lockInput(placeholder) {
  const input = $("msgInput");
  if (!input) return;
  input.disabled = true;
  if (placeholder) input.placeholder = placeholder;
  $("sendBtn").disabled = true;
  $("attachBtn").disabled = true;
  $("inputBar")?.classList.add("locked");
}

export function unlockInput(placeholder) {
  const input = $("msgInput");
  if (!input) return;
  input.disabled = false;
  if (placeholder) input.placeholder = placeholder;
  $("sendBtn").disabled = false;
  $("attachBtn").disabled = false;
  $("inputBar")?.classList.remove("locked", "readonly");
  showReadonlyBar(false);
  autoGrowInput();
}

export function showReadonlyBar(on, text) {
  const bar = $("readonlyBar");
  if (!bar) return;
  if (text) $("readonlyText").textContent = text;
  bar.classList.toggle("hidden", !on);
}

export function lockInputReadonly(text) {
  lockInput(text || "任务记录为只读，不能继续对话");
  $("inputBar")?.classList.add("readonly");
  showReadonlyBar(true, text);
}

async function writeClipboard(text) {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      return;
    }
  } catch { /* fallback */ }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.select();
  try { document.execCommand("copy"); } catch { /* ignore */ }
  ta.remove();
}
export { writeClipboard };

export function decorateCodeBlocks(root) {
  root.querySelectorAll(".md-code-block").forEach((block) => {
    if (block.querySelector(".code-copy-btn")) return;
    let head = block.querySelector(".md-code-lang");
    if (!head) { head = el("div", "md-code-lang"); block.insertBefore(head, block.firstChild); }
    const btn = el("button", "code-copy-btn");
    btn.type = "button";
    btn.innerHTML = iconLabel("i-copy", "复制代码");
    btn.addEventListener("click", async () => {
      const code = block.querySelector("pre code") || block.querySelector("code");
      const text = ((code && code.textContent) || "").replace(/\s+$/, "");
      if (!text) return;
      await writeClipboard(text);
      btn.innerHTML = iconLabel("i-check", "已复制");
      btn.classList.add("copied");
      setTimeout(() => { btn.innerHTML = iconLabel("i-copy", "复制代码"); btn.classList.remove("copied"); }, 1400);
    });
    head.appendChild(btn);
  });
}

// 顶栏四项统一是「最近一次模型调用」的单次口径：输入 / 输出 / 最近上下文(=输入+输出) / 速度。
// 累计口径不进顶栏：chat 落在每轮回答下方的 meta 行，任务落在右栏 railUsage。
const tokenTotals = { prompt: 0, completion: 0, estimated: false };
const lastCall = { prompt: 0, output: 0, estimated: false };

export function paintTokenStats() {
  const prefix = tokenTotals.estimated ? "≈ " : "";
  if ($("statPrompt")) $("statPrompt").textContent = tokenTotals.prompt > 0 ? prefix + fmtNum(tokenTotals.prompt) : "0";
  if ($("statCompletion")) $("statCompletion").textContent = tokenTotals.completion > 0 ? prefix + fmtNum(tokenTotals.completion) : "0";
}

export function paintContextWindow(promptTokens) {
  const node = $("statCtx");
  if (!node) return;
  const v = Number(promptTokens) || 0;
  node.textContent = v > 0 ? fmtNum(v) : "0";
  node.classList.toggle("live", v > 0);
}

export function setSessionTokens(prompt, completion, estimated) {
  tokenTotals.prompt = Number(prompt) || 0;
  tokenTotals.completion = Number(completion) || 0;
  tokenTotals.estimated = !!estimated;
  paintTokenStats();
}

/** 顶栏改显最近一次调用；不传新值时按已记录的最近一次调用重画（没有就是 0）。 */
export function paintLastCall(promptTokens, outputTokens, estimated) {
  const p = Number(promptTokens) || 0;
  const o = Number(outputTokens) || 0;
  if (p > 0 || o > 0) {
    lastCall.prompt = p;
    lastCall.output = o;
    lastCall.estimated = !!estimated;
  }
  const prefix = lastCall.estimated ? "≈ " : "";
  if ($("statPrompt")) $("statPrompt").textContent = lastCall.prompt > 0 ? prefix + fmtNum(lastCall.prompt) : "0";
  if ($("statCompletion")) $("statCompletion").textContent = lastCall.output > 0 ? prefix + fmtNum(lastCall.output) : "0";
  paintContextWindow(lastCall.prompt + lastCall.output);
}

export function resetTokenStats() {
  tokenTotals.prompt = tokenTotals.completion = 0;
  tokenTotals.estimated = false;
  lastCall.prompt = lastCall.output = 0;
  lastCall.estimated = false;
  paintTokenStats();
  paintLastCall(0, 0);
}

export function setSpeedDisplay(tps, meta) {
  const node = $("statSpeed");
  if (!node) return;
  let finalSpeed = Number(tps) || 0;
  let estimated = false;
  if (meta && Number(meta.gen_sec) > 0 && Number(meta.output_tokens) > 0) {
    finalSpeed = Number(meta.output_tokens) / Number(meta.gen_sec);
    estimated = !!meta.estimated;
  } else if (meta && Number(meta.gen_sec) > 0 && Number(meta.prompt_tokens) > 0 && finalSpeed > 0) estimated = true;
  node.textContent = finalSpeed > 0 ? (estimated ? "≈ " : "") + finalSpeed.toFixed(1) : "—";
  node.classList.toggle("live", finalSpeed > 0);
  if (meta && finalSpeed > 0) {
    node.title = estimated
      ? `本次调用为估算：生成 ${fmtNum(meta.output_tokens)} tokens / ${Number(meta.gen_sec).toFixed(2)}s`
      : `本次生成 ${meta.output_tokens} completion tokens / ${Number(meta.gen_sec).toFixed(2)}s`
        + (meta.turn_prompt_tokens ? ` · 本轮累计 prompt ${fmtNum(meta.turn_prompt_tokens)}` : "");
  } else node.title = "";
}

export function usageMetaText(usage, elapsedSec) {
  const u = usage || {};
  let p = Number(u.prompt) || 0;
  let c = Number(u.completion) || 0;
  let t = Number(u.total) || 0;
  if (c === 0 && t > 0 && p > 0) c = t - p;
  if (t === 0 && (p > 0 || c > 0)) t = p + c;
  if (t <= 0) return "";
  const cachePrompt = Number(u.cache_prompt_tokens) || 0;
  const cachePart = cachePrompt > 0 ? ` · 缓存命中 ${Math.round((Number(u.cached_tokens) || 0) / cachePrompt * 100)}%` : "";
  return `${elapsedSec}s · ${u.estimated ? "≈ " : ""}prompt ${fmtNum(p)} / completion ${fmtNum(c)}${cachePart}`;
}

let statsReqSeq = 0;
export async function refreshStats(sid) {
  if (!sid) return;
  const seq = ++statsReqSeq;
  try {
    const r = await fetch(`/api/stats/${encodeURIComponent(sid)}`);
    if (!r.ok) return;
    const s = await r.json();
    if (seq !== statsReqSeq) return;  // 同一会话的多次刷新只认最后一次，避免旧响应盖掉新值
    const last = s.last_llm || {};
    paintLastCall(last.prompt_tokens, last.output_tokens, !!last.estimated);
    if (typeof s.current_speed_tps === "number" && s.current_speed_tps > 0) {
      setSpeedDisplay(s.current_speed_tps, {
        output_tokens: last.output_tokens, gen_sec: last.gen_sec, prompt_tokens: last.prompt_tokens,
        estimated: !!last.estimated,
      });
    }
  } catch { /* offline */ }
}
