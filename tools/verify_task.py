"""任务包自检工具：不启动服务，静态校验目录契约、范式模板、槽位引用与三层边界。

用法：
    python -X utf8 tools/verify_task.py                # 检查全部任务包
    python -X utf8 tools/verify_task.py demo_hello_gate  # 只检查指定任务
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(ROOT / "task")):
    if p not in sys.path:
        sys.path.insert(0, p)


def _ast_export_names(py: Path) -> tuple[set[str], set[str]]:
    funcs, assigns = set(), set()
    tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            funcs.add(node.name)
        elif isinstance(node, ast.ClassDef):
            funcs.add(node.name)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    assigns.add(t.id)
    return funcs, assigns


def verify_package(pkg: Path) -> list[str]:
    problems: list[str] = []
    pkg = Path(pkg)

    for name in ("domain", "runtime", "internal_lib", "res"):
        if (pkg / name).exists():
            problems.append(f"根目录不应再有顶层目录 {name}/（共享代码放 flow/_shared/）")
    for p in pkg.iterdir():
        if p.name not in {"task.yaml", "form.py", "env.py", "flow", "__pycache__"} and not p.name.startswith("README"):
            problems.append(f"根目录存在非契约项：{p.name}")

    for py in sorted(pkg.rglob("*.py")):
        if "__pycache__" in py.parts:
            continue
        try:
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
        except SyntaxError as e:
            problems.append(f"{py.relative_to(pkg)} 语法错误：{e}")
            continue
        rel = py.relative_to(pkg).as_posix()
        for node in ast.walk(tree):
            mod_names = []
            if isinstance(node, ast.Import):
                mod_names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                mod_names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
            for name in mod_names:
                root = name.split(".")[0]
                if root in ("host", "chat"):
                    problems.append(f"{rel}:{node.lineno} 任务层禁止 import 应用层：{name}")
                elif root == "framework":
                    is_api = name == "framework.api" or (
                        isinstance(node, ast.ImportFrom) and node.module == "framework"
                        and all(a.name == "api" for a in node.names)
                    ) or name.startswith("framework.api.")
                    if not is_api:
                        problems.append(f"{rel}:{node.lineno} 只准 import framework.api，不准摸内部子模块：{name}")
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                if node.value.id == "io" and node.attr.startswith("_"):
                    problems.append(f"{rel}:{node.lineno} 禁止访问 io 私有件 io.{node.attr}")
            if py.name in ("step.py", "form.py") and isinstance(node, ast.Call):
                fn = node.func
                fname = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
                if fname in ("exec_module", "exec", "eval"):
                    problems.append(f"{rel}:{node.lineno} {py.name} 禁止调用 {fname} 执行上传代码")

    from framework.spec.load import load_steps, verify_folder_template
    try:
        spec = load_steps(pkg / "flow")
    except Exception as e:
        return problems + [f"load_steps 失败：{type(e).__name__}: {e}"]
    rows = spec.get("steps") if isinstance(spec, dict) else getattr(spec, "steps", spec)
    rows = list(rows or [])
    declared_dirs = set()
    for row in rows:
        info = row if isinstance(row, dict) else getattr(row, "__dict__", {})
        d = info.get("folder")
        if d:
            declared_dirs.add(str(d))
        for err in verify_folder_template(pkg / "flow", info):
            problems.append(f"步骤 {info.get('name') or d} 模板问题：{err}")

    flow_dir = pkg / "flow"
    for child in sorted(flow_dir.iterdir()):
        if child.name in ("steps.yaml", "__pycache__") or child.name.startswith("_"):
            continue
        if child.is_dir() and child.name not in declared_dirs:
            problems.append(f"孤儿步骤目录未在 steps.yaml 声明：flow/{child.name}")
    return problems


def main(argv: list[str]) -> int:
    tasks_root = ROOT / "task" / "tasks"
    wanted = set(argv)
    pkgs = sorted(p for p in tasks_root.iterdir() if p.is_dir() and (p / "task.yaml").is_file())
    if wanted:
        pkgs = [p for p in pkgs if p.name in wanted]
        missing = wanted - {p.name for p in pkgs}
        for m in sorted(missing):
            print(f"找不到任务包：{m}", file=sys.stderr)
        if missing:
            return 2

    from framework import api as fw
    tasks_map, load_errors = fw.discover_tasks(force=True)
    bad_total = 0
    for pkg in pkgs:
        errs = list(verify_package(pkg))
        if pkg.name not in tasks_map:
            errs.append(f"registry 未收录：{load_errors.get(pkg.name, '未知原因')}")
        if errs:
            bad_total += len(errs)
            print(f"[FAIL] {pkg.name}（{len(errs)} 项）")
            for e in errs:
                print("   -", e)
        else:
            print(f"[OK] {pkg.name}")
    return 1 if bad_total else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
