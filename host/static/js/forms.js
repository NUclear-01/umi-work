import { $, el, iconLabel, renderMarkdown, openModal, closeModal, openLightbox, toast } from "./util.js";
import { apiPost, uploadFile } from "./api.js";
import { iterFields, fieldVisible, defaultValues, mergeDraftValues, validateClientForm } from "./core/forms.js";

export const CUSTOM_WIDGETS = {};

export function registerCustomWidget(name, factory) {
  if (!name || typeof factory !== "function") throw new Error("自定义控件需要名称与工厂函数");
  CUSTOM_WIDGETS[String(name)] = factory;
}

let deps = {};
let ms = null;
let fieldReaders = new Map();
let rowFields = [];
let customGetters = {};
const draftCache = new Map();
let bound = false;

function sidOf() {
  return (ms && ms.sid) || deps.getSessionId?.() || "";
}

function taskIdOf() {
  const st = deps.getTaskState?.() || {};
  return st.taskId || st.task_id || st.task_id_hint || deps.getTaskId?.() || "";
}

function normalizeSchema(raw) {
  const schema = raw && typeof raw === "object" ? raw : {};
  if (!Array.isArray(schema.pages) || !schema.pages.length) {
    const fields = Array.isArray(schema.fields) ? schema.fields : [];
    return { layout: "flat", title: schema.title || "填写任务参数", pages: [{ title: "参数", fields }] };
  }
  return schema;
}

function assetUrl(src, taskId) {
  const s = String(src || "");
  if (!s) return "";
  if (s.startsWith("/") || /^https?:\/\//i.test(s) || s.startsWith("data:")) return s;
  if (!taskId) return `/api/task-assets/_/${s}`;
  const rel = s.split("/").map(encodeURIComponent).join("/");
  return `/api/task-assets/${encodeURIComponent(taskId)}/${rel}`;
}

function optionList(f) {
  return (Array.isArray(f.options) ? f.options : []).map((o) =>
    (o && typeof o === "object" ? { value: o.value, label: String(o.label != null ? o.label : o.value) } : { value: o, label: String(o) }));
}

function strVal(v) {
  if (v == null) return "";
  return typeof v === "string" ? v : (typeof v === "object" ? JSON.stringify(v) : String(v));
}

function addImageFigure(parent, src, caption, taskId) {
  const url = assetUrl(src, taskId);
  if (!url) return;
  const fig = el("figure", "form-intro-figure");
  const img = el("img", "form-intro-img");
  img.src = url;
  img.alt = caption || "表单说明配图";
  img.loading = "lazy";
  img.addEventListener("click", () => openLightbox(url, url, caption || src));
  fig.appendChild(img);
  if (caption) { const cap = el("figcaption", "muted"); cap.textContent = caption; fig.appendChild(cap); }
  parent.appendChild(fig);
}

let helpPopoverEl = null;
let activeHelpBtn = null;

function closeHelpPopover() {
  if (helpPopoverEl) helpPopoverEl.classList.add("hidden");
  if (activeHelpBtn) activeHelpBtn.classList.remove("is-open");
  activeHelpBtn = null;
}

function toggleHelpPopover(btn, text) {
  if (activeHelpBtn === btn && helpPopoverEl && !helpPopoverEl.classList.contains("hidden")) {
    closeHelpPopover();
    return;
  }
  if (!helpPopoverEl || !document.body.contains(helpPopoverEl)) {
    helpPopoverEl = el("div", "form-help-popover md-content hidden");
    document.body.appendChild(helpPopoverEl);
  }
  helpPopoverEl.innerHTML = renderMarkdown(btn._helpText !== undefined ? btn._helpText : String(text || ""));
  helpPopoverEl.classList.remove("hidden");
  if (activeHelpBtn) activeHelpBtn.classList.remove("is-open");
  activeHelpBtn = btn;
  btn.classList.add("is-open");
  const rect = btn.getBoundingClientRect();
  const pw = helpPopoverEl.offsetWidth || 320;
  const ph = helpPopoverEl.offsetHeight || 120;
  let left = Math.min(Math.max(8, rect.left), Math.max(8, window.innerWidth - pw - 12));
  let top = rect.bottom + 6;
  if (top + ph > window.innerHeight - 8) top = Math.max(8, rect.top - ph - 6);
  helpPopoverEl.style.left = `${Math.round(left)}px`;
  helpPopoverEl.style.top = `${Math.round(top)}px`;
}

function makeHelpButton(text) {
  const btn = el("button", "form-help-btn");
  btn.type = "button";
  btn.innerHTML = '<svg class="ui-ico" viewBox="0 0 24 24" aria-hidden="true"><use href="#i-help"></use></svg>';
  btn.title = "查看说明";
  btn.setAttribute("aria-label", "查看说明");
  btn._helpText = String(text || "");
  btn.addEventListener("click", (e) => {
    e.preventDefault();
    e.stopPropagation();
    toggleHelpPopover(btn, btn._helpText);
  });
  return btn;
}

function appendHelp(parent, text) {
  const s = String(text || "").trim();
  if (s) parent.appendChild(makeHelpButton(s));
}

function buildRowShell(f, columns) {
  const row = el(f.type === "table" || f.type === "file" || f.type === "custom" || f.type === "info" ? "div" : "label", "task-form-row form-grid-row");
  const span = Math.max(1, Math.min(Number(f.span) || 1, columns || 1));
  row.style.gridColumn = `span ${span}`;
  row.dataset.fieldKey = String(f.key);
  const label = el("span", "task-form-label");
  const textSpan = el("span");
  textSpan.textContent = String(f.label || f.key) + (f.required ? " *" : "");
  label.appendChild(textSpan);
  if (f.type !== "info") {
    const helpText = [f.hint, f.unit ? `单位：${f.unit}` : ""].filter(Boolean).join("\n");
    appendHelp(label, helpText);
  }
  row.appendChild(label);
  return { row, label };
}

function buildTextLike(f, val) {
  if (f.type === "textarea") {
    const input = el("textarea", "task-form-input");
    input.rows = 3;
    input.dataset.key = f.key;
    input.value = strVal(val);
    input.placeholder = f.placeholder || (f.default != null ? String(f.default) : "");
    return { node: input, read: () => input.value };
  }
  const input = el("input", "task-form-input");
  input.type = f.type === "number" ? "number" : "text";
  input.dataset.key = f.key;
  input.value = strVal(val);
  input.placeholder = f.placeholder || (f.default != null ? String(f.default) : "");
  if (f.type === "number") {
    input.step = f.step != null && f.step !== "" ? String(f.step) : "any";
    if (f.min != null) input.min = String(f.min);
    if (f.max != null) input.max = String(f.max);
    input.inputMode = "decimal";
  }
  return { node: input, read: () => input.value };
}

function buildSelect(f, val) {
  const sel = el("select", "task-form-input");
  sel.dataset.key = f.key;
  const blank = el("option", "");
  blank.value = "";
  blank.textContent = f.default != null && f.default !== "" ? "（默认）" : "（不选）";
  if (!f.required) sel.appendChild(blank);
  const opts = optionList(f);
  for (const o of opts) {
    const opt = el("option", "");
    opt.value = String(o.value);
    opt.textContent = o.label;
    sel.appendChild(opt);
  }
  const target = val == null || val === "" ? "" : opts.find((o) => String(o.value) === String(val))?.value ?? "";
  sel.value = String(target);
  return { node: sel, read: () => {
    const raw = sel.value;
    const hit = opts.find((o) => String(o.value) === raw);
    return hit ? hit.value : raw;
  } };
}

function buildMultiSelect(f, val) {
  const box = el("div", "task-multi-checks");
  box.dataset.key = f.key;
  const hidden = el("input", "task-form-input task-form-input-hidden");
  hidden.type = "hidden";
  hidden.dataset.key = f.key;
  box.appendChild(hidden);
  const initial = Array.isArray(val) ? val.map(String) : [];
  const opts = optionList(f);
  const inputs = [];
  const read = () => inputs.filter((x) => x.cb.checked).map((x) => x.value);
  for (const o of opts) {
    const item = el("label", "task-multi-check");
    const cb = el("input");
    cb.type = "checkbox";
    cb.value = String(o.value);
    cb.checked = initial.includes(String(o.value));
    cb.className = "task-form-multi-cb";
    cb.addEventListener("change", () => { hidden.value = JSON.stringify(read()); });
    const span = el("span"); span.textContent = o.label;
    item.append(cb, span);
    box.appendChild(item);
    inputs.push({ cb, value: o.value });
  }
  hidden.value = JSON.stringify(read());
  return { node: box, read };
}

function buildCheckbox(f, val) {
  const wrap = el("span", "task-checkbox-wrap");
  const cb = el("input", "task-form-input task-checkbox-input");
  cb.type = "checkbox";
  cb.dataset.key = f.key;
  cb.checked = val === true || val === "true" || val === 1;
  const text = el("span", "muted");
  text.textContent = f.props?.text || "";
  if (text.textContent) wrap.appendChild(text);
  const outer = document.createDocumentFragment();
  wrap.prepend(cb);
  outer.appendChild(wrap);
  return { node: wrap, read: () => cb.checked };
}

function buildFileField(f, val, onUploaded) {
  const holder = el("div", "task-form-file");
  const input = el("input", "task-form-input");
  input.type = "hidden";
  input.dataset.key = f.key;
  input.value = strVal(val);
  const picker = el("input", "task-form-file-picker");
  picker.type = "file";
  if (f.accept) picker.accept = Array.isArray(f.accept) ? f.accept.join(",") : String(f.accept);
  const state = el("i", "task-form-file-state");
  state.textContent = input.value ? input.value : "";
  state.title = input.value || "";
  picker.addEventListener("change", async () => {
    const file = picker.files?.[0];
    if (!file) return;
    state.textContent = "上传中…";
    picker.disabled = true;
    try {
      const r = await uploadFile(file, sidOf(), file.name);
      input.value = String(r.filename || "");
      state.innerHTML = iconLabel("i-check", "已上传：" + input.value);
      state.title = input.value;
      input.closest(".task-form-row")?.classList.add("task-row-imported");
      onUploaded?.();
    } catch (e) {
      state.textContent = `上传失败：${e.message}`;
      toast("文件上传失败：" + e.message, { kind: "error" });
    } finally {
      picker.disabled = false;
      picker.value = "";
    }
  });
  holder.append(picker, state, input);
  return { node: holder, read: () => input.value };
}

function tableColumns(f, rows) {
  const propsCols = f.props?.columns || f.props?.fields;
  if (Array.isArray(propsCols) && propsCols.length) {
    return propsCols.map((c) => typeof c === "object" ? { key: String(c.key || c.value || c.name), label: String(c.label || c.key || c.name || c.value) }
      : { key: String(c), label: String(c) });
  }
  const first = rows.find((r) => r && typeof r === "object" && !Array.isArray(r));
  if (first) return Object.keys(first).map((k) => ({ key: k, label: k }));
  const width = rows.find((r) => Array.isArray(r))?.length || Number(f.props?.cols) || 3;
  return Array.from({ length: Math.max(1, width) }, (_, i) => ({ key: i, label: `列 ${i + 1}` }));
}

function buildTableField(f, val) {
  const src = Array.isArray(val) ? val : [];
  let rows = src.map((r) => Array.isArray(r) ? r.slice() : (r && typeof r === "object" ? { ...r } : [r]));
  const cols = tableColumns(f, rows);
  let asObjects = rows.length ? rows.some((r) => !Array.isArray(r)) : Array.isArray(f.props?.columns) && typeof f.props.columns[0] === "object";
  if (f.props?.row_type === "object") asObjects = true;
  const isEmptyRow = (r) => cols.every((c, i) => {
    const v = Array.isArray(r) ? r[i] : r?.[c.key];
    return v == null || String(v).trim() === "";
  });
  if (!rows.length && f.props?.empty_rows !== false) rows.push(asObjects ? Object.fromEntries(cols.map((c) => [c.key, ""])) : cols.map(() => ""));

  const wrap = el("div", "task-table-editor");
  const table = el("table", "task-table");
  const thead = el("thead");
  const hr = el("tr");
  for (const c of cols) { const th = el("th"); th.textContent = c.label; hr.appendChild(th); }
  hr.appendChild(el("th"));
  thead.appendChild(hr);
  const tbody = el("tbody");
  table.append(thead, tbody);
  const renderRows = () => {
    tbody.textContent = "";
    rows.forEach((r, ri) => {
      const tr = el("tr");
      cols.forEach((c, ci) => {
        const td = el("td");
        const inp = el("input", "task-table-cell");
        inp.type = "text";
        inp.value = Array.isArray(r) ? strVal(r[ci]) : strVal(r?.[c.key]);
        inp.addEventListener("input", () => {
          if (Array.isArray(r)) r[ci] = inp.value;
          else r[c.key] = inp.value;
        });
        td.appendChild(inp);
        tr.appendChild(td);
      });
      const tdOp = el("td");
      const del = el("button", "task-table-del", "");
      del.type = "button";
      del.textContent = "删除";
      del.addEventListener("click", () => { rows.splice(ri, 1); renderRows(); });
      tdOp.appendChild(del);
      tr.appendChild(tdOp);
      tbody.appendChild(tr);
    });
  };
  renderRows();
  const addBtn = el("button", "task-table-add");
  addBtn.type = "button";
  addBtn.textContent = "添加行";
  addBtn.addEventListener("click", () => {
    rows.push(asObjects ? Object.fromEntries(cols.map((c) => [c.key, ""])) : cols.map(() => ""));
    renderRows();
  });
  wrap.append(table, addBtn);
  return { node: wrap, read: () => JSON.parse(JSON.stringify(rows.filter((r) => !isEmptyRow(r)))) };
}

function buildCustomField(f, val) {
  const box = el("div", "task-custom-field");
  box.dataset.key = f.key;
  let current = val;
  const setVal = (v) => { current = v; };
  const factory = f.widget ? CUSTOM_WIDGETS[String(f.widget)] : null;
  if (typeof factory === "function") {
    try {
      const node = factory(f, current, setVal);
      if (node instanceof HTMLElement || (node && node.nodeType === 1)) box.appendChild(node);
      else throw new Error("custom widget 工厂未返回 DOM 元素");
    } catch (e) {
      box.appendChild(el("div", "task-custom-fallback-note"));
      box.firstChild.textContent = `自定义控件 ${f.widget} 渲染失败：${e.message}`;
    }
  } else {
    const note = el("div", "task-custom-fallback-note");
    note.textContent = `自定义控件「${f.widget || "(未指定)"}」未在前端注册，已使用文本/JSON 输入兜底。`;
    box.appendChild(note);
    const input = el("input", "task-form-input");
    input.type = "text";
    input.dataset.key = f.key;
    input.value = val && typeof val === "object" ? JSON.stringify(val) : strVal(val);
    box.appendChild(input);
    return { node: box, read: () => {
      const text = input.value.trim();
      if ((text.startsWith("{") && text.endsWith("}")) || (text.startsWith("[") && text.endsWith("]"))) {
        try { return JSON.parse(text); } catch { return input.value; }
      }
      return input.value;
    } };
  }
  customGetters[f.key] = () => current;
  return { node: box, read: () => current };
}

function buildField(f, values) {
  const { row } = buildRowShell(f, Number(f._columns) || 2);
  const val = values[f.key];
  let built;
  if (f.type === "number" || f.type === "textarea" || f.type === "text") built = buildTextLike(f, val);
  else if (f.type === "select") built = buildSelect(f, val);
  else if (f.type === "multi_select") built = buildMultiSelect(f, val);
  else if (f.type === "checkbox") built = buildCheckbox(f, val);
  else if (f.type === "file") built = buildFileField(f, val, null);
  else if (f.type === "table") built = buildTableField(f, val);
  else if (f.type === "custom") built = buildCustomField(f, val);
  else {
    built = { node: el("div", "task-info-block"), read: () => (f.default !== undefined ? f.default : undefined) };
    const text = f.props?.text || f.hint || f.default || "";
    built.node.textContent = String(text);
    row.classList.add("task-form-info-row");
  }
  built.node.dataset?.setAttribute?.("data-field-control", f.key);
  row.appendChild(built.node);
  fieldReaders.set(String(f.key), built.read);
  rowFields.push({ row, field: f });
  return row;
}

function updateVisibility() {
  if (!ms) return;
  collectReaders(ms.values);
  for (const { row, field } of rowFields) {
    const visible = fieldVisible(field, ms.values);
    row.classList.toggle("hidden", !visible);
    row.style.display = visible ? "" : "none";
  }
}

function collectReaders(target) {
  const out = target || {};
  for (const [key, read] of fieldReaders) {
    try {
      const v = read();
      if (v !== undefined) out[key] = v;
    } catch { /* keep previous value */ }
  }
  return out;
}

function collectAllValues() {
  if (!ms) return {};
  const out = Object.assign({}, ms.values);
  collectReaders(out);
  ms.values = Object.assign({}, out);
  draftCache.set(String(ms.cp), ms.values);
  return ms.values;
}

function renderMessages(notes = [], errors = []) {
  const box = $("taskFormMessages");
  if (!box) return;
  box.textContent = "";
  const errs = (errors || []).filter(Boolean).map(String);
  const nts = (notes || []).filter(Boolean).map(String);
  box.classList.toggle("hidden", !errs.length && !nts.length);
  box.classList.toggle("has-error", errs.length > 0);
  if (errs.length) {
    const ul = el("ul", "task-form-errors");
    for (const e of errs) { const li = el("li"); li.textContent = e; ul.appendChild(li); }
    box.appendChild(ul);
  }
  if (nts.length) {
    const ul = el("ul", "task-form-notes");
    for (const n of nts) { const li = el("li"); li.textContent = n; ul.appendChild(li); }
    box.appendChild(ul);
  }
}

function renderSectionFields(parent, fields, columns, values) {
  const cols = Math.min(4, Math.max(1, Number(columns) || 1));
  const grid = el("div", "form-grid");
  grid.style.display = "grid";
  grid.style.gridTemplateColumns = cols === 1 ? "minmax(0, 1fr)" : `repeat(${cols}, minmax(0, 1fr))`;
  grid.style.columnGap = "20px";
  grid.style.rowGap = "8px";
  grid.style.setProperty("--label-w", cols === 1 ? "164px" : (cols === 2 ? "128px" : "108px"));
  for (const f of (fields || [])) grid.appendChild(buildField(Object.assign({}, f, { _columns: cols }), values));
  parent.appendChild(grid);
  return grid;
}

function renderPageContent(parent, page, schema, values) {
  const taskId = taskIdOf();
  const content = el("div", "form-page-fields-wrap");
  const pageCols = Math.min(4, Math.max(1, Number(page.columns) || 2));
  if (Array.isArray(page.fields) && page.fields.length) {
    renderSectionFields(content, page.fields, pageCols, values);
  }
  for (const sec of (page.sections || [])) {
    if (!sec) continue;
    const sFields = sec.fields || [];
    if (sec.image && sFields.length < 12) {
      const row = el("div", "form-map-row");
      const imgPanel = el("div", "form-map-image");
      addImageFigure(imgPanel, sec.image, "", taskId);
      if (sec.title || sec.intro) {
        const cap = el("div", "form-map-caption");
        const ts = el("span"); ts.textContent = sec.title || "";
        cap.appendChild(ts);
        appendHelp(cap, sec.intro);
        imgPanel.appendChild(cap);
      }
      const right = el("div", "form-map-fields");
      renderSectionFields(right, sFields, 1, values);
      row.append(imgPanel, right);
      content.appendChild(row);
    } else {
      const secBox = el("div", "form-section");
      if (sec.image) addImageFigure(secBox, sec.image, "", taskId);
      if (sec.title || sec.intro) {
        const h = el("h3", "form-section-title");
        const ts = el("span"); ts.textContent = sec.title || ""; h.appendChild(ts);
        appendHelp(h, sec.intro);
        secBox.appendChild(h);
      }
      renderSectionFields(secBox, sFields, Math.min(4, Math.max(1, Number(sec.columns) || pageCols)), values);
      content.appendChild(secBox);
    }
  }

  const topImgs = [];
  if (page.intro_image) topImgs.push(page.intro_image);
  if (Array.isArray(page.images)) {
    for (const im of page.images) {
      const src = typeof im === "string" ? im : im?.name || im?.src;
      if (src) topImgs.push(src);
    }
  }
  if (topImgs.length) {
    const row = el("div", "form-map-row form-map-page-top");
    const imgPanel = el("div", "form-map-image");
    for (const src of topImgs) addImageFigure(imgPanel, src, "", taskId);
    const right = el("div", "form-map-fields");
    right.appendChild(content);
    row.append(imgPanel, right);
    parent.appendChild(row);
  } else {
    parent.appendChild(content);
  }
}

function renderBody() {
  const form = $("taskInputForm");
  if (!form || !ms) return;
  closeHelpPopover();
  fieldReaders = new Map();
  rowFields = [];
  customGetters = {};
  form.innerHTML = "";
  renderMessages();
  const card = form.closest(".task-input-card");
  if (card) card.classList.toggle("is-fixed-form", !ms.readonly);
  const schema = ms.schema;
  const pages = schema.pages || [];
  const wizard = schema.layout === "wizard";
  const nav = $("taskWizardNav");
  if (nav) {
    nav.classList.toggle("hidden", !wizard || ms.readonly);
    if (wizard && !ms.readonly) {
      ms.page = Math.max(0, Math.min(ms.page, pages.length - 1));
      const curPage = pages[ms.page] || {};
      const titleEl = $("taskInputModalTitle");
      titleEl.textContent = curPage.title || schema.title || "填写任务参数";
      titleEl.title = schema.title || "";
      const pageLabelEl = $("taskWizardPageLabel");
      pageLabelEl.textContent = `${ms.page + 1} / ${pages.length}`;
      updateModalHelp(curPage.intro, !ms.readonly);
      $("taskWizardPrevBtn").disabled = ms.page <= 0;
      $("taskWizardNextBtn").disabled = ms.page >= pages.length - 1;
    }
  }
  if (ms.readonly) {
    updateModalHelp("", false);
    renderReviewBody(form);
    return;
  }
  updateModalHelp("", !ms.readonly);
  if (wizard) {
    renderPageContent(form, pages[ms.page] || pages[0] || {}, schema, ms.values);
  } else {
    pages.forEach((page, i) => {
      const block = el("div", "form-flat-page");
      const h = el("h3", "form-page-heading");
      const ts = el("span"); ts.textContent = page.title || `第 ${i + 1} 页`;
      h.appendChild(ts);
      appendHelp(h, page.intro);
      block.appendChild(h);
      renderPageContent(block, page, schema, ms.values);
      form.appendChild(block);
    });
  }
  updateVisibility();
}

function renderReviewBody(form) {
  const labels = ms.labels || {};
  const values = ms.item?.values || ms.values || {};
  const keys = Object.keys(labels).length ? Object.keys(labels) : Object.keys(values);
  for (const k of keys) {
    const row = el("div", "task-review-row");
    const lab = el("span", "task-review-label"); lab.textContent = labels[k] || k;
    const val = el("span", "task-review-value");
    const raw = values[k];
    const text = raw == null || typeof raw === "object" ? (raw == null ? "" : JSON.stringify(raw)) : String(raw).trim();
    val.textContent = text || "（留空，用默认值）";
    if (!text) val.classList.add("is-default");
    row.append(lab, val);
    form.appendChild(row);
  }
  if (!form.children.length) {
    const empty = el("div", "task-review-row muted");
    empty.textContent = ms.item?.content || "这一步没有留下参数记录";
    form.appendChild(empty);
  }
}

function setActionsForMode() {
  if (!ms) return;
  const submit = $("taskInputSubmitBtn");
  const dft = $("taskInputDefaultBtn");
  const imp = $("taskImportBtn");
  const stop = $("taskInputStopBtn");
  submit.style.display = ms.readonly ? "none" : "";
  submit.disabled = false;
  submit.textContent = ms.schema.submit_label || (ms.schema.pages?.length > 1 ? "提交全部参数" : "提交参数");
  if (dft) dft.style.display = ms.readonly ? "none" : "";
  if (imp) imp.style.display = ms.readonly ? "none" : "";
  if (imp && !ms.readonly) {
    imp.textContent = ms.schema.import?.label || "导入 input_data.py";
    imp.classList.add("task-import-btn");
    const accept = ms.schema.import?.accept;
    $("taskImportFileInput").accept = Array.isArray(accept) ? accept.join(",") : (accept || ".py");
  }
  if (stop) stop.classList.toggle("hidden", ms.readonly || !!deps.isTaskTerminal?.());
}

let modalBasePrompt = "";

function updateModalHelp(pageIntro = "", withDraftTip = true) {
  const btn = document.querySelector("#taskInputModal .modal-help-btn");
  if (!btn) return;
  btn._helpText = [
    modalBasePrompt,
    String(pageIntro || "").trim(),
    withDraftTip ? "关闭窗口不会提交；重开同一问题时，会恢复本次已填写的内容。" : "",
  ].filter(Boolean).join("\n\n");
}

function fillCommonChrome(promptText, title) {
  modalBasePrompt = String(promptText || "").trim();
  const titleEl = $("taskInputModalTitle");
  titleEl.textContent = title || ms.schema.title || "填写任务参数";
  if (titleEl.nextElementSibling?.classList?.contains("modal-help-btn")) titleEl.nextElementSibling.remove();
  const helpBtn = makeHelpButton("");
  helpBtn.classList.add("modal-help-btn");
  titleEl.insertAdjacentElement("afterend", helpBtn);
  const promptEl = $("taskInputPrompt");
  if (promptEl) { promptEl.textContent = ""; promptEl.style.display = "none"; }
}

export function openFormModal(itemOrEv = {}, opts = {}) {
  const schema = normalizeSchema(itemOrEv.form_schema || itemOrEv.schema || {});
  const cp = itemOrEv.cp !== undefined ? itemOrEv.cp
    : (itemOrEv.cp_id !== undefined ? itemOrEv.cp_id : itemOrEv.checkpoint_id ?? opts.cp);
  const checkpointId = itemOrEv.checkpoint_id || itemOrEv.cp_id || (typeof cp === "string" ? cp : "");
  const key = String(cp ?? checkpointId ?? "current");
  const base = Object.assign({}, itemOrEv.values || {});
  for (const f of iterFields(schema)) {
    if (base[f.key] === undefined && f.default !== undefined) base[f.key] = defaultValues({ pages: [{ fields: [f] }] })[f.key];
  }
  const defaults = defaultValues(schema, base);
  const cached = draftCache.get(key);
  const values = cached ? Object.assign({}, defaults, cached) : Object.assign({}, defaults);
  for (const k of Object.keys(base)) if (!(k in values)) values[k] = base[k];

  ms = {
    cp, checkpointId, key, schema, values,
    labels: itemOrEv.labels || {},
    readonly: !!opts.readonly || !!itemOrEv.resolved,
    page: 0, item: itemOrEv, open: true,
    sid: deps.getSessionId?.() || itemOrEv.sid || "",
  };
  if (ms.readonly) ms.values = Object.assign({}, itemOrEv.values || values);
  fillCommonChrome(itemOrEv.prompt || "", ms.readonly ? "输入数据（只读）" : schema.title || "填写任务参数");
  renderBody();
  setActionsForMode();
  renderMessages();
  openModal("taskInputModal");
  return true;
}

export function openTaskInputModal(promptOrItem, fields, cp) {
  if (typeof promptOrItem === "string") {
    const list = Array.isArray(fields) ? fields : [];
    return openFormModal({
      prompt: promptOrItem, cp, mode: "form",
      form_schema: { layout: "flat", title: "填写任务参数", pages: [{ title: "参数", fields: list }] },
    });
  }
  return openFormModal(promptOrItem || {});
}

export function openTaskInputReview(item) {
  return openFormModal(Object.assign({}, item, { resolved: true }), { readonly: true });
}

export function closeTaskInputModal(skipSave = false) {
  closeHelpPopover();
  if (ms) {
    if (!skipSave) {
      try { collectAllValues(); } catch { /* ignore */ }
    }
    ms.open = false;
  }
  closeModal("taskInputModal");
}

export function dismissTaskInputModal() {
  const pending = !!(ms && !ms.readonly && ms.open);
  closeTaskInputModal();
  if (pending) toast("已收起参数窗口：任务仍在等你填写，右栏「填写参数」可重新打开");
}

export function isFormModalOpen() {
  const modal = $("taskInputModal");
  return !!(ms && ms.open && modal && !modal.classList.contains("hidden"));
}

export function currentFormModalCp() { return ms ? ms.cp : null; }

function dropDraftFor(cp) {
  if (cp !== undefined && cp !== null) draftCache.delete(String(cp));
}

async function defaultRespond(body) {
  const sid = sidOf();
  return apiPost(`/api/task/${encodeURIComponent(sid)}/respond`, body);
}

async function respond(body) {
  if (deps.respondTask) return deps.respondTask(body);
  return defaultRespond(body);
}

export async function submitUseDefaults() {
  if (!ms || ms.readonly) return false;
  const btn = $("taskInputDefaultBtn");
  if (btn) { btn.disabled = true; btn.textContent = "提交默认值…"; }
  try {
    const res = await respond({ use_defaults: true });
    if (res && res.ok === false) {
      renderMessages(res.notes || [], (res.errors || []).concat("默认值提交未通过，请直接编辑表单"));
      return false;
    }
    dropDraftFor(ms.cp);
    closeTaskInputModal(true);
    return true;
  } catch (e) {
    renderMessages([], [`提交失败：${e.message}`]);
    toast("提交默认值失败：" + e.message, { kind: "error" });
    return false;
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "全部用默认值"; }
  }
}

async function submitForm() {
  if (!ms || ms.readonly) return false;
  const values = collectAllValues();
  const check = validateClientForm(ms.schema, values);
  if (!check.ok) {
    renderMessages([], check.errors);
    $("taskFormMessages")?.scrollIntoView?.({ block: "nearest" });
    return false;
  }
  const btn = $("taskInputSubmitBtn");
  btn.disabled = true;
  const oldText = btn.textContent;
  btn.textContent = "提交中…";
  try {
    const res = await respond({ text: "", fields: values });
    if (res && res.ok !== false) {
      dropDraftFor(ms.cp);
      closeTaskInputModal(true);
      return true;
    }
    renderMessages(res?.notes || [], (res?.errors || []).concat("提交未通过校验，请查看上方/过程流中的校验提示"));
    return false;
  } catch (e) {
    const extra = e.data?.errors || [];
    renderMessages([], [...extra, `提交失败：${e.message}`]);
    return false;
  } finally {
    btn.disabled = false;
    btn.textContent = oldText || ms?.schema.submit_label || "提交参数";
  }
}

function matchesModalDraft(ev) {
  if (!ms) return false;
  const id = ev.cp_id;
  const cid = ev.checkpoint_id;
  if (id != null && ms.cp != null && String(id) === String(ms.cp)) return true;
  if (cid != null && String(ms.checkpointId) === String(cid)) return true;
  if (cid != null && String(cid) === String(ms.cp)) return true;
  return id == null && cid == null && isFormModalOpen();
}

export function handleFormDraftEvent(ev = {}) {
  if (!ms || ms.readonly) return false;
  if (!matchesModalDraft(ev)) return false;
  const before = isFormModalOpen() ? collectAllValues() : Object.assign({}, ms.values);
  const merged = mergeDraftValues(ms.schema, before, ev.values || {});
  ms.values = merged;
  draftCache.set(String(ms.cp), ms.values);
  const changed = new Set(Object.keys(ev.values || {}).filter((k) => JSON.stringify(before[k]) !== JSON.stringify(merged[k])));
  if (isFormModalOpen()) {
    renderBody();
    for (const key of changed) {
      const row = $("taskInputForm")?.querySelector(`[data-field-key="${CSS.escape(String(key))}"]`);
      row?.classList.add("task-row-imported");
    }
    renderMessages(ev.notes || [], ev.errors || []);
  } else if ((ev.errors || []).length) {
    toast("表单校验提示：" + (ev.errors || []).join("；"), { kind: "warn", duration: 7000 });
  } else if ((ev.notes || []).length) {
    toast("参数草稿已更新：" + ev.notes.join("；"), { duration: 5000 });
  }
  return true;
}

async function importFileChosen(file) {
  if (!file || !ms || ms.readonly) return;
  const impBtn = $("taskImportBtn");
  if (impBtn) impBtn.disabled = true;
  try {
    const up = await uploadFile(file, sidOf(), file.name);
    renderMessages(["已上传 " + (up.filename || file.name) + "，正在解析参数…"], []);
    const res = await apiPost(`/api/task/${encodeURIComponent(sidOf())}/import_input_data`, { filename: up.filename });
    const before = collectAllValues();
    const merged = mergeDraftValues(ms.schema, before, res.values || {});
    ms.values = Object.assign({}, merged);
    for (const k of Object.keys(res.values || {})) {
      if (!iterFields(ms.schema).some((f) => f.key === k)) ms.values[k] = res.values[k];
    }
    draftCache.set(String(ms.cp), ms.values);
    renderBody();
    for (const k of Object.keys(res.values || {})) {
      if (JSON.stringify(before[k]) !== JSON.stringify(ms.values[k])) {
        const row = $("taskInputForm")?.querySelector(`[data-field-key="${CSS.escape(String(k))}"]`);
        row?.classList.add("task-row-imported");
      }
    }
    renderMessages(res.notes || [], res.errors || (res.ok === false ? [res.error || "导入未生效（任务当前可能没有打开该表单）"] : []));
  } catch (e) {
    renderMessages([], [`导入失败：${e.message}`]);
  } finally {
    if (impBtn) impBtn.disabled = false;
  }
}

export function notifyFormClosedByCp(cp) {
  if (!ms) return;
  dropDraftFor(cp);
  if (ms.cp != null && (String(ms.cp) === String(cp) || String(ms.checkpointId) === String(cp))) {
    ms.values = {};
    closeTaskInputModal(true);
  }
}

export function closeTaskFormForSessionSwitch() {
  closeTaskInputModal();
  ms = null;
  draftCache.clear();
}

export function configureForms(injectedDeps = {}) {
  deps = injectedDeps || {};
  if (bound) return;
  bound = true;
  $("taskInputCloseBtn")?.addEventListener("click", dismissTaskInputModal);
  $("taskInputModal")?.addEventListener("click", (e) => { if (e.target.id === "taskInputModal") dismissTaskInputModal(); });
  $("taskInputSubmitBtn")?.addEventListener("click", submitForm);
  $("taskInputDefaultBtn")?.addEventListener("click", submitUseDefaults);
  $("taskInputStopBtn")?.addEventListener("click", () => deps.onAbort?.());
  $("taskImportBtn")?.addEventListener("click", () => $("taskImportFileInput")?.click());
  $("taskImportFileInput")?.addEventListener("change", (e) => {
    const f = e.target.files?.[0];
    e.target.value = "";
    if (f) importFileChosen(f);
  });
  $("taskWizardPrevBtn")?.addEventListener("click", () => {
    if (!ms || ms.page <= 0) return;
    collectReaders(ms.values);
    ms.page -= 1;
    renderBody();
  });
  $("taskWizardNextBtn")?.addEventListener("click", () => {
    if (!ms || ms.page >= (ms.schema.pages?.length || 1) - 1) return;
    collectReaders(ms.values);
    ms.page += 1;
    renderBody();
  });
  const form = $("taskInputForm");
  form?.addEventListener("input", updateVisibility);
  form?.addEventListener("change", updateVisibility);
  form?.addEventListener("scroll", closeHelpPopover, { passive: true });
  document.addEventListener("click", (e) => {
    if (e.target?.closest?.(".form-help-btn") || e.target?.closest?.(".form-help-popover")) return;
    closeHelpPopover();
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeHelpPopover(); });
  window.addEventListener("resize", closeHelpPopover);
}

export function openCheckpointItem(item) {
  if (!item) return false;
  if (item.resolved) return openTaskInputReview(item);
  return openFormModal(item);
}

export function openCheckpointFromState(state, cpId) {
  if (!state) return false;
  const railItem = (state.railItems || []).find((r) => r.kind === "input"
    && (cpId == null || String(r.cp) === String(cpId)));
  if (railItem) return openCheckpointItem(railItem);
  const cp = state.checkpoint;
  if (cp && (cpId == null || String(cp.cp_id) === String(cpId))) return openFormModal(cp);
  toast("找不到对应的参数表单（检查点可能已关闭）", { kind: "warn" });
  return false;
}
