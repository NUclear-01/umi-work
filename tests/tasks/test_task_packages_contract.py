"""示例任务包的契约与边界测试：纯声明装载、表单 schema 与变体装配。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "task"))

from framework import api as fw
from host.paths import inside_task_package

from tests.support import REPO_ROOT

EXPECTED_TASKS = {"demo_budget_split", "demo_hello_gate", "demo_panel_review"}
ALLOWED_TYPES = {"text", "number", "textarea", "select", "multi_select", "checkbox", "file", "table", "info", "custom"}


class DemoTaskPackagesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tasks_map, cls.errors = fw.discover_tasks(force=True)

    def test_all_demos_discovered_without_load_errors(self):
        self.assertEqual(self.errors, {}, f"任务包注册失败：{self.errors}")
        self.assertTrue(set(EXPECTED_TASKS) <= set(self.tasks_map), f"示例任务缺失：{sorted(self.tasks_map)}")
        stray = sorted(k for k in self.tasks_map if not k.startswith("demo_"))
        self.assertEqual(stray, [], f"默认任务目录里出现非示例任务：{stray}")

    def test_task_code_no_cross_session_scan_or_settings_read(self):
        bad = []
        for py in sorted((REPO_ROOT / "task" / "tasks").rglob("*.py")):
            if "__pycache__" in py.parts:
                continue
            text = py.read_text(encoding="utf-8")
            rel = py.relative_to(REPO_ROOT).as_posix()
            if "sessions_root" in text:
                bad.append(f"{rel} 含 sessions_root")
            if "settings.local.json" in text or '"settings.json"' in text or "'settings.json'" in text:
                bad.append(f"{rel} 含 settings.json 读取痕迹")
        self.assertEqual(bad, [], f"任务层不应扫描跨会话目录或自读配置文件：{bad}")

    def test_manifest_pure_projection(self):
        for tid in sorted(EXPECTED_TASKS):
            m = fw.task_manifest(tid)
            self.assertEqual(m["id"], tid)
            self.assertTrue(m.get("steps"), f"{tid} manifest 无步骤")

    def test_form_schemas_valid_and_images_exist(self):
        tid = "demo_budget_split"
        entry = fw.get_task(tid)
        schema = fw.load_form_schema(entry)
        self.assertTrue(schema.get("pages"))
        for page in schema["pages"]:
            imgs = []
            if page.get("intro_image"):
                imgs.append(page["intro_image"])
            fields = list(page.get("fields") or [])
            for sec in page.get("sections") or []:
                fields.extend(sec.get("fields") or [])
            for fld in fields:
                self.assertIn(fld["type"], ALLOWED_TYPES, f"{tid} 非法字段类型 {fld['type']}")
                if fld["type"] == "custom":
                    self.assertTrue(fld.get("widget"))
                if fld["type"] in ("select", "multi_select"):
                    self.assertTrue(fld.get("options"))
                fi = (fld.get("props") or {}).get("image")
                if isinstance(fi, str) and fi:
                    imgs.append(fi)
            for img in imgs:
                if img.startswith("/") or img.startswith("http"):
                    continue
                self.assertTrue(inside_task_package(tid, img).is_file(), f"{tid} 表单配图不存在：{img}")

    def test_panel_review_variants_tool_dir_inside_flow(self):
        for var in ("strict", "loose"):
            entry = fw.get_task("demo_panel_review", variant=var)
            self.assertIsNotNone(entry)
            td = Path(entry.get("tool_dir") or "")
            self.assertTrue(td.is_dir(), f"变体 {var} tool_dir 不存在：{td}")
            self.assertIn("flow", td.parts)
            fw.build_workflow(entry)


if __name__ == "__main__":
    unittest.main()
