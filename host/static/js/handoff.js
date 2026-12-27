import { $, el, formatTime, iconLabel, toast, openModal, closeModal } from "./util.js";
import { apiGet, apiPost } from "./api.js";

let deps = {};
let selectedSid = null;
let activeTargetSid = null;
let startAction = null;
let presets = [];
let selectedPreset = "";
let selectedCandidate = null;
let presetBoxEl = null;
let submitLabelDefault = "交接选中会话的产物文件";

function syncSubmitState() {
  const submit = $("handoffSubmitBtn");
  if (!submit) return;
  submit.disabled = !selectedCandidate || (presets.length > 0 && !selectedPreset);
}

function updatePresetBlock() {
  if (!presetBoxEl) return;
  presetBoxEl.textContent = "";
  const box = el("div", "handoff-presets");
  const srcLine = el("div", "handoff-preset-source");
  if (selectedCandidate) {
    srcLine.textContent = `继承来源：${selectedCandidate.title || selectedCandidate.task_id || "上游会话"}（会话 ${selectedCandidate.sid}）`;
  } else {
    srcLine.textContent = "请先选择上方来源会话";
  }
  box.appendChild(srcLine);
  if (!selectedCandidate) {
    selectedPreset = "";
    presetBoxEl.appendChild(box);
    syncSubmitState();
    return;
  }
  const list = el("div", "handoff-preset-list");
  for (const p of presets) {
    const pm = (selectedCandidate.preset_match || {})[p.id];
    const ok = pm ? !!pm.ok : true;
    const label = el("label", "handoff-preset-row" + (p.id === selectedPreset && ok ? " is-active" : "") + (ok ? "" : " is-disabled"));
    const radio = el("input", "");
    radio.type = "radio";
    radio.name = "handoffPreset";
    radio.value = p.id;
    radio.checked = p.id === selectedPreset && ok;
    radio.disabled = !ok;
    radio.addEventListener("change", () => {
      if (!ok) return;
      selectedPreset = p.id;
      updatePresetBlock();
    });
    const main = el("div", "handoff-preset-main");
    const title = el("div", "handoff-preset-title");
    title.textContent = p.label;
    main.appendChild(title);
    if (p.description) {
      const d = el("div", "handoff-preset-desc");
      d.textContent = p.description;
      main.appendChild(d);
    }
    if (!ok) {
      const miss = el("div", "handoff-missing");
      miss.textContent = `此来源缺：${(pm?.missing || []).join("、")}`;
      main.appendChild(miss);
    }
    label.append(radio, main);
    list.appendChild(label);
  }
  box.appendChild(list);
  presetBoxEl.appendChild(box);
  syncSubmitState();
}

function normList(v) {
  if (!v) return [];
  return Array.isArray(v) ? v : [v];
}

export function renderLineageBanner(lineage) {
  document.querySelectorAll(".lineage-banner").forEach((n) => n.remove());
  const entries = normList(lineage).filter((x) => x && typeof x === "object");
  const chat = $("chatInner");
  if (!chat || !entries.length) return;
  const box = el("div", "lineage-banner");
  const list = entries.slice(-3).map((e) => {
    const who = e.from_title || e.from_task || e.from_sid || "上游任务";
    const files = Array.isArray(e.files) ? e.files : [];
    return `分段接续自「${who}」（${e.from_task || e.from_sid || ""}，交接 ${files.length} 个文件：${files.slice(0, 5).join("、")}${files.length > 5 ? " 等" : ""}）`;
  });
  const text = el("span", "lineage-banner-text");
  text.textContent = list.join("；");
  const close = el("button", "lineage-banner-close");
  close.type = "button";
  close.title = "收起来源提示";
  close.textContent = "✕";
  close.addEventListener("click", () => box.remove());
  box.append(text, close);
  const header = $("taskHeader");
  if (header?.parentNode === chat) header.after(box);
  else chat.prepend(box);
}

function renderHandoffResultBanner(res, canStart) {
  document.querySelectorAll(".handoff-result-banner").forEach((n) => n.remove());
  const box = el("div", "handoff-result-banner");
  const copied = Array.isArray(res.copied) ? res.copied : [];
  const text = el("span");
  text.textContent = `已交接 ${copied.length} 个文件到会话 uploads（如 ${copied.slice(0, 3).join("、") || "—"}）`
    + (res.missing?.length ? `；仍缺 ${res.missing.length} 项：${res.missing.join("、")}` : "")
    + (res.restarted ? "，已自动重跑第 1 步读取上游产物"
      : (res.restart_note ? `；${res.restart_note}` : ""));
  box.appendChild(text);
  if (canStart && startAction) {
    const btn = el("button", "task-header-btn");
    btn.type = "button";
    btn.textContent = "现在启动任务";
    btn.addEventListener("click", () => {
      box.remove();
      startAction();
    });
    box.appendChild(btn);
  }
  const close = el("button", "lineage-banner-close");
  close.type = "button";
  close.textContent = "✕";
  close.addEventListener("click", () => box.remove());
  box.appendChild(close);
  const anchor = document.querySelector(".lineage-banner") || $("taskHeader");
  if (anchor) anchor.after(box);
  else $("chatInner")?.prepend(box);
}

function candidateCard(c, onPick) {
  const label = el("label", "handoff-candidate" + (c.match_ok ? " match-ok" : " match-missing"));
  const radio = el("input");
  radio.type = "radio";
  radio.name = "handoffSource";
  radio.value = c.sid;
  radio.addEventListener("change", () => {
    document.querySelectorAll('input[name="handoffSource"]').forEach((r) => {
      r.closest(".handoff-candidate")?.classList.toggle("selected", r.checked);
    });
    onPick(c);
  });
  const main = el("div", "handoff-candidate-main");
  const title = el("div", "handoff-candidate-title");
  title.textContent = `${c.title || c.task_id || "上游任务"}（${c.task_id || "未知任务"}）`;
  const meta = el("div", "handoff-candidate-meta muted");
  meta.textContent = `会话 ${c.sid}${c.updated_at ? " · 更新于 " + formatTime(c.updated_at) : ""}`;
  const status = el("div", c.match_ok ? "handoff-match handoff-match-ok" : "handoff-match handoff-match-missing");
  if (presets.length) {
    const pm = c.preset_match || {};
    const okCount = presets.filter((p) => pm[p.id]?.ok).length;
    status.textContent = okCount ? `支持 ${okCount}/${presets.length} 种继承方式` : "不满足任一继承方式的文件要求";
  } else {
    status.textContent = c.match_ok ? "满足输入要求" : `缺少 ${(c.missing_files || []).length} 项输入文件`;
  }
  main.append(title, meta, status);
  if (!presets.length && Array.isArray(c.matched_files) && c.matched_files.length) {
    const files = el("div", "handoff-files");
    files.textContent = `可交接：${c.matched_files.join("、")}`;
    main.appendChild(files);
  }
  label.append(radio, main);
  return label;
}

export async function openHandoffModal(targetSid) {
  const sid = targetSid || activeTargetSid;
  if (!sid) { toast("请先打开一个任务会话", { kind: "warn" }); return; }
  activeTargetSid = sid;
  selectedSid = null;
  selectedCandidate = null;
  presets = [];
  selectedPreset = "";
  presetBoxEl = null;
  submitLabelDefault = "交接选中会话的产物文件";
  const body = $("handoffBody");
  const submit = $("handoffSubmitBtn");
  submit.disabled = true;
  submit.textContent = submitLabelDefault;
  body.innerHTML = '<div class="muted">正在匹配可交接的上游会话…</div>';
  openModal("handoffModal");
  try {
    const data = await apiGet(`/api/task/${encodeURIComponent(sid)}/handoff/candidates`);
    presets = Array.isArray(data.presets) ? data.presets : [];
    selectedPreset = data.default_preset || (presets[0]?.id || "");
    body.textContent = "";
    const candidates = Array.isArray(data.candidates) ? data.candidates : [];

    const step1Title = el("div", "handoff-step-title");
    step1Title.textContent = presets.length ? "1. 从哪个会话继承" : "选择来源会话";
    body.appendChild(step1Title);
    if (!candidates.length) {
      const empty = el("div", "muted handoff-empty");
      empty.textContent = "暂未找到有产物的上游任务会话。可先运行上游任务段，或手动上传输入文件。";
      body.appendChild(empty);
    } else {
      const list = el("div", "handoff-candidates");
      const pick = (c) => {
        selectedCandidate = c;
        selectedSid = c.sid;
        updatePresetBlock();
        syncSubmitState();
      };
      for (const c of candidates) list.appendChild(candidateCard(c, pick));
      body.appendChild(list);
      // 默认选中第一个（已按可用性排序最佳者），同时在第 2 步标明具体来源，杜绝不知道选了谁
      const firstRadio = list.querySelector('input[name="handoffSource"]');
      if (firstRadio) {
        firstRadio.checked = true;
        firstRadio.closest(".handoff-candidate")?.classList.add("selected");
        selectedCandidate = candidates[0];
        selectedSid = candidates[0].sid;
      }
    }
    if (presets.length) {
      const step2Title = el("div", "handoff-step-title");
      step2Title.textContent = "2. 继承到什么程度（只继承此档位需要的文件，并从该阶段接着跑）";
      body.appendChild(step2Title);
      presetBoxEl = el("div", "handoff-preset-box");
      body.appendChild(presetBoxEl);
      submitLabelDefault = "交接并按所选程度接续";
      submit.textContent = submitLabelDefault;
      updatePresetBlock();
    }
    syncSubmitState();
  } catch (e) {
    body.textContent = `加载候选会话失败：${e.message}`;
  }
}

async function submitHandoff() {
  const sid = activeTargetSid || deps.getSessionId?.();
  if (!sid || !selectedSid) return;
  const btn = $("handoffSubmitBtn");
  btn.disabled = true;
  btn.textContent = "正在交接…";
  try {
    const res = await apiPost(`/api/task/${encodeURIComponent(sid)}/handoff`, {
      source_sid: selectedSid, preset: selectedPreset || null,
    });
    closeModal("handoffModal");
    const copied = Array.isArray(res.copied) ? res.copied : [];
    toast(res.restarted
      ? `已按「${res.preset_label || selectedPreset || "所选程度"}」交接 ${copied.length} 个文件并接续执行`
      : `已交接 ${copied.length} 个文件到 uploads`, { kind: res.missing?.length ? "warn" : "ok" });
    await deps.onHandoffDone?.(res);
    const st = deps.getTaskState?.() || {};
    const canStart = !res.restarted && !!(deps.canStartCurrent?.()
      || (!st.outcome && st.status !== "running" && st.status !== "waiting"));
    renderHandoffResultBanner(res, canStart);
  } catch (e) {
    toast("交接失败：" + e.message, { kind: "error" });
    btn.disabled = false;
  } finally {
    btn.textContent = submitLabelDefault;
  }
}

export function initHandoff(injectedDeps = {}) {
  deps = injectedDeps || {};
  return {
    open: (sid) => openHandoffModal(sid || deps.getSessionId?.()),
    renderLineageBanner,
    setStartAction(fn) { startAction = fn; },
    bind() {
      $("handoffCloseBtn")?.addEventListener("click", () => closeModal("handoffModal"));
      $("handoffModal")?.addEventListener("click", (e) => { if (e.target.id === "handoffModal") closeModal("handoffModal"); });
      $("handoffSubmitBtn")?.addEventListener("click", submitHandoff);
    },
  };
}
