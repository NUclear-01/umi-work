"""脚手架生成物与默认/自定义 Tracker 协议测试。"""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "task"))

from framework import api as fw
from framework.spec.load import load_flow

from tests.support import REPO_ROOT, temp_dir


class ScaffoldAndTrackerTests(unittest.TestCase):
    def test_new_task_scaffold_passes_verifier_and_load_flow(self):
        with temp_dir() as td:
            r = subprocess.run(
                [sys.executable, "-X", "utf8", str(REPO_ROOT / "tools" / "new_task.py"),
                 "scaffold_demo", "--name", "脚手架测试",
                 "--steps", "code,agent,confirm,gated-loop,collab",
                 "--with-form", "--with-tracker", "--output", str(td)],
                cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8", timeout=60,
            )
            self.assertEqual(r.returncode, 0, f"stdout={r.stdout}\nstderr={r.stderr}")
            pkg = Path(td) / "scaffold_demo"
            wf = load_flow(pkg / "flow")
            self.assertEqual(len(wf.steps), 5)

            entry = {"id": "scaffold_demo", "pkg_dir": pkg, "form_path": "form.py", "form": "form.py",
                     "status": "flow/_shared/status.py:Tracker", "flow_dir": pkg / "flow"}
            schema = fw.load_form_schema(entry)
            self.assertTrue(schema.get("pages"))
            vals, notes = fw.parse_task_form_import(entry, "input_data.py", "question = '导入问题'\nextra_k = 99\n")
            self.assertEqual(vals.get("question"), "导入问题")

            tracker_cls = fw.resolve_status_tracker(entry)
            tr = tracker_cls() if isinstance(tracker_cls, type) else tracker_cls
            tr.feed({"type": "task_step", "index": 1, "label": "智能步"}, {})
            b = tr.brief()
            self.assertIsInstance(b, dict)
            for key in ("phase", "headline"):
                self.assertIn(key, b)

    def test_default_tracker_replay_deterministic_and_brief_shape(self):
        evs = [
            {"type": "task_plan", "steps": ["甲", "乙"]},
            {"type": "task_step", "index": 0},
            {"type": "task_progress", "content": "开始处理"},
            {"type": "checkpoint", "checkpoint_id": "c1", "prompt": "填一下"},
            {"type": "checkpoint_resolved", "checkpoint_id": "c1", "content": "ok"},
            {"type": "task_done", "status": "not_delivered"},
        ]
        b1 = b2 = None
        for idx in range(2):
            tr = fw.resolve_status_tracker({})()
            for e in evs:
                tr.feed(e, {})
            if idx == 0:
                b1 = tr.brief()
            else:
                b2 = tr.brief()
        self.assertEqual(b1, b2)
        self.assertIsInstance(b1, dict)
        self.assertIn("phase", b1)


if __name__ == "__main__":
    unittest.main()
