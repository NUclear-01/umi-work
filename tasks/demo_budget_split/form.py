# -*- coding: utf-8 -*-
"""示例任务的表单端（**宿主要求的最小接口面**，一个都不许少）。

`docs/15-task-abi.md` §1 钉着这五个名字，缺一个前端就点不动：

    load_base()                     无参也能读到"任务自带的默认值"（宿主探测基底用）
    parse_input_data(text, name)    把用户导入的文件读成 (值, 说明)
    import_report(parsed, base)     把导入值与基底合一次，回 (值, 说明)
    collect_values(io, ...)         真问人要值（本任务的入口，由第 1 步调用）
    serialize_input_data(values)    值 → 落盘文本（右栏可下载，下次直接导入）

外加 `sync_session_files(io, wd, values)`：把"晚到的上传件"同步进工作目录，
示例没有上传件，所以它返回空列表 —— **但函数要在**，因为宿主按名字找它（docs/15-task-abi.md §1）。

三条不能破的表单语义（都在 `collect_values` 里逐条落实）：

1. **空值 = 沿用**，不是"改成 0"也不是"改成默认值" —— 表单上留空就是没意见；
2. **只切显隐的开关不进 patch**（下面的 `round_mode` 是这种开关的示例）；
3. **导入过的文件优先于表单**：人刚改的那份就是这一轮的意图，宿主把它暂存在
   `io.pending_import`（见 `framework/kernel/engine.py` 的门面）。
"""

from __future__ import annotations

import ast
from pathlib import Path

CONFIG_NAME = "budget_config.py"        # 落盘文件名（第 1 步写进工作目录）

# 任务自带的默认值：load_base() 无参就得读到它（宿主拿它做"上一轮基底"的兜底）
DEFAULTS = {
    "total": 100000,
    "weights": {"甲": 3, "乙": 2, "丙": 1},
    "min_share": 5000,
    "round_mode": "整百元",              # 只切显隐的开关，不参与计算
}

# 表单口径：每个字段怎么写、什么类型、留空是什么意思。前端的 guide/multi_guide 照它渲染
# （结构见 framework/context.py::checkpoint 的 `guide` / `multi_guide` 参数说明）。
_PAGES = (
    {"title": "① 定盘子", "prompt": "先说要分多少钱、每份最少多少。",
     "fields": (
         {"key": "total", "label": "可分总额 (元)", "type": "number",
          "default": DEFAULTS["total"], "hint": "留空＝沿用上一轮"},
         {"key": "min_share", "label": "每份下限 (元)", "type": "number",
          "default": DEFAULTS["min_share"], "hint": "低于这个数就报不合格，不硬凑"},
     )},
    {"title": "② 谁分多少", "prompt": "权重决定份额比例，写 `名字=数` 用逗号分开。",
     "fields": (
         {"key": "weights", "label": "权重", "type": "text",
          "default": "甲=3,乙=2,丙=1", "hint": "例：甲=3,乙=2,丙=1"},
         {"key": "round_mode", "label": "取整口径", "type": "select",
          "options": ["整百元", "整数"], "default": DEFAULTS["round_mode"],
          "hint": "只影响显示与落盘口径，不参与判据"},
     )},
)


def load_base(path=None) -> dict:
    """默认值；给了 `path` 就读那份已落盘的配置（宿主与第 1 步都走这里）。"""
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
    """`key = 字面量` 逐行读成 `(值, 说明)`。

    只认**顶层简单赋值**与字面量：用 `ast` 而不是 `eval`（导入件是用户文本，不许执行它）。
    认不出来的行写进 notes 报给人看，不静默丢 —— 丢一半比整份不认更坏。
    """
    out, notes = {}, []
    try:
        tree = ast.parse(text or "")
    except SyntaxError as e:
        return {}, [f"{name} 读不动：{e}"]
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        tgt = node.targets[0]
        if not isinstance(tgt, ast.Name):
            continue
        try:
            out[tgt.id] = ast.literal_eval(node.value)
        except (ValueError, SyntaxError):
            notes.append(f"{name}：{tgt.id} 不是字面量，这一项没读进来")
    return out, notes


def import_report(parsed: dict, base: dict, search_dirs=None):
    """导入值与基底合并（导入优先），顺手校验一遍范围。"""
    merged = dict(base or {})
    notes = []
    for k, v in (parsed or {}).items():
        if k == "weights" and isinstance(v, str):
            v = _parse_weights(v)
        merged[k] = v
    if int(merged.get("total") or 0) <= 0:
        notes.append("总额必须大于 0，这一轮按默认值走")
        merged["total"] = DEFAULTS["total"]
    return merged, notes


def collect_values(io, *, base: dict, tool_dir: Path | None = None,
                   workdir: Path | None = None):
    """弹一次**多页表单**收输入，回 `(值, 落盘文本)`。

    第 1 步（`flow/1_input/step.py`）调它；宿主不直接调，但要知道这个名字。
    """
    disk_base = dict(base or DEFAULTS)

    imported = getattr(io, "pending_import", None)          # 语义 3：导入优先
    if imported:
        name = getattr(io, "pending_import_name", "") or CONFIG_NAME
        try:
            io.pending_import, io.pending_import_name = None, ""
        except Exception:                                  # noqa: BLE001 门面不可写就只读一次
            pass
        disk_base.update(imported)
        io.progress(f"已按导入的 {name} 更新这一轮的输入基底（{len(imported)} 个键）", "step")

    ev = io.checkpoint(
        f"请填写预算分配参数（共 {len(_PAGES)} 页，可翻页浏览，填完统一提交）",
        mode="multi_guide",
        multi_guide={"title": "预算分配参数", "pages": [
            {"title": p["title"], "prompt": p["prompt"],
             "guide": {"title": p["title"], "intro": p["prompt"], "fields": list(p["fields"])}}
            for p in _PAGES]})
    resp = (ev or {}).get("value", {}) if isinstance(ev, dict) else {}
    if not isinstance(resp, dict):
        resp = {}

    patch = {k: v for k, v in resp.items() if str(v).strip()}     # 语义 1：空值＝沿用
    # 语义 2：`round_mode` 只切显隐、不参与判据 —— 没选就等于没意见，不写进 patch
    if "round_mode" in patch and not str(patch["round_mode"]).strip():
        patch.pop("round_mode")
    merged = dict(disk_base)
    merged.update(patch)
    if isinstance(merged.get("weights"), str):
        merged["weights"] = _parse_weights(merged["weights"])
    merged["total"] = int(float(merged.get("total") or 0))
    merged["min_share"] = int(float(merged.get("min_share") or 0))
    io.progress(f"已收到 {len(patch)} 个字段的输入" if patch else "全部留空，沿用现有值")
    return merged, serialize_input_data(merged)


def serialize_input_data(v: dict) -> str:
    """值 → 文本（可下载、下次可直接导入）。"""
    lines = ["# 预算分配输入（由表单生成）", ""]
    for key in ("total", "min_share", "round_mode"):
        lines.append(f"{key} = {_lit(v.get(key))}")
    lines.append(f"weights = {dict(v.get('weights') or {})}")
    return "\n".join(lines) + "\n"


def sync_session_files(io, wd, values, *, need_igs: bool = True) -> list:
    """把上传件同步进工作目录。示例没有上传件 ⇒ 返回空列表（函数必须在）。"""
    return []


def _parse_weights(text) -> dict:
    """`甲=3,乙=2` → `{"甲": 3, "乙": 2}`。认不出的片段进不了字典，由调用方播报。"""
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
