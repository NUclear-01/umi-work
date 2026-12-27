import { $, el, iconHtml, iconLabel, renderMarkdown, scrollBottom, queueScroll,
  unlockInput, lockInput, isChatAutoFollow } from "./util.js";
import { LOGO_LIVE_HTML, LOGO_STILL_HTML, maskServerPaths } from "./core/icons.js";

const BADGE_HTML = `<span class="badge-live">${LOGO_LIVE_HTML}</span><span class="badge-still">${LOGO_STILL_HTML}</span>`;
const HB_SEC_RX = /生成中\s*(\d+)\s*s/;

export function initTrace(deps) {
  let host = null;
  let body = null;
  let renderedCount = 0;
  let liveEl = null;
  let notesBox = null;
  let notesGroup = null;
  let beatAnchor = null;
  let hbTimer = null;
  let itemNodes = new WeakMap();
  let answerBoxes = [];
  let checkpointNodes = [];
  let currentCpId = null;
  let questionCpId = null;
  let collapsedCp = null;
  const mdTimers = new WeakMap();

  function iconSpan(id) {
    const s = el("span", "tr-ico");
    s.dataset.icon = id || "";
    s.innerHTML = `<svg width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><use href="#${id}"></use></svg>`;
    return s;
  }

  function traceRow(kind, cls, text, iconId) {
    const classes = ["tr-row", `tr-${kind || "note"}`].concat(cls ? String(cls).split(/\s+/).filter(Boolean) : []);
    const row = el("div", classes.join(" "));
    if (iconId) row.appendChild(iconSpan(iconId));
    const span = el("span", "tr-text");
    span.textContent = maskServerPaths(text);
    row.appendChild(span);
    return row;
  }

  function ensureHost() {
    if (host && host.isConnected) return host;
    host = el("div", "task-process");
    body = el("div", "task-process-body");
    host.appendChild(body);
    $("chatInner")?.appendChild(host);
    startHeartbeatTimer();
    return host;
  }

  function clearLive() {
    if (liveEl && liveEl.isConnected) liveEl.remove();
    liveEl = null;
  }

  function renderMdNow(node, text) {
    node.innerHTML = renderMarkdown(text);
  }

  function scheduleMd(node, text, immediate = false) {
    if (immediate) {
      const t = mdTimers.get(node);
      if (t) clearTimeout(t);
      mdTimers.delete(node);
      renderMdNow(node, text);
      return;
    }
    if (mdTimers.has(node)) return;
    const timer = setTimeout(() => {
      mdTimers.delete(node);
      if (node.isConnected) {
        renderMdNow(node, node._raw || "");
        if (node.parentElement?.classList.contains("live")) node.scrollTop = node.scrollHeight;
      }
    }, 120);
    mdTimers.set(node, timer);
  }

  function thinkLabel(box, item, terminal) {
    const n = String(item.text || "").length;
    const live = !item.done && !terminal;
    box.classList.toggle("live", live);
    if (!live) {
      box.open = false;
      return `思考 · ${n} 字`;
    }
    box.open = true;
    let secs = null;
    if (beatAnchor) secs = beatAnchor.secs + Math.floor(Math.max(0, Date.now() - beatAnchor.at) / 1000);
    else if (item.startedAt) secs = Math.max(0, Math.floor((Date.now() - item.startedAt) / 1000));
    return secs != null ? `思考 · 生成中 ${secs}s｜${n} 字` : "思考 · 生成中…";
  }

  function updateReasoningNode(item, terminal) {
    const box = itemNodes.get(item);
    if (!box || !box.isConnected) return;
    const md = box.querySelector(".tr-md");
    md._raw = item.text || "";
    scheduleMd(md, md._raw, !!item.done || !!terminal);
    if (item.channel === "thinking") {
      const label = thinkLabel(box, item, terminal);
      const sumText = box.querySelector(".tr-flow-sum-text");
      if (sumText) sumText.textContent = label;
    } else if (item.done || terminal) {
      box.classList.add("is-done");
    }
  }

  function appendReasoning(item, state) {
    const terminal = !!state.outcome;
    const thinking = item.channel === "thinking";
    if (!thinking) {
      clearLive();
      for (const old of answerBoxes) if (old.isConnected && !old.classList.contains("is-done")) old.remove();
      answerBoxes = [];
    }
    let box;
    if (thinking) {
      box = document.createElement("details");
      box.className = "tr-row tr-flow tr-think";
      const sum = document.createElement("summary");
      sum.className = "tr-flow-sum";
      sum.innerHTML = `<span class="tr-flow-ico" aria-hidden="true">${BADGE_HTML}</span><span class="tr-flow-sum-text"></span>`;
      const md = el("div", "tr-md");
      box.append(sum, md);
      box.open = true;
    } else {
      box = el("div", "tr-row tr-flow tr-answer");
      box.appendChild(el("div", "tr-md"));
      answerBoxes.push(box);
    }
    const md = box.querySelector(".tr-md");
    md._raw = item.text || "";
    renderMdNow(md, md._raw);
    body.appendChild(box);
    itemNodes.set(item, box);
    updateReasoningNode(item, terminal);
    if (thinking && box.classList.contains("live")) box.querySelector(".tr-md").scrollTop = md.scrollHeight;
  }

  function applyChoice(cp) {
    Promise.resolve(deps.onRespondText?.(cp)).then((ok) => {
      if (ok === false && questionCpId != null) renderActiveCheckpoint(deps.getTaskState(), true);
    });
  }

  function checkpointBox(item, state) {
    const box = el("div", "task-checkpoint" + (item.resolved ? " resolved" : ""));
    box.dataset.cp = String(item.cp_id == null ? "" : item.cp_id);
    box.dataset.resolved = item.resolved ? "1" : "0";
    const active = !item.resolved && !state.outcome && state.checkpoint && !state.checkpoint.resolved
      && (String(state.checkpoint.cp_id) === String(item.cp_id)
          || (item.checkpoint_id && String(state.checkpoint.checkpoint_id) === String(item.checkpoint_id)));
    box.dataset.active = active ? "1" : "0";
    const labelText = item.resolved ? "已提交" : (item.mode === "form" ? "需要你填写参数" : "需要你的响应");
    const label = el("div", "task-checkpoint-label");
    label.innerHTML = iconLabel(item.resolved ? "i-check" : "i-pause", labelText);
    const prompt = el("div", "task-checkpoint-prompt md-content");
    prompt.innerHTML = renderMarkdown(item.prompt || "");
    box.append(label, prompt);

    if (item.resolved || !active) {
      const done = el("div", "task-checkpoint-hint");
      if (item.resolved) done.textContent = `已提交：${item.content || "参数已提交"}`;
      else done.textContent = "这一步已继续执行（该提问已关闭）";
      box.appendChild(done);
    } else if (item.mode === "form") {
      const row = el("div", "task-checkpoint-inline-actions");
      const openBtn = el("button", "task-input-open-btn");
      openBtn.type = "button";
      openBtn.innerHTML = iconLabel("i-clipboard", "填写参数");
      openBtn.addEventListener("click", () => deps.onOpenCheckpoint?.(item.cp_id));
      const dftBtn = el("button", "task-choice-btn");
      dftBtn.type = "button";
      dftBtn.innerHTML = iconLabel("i-check", "全部用默认值");
      dftBtn.addEventListener("click", () => {
        dftBtn.disabled = true;
        Promise.resolve(deps.onUseDefaults?.()).finally(() => { dftBtn.disabled = false; });
      });
      row.append(openBtn, dftBtn);
      box.appendChild(row);
    } else if (item.mode === "choice") {
      const hint = el("div", "task-checkpoint-hint");
      hint.textContent = "在上方问题卡片选择一项，或在输入框直接回复…";
      box.appendChild(hint);
    } else {
      const hint = el("div", "task-checkpoint-hint");
      hint.textContent = "请在下方输入框中输入回复，按 Enter 提交…";
      box.appendChild(hint);
    }
    return box;
  }

  function refreshCheckpointNodes(state) {
    for (const entry of checkpointNodes) {
      const { item, node } = entry;
      if (!node || !node.isConnected) continue;
      const active = !item.resolved && !state.outcome && state.checkpoint && !state.checkpoint.resolved
        && (String(state.checkpoint.cp_id) === String(item.cp_id)
            || (item.checkpoint_id && String(state.checkpoint.checkpoint_id) === String(item.checkpoint_id)));
      if (node.dataset.resolved === (item.resolved ? "1" : "0") && node.dataset.active === (active ? "1" : "0")) continue;
      const fresh = checkpointBox(item, state);
      node.replaceWith(fresh);
      entry.node = fresh;
      itemNodes.set(item, fresh);
    }
  }

  function appendItem(item, state) {
    const terminal = !!state.outcome;
    if (item.kind === "progress") {
      if (item.action === "live") {
        notesBox = null; notesGroup = null;
        if (!liveEl || !liveEl.isConnected) {
          liveEl = traceRow("tool", "tr-live", item.text, item.iconId || "i-wrench");
        } else {
          liveEl.className = `tr-row tr-${item.traceKind || "tool"} tr-live`;
          const oldIco = liveEl.querySelector(".tr-ico");
          if (oldIco) oldIco.remove();
          if (item.iconId) liveEl.insertBefore(iconSpan(item.iconId), liveEl.firstChild);
          liveEl.querySelector(".tr-text").textContent = maskServerPaths(item.text);
        }
        body.appendChild(liveEl);
        itemNodes.set(item, liveEl);
      } else if (item.action === "beat") {
        const m = HB_SEC_RX.exec(item.text || "");
        if (m) beatAnchor = { secs: Number(m[1]), at: Date.now() };
        for (const node of body.querySelectorAll(".tr-think.live")) {
          const found = state.timeline.find((it) => it.kind === "reasoning" && itemNodes.get(it) === node);
          if (found) updateReasoningNode(found, false);
        }
        itemNodes.set(item, null);
      } else {
        clearLive();
        if (item.action === "note") {
          if (!notesBox || !notesBox.isConnected || notesGroup !== item.group) {
            notesBox = document.createElement("details");
            notesBox.className = "tr-notes";
            const sum = document.createElement("summary");
            const inner = el("div", "tr-notes-body");
            notesBox.append(sum, inner);
            body.appendChild(notesBox);
            notesGroup = item.group;
          }
          const nb = notesBox.querySelector(".tr-notes-body");
          const row = traceRow("note", "", item.text, item.iconId || "i-info");
          nb.appendChild(row);
          notesBox.querySelector("summary").textContent = `业务详情 ${nb.children.length} 条`;
          itemNodes.set(item, row);
        } else {
          notesBox = null; notesGroup = null;
          const cls = item.action === "result" && !String(item.cls || "").includes("tr-result-row")
            ? `tr-result-row ${item.cls || ""}` : (item.cls || "");
          const row = traceRow(item.traceKind || "note", cls, item.text, item.iconId);
          body.appendChild(row);
          itemNodes.set(item, row);
          scrollBottom(true);
        }
      }
    } else if (item.kind === "reasoning") {
      notesBox = null; notesGroup = null;
      appendReasoning(item, state);
    } else if (item.kind === "artifact") {
      notesBox = null; notesGroup = null;
      clearLive();
      const row = traceRow("output", "", `已交付 ${item.filename}${item.label ? " · " + item.label : ""}（右栏可下载）`, "i-box");
      body.appendChild(row);
      itemNodes.set(item, row);
    } else if (item.kind === "checkpoint") {
      notesBox = null; notesGroup = null;
      clearLive();
      const node = checkpointBox(item, state);
      body.appendChild(node);
      itemNodes.set(item, node);
      checkpointNodes.push({ item, node });
      refreshCheckpointNodes(state);
      scrollBottom(true);
    }
  }

  function syncHeartbeat() {
    if (!body || !body.isConnected) { stopHeartbeatTimer(); return; }
    if (!body.querySelector(".tr-think.live")) return;
    const state = deps.getTaskState();
    for (const item of state?.timeline || []) {
      if (item.kind === "reasoning" && item.channel === "thinking" && !item.done) updateReasoningNode(item, !!state.outcome);
    }
  }
  function startHeartbeatTimer() {
    if (!hbTimer) hbTimer = setInterval(syncHeartbeat, 1000);
  }
  function stopHeartbeatTimer() {
    if (hbTimer) { clearInterval(hbTimer); hbTimer = null; }
  }

  function renderFull(state) {
    stopHeartbeatTimer();
    if (host && host.isConnected) host.remove();
    host = null;
    body = null;
    renderedCount = 0;
    liveEl = null;
    notesBox = null;
    notesGroup = null;
    beatAnchor = null;
    answerBoxes = [];
    checkpointNodes = [];
    itemNodes = new WeakMap();
    ensureHost();
    for (const item of state.timeline || []) {
      appendItem(item, state);
      renderedCount += 1;
    }
    scrollBottom();
  }

  function clear() {
    stopHeartbeatTimer();
    clearQuestionCard();
    if (host && host.isConnected) host.remove();
    host = null; body = null;
    renderedCount = 0;
    liveEl = null; notesBox = null; notesGroup = null;
    beatAnchor = null; answerBoxes = []; checkpointNodes = [];
    itemNodes = new WeakMap();
  }

  function sync(state, ev) {
    if (!body || !body.isConnected || (ev && ev.type === "task_start")) {
      renderFull(state);
      return;
    }
    while (renderedCount < state.timeline.length) {
      appendItem(state.timeline[renderedCount], state);
      renderedCount += 1;
    }
    for (let i = Math.max(0, state.timeline.length - 12); i < state.timeline.length; i++) {
      const item = state.timeline[i];
      if (item.kind === "reasoning" && itemNodes.get(item)) updateReasoningNode(item, !!state.outcome);
    }
    for (const item of state.timeline) {
      if (item.kind === "reasoning" && !item.done) updateReasoningNode(item, !!state.outcome);
    }
    refreshCheckpointNodes(state);
    if (ev && (ev.type === "task_done" || ev.type === "task_error")) stopHeartbeatTimer();
    if (isChatAutoFollow()) queueScroll(false);
  }

  function clearQuestionChip() { $("questionReopen")?.remove(); }

  function closeQuestionCard() {
    questionCpId = null;
    clearQuestionChip();
    const qHost = $("taskQuestionHost");
    if (qHost) { qHost.classList.add("hidden", "collapsed"); qHost.textContent = ""; }
  }

  function clearQuestionCard() { closeQuestionCard(); }

  function showQuestionChip() {
    if ($("questionReopen") || questionCpId == null) return;
    const chip = el("button", "task-qcard-chip");
    chip.type = "button";
    chip.id = "questionReopen";
    chip.innerHTML = iconLabel("i-help", "还有一问没答：展开问题卡片");
    chip.addEventListener("click", () => {
      collapsedCp = null;
      const qHost = $("taskQuestionHost");
      qHost?.classList.remove("collapsed");
      clearQuestionChip();
    });
    $("chatInner")?.appendChild(chip);
  }

  function renderQuestionCard(cp) {
    const qHost = $("taskQuestionHost");
    if (!qHost || !cp) return closeQuestionCard();
    clearLive();
    questionCpId = cp.cp_id ?? null;
    qHost.textContent = "";
    qHost.classList.remove("hidden");
    qHost.classList.toggle("collapsed", collapsedCp != null && String(collapsedCp) === String(questionCpId));
    if (qHost.classList.contains("collapsed")) showQuestionChip();
    else clearQuestionChip();

    const card = el("section", "task-qcard");
    card.setAttribute("role", "group");
    card.setAttribute("aria-label", "任务需要你的回答");
    const head = el("header", "task-qcard-head");
    const eyebrow = el("div", "task-qcard-eyebrow"); eyebrow.textContent = "需要你的回答";
    const fold = el("button", "task-qcard-fold"); fold.type = "button"; fold.textContent = "收起";
    fold.addEventListener("click", () => {
      collapsedCp = questionCpId;
      qHost.classList.add("collapsed");
      showQuestionChip();
    });
    head.append(eyebrow, fold);
    const title = el("div", "task-qcard-title md-content");
    title.innerHTML = renderMarkdown(cp.prompt || "");

    const list = el("div", "task-qcard-options");
    (cp.options || []).forEach((opt, i) => {
      const value = opt && typeof opt === "object" ? (opt.value !== undefined ? opt.value : opt.label) : opt;
      const labelText = opt && typeof opt === "object" ? String(opt.label != null ? opt.label : value) : String(opt);
      const desc = opt && typeof opt === "object" && opt.description ? String(opt.description) : "";
      const btn = el("button", "task-qcard-option");
      btn.type = "button";
      btn.setAttribute("role", "radio");
      btn.setAttribute("aria-checked", "false");
      const num = el("span", "task-qcard-num"); num.textContent = String(i + 1);
      const copy = el("span", "task-qcard-copy");
      const line = el("span", "task-qcard-line");
      const lab = el("span", "task-qcard-label"); lab.textContent = labelText;
      line.appendChild(lab);
      if (desc) { const d = el("span", "task-qcard-desc"); d.textContent = desc; line.appendChild(d); }
      copy.appendChild(line);
      btn.append(num, copy);
      btn.addEventListener("click", async () => {
        qHost.querySelectorAll("button, input").forEach((n) => { n.disabled = true; });
        btn.classList.add("selected");
        await applyChoice(String(value));
      });
      list.appendChild(btn);
    });

    const customRow = el("div", "task-qcard-custom");
    const editIcon = el("span", "task-qcard-num task-qcard-num-edit");
    editIcon.innerHTML = iconHtml("i-pen", 12);
    const custom = el("input", "task-qcard-input");
    custom.type = "text";
    custom.placeholder = "输入你的答案，按 Enter 提交";
    custom.autocomplete = "off";
    custom.addEventListener("input", () => customRow.classList.toggle("active", custom.value.trim() !== ""));
    custom.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        const t = custom.value.trim();
        if (t) applyChoice(t); else custom.focus();
      }
    });
    customRow.append(editIcon, custom);

    const foot = el("footer", "task-qcard-foot");
    const skip = el("button", "task-qcard-skip"); skip.type = "button"; skip.textContent = "跳过";
    skip.title = "跳过这一问（空回答）";
    skip.addEventListener("click", () => applyChoice(""));
    const stop = el("button", "task-qcard-skip"); stop.type = "button";
    stop.innerHTML = iconLabel("i-stop", "停止这次运行");
    stop.addEventListener("click", () => deps.onAbort?.());
    const hint = el("span", "task-qcard-hint");
    hint.textContent = "点一项直接作答；也可以在上面写一句要求或问题";
    foot.append(skip, stop, hint);
    card.append(head, title, list, customRow, foot);
    qHost.appendChild(card);
    if (cp.skill) {
      const s = el("div", "task-qcard-skill");
      s.textContent = `（可加载技能：${cp.skill}）`;
      qHost.appendChild(s);
    }
  }

  function renderActiveCheckpoint(state, taskLive) {
    if (!state) return;
    const cp = state.checkpoint && !state.checkpoint.resolved && !state.outcome ? state.checkpoint : null;
    const nextCpId = cp ? cp.cp_id : null;
    if (nextCpId !== currentCpId || (cp && questionCpId !== nextCpId)) {
      currentCpId = nextCpId;
      if (!cp || cp.mode !== "choice") closeQuestionCard();
    }
    if (!cp) {
      closeQuestionCard();
      if (taskLive) unlockInput("任务执行中，可等待或在上方卡片/参数栏操作…");
      return;
    }
    if (cp.mode === "choice") {
      renderQuestionCard(cp);
      unlockInput("点上方选项作答，或直接输入一句回复…");
    } else if (cp.mode === "text") {
      closeQuestionCard();
      unlockInput("在此输入你的回复，按 Enter 提交…");
    } else if (cp.mode === "form") {
      closeQuestionCard();
      if (taskLive) unlockInput("点「填写参数」填表，或在输入框输入「用默认值」沿用默认值…");
      else lockInput("请在参数表单中填写");
    }
  }

  function markAborting() {
    const qHost = $("taskQuestionHost");
    qHost?.querySelectorAll("button, input").forEach((n) => { n.disabled = true; });
    const hint = qHost?.querySelector(".task-qcard-hint");
    if (hint) hint.textContent = "中止已请求：任务会在下一步停下，不用再答";
  }

  return {
    ensureHost, renderFull, sync, clear, closeQuestionCard, renderActiveCheckpoint, markAborting,
  };
}
