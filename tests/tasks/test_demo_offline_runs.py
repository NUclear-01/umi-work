"""演示任务离线端到端回归测试：用脚本化假模型与临时会话目录真跑框架，验证声明与槽位可执行。"""

from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "task"))

from framework import api as fw

from tests.support import ScriptedLLM, temp_dir


def _default_form_values(schema: dict, base: dict) -> dict:
    out = dict(base or {})
    for page in schema.get("pages") or []:
        fields = list(page.get("fields") or [])
        for sec in page.get("sections") or []:
            fields.extend(sec.get("fields") or [])
        for f in fields:
            k = f["key"]
            if k in out and out[k] not in (None, ""):
                continue
            if "default" in f and f["default"] not in (None, ""):
                out[k] = f["default"]
            elif f["type"] == "select" and f.get("options"):
                out[k] = f["options"][0]["value"] if isinstance(f["options"][0], dict) else f["options"][0]
            elif f["type"] == "number":
                out[k] = f.get("min") if f.get("min") is not None else 1
            elif f["type"] == "checkbox":
                out[k] = False
            else:
                out[k] = ""
    return out


def _drive_until_done(handle, timeout=45.0):
    box = {}
    t = threading.Thread(target=lambda: box.setdefault("res", handle.run()), daemon=True)
    t.start()
    answered_ids = set()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and t.is_alive():
        cp = handle.pending_checkpoint
        if cp:
            cid = cp.get("checkpoint_id") or cp.get("cp_id")
            if cid not in answered_ids:
                mode = cp.get("mode")
                if mode == "form":
                    schema = cp.get("form_schema") or {}
                    vals = _default_form_values(schema, cp.get("values") or {})
                    handle.answer_checkpoint(vals, content="测试自动提交表单")
                elif mode == "choice":
                    opts = cp.get("options") or []
                    first = opts[0] if opts else {}
                    val = first.get("value") if isinstance(first, dict) else str(first)
                    handle.answer_checkpoint(val, content="测试自动选择")
                else:
                    handle.answer_checkpoint("继续", content="继续")
                answered_ids.add(cid)
        time.sleep(0.04)
    t.join(timeout=5)
    if t.is_alive():
        handle.request_stop()
        raise AssertionError("演示任务执行超时未结束")
    return box["res"]


class DemoOfflineRunTests(unittest.TestCase):
    def setUp(self):
        self._ports_prev = fw.get_ports()

    def tearDown(self):
        fw.configure_ports(self._ports_prev)

    def _entry_and_env(self, tmp: Path, task_id: str, variant: str = "", notify=None):
        fw.discover_tasks(force=True)
        entry = fw.get_task(task_id, variant=variant)
        self.assertIsNotNone(entry)
        session = tmp / f"{task_id}_{variant or 'base'}_{time.time_ns()}"
        session.mkdir(parents=True, exist_ok=True)
        env, _base = fw.prepare_environment(entry, session, notify=notify or (lambda *a: None))
        wf = fw.build_workflow(entry, env=env)
        return entry, session, env, wf

    def test_demo_hello_gate_end_to_end_done(self):
        with temp_dir() as tmp:
            llm = ScriptedLLM([
                {"tool_calls": [{"name": "try_x", "args": {"x": 7}}]},
                '{"x": 7}',
                '{"x": 7}',
                '{"x": 7}',
            ])
            ports = fw.Ports(client_factory=llm.factory,
                             resolve_python=lambda slot: sys.executable,
                             resolve_llm_config=lambda scope: {"model": "fake", "api_key": "x", "base_url": "http://127.0.0.1/v1"})
            notices = []
            entry, session, env, wf = self._entry_and_env(
                tmp, "demo_hello_gate", notify=lambda t, k="": notices.append((t, k)))
            events = []
            handle = fw.RunHandle(wf, session_dir=session, task_id="demo_hello_gate",
                                  pkg_dir=entry["pkg_dir"], flow_dir=entry["flow_dir"],
                                  form_path=entry.get("form_path"), ports=ports, env=env,
                                  event_sink=lambda ev: events.append(dict(ev)))
            res = _drive_until_done(handle)
            self.assertEqual(res["status"], "done", f"{res}\n尾部事件: {events[-8:]}")
            self.assertIn("report", res["data"])
            self.assertEqual(env.closed, 1)
            self.assertTrue(any("示例会话收尾" in t and k == "note" for t, k in notices), notices)

    def test_demo_budget_split_end_to_end_done(self):
        with temp_dir() as tmp:
            def handler(messages, kwargs):
                names = []
                for t in kwargs.get("tools") or []:
                    fn = t.get("function", {}) if isinstance(t, dict) else {}
                    if fn.get("name"):
                        names.append(fn["name"])
                if "submit" in names:
                    return {"tool_calls": [{"name": "submit", "args": {"which": 0, "amount": 0, "note": "保持不变"}}]}
                return '{"ok": true}'

            llm = ScriptedLLM(handler=handler)
            ports = fw.Ports(client_factory=llm.factory,
                             resolve_python=lambda slot: sys.executable,
                             resolve_llm_config=lambda scope: {"model": "fake", "api_key": "x", "base_url": "http://127.0.0.1/v1"})
            entry, session, env, wf = self._entry_and_env(tmp, "demo_budget_split")
            events = []
            handle = fw.RunHandle(wf, session_dir=session, task_id="demo_budget_split",
                                  pkg_dir=entry["pkg_dir"], flow_dir=entry["flow_dir"],
                                  form_path=entry.get("form_path"), ports=ports, env=env,
                                  event_sink=lambda ev: events.append(dict(ev)))
            res = _drive_until_done(handle, timeout=60.0)
            self.assertEqual(res["status"], "done", f"{res}\n尾部事件: {[e.get('content') or e for e in events[-12:]]}")


if __name__ == "__main__":
    unittest.main()
