# -*- coding: utf-8 -*-
"""引用解析：把 `"路径.py:名字"` / `"相对文件.md"` 等声明解析为实际文件、模块属性或文本。

加载期校验（`check_ref` / `check_export`）只用 `ast.parse` 读源码符号表，绝不 import 或 exec；
只有运行到该步骤真正调用槽位时才走 `load_module`（按路径 + mtime 缓存模块对象）。
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import re
import sys
from pathlib import Path

from .model import KernelError

__all__ = [
    "looks_like_path", "looks_like_callable_ref", "read_text",
    "resolve_callable", "resolve_attr", "check_ref", "check_export",
    "load_module", "load_sibling", "module_symbols", "step_slot_ref",
]

_CACHE: dict = {}          # str(resolved_path) -> (mtime_ns, module)
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")


def looks_like_path(ref) -> bool:
    s = str(ref or "")
    return ("/" in s or "\\" in s or s.endswith((".md", ".txt", ".py")))


def looks_like_callable_ref(ref) -> bool:
    s = str(ref or "")
    if ":" not in s:
        return False
    head = s.rpartition(":")[0].strip()
    return bool(head) and (looks_like_path(head) or bool(_IDENT.match(head)))


def _abs(ref, base_dir) -> Path:
    p = Path(str(ref))
    return p if p.is_absolute() else Path(base_dir) / p


def read_text(ref, base_dir, *, what="文件") -> str:
    if not looks_like_path(ref):
        return str(ref or "")
    p = _abs(ref, base_dir)
    if not p.is_file():
        raise KernelError(f"找不到{what}：{p}（声明写的是 {str(ref)!r}，基准目录 {base_dir}）")
    try:
        return p.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as e:
        raise KernelError(f"{what}不是 UTF-8：{p}（{e}）")


def module_symbols(path) -> dict:
    """AST 读取模块顶层符号表（不执行模块）：返回 functions / classes / assigns / names。"""
    p = Path(path)
    if not p.is_file():
        raise KernelError(f"模块文件不存在：{p}")
    try:
        tree = ast.parse(p.read_text(encoding="utf-8-sig"), filename=str(p))
    except SyntaxError as e:
        raise KernelError(f"{p} 语法错误（第 {e.lineno} 行）：{e.msg}")
    functions, classes, assigns = set(), set(), set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            functions.add(node.name)
        elif isinstance(node, ast.ClassDef):
            classes.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    assigns.add(t.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            assigns.add(node.target.id)
    return {
        "functions": functions, "classes": classes, "assigns": assigns,
        "names": functions | classes | assigns,
    }


def _split_file_ref(ref: str) -> tuple[str, str]:
    s = str(ref or "").strip()
    if ":" in s:
        head, _, attr = s.rpartition(":")
        return head.strip(), attr.strip()
    return s, ""


def check_ref(ref, base_dir, *, what="文件") -> Path:
    """声明期文件存在性校验（支持带 `:attr` 后缀的引用；模块名引用不在此校验）。"""
    s = str(ref or "").strip()
    head, _ = _split_file_ref(s)
    if not head or (not looks_like_path(s) and not head.endswith(".py")):
        return None
    p = _abs(head, base_dir)
    if not p.is_file():
        raise KernelError(f"找不到{what}：{p}（声明写的是 {s!r}）")
    return p


def check_export(ref, base_dir, *, what="槽位", require_function: bool = False) -> Path:
    """加载期校验 `"路径.py:属性"` 文件存在且 AST 中存在该导出名字（不执行模块）。"""
    s = str(ref or "").strip()
    head, attr = _split_file_ref(s)
    p = _abs(head, base_dir)
    if not p.is_file():
        raise KernelError(f"{what}的文件不存在：{p}（声明写的是 {s!r}）")
    if not attr:
        return p
    syms = module_symbols(p)
    pool = syms["functions"] if require_function else syms["names"]
    if attr not in pool:
        kind = "函数" if require_function else "导出对象"
        avail = sorted(pool) or ["无"]
        raise KernelError(f"{what}：{p} 里没有{kind} {attr!r}（现有：{'、'.join(avail)}）")
    return p


def _load_file_module(path: Path):
    try:
        st = path.stat()
        stamp = (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        raise KernelError(f"步骤模块读不到：{path}")
    key = str(path.resolve())
    hit = _CACHE.get(key)
    if hit and hit[0] == stamp:
        return hit[1]
    name = "_task_step_" + re.sub(r"\W", "_", path.stem) + "_" + str(abs(hash(key)) % (10 ** 8))
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise KernelError(f"无法加载步骤模块：{path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception as e:
        sys.modules.pop(name, None)
        raise KernelError(f"装载模块失败 {path}：{type(e).__name__}: {e}") from e
    _CACHE[key] = (stamp, mod)
    return mod


def load_module(path, base_dir=""):
    """按文件路径加载模块（仅运行期调用；同一文件 mtime 不变就复用）。"""
    p = _abs(path, base_dir)
    if not p.is_file():
        raise KernelError(f"模块文件不存在：{p}")
    return _load_file_module(p)


def load_sibling(step_file, rel):
    """装载本任务包内与当前文件相邻/相对路径的 Python 模块（处理 mtime 缓存）。"""
    base = Path(str(step_file)).resolve().parent
    return load_module(base / rel)


def _resolve_head(ref, base_dir, what):
    s = str(ref or "")
    if ":" not in s:
        raise KernelError(
            f"{what}引用必须写成 '路径.py:名字' 或 '包.模块:名字'，收到 {s!r}")
    head, _, attr = s.rpartition(":")
    head, attr = head.strip(), attr.strip()
    if not head or not attr:
        raise KernelError(f"{what}引用写错了：{s!r}")
    if looks_like_path(head) or head.endswith(".py"):
        path = _abs(head, base_dir)
        if not path.is_file():
            raise KernelError(f"{what}的文件不存在：{path}（声明写的是 {head!r}）")
        return _load_file_module(path), attr, head
    try:
        mod = importlib.import_module(head)
    except Exception as e:              # noqa: BLE001
        raise KernelError(f"{what}的模块 import 失败：{head}（{type(e).__name__}: {e}）")
    return mod, attr, head


def resolve_callable(ref, base_dir, *, what="函数"):
    mod, attr, head = _resolve_head(ref, base_dir, what)
    fn = getattr(mod, attr, None)
    if not callable(fn):
        raise KernelError(f"{what}：{head} 里没有可调用的 {attr!r}")
    return fn


def resolve_attr(ref, base_dir, *, what="对象"):
    mod, attr, head = _resolve_head(ref, base_dir, what)
    if not hasattr(mod, attr):
        raise KernelError(f"{what}：{head} 里没有 {attr!r}")
    return getattr(mod, attr)


def step_slot_ref(ref, flow_dir, folder_name, *, default_rel="", default_attr="",
                  what="槽位") -> str | None:
    """把步骤槽位引用归一成相对 `flow_dir` 的 `"<folder>/<file>[:attr]"`，并锁死在步骤文件夹内。

    显式引用支持 `"contract.py:RECORD"`（相对步骤文件夹）与 `"2_agent/contract.py:RECORD"`
    （相对 flow_dir 但指向本步骤文件夹）；`../` 跳到兄弟目录或 `_shared` 一律拒绝。
    `ref` 为空且提供了 `default_rel` 且文件存在时，返回默认槽位的规范引用。
    """
    flow_dir = Path(flow_dir).resolve()
    folder_dir = (flow_dir / folder_name).resolve()
    raw = str(ref or "").strip()
    if not raw:
        if not default_rel:
            return None
        p = (folder_dir / default_rel).resolve()
        if not p.is_file():
            return None
        attr = default_attr
    else:
        head, sep, attr_part = raw.partition(":")
        head = head.strip().replace("\\", "/")
        attr = attr_part.strip() if sep else ""
        attr = attr or default_attr
        if not head:
            raise KernelError(f"{what}引用写错了：{raw!r}")
        while head.startswith("./"):
            head = head[2:]
        prefixes = (folder_name + "/", flow_dir.name + "/" + folder_name + "/")
        matched_prefix = next((pre for pre in prefixes if head.startswith(pre)), None)
        if matched_prefix is not None:
            p = (flow_dir / head).resolve()
        else:
            p = (folder_dir / head).resolve()
        if folder_dir not in p.parents:
            raise KernelError(
                f"{what}引用 {raw!r} 不能跳出步骤文件夹「{folder_name}」"
                f"（只允许引用本步骤文件夹内的文件）")
        if not p.is_file():
            raise KernelError(f"{what}的文件不存在：{p}（声明写的是 {raw!r}）")
    if not p.is_file():
        return None
    rel = f"{folder_name}/{p.relative_to(folder_dir).as_posix()}"
    return f"{rel}:{attr}" if attr else rel
