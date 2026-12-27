"""表单 Schema、FormDraft 草稿合并与安全导入测试，以及 Ports 注入测试。"""

from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "task"))

from framework import api as fw
from framework.runtime.forms import validate_form_schema, validate_form_values

from tests.framework._util import write_task_pkg
from tests.support import temp_dir


def base_schema():
    return {
        "title": "测试表单",
        "layout": "flat",
        "pages": [{
            "title": "参数页",
            "columns": 2,
            "fields": [
                {"key": "n", "label": "数量", "type": "number", "default": 1, "min": 0, "max": 10, "required": True},
                {"key": "s", "label": "模式", "type": "select", "default": "a", "options": [{"value": "a", "label": "甲"}, {"value": "b", "label": "乙"}]},
                {"key": "txt", "label": "名称", "type": "text", "default": "初始"},
                {"key": "only_b", "label": "仅B显示", "type": "text", "required": True, "visible_when": {"key": "s", "equals": "b"}},
                {"key": "cust", "label": "自定义", "type": "custom", "widget": "my_widget", "props": {"color": "red"}},
            ],
        }],
    }


def wait_checkpoint(handle, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        cp = handle.pending_checkpoint
        if cp:
            return cp
        time.sleep(0.03)
    raise AssertionError("等待表单检查点超时")


class FormSchemaValidationTests(unittest.TestCase):
    def test_all_ten_types_accepted_and_custom_requires_widget(self):
        types = ("text", "number", "textarea", "select", "multi_select", "checkbox", "file", "table", "info", "custom")
        fields = []
        for i, t in enumerate(types):
            f = {"key": f"k{i}", "label": t, "type": t}
            if t in ("select", "multi_select"):
                f["options"] = ["a", "b"]
            if t == "custom":
                f["widget"] = "w_demo"
            fields.append(f)
        s = validate_form_schema({"title": "全类型", "layout": "wizard", "pages": [{"title": "p1", "fields": fields}]})
        self.assertEqual(len(s["pages"][0]["fields"]), 10)

        with self.assertRaises(Exception):
            bad = base_schema()
            bad["pages"][0]["fields"][-1] = {"key": "c", "type": "custom"}
            validate_form_schema(bad)
        with self.assertRaises(Exception):
            bad = base_schema()
            bad["pages"][0]["fields"][0]["type"] = "int"
            validate_form_schema(bad)
        with self.assertRaises(Exception):
            bad = base_schema()
            bad["pages"][0]["fields"][0]["visible_when"] = {"field": "s", "equals": "a"}
            validate_form_schema(bad)
        with self.assertRaises(Exception):
            bad = base_schema()
            bad["pages"][0]["fields"].append({"key": "n", "type": "text"})
            validate_form_schema(bad)
        with self.assertRaises(Exception):
            validate_form_schema({"title": "缺页", "fields": []})
        with self.assertRaises(Exception):
            bad = base_schema()
            bad["extra_top"] = 1
            validate_form_schema(bad)

    def test_validate_form_values_required_and_hidden(self):
        schema = validate_form_schema(base_schema())
        clean = validate_form_values(schema, {"n": 3, "s": "a", "txt": "x", "cust": 7})
        self.assertEqual(clean["n"], 3)
        self.assertNotIn("only_b", clean)
        # s=b 时 only_b 可见且必填 -> 校验失败
        with self.assertRaises(Exception):
            validate_form_values(schema, {"n": 3, "s": "b", "txt": "x"})
        with self.assertRaises(Exception):
            validate_form_values(schema, {"n": 99, "s": "a", "txt": "x"})


class LiteralAstSecurityTests(unittest.TestCase):
    def test_literal_assignments_and_malicious_rejected(self):
        with temp_dir() as td:
            marker = Path(td) / "pwned.txt"
            code = (
                "PROJECT_NO = 'H-01'\n"
                "A = 10 + 5\n"
                "B = A * 2\n"
                "C = [1, -2, 3.5]\n"
                "D = {'k': (True, None)}\n"
                f"EVIL = __import__('os').system(\"echo bad > {marker.as_posix()}\")\n"
                "LAM = (lambda: 1)()\n"
            )
            vals, notes = fw.parse_literal_assignments(code)
            self.assertEqual(vals.get("PROJECT_NO"), "H-01")
            self.assertEqual(vals.get("A"), 15)
            self.assertEqual(vals.get("B"), 30)
            self.assertEqual(vals.get("C"), [1, -2, 3.5])
            self.assertNotIn("EVIL", vals)
            self.assertNotIn("LAM", vals)
            self.assertFalse(marker.exists(), "危险代码被实际执行了！")
            self.assertTrue(notes, "无法静态求值的行应记入 notes")


class FormDraftIntegrationTests(unittest.TestCase):
    def test_import_merge_user_priority_extras_and_invalid_keeps_open(self):
        with temp_dir() as root:
            form_py = "def schema(base):\n    return " + repr(base_schema()) + "\n"
            step_py = (
                "from framework.api import run_form\n"
                "def run(io, env):\n"
                "    val = run_form(io, base={'txt': 'base_text'})\n"
                "    return {'result': val}\n"
            )
            steps = [{"name": "填表", "paradigm": "code", "folder": "1_f", "delivers": ["result"]}]
            self._run_real_case(root, form_py, step_py, steps)

    def _run_real_case(self, root, form_py, step_py, steps):
        pkg_entry = write_task_pkg(root / "real", "form_task", steps, task_extra={"form": "form.py"},
                                   files={"form.py": form_py, "flow/1_f/step.py": step_py})
        session = Path(root) / "real" / "sess"
        session.mkdir(parents=True, exist_ok=True)
        events = []
        wf = fw.build_workflow(pkg_entry)
        handle = fw.RunHandle(wf, session_dir=session, task_id="form_task",
                              pkg_dir=pkg_entry["pkg_dir"], flow_dir=pkg_entry["flow_dir"],
                              form_path=pkg_entry["form_path"], event_sink=lambda ev: events.append(dict(ev)))
        box = {}
        t = threading.Thread(target=lambda: box.setdefault("res", handle.run()), daemon=True)
        t.start()
        try:
            cp = wait_checkpoint(handle)
            self.assertEqual(cp["mode"], "form")
            cid = cp["checkpoint_id"]
            cp_events = [e for e in events if e["type"] == "checkpoint"]
            self.assertTrue(cp_events and cp_events[0].get("form_schema"))

            imp = handle.apply_form_import({"n": 5, "extra_key": "keep_me"}, ["导入备注"], source_name="input_data.py")
            self.assertTrue(imp["ok"], imp)
            drafts = [e for e in events if e["type"] == "form_draft"]
            self.assertTrue(drafts and drafts[-1].get("checkpoint_id") == cid)
            self.assertEqual(drafts[-1]["values"].get("n"), 5)

            # 非法提交（n=999 超过 max=10）→ 返回 False，worker 保持挂起，广播带 errors 的 form_draft
            ok_bad = handle.answer_checkpoint({"n": 999})
            self.assertFalse(ok_bad)
            time.sleep(0.15)
            self.assertIsNotNone(handle.pending_checkpoint, "校验失败后检查点应保持打开")
            self.assertTrue(any(e["type"] == "form_draft" and e.get("errors") for e in events))

            # 屏幕值优先（n=7 覆盖草稿 5），extras 保留
            ok_good = handle.answer_checkpoint({"n": 7, "txt": "user_wins"})
            self.assertTrue(ok_good)
            t.join(timeout=5)
            self.assertFalse(t.is_alive())
            res = box["res"]
            self.assertEqual(res["status"], "done", res)
            out = res["data"]["result"]
            self.assertEqual(out["n"], 7)
            self.assertEqual(out["extra_key"], "keep_me")
            self.assertEqual(out["txt"], "user_wins")
            self.assertEqual(out["s"], "a")
        finally:
            if t.is_alive():
                handle.request_stop()
                t.join(timeout=3)

    def test_draft_isolated_per_checkpoint_and_host_form_helpers(self):
        with temp_dir() as root:
            form_py = (
                "def schema(base):\n"
                "    return {'title': 't', 'layout': 'flat', 'pages': [{'title': 'p', 'fields': [{'key': 'v', 'type': 'text', 'default': 'd'}]}]}\n"
            )
            step_py = (
                "from framework.api import run_form\n"
                "def run(io, env):\n"
                "    a = run_form(io)\n"
                "    b = run_form(io)\n"
                "    return {'a': a, 'b': b}\n"
            )
            steps = [{"name": "两次表", "paradigm": "code", "folder": "1_f", "delivers": ["a", "b"]}]
            pkg_entry = write_task_pkg(root, "two_forms", steps, task_extra={"form": "form.py"},
                                       files={"form.py": form_py, "flow/1_f/step.py": step_py})
            self.assertTrue(pkg_entry["form_path"])
            schema = fw.load_form_schema(pkg_entry)
            self.assertEqual(schema["pages"][0]["fields"][0]["key"], "v")
            vals, notes = fw.parse_task_form_import(pkg_entry, "input_data.py", "v = 'from_py'\nextra = 12\n")
            self.assertEqual(vals["v"], "from_py")

            session = Path(root) / "sess"
            session.mkdir()
            wf = fw.build_workflow(pkg_entry)
            handle = fw.RunHandle(wf, session_dir=session, task_id="two_forms",
                                  pkg_dir=pkg_entry["pkg_dir"], flow_dir=pkg_entry["flow_dir"],
                                  form_path=pkg_entry["form_path"], event_sink=lambda ev: None)
            box = {}
            t = threading.Thread(target=lambda: box.setdefault("res", handle.run()), daemon=True)
            t.start()
            try:
                cp1 = wait_checkpoint(handle)
                handle.apply_form_import({"extra_one": 111}, [], source_name="a.py")
                self.assertTrue(handle.answer_checkpoint({"v": "first"}))
                # 等第二个 checkpoint 出现（不同 checkpoint_id）
                deadline = time.monotonic() + 5
                cp2 = None
                while time.monotonic() < deadline:
                    cur = handle.pending_checkpoint
                    if cur and cur.get("checkpoint_id") != cp1.get("checkpoint_id"):
                        cp2 = cur
                        break
                    time.sleep(0.03)
                self.assertIsNotNone(cp2)
                self.assertTrue(handle.answer_checkpoint({"v": "second"}))
                t.join(timeout=5)
                self.assertEqual(box["res"]["status"], "done", box["res"])
                a, b = box["res"]["data"]["a"], box["res"]["data"]["b"]
                self.assertEqual(a.get("extra_one"), 111)
                self.assertNotIn("extra_one", b, "不同 checkpoint_id 的 FormDraft extras 不应串到下一次表单")
            finally:
                if t.is_alive():
                    handle.request_stop()
                    t.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
