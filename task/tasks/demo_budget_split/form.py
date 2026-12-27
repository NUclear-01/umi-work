# -*- coding: utf-8 -*-
"""预算分配示例的参数表单：`schema(base)` 声明多页表单，`parse_import` 安全解析导入文件。

运行时第 1 步通过 `framework.api.run_form(io)` 发起 `mode="form"` 检查点；
导入值由框架的 `FormDraft` 在服务端并入草稿（含表单外 extras），不再经过私有属性。
"""

from __future__ import annotations

from pathlib import Path

from framework.api import parse_literal_assignments, run_form

CONFIG_NAME = "budget_config.py"

DEFAULTS = {
    "total": 100000,
    "weights": {"甲": 3, "乙": 2, "丙": 1},
    "min_share": 5000,
    "round_mode": "整百元",
}

_PAGES = (
    {"id": "amount", "title": "① 定盘子", "intro": "先说要分多少钱、每份最少多少。",
     "fields": [
         {"key": "total", "label": "可分总额 (元)", "type": "number",
          "default": DEFAULTS["total"], "hint": "留空＝沿用上一轮"},
         {"key": "min_share", "label": "每份下限 (元)", "type": "number",
          "default": DEFAULTS["min_share"], "hint": "低于这个数就报不合格，不硬凑"},
     ]},
    {"id": "weights", "title": "② 谁分多少", "intro": "权重决定份额比例，写 `名字=数` 用逗号分开。",
     "fields": [
         {"key": "weights", "label": "权重", "type": "text",
          "default": "甲=3,乙=2,丙=1", "hint": "例：甲=3,乙=2,丙=1"},
         {"key": "round_mode", "label": "取整口径", "type": "select",
          "options": ["整百元", "整数"], "default": DEFAULTS["round_mode"],
          "hint": "只影响显示与落盘口径，不参与判据"},
     ]},
)


def schema(base: dict | None = None) -> dict:
    """导出 V3 表单 schema（两页向导，供 `run_form` 与宿主 `load_form_schema` 共用）。"""
    values = dict(DEFAULTS)
    values.update({k: v for k, v in (base or {}).items() if v is not None})
    pages = []
    for page in _PAGES:
        fields = []
        for f in page["fields"]:
            item = dict(f)
            if item["key"] == "weights":
                item["default"] = _weights_text(values.get("weights"))
            else:
                item["default"] = values.get(item["key"], item.get("default"))
            fields.append(item)
        pages.append({"id": page["id"], "title": page["title"],
                      "intro": page["intro"], "fields": fields})
    return {
        "title": "预算分配参数",
        "layout": "wizard",
        "import": {"accept": [".py"], "label": "导入 budget_config.py"},
        "submit_label": "提交预算参数",
        "pages": pages,
    }


def parse_import(text: str, filename: str = "") -> tuple[dict, list[str]]:
    """纯 AST 解析 `NAME = 字面量`，返回 `(表单值, notes)`，绝不执行导入文件。"""
    values, notes = parse_literal_assignments(text)
    out = {k: v for k, v in values.items() if k in {"total", "min_share", "weights", "round_mode"}}
    skipped = sorted(set(values) - set(out))
    if skipped:
        notes.append(f"忽略了非预算参数字段：{', '.join(skipped)}")
    if "weights" in out:
        out["weights"] = _weights_text(out["weights"])
    return out, notes


def load_base(path=None) -> dict:
    if path is None:
        return dict(DEFAULTS)
    p = Path(str(path))
    if not p.is_file():
        return dict(DEFAULTS)
    vals, _notes = parse_input_data(p.read_text(encoding="utf-8"), p.name)
    base = dict(DEFAULTS)
    base.update(vals)
    return base


def parse_input_data(text: str, name: str = CONFIG_NAME):
    vals, notes = parse_import(text, name)
    if vals.get("weights"):
        vals["weights"] = _parse_weights(vals["weights"])
    return vals, notes


def import_report(parsed: dict, base: dict, search_dirs=None):
    merged = dict(base or {})
    merged.update(parsed or {})
    if isinstance(merged.get("weights"), str):
        merged["weights"] = _parse_weights(merged["weights"])
    notes = []
    if int(merged.get("total") or 0) <= 0:
        notes.append("总额必须大于 0，这一轮按默认值走")
        merged["total"] = DEFAULTS["total"]
    return merged, notes


def collect_values(io, *, base: dict, tool_dir: Path | None = None,
                   workdir: Path | None = None) -> tuple[dict, str]:
    """用 `run_form` 弹两页表单收输入，回 `(合并后的磁盘值, input_data 文本)`。"""
    disk_base = dict(DEFAULTS)
    disk_base.update(base or {})
    form_base = dict(disk_base, weights=_weights_text(disk_base.get("weights")))
    resp = run_form(io, base=form_base, prompt="请填写预算分配参数（共 2 页，填完统一提交）")
    resp = resp if isinstance(resp, dict) else {}
    merged = dict(disk_base)
    for k in ("total", "min_share", "round_mode"):
        v = resp.get(k)
        if v is not None and str(v).strip() != "":
            merged[k] = v
    weights = resp.get("weights")
    if weights is not None and str(weights).strip():
        merged["weights"] = _parse_weights(weights)
    merged["total"] = int(float(merged.get("total") or 0))
    merged["min_share"] = int(float(merged.get("min_share") or 0))
    return merged, serialize_input_data(merged)


def serialize_input_data(v: dict) -> str:
    lines = ["# 预算分配输入（由表单生成）", ""]
    for key in ("total", "min_share", "round_mode"):
        lines.append(f"{key} = {_lit(v.get(key))}")
    lines.append(f"weights = {dict(v.get('weights') or {})}")
    return "\n".join(lines) + "\n"


def sync_session_files(io, wd, values, *, need_igs: bool = True) -> list:
    return []


def _weights_text(weights) -> str:
    if isinstance(weights, dict):
        return ",".join(f"{k}={v:g}" if isinstance(v, (int, float)) else f"{k}={v}"
                        for k, v in weights.items())
    return str(weights or "")


def _parse_weights(text) -> dict:
    if isinstance(text, dict):
        return {str(k): float(v) for k, v in text.items()}
    out = {}
    for frag in str(text or "").replace("，", ",").split(","):
        if "=" not in frag:
            continue
        k, _, raw = frag.partition("=")
        try:
            out[k.strip()] = float(raw)
        except ValueError:
            continue
    return out


def _lit(x):
    return x if isinstance(x, (int, float)) else repr(str(x or ""))
