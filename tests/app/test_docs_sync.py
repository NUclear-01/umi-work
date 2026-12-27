"""文档与代码/测试同步守门：测试清单唯一真值 docs/04-testing.md、引用路径真实、task.yaml 键合法。"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import yaml

from tests.support import REPO_ROOT, TASK_ROOT

REQUIRED_DOCS = [
    "README.md",
    "docs/01-design-philosophy.md",
    "docs/02-application-architecture.md",
    "docs/03-project-status.md",
    "docs/04-testing.md",
    "task/docs/01-framework-architecture.md",
    "task/docs/02-task-authoring.md",
]

TASK_YAML_KEYS = {"id", "name", "description", "flow", "workdir", "form",
                  "tags", "env", "variants", "inputs", "status"}


def _backtick_tokens(text: str):
    return re.findall(r"`([^`\n]+)`", text)


class DocsSyncTests(unittest.TestCase):
    def test_required_docs_exist_and_non_trivial(self):
        for rel in REQUIRED_DOCS:
            p = REPO_ROOT / rel
            self.assertTrue(p.is_file(), f"缺少文档 {rel}")
            self.assertGreater(len(p.read_text(encoding="utf-8")), 800, f"{rel} 内容过短或为空")

    def test_testing_doc_lists_exactly_disk_tests(self):
        doc = (REPO_ROOT / "docs" / "04-testing.md").read_text(encoding="utf-8")
        disk_py = sorted(
            p.relative_to(REPO_ROOT).as_posix()
            for p in (REPO_ROOT / "tests").rglob("test_*.py")
        )
        disk_mjs = sorted(
            p.relative_to(REPO_ROOT).as_posix()
            for p in (REPO_ROOT / "tests" / "frontend").glob("*.test.mjs")
        ) if (REPO_ROOT / "tests" / "frontend").is_dir() else []
        listed_test_paths = set(re.findall(r"`((?:tests/)[A-Za-z0-9_/.-]+\.(?:py|mjs))`", doc))
        listed_test_files = {p for p in listed_test_paths if Path(p).name.startswith("test_") or p.endswith(".test.mjs")}

        self.assertEqual(sorted(listed_test_files - set(disk_py) - set(disk_mjs)), [],
                         "04-testing.md 提到了磁盘上不存在的测试文件")
        self.assertEqual(sorted((set(disk_py) | set(disk_mjs)) - listed_test_files), [],
                         "存在未在 04-testing.md 中登记说明的测试文件")

    def test_docs_reference_real_module_files(self):
        bad = []
        md_files = list((REPO_ROOT / "docs").glob("*.md")) + list((TASK_ROOT / "docs").glob("*.md"))
        pattern = re.compile(r"^(?:host|chat|task/framework)/(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_]+\.py$")
        for md in md_files:
            for tok in _backtick_tokens(md.read_text(encoding="utf-8")):
                tok = tok.strip()
                if pattern.match(tok) and not (REPO_ROOT / tok).is_file():
                    bad.append(f"{md.relative_to(REPO_ROOT).as_posix()} -> {tok}")
        self.assertEqual(bad, [], f"文档引用了不存在的模块文件：{bad}")

    def test_no_stale_architecture_paths_in_docs(self):
        banned = ("task/kernel/", "scaffold.py", "framework/config.py 读取")
        hits = []
        for md in list((REPO_ROOT / "docs").glob("*.md")) + list((TASK_ROOT / "docs").glob("*.md")):
            text = md.read_text(encoding="utf-8")
            for b in banned:
                if b in text:
                    hits.append(f"{md.name}: {b}")
        self.assertEqual(hits, [])

    def test_all_task_yamls_valid_keys_and_declared_files(self):
        tasks_dir = TASK_ROOT / "tasks"
        pkgs = sorted(p for p in tasks_dir.iterdir() if p.is_dir() and not p.name.startswith("__"))
        self.assertEqual(len(pkgs), 3)
        for pkg in pkgs:
            data = yaml.safe_load((pkg / "task.yaml").read_text(encoding="utf-8"))
            self.assertIsInstance(data, dict)
            extra = set(data) - TASK_YAML_KEYS
            self.assertEqual(extra, set(), f"{pkg.name}/task.yaml 非法键：{extra}")
            self.assertEqual(data.get("id"), pkg.name)
            form = data.get("form")
            if form:
                self.assertTrue((pkg / str(form)).is_file(), f"{pkg.name} form 文件不存在")
            for key in ("env", "status"):
                val = str(data.get(key) or "")
                if val:
                    rel = val.split(":", 1)[0]
                    self.assertTrue((pkg / rel).is_file(), f"{pkg.name} {key} 文件不存在：{rel}")


if __name__ == "__main__":
    unittest.main()
