# -*- coding: utf-8 -*-
"""表单范式：Schema 校验归一、`FormDraft` 导入/提交草稿、提交值校验与安全 AST 字面量解析。

全部纯计算、无全局可变状态：草稿实例挂在单次运行的 `RunContext` 上按 `checkpoint_id` 绑定。
"""

from __future__ import annotations

import ast
import copy
import operator
from pathlib import Path

from ..spec.model import KernelError
from ..spec.refs import load_module

FORM_FIELD_TYPES = (
    "text", "number", "textarea", "select", "multi_select",
    "checkbox", "file", "table", "info", "custom",
)

_TOP_KEYS = ("title", "layout", "pages", "import", "submit_label")
_PAGE_KEYS = ("id", "title", "intro", "intro_image", "columns", "fields", "sections")
_SECTION_KEYS = ("title", "intro", "image", "columns", "fields")
_FIELD_KEYS = (
    "key", "label", "type", "default", "required", "hint", "placeholder",
    "min", "max", "step", "unit", "options", "accept", "multiple", "span",
    "visible_when", "columns", "props", "widget",
)


# ---------------------------------------------------------------- Schema 校验

def _check_unknown(d: dict, allowed: tuple, where: str) -> None:
    if not isinstance(d, dict):
        raise KernelError(f"{where} 必须是映射（dict），收到 {type(d).__name__}")
    bad = sorted(set(d) - set(allowed))
    if bad:
        raise KernelError(f"{where} 有不认识的键：{bad}（允许：{'、'.join(allowed)}）")


def _check_columns(v, where: str) -> int:
    if isinstance(v, bool):
        raise KernelError(f"{where} 必须是 1~4 的整数，收到 {v!r}")
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise KernelError(f"{where} 必须是 1~4 的整数，收到 {v!r}")
    if not (1 <= n <= 4):
        raise KernelError(f"{where} 必须在 1~4 之间，收到 {n}")
    return n


def _normalize_options(raw, where: str) -> list:
    if not isinstance(raw, (list, tuple)) or not raw:
        raise KernelError(f"{where}.options 必须是非空列表（字符串或 {{value,label}} 项）")
    out = []
    for opt in raw:
        if isinstance(opt, str):
            if not opt.strip():
                raise KernelError(f"{where}.options 里有空字符串选项")
            out.append({"value": opt, "label": opt})
        elif isinstance(opt, dict):
            if "value" not in opt or opt.get("value") is None or str(opt.get("value")) == "":
                raise KernelError(f"{where}.options 的选项缺少非空 value：{opt!r}")
            item = {k: copy.deepcopy(v) for k, v in opt.items() if k in ("value", "label")}
            item["value"] = opt["value"]
            item["label"] = str(opt.get("label") or opt["value"])
            out.append(item)
        else:
            raise KernelError(f"{where}.options 选项格式不对：{opt!r}")
    return out


def _validate_field(field, where: str) -> dict:
    if not isinstance(field, dict):
        raise KernelError(f"{where} 字段必须是映射：{field!r}")
    key = str(field.get("key") or "").strip()
    if not key or any(ch.isspace() for ch in key):
        raise KernelError(f"{where} 字段的 key 必须是非空无空白标识符，收到 {field.get('key')!r}")
    ftype = str(field.get("type") or "").strip()
    if ftype not in FORM_FIELD_TYPES:
        raise KernelError(f"字段「{key}」的 type={ftype!r} 不支持（支持：{'、'.join(FORM_FIELD_TYPES)}）")

    out = copy.deepcopy(field)
    out["key"] = key
    out["type"] = ftype
    label = field.get("label")
    out["label"] = str(label).strip() if label is not None and str(label).strip() else key
    out["required"] = bool(field.get("required", False))

    for span_key in ("span", "columns"):
        if span_key in out and out[span_key] is not None:
            out[span_key] = _check_columns(out[span_key], f"字段「{key}」的 {span_key}")

    if "options" in out and out["options"] is not None:
        out["options"] = _normalize_options(out["options"], f"字段「{key}」")
    elif ftype in ("select", "multi_select"):
        raise KernelError(f"字段「{key}」类型为 {ftype}，必须提供非空 options")

    if ftype == "custom":
        w = str(out.get("widget") or "").strip()
        if not w:
            raise KernelError(f"字段「{key}」为 custom 类型，必须提供非空 widget 字符串")
        out["widget"] = w
        if "props" in out and out["props"] is not None and not isinstance(out["props"], dict):
            raise KernelError(f"字段「{key}」的 props 必须是 dict")

    if "visible_when" in out and out["visible_when"] is not None:
        vw = out["visible_when"]
        if not isinstance(vw, dict):
            raise KernelError(f"字段「{key}」的 visible_when 必须是映射")
        vk = str(vw.get("key") or "").strip()
        if not vk:
            raise KernelError(f"字段「{key}」的 visible_when 缺少 key")
        if "equals" not in vw and "in" not in vw:
            raise KernelError(f"字段「{key}」的 visible_when 必须含 equals 或 in 之一")
        if "in" in vw and not isinstance(vw["in"], (list, tuple)):
            raise KernelError(f"字段「{key}」的 visible_when.in 必须是列表")
        vw_out = {"key": vk}
        if "equals" in vw:
            vw_out["equals"] = copy.deepcopy(vw["equals"])
        if "in" in vw:
            vw_out["in"] = list(vw["in"])
        out["visible_when"] = vw_out

    return out


def validate_form_schema(schema: dict) -> dict:
    """校验并返回归一后的深拷贝 schema；非法时抛 `KernelError`（中文可执行提示）。"""
    _check_unknown(schema, _TOP_KEYS, "表单 schema")
    out = copy.deepcopy(schema)
    layout = str(out.get("layout") or "wizard").strip()
    if layout not in ("wizard", "flat"):
        raise KernelError(f"表单 layout={layout!r} 不支持（只能是 wizard 或 flat）")
    out["layout"] = layout
    out["title"] = str(out.get("title") or "")

    if "import" in out and out["import"] is not None:
        imp = out["import"]
        if not isinstance(imp, dict):
            raise KernelError("表单 import 必须是映射，如 {'accept': ['.py'], 'label': '导入参数文件'}")
        if "accept" in imp and imp["accept"] is not None:
            if not isinstance(imp["accept"], (list, tuple)):
                raise KernelError("表单 import.accept 必须是后缀字符串列表")
            imp["accept"] = [str(x) for x in imp["accept"]]
        if "label" in imp and imp["label"] is not None:
            imp["label"] = str(imp["label"])
    if "submit_label" in out and out["submit_label"] is not None:
        out["submit_label"] = str(out["submit_label"])

    pages = out.get("pages")
    if not isinstance(pages, list) or not pages:
        raise KernelError("表单 schema.pages 必须是非空列表")

    seen_keys: set = set()
    norm_pages = []
    for pi, page in enumerate(pages):
        where = f"第 {pi + 1} 页"
        _check_unknown(page, _PAGE_KEYS, where)
        p = copy.deepcopy(page)
        p["title"] = str(p.get("title") or f"第 {pi + 1} 页")
        p_cols = _check_columns(p.get("columns", 2), f"{where} columns")
        p["columns"] = p_cols

        raw_fields = p.get("fields")
        raw_sections = p.get("sections")
        if raw_fields is None and raw_sections is None:
            raise KernelError(f"{where} 必须提供 fields 或 sections")

        fields_out = []
        if raw_fields is not None:
            if not isinstance(raw_fields, list):
                raise KernelError(f"{where}.fields 必须是列表")
            for fi, f in enumerate(raw_fields):
                nf = _validate_field(f, f"{where}.fields[{fi}]")
                if nf["key"] in seen_keys:
                    raise KernelError(f"表单字段 key 重复：{nf['key']!r}（同一表单内不得重名）")
                seen_keys.add(nf["key"])
                fields_out.append(nf)

        sections_out = None
        if raw_sections is not None:
            if not isinstance(raw_sections, list) or not raw_sections:
                raise KernelError(f"{where}.sections 必须是非空列表")
            sections_out = []
            for si, sec in enumerate(raw_sections):
                sw = f"{where}.sections[{si}]"
                _check_unknown(sec, _SECTION_KEYS, sw)
                s_out = copy.deepcopy(sec)
                s_out["title"] = str(s_out.get("title") or "")
                s_out["columns"] = _check_columns(s_out.get("columns", p_cols), f"{sw} columns")
                sf = s_out.get("fields")
                if not isinstance(sf, list) or not sf:
                    raise KernelError(f"{sw}.fields 必须是非空列表")
                s_fields = []
                for fi, f in enumerate(sf):
                    nf = _validate_field(f, f"{sw}.fields[{fi}]")
                    if nf["key"] in seen_keys:
                        raise KernelError(f"表单字段 key 重复：{nf['key']!r}（同一表单内不得重名）")
                    seen_keys.add(nf["key"])
                    s_fields.append(nf)
                s_out["fields"] = s_fields
                sections_out.append(s_out)

        if not fields_out and not sections_out:
            raise KernelError(f"{where} 的 fields 不能为空列表")
        p["fields"] = fields_out
        if sections_out is not None:
            p["sections"] = sections_out
        norm_pages.append(p)

    out["pages"] = norm_pages
    return out


def iter_schema_fields(schema: dict):
    """按页面顺序产出 `(field_dict, page_index)`（兼容页级 fields 与 sections）。"""
    for pi, page in enumerate(schema.get("pages") or []):
        for f in (page.get("fields") or []):
            yield f, pi
        for sec in (page.get("sections") or []):
            for f in (sec.get("fields") or []):
                yield f, pi


def form_field_keys(schema: dict) -> set:
    """全部声明字段 key 的集合。"""
    return {str(f.get("key")) for f, _ in iter_schema_fields(schema) if f.get("key")}


def _field_visible(field: dict, values: dict) -> bool:
    vw = field.get("visible_when")
    if not isinstance(vw, dict):
        return True
    actual = (values or {}).get(vw.get("key"))
    if "equals" in vw and actual != vw["equals"]:
        return False
    if "in" in vw and actual not in (vw.get("in") or ()):
        return False
    return True


def validate_form_values(schema: dict, values: dict) -> dict:
    """按 schema 校验用户提交值并返回干净的表单字段 dict（含类型转换与 min/max/options 校验）。

    隐藏字段（visible_when 不成立）不要求必填也不计入返回；非表单声明键不在此返回内
    （非表单 extras 由 FormDraft 提交合并规则保留）。校验失败抛 `KernelError`。
    """
    if not isinstance(values, dict):
        raise KernelError(f"表单提交值必须是 dict，收到 {type(values).__name__}")
    out = {}
    for field, _ in iter_schema_fields(schema):
        key = field["key"]
        label = field.get("label") or key
        ftype = field["type"]
        if not _field_visible(field, values):
            continue
        has_key = key in values
        raw = values.get(key)
        is_blank = raw is None or (isinstance(raw, str) and raw.strip() == "")
        if ftype == "multi_select" and isinstance(raw, (list, tuple)) and len(raw) == 0:
            is_blank = True

        if is_blank:
            if field.get("required"):
                raise KernelError(f"字段「{label}」（{key}）为必填项，请填写后再提交")
            if has_key:
                out[key] = [] if ftype == "multi_select" and raw is None else \
                    (False if ftype == "checkbox" and raw is None else raw)
            elif "default" in field:
                out[key] = copy.deepcopy(field["default"])
            continue

        if ftype == "number":
            if isinstance(raw, bool):
                raise KernelError(f"字段「{label}」必须是数字，收到 {raw!r}")
            if isinstance(raw, (int, float)):
                num = raw
            else:
                text = str(raw).strip()
                try:
                    num = int(text) if text.lstrip("+-").isdigit() else float(text)
                except ValueError:
                    raise KernelError(f"字段「{label}」必须是数字，收到 {raw!r}")
            if "min" in field and field["min"] is not None and num < field["min"]:
                raise KernelError(f"字段「{label}」不能小于最小值 {field['min']}（当前 {num}）")
            if "max" in field and field["max"] is not None and num > field["max"]:
                raise KernelError(f"字段「{label}」不能大于最大值 {field['max']}（当前 {num}）")
            out[key] = num
        elif ftype == "select":
            matched = _match_option(field.get("options") or [], raw)
            if matched is _NO_MATCH:
                raise KernelError(f"字段「{label}」的值 {raw!r} 不在可选范围内")
            out[key] = matched
        elif ftype == "multi_select":
            items = raw if isinstance(raw, (list, tuple)) else [raw]
            vals = []
            for it in items:
                m = _match_option(field.get("options") or [], it)
                if m is _NO_MATCH:
                    raise KernelError(f"字段「{label}」的值 {it!r} 不在可选范围内")
                vals.append(m)
            out[key] = vals
        elif ftype == "checkbox":
            if isinstance(raw, str):
                out[key] = raw.strip().lower() in ("true", "1", "yes", "on", "y", "是")
            else:
                out[key] = bool(raw)
        elif ftype in ("text", "textarea"):
            out[key] = str(raw)
        else:
            out[key] = copy.deepcopy(raw)
    return out


_NO_MATCH = object()


def _match_option(options: list, raw):
    for o in options:
        v = o.get("value")
        if raw == v or str(raw) == str(v):
            return v
    return _NO_MATCH


# ---------------------------------------------------------------- FormDraft

def _default_value(field: dict):
    if "default" in field:
        return copy.deepcopy(field["default"])
    t = field.get("type")
    if t == "multi_select":
        return []
    if t == "checkbox":
        return False
    return ""


class FormDraft:
    """单次 form 检查点的可变草稿：跟踪表单字段当前值与非表单 extras。"""

    def __init__(self, checkpoint_id: str, schema: dict, base_values: dict | None = None):
        self.checkpoint_id = str(checkpoint_id or "")
        self.schema = schema
        base = dict(base_values or {})
        self.base_values = copy.deepcopy(base)
        keys = form_field_keys(schema)
        self.extras = {k: copy.deepcopy(v) for k, v in base.items() if k not in keys}
        self.values = {}
        for field, _ in iter_schema_fields(schema):
            k = field["key"]
            self.values[k] = copy.deepcopy(base[k]) if k in base else _default_value(field)

    def apply_import(self, imported: dict, notes=None, source_name: str = "") -> dict:
        """并入导入值：表单内键更新 `values`（覆盖草稿当前值），表单外键进 `extras`。

        导入阶段不做硬校验（允许用户稍后提交前在界面上修正）；返回实时刷新载荷。
        """
        patch = {}
        for k, v in (imported or {}).items():
            if v is None:
                continue
            patch[k] = copy.deepcopy(v)
            if k in self.values:
                self.values[k] = copy.deepcopy(v)
            else:
                self.extras[k] = copy.deepcopy(v)
        return {
            "ok": True,
            "patch": patch,
            "values": copy.deepcopy(self.values),
            "notes": [str(n) for n in (notes or [])],
            "source_name": str(source_name or ""),
        }

    def merge_submit(self, submitted: dict) -> dict:
        """提交合并规则：`extras` ⊕ 用户提交的已声明表单字段（用户值优先，未知键忽略）。"""
        keys = form_field_keys(self.schema)
        merged = copy.deepcopy(self.extras)
        for k, v in (submitted or {}).items():
            if k in keys:
                merged[k] = v
        return merged

    def to_dict(self) -> dict:
        return self.snapshot()

    def snapshot(self) -> dict:
        return {
            "checkpoint_id": self.checkpoint_id,
            "schema": copy.deepcopy(self.schema),
            "values": copy.deepcopy(self.values),
            "extras": copy.deepcopy(self.extras),
            "base_values": copy.deepcopy(self.base_values),
        }


# ---------------------------------------------------------------- AST 字面量解析

_BIN_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod, ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg, ast.Not: operator.not_}


def _literal_eval(node, names: dict):
    """安全递归求值 AST 字面量表达式（绝不调用 eval/exec）。"""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id in names:
            return names[node.id]
        raise ValueError(f"未知变量 {node.id}")
    if isinstance(node, ast.List):
        return [_literal_eval(e, names) for e in node.elts]
    if isinstance(node, ast.Tuple):
        return tuple(_literal_eval(e, names) for e in node.elts)
    if isinstance(node, ast.Set):
        return [_literal_eval(e, names) for e in node.elts]   # 集合转列表便于 JSON 序列化
    if isinstance(node, ast.Dict):
        out = {}
        for k, v in zip(node.keys, node.values):
            if k is None:
                raise ValueError("不支持 ** 展开")
            out[_literal_eval(k, names)] = _literal_eval(v, names)
        return out
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_literal_eval(node.operand, names))
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        a = _literal_eval(node.left, names)
        b = _literal_eval(node.right, names)
        if type(node.op) is ast.Pow and isinstance(a, (int, float)) and isinstance(b, (int, float)) and abs(b) > 10000:
            raise ValueError("指数过大，拒绝计算")
        return _BIN_OPS[type(node.op)](a, b)
    raise ValueError(f"不支持的表达式 {type(node).__name__}")


def parse_literal_assignments(text: str) -> tuple[dict, list[str]]:
    """解析 `NAME = <literal>` 赋值文本，返回 `(values_dict, notes_list)`。

    支持字面量、四则运算、正负号、已解析变量引用、列表/元组/集合/字典与简单元组解包。
    非赋值语句与无法静态求值的行记入 notes 并跳过，绝不执行任何代码。
    """
    text = str(text or "")
    values: dict = {}
    notes: list[str] = []

    try:
        tree = ast.parse(text, mode="exec")
        stmts = tree.body
    except SyntaxError as e:
        notes.append(f"整体语法解析失败（第 {e.lineno} 行：{e.msg}），已改为逐行尝试解析")
        stmts = []
        for lineno, line in enumerate(text.splitlines(), 1):
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            try:
                stmts.extend(ast.parse(s, mode="exec").body)
            except SyntaxError as se:
                notes.append(f"跳过第 {lineno} 行（语法错误：{se.msg}）：{s[:60]}")

    for node in stmts:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) \
                and isinstance(node.value.value, str):
            continue  # 文档字符串忽略
        if isinstance(node, ast.Assign):
            targets = node.targets
            if len(targets) != 1:
                notes.append(f"跳过第 {node.lineno} 行多目标赋值：{ast.unparse(node)[:80]}")
                continue
            target = targets[0]
            try:
                val = _literal_eval(node.value, values)
            except Exception as exc:
                notes.append(f"跳过第 {node.lineno} 行赋值（{exc}）：{ast.unparse(node)[:80]}")
                continue
            if isinstance(target, ast.Name):
                values[target.id] = val
            elif isinstance(target, (ast.Tuple, ast.List)) and isinstance(val, (tuple, list)) \
                    and len(target.elts) == len(val) \
                    and all(isinstance(el, ast.Name) for el in target.elts):
                for el, item in zip(target.elts, val):
                    values[el.id] = item
            else:
                notes.append(f"跳过第 {node.lineno} 行非简单变量赋值：{ast.unparse(target)[:40]}")
            continue
        # AnnAssign（如 x: int = 3）也支持
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) \
                and node.value is not None:
            try:
                values[node.target.id] = _literal_eval(node.value, values)
            except Exception as exc:
                notes.append(f"跳过第 {node.lineno} 行类型标注赋值（{exc}）：{ast.unparse(node)[:80]}")
            continue
        try:
            preview = ast.unparse(node)
        except Exception:
            preview = type(node).__name__
        preview = " ".join(preview.split())
        notes.append(f"跳过非赋值语句（第 {getattr(node, 'lineno', 0)} 行，不会执行）：{preview[:80]}")

    return values, notes


# ---------------------------------------------------------------- run_form

def run_form(io, form=None, base: dict | None = None, prompt: str = "") -> dict:
    """任务侧参数表单入口：装载并校验 schema -> 挂起 form 检查点 -> 返回提交 dict。"""
    ctx = io._ctx
    base_d = dict(base or {})
    if form is None:
        pkg_dir = Path(io.task_dir() or ctx.task_dir or ".")
        form_rel = str(getattr(ctx, "form_path", None) or "form.py")
        fpath = Path(form_rel)
        if not fpath.is_absolute():
            fpath = pkg_dir / fpath
        form = load_module(fpath)
    schema_fn = getattr(form, "schema", None)
    if not callable(schema_fn):
        raise KernelError("任务 form 模块必须导出 schema(base) 函数")
    schema = validate_form_schema(schema_fn(base_d))
    resp = io.checkpoint(prompt or schema.get("title") or "参数表单",
                         mode="form", form_schema=schema, base_values=base_d)
    if isinstance(resp, dict):
        if "value" in resp and isinstance(resp.get("value"), dict):
            return resp["value"]
        if "value" not in resp:
            return resp
        v = resp.get("value")
        return dict(v) if isinstance(v, dict) else {}
    return {}
