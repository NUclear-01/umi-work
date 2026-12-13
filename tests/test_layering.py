# -*- coding: utf-8 -*-
"""分层守门：把 docs/00 的表格变成可执行的断言。

零依赖（不 import 被测模块，只读源码），所以 CI 里最先跑、最先红。

覆盖范围：**`tasks/` 下的每一个任务包**（写死一个包名，换个包就等于没守）。
外加一条方向守门：框架（`framework/kernel/`、`tasks/*.py`）不许 import 任何任务包。

跑法：
    python -m pytest tests/test_layering.py -q
    python tests/test_layering.py          # 也可直跑，失败返回非零
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _support import task_packages  # noqa: E402

TASKS = ROOT / "tasks"
PACKAGES = task_packages()

# runtime 里不许出现的领域名词（命中即失败）。
# 不列包名本身，只列真正的领域词汇：任务作者往自己任务的 `domain/` 挪词时，
# 顺手把该任务的领域词加进来，机制层的"懂业务"就当场红。
# 这里是示例任务（预算分配 / 面板评审 / 迭代爬坡）的领域词。
DOMAIN_WORDS = ("预算", "费率", "分配", "评审", "面板", "评分", "峰值")

# domain 里不许出现的依赖 / 调用
FORBIDDEN_IMPORTS = {"ezdxf", "OCC", "shapely", "numpy", "scipy", "subprocess",
                     "framework/contract", "framework/llm_node", "framework/kernel"}
FORBIDDEN_CALLS = {"open", "exec", "eval", "compile"}

# 端口方法名是 domain 定的接口契约，允许出现在机制层实现里
# （示例任务的端口形状；换成自己的任务时把这组换成自己 domain/ports 的名字）
PORT_METHODS = ("split_rates", "allocate_plan", "review_scores",
                "peak_score", "budget_of", "initial_split")

# runtime 只许读 domain 的"声明/形状"，不许执行 domain 的"判据/决策"
DOMAIN_DECL_OK = {"model", "ports", "fields", "tables", "criteria", "tools",
                  "constraints", "upstream"}
DOMAIN_LOGIC_FORBIDDEN = {"judges", "decide", "report"}

# `runtime/legacy/` 是目录约定：从别处搬来的旧内核先落这里（本来就懂领域、
# 也自带计时），两个分层断言都把它排除；没有这个目录时等于不存在。
_LEGACY = ("legacy",)


def _py_files(base: Path):
    return [p for p in base.rglob("*.py")
            if "__pycache__" not in p.parts and not (set(p.parts) & set(_LEGACY))]


def _imports(tree: ast.AST) -> set[str]:
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.add(node.module)
    return out


def test_task_packages_are_discovered():
    """守门测试自己要有牙齿：一个包都没发现 = 断言全空 = 假绿。"""
    assert PACKAGES, f"在 {TASKS} 下没发现任何任务包（守门测试扫了个寂寞）"


def test_runtime_has_no_domain_words():
    bad = []
    for pkg in PACKAGES:
        for p in _py_files(pkg / "runtime"):
            text = p.read_text(encoding="utf-8")
            for m in PORT_METHODS:
                text = text.replace(m, "")
            for w in DOMAIN_WORDS:
                if w.lower() in text.lower():
                    bad.append(f"{p.relative_to(ROOT)}: 出现领域名词 {w!r}")
    assert not bad, "\n".join(bad)


def test_domain_is_pure():
    bad = []
    for pkg in PACKAGES:
        for p in _py_files(pkg / "domain"):
            tree = ast.parse(p.read_text(encoding="utf-8"))
            for mod in _imports(tree):
                root = mod.split(".")[0]
                if mod in FORBIDDEN_IMPORTS or root in {m.split(".")[0] for m in FORBIDDEN_IMPORTS}:
                    bad.append(f"{p.relative_to(ROOT)}: 非法 import {mod}")
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                        and node.func.id in FORBIDDEN_CALLS:
                    bad.append(f"{p.relative_to(ROOT)}:{node.lineno}: 非法调用 {node.func.id}()")
    assert not bad, "\n".join(bad)


def test_domain_has_no_mutable_module_state():
    """模块级只许 Final 常量；`X = {}` / `X = []` 这种跨调用状态一律不许。"""
    bad = []
    for pkg in PACKAGES:
        for p in _py_files(pkg / "domain"):
            if p.name == "__init__.py":
                continue
            src = p.read_text(encoding="utf-8")
            tree = ast.parse(src)
            for node in tree.body:
                if not isinstance(node, (ast.Assign, ast.AnnAssign)):
                    continue
                names = [t.id for t in getattr(node, "targets", []) if isinstance(t, ast.Name)]
                if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                    names = [node.target.id]
                if not names or any(n.startswith("__") for n in names):
                    continue
                seg = ast.get_source_segment(src, node) or ""
                if isinstance(node.value, (ast.Dict, ast.List, ast.Set)) \
                        and "Final" not in seg and "TypeAlias" not in seg:
                    bad.append(f"{p.relative_to(ROOT)}:{node.lineno}: 模块级可变状态（未标 Final）")
                elif "Final" not in seg and "TypeAlias" not in seg:
                    bad.append(f"{p.relative_to(ROOT)}:{node.lineno}: 模块级常量缺少 Final 标注")
    assert not bad, "\n".join(bad)


def test_only_worker_main_executes_domain_logic():
    """判据/决策/汇报只能被 worker 入口执行；其余机制文件只许读声明。"""
    bad = []
    for pkg in PACKAGES:
        root = pkg.name                       # 真包名，别写死（写死某个包名 ⇒ 正则恒不匹配）
        pat = re.compile(rf"tasks\.{re.escape(root)}\.domain"
                         rf"(?:\s+import\s+([\w,\s]+)|\.(\w+))")
        for p in _py_files(pkg / "runtime"):
            if p.name == "worker_main.py":
                continue                      # 唯一的跨层组装点
            src = p.read_text(encoding="utf-8")
            for m in pat.finditer(src):
                raw = (m.group(1) or m.group(2) or "").strip()
                # `from …domain import a, b as C` → a, b；`…domain.model import X` → model
                mods = [part.split()[0] for part in raw.split(",") if part.split()] \
                    if m.group(1) else [raw]
                for mod in mods:
                    mod = mod.strip()
                    if not mod or mod == "__init__":
                        continue
                    if mod in DOMAIN_LOGIC_FORBIDDEN:
                        bad.append(f"{p.relative_to(ROOT)}: 只允许 worker_main 执行 domain.{mod}")
                    elif mod not in DOMAIN_DECL_OK:
                        bad.append(f"{p.relative_to(ROOT)}: 未登记的 domain 子模块 domain.{mod}")
    assert not bad, "\n".join(bad)


def test_flow_steps_do_not_touch_cad_or_process():
    bad = []
    for pkg in PACKAGES:
        for p in _py_files(pkg / "flow"):
            if "toolchain" in p.parts or "data" in p.parts:
                continue                     # 原样搬来的工程脚本，本来就 import ezdxf/OCC
            tree = ast.parse(p.read_text(encoding="utf-8"))
            for mod in _imports(tree):
                if mod.split(".")[0] in ("ezdxf", "OCC", "shapely", "subprocess"):
                    bad.append(f"{p.relative_to(ROOT)}: step 不许直接 {mod}")
    assert not bad, "\n".join(bad)


def test_tool_is_self_contained():
    """工具链脚本不许 import 项目模块（它们在工作目录里按裸模块名跑）。"""
    bad = []
    for pkg in PACKAGES:
        for d in sorted((pkg / "flow").rglob("toolchain")):
            for p in _py_files(d):
                for mod in _imports(ast.parse(p.read_text(encoding="utf-8"))):
                    if mod == "tasks" or mod.startswith("tasks."):
                        bad.append(f"{p.relative_to(ROOT)}: 工具链不许 import 项目模块（{mod}）")
    assert not bad, "\n".join(bad)


# 框架层：顶层 framework/ 包（kernel + contract/llm_node/context/timing/registry/paths）
FRAMEWORK = ROOT / "framework"
FRAMEWORK_FILES = [p for p in sorted(FRAMEWORK.rglob("*.py")) if "__pycache__" not in p.parts]

# 宿主（应用层）模块：跑一条流程不该需要起后端
APP_LAYER = {"server", "action_agent", "tools", "mcp_tools", "zwcad_mcp", "app_main"}
# 已知耦合的例外，**精确到文件**。这张表为空：框架读配置只走 framework.settings，
# 宿主（server）在启动时注入 llm_config 的读法，框架不 import 应用层模块。
CONFIG_EXCEPTIONS: dict = {}


def test_framework_folder_exists_and_is_not_empty():
    assert FRAMEWORK.is_dir(), "没有 framework/ 目录（守门测试扫了个寂寞）"
    assert len(FRAMEWORK_FILES) >= 10, f"framework/ 只有 {len(FRAMEWORK_FILES)} 个文件？"


def test_framework_does_not_import_tasks():
    """依赖方向单向：**框架不许 import 任何任务包，也不许 import `tasks` 本身。**

    这是"框架文件夹 / 任务文件夹互不干扰"的可执行版本。唯一的桥是
    `framework/registry.py` 里的**动态** `importlib.import_module("tasks.<id>…")`
    —— 那是发现机制，不是依赖；静态 import 一律不许。
    """
    bad = []
    for p in FRAMEWORK_FILES:
        for mod in _imports(ast.parse(p.read_text(encoding="utf-8"))):
            if mod == "tasks" or mod.startswith("tasks."):
                bad.append(f"{p.relative_to(ROOT)}: 框架不许 import 任务侧（{mod}）")
    assert not bad, "\n".join(bad)


def test_tasks_does_not_import_the_app_layer():
    """反向也钉住：任务与框架都不许 import 宿主运行时（server / action_agent / tools / …）。

    否则"跑一条流程"就得起整个后端，测试与命令行都用不了。

    配置这条不许耦合：框架读配置只走 `framework/settings.py`（默认读
    settings.json），应用层（llm_config）的 env/默认值规则由宿主在启动时**注入**。
    """
    forbidden = APP_LAYER | set(CONFIG_EXCEPTIONS.get(FRAMEWORK / "llm_node.py", set()))
    bad = []
    for base in (TASKS, FRAMEWORK):
        for p in [x for x in sorted(base.rglob("*.py")) if "__pycache__" not in x.parts]:
            ok = CONFIG_EXCEPTIONS.get(p, set())
            for mod in _imports(ast.parse(p.read_text(encoding="utf-8"))):
                root = mod.split(".")[0]
                if root in forbidden and root not in ok:
                    bad.append(f"{p.relative_to(ROOT)}: 不许 import 宿主层（{mod}）")
    assert not bad, "\n".join(bad)


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as e:
                failed += 1
                print(f"FAIL {name}\n  {e}")
    print(f"\n{failed} failed")
    sys.exit(1 if failed else 0)
