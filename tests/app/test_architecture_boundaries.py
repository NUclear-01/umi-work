"""三层解耦与公开门面守门测试：用 AST 与公开面检查强制对齐设计理念，不 import 任务模块。"""

from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tests.support import REPO_ROOT, TASK_ROOT, ensure_repo_path  # noqa: E402

FW_DIR = TASK_ROOT / "framework"
TASKS_DIR = TASK_ROOT / "tasks"
CHAT_DIR = REPO_ROOT / "chat"
HOST_DIR = REPO_ROOT / "host"

REQUIRED_API_EXPORTS = {
    "Record", "Field", "Number", "Integer", "Choice", "KEEP", "ContractViolation", "ScoreCard",
    "KernelError", "StepFailed", "StepInputMissing", "NotDelivered", "TaskStopped",
    "LLMUnavailable", "VariantError",
    "StepIO", "EnvBase", "StepDecl", "ToolSpec", "NodeSpec", "openai_tool_schema", "Ports",
    "load_sibling", "tool_python", "run_form", "parse_literal_assignments",
    "configure_ports", "get_ports", "discover_tasks", "get_task", "catalog", "task_manifest",
    "prepare_environment", "build_workflow", "RunHandle", "load_form_schema",
    "parse_task_form_import", "resolve_status_tracker",
}

STEP_IO_PUBLIC_WHITELIST = {
    "task_dir", "session_dir", "outputs_dir", "data_dir",
    "require", "get", "put", "raw",
    "complete", "decl", "flow", "progress",
    "deliver", "collect_products", "program", "console",
    "ask", "ask_form", "ask_number", "checkpoint", "check_stop",
}

FORBIDDEN_FW_ROOT_FILES = {"config.py", "settings.py", "pyenv.py", "paths.py", "testing.py"}
FORBIDDEN_FW_DIRS = {"ports", "authoring", "store"}


def _py_files(root: Path):
    if not root.is_dir():
        return []
    return [p for p in sorted(root.rglob("*.py")) if "__pycache__" not in p.parts]


def _docstring_nodes(tree: ast.Module) -> set[int]:
    ids = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr):
            v = body[0].value
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                ids.add(id(v))
    return ids


def _imports(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                yield node, a.name
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                yield node, node.module
                for a in node.names:
                    yield node, f"{node.module}.{a.name}"


class FrameworkBoundaryTests(unittest.TestCase):
    def test_framework_directory_clean(self):
        present_root = {p.name for p in FW_DIR.iterdir()}
        for bad in FORBIDDEN_FW_ROOT_FILES | FORBIDDEN_FW_DIRS:
            self.assertNotIn(bad, present_root, f"框架目录不应再保留 {bad}")
        for rel in ("runtime/relay.py", "runtime/store.py", "ports/__init__.py"):
            self.assertFalse((FW_DIR / rel).exists(), f"应已删除 {rel}")
        for rel in ("api.py", "ports.py", "paradigms/__init__.py", "paradigms/confirm.py",
                    "runtime/engine.py", "runtime/forms.py", "runtime/context.py", "spec/load.py"):
            self.assertTrue((FW_DIR / rel).is_file(), f"缺少框架契约文件 {rel}")

    def test_framework_imports_and_vocabulary_clean(self):
        files = _py_files(FW_DIR)
        self.assertGreater(len(files), 10)
        bad_imports, bad_strings, bad_attrs = [], [], []
        for p in files:
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
            doc_ids = _docstring_nodes(tree)
            rel = p.relative_to(REPO_ROOT).as_posix()
            for node, name in _imports(tree):
                root = name.split(".")[0]
                if root in ("host", "chat", "tasks"):
                    bad_imports.append(f"{rel}:{node.lineno} {name}")
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_ids:
                    s = node.value.lower()
                    for token in ("settings.local.json", "settings.json", "zwcad", "cad_python",
                                  "sessions_root", "pythonocc", "occ.core"):
                        if token in s:
                            bad_strings.append(f"{rel}:{node.lineno} 含 {token}")
                elif isinstance(node, ast.Name):
                    if node.id in ("TaskContext", "cad_python", "pending_import"):
                        bad_attrs.append(f"{rel}:{node.lineno} 标识符 {node.id}")
                elif isinstance(node, ast.Attribute):
                    if node.attr in ("TaskContext", "cad_python", "pending_import", "zwcad"):
                        bad_attrs.append(f"{rel}:{node.lineno} 属性 .{node.attr}")
                elif isinstance(node, ast.ClassDef) and node.name == "TaskContext":
                    bad_attrs.append(f"{rel}:{node.lineno} 定义了胖 TaskContext")
        self.assertEqual(bad_imports, [], f"框架反向 import 应用层或任务层：{bad_imports[:10]}")
        self.assertEqual(bad_strings, [], f"框架含配置路径或行业专属词：{bad_strings[:10]}")
        self.assertEqual(bad_attrs, [], f"框架含已废除概念：{bad_attrs[:10]}")

    def test_framework_public_api_complete_and_stepio_whitelist(self):
        ensure_repo_path()
        from framework import api as fw

        missing = sorted(REQUIRED_API_EXPORTS - set(fw.__all__))
        self.assertEqual(missing, [], f"framework.api 缺少导出：{missing}")
        for name in ("TaskContext", "RunContext", "cad_python"):
            self.assertNotIn(name, fw.__all__)
        self.assertFalse(hasattr(fw, "cad_python"))
        public_step_io = {n for n in dir(fw.StepIO) if not n.startswith("_")}
        self.assertEqual(public_step_io, STEP_IO_PUBLIC_WHITELIST,
                         f"StepIO 公开白名单偏差：多出 {public_step_io - STEP_IO_PUBLIC_WHITELIST}，"
                         f"缺少 {STEP_IO_PUBLIC_WHITELIST - public_step_io}")


class TaskBoundaryTests(unittest.TestCase):
    def test_task_packages_exist(self):
        expected = {"demo_budget_split", "demo_hello_gate", "demo_panel_review"}
        dirs = {p.name for p in TASKS_DIR.iterdir() if p.is_dir() and not p.name.startswith("__")}
        self.assertEqual(dirs, expected)

    def test_task_root_layout_only_contract_and_flow(self):
        allowed_root = {"task.yaml", "form.py", "env.py", "flow", "__pycache__", "README.md", "README"}
        for pkg in sorted(p for p in TASKS_DIR.iterdir() if p.is_dir() and not p.name.startswith("__")):
            extras = [p.name for p in pkg.iterdir() if p.name not in allowed_root]
            self.assertEqual(extras, [], f"{pkg.name} 根目录存在非契约目录/文件：{extras}")

    def test_task_imports_and_private_access(self):
        bad = []
        for p in _py_files(TASKS_DIR):
            rel_to_tasks = p.relative_to(TASKS_DIR)
            task_id = rel_to_tasks.parts[0]
            rel = p.relative_to(REPO_ROOT).as_posix()
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
            for node, name in _imports(tree):
                parts = name.split(".")
                root = parts[0]
                if root in ("host", "chat"):
                    bad.append(f"{rel}:{node.lineno} import 应用层 {name}")
                elif root == "framework":
                    if name not in ("framework.api",) and not (isinstance(node, ast.ImportFrom) and node.module == "framework" and all(a.name == "api" for a in node.names)):
                        if not name.startswith("framework.api."):
                            bad.append(f"{rel}:{node.lineno} 绕过 framework.api 门面：{name}")
                elif root == "tasks" and len(parts) > 1 and parts[1] != task_id:
                    bad.append(f"{rel}:{node.lineno} 跨任务 import：{name}")
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                    if node.value.id == "io" and node.attr.startswith("_"):
                        bad.append(f"{rel}:{node.lineno} 任务访问 io 私有件 io.{node.attr}")
                if p.name in ("step.py", "form.py") and isinstance(node, ast.Call):
                    fn = node.func
                    fname = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
                    if fname in ("exec_module", "exec", "eval"):
                        bad.append(f"{rel}:{node.lineno} 主进程 {p.name} 禁止调用 {fname} 执行上传代码")
        self.assertEqual(bad, [], "\n".join(bad[:20]))


class ChatAndHostBoundaryTests(unittest.TestCase):
    def test_chat_does_not_import_framework_or_tasks(self):
        bad = []
        local_stems = {p.stem for p in CHAT_DIR.glob("*.py")} - {"__init__"}
        bare_local = []
        for p in _py_files(CHAT_DIR):
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
            rel = p.relative_to(REPO_ROOT).as_posix()
            for node, name in _imports(tree):
                root = name.split(".")[0]
                if root in ("framework", "tasks"):
                    bad.append(f"{rel}:{node.lineno} {name}")
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    if node.module in local_stems:
                        bare_local.append(f"{rel}:{node.lineno} from {node.module} import ...（应改为 chat.{node.module}）")
                elif isinstance(node, ast.Import):
                    for a in node.names:
                        if a.name in local_stems:
                            bare_local.append(f"{rel}:{node.lineno} import {a.name}（应改为 import chat.{a.name}）")
        self.assertEqual(bad, [], f"chat 依赖 task 侧模块：{bad}")
        self.assertEqual(bare_local, [], f"chat 存在裸导入：{bare_local}")

    def test_host_does_not_directly_import_task_packages(self):
        bad = []
        for p in _py_files(HOST_DIR):
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
            for node, name in _imports(tree):
                if name == "tasks" or name.startswith("tasks."):
                    bad.append(f"{p.relative_to(REPO_ROOT).as_posix()}:{node.lineno} {name}")
        self.assertEqual(bad, [], f"宿主直接 import 了任务包（应走 framework.api 装载）：{bad}")

    def test_legacy_files_removed(self):
        self.assertFalse((TASK_ROOT / "tests").exists(), "旧 task/tests 目录应已删除")
        self.assertFalse((TASK_ROOT / "devtools").exists(), "旧 task/devtools 目录应已删除")
        self.assertFalse((HOST_DIR / "agent_api.py").exists(), "旧 host/agent_api.py 应已删除")
        self.assertFalse((CHAT_DIR / "skills" / "task_mcp.md").exists(), "旧 task_mcp.md 应已删除")
        for stale in ("stub-inventory.json", "static-inventory.json"):
            self.assertFalse((TASK_ROOT / "docs" / stale).exists(), f"旧清单 {stale} 应已删除")


if __name__ == "__main__":
    unittest.main()
