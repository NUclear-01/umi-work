import { $, el, escapeHtml, iconHtml, toast, openModal, closeModal } from "./util.js";
import { apiGet, apiPut, apiPost } from "./api.js";

const ROLES = ["llm1", "llm2", "llm3"];
const ADMIN_TABS = new Set(["llm", "multiLlm", "memory", "interpreters"]);

function val(id) { return $(id)?.value || ""; }
function setVal(id, v) { const n = $(id); if (n) n.value = v == null ? "" : String(v); }
function setChecked(id, v) { const n = $(id); if (n) n.checked = !!v; }
function checked(id) { return !!$(id)?.checked; }

function statusAt(id, msg, cls) {
  const node = $(id);
  if (!node) return;
  node.textContent = msg || "";
  node.className = "llm-status" + (cls ? " " + cls : "");
}

function keyInputs(keyId, toggleId, clearId, onMark) {
  $(toggleId)?.addEventListener("click", () => {
    const input = $(keyId);
    if (!input) return;
    const hidden = input.classList.toggle("masked-key");
    $(toggleId).innerHTML = iconHtml(hidden ? "i-eye" : "i-eye-off", 14);
  });
  $(clearId)?.addEventListener("click", () => {
    if ($(keyId)) $(keyId).value = "";
    onMark?.();
  });
}

async function loadModelList(pickId, baseUrl, apiKey, onStatus, btn, role) {
  const pick = $(pickId);
  if (pick) pick.innerHTML = '<option value="">选模型</option>';
  const oldLabel = btn?.textContent;
  if (btn) { btn.disabled = true; btn.textContent = "获取中…"; }
  onStatus?.("加载模型中…");
  try {
    const body = { base_url: baseUrl || "", api_key: apiKey || "" };
    if (role) body.role = role;
    const data = await apiPost("/api/settings/models", body);
    if (data.ok && Array.isArray(data.models) && data.models.length && pick) {
      for (const m of data.models) {
        const opt = document.createElement("option");
        opt.value = String(m); opt.textContent = String(m);
        pick.appendChild(opt);
      }
      onStatus?.(`已加载 ${data.count || data.models.length} 个模型（也可手输）`, "ok");
    } else onStatus?.(data.error || "服务返回了空模型清单（仍可手输）", "err");
  } catch (e) {
    onStatus?.(`加载失败：${e.message}（仍可手输）`, "err");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = oldLabel || "获取可用模型"; }
  }
}

function wireModelPick(pickId, inputId, onChange) {
  $(pickId)?.addEventListener("change", (e) => {
    if (!e.target.value) return;
    setVal(inputId, e.target.value);
    e.target.value = "";
    onChange?.();
  });
}

export function initSettings(deps = {}) {
  const adminAllowed = () => (typeof deps.isAdmin === "function" ? deps.isAdmin() : true);
  let llmCfg = {}, llmSources = {}, llmDefaults = {}, llmBaseline = null, llmKeyClear = false;
  let embBaseline = null, embKeyClear = false;
  let multiCfg = {}, multiBaseline = null;
  const multiKeyClear = { llm1: false, llm2: false, llm3: false };

  const llmValues = () => ({
    base_url: val("llmBaseInput"), model: val("llmModelInput"), api_key: val("llmKeyInput"),
    temperature: parseFloat(val("llmTempInput")), max_tokens: parseInt(val("llmMaxTokInput"), 10),
    timeout: parseFloat(val("llmTimeoutInput")), stream_usage: checked("llmUsageCheck"), thinking: checked("llmThinkingCheck"),
  });
  const llmSnap = () => Object.assign(llmValues(), { _k: llmKeyClear });
  const llmDirty = () => !!llmBaseline && JSON.stringify(llmSnap()) !== JSON.stringify(llmBaseline);
  const llmMark = () => $("llmSaveBtn")?.classList.toggle("dirty", llmDirty());

  function renderLlmEffective() {
    const node = $("llmEffective");
    if (!node) return;
    const badge = (s) => s ? `<span class="eff-src ${s === "环境变量" ? "src-env" : s === "内置默认" ? "src-default" : "src-file"}">${escapeHtml(s)}</span>` : "";
    const c = llmCfg;
    const rows = [
      ["Base URL", c.base_url, llmSources.base_url?.source], ["Model", c.model, llmSources.model?.source],
      ["温度", c.temperature, llmSources.temperature?.source], ["Max tokens", c.max_tokens, llmSources.max_tokens?.source],
      ["超时", c.timeout != null ? c.timeout + "s" : "", llmSources.timeout?.source],
      ["流式 usage", c.stream_usage ? "开" : "关", llmSources.stream_usage?.source],
      ["模型思考", c.thinking === false ? "关" : "开", llmSources.thinking?.source],
      ["API Key", c.api_key_masked || "（不校验）", llmSources.api_key?.source],
    ];
    node.innerHTML = '<table class="eff-table">' + rows.map(([k, v, s]) =>
      `<tr><th>${k}</th><td>${escapeHtml(String(v ?? ""))}</td><td>${badge(s || "")}</td></tr>`).join("") + "</table>";
  }

  async function loadLlmSettings() {
    if (!adminAllowed()) return;
    try {
      const data = await apiGet("/api/settings");
      const c = data.llm || {};
      llmCfg = c; llmSources = data.sources || {}; llmDefaults = data.defaults || {};
      setVal("llmBaseInput", c.base_url); setVal("llmModelInput", c.model); setVal("llmKeyInput", "");
      setVal("llmTempInput", c.temperature); setVal("llmMaxTokInput", c.max_tokens); setVal("llmTimeoutInput", c.timeout);
      setChecked("llmUsageCheck", c.stream_usage !== false); setChecked("llmThinkingCheck", c.thinking !== false);
      llmKeyClear = false; llmBaseline = llmSnap(); llmMark(); renderLlmEffective();
    } catch { /* ignore */ }
  }

  async function saveLlmSettings() {
    const v = llmValues();
    if (v.base_url && !/^https?:\/\//.test(v.base_url)) { statusAt("llmStatus", "Base URL 需以 http:// 或 https:// 开头", "err"); return; }
    const base = llmBaseline || {};
    const body = { stream_usage: v.stream_usage, thinking: v.thinking };
    if (v.base_url !== base.base_url) body.base_url = v.base_url;
    if (v.model !== base.model) body.model = v.model;
    if (v.api_key) body.api_key = v.api_key; else if (llmKeyClear) body.api_key = "";
    if (!isNaN(v.temperature) && v.temperature !== base.temperature) body.temperature = v.temperature;
    if (!isNaN(v.max_tokens) && v.max_tokens !== base.max_tokens) body.max_tokens = v.max_tokens;
    if (!isNaN(v.timeout) && v.timeout !== base.timeout) body.timeout = v.timeout;
    $("llmSaveBtn").disabled = true;
    statusAt("llmStatus", "保存中…");
    try {
      await apiPut("/api/settings", body);
      statusAt("llmStatus", "已保存，下一轮对话即生效", "ok");
      setVal("llmKeyInput", ""); llmKeyClear = false; llmBaseline = llmSnap(); llmMark();
      await loadLlmSettings();
    } catch (e) { statusAt("llmStatus", `保存失败：${e.message}`, "err"); }
    finally { $("llmSaveBtn").disabled = false; }
  }

  async function testLlm() {
    const v = llmValues();
    $("llmTestBtn").disabled = true;
    statusAt("llmStatus", "测试连接中…");
    try {
      const data = await apiPost("/api/settings/test", { base_url: v.base_url, model: v.model, api_key: v.api_key, timeout: 15 });
      statusAt("llmStatus", data.ok ? `连通成功：${data.model}（${data.latency_ms} ms）` : String(data.error || "连接失败"), data.ok ? "ok" : "err");
    } catch (e) { statusAt("llmStatus", `测试失败：${e.message}`, "err"); }
    finally { $("llmTestBtn").disabled = false; }
  }

  const roleInputs = (role) => ({ base: $(`${role}BaseInput`), model: $(`${role}ModelInput`), key: $(`${role}KeyInput`) });
  const roleValues = (role) => {
    const { base, model, key } = roleInputs(role);
    return { base_url: base?.value || "", model: model?.value || "", api_key: key?.value || "" };
  };
  const multiSnap = () => {
    const o = {};
    for (const r of ROLES) o[r] = Object.assign(roleValues(r), { _k: multiKeyClear[r] });
    return o;
  };
  const multiDirty = () => !!multiBaseline && JSON.stringify(multiSnap()) !== JSON.stringify(multiBaseline);
  const multiMark = () => $("multiLlmSaveBtn")?.classList.toggle("dirty", multiDirty());

  function renderMultiEffective() {
    const node = $("multiLlmEffective");
    if (!node) return;
    let html = '<table class="eff-table">';
    for (const r of ROLES) {
      const c = multiCfg[r] || {};
      const conf = c.configured || {};
      const badge = (ok) => `<span class="eff-src ${ok ? "src-file" : "src-default"}">${ok ? "显式配置" : "回退主配置"}</span>`;
      html += `<tr class="eff-role-row"><th colspan="3">${r.toUpperCase()}</th></tr>`;
      html += `<tr><th>Base URL</th><td>${escapeHtml(c.base_url || "")}</td><td>${badge(conf.base_url)}</td></tr>`;
      html += `<tr><th>Model</th><td>${escapeHtml(c.model || "")}</td><td>${badge(conf.model)}</td></tr>`;
      html += `<tr><th>API Key</th><td>${escapeHtml(c.api_key_masked || "")}</td><td>${badge(conf.api_key)}</td></tr>`;
    }
    node.innerHTML = html + "</table>";
  }

  async function loadMultiLlmSettings() {
    if (!adminAllowed()) return;
    try {
      const data = await apiGet("/api/multi-llm");
      multiCfg = data.multi_llm || {};
      for (const r of ROLES) {
        const c = multiCfg[r] || {};
        const { base, model, key } = roleInputs(r);
        if (base) base.value = c.base_url || "";
        if (model) model.value = c.model || "";
        if (key) key.value = "";
        multiKeyClear[r] = false;
      }
      multiBaseline = multiSnap(); multiMark(); renderMultiEffective();
    } catch { /* ignore */ }
  }

  async function saveMultiLlm() {
    for (const r of ROLES) {
      const b = roleValues(r).base_url;
      if (b && !/^https?:\/\//.test(b)) { statusAt(`${r}Status`, "Base URL 需以 http:// 或 https:// 开头", "err"); return; }
    }
    const base = multiBaseline || {};
    const body = {};
    for (const r of ROLES) {
      const v = roleValues(r), b = base[r] || {}, diff = {};
      if (v.base_url !== b.base_url) diff.base_url = v.base_url;
      if (v.model !== b.model) diff.model = v.model;
      if (v.api_key) diff.api_key = v.api_key; else if (multiKeyClear[r]) diff.api_key = "";
      if (Object.keys(diff).length) body[r] = diff;
    }
    $("multiLlmSaveBtn").disabled = true;
    statusAt("multiLlmStatus", "保存中…");
    try {
      await apiPut("/api/multi-llm", body);
      statusAt("multiLlmStatus", "已保存，多 LLM 任务下一轮即生效", "ok");
      multiBaseline = multiSnap(); multiMark(); await loadMultiLlmSettings();
    } catch (e) { statusAt("multiLlmStatus", `保存失败：${e.message}`, "err"); }
    finally { $("multiLlmSaveBtn").disabled = false; }
  }

  const embValues = () => ({ base_url: val("embBaseInput"), model: val("embModelInput"), api_key: val("embKeyInput") });
  const embDirty = () => !!embBaseline && (val("embBaseInput") !== embBaseline.base_url
    || val("embModelInput") !== embBaseline.model || val("embKeyInput") !== "" || embKeyClear);
  const embMark = () => $("embSaveBtn")?.classList.toggle("dirty", embDirty());

  function renderEmbEffective(m = {}) {
    const node = $("embEffective");
    if (!node) return;
    const b = (on) => `<span class="eff-src ${on ? "src-file" : "src-default"}">${on ? "已配置" : "默认"}</span>`;
    node.innerHTML = `<table class="eff-table"><tr><th>Base URL</th><td>${escapeHtml(m.base_url || "")}</td><td>${b(!!m.base_url)}</td></tr>`
      + `<tr><th>Model</th><td>${escapeHtml(m.model || "")}</td><td>${b(!!m.model)}</td></tr>`
      + `<tr><th>API Key</th><td>${escapeHtml(m.api_key_masked || "（不校验）")}</td><td>${b(!!m.api_key)}</td></tr></table>`;
  }

  async function loadMemorySettings() {
    if (!adminAllowed()) return;
    try {
      const data = await apiGet("/api/settings/memory");
      const m = data.memory || {};
      setVal("embBaseInput", m.base_url); setVal("embModelInput", m.model); setVal("embKeyInput", "");
      embBaseline = { base_url: m.base_url || "", model: m.model || "" };
      embKeyClear = false; renderEmbEffective(m); embMark();
    } catch { /* ignore */ }
  }

  async function saveMemorySettings() {
    const v = embValues();
    if (v.base_url && !/^https?:\/\//.test(v.base_url)) { statusAt("embStatus", "Base URL 需以 http:// 或 https:// 开头", "err"); return; }
    const body = {};
    if (v.base_url !== embBaseline?.base_url) body.base_url = v.base_url;
    if (v.model !== embBaseline?.model) body.model = v.model;
    if (v.api_key) body.api_key = v.api_key; else if (embKeyClear) body.api_key = "";
    $("embSaveBtn").disabled = true;
    statusAt("embStatus", "保存中…");
    try {
      const data = await apiPut("/api/settings/memory", body);
      statusAt("embStatus", "已保存，立即生效", "ok");
      embBaseline = { base_url: v.base_url, model: v.model }; embKeyClear = false;
      setVal("embKeyInput", ""); renderEmbEffective(data.memory || v); embMark();
    } catch (e) { statusAt("embStatus", `保存失败：${e.message}`, "err"); }
    finally { $("embSaveBtn").disabled = false; }
  }

  async function loadCatalogs() {
    const load = async (url, listId) => {
      try {
        const r = await fetch(url);
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        const data = await r.json();
        const items = Array.isArray(data) ? data : [];
        const ul = $(listId);
        if (!ul) return;
        ul.textContent = "";
        if (!items.length) { const li = el("li", "muted"); li.textContent = "（空）"; ul.appendChild(li); return; }
        for (const it of items) {
          const li = el("li");
          const b = el("b"); b.textContent = it.name || "";
          li.append(b, document.createTextNode(` — ${it.description || ""}`));
          ul.appendChild(li);
        }
      } catch { if ($(listId)) $(listId).innerHTML = '<li class="muted">加载失败</li>'; }
    };
    await Promise.all([load("/catalog/skills", "skillList"), load("/catalog/nouns", "nounList")]);
  }

  function addSlotRow(slot = "", path = "") {
    const list = $("pySlotsList");
    if (!list) return;
    const row = el("div", "py-slot-row");
    const nameIn = el("input", "llm-input py-slot-name");
    nameIn.type = "text"; nameIn.placeholder = "槽位名（如 occ / default）"; nameIn.value = slot;
    const pathIn = el("input", "llm-input py-slot-path");
    pathIn.type = "text"; pathIn.placeholder = "python.exe 完整路径"; pathIn.value = path;
    const del = el("button", "llm-btn py-slot-del"); del.type = "button"; del.textContent = "删除";
    del.addEventListener("click", () => row.remove());
    row.append(nameIn, pathIn, del);
    list.appendChild(row);
  }

  async function loadInterpreters() {
    if (!adminAllowed()) return;
    statusAt("pySlotsStatus", "加载中…");
    try {
      const data = await apiGet("/api/settings/interpreters");
      const defSlot = data.default_python_slot || data.default_slot || data.slot || data.effective?.slot || "";
      let map = data.pythons && typeof data.pythons === "object" && !Array.isArray(data.pythons) ? Object.assign({}, data.pythons) : null;
      if (!map && data.slots && typeof data.slots === "object" && !Array.isArray(data.slots)) map = Object.assign({}, data.slots);
      if (!map && Array.isArray(data.slots)) {
        map = {};
        for (const s of data.slots) if (s && (s.slot || s.name)) map[s.slot || s.name] = s.path || "";
      }
      map = map || {};
      setVal("pyDefaultSlotInput", defSlot);
      $("pySlotsList").textContent = "";
      const entries = Object.entries(map);
      if (entries.length) for (const [k, p] of entries) addSlotRow(k, p);
      else addSlotRow(defSlot || "occ", "");
      if ($("pyEffectiveInfo")) {
        const eff = data.effective || {};
        $("pyEffectiveInfo").textContent = `当前生效：${eff.slot || defSlot || "默认"}${eff.path ? " → " + eff.path : ""}${data.warning ? "（" + data.warning + "）" : ""}`;
      }
      statusAt("pySlotsStatus", "");
    } catch (e) { statusAt("pySlotsStatus", `加载失败：${e.message}`, "err"); }
  }

  async function saveInterpreters() {
    const pythons = {};
    $("pySlotsList")?.querySelectorAll(".py-slot-row").forEach((row) => {
      const name = row.querySelector(".py-slot-name")?.value.trim() || "";
      const path = row.querySelector(".py-slot-path")?.value.trim() || "";
      if (name) pythons[name] = path;
    });
    const body = { default_python_slot: val("pyDefaultSlotInput").trim(), pythons };
    $("pySaveSlotsBtn").disabled = true;
    statusAt("pySlotsStatus", "保存中…");
    try {
      await apiPut("/api/settings/interpreters", body);
      statusAt("pySlotsStatus", "已保存", "ok");
      await loadInterpreters();
    } catch (e) {
      statusAt("pySlotsStatus", e.status === 403 ? "仅管理员可修改 Python 解释器配置" : `保存失败：${e.message}`, "err");
    } finally { $("pySaveSlotsBtn").disabled = false; }
  }

  function selectTab(tab) {
    if (!adminAllowed() && ADMIN_TABS.has(tab)) tab = "skills";
    document.querySelectorAll(".settings-nav-item").forEach((b) => {
      const on = b.dataset.tab === tab;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
    document.querySelectorAll(".settings-panel").forEach((p) => p.classList.toggle("hidden", p.dataset.panel !== tab));
    if (tab === "skills" || tab === "nouns") loadCatalogs();
    else if (tab === "interpreters") loadInterpreters();
    else if (adminAllowed() && tab === "llm") loadLlmSettings();
    else if (adminAllowed() && tab === "multiLlm") loadMultiLlmSettings();
    else if (adminAllowed() && tab === "memory") loadMemorySettings();
  }

  function applyRolePermissions() {
    const admin = adminAllowed();
    document.querySelectorAll(".settings-nav-item").forEach((b) => {
      if (ADMIN_TABS.has(b.dataset.tab)) b.classList.toggle("hidden", !admin);
    });
    const active = document.querySelector(".settings-nav-item.active");
    if (!admin && active && active.classList.contains("hidden")) selectTab("skills");
  }

  function openSettings() {
    applyRolePermissions();
    openModal("settingsModal");
    const active = document.querySelector(".settings-nav-item.active:not(.hidden)") || document.querySelector('.settings-nav-item[data-tab="skills"]');
    selectTab(active?.dataset.tab || "skills");
    loadCatalogs();
    if (adminAllowed()) {
      loadLlmSettings().then(() => loadModelList("llmModelList", val("llmBaseInput"), val("llmKeyInput"), (m, c) => statusAt("llmStatus", m, c), $("llmModelLoadBtn")));
      loadMultiLlmSettings();
      loadMemorySettings();
    }
  }

  function closeSettingsGuarded() {
    if ((llmDirty() || multiDirty() || embDirty()) && !confirm("设置里有未保存的改动，关闭后会丢失。确定关闭？")) return false;
    closeModal("settingsModal");
    return true;
  }

  function bind() {
    applyRolePermissions();
    $("settingsBtn")?.addEventListener("click", openSettings);
    $("settingsCloseBtn")?.addEventListener("click", closeSettingsGuarded);
    $("settingsModal")?.addEventListener("click", (e) => { if (e.target.id === "settingsModal") closeSettingsGuarded(); });
    document.querySelectorAll(".settings-nav-item").forEach((btn) => {
      btn.addEventListener("click", () => selectTab(btn.dataset.tab));
      btn.addEventListener("keydown", (e) => {
        const all = Array.from(document.querySelectorAll(".settings-nav-item")).filter((b) => !b.classList.contains("hidden"));
        const i = all.indexOf(btn);
        const d = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
        if (!d || all.length < 2) return;
        e.preventDefault();
        all[(i + d + all.length) % all.length].click();
      });
    });

    $("llmSaveBtn")?.addEventListener("click", saveLlmSettings);
    $("llmSettingsForm")?.addEventListener("submit", (e) => { e.preventDefault(); saveLlmSettings(); });
    $("llmSettingsForm")?.addEventListener("input", llmMark);
    $("llmResetBtn")?.addEventListener("click", () => {
      const d = llmDefaults;
      if (!Object.keys(d).length) return;
      setVal("llmBaseInput", d.base_url); setVal("llmModelInput", d.model);
      setVal("llmTempInput", d.temperature); setVal("llmMaxTokInput", d.max_tokens); setVal("llmTimeoutInput", d.timeout);
      setChecked("llmUsageCheck", d.stream_usage); setChecked("llmThinkingCheck", d.thinking !== false);
      setVal("llmKeyInput", ""); llmKeyClear = true; llmMark();
      statusAt("llmStatus", "已填入默认值，点「保存」后生效");
    });
    $("llmTestBtn")?.addEventListener("click", testLlm);
    $("llmModelLoadBtn")?.addEventListener("click", () => loadModelList("llmModelList", val("llmBaseInput"), val("llmKeyInput"), (m, c) => statusAt("llmStatus", m, c), $("llmModelLoadBtn")));
    wireModelPick("llmModelList", "llmModelInput", llmMark);
    keyInputs("llmKeyInput", "llmKeyToggleBtn", "llmKeyClearBtn", () => { llmKeyClear = true; llmMark(); });

    for (const r of ROLES) {
      const dirtyFn = () => { multiMark(); };
      $(`${r}TestBtn`)?.addEventListener("click", async () => {
        const v = roleValues(r);
        $(`${r}TestBtn`).disabled = true;
        statusAt(`${r}Status`, "测试连接中…");
        try {
          const data = await apiPost("/api/multi-llm/test", { role: r, base_url: v.base_url, model: v.model, api_key: v.api_key, timeout: 15 });
          statusAt(`${r}Status`, data.ok ? `连通成功：${data.model}（${data.latency_ms} ms）` : String(data.error || "连接失败"), data.ok ? "ok" : "err");
        } catch (e) { statusAt(`${r}Status`, `测试失败：${e.message}`, "err"); }
        finally { $(`${r}TestBtn`).disabled = false; }
      });
      $(`${r}ModelLoadBtn`)?.addEventListener("click", () => {
        const v = roleValues(r);
        loadModelList(`${r}ModelList`, v.base_url, v.api_key, (m, c) => statusAt(`${r}Status`, m, c), $(`${r}ModelLoadBtn`), r);
      });
      wireModelPick(`${r}ModelList`, `${r}ModelInput`, multiMark);
      keyInputs(`${r}KeyInput`, `${r}KeyToggleBtn`, `${r}KeyClearBtn`, () => { multiKeyClear[r] = true; multiMark(); });
      $(`${r}BaseInput`)?.addEventListener("input", dirtyFn);
      $(`${r}ModelInput`)?.addEventListener("input", dirtyFn);
      $(`${r}KeyInput`)?.addEventListener("input", dirtyFn);
    }
    $("multiLlmSaveBtn")?.addEventListener("click", saveMultiLlm);
    $("multiLlmForm")?.addEventListener("submit", (e) => { e.preventDefault(); saveMultiLlm(); });
    $("multiLlmResetBtn")?.addEventListener("click", () => {
      for (const r of ROLES) {
        const { base, model, key } = roleInputs(r);
        if (base) base.value = ""; if (model) model.value = ""; if (key) key.value = "";
        multiKeyClear[r] = true;
      }
      multiMark();
      statusAt("multiLlmStatus", "已清空，点「保存」后全部回退主配置");
    });

    $("embSaveBtn")?.addEventListener("click", saveMemorySettings);
    $("memorySettingsForm")?.addEventListener("submit", (e) => { e.preventDefault(); saveMemorySettings(); });
    $("memorySettingsForm")?.addEventListener("input", embMark);
    keyInputs("embKeyInput", "embKeyToggleBtn", "embKeyClearBtn", () => { embKeyClear = true; embMark(); });

    $("pyAddSlotBtn")?.addEventListener("click", () => addSlotRow("", ""));
    $("pySaveSlotsBtn")?.addEventListener("click", saveInterpreters);
  }

  return { bind, openSettings, closeSettingsGuarded, applyRolePermissions, selectTab };
}
