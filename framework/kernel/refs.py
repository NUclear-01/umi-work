# framework/kernel/refs.py
"""步骤凭依物的引用解析：代码、提示词、工具表、技能都按"从 base_dir 起的相对路径"声明。

为什么要这一层
--------------
步骤的行为不该散落在任务的指导文件里等人去翻。声明式流程里每一步只写**引用**：

    Step("读输入", code="flow/1_read/step.py:run", console=True)
    AgentSpec(prompt="flow/2_decide/prompt.md",
              tools="flow/2_decide/tool/llm_tools.py:make_tools",
              skills=("flow/2_decide/skill/manual.md",))

本模块负责把这种字符串变成真东西，并让"写错路径"在**声明期**就报出来（而不是跑到
第 5 步才 FileNotFoundError）。两种形态：

    路径.py:函数      相对 base_dir 解析（任务内核目录），适合"每一步一个文件夹"
    包.模块:函数      普通 import（任务自己的内核模块）

路径里的文件按需 import，用 (路径, mtime) 缓存模块：改代码不用重启服务。
"""
from __future__ import annotations

import importlib
import importlib.util
import re
import sys
from pathlib import Path

from .spec import KernelError

__all__ = ["looks_like_path", "looks_like_callable_ref", "read_text",
           "resolve_callable", "check_ref", "load_module", "load_sibling"]

_CACHE: dict = {}          # str(path) -> (mtime, module)
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")


def looks_like_path(ref) -> bool:
    """这条引用是不是文件路径（而不是模块名或内联文本）。"""
    s = str(ref or "")
    return ("/" in s or "\\" in s or s.endswith((".md", ".txt", ".py")))


def looks_like_callable_ref(ref) -> bool:
    """这条字符串像不像函数引用（"路径.py:函数" / "包.模块:函数"），而不是一段提示词。"""
    s = str(ref or "")
    if ":" not in s:
        return False
    head = s.rpartition(":")[0].strip()
    return bool(head) and (looks_like_path(head) or bool(_IDENT.match(head)))


def _abs(ref, base_dir) -> Path:
    p = Path(str(ref))
    return p if p.is_absolute() else Path(base_dir) / p


def read_text(ref, base_dir, *, what="文件") -> str:
    """读文本引用。不像路径的字符串原样返回（允许把提示词内联写在流程里）。"""
    if not looks_like_path(ref):
        return str(ref or "")
    p = _abs(ref, base_dir)
    if not p.is_file():
        raise KernelError(f"找不到{what}：{p}（声明写的是 {str(ref)!r}，基准目录 {base_dir}）")
    try:
        return p.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as e:
        raise KernelError(f"{what}不是 UTF-8：{p}（{e}）")


def _load_file_module(path: Path):
    key = str(path)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        raise KernelError(f"步骤模块读不到：{path}")
    hit = _CACHE.get(key)
    if hit and hit[0] == mtime:
        return hit[1]
    name = "_task_step_" + path.stem + "_" + str(abs(hash(key)) % (10 ** 8))
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise KernelError(f"无法加载步骤模块：{path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    _CACHE[key] = (mtime, mod)
    return mod


def load_module(path, base_dir=""):
    """按文件路径加载模块（同一文件 mtime 不变就复用）。"""
    p = _abs(path, base_dir)
    if not p.is_file():
        raise KernelError(f"模块文件不存在：{p}")
    return _load_file_module(p)


def load_sibling(step_file, rel):
    """加载"与 step.py 同一步文件夹"里的实现模块（如 step.py 旁边的 tool/xxx.py）。

    步骤文件夹名（`1_input`、`2_rates` …）不是合法 Python 包名，所以不能 `from .tool import`
    —— 统一按路径加载。传 `__file__` 进来，路径就与工作目录无关：

        _tool = load_sibling(__file__, "tool/chain_flow.py")
    """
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
    if looks_like_path(head):
        path = _abs(head, base_dir)
        if not path.is_file():
            raise KernelError(f"{what}的文件不存在：{path}（声明写的是 {head!r}）")
        return _load_file_module(path), attr, head
    try:
        mod = importlib.import_module(head)
    except Exception as e:              # noqa: BLE001 报清楚是谁找不到
        raise KernelError(f"{what}的模块 import 失败：{head}（{type(e).__name__}: {e}）")
    return mod, attr, head


def resolve_callable(ref, base_dir, *, what="函数") -> object:
    """把 "路径.py:函数" 或 "包.模块:函数" 解析成可调用对象。"""
    mod, attr, head = _resolve_head(ref, base_dir, what)
    fn = getattr(mod, attr, None)
    if not callable(fn):
        raise KernelError(f"{what}：{head} 里没有可调用的 {attr!r}")
    return fn


def resolve_attr(ref, base_dir, *, what="对象"):
    """解析任意属性（契约 Record、常量、callable 都行）。"""
    mod, attr, head = _resolve_head(ref, base_dir, what)
    if not hasattr(mod, attr):
        raise KernelError(f"{what}：{head} 里没有 {attr!r}")
    return getattr(mod, attr)


def check_ref(ref, base_dir, *, what="文件") -> None:
    """声明期校验（只查路径形态；模块形态留到 import 时）。找不到就报。"""
    s = str(ref or "")
    if not s or not looks_like_path(s):
        return
    p = _abs(s, base_dir)
    if not p.is_file():
        raise KernelError(f"找不到{what}：{p}（声明写的是 {s!r}）")