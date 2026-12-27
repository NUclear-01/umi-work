import { $, el, fmtNum, iconHtml, iconLabel, toast, writeClipboard, setSpeedDisplay } from "./util.js";
import { groupRailItems } from "./core/workflow.js";
import { speedFromUsage } from "./core/trace.js";

const CONSOLE_EMPTY_HINT = "（这一轮没有外部程序输出。\n跑硬编码程序时，这里会逐行实时刷新。）";

function railSizeText(bytes) {
  return Number(bytes) > 0 ? `${(Number(bytes) / 1024).toFixed(1)} KB` : "";
}

function railFileName(name, maxLen = 22) {
  const s = String(name || "");
  if (s.length <= maxLen) return s;
  const m = /\.[A-Za-z0-9]{1,5}$/.exec(s);
  const ext = m ? m[0] : "";
  const tail = Math.min(ext.length + 6, maxLen - 8);
  const head = Math.max(6, maxLen - 1 - tail);
  return s.slice(0, head) + "…" + s.slice(s.length - tail);
}

function railSectionClass(g, outcome, aborting) {
  let terminal = "";
  if (g.state === "current") {
    if (outcome === "stopped") terminal = " aborted";
    else if (outcome === "failed") terminal = " failed";
    else if (outcome === "not_delivered") terminal = " failed not-delivered";
    else if (aborting) terminal = " aborting";
  }
  return `rail-step ${g.state}${g.open ? " open" : " closed"}${terminal}`;
}

function railMarkText(g, outcome, aborting) {
  if (g.state === "done") return "✓";
  if (g.state === "current") {
    if (outcome === "stopped" || outcome === "not_delivered") return "■";
    if (outcome === "failed") return "✕";
    return aborting ? "■" : "▸";
  }
  return "·";
}

function consoleCmdText(meta = {}) {
  const parts = (meta.cmdline || []).map(String).filter(Boolean);
  const cmd = parts.map((p) => (p.includes(" ") ? `"${p}"` : p)).join(" ");
  const shortCmd = cmd.length > 80 ? cmd.slice(0, 77) + "…" : cmd;
  const label = String(meta.label || "").trim();
  return (label && shortCmd) ? `${label} · ${shortCmd}` : (label || shortCmd || "—");
}

function consoleStateLabel(meta = {}) {
  const st = String(meta.state || "");
  const secs = Number(meta.elapsed);
  const time = Number.isFinite(secs) && secs > 0 ? ` · ${secs.toFixed(1)}s` : "";
  if (st === "running") return "运行中…";
  if (st === "timed_out") return "超时被终止" + time;
  if (st === "stopped") return "已中止" + time;
  if (st === "exit") {
    const code = Number(meta.exit_code);
    return (Number.isFinite(code) && code !== 0 ? `退出码 ${code}（失败）` : "已结束 · 退出码 0") + time;
  }
  return meta.total ? "有输出" : "暂无输出";
}

export function initWorkflow(deps) {
  let consoleOpen = false;
  let contextStats = null;
  let lastUsage = {};
  let prevUsage = null;
  let prevUsageAt = 0;
  const cardNodes = new Map();

  function setStatus(text) {
    const node = $("taskStatus");
    if (node) node.textContent = text;
    const t = String(text || "");
    const kind = /等你应答|待你/.test(t) ? "wait"
      : /中止|失败|中断/.test(t) ? "bad" : /完成/.test(t) ? "ok" : t ? "run" : "idle";
    const glyph = { wait: "●", run: "▸", ok: "✓", bad: "✕", idle: "·" }[kind];
    const mirror = $("railState");
    if (mirror) { mirror.textContent = t ? `${glyph} ${t}` : "—"; mirror.title = t; }
    const dot = $("railDot");
    if (dot) dot.className = "rail-dot " + kind;
  }

  function statusTextFor(state, taskLive) {
    const st = String(state.status || "");
    if (!state.outcome && (taskLive || st === "running")) {
      if (state.checkpoint && !state.checkpoint.resolved && state.status === "waiting") return "等你应答中…（可先离开，任务会挂在这里）";
      if (state.plan.aborting) return `中止已请求，将在${state.plan.effectiveAt || "下一步"}生效…`;
      const idx = state.plan.index;
      if (idx >= 0 && state.plan.steps[idx]) return `执行中…（第 ${idx + 1}/${state.plan.steps.length} 步：${state.plan.steps[idx]}）`;
      return "执行中…";
    }
    if (state.outcome === "done") return "已完成";
    if (state.outcome === "not_delivered") return "未交付收束";
    if (state.outcome === "stopped") return "已停止";
    if (state.outcome === "failed") return "已失败";
    return st === "waiting" ? "等你应答中…" : (taskLive ? "执行中…" : "任务已结束（服务已重启）");
  }

  function showTaskRail(on, title) {
    $("taskRail")?.classList.toggle("hidden", !on);
    document.querySelector(".main")?.classList.toggle("has-rail", !!on);
    if (title != null && $("railTitle")) $("railTitle").textContent = title;
  }

  function findRailInput(cp) {
    const state = deps.getTaskState();
    const items = (state && state.railItems) || [];
    for (let i = items.length - 1; i >= 0; i--) {
      const it = items[i];
      if (it.kind !== "input") continue;
      if (cp === null || cp === undefined || cp === "" || String(it.cp) === String(cp)) return it;
    }
    return null;
  }

  function artifactLine(item) {
    const line = el("div", "task-progress-line task-artifact-line");
    line.dataset.file = String(item.filename || "");
    const txt = el("span", "task-artifact-line-text");
    txt.innerHTML = iconLabel("i-check-circle", item.label || "已生成产物");
    txt.title = String(item.label || item.filename || "");
    const a = el("a", "download-btn task-artifact-line-btn");
    a.href = item.url;
    a.setAttribute("download", item.filename || "");
    a.target = "_blank";
    a.rel = "noopener";
    const size = item.size || railSizeText(item.size_bytes);
    a.title = String(item.filename || "");
    a.innerHTML = iconLabel("i-download", `下载 ${railFileName(item.filename)}${size ? ` (${size})` : ""}`);
    line.append(txt, a);
    return line;
  }

  function inputLine(item) {
    const line = el("div", "task-progress-line task-input-line");
    if (item.resolved || !item.dead) {
      const btn = el("button", "task-input-open-btn rail-input-btn" + (item.resolved ? " task-input-review-btn" : ""));
      btn.type = "button";
      btn.innerHTML = iconLabel("i-clipboard", item.resolved ? "输入数据（只读）" : "填写参数");
      btn.dataset.cp = String(item.cp == null ? "" : item.cp);
      line.appendChild(btn);
      if (!item.resolved) {
        const dft = el("button", "task-choice-btn rail-input-default");
        dft.type = "button";
        dft.dataset.cp = String(item.cp == null ? "" : item.cp);
        dft.innerHTML = iconLabel("i-check", "全部用默认值");
        line.appendChild(dft);
      }
    } else {
      const note = el("span", "rail-input-dead");
      note.textContent = "这个检查点当时没应答（任务已结束）";
      line.appendChild(note);
    }
    return line;
  }

  function renderRail(state, terminal = false) {
    if (!state) return;
    const host = $("taskLog");
    if (!host) return;
    const kept = {};
    for (const sec of Array.from(host.children)) {
      const key = sec.dataset?.step;
      const body = sec.querySelector?.(".rail-step-body");
      if (key !== undefined && body) kept[key] = { top: body.scrollTop || 0, height: body.scrollHeight || 0 };
    }
    const items = state.railItems.map((it) => it.kind === "input" ? Object.assign({}, it, { dead: !!terminal && !it.resolved }) : it);
    const groups = groupRailItems(items, state.plan.steps, {
      current: state.plan.index, toggled: state.railToggled,
      outcome: state.outcome, aborting: state.plan.aborting, meta: state.plan.meta,
    });
    host.textContent = "";
    const outcome = state.outcome;
    const aborting = state.plan.aborting;
    for (const g of groups) {
      if (g.step === -1 && !g.items.length) continue;
      const sec = el("section", railSectionClass(g, outcome, aborting));
      sec.dataset.step = String(g.step);
      const head = el(g.expandable ? "button" : "div", g.expandable ? "rail-step-head" : "rail-step-head static");
      head.dataset.step = String(g.step);
      head.title = g.expandable ? (g.artifacts ? `本步骤 ${g.artifacts} 个产物：点击展开 / 收起` : "点击展开 / 收起这一节") : g.label;
      if (g.expandable) {
        head.type = "button";
        head.setAttribute("aria-expanded", g.open ? "true" : "false");
      }
      const mark = el("b", "rail-step-mark"); mark.textContent = railMarkText(g, outcome, aborting);
      const name = el("span", "rail-step-name"); name.textContent = g.label;
      const badge = el("i", "rail-step-badge"); badge.textContent = g.artifacts ? `${g.artifacts} 产物` : "";
      const num = el("i", "rail-step-no"); num.textContent = g.step >= 0 ? String(g.step + 1) : "";
      head.append(mark, name, badge, num);
      const body = el("div", "rail-step-body");
      for (const item of g.items) body.appendChild(item.kind === "artifact" ? artifactLine(item) : inputLine(item));
      sec.append(head, body);
      host.appendChild(sec);
      if (g.open) {
        const prev = kept[String(g.step)];
        body.scrollTop = (!prev || prev.top >= prev.height - 40) ? body.scrollHeight : prev.top;
      }
    }
    if (aborting && !outcome) {
      const note = el("div", "rail-abort");
      note.textContent = "中止已请求，将在" + (state.plan.effectiveAt || "下一步") + "生效";
      host.appendChild(note);
    }
  }

  function cardsHost() {
    let host = $("railCards");
    if (host && host.isConnected) return host;
    host = el("div", "rail-cards");
    host.id = "railCards";
    const anchor = $("railUsage");
    if (anchor?.parentNode) anchor.parentNode.insertBefore(host, anchor);
    else $("taskRail")?.appendChild(host);
    return host;
  }

  function renderCards(state) {
    const host = cardsHost();
    const seen = new Set();
    for (const cardData of (state?.cards || [])) {
      const id = String(cardData.id || "params");
      seen.add(id);
      let card = cardNodes.get(id);
      if (!card || !card.isConnected) {
        card = el("div", "param-card");
        card.dataset.cardId = id;
        card.innerHTML = '<div class="param-card-title"></div><div class="param-card-grid"></div><div class="param-card-note"></div>';
        cardNodes.set(id, card);
        host.appendChild(card);
      }
      if (card.parentNode === host) host.appendChild(card);
      card.querySelector(".param-card-title").textContent = cardData.title || "当前参数";
      const grid = card.querySelector(".param-card-grid");
      grid.textContent = "";
      for (const f of (cardData.fields || [])) {
        const st = ["warn", "changed", "asked"].includes(f.state) ? f.state : "";
        const item = el("div", "param-item" + (st ? " " + st : ""));
        const label = el("span", "param-label"); label.textContent = f.label || f.key || "";
        const value = el("b", "param-value"); value.textContent = f.value === "" || f.value == null ? "—" : String(f.value);
        item.append(label, value);
        if (f.hint) { const hint = el("i", "param-hint"); hint.textContent = f.hint; item.appendChild(hint); }
        if (st === "warn") item.title = "这个值被纠正过，过程流里有对应说明";
        else if (st === "changed") item.title = "这一轮刚变化";
        else if (st === "asked") item.title = "正在等你回答这一项";
        grid.appendChild(item);
      }
      const note = card.querySelector(".param-card-note");
      note.textContent = cardData.note || "";
      note.style.display = cardData.note ? "" : "none";
    }
    for (const [id, node] of cardNodes) {
      if (!seen.has(id)) { node.remove(); cardNodes.delete(id); }
    }
  }

  function renderRailUsage(usage) {
    const elUsage = $("railUsage");
    if (!elUsage) return;
    elUsage.removeAttribute("title");
    const p = Number(usage.prompt) || 0;
    const c = Number(usage.completion) || 0;
    const n = Number(usage.calls) || 0;
    elUsage.textContent = "";
    if (!n && !p && !c) {
      elUsage.className = "rail-usage empty";
      elUsage.innerHTML = iconLabel("i-calc", "还没调用模型");
      return;
    }
    elUsage.className = "rail-usage";
    for (const [txt, tag] of [[`输入 ${fmtNum(p)}`, "span"], [`输出 ${fmtNum(c)}`, "span"],
      [`合计 ${fmtNum(p + c)} tokens`, "b"]]) {
      elUsage.appendChild(el(tag, "")).textContent = txt;
    }
  }

  function paintUsage(state, sampleSpeed = false) {
    const usage = (state && state.usage) || {};
    lastUsage = usage;
    renderRailUsage(usage);
    const lp = Number(usage.last_prompt) || 0;
    const lc = Number(usage.last_completion) || 0;
    if (lp > 0 || lc > 0) {
      if ($("statPrompt")) $("statPrompt").textContent = fmtNum(lp);
      if ($("statCompletion")) $("statCompletion").textContent = fmtNum(lc);
      if ($("statCtx")) {
        $("statCtx").textContent = fmtNum(lp + lc);
        $("statCtx").classList.add("live");
      }
    }
    if (sampleSpeed) {
      const c = Number(usage.completion) || 0;
      const now = Date.now();
      const sp = speedFromUsage(prevUsage, prevUsageAt, usage, now);
      if (sp) setSpeedDisplay(sp.tps, { ...sp, estimated: false });
      prevUsage = { completion: c };
      prevUsageAt = now;
    }
  }

  function setContextStats(cs) {
    contextStats = cs || null;
    $("railUsage")?.removeAttribute("title");
    $("statCtx")?.removeAttribute("title");
    renderRailUsage(lastUsage);
  }

  function renderConsole(state) {
    const cs = state?.consoleState || { lines: [], meta: {}, total: 0, dropped: 0, follow: true };
    const meta = cs.meta || {};
    $("consoleCmd").textContent = consoleCmdText(meta);
    const stNode = $("consoleState");
    stNode.textContent = consoleStateLabel(meta);
    const st = String(meta.state || "");
    stNode.className = "console-state" + (st === "running" ? " live" : st === "timed_out" || st === "stopped" ? " bad"
      : st === "exit" ? (Number(meta.exit_code) === 0 ? " ok" : " bad") : "");
    const body = $("consoleBody");
    body.textContent = cs.lines.length ? cs.lines.join("\n") : CONSOLE_EMPTY_HINT;
    if (cs.follow) body.scrollTop = body.scrollHeight;
    const bits = [`${cs.total} 行`];
    if (cs.dropped) bits.push(`更早的 ${cs.dropped} 行已丢弃`);
    if (meta.cwd) bits.push(String(meta.cwd));
    $("consoleFoot").textContent = bits.join(" · ");
    $("consoleFollowBtn").setAttribute("aria-pressed", cs.follow ? "true" : "false");
    $("consoleFollowBtn").classList.toggle("on", !!cs.follow);
  }

  function refreshConsoleEntry(state, taskMode = true) {
    const cs = state?.consoleState;
    const running = String(cs?.meta?.state || "") === "running";
    const total = cs?.total || 0;
    for (const id of ["taskConsoleBtn", "consoleFab"]) {
      const btn = $(id);
      if (!btn) continue;
      btn.classList.toggle("hidden", !taskMode);
      btn.classList.toggle("live", running);
      btn.innerHTML = iconLabel("i-monitor", `命令行（${total} 行）`);
    }
    if (!taskMode && consoleOpen) consoleShow(false);
  }

  function consoleShow(open, state = deps.getTaskState()) {
    consoleOpen = !!open;
    $("taskConsole")?.classList.toggle("hidden", !consoleOpen);
    document.querySelector(".main")?.classList.toggle("console-on", consoleOpen);
    $("taskConsoleBtn")?.classList.toggle("active", consoleOpen);
    if (consoleOpen) {
      renderConsole(state);
      const body = $("consoleBody");
      if (body && state?.consoleState?.follow) body.scrollTop = body.scrollHeight;
    }
  }

  function renderHeader(state, opts = {}) {
    const inner = $("chatInner");
    inner.innerHTML = "";
    const header = el("div", "task-header" + (opts.terminal ? " readonly" : ""));
    header.id = "taskHeader";
    const taskName = state.taskName || opts.taskName || "任务";
    header.innerHTML = `
      <div class="task-header-icon" aria-hidden="true">${iconHtml("i-clipboard", 18)}</div>
      <div class="task-header-text">
        <div class="task-header-name"></div>
        <div class="task-header-status" id="taskStatus" aria-live="polite"></div>
      </div>
      <button class="task-header-btn handoff-btn" id="taskHandoffBtn" type="button" title="从上游任务会话交接产物文件">${iconLabel("i-link", "分段接续")}</button>
      <button class="task-header-btn console-open-btn" id="taskConsoleBtn" type="button">${iconLabel("i-monitor", "命令行（0 行）")}</button>
      <div class="task-header-actions" id="taskHeaderActions">
        <button class="task-header-btn" id="taskSuspendBtn" type="button">${iconLabel("i-pause", "返回对话")}</button>
        <button class="task-header-btn danger" id="taskAbortBtn" type="button">${iconLabel("i-stop", "中止任务")}</button>
      </div>`;
    header.querySelector(".task-header-name").textContent = taskName;
    inner.appendChild(header);
    const cards = el("div", "task-cards");
    cards.id = "taskCards";
    inner.appendChild(cards);
    $("taskHandoffBtn").addEventListener("click", () => deps.onHandoff?.());
    $("taskSuspendBtn").addEventListener("click", () => deps.onReturnChat?.());
    $("taskAbortBtn").addEventListener("click", () => deps.onAbort?.());
    $("taskConsoleBtn").addEventListener("click", () => consoleShow(!consoleOpen));
    updateHeaderActions(state);
    refreshConsoleEntry(state, true);
    setStatus(statusTextFor(state, opts.taskLive));
  }

  function updateHeaderActions(state) {
    const alive = !state.outcome && (deps.isTaskLive() || state.status === "running" || state.status === "waiting");
    const abortBtn = $("taskAbortBtn");
    if (abortBtn) {
      abortBtn.style.display = alive ? "" : "none";
      abortBtn.disabled = !!state.plan.aborting;
      if (state.plan.aborting) abortBtn.textContent = "中止中…";
      else abortBtn.innerHTML = iconLabel("i-stop", "中止任务");
    }
  }

  function renderAll(state, opts = {}) {
    prevUsage = state.usage ? { completion: Number(state.usage.completion) || 0 } : null;
    prevUsageAt = Date.now();
    renderHeader(state, opts);
    showTaskRail(true, state.taskName || opts.taskName || "任务");
    renderCards(state);
    renderRail(state, opts.terminal);
    paintUsage(state, false);
    renderConsole(state);
    refreshConsoleEntry(state, true);
    setContextStats(opts.contextStats || contextStats);
  }

  function bind() {
    $("consoleCloseBtn")?.addEventListener("click", () => consoleShow(false));
    $("consoleFab")?.addEventListener("click", () => consoleShow(!consoleOpen));
    $("consoleFollowBtn")?.addEventListener("click", () => {
      const st = deps.getTaskState();
      if (!st) return;
      st.consoleState.follow = !st.consoleState.follow;
      renderConsole(st);
    });
    $("consoleCopyBtn")?.addEventListener("click", async () => {
      const cs = deps.getTaskState()?.consoleState;
      const text = (cs?.lines || []).join("\n");
      if (!text) { toast("还没有输出可复制"); return; }
      await writeClipboard(text);
      toast(`已复制 ${cs.lines.length} 行`);
    });
    $("consoleSaveBtn")?.addEventListener("click", () => {
      const cs = deps.getTaskState()?.consoleState;
      const text = (cs?.lines || []).join("\n");
      if (!text) { toast("还没有输出可下载"); return; }
      const label = String(cs.meta?.label || "console").replace(/[\\/:*?"<>|\s]+/g, "_").slice(0, 40) || "console";
      const a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
      a.download = `${label}.log`;
      document.body.appendChild(a);
      a.click();
      setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 0);
    });
    $("consoleBody")?.addEventListener("scroll", (e) => {
      const b = e.currentTarget;
      const st = deps.getTaskState();
      if (!st) return;
      const atBottom = b.scrollHeight - b.scrollTop - b.clientHeight < 24;
      if (atBottom !== st.consoleState.follow) { st.consoleState.follow = atBottom; renderConsole(st); }
    });
    $("railToggleBtn")?.addEventListener("click", (e) => {
      e.stopPropagation();
      const rail = $("taskRail");
      const c = rail.classList.toggle("collapsed");
      e.currentTarget.innerHTML = iconHtml(c ? "i-chev-left" : "i-chev-right", 16);
    });
    document.addEventListener("click", (e) => {
      if (!e.target?.closest) return;
      const sec = e.target.closest(".rail-step");
      if (!sec) return;
      const state = deps.getTaskState();
      if (!state) return;
      const inputBtn = e.target.closest(".rail-input-btn");
      if (inputBtn) {
        e.stopPropagation();
        const item = findRailInput(inputBtn.dataset.cp);
        if (item) deps.onOpenInput?.(item);
        return;
      }
      const dftBtn = e.target.closest(".rail-input-default");
      if (dftBtn) {
        e.stopPropagation();
        const item = findRailInput(dftBtn.dataset.cp);
        dftBtn.disabled = true;
        Promise.resolve(deps.onUseDefaults?.(item)).finally(() => { dftBtn.disabled = false; });
        return;
      }
      const head = e.target.closest(".rail-step-head");
      if (!head || head.classList.contains("static")) return;
      const key = head.dataset.step;
      state.railToggled[key] = head.getAttribute("aria-expanded") !== "true";
      renderRail(state, deps.isTaskTerminal());
    });
  }

  return {
    bind, setStatus, statusTextFor, showTaskRail, renderRail, renderCards, paintUsage,
    setContextStats, renderConsole, refreshConsoleEntry, consoleShow, renderHeader,
    updateHeaderActions, renderAll, isConsoleOpen: () => consoleOpen,
    refreshStatus(state, taskLive) { setStatus(statusTextFor(state, taskLive)); updateHeaderActions(state); },
  };
}
