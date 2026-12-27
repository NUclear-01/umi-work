import { $, el, escapeHtml, renderMarkdown, iconHtml, iconLabel, fmtNum, toast, openModal, closeModal,
  openLightbox, closeLightbox, removeWelcome, autoGrowInput, scrollBottom, queueScroll, lockInput, unlockInput,
  showStopButton, hideStopButton, paintLastCall, resetTokenStats, setSpeedDisplay, usageMetaText, refreshStats,
  decorateCodeBlocks, writeClipboard,
} from "./util.js";
import { maskServerPaths } from "./core/icons.js";
import { LOGO_LIVE_HTML, LOGO_STILL_HTML } from "./core/icons.js";
import { apiGet, uploadFile, readSseStream } from "./api.js";

const IMAGE_EXTS = [".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"];
const MAX_UPLOAD_BYTES = 50 * 1024 * 1024;
const THINK_BADGE_HTML = `<span class="process-badge think" aria-hidden="true"><span class="badge-live">${LOGO_LIVE_HTML}</span><span class="badge-still">${LOGO_STILL_HTML}</span></span>`;
const TOOL_BADGE_HTML = `<span class="process-badge tool" aria-hidden="true">${iconHtml("i-wrench", 12)}</span>`;

export function welcomeHTML() {
  const chip = (p, id) => `<button class="welcome-chip" type="button" data-prompt="${escapeHtml(p)}">${iconHtml(id, 14)} ${escapeHtml(p)}</button>`;
  return `<div class="welcome" id="welcomeBlock">
    <div class="welcome-badge" aria-hidden="true"><img src="/umi-logo-orbit-refined.png" width="44" height="44" alt="" /></div>
    <h2>UMI Work</h2><p>通用工作助手：CAD 绘图与图纸分析、文件生成、跨会话长期记忆。</p>
    <div class="welcome-hints" role="group" aria-label="示例指令">
      ${chip("记住：我的猫叫年糕", "i-bulb")}${chip("画一个纸风车，保存到output.dxf", "i-pen")}${chip("写一个会跳的球的动画 HTML 页面", "i-globe")}
    </div></div>`;
}

function getExt(name) { const i = String(name).lastIndexOf("."); return i >= 0 ? String(name).slice(i).toLowerCase() : ""; }
function pickImageExt(mime) {
  return ({ "image/png": "png", "image/jpeg": "jpg", "image/jpg": "jpg", "image/gif": "gif", "image/webp": "webp", "image/bmp": "bmp" })[mime] || "png";
}
function fileCardIcon(path) {
  const ext = String(path).split(".").pop().toLowerCase();
  if (ext === "html" || ext === "htm") return "i-globe";
  if (ext === "js" || ext === "py") return "i-code";
  if (["png", "jpg", "jpeg", "gif", "svg", "webp"].includes(ext)) return "i-image";
  if (ext === "dxf") return "i-scale";
  if (["txt", "md"].includes(ext)) return "i-doc";
  return "i-box";
}
function humanSize(n) {
  if (n == null) return "";
  if (n < 1024) return n + " B";
  if (n < 1048576) return (n / 1024).toFixed(1) + " KB";
  return (n / 1048576).toFixed(1) + " MB";
}
function summarizeArgs(args) {
  if (!args || typeof args !== "object") return "";
  const first = Object.values(args)[0];
  const s = typeof first === "string" ? first : JSON.stringify(first);
  if (s == null) return "";
  return s.length > 90 ? s.slice(0, 90) + "…" : s;
}
function buildCopyButton(getText) {
  const btn = el("button", "msg-copy-btn");
  btn.type = "button";
  btn.innerHTML = iconLabel("i-copy", "复制");
  btn.addEventListener("click", async () => {
    await writeClipboard(getText());
    btn.innerHTML = iconLabel("i-check", "已复制");
    setTimeout(() => { btn.innerHTML = iconLabel("i-copy", "复制"); }, 1400);
  });
  return btn;
}

export function initChat(deps = {}) {
  let busy = false;
  let chatAbort = null;
  let processEl = null;
  let processSummary = null;
  let processLive = "";
  let thinkingRow = null;
  let thinkingLive = false;
  let thinkText = "";
  let thinkBuffer = "";
  let inThink = false;
  let bubble = null;
  let indicator = null;
  let bubbleText = "";
  let hasToken = false;
  let renderTimer = null;
  let bubbleWrapper = null;
  const toolRows = new Map();
  let toolSeq = 0;
  const pendingAttachments = [];
  const zwcad = { docs: [], selected: {}, bindings: [], max: 3, running: false, probing: false, error: "", hint: "", link: null };
  let zwcadSelection = { handles: [], entities: [], document: "", active: false };
  let zwcadPoll = null;

  function resetChatStreamState() {
    processEl?.remove();
    processEl = null; processSummary = null; processLive = "";
    thinkingRow = null; thinkingLive = false; thinkText = "";
    thinkBuffer = ""; inThink = false; bubble = null; indicator = null; bubbleText = "";
    hasToken = false; bubbleWrapper = null;
    if (renderTimer) clearTimeout(renderTimer);
    renderTimer = null;
    toolRows.clear();
  }

  function ensureProcess() {
    if (processEl && processEl.isConnected) return processEl;
    processEl = el("div", "process-timeline");
    processSummary = el("button", "process-summary");
    processSummary.type = "button";
    processSummary.setAttribute("aria-expanded", "false");
    processSummary.innerHTML = THINK_BADGE_HTML
      + '<span class="process-summary-text"></span><span class="process-summary-live"></span>'
      + '<span class="think-chev" aria-hidden="true">▾</span>';
    processSummary.addEventListener("click", () => {
      const open = processEl.classList.toggle("open");
      processSummary.setAttribute("aria-expanded", open ? "true" : "false");
    });
    processEl.appendChild(processSummary);
    // 过程（思考 / 工具）永远排在正文前面：正文气泡行已经在了就插到它前面，不能追加到最后
    const inner = $("chatInner");
    const agentRow = bubbleWrapper?.closest(".msg-row");
    if (inner && agentRow && agentRow.parentElement === inner) inner.insertBefore(processEl, agentRow);
    else inner?.appendChild(processEl);
    return processEl;
  }

  function paintProcessSummary() {
    if (!processSummary) return;
    const n = processEl.querySelectorAll(".think-row, .tool-row").length;
    processSummary.querySelector(".process-summary-text").textContent = `思考与工具调用 · ${n} 步`;
    processSummary.querySelector(".process-summary-live").textContent = processLive;
    processSummary.classList.toggle("live", !!processLive);
  }

  /** 收起态摘要行右侧的"现在在干什么"；步骤结束时传空串。 */
  function setProcessLive(text) {
    processLive = text || "";
    if (processEl) paintProcessSummary();
  }

  /** 正文一开始输出，就把上面的过程整段收成一行；之后的步骤只更新摘要，不再展开。 */
  function collapseProcess() {
    if (!processEl || processEl.classList.contains("collapsed")) return;
    processEl.classList.add("collapsed");
    paintProcessSummary();
    queueScroll(false);
  }

  /** 一轮收束：未定型的思考行定格，摘要不再显示"正在进行"。 */
  function settleProcess() {
    finishThinking();
    setProcessLive("");
  }

  function finishThinking() {
    if (!thinkingRow) { thinkingLive = false; return; }
    if (!thinkText.trim()) { thinkingRow.remove(); thinkingRow = null; thinkText = ""; setProcessLive(""); return; }
    thinkingRow.classList.remove("running");
    thinkingRow.dataset.state = "ok";
    thinkingRow.classList.remove("open");
    thinkingRow.querySelector(".think-summary-text").textContent = thinkText.split("\n")[0] || "";
    thinkingRow.querySelector(".think-body").textContent = thinkText;
    thinkingRow.querySelector(".think-row-head")?.setAttribute("aria-expanded", "false");
    thinkingLive = false;
    thinkingRow = null;
    setProcessLive("");
  }

  function appendToThink(chunk) {
    if (!chunk) return;
    if (!thinkingRow || !thinkingLive) {
      const row = el("div", "think-row running");
      row.dataset.state = "running";
      row.innerHTML = `<div class="think-row-head" role="button" tabindex="0" aria-expanded="false">${THINK_BADGE_HTML}`
        + '<span class="think-title">思考</span><span class="think-sep" aria-hidden="true"></span>'
        + '<span class="think-summary"><span class="think-summary-text"></span></span>'
        + '<span class="think-chev" aria-hidden="true">▾</span></div><div class="think-body"></div>';
      const toggle = () => {
        const open = row.classList.toggle("open");
        row.querySelector(".think-row-head")?.setAttribute("aria-expanded", open ? "true" : "false");
      };
      row.querySelector(".think-row-head")?.addEventListener("click", toggle);
      row.querySelector(".think-row-head")?.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(); } });
      ensureProcess().appendChild(row);
      thinkingRow = row;
      thinkingLive = true;
      thinkText = "";
      setProcessLive("思考中…");
    }
    thinkText += chunk;
    const lines = thinkText.replace(/\s+$/, "").split("\n");
    thinkingRow.querySelector(".think-summary-text").textContent = lines[lines.length - 1] || "…";
    thinkingRow.querySelector(".think-body").textContent = thinkText;
    queueScroll(false);
  }

  function renderBubbleNow() {
    if (!bubble) return;
    bubble.innerHTML = `<div class="md-content">${renderMarkdown(bubbleText)}</div>`;
    decorateCodeBlocks(bubble);
    queueScroll(false);
  }

  function appendToBubble(text) {
    if (!text || !bubble) return;
    if (!hasToken) {
      hasToken = true;
      if (indicator) indicator.style.display = "none";
      finishThinking();
      collapseProcess();
      bubble.classList.add("streaming");
    }
    bubbleText += text;
    if (!renderTimer) renderTimer = setTimeout(() => { renderTimer = null; renderBubbleNow(); }, 100);
  }

  function processThinkingChunk(chunk) {
    thinkBuffer += chunk;
    while (true) {
      if (!inThink) {
        const idx = thinkBuffer.indexOf("<think>");
        if (idx === -1) { appendToBubble(thinkBuffer); thinkBuffer = ""; break; }
        appendToBubble(thinkBuffer.slice(0, idx));
        thinkBuffer = thinkBuffer.slice(idx + 7);
        inThink = true;
      } else {
        const idx = thinkBuffer.indexOf("</think>");
        if (idx === -1) { appendToThink(thinkBuffer); thinkBuffer = ""; break; }
        appendToThink(thinkBuffer.slice(0, idx));
        thinkBuffer = thinkBuffer.slice(idx + 8);
        inThink = false;
        finishThinking();
      }
    }
  }

  function addToolRow(name, args) {
    finishThinking();
    const id = ++toolSeq;
    const row = el("div", "tool-row running collapsed");
    row.innerHTML = `<button class="tool-row-line" type="button" aria-expanded="false">${TOOL_BADGE_HTML}`
      + `<span class="tool-row-title">${escapeHtml(name || "tool")}</span><span class="tool-row-sep"></span>`
      + '<span class="tool-row-summary"></span><span class="tool-row-chev">▾</span></button>'
      + '<div class="tool-row-body"><div class="tool-io-card"><div class="tool-io-section">'
      + '<span class="tool-io-label">输入</span><span class="tool-io-text"></span></div></div></div>';
    row.querySelector(".tool-row-summary").textContent = summarizeArgs(args) || "执行中…";
    row.querySelector(".tool-io-text").textContent = args && Object.keys(args).length ? JSON.stringify(args, null, 2) : "（无参数）";
    row.querySelector(".tool-row-line").addEventListener("click", () => {
      const c = row.classList.toggle("collapsed");
      row.querySelector(".tool-row-line").setAttribute("aria-expanded", c ? "false" : "true");
    });
    ensureProcess().appendChild(row);
    const entry = { id, name: name || "tool", row, ioCard: row.querySelector(".tool-io-card") };
    toolRows.set(id, entry);
    setProcessLive(`正在执行 ${entry.name}…`);
    queueScroll(false);
    return entry;
  }

  function findToolRow(name) {
    for (const entry of toolRows.values()) {
      if (entry.row.classList.contains("running") && (!name || entry.name === name)) return entry;
    }
    return null;
  }

  function finishToolRow(entry, output, isError) {
    if (!entry) return;
    entry.row.classList.remove("running");
    entry.row.classList.add(isError ? "error" : "done");
    setProcessLive("");
    if (output) {
      const s = String(output).replace(/\s+/g, " ");
      entry.row.querySelector(".tool-row-summary").textContent = s.length > 90 ? s.slice(0, 90) + "…" : s;
      const sec = el("div", "tool-io-section");
      const lab = el("span", "tool-io-label"); lab.textContent = "输出";
      const txt = el("span", "tool-io-text"); txt.textContent = String(output).length > 4000 ? String(output).slice(0, 4000) + "\n…（已截断）" : String(output);
      sec.append(lab, txt);
      entry.ioCard.append(el("div", "tool-io-divider"), sec);
    }
  }

  function renderPresentedFiles(content, wrapperEl = bubbleWrapper) {
    let payload;
    try { payload = JSON.parse(content); } catch { return; }
    renderPresentedFileList(payload?.files || [], wrapperEl);
  }

  function renderPresentedFileList(files, wrapperEl) {
    const parent = wrapperEl || bubbleWrapper;
    if (!files.length || !parent) return;
    const box = el("div", "file-cards");
    const sid = deps.getSessionId?.() || "";
    for (const f of files) {
      const name = f.path || f.filename || "";
      if (!name) continue;
      const card = el("div", "file-card");
      const enc = encodeURIComponent(name);
      const sidEnc = encodeURIComponent(sid);
      card.innerHTML = `<span class="file-card-icon">${iconHtml(fileCardIcon(name), 16)}</span>`
        + `<span class="file-card-main"><span class="file-card-name">${escapeHtml(name)}</span>`
        + `<span class="file-card-meta">${escapeHtml([f.size != null ? humanSize(f.size) : "", f.description || ""].filter(Boolean).join(" · "))}</span></span>`
        + `<span class="file-card-actions"><a class="file-card-btn open" target="_blank" rel="noopener" href="/preview/${sidEnc}/${enc}">打开</a>`
        + `<a class="file-card-btn dl" download="${escapeHtml(name)}" href="/download/${sidEnc}/${enc}">下载</a></span>`;
      box.appendChild(card);
    }
    if (box.children.length) parent.appendChild(box);
  }

  function addUserMsg(text, attachments = []) {
    removeWelcome();
    const row = el("div", "msg-row user");
    let html = text ? escapeHtml(text).replace(/\n/g, "<br/>") : "";
    if (attachments.length) {
      const items = attachments.map((a) => {
        if (a.isImage && a.url) {
          return `<figure class="attach-figure"><img class="attach-img" src="${escapeHtml(a.url)}" alt="${escapeHtml(a.name)}"`
            + ` data-view-url="${escapeHtml(a.url)}" data-download-url="${escapeHtml(a.downloadUrl || a.url)}" data-filename="${escapeHtml(a.name)}"/>`
            + `<figcaption class="attach-caption"><span class="attach-label">${escapeHtml(a.name)}</span></figcaption></figure>`;
        }
        return `<div class="file-chip">${iconHtml("i-doc")} <b>${escapeHtml(a.name)}</b></div>`;
      }).join("");
      html += `<div class="attach-inline">${items}</div>`;
    }
    row.innerHTML = `<div class="avatar">你</div><div class="user-content-wrapper"><div class="bubble">${html || "（空消息）"}</div></div>`;
    if (text) row.querySelector(".user-content-wrapper").appendChild(buildCopyButton(() => text));
    $("chatInner")?.appendChild(row);
    scrollBottom(true);
  }

  function addAgentBubble() {
    removeWelcome();
    const row = el("div", "msg-row agent");
    const avatar = el("div", "avatar"); avatar.textContent = "AI";
    const wrapper = el("div", "agent-content-wrapper");
    indicator = el("div", "generating-indicator"); indicator.textContent = "正在生成回复…";
    indicator.setAttribute("role", "status");
    bubble = el("div", "bubble md");
    wrapper.append(indicator, bubble);
    row.append(avatar, wrapper);
    $("chatInner")?.appendChild(row);
    bubbleWrapper = wrapper;
    bubbleText = ""; hasToken = false;
    scrollBottom(true);
    return bubble;
  }

  function setBubbleText(b, text) {
    bubbleText = text || "";
    hasToken = true;
    if (indicator) indicator.style.display = "none";
    b.innerHTML = `<div class="md-content">${renderMarkdown(bubbleText)}</div>`;
    decorateCodeBlocks(b);
    b.classList.remove("streaming");
    // 定稿的正文（最终回答 / 报错 / 历史回放）上方不再摊开过程行
    setProcessLive("");
    collapseProcess();
  }

  function addMetaLine(text) {
    const node = el("div", "meta-line");
    node.textContent = text;
    $("chatInner")?.appendChild(node);
  }

  function addDownloads(parent, downloads, sid = deps.getSessionId?.() || "") {
    if (!downloads?.length) return;
    const box = el("div", "msg-downloads");
    for (const d of downloads) {
      const a = el("a", "download-btn");
      // 下载地址按当前会话 id 现拼：agent 侧只知道文件名，老事件流里的 url 可能不带 sid
      const filename = d.filename || String(d.url || "").split("/").pop();
      a.href = sid && filename
        ? `/download/${encodeURIComponent(sid)}/${encodeURIComponent(filename)}`
        : d.url;
      a.download = filename;
      a.target = "_blank"; a.rel = "noopener";
      a.innerHTML = iconLabel("i-download", `下载 ${filename}`);
      box.appendChild(a);
    }
    (parent || $("chatInner")).appendChild(box);
  }

  function handleChatEvent(ev, targetBubble, sid) {
    if (ev.type === "thinking") processThinkingChunk(ev.content || "");
    else if (ev.type === "reasoning") appendToThink(ev.content || "");
    else if (ev.type === "llm_speed") {
      // 顶栏只认单次口径；turn_prompt_tokens / turn_output_tokens 是本轮累计，留给回答下方的 meta 行
      paintLastCall(ev.prompt_tokens, ev.output_tokens, !!ev.estimated);
      setSpeedDisplay(ev.tps, {
        output_tokens: ev.output_tokens, gen_sec: ev.gen_sec, prompt_tokens: ev.prompt_tokens,
        estimated: !!ev.estimated, turn_prompt_tokens: ev.turn_prompt_tokens,
      });
    } else if (ev.type === "tool_args_stream") {
      let entry = null;
      for (const e of toolRows.values()) {
        if (e.preparing && e.argIndex === (ev.index ?? 0)) { entry = e; break; }
      }
      if (!entry) {
        entry = addToolRow(ev.name || "tool", {});
        entry.argIndex = ev.index ?? 0;
        entry.preparing = true;
      }
      setProcessLive(`正在生成 ${ev.name || "工具"} 调用参数…`);
      entry.row.querySelector(".tool-row-summary").textContent =
        `正在生成工具参数… 已接收 ${Number(ev.chars || 0).toLocaleString()} 字符`;
      if (indicator && indicator.style.display !== "none") {
        indicator.textContent = `模型正在生成 ${ev.name || "工具"} 调用参数…`;
      }
      queueScroll(false);
    } else if (ev.type === "tool_call_start") {
      let entry = null;
      for (const e of toolRows.values()) {
        if (e.preparing && e.name === (ev.name || "tool")) { entry = e; break; }
      }
      if (entry) {
        entry.preparing = false;
        setProcessLive(`正在执行 ${entry.name}…`);
        entry.row.querySelector(".tool-row-summary").textContent = summarizeArgs(ev.args) || "执行中…";
        entry.row.querySelector(".tool-io-text").textContent =
          ev.args && Object.keys(ev.args).length ? JSON.stringify(ev.args, null, 2) : "（无参数）";
        queueScroll(false);
      } else {
        addToolRow(ev.name, ev.args);
      }
    } else if (ev.type === "tool_result") {
      finishThinking();
      const entry = findToolRow(ev.name);
      finishToolRow(entry, ev.content, !!ev.error);
      if (ev.name === "present" && !ev.error) renderPresentedFiles(ev.content);
    } else if (ev.type === "final_answer") {
      if (thinkBuffer) processThinkingChunk("");
      if (inThink) { appendToThink(thinkBuffer); thinkBuffer = ""; inThink = false; }
      finishThinking();
      if (renderTimer) clearTimeout(renderTimer);
      renderTimer = null;
      if (ev.content) bubbleText = ev.content;
      if (targetBubble) setBubbleText(targetBubble, bubbleText);
      if (ev.downloads?.length) addDownloads(bubbleWrapper || targetBubble, ev.downloads, sid);
      if (ev.elapsed_sec != null) { const m = usageMetaText(ev.usage, ev.elapsed_sec); if (m) addMetaLine(m); }
    } else if (ev.type === "stopped") {
      finishThinking();
      setProcessLive("");
      if (indicator) indicator.style.display = "none";
      if (bubble) bubble.classList.remove("streaming");
      if (bubble && !hasToken) setBubbleText(bubble, "已停止生成");
      else { collapseProcess(); addMetaLine("已停止生成"); }
    } else if (ev.type === "turn_stats") refreshStats(sid);
    else if (ev.type === "error") {
      setBubbleText(targetBubble || bubble, String(ev.content || ""));
      (targetBubble || bubble)?.classList.add("error");
    }
  }

  function addAttachment(file, displayName) {
    const name = displayName || file.name || "unnamed";
    pendingAttachments.push({ file, url: URL.createObjectURL(file), name, isImage: file.type ? file.type.startsWith("image/") : IMAGE_EXTS.includes(getExt(name)) });
  }

  function renderAttachPreview() {
    const box = $("attachItems");
    if (!box) return;
    box.textContent = "";
    $("attachPreview")?.classList.toggle("hidden", pendingAttachments.length === 0);
    pendingAttachments.forEach((att, idx) => {
      const item = el("div", "attach-item");
      item.innerHTML = (att.isImage ? `<img src="${escapeHtml(att.url)}" alt="" class="attach-thumb" />` : `<span class="attach-file-icon">${iconHtml("i-doc")}</span>`)
        + `<span class="attach-name">${escapeHtml(att.name)} (${(att.file.size / 1024).toFixed(1)} KB)</span>`
        + `<button class="attach-remove-btn" type="button" title="移除">×</button>`;
      item.querySelector("button").addEventListener("click", () => {
        URL.revokeObjectURL(att.url);
        pendingAttachments.splice(idx, 1);
        renderAttachPreview();
      });
      box.appendChild(item);
    });
  }

  function clearAttachments() {
    while (pendingAttachments.length) URL.revokeObjectURL(pendingAttachments.pop().url);
    renderAttachPreview();
  }

  function selectionPrefix() {
    if (!zwcadSelection.active || !zwcadSelection.handles.length) return "";
    const ents = (zwcadSelection.entities || []).filter((e) => e && e.handle);
    const parts = ents.length ? ents.map((e) => `${e.handle}${e.layer ? "(" + e.layer + ")" : ""}${e.type ? "<" + e.type + ">" : ""}`) : zwcadSelection.handles;
    return `[selected: ${parts.join(", ")}] `;
  }

  async function maybeSetTitle(text, sid) {
    if (!text || !sid) return;
    const row = document.querySelector(`.session-item[data-sid="${CSS.escape(sid)}"]`);
    const title = row?.querySelector(".session-item-title")?.textContent || "";
    if (title && title !== "新对话") return;
    try {
      await fetch(`/api/session/${encodeURIComponent(sid)}`, {
        method: "PATCH", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title: text.replace(/\s+/g, " ").trim().slice(0, 20) }),
      });
    } catch { /* ignore */ }
  }

  async function sendChat(overrideText) {
    const sid = deps.getSessionId?.();
    if (!sid || busy) return false;
    const input = $("msgInput");
    const text = overrideText !== undefined ? String(overrideText) : String(input.value || "").trim();
    const attachments = pendingAttachments.slice();
    if (!text && !attachments.length) return false;
    busy = true;
    chatAbort = new AbortController();
    $("sendBtn").classList.add("hidden");
    $("sendBtn").disabled = true;
    showStopButton();
    input.value = "";
    autoGrowInput();
    lockInput("正在生成回复…");

    try {
      const uploaded = [];
      for (const att of attachments) {
        if (att.file.size > MAX_UPLOAD_BYTES) { toast(`${att.name} 超过 50MB 上限，已跳过`, { kind: "error" }); uploaded.push(null); continue; }
        addMetaLine(`正在上传 ${att.name}…`);
        try { uploaded.push(await uploadFile(att.file, sid, att.name)); } catch (e) { toast(`上传失败：${e.message}`, { kind: "error" }); uploaded.push(null); }
      }
      clearAttachments();
      const uploadedNames = uploaded.filter(Boolean).map((r) => r.filename);
      const imageUrls = attachments.map((a, i) => a.isImage && uploaded[i] ? uploaded[i].path : null).filter(Boolean);
      const prefix = selectionPrefix();
      const message = uploadedNames.length
        ? (text ? `${prefix}${text}\n\n[系统提示：用户已上传文件 ${uploadedNames.map((n) => "uploads/" + n).join(", ")}，可用 read_uploaded_image / list_uploads 工具查看]` : `${prefix}用户上传了文件 ${uploadedNames.map((n) => "uploads/" + n).join(", ")}`)
        : prefix + text;
      addUserMsg(text || `发送了 ${uploadedNames.join(", ") || "文件"}`, attachments.map((a, i) => ({
        name: uploaded[i]?.filename || a.name, url: uploaded[i]?.preview_data_url || a.url,
        downloadUrl: uploaded[i] ? `/file/${sid}/${uploaded[i].filename}` : a.url, isImage: a.isImage,
      })));
      maybeSetTitle(text || uploadedNames[0] || "", sid);
      resetChatStreamState();
      const b = addAgentBubble();
      unlockInput("描述你的任务…（Enter 发送，Shift+Enter 换行）");
      lockInput("正在生成回复…");
      try {
        const resp = await fetch(`/api/chat/${encodeURIComponent(sid)}`, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ message, image_urls: imageUrls }), signal: chatAbort.signal,
        });
        if (!resp.ok || !resp.body) throw new Error(`HTTP ${resp.status}`);
        await readSseStream(resp.body, (ev) => handleChatEvent(ev, b, sid));
      } catch (e) {
        if (e.name !== "AbortError") { setBubbleText(b, `请求失败：${e.message}`); b.classList.add("error"); }
      }
      return true;
    } finally {
      busy = false;
      chatAbort = null;
      settleProcess();
      unlockInput("描述你的任务…（Enter 发送，Shift+Enter 换行，可粘贴图片）");
      hideStopButton();
      $("sendBtn").classList.remove("hidden");
      $("sendBtn").disabled = false;
      refreshStats(sid);
      deps.refreshSessions?.();
    }
  }

  async function stopChat() {
    const sid = deps.getSessionId?.();
    if (!sid) return;
    $("stopBtn").disabled = true;
    try { await fetch(`/api/chat/${encodeURIComponent(sid)}/stop`, { method: "POST" }); } catch { /* ignore */ }
    setTimeout(() => { if (chatAbort) chatAbort.abort(); }, 400);
  }

  let resumeGen = 0;

  function cleanTurnDisplayText(t) {
    let s = String(t || "");
    const idx = s.indexOf("\n\n[系统提示：用户已上传文件");
    if (idx !== -1) s = s.slice(0, idx);
    if (s.startsWith("[selected:") && s.indexOf("] ") !== -1 && s.indexOf("] ") < 240) s = s.slice(s.indexOf("] ") + 2);
    return s;
  }

  function drawTurnUser(text, attsRaw) {
    const attachments = (attsRaw || []).map((a) => ({
      name: a.name || "image", url: a.data_url || a.url || "",
      downloadUrl: a.download_url || a.downloadUrl || "",
      isImage: a.is_image !== undefined ? !!a.is_image : IMAGE_EXTS.includes(getExt(a.name || "")),
    }));
    const clean = cleanTurnDisplayText(text);
    if (clean || attachments.length) addUserMsg(clean || "发送了文件", attachments);
  }

  async function resumeInflightTurn(s, sid, myGen) {
    const evs = Array.isArray(s.events) ? s.events : [];
    let lastEnd = -1;
    for (let i = evs.length - 1; i >= 0; i--) {
      if (evs[i].type === "chat_turn_end") { lastEnd = i; break; }
    }
    const sinceIdx = lastEnd + 1;
    const tail = evs.slice(sinceIdx);
    if (tail.some((e) => e.type === "chat_turn_end")) return;
    if (!s.chat_running && !s.inflight_turn && !tail.length) return;

    let target = null;
    let drewUser = false;
    for (const ev of tail) {
      if (ev.type === "turn_start") {
        drawTurnUser(ev.display_text || ev.user_text, ev.user_attachments);
        target = addAgentBubble();
        drewUser = true;
      } else if (ev.type === "chat_turn_end") {
        settleProcess();
      } else {
        if (!target) {
          if (!drewUser && s.inflight_turn) {
            drawTurnUser(s.inflight_turn.display_text || s.inflight_turn.user_text, s.inflight_turn.user_attachments);
            drewUser = true;
          }
          target = addAgentBubble();
        }
        handleChatEvent(ev, target, sid);
      }
    }
    if (!target && s.inflight_turn && (s.inflight_turn.user_text || (s.inflight_turn.user_attachments || []).length)) {
      drawTurnUser(s.inflight_turn.display_text || s.inflight_turn.user_text, s.inflight_turn.user_attachments);
      if (s.chat_running) target = addAgentBubble();
    }
    if (!s.chat_running || myGen !== resumeGen || deps.getSessionId?.() !== sid) return;

    busy = true;
    lockInput("正在生成回复…");
    showStopButton();
    $("sendBtn")?.classList.add("hidden");
    chatAbort = new AbortController();
    try {
      const resp = await fetch(`/api/chat/${encodeURIComponent(sid)}/events?since=${evs.length}`, {
        credentials: "same-origin", signal: chatAbort.signal,
      });
      if (resp.ok && resp.body) {
        await readSseStream(resp.body, (ev) => {
          if (ev.type === "chat_stream_end" || ev.type === "chat_turn_end") return;
          handleChatEvent(ev, target, sid);
        });
      }
    } catch (e) {
      if (e && e.name !== "AbortError") toast(`恢复实时流中断：${e.message}`, { kind: "warn" });
    } finally {
      if (myGen === resumeGen) {
        busy = false;
        chatAbort = null;
        settleProcess();
        unlockInput("描述你的任务…（Enter 发送，Shift+Enter 换行，可粘贴图片）");
        hideStopButton();
        $("sendBtn")?.classList.remove("hidden");
        if ($("sendBtn")) $("sendBtn").disabled = false;
      }
      if (myGen === resumeGen && deps.getSessionId?.() === sid) {
        try {
          const latest = await apiGet(`/api/session/${encodeURIComponent(sid)}`);
          renderTurns(latest.turns || []);
        } catch { /* keep streamed view */ }
      }
    }
  }

  function renderTurns(turns) {
    const inner = $("chatInner");
    inner.innerHTML = "";
    resetChatStreamState();
    if (!turns || !turns.length) { inner.innerHTML = welcomeHTML(); return; }
    inner.classList.add("bulk");
    for (const t of turns || []) {
      const attachments = (t.user_attachments || []).map((a) => ({
        name: a.name || "image", url: a.data_url || "", downloadUrl: a.download_url || "",
        isImage: a.is_image !== undefined ? !!a.is_image : IMAGE_EXTS.includes(getExt(a.name || "")),
      }));
      let userText = t.user_text || "";
      const idx = userText.indexOf("\n\n[系统提示：用户已上传文件");
      if (idx !== -1) userText = userText.slice(0, idx);
      if (userText || attachments.length) addUserMsg(userText, attachments);
      if (t.agent_text) {
        addAgentBubble();
        setBubbleText(bubble, maskServerPaths(t.agent_text));
        renderPresentedFileList(t.presented_files || [], bubbleWrapper);
        const shown = new Set((t.presented_files || []).map((f) => f.path));
        addDownloads(bubbleWrapper || bubble,
          (t.agent_downloads || []).filter((d) => !shown.has(d.filename)));
        if (t.elapsed_sec != null && t.usage && (t.usage.total || t.usage.prompt)) {
          const m = usageMetaText(t.usage, t.elapsed_sec);
          if (m) addMetaLine(m);
        }
      }
    }
    inner.classList.remove("bulk");
    scrollBottom();
  }

  function setZwcadBindings(bindings, max) {
    zwcad.bindings = Array.isArray(bindings) ? bindings.slice(0, zwcad.max) : [];
    if (max) zwcad.max = max;
    zwcad.selected = {};
    for (const b of zwcad.bindings) if (b?.document) zwcad.selected[b.document] = b;
    paintZwcadBadge();
  }

  function zwcadLabel(d) { return d?.name || String(d?.document || "").split(/[\\/]/).pop() || "(未命名图纸)"; }
  function paintZwcadBadge() {
    const badge = $("zwcadBadge");
    if (!badge) return;
    const n = zwcad.bindings.length;
    const text = !n ? "未连接" : (!zwcad.running && !zwcad.probing ? `绑定 ${n} · ZWCAD 未开` : `联动 ${n}`);
    badge.textContent = text;
    badge.className = "zwcad-badge " + (!n ? "off" : (!zwcad.running && !zwcad.probing ? "warn" : "on"));
  }

  async function zwcadProbe() {
    zwcad.probing = true;
    try {
      const r = await fetch("/api/zwcad/documents");
      const data = await r.json();
      zwcad.docs = Array.isArray(data.documents) ? data.documents : [];
      zwcad.running = !!data.running;
      zwcad.error = data.error || ""; zwcad.hint = data.hint || ""; zwcad.link = data.link || null;
      if (data.max_bind) zwcad.max = data.max_bind;
    } catch (e) { zwcad.error = `检测失败：${e.message}`; zwcad.running = false; }
    finally { zwcad.probing = false; paintZwcadBadge(); }
  }

  function renderZwcadModal() {
    const st = $("zwcadStatus"), host = $("zwcadDocs");
    if (!st || !host) return;
    st.textContent = zwcad.probing ? "正在检测 ZWCAD…" : (zwcad.running ? `已连接 ZWCAD，发现 ${zwcad.docs.length} 个打开的文档` : `未检测到正在运行的 ZWCAD（${zwcad.error || zwcad.hint || "可先打开桌面 ZWCAD"}）`);
    host.textContent = "";
    if (zwcad.running) {
      for (const d of zwcad.docs) {
        const key = d.document || d.full_name || d.name;
        const checkedBox = !!zwcad.selected[key];
        const row = el("label", "zwcad-doc-row" + (checkedBox ? " checked" : ""));
        const cb = el("input"); cb.type = "checkbox"; cb.checked = checkedBox;
        cb.disabled = !checkedBox && Object.keys(zwcad.selected).length >= zwcad.max;
        cb.addEventListener("change", () => {
          if (cb.checked) {
            if (Object.keys(zwcad.selected).length >= zwcad.max) { cb.checked = false; return; }
            zwcad.selected[key] = { document: key, name: d.name || "", full_name: d.full_name || key };
          } else delete zwcad.selected[key];
          renderZwcadModal();
        });
        const main = el("span", "zwcad-doc-main");
        const nm = el("span", "zwcad-doc-name"); nm.textContent = zwcadLabel(d);
        const pth = el("span", "zwcad-doc-path"); pth.textContent = d.full_name || d.document || "";
        main.append(nm, pth);
        row.append(cb, main);
        host.appendChild(row);
      }
    }
    const n = Object.keys(zwcad.selected).length;
    if ($("zwcadHint")) $("zwcadHint").textContent = `已选 ${n} 个 · 最多 ${zwcad.max} 个`;
    if ($("zwcadApplyBtn")) $("zwcadApplyBtn").disabled = zwcad.probing;
  }

  async function applyZwcad(list) {
    const sid = deps.getSessionId?.();
    if (!sid) return;
    try {
      const r = await fetch(`/api/session/${encodeURIComponent(sid)}/zwcad_bindings`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ documents: list }),
      });
      const data = await r.json();
      if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
      setZwcadBindings(data.bindings || [], data.max_bind);
      renderZwcadModal();
    } catch (e) { toast("绑定失败：" + e.message, { kind: "error" }); }
  }

  function paintZwcadSelection() {
    const bar = $("zwcadSelectionBar");
    if (!bar) return;
    bar.classList.toggle("hidden", !zwcadSelection.active || !zwcadSelection.handles.length);
    $("zwcadSelectionText").textContent = zwcadSelection.active ? `已选 ${zwcadSelection.handles.length} 个图元` : "未选择图元";
  }

  function bind() {
    $("attachBtn")?.addEventListener("click", () => { if (!$("attachBtn").disabled) $("fileInput")?.click(); });
    $("fileInput")?.addEventListener("change", (e) => {
      for (const f of e.target.files || []) addAttachment(f);
      e.target.value = "";
      renderAttachPreview();
    });
    $("msgInput")?.addEventListener("paste", (e) => {
      if (deps.isTaskMode?.()) return;
      const files = [];
      for (const it of e.clipboardData?.items || []) if (it.kind === "file" && it.type.startsWith("image/")) { const f = it.getAsFile(); if (f) files.push(f); }
      if (!files.length) return;
      e.preventDefault();
      files.forEach((f, i) => addAttachment(f, `pasted-${Date.now()}${files.length > 1 ? "-" + (i + 1) : ""}.${pickImageExt(f.type)}`));
      renderAttachPreview();
    });
    $("chatInner")?.addEventListener("click", (e) => {
      const chip = e.target.closest?.(".welcome-chip");
      if (chip) {
        const input = $("msgInput");
        if (input && !input.disabled) { input.value = chip.dataset.prompt || ""; autoGrowInput(); input.focus(); }
        return;
      }
      const img = e.target.closest?.(".attach-img, .form-intro-img");
      if (img) { e.preventDefault(); openLightbox(img.dataset.viewUrl || img.src, img.dataset.downloadUrl || img.src, img.dataset.filename || img.alt); }
    });
    $("imageLightbox")?.addEventListener("click", (e) => { if (e.target.id === "imageLightbox") closeLightbox(); });
    $("lightboxClose")?.addEventListener("click", closeLightbox);

    $("zwcadBtn")?.addEventListener("click", async () => {
      openModal("zwcadModal");
      await zwcadProbe();
      renderZwcadModal();
      if (!zwcadPoll) zwcadPoll = setInterval(async () => { if (!$("zwcadModal")?.classList.contains("hidden")) { await zwcadProbe(); renderZwcadModal(); } }, 3000);
    });
    const closeZwcad = () => { if (zwcadPoll) clearInterval(zwcadPoll); zwcadPoll = null; closeModal("zwcadModal"); };
    $("zwcadCloseBtn")?.addEventListener("click", closeZwcad);
    $("zwcadModal")?.addEventListener("click", (e) => { if (e.target.id === "zwcadModal") closeZwcad(); });
    $("zwcadRefreshBtn")?.addEventListener("click", async () => { await zwcadProbe(); renderZwcadModal(); });
    $("zwcadApplyBtn")?.addEventListener("click", () => applyZwcad(Object.values(zwcad.selected)));
    $("zwcadUnbindBtn")?.addEventListener("click", async () => { zwcad.selected = {}; await applyZwcad([]); });
    $("zwcadPickBtn")?.addEventListener("click", async () => {
      try {
        const r = await fetch("/api/zwcad/selection");
        const data = await r.json();
        zwcadSelection = data.ok ? { handles: data.handles || [], entities: data.entities || [], document: data.document || "", active: !!(data.handles || []).length } : { handles: [], active: false };
      } catch { zwcadSelection = { handles: [], active: false }; }
      paintZwcadSelection();
    });
    $("zwcadClearSelectionBtn")?.addEventListener("click", () => { zwcadSelection = { handles: [], active: false }; paintZwcadSelection(); });
  }

  return {
    bind, sendChat, stopChat, renderTurns, setZwcadBindings, clearAttachments,
    isBusy: () => busy,
    loadChatSession(s, sid) {
      resumeGen += 1;
      const myGen = resumeGen;
      if (chatAbort) chatAbort.abort();
      chatAbort = null;
      busy = false;
      resetChatStreamState();
      clearAttachments();
      unlockInput("描述你的任务…（Enter 发送，Shift+Enter 换行，可粘贴图片）");
      hideStopButton();
      $("sendBtn")?.classList.remove("hidden");
      $("sendBtn") && ($("sendBtn").disabled = false);
      setZwcadBindings(s.zwcad_bindings || [], s.zwcad_max_bind);
      paintZwcadSelection();
      renderTurns(s.turns || []);
      // 顶栏四项是最近一次调用的单次口径：先清零，再由 /api/stats 的 last_llm 恢复
      resetTokenStats();
      setSpeedDisplay(0, null);
      refreshStats(sid);
      void resumeInflightTurn(s, sid, myGen);
    },
  };
}
