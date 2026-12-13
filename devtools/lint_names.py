# -*- coding: utf-8 -*-
"""没装 linter 时的自查器：**未定义名字 + 路径字面量**。

为什么要自己写一个：
    `import` 阶段只跑模块顶层，函数体里的 `NameError`（改名没改全、帮手没定义）
    要等那一步真的执行才炸 —— 这类问题必须提前到测试里发现。
    这里做 AST 级的静态检查，把这类问题提前到测试里。

两条检查：
    1. **未定义名字**：函数体里 load 了、但在"模块全局 ∪ 内置 ∪ 局部"里都找不到的名字；
    2. **路径字面量**：`load_file(...)` / `load_sibling(...)` / `load_module(...)` /
       `refs.resolve_*` 里写的相对路径，解析后的目标必须**真的存在**。
"""

from __future__ import annotations

import ast
import builtins
import dataclasses
import pathlib
import sys

BUILTINS = set(dir(builtins)) | {
    "__file__", "__name__", "__doc__", "__package__", "__spec__", "__loader__",
}

# 有 rom x import * 的模块没法静态判断（名字来自运行时），整模块跳过未定义检查。
# 这类文件都是原样搬来的工程脚本，本来就不是我们维护的。
def _has_star_import(tree) -> bool:
    return any(isinstance(n, ast.ImportFrom) and any(a.name == "*" for a in n.names)
               for n in ast.walk(tree))


def _module_globals(tree: ast.Module) -> set:
    """模块顶层定义的名字（含 import、def、class、赋值、for 目标、with as）。"""
    names: set = set()

    def add_target(node):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, (ast.Tuple, ast.List)):
            for e in node.elts:
                add_target(e)
        elif isinstance(node, ast.Starred):
            add_target(node.value)

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Import):
            for a in node.names:
                names.add((a.asname or a.name).split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            for a in node.names:
                names.add(a.asname or a.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                add_target(t)
        elif isinstance(node, ast.AnnAssign) and node.target is not None:
            add_target(node.target)
        elif isinstance(node, ast.AugAssign):
            add_target(node.target)
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            add_target(node.target)
        elif isinstance(node, ast.withitem) and node.optional_vars is not None:
            add_target(node.optional_vars)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
        elif isinstance(node, ast.comprehension):
            add_target(node.target)
        elif isinstance(node, ast.arg):
            names.add(node.arg)
    return names


def _scope_names(fn: ast.AST) -> set:
    """函数/模块作用域里"被赋值过"的名字（含 global/nonlocal 声明）。"""
    names: set = set()
    for node in ast.walk(fn):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(node.name)
            for a in node.args.args + node.args.kwonlyargs:
                names.add(a.arg)
            if node.args.vararg:
                names.add(node.args.vararg.arg)
            if node.args.kwarg:
                names.add(node.args.kwarg.arg)
        elif isinstance(node, ast.Lambda):
            for a in node.args.args:
                names.add(a.arg)
        elif isinstance(node, ast.arg):
            names.add(node.arg)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names.add(node.id)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
        elif isinstance(node, ast.Global):
            names.update(node.names)
        elif isinstance(node, ast.Nonlocal):
            names.update(node.names)
    return names


def undefined_names(path: pathlib.Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    if _has_star_import(tree):
        return []                      # 名字来自 import *，静态看不出来
    globals_ = _module_globals(tree)
    bad: list[str] = []

    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        local = _scope_names(fn)
        for node in ast.walk(fn):
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                if node.id not in local and node.id not in globals_ and node.id not in BUILTINS:
                    bad.append(f"{path.name}:{node.lineno}: 未定义名字 {node.id!r}")
    return bad


def bad_path_literals(path: pathlib.Path) -> list[str]:
    """`load_file(x, "a/b.py")` 这类调用的相对路径必须解析得到。"""
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    lines = src.splitlines()
    bad: list[str] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fname = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
        if fname not in ("load_file", "load_sibling", "load_module", "resolve_attr",
                         "resolve_callable", "specific"):
            continue
        args = [a for a in node.args]
        if len(args) < 2 or not isinstance(args[1], ast.Constant) or not isinstance(args[1].value, str):
            continue
        rel = args[1].value
        if "/" not in rel and "\\" not in rel:
            continue
        near = args[0]
        where = None
        if isinstance(near, ast.Name) and near.id == "__file__":
            where = path
        elif isinstance(near, ast.Call) and getattr(near.func, "id", "") == "Path":
            if near.args and isinstance(near.args[0], ast.Name) and near.args[0].id == "__file__":
                where = path
        if where is None:
            continue
        target = (where.resolve().parent / rel).resolve()
        if not target.exists():
            bad.append(f"{path.name}:{node.lineno}: 路径不存在 {rel!r} → {target}")
    return bad


# ---------------------------------------------------------------- 门面属性检查
#
# 三类"改名就炸"的地方，都发生在函数体里，import 阶段看不出来：
#     io.<x>   —— StepIO 的门面（progress/deliver/require/...）
#     h.<x>    —— 本任务的 Handle（workdir/worker/outputs/...）
#     ctx.<x>  —— TaskContext（checkpoint/progress/ask_number/...）


def _public(obj) -> set:
    names = set()
    for n in dir(obj):
        if n.startswith("_"):
            continue
        names.add(n)
    for n in getattr(obj, "__slots__", ()) or ():
        names.add(n)
    # dataclass 的字段只在实例上，`dir(类)` 里看不见（EnvBase 的 workdir/pkg_dir/
    # uploads_dir… 就是这么被漏掉的）——它们是门面的一部分，必须算进白名单。
    if dataclasses.is_dataclass(obj):
        for f in dataclasses.fields(obj):
            if not f.name.startswith("_"):
                names.add(f.name)
    return names


def _env_attrs(base: pathlib.Path) -> set:
    """任务自己的 `env` 对象有哪些属性：静态扫 env.py 的类体（不 import）。

    每个任务的 env 是自己定义的（3_confirm 的 confirmed、demo 的 trace…），
    所以这份白名单必须按任务包算，不能写死某一个任务的类。

    调用方给的是仓库根（`_allowed`），env.py 在 `tasks/<包>/` 下——只 glob 一层会
    一个都找不到，白名单静默变空，于是 `env.outputs` / `env.worker` 这些真存在的
    属性全被判"不存在"，而这条检查对任务专有属性等于没在跑。
    """
    if (base / "env.py").is_file():
        files = [base / "env.py"]                 # 直接叫到某个任务包
    else:
        files = sorted(base.glob("*/env.py")) + sorted(base.glob("tasks/*/env.py"))
    names: set = set()
    for p in files:
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except Exception:                    # noqa: BLE001 坏文件交给别的检查
            continue
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            for st in node.body:
                if isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name):
                    names.add(st.target.id)
                elif isinstance(st, ast.Assign):
                    for t in st.targets:
                        if isinstance(t, ast.Name):
                            names.add(t.id)
                elif isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    names.add(st.name)
    return names


def _allowed(repo_root: pathlib.Path) -> dict:
    root = str(pathlib.Path(__file__).resolve().parents[1])
    if root not in sys.path:
        sys.path.insert(0, root)          # 让 tasks.* 可 import（门面检查要用真类）

    from framework.kernel.engine import StepIO
    from framework.context import TaskContext
    from framework.kernel.env import EnvBase
    # `env` 的白名单 = 任务自己 env.py 里那层包装 **并上** EnvBase 真类。
    # 少了后半截就会出现："task.yaml 不写 env:（docs/15 §3 明说此时收到 EnvBase 本身），
    # 于是 step 里 `env.workdir` / `env.pkg_dir` 全报『不存在（可用：base…）』"——
    # 照文档写出来的任务被自己的 lint 判死，而 registry.discover() 跑得好好的。
    return {
        "io": _public(StepIO),
        "env": _env_attrs(pathlib.Path(repo_root).resolve()) | _public(EnvBase) | {"base"},
        "ctx": _public(TaskContext),
    }


def _scope_bindings(node: ast.AST) -> tuple[set, set]:
    """这个作用域绑定了哪些名字：`(参数名, 其它绑定名)`。

    参数名可能就是门面本身（`def run(io, env)`），必须照样检查；
    其它绑定（`import io`、`ctx = mp.get_context(...)`、内层 `for io in ...`）说明这个名字
    在这一层被换掉了，再拿门面白名单去卡它就是误报。
    """
    params: set = set()
    bound: set = set()
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        a = node.args
        for arg in (list(a.posonlyargs) + list(a.args) + list(a.kwonlyargs)
                    + [x for x in (a.vararg, a.kwarg) if x]):
            params.add(arg.arg)
    for child in ast.iter_child_nodes(node):
        for sub in ast.walk(child):
            if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                bound.add(sub.name)          # 内层定义的名字属于本作用域
                if sub is not child:
                    break
            elif isinstance(sub, (ast.Import, ast.ImportFrom)):
                for al in sub.names:
                    bound.add(al.asname or al.name.split(".")[0])
            elif isinstance(sub, ast.Global):
                bound.update(sub.names)
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for sub in ast.walk(child):
            if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
                bound.add(sub.id)
            elif isinstance(sub, ast.NamedExpr) and isinstance(sub.target, ast.Name):
                bound.add(sub.target.id)
            elif isinstance(sub, ast.ExceptHandler) and sub.name:
                bound.add(sub.name)
    return params, bound


def bad_facade_attrs(path: pathlib.Path, allowed: dict) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    bad = []

    def attr_obj_is_facade(node: ast.Attribute, scopes: list) -> bool:
        """这个名字在当前作用域链上到底是门面（参数）还是被换掉了（导入/赋值）。"""
        obj = node.value.id
        for params, bound in reversed(scopes):
            if obj in bound:
                return False               # 这一层把它绑成了别的东西：不是门面
            if obj in params:
                return True                # 就是 `run(io, env)` 那类参数：照常检查
        return True                        # 没找到绑定：维持原有严格度，照样检查

    def walk(node: ast.AST, scopes: list):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                             ast.Lambda)):
            scopes = scopes + [_scope_bindings(node)]
        if (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load)
                and isinstance(node.value, ast.Name) and node.value.id in allowed
                and attr_obj_is_facade(node, scopes)
                and node.attr not in allowed[node.value.id]):
            bad.append(f"{path.name}:{node.lineno}: {node.value.id}.{node.attr} 不存在"
                       f"（可用：{', '.join(sorted(allowed[node.value.id])[:6])}…）")
        for child in ast.iter_child_nodes(node):
            walk(child, scopes)

    walk(tree, [])
    return bad


def check_tree(base: pathlib.Path, *, skip=("__pycache__", "legacy", "toolchain", "data")) -> dict:
    undef, paths = [], []
    allowed = {}
    try:
        allowed = _allowed(base)
    except Exception as e:                 # noqa: BLE001 没有宿主环境就跳过门面检查
        print(f"  （门面检查跳过：{type(e).__name__}: {e}）")
    for p in sorted(base.rglob("*.py")):
        if any(s in p.parts for s in skip):
            continue
        try:
            undef += undefined_names(p)
            paths += bad_path_literals(p)
            if allowed:
                paths += bad_facade_attrs(p, allowed)
        except SyntaxError as e:
            undef.append(f"{p.name}:{e.lineno}: 语法错误 {e.msg}")
    return {"undefined": undef, "paths": paths}


def _default_roots() -> list[str]:
    """默认把整个 `tasks/` 都查一遍：任务包 + 框架运行时。

    写死某几个包名的话，换个包就没人查了。`_`/`.` 开头的目录（归档、模板）跳过。
    """
    roots = ["framework/kernel", "framework/llm_node.py", "framework/contract.py",
             "framework/context.py", "framework/timing.py"]
    tasks = pathlib.Path("tasks")
    if tasks.is_dir():
        for d in sorted(tasks.iterdir()):
            if d.is_dir() and not d.name.startswith((".", "_")) and d.name != "kernel":
                roots.append(f"tasks/{d.name}")
    return roots


def main(argv: list[str]) -> int:
    roots = [pathlib.Path(a) for a in (argv[1:] or _default_roots())]
    total = 0
    for root in roots:
        if not root.exists():
            print(f"  跳过（不存在）{root}")
            continue
        rep = check_tree(root) if root.is_dir() else {
            "undefined": undefined_names(root), "paths": bad_path_literals(root)}
        if rep["undefined"] or rep["paths"]:
            print(f"\n== {root} ==")
            for line in rep["undefined"] + rep["paths"]:
                print("  ", line)
        total += len(rep["undefined"]) + len(rep["paths"])
    print(f"\n共 {total} 处问题")
    return 1 if total else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))