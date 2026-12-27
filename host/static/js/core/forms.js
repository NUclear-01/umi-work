function clone(v) {
  if (Array.isArray(v)) return v.map(clone);
  if (v && typeof v === "object") {
    const o = {};
    for (const k of Object.keys(v)) o[k] = clone(v[k]);
    return o;
  }
  return v;
}

function hasOwn(obj, key) {
  return !!obj && Object.prototype.hasOwnProperty.call(obj, key);
}

export function iterFields(schema) {
  const out = [];
  for (const page of ((schema && schema.pages) || [])) {
    if (!page || typeof page !== "object") continue;
    for (const f of (Array.isArray(page.fields) ? page.fields : [])) {
      if (f && f.key != null) out.push(f);
    }
    for (const sec of (Array.isArray(page.sections) ? page.sections : [])) {
      for (const f of ((sec && Array.isArray(sec.fields)) ? sec.fields : [])) {
        if (f && f.key != null) out.push(f);
      }
    }
  }
  return out;
}

export function fieldLabels(schema) {
  const labels = {};
  for (const f of iterFields(schema)) labels[String(f.key)] = String(f.label || f.key);
  return labels;
}

export function fieldVisible(field, values) {
  const vw = field && field.visible_when;
  if (!vw || typeof vw !== "object") return true;
  const actual = (values || {})[vw.key];
  if ("equals" in vw && actual !== vw.equals) return false;
  if ("in" in vw && !(vw.in || []).includes(actual)) return false;
  return true;
}

function fieldDefault(f) {
  if ("default" in f && f.default !== undefined) return clone(f.default);
  if (f.type === "multi_select") return [];
  if (f.type === "checkbox") return false;
  if (f.type === "table") return [];
  return "";
}

export function defaultValues(schema, base = {}) {
  const out = {};
  for (const f of iterFields(schema)) {
    const key = String(f.key);
    out[key] = hasOwn(base, key) ? clone(base[key]) : fieldDefault(f);
  }
  return out;
}

function isNonEmpty(v) {
  if (v == null) return false;
  if (typeof v === "string") return v.trim() !== "";
  if (Array.isArray(v)) return v.length > 0;
  if (typeof v === "number") return Number.isFinite(v);
  if (typeof v === "boolean") return v === true;
  return true;
}

// 合并策略：用户在屏幕上已给出非空输入（非空白字符串、非空数组、有效数字）的字段优先保留；
// 屏幕留空的字段采用导入草稿 draftValues（草稿也没有则退回原屏幕值）；布尔 false 视为未显式开启，让位于草稿 true。
export function mergeDraftValues(schema, currentScreenValues, draftValues) {
  const cur = currentScreenValues || {};
  const draft = draftValues || {};
  const out = {};
  for (const f of iterFields(schema)) {
    const key = String(f.key);
    if (isNonEmpty(cur[key])) out[key] = clone(cur[key]);
    else if (hasOwn(draft, key)) out[key] = clone(draft[key]);
    else out[key] = clone(cur[key]);
  }
  for (const key of new Set([...Object.keys(cur), ...Object.keys(draft)])) {
    if (key in out) continue;
    out[key] = isNonEmpty(cur[key]) || !hasOwn(draft, key) ? clone(cur[key]) : clone(draft[key]);
  }
  return out;
}

function optionValues(options) {
  return (Array.isArray(options) ? options : []).map((o) =>
    (o && typeof o === "object" ? o.value : o));
}

function inOptions(options, value) {
  const vals = optionValues(options);
  return vals.some((v) => v === value || (value != null && String(v) === String(value)));
}

function isBlank(v) {
  if (v == null) return true;
  if (typeof v === "string") return v.trim() === "";
  if (Array.isArray(v)) return v.length === 0;
  return false;
}

export function validateClientForm(schema, values) {
  const vals = values || {};
  const errors = [];
  for (const f of iterFields(schema)) {
    if (!fieldVisible(f, vals)) continue;
    const key = String(f.key);
    const label = f.label || key;
    const v = vals[key];
    const type = f.type || "text";
    if (type === "info") continue;
    if (type !== "checkbox" && isBlank(v)) {
      if (f.required) errors.push(`字段「${label}」为必填项，请填写后再提交`);
      continue;
    }
    if (type === "number") {
      if (typeof v === "boolean" || String(v).trim() === "" || !Number.isFinite(Number(v))) {
        errors.push(`字段「${label}」必须是数字`);
        continue;
      }
      const n = Number(v);
      if (f.min != null && f.min !== "" && n < Number(f.min)) errors.push(`字段「${label}」不能小于最小值 ${f.min}`);
      if (f.max != null && f.max !== "" && n > Number(f.max)) errors.push(`字段「${label}」不能大于最大值 ${f.max}`);
    } else if (type === "select") {
      if (!inOptions(f.options, v)) errors.push(`字段「${label}」的值不在可选范围内`);
    } else if (type === "multi_select") {
      const list = Array.isArray(v) ? v : null;
      if (!list) errors.push(`字段「${label}」应为多选数组`);
      else {
        for (const item of list) {
          if (!inOptions(f.options, item)) {
            errors.push(`字段「${label}」包含不在可选范围内的值 ${item}`);
            break;
          }
        }
      }
    }
  }
  return { ok: errors.length === 0, errors };
}
