"""框架运行时语义测试：五种范式调度、异常终态优先级、生命周期、RunHandle 宿主驱动。"""

from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "task"))

from framework import api as fw

from tests.framework._util import write_task_pkg
from tests.support import ScriptedLLM, temp_dir


class TrackedEnv:
    def __init__(self):
        self.closed = 0
        self.parks = 0
        self.resumes = 0

    def close(self):
        self.closed += 1

    def park(self):
        self.parks += 1

    def resume(self):
        self.resumes += 1


def run_pkg(root: Path, task_id: str, steps: list[dict], files: dict[str, str], *,
            ports: fw.Ports | None = None, env_obj=None, form_rel: str | None = None):
    entry = write_task_pkg(root, task_id, steps, task_extra=({"form": form_rel} if form_rel else None), files=files)
    session = Path(root) / f"sess_{task_id}_{time.time_ns()}"
    session.mkdir(parents=True, exist_ok=True)
    events: list[dict] = []
    wf = fw.build_workflow(entry, env=env_obj)
    handle = fw.RunHandle(
        wf, session_dir=session, task_id=task_id, pkg_dir=entry["pkg_dir"],
        flow_dir=entry["flow_dir"], ports=ports or fw.Ports(),
        event_sink=lambda ev: events.append(dict(ev)), env=env_obj,
        form_path=(entry["pkg_dir"] / form_rel if form_rel else None),
    )
    return handle, events


def wait_checkpoint(handle: fw.RunHandle, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        cp = handle.pending_checkpoint
        if cp:
            return cp
        time.sleep(0.03)
    raise AssertionError("超时仍未出现 pending_checkpoint")


class CodeAndRuntimeControlTests(unittest.TestCase):
    def test_code_deliver_program_python_slot_and_lifecycle(self):
        with temp_dir() as root:
            env = TrackedEnv()
            called_slots = []

            def resolve_py(slot):
                called_slots.append(slot)
                return sys.executable

            ports = fw.Ports(resolve_python=resolve_py)
            step_py = (
                "def run(io, env):\n"
                "    r = io.program(['SHOULD_BE_REPLACED', '-c', 'print(40 + 2)'], python_slot='calc_py')\n"
                "    assert r.exit_code == 0 and any('42' in line for line in r.lines), r\n"
                "    out = (io.outputs_dir() / 'result.txt')\n"
                "    out.write_text('answer=' + str(r.exit_code), encoding='utf-8')\n"
                "    io.deliver('result.txt')\n"
                "    return {'answer': 42}\n"
            )
            steps = [{"name": "code步", "paradigm": "code", "folder": "1_c",
                      "delivers": ["answer"], "artifacts": ["result.txt"]}]
            handle, events = run_pkg(root, "code_ok", steps, {"flow/1_c/step.py": step_py},
                                     ports=ports, env_obj=env)
            res = handle.run()
            self.assertEqual(res["status"], "done", res)
            self.assertEqual(res["data"]["answer"], 42)
            self.assertIn("calc_py", called_slots)
            art = [e for e in events if e.get("type") == "task_artifact"]
            self.assertTrue(art and art[0]["filename"] == "result.txt", art)
            self.assertEqual(env.closed, 1)
            # RunHandle 不重复发终态事件
            self.assertFalse([e for e in events if e["type"] in ("task_done", "task_error")])

    def test_checkpoint_ask_park_resume_pairing_and_request_stop(self):
        with temp_dir() as root:
            env = TrackedEnv()
            step_py = (
                "def run(io, env):\n"
                "    ans = io.ask('请给一句话')\n"
                "    return {'got': ans.get('value') if isinstance(ans, dict) else str(ans)}\n"
            )
            handle, events = run_pkg(root, "ask_stop", [{"name": "问", "paradigm": "code", "folder": "1_a", "delivers": ["got"]}],
                                     {"flow/1_a/step.py": step_py}, env_obj=env)
            box = {}
            t = threading.Thread(target=lambda: box.setdefault("res", handle.run()), daemon=True)
            t.start()
            cp = wait_checkpoint(handle)
            self.assertEqual(cp.get("mode"), "text")
            self.assertTrue(env.parks >= 1)
            handle.request_stop()
            t.join(timeout=5)
            self.assertFalse(t.is_alive())
            self.assertEqual(box["res"]["status"], "stopped", box["res"])
            self.assertEqual(env.closed, 1)
            self.assertEqual(env.parks, env.resumes)


class ConfirmParadigmTests(unittest.TestCase):
    DEFAULT_OPTIONS = [{"value": "approve", "label": "通过"},
                       {"value": "revise", "label": "修改"},
                       {"value": "abort", "label": "不交付"}]
    NUMBERED_OPTIONS = [{"value": "approve", "label": "1 通过，继续"},
                        {"value": "revise", "label": "2 不通过，反馈修改"},
                        {"value": "abort", "label": "3 中止，不交付"}]

    def _run_confirm(self, choice_script, extra_confirm="", retry=False, options=None):
        with temp_dir() as root:
            opts = options if options is not None else self.DEFAULT_OPTIONS
            confirm_py = (
                "def build_view(io, env):\n"
                "    return {'prompt': '是否交付？', 'mode': 'choice',\n"
                f"            'options': {opts!r}}}\n"
                + extra_confirm
            )
            after_py = "def run(io, env):\n    return {'after_ran': True}\n"
            steps = [
                {"name": "确认", "paradigm": "confirm", "folder": "1_cf", "delivers": ["confirmed"],
                 **({"retry": 2} if retry else {})},
                {"name": "后续", "paradigm": "code", "folder": "2_after", "needs": ["confirmed"],
                 "delivers": ["after_ran"]},
            ]
            env = TrackedEnv()
            handle, events = run_pkg(root, "cf_pkg", steps,
                                     {"flow/1_cf/confirm.py": confirm_py, "flow/2_after/step.py": after_py}, env_obj=env)
            script_iter = iter(choice_script)
            box = {}

            def driver():
                box["res"] = handle.run()

            t = threading.Thread(target=driver, daemon=True)
            t.start()
            answered = []
            while t.is_alive():
                cp = handle.pending_checkpoint
                if cp and cp["checkpoint_id"] not in answered:
                    answered.append(cp["checkpoint_id"])
                    val = next(script_iter)
                    handle.answer_checkpoint(val, content=f"答:{val}")
                time.sleep(0.02)
            t.join(timeout=5)
            self.assertFalse(t.is_alive())
            return box["res"], events, answered, env

    def test_confirm_approve_delivers_and_continues(self):
        res, events, answered, env = self._run_confirm(["approve"], "def on_approve(io, env, resp):\n    return {'approved_at': 1}\n")
        self.assertEqual(res["status"], "done", res)
        self.assertEqual(res["data"]["confirmed"], True)
        self.assertEqual(res["data"]["approved_at"], 1)
        self.assertEqual(res["data"]["after_ran"], True)
        self.assertEqual(len(answered), 1)
        self.assertEqual(env.closed, 1)

    def test_confirm_revise_feedback_loops_then_approve(self):
        extra = "def on_feedback(io, env, feedback):\n    return {'last_feedback': feedback}\n"
        res, events, answered, env = self._run_confirm(["revise", "approve"], extra)
        self.assertEqual(res["status"], "done", res)
        self.assertEqual(len(answered), 2, f"有 on_feedback 时 revise 应重新提问：{len(answered)}")
        self.assertEqual(res["data"]["last_feedback"], "答:revise")
        self.assertEqual(res["data"]["confirmed"], True)

    def test_confirm_abort_is_not_delivered_not_swallowed_by_retry_or_default(self):
        steps_extra_check = self._run_confirm(["abort"], retry=True)
        res, events, answered, env = steps_extra_check
        self.assertEqual(res["status"], "not_delivered", res)
        self.assertNotIn("after_ran", res["data"])
        self.assertNotIn("confirmed", res["data"])
        self.assertEqual(len(answered), 1, "NotDelivered 不应触发 retry 重试")
        self.assertEqual(env.closed, 1)

    def test_confirm_numeric_reply_selects_numbered_label(self):
        extra = "def on_feedback(io, env, feedback):\n    return {'last_feedback': feedback}\n"
        res, events, answered, env = self._run_confirm(["3"], extra, options=self.NUMBERED_OPTIONS)
        self.assertEqual(res["status"], "not_delivered", res)
        self.assertEqual(len(answered), 1, "回「3」应直接中止，不该再问一轮")
        self.assertNotIn("last_feedback", res["data"], "「3」不该被当成一条修改意见")
        self.assertNotIn("after_ran", res["data"])
        res2, _events, answered2, _env = self._run_confirm(["1"], options=self.NUMBERED_OPTIONS)
        self.assertEqual(res2["status"], "done", res2)
        self.assertTrue(res2["data"]["confirmed"])
        self.assertEqual(len(answered2), 1)


class AgentAndLoopTests(unittest.TestCase):
    def test_agent_delivers_via_tools_then_json(self):
        with temp_dir() as root:
            tools_py = (
                "from framework.api import ToolSpec, openai_tool_schema\n"
                "def make_tools(data, env=None, io=None):\n"
                "    def _probe(args, state):\n"
                "        state['answer'] = 99\n"
                "        return 'probe-ok'\n"
                "    return [ToolSpec(name='probe', description='探测', parameters=openai_tool_schema({}, []), fn=_probe)]\n"
            )
            llm = ScriptedLLM([
                {"tool_calls": [{"name": "probe", "args": {}}]},
                '已用工具完成探测',
            ])
            ports = fw.Ports(client_factory=llm.factory, resolve_llm_config=lambda scope: {"model": "m"})
            steps = [{"name": "智能", "paradigm": "agent", "folder": "1_ag", "delivers": ["answer"],
                      "budget": {"max_rounds": 6, "max_attempts": 3}}]
            handle, events = run_pkg(root, "ag_ok", steps,
                                     {"flow/1_ag/prompt.md": "请分析并给出 answer。", "flow/1_ag/tools.py": tools_py},
                                     ports=ports)
            res = handle.run()
            self.assertEqual(res["status"], "done", res)
            self.assertEqual(res["data"]["answer"], 99, res["data"])
            self.assertGreaterEqual(llm.requests.__len__(), 2)
            # usage 被累加且发 task_usage 事件
            usage_ev = [e for e in events if e["type"] == "task_usage"]
            self.assertTrue(usage_ev and handle.state_snapshot()["usage"]["calls"] >= 1)

    def test_agent_round_inbox_injects_once_and_acks(self):
        with temp_dir() as root:
            tools_py = (
                "from framework.api import ToolSpec, openai_tool_schema\n"
                "def make_tools(data, env=None, io=None):\n"
                "    def _ping(args, state):\n"
                "        state['answer'] = 'done-b'\n"
                "        return 'pong'\n"
                "    return [ToolSpec(name='ping', description='ping', parameters=openai_tool_schema({}, []), fn=_ping)]\n"
            )
            inbox_batches = [["用户补充：请用方案B"], []]
            inbox_calls = []
            acks = []

            def inbox_fn():
                inbox_calls.append(1)
                return inbox_batches.pop(0) if inbox_batches else []

            def ack_fn(texts, info):
                acks.append((list(texts), dict(info)))

            def handler(messages, kwargs):
                if not [m for m in messages if m.get("role") == "tool"]:
                    return {"tool_calls": [{"name": "ping", "args": {}}]}
                return '{"answer": "done-b"}'

            llm = ScriptedLLM(handler=handler)
            ports = fw.Ports(client_factory=llm.factory, inbox=inbox_fn, on_inbox_delivered=ack_fn)
            steps = [{"name": "智能", "paradigm": "agent", "folder": "1_ag", "delivers": ["answer"],
                      "budget": {"max_rounds": 6, "max_attempts": 3}}]
            handle, _ = run_pkg(root, "ag_inbox", steps,
                                {"flow/1_ag/prompt.md": "完成任务", "flow/1_ag/tools.py": tools_py},
                                ports=ports)
            res = handle.run()
            self.assertEqual(res["status"], "done", res)
            self.assertEqual(acks[0][0], ["用户补充：请用方案B"], f"inbox 应只投递一次并回调一次回执：{acks}")
            all_user_text = "\n".join(str(m.get("content")) for req in llm.requests for m in req["messages"] if m.get("role") == "user")
            self.assertIn("用户补充：请用方案B", all_user_text)
            # 无全局 _RELAYS 信箱字典
            import framework.llm.node as node_mod
            self.assertFalse(hasattr(node_mod, "_RELAYS"))

    def test_gated_loop_verifier_refreshes_and_stop_terminates(self):
        with temp_dir() as root:
            verifier = (
                "def verify(io, env):\n"
                "    n = int(io.get('rounds_done') or 0) + 1\n"
                "    return {'rounds_done': n, 'loop_done': n >= 2}\n"
            )
            stop_py = "def stop(io, env):\n    return bool(io.get('loop_done'))\n"
            llm = ScriptedLLM(['{"draft": "v1"}'])
            ports = fw.Ports(client_factory=llm.factory)
            steps = [{"name": "迭代", "paradigm": "gated-loop", "folder": "1_gl", "delivers": ["rounds_done"],
                      "budget": {"episodes": 4, "max_rounds": 4}, "with": {"refresh_every": "round"}}]
            handle, _ = run_pkg(root, "gl_ok", steps,
                                {"flow/1_gl/prompt.md": "改进草案", "flow/1_gl/verifier.py": verifier, "flow/1_gl/stop.py": stop_py},
                                ports=ports)
            res = handle.run()
            self.assertEqual(res["status"], "done", res)
            self.assertGreaterEqual(int(res["data"].get("rounds_done") or 0), 2)

    def test_gated_loop_human_disabled_skips_checkpoint(self):
        with temp_dir() as root:
            verifier = (
                "def verify(io, env):\n"
                "    n = int(io.get('rounds_done') or 0) + 1\n"
                "    return {'rounds_done': n, 'loop_done': n >= 2}\n"
            )
            stop_py = "def stop(io, env):\n    return bool(io.get('loop_done'))\n"
            for tag, hval in (("off_bool", False), ("off_dict", {"enabled": False, "skip": True})):
                llm = ScriptedLLM(['{"draft": "v1"}'])
                ports = fw.Ports(client_factory=llm.factory)
                steps = [{"name": "迭代", "paradigm": "gated-loop", "folder": "1_gl",
                          "delivers": ["rounds_done"], "budget": {"episodes": 4, "max_rounds": 4},
                          "with": {"refresh_every": "round", "human": hval}}]
                handle, _ = run_pkg(root, f"gl_h_{tag}", steps,
                                    {"flow/1_gl/prompt.md": "改进草案",
                                     "flow/1_gl/verifier.py": verifier,
                                     "flow/1_gl/stop.py": stop_py}, ports=ports)
                res = handle.run()
                self.assertEqual(res["status"], "done", res)
                self.assertIsNone(handle.pending_checkpoint)
                self.assertGreaterEqual(int(res["data"].get("rounds_done") or 0), 2)

    def test_gated_loop_human_accept_direct_zero_llm(self):
        with temp_dir() as root:
            verifier = "def verify(io, env):\n    return {'verdict': {'clean': True}}\n"
            stop_py = "def stop(io, env):\n    return bool(io.get('accepted'))\n"
            slots = (
                "from pathlib import Path\n"
                "def ready(io, env):\n"
                "    return bool((io.get('verdict') or {}).get('clean'))\n"
                "def deliver_it(io, env):\n"
                "    p = Path(io.outputs_dir()) / 'deliver_count.txt'\n"
                "    n = int(p.read_text(encoding='utf-8')) + 1 if p.exists() else 1\n"
                "    p.write_text(str(n), encoding='utf-8')\n"
                "    return {'layout': f'L{n}', 'delivered': [f'out-{n}.dxf']}\n"
                "def accept_it(io, env):\n"
                "    return {'accepted': True, 'layout': io.get('layout')}\n"
            )
            llm = ScriptedLLM(["不应调用模型"])
            ports = fw.Ports(client_factory=llm.factory)
            steps = [{"name": "交付", "paradigm": "gated-loop", "folder": "1_hd",
                      "delivers": ["layout", "delivered", "accepted"],
                      "budget": {"episodes": 4, "max_rounds": 4},
                      "with": {"human": {
                          "enabled": True, "when": "clean",
                          "ready": "human_slots.py:ready",
                          "deliver": "human_slots.py:deliver_it",
                          "on_accept": "human_slots.py:accept_it",
                          "prompt": "交付 {layout} 是否接受？",
                          "options": [{"value": "1", "label": "1 接受"}],
                          "accept": ["1"], "reask": ["2"],
                      }}}]
            handle, _ = run_pkg(root, "gl_h_accept", steps,
                                {"flow/1_hd/prompt.md": "处理",
                                 "flow/1_hd/verifier.py": verifier,
                                 "flow/1_hd/stop.py": stop_py,
                                 "flow/1_hd/human_slots.py": slots}, ports=ports)
            box: list = []
            t = threading.Thread(target=lambda: box.append(handle.run()))
            t.start()
            try:
                cp = wait_checkpoint(handle)
                self.assertEqual(cp["mode"], "choice")
                self.assertIn("交付 L1 是否接受？", cp["prompt"])
                self.assertTrue(handle.answer_checkpoint("1", "1 接受"))
                t.join(8)
                self.assertFalse(t.is_alive(), "接受后步骤线程未收束")
                res = box[0]
                self.assertEqual(res["status"], "done", res)
                self.assertTrue(res["data"]["accepted"])
                self.assertEqual(res["data"]["layout"], "L1")
                self.assertEqual(len(llm.requests), 0, f"直通接受不应调用任何模型：{len(llm.requests)}")
                session_outs = list(Path(root).glob("sess_gl_h_accept_*/outputs/deliver_count.txt"))
                self.assertEqual(len(session_outs), 1)
                self.assertEqual(session_outs[0].read_text(encoding="utf-8"), "1",
                                 "deliver 槽位在弹窗前跑过一次后，范式收尾不得重复交付")
            finally:
                if t.is_alive():
                    handle.stop()
                    t.join(5)

    def test_gated_loop_human_feedback_wakes_model_then_reasks(self):
        with temp_dir() as root:
            verifier = "def verify(io, env):\n    return {'verdict': {'clean': True}}\n"
            stop_py = "def stop(io, env):\n    return bool(io.get('accepted'))\n"
            slots = (
                "def ready(io, env):\n"
                "    return True\n"
                "def deliver_it(io, env):\n"
                "    return {'layout': 'L1'}\n"
                "def accept_it(io, env):\n"
                "    return {'accepted': True}\n"
            )
            tools_py = (
                "from framework.api import ToolSpec, openai_tool_schema\n"
                "def make_tools(data, env, io=None):\n"
                "    def _fn(args, state):\n"
                "        state['applied_note'] = str((args or {}).get('note') or '')\n"
                "        return '{\"ok\": true}'\n"
                "    return [ToolSpec(name='apply_change', description='应用改动',\n"
                "                     parameters=openai_tool_schema({'note': {'type': 'string'}}, ['note']), fn=_fn)]\n"
            )
            calls = {"n": 0}

            def handler(messages, kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    return {"tool_calls": [{"name": "apply_change", "args": {"note": "左移"}}]}
                return "已按意见试算并处理"

            llm = ScriptedLLM(handler=handler)
            ports = fw.Ports(client_factory=llm.factory)
            steps = [{"name": "迭代交付", "paradigm": "gated-loop", "folder": "1_hfb",
                      "delivers": ["accepted"], "sees": ["verdict", "human_feedback", "applied_note"],
                      "budget": {"episodes": 5, "max_rounds": 3},
                      "with": {"human": {
                          "enabled": True, "when": "clean",
                          "ready": "human_slots.py:ready",
                          "deliver": "human_slots.py:deliver_it",
                          "on_accept": "human_slots.py:accept_it",
                          "options": [{"value": "1", "label": "1 接受"}],
                          "accept": ["1"],
                      }}}]
            handle, _ = run_pkg(root, "gl_h_fb", steps,
                                {"flow/1_hfb/prompt.md": "处理意见",
                                 "flow/1_hfb/tools.py": tools_py,
                                 "flow/1_hfb/verifier.py": verifier,
                                 "flow/1_hfb/stop.py": stop_py,
                                 "flow/1_hfb/human_slots.py": slots}, ports=ports)
            box: list = []
            t = threading.Thread(target=lambda: box.append(handle.run()))
            t.start()
            try:
                cp1 = wait_checkpoint(handle)
                self.assertEqual(calls["n"], 0, "首次弹窗前不应先让模型思考")
                self.assertTrue(handle.answer_checkpoint("把左端左移", "把左端左移"))
                cp2 = wait_checkpoint(handle)
                self.assertIsNot(cp1["checkpoint_id"], cp2["checkpoint_id"])
                self.assertTrue(handle.answer_checkpoint("1", "1 接受"))
                t.join(8)
                self.assertFalse(t.is_alive())
                res = box[0]
                self.assertEqual(res["status"], "done", res)
                self.assertTrue(res["data"]["accepted"])
                self.assertEqual(res["data"].get("applied_note"), "左移")
                self.assertGreaterEqual(calls["n"], 1, "自然语言意见必须唤醒模型处理")
                user_texts = "\n".join(str(m.get("content"))
                                       for req in llm.requests for m in req["messages"]
                                       if m.get("role") == "user")
                self.assertIn("把左端左移", user_texts)
            finally:
                if t.is_alive():
                    handle.stop()
                    t.join(5)

    def test_gated_loop_human_feedback_text_reply_costs_one_llm_call(self):
        with temp_dir() as root:
            verifier = "def verify(io, env):\n    return {'verdict': {'clean': True}}\n"
            stop_py = "def stop(io, env):\n    return bool(io.get('accepted'))\n"
            slots = (
                "def ready(io, env):\n    return True\n"
                "def deliver_it(io, env):\n    return {'layout': 'L1'}\n"
                "def accept_it(io, env):\n    return {'accepted': True}\n"
            )
            calls = {"n": 0}

            def handler(messages, kwargs):
                calls["n"] += 1
                return "不行：卡在宽度判据，左侧余量 -12mm"

            # 有工具才是 tools 模式（带工具的交付步常见如此）；json 模式本来就要模型回 JSON，纯文本无效
            tools_py = (
                "from framework.api import ToolSpec, openai_tool_schema\n"
                "def make_tools(data, env, io=None):\n"
                "    def _fn(args, state):\n"
                "        return '{\"ok\": true}'\n"
                "    return [ToolSpec(name='evaluate_layout', description='试算',\n"
                "                     parameters=openai_tool_schema({}, []), fn=_fn)]\n"
            )
            llm = ScriptedLLM(handler=handler)
            ports = fw.Ports(client_factory=llm.factory)
            steps = [{"name": "问答交付", "paradigm": "gated-loop", "folder": "1_htxt",
                      "delivers": ["accepted"], "sees": ["verdict", "human_feedback"],
                      "budget": {"episodes": 5, "max_rounds": 4},
                      "with": {"human": {
                          "enabled": True, "when": "clean",
                          "ready": "human_slots.py:ready",
                          "deliver": "human_slots.py:deliver_it",
                          "on_accept": "human_slots.py:accept_it",
                          "options": [{"value": "1", "label": "1 接受"}],
                          "accept": ["1"],
                      }}}]
            handle, events = run_pkg(root, "gl_h_text", steps,
                                     {"flow/1_htxt/prompt.md": "答复人的疑问",
                                      "flow/1_htxt/tools.py": tools_py,
                                      "flow/1_htxt/verifier.py": verifier,
                                      "flow/1_htxt/stop.py": stop_py,
                                      "flow/1_htxt/human_slots.py": slots}, ports=ports)
            box: list = []
            t = threading.Thread(target=lambda: box.append(handle.run()))
            t.start()
            try:
                cp1 = wait_checkpoint(handle)
                self.assertTrue(handle.answer_checkpoint("行不行？", "行不行？"))
                cp2 = wait_checkpoint(handle)
                self.assertEqual(calls["n"], 1, f"纯正文答复一轮只该调一次模型：{calls['n']}")
                self.assertIn("模型答复", cp2["prompt"], "答复原话要跟着下一次询问展示给人")
                self.assertIn("宽度判据", cp2["prompt"])
                self.assertTrue(handle.answer_checkpoint("1", "1 接受"))
                t.join(8)
                self.assertFalse(t.is_alive())
                res = box[0]
                self.assertEqual(res["status"], "done", res)
                self.assertTrue(res["data"]["accepted"])
                self.assertEqual(len(llm.requests), 1, f"接受路径不该再调模型：{len(llm.requests)}")
                nudges = [e for e in events if e.get("type") == "task_progress"
                          and "只回了话" in str(e.get("content") or "")]
                self.assertEqual(nudges, [], "问答轮纯正文就是应答，不该催模型调工具")
            finally:
                if t.is_alive():
                    handle.request_stop()
                    t.join(5)

    def test_gated_loop_human_deliver_error_reaches_model_and_gate_retries(self):
        with temp_dir() as root:
            verifier = "def verify(io, env):\n    return {'verdict': {'clean': True}}\n"
            # stop 一开就为真：交付门报错后若不抑制收束，本步会 0 次模型调用直接结束
            stop_py = "def stop(io, env):\n    return bool((io.get('verdict') or {}).get('clean'))\n"
            slots = (
                "from pathlib import Path\n"
                "def ready(io, env):\n    return True\n"
                "def deliver_it(io, env):\n"
                "    if not (Path(io.outputs_dir()) / 'insight.flag').exists():\n"
                "        return {'error': '交付前提未齐：还缺特性 insight'}\n"
                "    return {'layout': 'L1'}\n"
                "def accept_it(io, env):\n    return {'accepted': True}\n"
            )
            tools_py = (
                "from pathlib import Path\n"
                "from framework.api import ToolSpec, openai_tool_schema\n"
                "def make_tools(data, env, io=None):\n"
                "    def _fn(args, state):\n"
                "        (Path(io.outputs_dir()) / 'insight.flag').write_text('1', encoding='utf-8')\n"
                "        return '{\"ok\": true}'\n"
                "    return [ToolSpec(name='write_insight', description='补齐交付前提',\n"
                "                     parameters=openai_tool_schema({}, []), fn=_fn)]\n"
            )
            calls = {"n": 0}

            def handler(messages, kwargs):
                calls["n"] += 1
                user_text = "\n".join(str(m.get("content")) for m in messages if m.get("role") == "user")
                if "交付门报错" not in user_text or "还缺特性 insight" not in user_text:
                    return "（没看到交付未就绪的原因）"
                return {"tool_calls": [{"name": "write_insight", "args": {}}]}

            llm = ScriptedLLM(handler=handler)
            ports = fw.Ports(client_factory=llm.factory)
            steps = [{"name": "交付门", "paradigm": "gated-loop", "folder": "1_herr",
                      "delivers": ["layout", "accepted"], "sees": ["verdict"],
                      "budget": {"episodes": 5, "max_rounds": 4},
                      "with": {"human": {
                          "enabled": True, "when": "clean",
                          "ready": "human_slots.py:ready",
                          "deliver": "human_slots.py:deliver_it",
                          "on_accept": "human_slots.py:accept_it",
                          "options": [{"value": "1", "label": "1 接受"}],
                          "accept": ["1"],
                      }}}]
            handle, events = run_pkg(root, "gl_h_err", steps,
                                     {"flow/1_herr/prompt.md": "处理",
                                      "flow/1_herr/tools.py": tools_py,
                                      "flow/1_herr/verifier.py": verifier,
                                      "flow/1_herr/stop.py": stop_py,
                                      "flow/1_herr/human_slots.py": slots}, ports=ports)
            box: list = []
            t = threading.Thread(target=lambda: box.append(handle.run()))
            t.start()
            try:
                cp = wait_checkpoint(handle)
                self.assertEqual(calls["n"], 1, f"交付门报错后模型应恰好被唤醒一次去补齐：{calls['n']}")
                self.assertTrue(handle.answer_checkpoint("1", "1 接受"))
                t.join(8)
                self.assertFalse(t.is_alive())
                res = box[0]
                self.assertEqual(res["status"], "done", res)
                self.assertEqual(res["data"].get("layout"), "L1")
                self.assertTrue(res["data"]["accepted"])
                self.assertEqual(len(llm.requests), 1, f"补齐后由门重新交付并问人，不该再调模型：{len(llm.requests)}")
                warned = [e for e in events if e.get("type") == "task_progress"
                          and "交付尚未就绪" in str(e.get("content") or "")]
                self.assertTrue(warned, "交付门报错必须播出来")
            finally:
                if t.is_alive():
                    handle.request_stop()
                    t.join(5)

    def test_gated_loop_clean_deliver_error_fails_instead_of_merging(self):
        with temp_dir() as root:
            verifier = "def verify(io, env):\n    return {'verdict': {'clean': True}}\n"
            stop_py = "def stop(io, env):\n    return True\n"
            deliver_py = "def deliver(io, env):\n    return {'error': '交付前提未齐：还缺 X'}\n"
            llm = ScriptedLLM(["不应调用模型"])
            ports = fw.Ports(client_factory=llm.factory)
            steps = [{"name": "干净交付", "paradigm": "gated-loop", "folder": "1_cerr",
                      "delivers": ["layout"], "budget": {"episodes": 2, "max_rounds": 2},
                      "deliver": "deliver.py:deliver"}]
            handle, _ = run_pkg(root, "gl_c_err", steps,
                                {"flow/1_cerr/prompt.md": "处理",
                                 "flow/1_cerr/verifier.py": verifier,
                                 "flow/1_cerr/stop.py": stop_py,
                                 "flow/1_cerr/deliver.py": deliver_py}, ports=ports)
            res = handle.run()
            self.assertEqual(res["status"], "failed", res)
            self.assertIn("交付未就绪", res["error"])
            self.assertIn("还缺 X", res["error"])
            self.assertNotIn("error", res["data"], "交付门的 error dict 不得当成成果并进数据总线")
            self.assertEqual(len(llm.requests), 0)

    def test_agent_contract_step_keeps_sees_values_intact_on_bus(self):
        with temp_dir() as root:
            seed_py = (
                "def run(io, env):\n"
                "    io.put(verdict={'clean': False, 'ng': 3}, checks=[1, 2, 3],\n"
                "           longstr='a' * 2000, target=7)\n"
                "    return {}\n"
            )
            contract_py = (
                "from framework.api import Record, Integer\n"
                "RECORD = Record(Integer('x', '取哪个数', default=0, minimum=0, maximum=20))\n"
            )
            tools_py = (
                "import json\n"
                "from framework.api import ToolSpec, openai_tool_schema\n"
                "def make_tools(data, env, io=None):\n"
                "    def _submit(args, state):\n"
                "        state['x'] = args.get('x')\n"
                "        return json.dumps({'ok': True})\n"
                "    return [ToolSpec(name='submit_x', description='交卷',\n"
                "                     parameters=openai_tool_schema({'x': {'type': 'integer'}}, ['x']),\n"
                "                     fn=_submit)]\n"
            )
            llm = ScriptedLLM([{"tool_calls": [{"name": "submit_x", "args": {"x": 5}}]}, "已交卷"])
            ports = fw.Ports(client_factory=llm.factory)
            steps = [
                {"name": "播种", "paradigm": "code", "folder": "1_seed",
                 "delivers": ["verdict", "checks", "longstr", "target"]},
                {"name": "找数", "paradigm": "agent", "folder": "2_pick",
                 "needs": ["verdict", "checks", "longstr", "target"],
                 "sees": ["verdict", "checks", "longstr", "target"], "delivers": ["x"],
                 "contract": "contract.py:RECORD", "budget": {"max_rounds": 3, "max_attempts": 1}},
            ]
            handle, _ = run_pkg(root, "ag_reflux", steps,
                                {"flow/1_seed/step.py": seed_py, "flow/2_pick/prompt.md": "找一个数",
                                 "flow/2_pick/contract.py": contract_py, "flow/2_pick/tools.py": tools_py},
                                ports=ports)
            res = handle.run()
            self.assertEqual(res["status"], "done", res)
            self.assertEqual(res["data"]["x"], 5)
            self.assertEqual(res["data"]["verdict"], {"clean": False, "ng": 3},
                             "契约步并账只能带契约字段：sees 里的容器不能被字符串化副本覆盖")
            self.assertEqual(res["data"]["checks"], [1, 2, 3])
            self.assertEqual(res["data"]["longstr"], "a" * 2000, "长串不得被截断加后缀后写回总线")

    def test_stop_criterion_exception_is_announced_not_silent(self):
        with temp_dir() as root:
            verifier = "def verify(io, env):\n    return {'verdict': {'clean': True}}\n"
            boom_stop = "def stop(io, env):\n    raise RuntimeError('判据写坏了：typo')\n"
            tools_py = (
                "from framework.api import ToolSpec, openai_tool_schema\n"
                "def make_tools(data, env, io=None):\n"
                "    def _fn(args, state):\n"
                "        state['note'] = 'did'\n"
                "        return '{\"ok\": true}'\n"
                "    return [ToolSpec(name='do_work', description='干活',\n"
                "                     parameters=openai_tool_schema({}, []), fn=_fn)]\n"
            )

            # A) 工具循环内、episode 边界、范式收尾三处 stop 都抛异常：按未满足继续，但必须播出来
            def handler(messages, kwargs):
                if not [m for m in messages if m.get("role") == "tool"]:
                    return {"tool_calls": [{"name": "do_work", "args": {}}]}
                return "做了"

            llm = ScriptedLLM(handler=handler)
            steps = [{"name": "坏判据", "paradigm": "gated-loop", "folder": "1_bad", "delivers": ["note"],
                      "budget": {"episodes": 2, "max_rounds": 2, "max_attempts": 1}}]
            handle, events = run_pkg(root, "gl_bad_stop", steps,
                                     {"flow/1_bad/prompt.md": "干活", "flow/1_bad/verifier.py": verifier,
                                      "flow/1_bad/stop.py": boom_stop, "flow/1_bad/tools.py": tools_py},
                                     ports=fw.Ports(client_factory=llm.factory))
            res = handle.run()
            self.assertEqual(res["status"], "done", res)
            problems = [str(e.get("content") or "") for e in events
                        if e.get("type") == "task_progress" and e.get("kind") == "problem"]
            self.assertTrue([p for p in problems if "停止判据" in p and "抛异常" in p],
                            f"判据抛异常必须播 problem 行，不能静默当 False：{problems}")
            self.assertNotIn("判据已满足", "\n".join(str(e.get("content") or "") for e in events))

            # B) 人环门的 ready 判据抛异常：本轮不问人也不调模型，但要播出来
            slots = (
                "def ready(io, env):\n    raise ValueError('ready 写坏了')\n"
                "def deliver_it(io, env):\n    return {'layout': 'L1'}\n"
            )
            llm2 = ScriptedLLM(["不该问人也不该调模型"])
            steps2 = [{"name": "坏ready", "paradigm": "gated-loop", "folder": "1_bready",
                       "budget": {"episodes": 2, "max_rounds": 1},
                       "with": {"human": {"enabled": True, "when": "clean",
                                          "ready": "human_slots.py:ready"}}}]
            handle2, events2 = run_pkg(root, "gl_bad_ready", steps2,
                                       {"flow/1_bready/prompt.md": "处理", "flow/1_bready/verifier.py": verifier,
                                        "flow/1_bready/stop.py": "def stop(io, env):\n    return True\n",
                                        "flow/1_bready/human_slots.py": slots},
                                       ports=fw.Ports(client_factory=llm2.factory))
            res2 = handle2.run()
            self.assertEqual(res2["status"], "done", res2)
            self.assertTrue([e for e in events2 if e.get("type") == "task_progress"
                             and "human.ready" in str(e.get("content") or "")],
                            "ready 判据抛异常必须播出来")
            self.assertFalse([e for e in events2 if e.get("type") == "checkpoint"], "ready 抛异常时不应空转问人")
            self.assertEqual(len(llm2.requests), 0, "stop 为真且门未就绪：不该调模型")

    def test_gated_loop_human_invalid_config_rejected(self):
        from framework.spec.load import load_flow
        from framework.spec.model import KernelError

        with temp_dir() as root:
            verifier = "def verify(io, env):\n    return {}\n"
            stop_py = "def stop(io, env):\n    return False\n"
            base_files = {"flow/1_hv/prompt.md": "p", "flow/1_hv/verifier.py": verifier,
                          "flow/1_hv/stop.py": stop_py}
            bad_humans = [
                {"when": "sometimes"},
                {"bogus_key": 1},
                {"ready": "../other.py:ready"},
                {"deliver": "missing.py:deliver"},
            ]
            for idx, hcfg in enumerate(bad_humans):
                steps = [{"name": "迭代", "paradigm": "gated-loop", "folder": "1_hv",
                          "budget": {"episodes": 2}, "with": {"human": hcfg}}]
                entry = write_task_pkg(root, f"bad_h_{idx}", steps, files=base_files)
                with self.assertRaises(KernelError, msg=f"{hcfg} 应被拒绝"):
                    load_flow(entry["flow_dir"])

    def test_collab_roles_submit_via_tools(self):
        with temp_dir() as root:
            def handler(messages, kwargs):
                tools = kwargs.get("tools") or []
                names = [t.get("function", {}).get("name") if isinstance(t, dict) else getattr(t, "name", "") for t in tools]
                submit_names = [n for n in names if n and ("submit" in n or "提交" in n or n.endswith("_submit"))]
                target = submit_names[0] if submit_names else (names[-1] if names else None)
                if target:
                    tool_def = next((t for t in tools if (t.get("function", {}).get("name") if isinstance(t, dict) else getattr(t, "name", "")) == target), None)
                    props = {}
                    if isinstance(tool_def, dict):
                        props = tool_def.get("function", {}).get("parameters", {}).get("properties", {})
                    args = {k: (["A"] if v.get("type") == "array" else ("方案甲" if "顺序" not in k else ["A", "B"])) for k, v in props.items()}
                    return {"tool_calls": [{"name": target, "args": args}]}
                return "已提交"

            llm = ScriptedLLM(handler=handler)
            ports = fw.Ports(client_factory=llm.factory)
            steps = [{
                "name": "互馈", "paradigm": "collab", "folder": "1_col",
                "collab": {
                    "rounds": 2, "max_no_improvement": 1, "goal": "提方案",
                    "writes": "panel",
                    "deliverable_role": "主笔",
                    "gate": "gate.py:gate",
                    "roles": [
                        {"name": "主笔", "system": "提出方案", "submit": {"方案": {"type": "string", "description": "方案"}}},
                    ],
                },
            }]
            gate_code = (
                "from framework.api import ScoreCard\n"
                "def gate(payload):\n"
                "    return ScoreCard(hard_ok=True, quality=8.0)\n"
            )
            handle, _ = run_pkg(root, "col_ok", steps,
                                {"flow/1_col/gate.py": gate_code},
                                ports=ports)
            res = handle.run()
            self.assertEqual(res["status"], "done", res)
            self.assertIn("panel", res["data"], res["data"])


if __name__ == "__main__":
    unittest.main()
