"""框架声明层测试：v2 白名单、范式与键作用域、五范式文件夹模板、纯声明加载零 exec、task.yaml 白名单。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "task"))

from framework import api as fw
from framework.spec.describe import manifest_for_dir
from framework.spec.load import load_flow, load_steps, verify_folder_template

from tests.framework._util import write_task_pkg
from tests.support import temp_dir

CODE_OK = "def run(io, env):\n    return {}\n"
PROMPT_MD = "你是测试模型。\n"
TOOLS_OK = "from framework.api import ToolSpec, openai_tool_schema\n\ndef make_tools(data, env=None, io=None):\n    return []\n"


class StepSchemaTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def _load_doc(self, steps, spec_version=2, files=None, full=False):
        flow = self.root / "flow"
        if flow.exists():
            import shutil
            shutil.rmtree(flow)
        for row in steps:
            f = row.get("folder")
            if f and f not in ("_shared",) and "/" not in f and ".." not in f:
                (flow / f).mkdir(parents=True, exist_ok=True)
        import yaml
        doc = {"spec": spec_version, "steps": steps}
        (flow / "steps.yaml").write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
        for rel, txt in (files or {}).items():
            p = flow / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(txt, encoding="utf-8")
        return load_flow(flow) if full else load_steps(flow)

    def test_spec_version_and_paradigm_closed_set(self):
        for bad_spec in (1, 3, "1"):
            with self.assertRaises(Exception):
                self._load_doc([{"name": "s", "paradigm": "code", "folder": "1_s"}], spec_version=bad_spec,
                               files={"1_s/step.py": CODE_OK})
        for bad_para in ("llm", "human", "task"):
            with self.assertRaises(Exception):
                self._load_doc([{"name": "s", "paradigm": bad_para, "folder": "1_s", "delivers": ["x"]}],
                               files={"1_s/step.py": CODE_OK})

    def test_key_whitelist_and_key_scope(self):
        with self.assertRaises(Exception):
            self._load_doc([{"name": "s", "paradigm": "code", "folder": "1_s", "type": "code"}],
                           files={"1_s/step.py": CODE_OK})
        with self.assertRaises(Exception):
            self._load_doc([{"name": "s", "paradigm": "confirm", "folder": "1_c", "budget": {"episodes": 2}, "delivers": ["ok"]}],
                           files={"1_c/confirm.py": "def build_view(io, env):\n    return {}\n"}, full=True)
        with self.assertRaises(Exception):
            self._load_doc([{"name": "s", "paradigm": "code", "folder": "1_c", "sees": ["a"]}],
                           files={"1_c/step.py": CODE_OK}, full=True)
        with self.assertRaises(Exception):
            self._load_doc([{"name": "s", "paradigm": "agent", "folder": "1_a", "verifier": "v.py:verify"}],
                           files={"1_a/prompt.md": PROMPT_MD}, full=True)

    def test_duplicate_id_and_folder_validation(self):
        with self.assertRaises(Exception):
            self._load_doc([
                {"name": "a", "id": "same", "paradigm": "code", "folder": "1_a"},
                {"name": "b", "id": "same", "paradigm": "code", "folder": "2_b"},
            ], files={"1_a/step.py": CODE_OK, "2_b/step.py": CODE_OK}, full=True)
        for bad_folder in ("_shared", "../escape", "a/b"):
            with self.assertRaises(Exception):
                self._load_doc([{"name": "s", "paradigm": "code", "folder": bad_folder}],
                               files={"1_s/step.py": CODE_OK}, full=True)


class FolderTemplateTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def _template_errors(self, folder_name: str, files: dict[str, str], extra_dirs=(), paradigm="code"):
        import shutil
        flow = self.root / "flow"
        if flow.exists():
            shutil.rmtree(flow)
        flow.mkdir(exist_ok=True)
        import yaml
        (flow / "steps.yaml").write_text(yaml.safe_dump({"spec": 2, "steps": [{"name": "s", "folder": folder_name}]}), encoding="utf-8")
        fdir = flow / folder_name
        fdir.mkdir(exist_ok=True)
        for rel, txt in files.items():
            p = fdir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(txt, encoding="utf-8")
        for d in extra_dirs:
            (fdir / d).mkdir(exist_ok=True)
        row = {"name": "s", "folder": folder_name, "paradigm": paradigm}
        return verify_folder_template(flow, row)

    def test_code_template_files(self):
        self.assertTrue(self._template_errors("1_s", {}))
        self.assertTrue(self._template_errors("1_s", {"step.py": "x = 1\n"}))  # 缺 def run
        self.assertTrue(self._template_errors("1_s", {"step.py": CODE_OK, "prompt.md": "x"}))
        self.assertEqual(self._template_errors("1_s", {"step.py": CODE_OK}), [])

    def test_agent_template_files(self):
        p = "agent"
        self.assertTrue(self._template_errors("1_a", {}, paradigm=p))
        self.assertTrue(self._template_errors("1_a", {"prompt.md": "x", "prompt.py": "PROMPT = 'x'\n"}, paradigm=p))
        self.assertTrue(self._template_errors("1_a", {"prompt.md": "x", "step.py": CODE_OK}, paradigm=p))
        self.assertTrue(self._template_errors("1_a", {"prompt.md": "x", "tools.py": "X = 1\n"}, paradigm=p))
        self.assertTrue(self._template_errors("1_a", {"prompt.md": "x"}, extra_dirs=["tool"], paradigm=p))
        self.assertEqual(self._template_errors("1_a", {"prompt.md": "x", "tools.py": TOOLS_OK}, paradigm=p), [])

    def test_confirm_template_files(self):
        p = "confirm"
        self.assertTrue(self._template_errors("1_c", {}, paradigm=p))
        self.assertTrue(self._template_errors("1_c", {"confirm.py": "x = 1\n"}, paradigm=p))
        self.assertTrue(self._template_errors("1_c", {"confirm.py": "def build_view(io, env): return {}\n", "tools.py": TOOLS_OK}, paradigm=p))
        self.assertEqual(self._template_errors("1_c", {"confirm.py": "def build_view(io, env): return {'prompt': 'ok'}\n"}, paradigm=p), [])

    def test_gated_loop_template_files(self):
        base = {"prompt.md": PROMPT_MD, "verifier.py": "def verify(io, env): return {}\n", "stop.py": "def stop(io, env): return True\n"}
        row_flow = self.root / "flow"
        row_flow.mkdir(exist_ok=True)
        import yaml
        (row_flow / "steps.yaml").write_text("spec: 2\nsteps: []\n", encoding="utf-8")
        fdir = row_flow / "1_g"
        fdir.mkdir(exist_ok=True)
        for rel, txt in base.items():
            (fdir / rel).write_text(txt, encoding="utf-8")
        ok_row = {"name": "g", "folder": "1_g", "paradigm": "gated-loop", "budget": {"episodes": 2}}
        self.assertEqual(verify_folder_template(row_flow, ok_row), [])
        bad_ep = {**ok_row, "budget": {"episodes": 1}}
        self.assertTrue(verify_folder_template(row_flow, bad_ep))
        bad_v = dict(base)
        bad_v["verifier.py"] = "x = 1\n"
        for rel, txt in bad_v.items():
            (fdir / rel).write_text(txt, encoding="utf-8")
        self.assertTrue(verify_folder_template(row_flow, ok_row))

    def test_collab_template_and_orphan_folder(self):
        entry = write_task_pkg(self.root, "col_t", [
            {"name": "c", "paradigm": "collab", "folder": "1_c",
             "collab": {"gate": "gate.py:gate", "roles": [{"name": "r1", "system": "你是 r1", "submit": {"a": "字段"}}]}},
        ], files={"flow/1_c/gate.py": "def gate(payload):\n    return {'score': 1}\n"})
        self.assertIsNotNone(load_flow(entry["flow_dir"]))
        # 孤儿目录（非 _shared 且未声明）报错
        (entry["flow_dir"] / "unclaimed_dir").mkdir()
        from tools.verify_task import verify_package
        problems = verify_package(entry["pkg_dir"])
        self.assertTrue(any("孤儿" in p or "unclaimed" in p or "flow" in p for p in problems), problems)


class NoExecDeclarationTests(unittest.TestCase):
    def tearDown(self):
        fw.discover_tasks(force=True)

    def test_discover_manifest_and_load_flow_never_exec_modules(self):
        with temp_dir() as td:
            tasks_root = td / "tasks"
            tasks_root.mkdir()
            pkg = write_task_pkg(tasks_root, "booby", [
                {"name": "s", "paradigm": "agent", "folder": "1_a", "delivers": ["x"]},
            ], task_extra={"form": "form.py"},
                files={
                    "form.py": "raise RuntimeError('EXECUTED_FORM')\ndef schema(base): return {'pages': []}\n",
                    "flow/1_a/prompt.py": "raise RuntimeError('EXECUTED_PROMPT')\nPROMPT = 'hi'\n",
                    "flow/1_a/tools.py": "raise RuntimeError('EXECUTED_TOOLS')\ndef make_tools(data, env=None, io=None): return []\n",
                    "flow/1_a/contract.py": "raise RuntimeError('EXECUTED_CONTRACT')\nRECORD = object()\n",
                })
            write_task_pkg(tasks_root, "booby_code", [
                {"name": "s", "paradigm": "code", "folder": "1_s"},
            ], files={"flow/1_s/step.py": "raise RuntimeError('EXECUTED_STEP')\ndef run(io, env):\n    return {}\n"})
            tasks_map, errors = fw.discover_tasks(tasks_dir=tasks_root, force=True)
            self.assertEqual(errors, {}, f"纯发现不应执行任务代码：{errors}")
            self.assertIn("booby", tasks_map)
            self.assertIn("booby_code", tasks_map)
            # manifest_for_dir 与 manifest(task_entry) 纯 YAML 投影
            m1 = manifest_for_dir(pkg["pkg_dir"])
            m2 = fw.task_manifest.__module__ and manifest_for_dir(tasks_root / "booby_code")
            self.assertEqual(m1["id"], "booby")
            self.assertTrue(m2["steps"])
            # build_workflow 纯声明装配，不 exec step/prompt/tools
            fw.build_workflow(tasks_map["booby_code"])
            fw.build_workflow(tasks_map["booby"])


class TaskYamlRegistryTests(unittest.TestCase):
    def tearDown(self):
        fw.discover_tasks(force=True)

    def test_registry_rejects_entry_unknown_key_bad_inputs(self):
        with temp_dir() as td:
            root = Path(td)
            write_task_pkg(root, "good1", [{"name": "s", "paradigm": "code", "folder": "1_s"}],
                           files={"flow/1_s/step.py": CODE_OK})
            (root / "good1" / "task.yaml").write_text("id: good1\nentry: flow/old.py:run\n", encoding="utf-8")
            write_task_pkg(root, "bad_inp", [{"name": "s", "paradigm": "code", "folder": "1_s"}],
                           task_extra={"inputs": {"files": ["../secret.py"]}},
                           files={"flow/1_s/step.py": CODE_OK})
            write_task_pkg(root, "mismatch", [{"name": "s", "paradigm": "code", "folder": "1_s"}],
                           task_extra={"id": "other_name"},
                           files={"flow/1_s/step.py": CODE_OK})
            m, errs = fw.discover_tasks(tasks_dir=root, force=True)
            self.assertNotIn("good1", m)
            self.assertNotIn("bad_inp", m)
            self.assertFalse(any(k == "mismatch" or v.get("id") == "other_name" for k, v in m.items()), m)
            self.assertIn("entry", errs.get("good1", ""))
            self.assertIn("inputs", errs.get("bad_inp", ""))


if __name__ == "__main__":
    unittest.main()
