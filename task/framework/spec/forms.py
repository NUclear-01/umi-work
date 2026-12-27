# -*- coding: utf-8 -*-
"""任务参数表单（`form.py`）装载、schema 校验与导入文件解析入口。

只有在这里被显式调用时才 import 任务 `form.py`（注册/发现阶段绝不加载它）。
"""

from __future__ import annotations

from pathlib import Path

from .model import KernelError
from .refs import load_module
from ..runtime.forms import parse_literal_assignments, validate_form_schema

__all__ = ["load_form_module", "load_task_form", "load_form_schema", "parse_task_form_import"]


def load_form_module(task_entry: dict):
    """按任务条目 `pkg_dir` 与 `form_path` 装载任务 `form.py` 模块对象。"""
    entry = task_entry or {}
    pkg = entry.get("pkg_dir")
    if not pkg:
        raise KernelError("任务条目缺少 pkg_dir，无法装载表单模块")
    rel = entry.get("form_path") or entry.get("form")
    if not rel:
        # 未显式声明 form 时，若任务包根下存在约定 form.py 也可使用
        default_f = Path(pkg) / "form.py"
        if not default_f.is_file():
            raise KernelError(f"任务 {entry.get('id')!r} 未声明 form 且没有默认 form.py")
        rel = "form.py"
    p = Path(str(rel))
    fpath = p if p.is_absolute() else Path(pkg) / p
    if not fpath.is_file():
        raise KernelError(f"表单文件不存在：{fpath}")
    return load_module(fpath)


def load_task_form(task_def) -> object | None:
    """兼容辅助：装载失败返回 None。"""
    try:
        return load_form_module(task_def or {})
    except Exception:                        # noqa: BLE001
        return None


def load_form_schema(task_entry: dict, base: dict | None = None) -> dict:
    """调用任务 `form.py` 的 `schema(base)` 并校验归一后返回。"""
    mod = load_form_module(task_entry)
    fn = getattr(mod, "schema", None)
    if not callable(fn):
        raise KernelError(f"任务 {task_entry.get('id')!r} 的 form 模块未导出 schema(base)")
    raw = fn(base or {})
    return validate_form_schema(raw)


def parse_task_form_import(task_entry: dict, filename: str, text: str) -> tuple[dict, list[str]]:
    """解析导入的参数文件为 `(values_dict, notes)`。

    任务 `form.py` 实现 `parse_import(text, filename)` 时优先调用（签名兼容单参
    `parse_import(text)` 的情况），归一返回形状；否则回退框架 AST 字面量解析。
    """
    mod = load_form_module(task_entry)
    fn = getattr(mod, "parse_import", None)
    if callable(fn):
        try:
            raw = fn(text, filename)
        except TypeError:
            raw = fn(text)
        if isinstance(raw, tuple) and len(raw) == 2:
            vals, notes = raw
            return dict(vals or {}), [str(n) for n in (notes or [])]
        if isinstance(raw, dict):
            return dict(raw), []
        raise KernelError(f"任务 {task_entry.get('id')!r} 的 parse_import 返回值形状不合法"
                          f"（期望 (dict, list) 或 dict，收到 {type(raw).__name__}）")
    return parse_literal_assignments(text)
