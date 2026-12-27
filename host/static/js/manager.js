import { $, el, iconLabel, renderMarkdown, toast } from "./util.js";
import { apiPost, readSseStream } from "./api.js";
import { LOGO_LIVE_HTML } from "./core/icons.js";

const PRESET_QUESTION = "现在到哪一步了？";

export function initManager(deps) {
  const ui = { open: false, sid: null, busy: false, poll: null, turn: null, historySig: "" };
  let relayBox = null;

  function ensureRelayBox() {
    if (relayBox && relayBox.isConnected) return relayBox;
    relayBox = $("managerRelayList");
    if (!relayBox) {
      relayBox = el("div", "manager-relay-list hidden");
      relayBox.id = "managerRelayList";
      const log = $("managerLog");
      log?.parentNode?.insertBefore(relayBox, log);
    }
    return relayBox;
  }

  function deliveryText(info) {
    if (!info) return "";
    if (typeof info === "string") return info;
    if (typeof info === "object") {
      const parts = [];
      if (info.step_label || info.step != null) parts.push(`步骤 ${info.step_label || info.step}`);
      if (info.content || info.text || info.detail) parts.push(String(info.content || info.text || info.detail).slice(0, 80));
      return parts.join(" · ") || "已注入作业提示词";
    }
    return String(info);
  }

  function renderRelayItems(relay = {}) {
    const box = ensureRelayBox();
    if (!box) return;
    const items = (Array.isArray(relay.items) ? relay.items : []).slice().sort((a, b) => {
      const na = Number(a.id), nb = Number(b.id);
      if (Number.isFinite(na) && Number.isFinite(nb)) return na - nb;
      return String(a.id ?? "").localeCompare(String(b.id ?? ""));
    }).slice(-12);
    box.classList.toggle("hidden", items.length === 0);
    box.textContent = "";
    for (const item of items) {
      const st = String(item.status || "queued");
      const row = el("div", "manager-relay-item manager-relay-" + st + (st === "cancelled" ? " manager-relay-cancelled" : ""));
      const top = el("div", "manager-relay-top");
      const tag = el("span", "manager-relay-tag");
      tag.textContent = st === "queued" ? "排队中" : st === "delivered" ? "已送达" : st === "cancelled" ? "已撤回" : st;
      top.appendChild(tag);
      if (st === "queued") {
        const cancel = el("button", "manager-relay-cancel");
        cancel.type = "button";
        cancel.textContent = "撤回";
        cancel.addEventListener("click", async () => {
          const sid = deps.getSessionId?.() || ui.sid;
          if (!sid) return;
          cancel.disabled = true;
          try {
            await apiPost(`/api/manager/${encodeURIComponent(sid)}/relay/cancel`, { relay_id: item.id });
            await refreshManagerState();
          } catch (e) {
            toast("撤回失败：" + e.message, { kind: "error" });
            cancel.disabled = false;
          }
        });
        top.appendChild(cancel);
      }
      const text = el("div", "manager-relay-text");
      text.textContent = String(item.text || "");
      row.append(top, text);
      if (st === "delivered") {
        const info = el("div", "manager-relay-delivery");
        info.textContent = deliveryText(item.delivery_info) || "已注入作业 Agent";
        row.appendChild(info);
      }
      box.appendChild(row);
    }
  }

  function renderManagerState(snap) {
    if (!snap) return;
    const chip = $("managerPhaseChip");
    if (chip) {
      chip.textContent = snap.phase_label || snap.phase || "—";
      chip.className = "manager-chip " + (snap.phase || "idle");
    }
    const relay = snap.relay || {};
    const pending = Number(relay.pending) || 0;
    const active = !!relay.active || pending > 0;
    const lamp = $("managerRelayLamp");
    lamp?.classList.toggle("on", active);
    if (lamp) lamp.title = active ? "中继通道可用：排队消息可投递给作业 Agent" : "当前可提问；中继按队列投递";
    if ($("managerRelayText")) $("managerRelayText").textContent = pending > 0 ? `排队 ${pending} 条` : (active ? "可转述" : "可提问");
    if ($("managerInput")) $("managerInput").placeholder = "问进度，或把要转述的话告诉 Manager";
    renderRelayItems(relay);
  }

  function scrollLog() {
    const log = $("managerLog");
    if (log) log.scrollTop = log.scrollHeight;
  }

  function clearManagerLog() {
    if ($("managerLog")) $("managerLog").textContent = "";
    ensureRelayBox();
    if (relayBox) relayBox.textContent = "";
    ui.turn = null;
  }

  function appendUser(text) {
    const log = $("managerLog");
    if (!log) return;
    const row = el("div", "manager-msg user");
    row.textContent = text;
    log.appendChild(row);
    scrollLog();
  }

  function appendAgent(text, cls) {
    const log = $("managerLog");
    if (!log) return;
    const row = el("div", "manager-msg agent" + (cls ? " " + cls : ""));
    const body = el("div", "md-content");
    body.innerHTML = renderMarkdown(text);
    row.appendChild(body);
    log.appendChild(row);
    scrollLog();
  }

  function beginTurn() {
    const log = $("managerLog");
    if (!log) return;
    const row = el("div", "manager-msg agent");
    const status = el("div", "manager-status");
    status.innerHTML = LOGO_LIVE_HTML + "<span>正在检索当前状态</span>";
    const body = el("div", "md-content");
    row.append(status, body);
    log.appendChild(row);
    ui.turn = { row, status, body, text: "" };
    scrollLog();
  }

  function handleManagerEvent(ev) {
    if (ev.type === "turn_start") return;
    if (ev.type === "thinking") {
      const t = ui.turn;
      if (!t) return;
      t.text += ev.content || "";
      t.status.classList.add("hidden");
      t.body.innerHTML = renderMarkdown(t.text);
      scrollLog();
    } else if (ev.type === "final_answer") {
      const t = ui.turn || (beginTurn(), ui.turn);
      if (!t) return;
      t.text = ev.content || t.text;
      t.body.innerHTML = renderMarkdown(t.text);
      t.status.classList.add("hidden");
      if (ev.action) t.row.classList.add("relay");
      if (ev.action?.result?.blocked_by_checkpoint) {
        const btn = el("button", "task-header-btn manager-goto-btn");
        btn.type = "button";
        btn.textContent = "去主进程直接选择";
        btn.addEventListener("click", () => {
          closeManager();
          const qHost = $("taskQuestionHost");
          const msg = $("msgInput");
          if (qHost && !qHost.classList.contains("hidden") && qHost.children.length) {
            qHost.scrollIntoView({ behavior: "smooth", block: "center" });
            (qHost.querySelector("button:not([disabled])") || msg)?.focus();
          } else if (msg) {
            msg.scrollIntoView({ behavior: "smooth", block: "center" });
            msg.focus();
          }
        });
        t.row.appendChild(btn);
      }
      scrollLog();
      ui.turn = null;
      if (ev.action) refreshManagerState();
    } else if (ev.type === "error") {
      const msg = String(ev.content || "Manager 这次没有回答");
      if (ui.turn) {
        ui.turn.body.textContent = msg;
        ui.turn.status.classList.add("hidden");
        ui.turn.row.classList.add("error");
      } else appendAgent(msg, "error");
      ui.turn = null;
    }
  }

  async function refreshManagerState() {
    const sid = deps.getSessionId?.();
    if (!sid) return;
    if (ui.sid !== sid) {
      ui.sid = sid;
      ui.historySig = "";
      clearManagerLog();
    }
    try {
      const r = await fetch(`/api/manager/${encodeURIComponent(sid)}/state`);
      if (!r.ok) return;
      const snap = await r.json();
      renderManagerState(snap);
      const hist = Array.isArray(snap.history)
        ? snap.history.filter((x) => x && (x.role === "user" || x.role === "assistant")) : [];
      const sig = JSON.stringify(hist);
      if (!ui.busy && sig !== ui.historySig) {
        ui.historySig = sig;
        clearManagerLog();
        for (const item of hist) {
          if (item.role === "user") appendUser(String(item.content || ""));
          else appendAgent(String(item.content || ""));
        }
      }
    } catch { /* keep previous state */ }
  }

  function startPoll() {
    if (!ui.poll) ui.poll = setInterval(refreshManagerState, 2000);
  }
  function stopPoll() {
    if (ui.poll) { clearInterval(ui.poll); ui.poll = null; }
  }

  function openManager() {
    const panel = $("managerPanel");
    if (!panel) return;
    const fab = $("managerFab");
    if (fab) {
      const r = fab.getBoundingClientRect();
      panel.style.right = Math.max(8, window.innerWidth - r.right) + "px";
      panel.style.top = (r.bottom + 8) + "px";
    }
    panel.classList.remove("hidden");
    ui.open = true;
    fab?.setAttribute("aria-expanded", "true");
    refreshManagerState();
    startPoll();
    $("managerInput")?.focus();
  }

  function closeManager() {
    $("managerPanel")?.classList.add("hidden");
    ui.open = false;
    $("managerFab")?.setAttribute("aria-expanded", "false");
    stopPoll();
  }

  async function askManager(presetText) {
    const input = $("managerInput");
    if (!input || ui.busy) return;
    const sid = deps.getSessionId?.();
    const text = String(presetText != null ? presetText : input.value).trim();
    if (!text || !sid) return;
    input.value = "";
    appendUser(text);
    beginTurn();
    ui.busy = true;
    const btn = $("managerSendBtn");
    if (btn) btn.disabled = true;
    try {
      const resp = await fetch(`/api/manager/${encodeURIComponent(sid)}/chat`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: text }),
      });
      if (!resp.ok || !resp.body) throw new Error(`HTTP ${resp.status}`);
      await readSseStream(resp.body, handleManagerEvent);
    } catch (err) {
      handleManagerEvent({ type: "error", content: `问 Manager 失败：${err.message}` });
    } finally {
      ui.busy = false;
      if (btn) btn.disabled = false;
      refreshManagerState();
    }
  }

  function bind() {
    $("managerFab")?.addEventListener("click", () => ui.open ? closeManager() : openManager());
    $("managerCloseBtn")?.addEventListener("click", closeManager);
    $("managerSendBtn")?.addEventListener("click", () => askManager());
    $("managerInput")?.addEventListener("keydown", (e) => {
      const input = e.currentTarget;
      if (e.key === "Tab" && !e.shiftKey && !input.value.trim()) {
        e.preventDefault();
        input.value = PRESET_QUESTION;
        return;
      }
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); askManager(); }
    });
  }

  return { bind, openManager, closeManager, toggleManager: () => ui.open ? closeManager() : openManager(),
    refreshManagerState, renderManagerState, askManager };
}
