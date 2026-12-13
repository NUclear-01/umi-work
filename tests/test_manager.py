# -*- coding: utf-8 -*-
"""Manager 状态机的闸：阶段转移、快照、落盘垫底、只读咨询的流式协议。

为什么这些要钉：Manager 是流程之外的第二套状态，它一旦"跳到假状态"（比如人还挂着
一问就显示执行中），用户问"现在到哪了"得到的答案就是假的 —— 而假答案比没有答案更贵。
"""

from __future__ import annotations

import ast
import json
import pathlib
import sys
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from framework.manager import (  # noqa: E402
    PHASES, ManagerMachine, brief, build_messages, stream_answer,
    RELAY_MARK, RelayInbox, relay_of, drop_relay, split_relay, worker_reply,
)
from framework.testing import fake_multi_llm  # noqa: E402

fake_multi_llm()   # 干净机器（没填任何槽位）也能构造客户端：占位、不拨号

SRC = ROOT / "framework" / "manager.py"


def _machine():
    m = ManagerMachine()
    m.feed({"type": "task_start", "task_id": "demo", "name": "演示任务"})
    m.feed({"type": "task_plan", "steps": ["甲", "乙", "丙"],
            "meta": [{"kind": "code"}, {"kind": "code", "console": True},
                     {"kind": "agent"}]})
    return m


# ---------- 阶段转移 ----------

def test_phase_walks_the_real_event_order():
    m = _machine()
    assert m.snapshot()["phase"] == "preparing"
    m.feed({"type": "task_step", "index": 0, "label": "甲", "total": 3})
    assert m.snapshot()["phase"] == "running"
    m.feed({"type": "checkpoint", "prompt": "确认一下", "mode": "text"})
    assert m.snapshot()["phase"] == "awaiting"
    m.feed({"type": "checkpoint_resolved", "content": "可以"})
    assert m.snapshot()["phase"] == "running"
    m.feed({"type": "task_done", "status": "done"})
    snap = m.snapshot()
    assert snap["phase"] == "done" and snap["terminal"] is True
    assert [s["state"] for s in snap["steps"]] == ["done", "done", "done"]


def test_illegal_transition_is_ignored():
    """没启动就来的检查点不许把状态拽到"在等人"：那一问根本没人发。"""
    m = ManagerMachine()
    m.feed({"type": "checkpoint", "prompt": "谁问的？"})
    snap = m.snapshot()
    assert snap["phase"] == "idle"
    assert snap["waiting"] is None
    assert snap["activity"] == ""


def test_terminal_event_is_authoritative_even_without_a_start():
    """终态事件是权威的：机器没看见 task_start（重启后补喂）也得落到位。"""
    m = ManagerMachine()
    m.feed({"type": "task_done", "status": "done"})
    assert m.snapshot()["phase"] == "done"


def test_step_event_while_awaiting_does_not_resume():
    """人还挂着一问时来的步骤事件，不许把"在等人"抹掉。"""
    m = _machine()
    m.feed({"type": "task_step", "index": 0, "label": "甲", "total": 3})
    m.feed({"type": "checkpoint", "prompt": "确认一下"})
    m.feed({"type": "task_step", "index": 1, "label": "乙", "total": 3})
    snap = m.snapshot()
    assert snap["phase"] == "awaiting"
    assert snap["step"]["index"] == 1


def test_abort_moves_to_stopping_and_stays_there():
    m = _machine()
    m.feed({"type": "task_step", "index": 0, "label": "甲", "total": 3})
    m.feed({"type": "task_abort", "content": "已请求中止"})
    assert m.snapshot()["phase"] == "stopping"
    assert m.snapshot()["stop_requested"] is True
    m.feed({"type": "task_step", "index": 1, "label": "乙", "total": 3})
    assert m.snapshot()["phase"] == "stopping"
    m.feed({"type": "task_done", "status": "stopped"})
    assert m.snapshot()["phase"] == "stopped"


def test_failed_run_marks_the_current_step_halted():
    m = _machine()
    m.feed({"type": "task_step", "index": 1, "label": "乙", "total": 3})
    m.feed({"type": "task_error", "status": "failed", "content": "炸了"})
    snap = m.snapshot()
    assert snap["phase"] == "failed"
    assert [s["state"] for s in snap["steps"]] == ["done", "halted", "pending"]


def test_a_new_run_starts_from_a_clean_machine():
    m = _machine()
    m.feed({"type": "task_step", "index": 0, "label": "甲", "total": 3})
    m.feed({"type": "task_artifact", "filename": "a.dxf"})
    m.feed({"type": "task_done", "status": "done"})
    m.feed({"type": "task_start", "task_id": "demo2", "name": "第二条"})
    snap = m.snapshot()
    assert snap["phase"] == "preparing"
    assert snap["artifact_count"] == 0 and snap["steps"] == []
    assert snap["task_id"] == "demo2"


def test_activity_tracks_program_and_model():
    m = _machine()
    m.feed({"type": "task_step", "index": 1, "label": "乙", "total": 3})
    m.feed({"type": "task_console_begin", "cmdline": ["python", "x.py"], "label": "生成链"})
    assert m.snapshot()["activity"] == "program"
    m.feed({"type": "task_console_end", "exit_code": 0})
    assert m.snapshot()["activity"] == "compute"
    m.feed({"type": "task_reasoning", "content": "想…", "round": 1, "channel": "content"})
    assert m.snapshot()["activity"] == "model"
    m.feed({"type": "task_reasoning", "content": "", "round": 1, "channel": "content",
            "done": True})
    assert m.snapshot()["activity"] == "compute"


def test_unknown_and_malformed_events_are_ignored():
    m = _machine()
    before = m.snapshot()
    m.feed({"type": "task_data"})
    m.feed({"type": "没这种事件"})
    m.feed("不是字典")
    m.feed(None)
    after = m.snapshot()
    assert after["phase"] == before["phase"] and after["steps"] == before["steps"]


# ---------- 落盘垫底 ----------

def test_restore_from_persisted_task_state():
    m = ManagerMachine()
    m.restore({
        "status": "waiting", "task_id": "demo", "task_name": "演示任务",
        "started_at": 1000.0,
        "flow": {"steps": ["甲", "乙"], "meta": [{"kind": "code"}, {"kind": "agent"}],
                 "index": 1},
        "checkpoint": {"mode": "form", "prompt": "填参数"},
        "usage": {"prompt": 10, "completion": 4, "calls": 1},
        "rail": [{"kind": "artifact", "filename": "a.dxf", "label": "甲", "step": 0},
                 {"kind": "input", "prompt": "填参数"}],
        "progress": ["第一行", "第二行"],
        "console_meta": {"state": "exit", "label": "生成链", "exit_code": 0},
    })
    snap = m.snapshot()
    assert snap["phase"] == "awaiting"
    assert snap["waiting"]["prompt"] == "填参数"
    assert snap["step"]["index"] == 1 and snap["step"]["kind"] == "agent"
    assert snap["artifact_count"] == 1
    assert snap["usage"]["calls"] == 1
    assert snap["last_note"] == "第二行"


def test_restore_of_a_finished_run_lands_on_its_terminal_phase():
    m = ManagerMachine()
    m.restore({"status": "stopped", "flow": {"steps": ["甲"], "index": 0}})
    snap = m.snapshot()
    assert snap["phase"] == "stopped" and snap["terminal"] is True
    assert [s["state"] for s in snap["steps"]] == ["halted"]


def test_restore_ignores_garbage():
    m = ManagerMachine()
    m.restore(None)
    m.restore({"status": "胡说八道"})
    assert m.snapshot()["phase"] == "idle"


# ---------- 给模型的那几行字 ----------

def test_brief_only_says_what_the_snapshot_has():
    text = brief(ManagerMachine().snapshot())
    assert "未启动" in text
    assert "还没有进入任何步骤" in text
    assert "当前步：第" not in text          # 没进过步骤就不许编一个


def test_brief_reports_step_waiting_and_artifacts():
    m = _machine()
    m.feed({"type": "task_step", "index": 2, "label": "丙", "total": 3})
    m.feed({"type": "task_artifact", "filename": "丙.dxf"})
    m.feed({"type": "checkpoint", "prompt": "交付确认"})
    text = brief(m.snapshot())
    assert "第 3/3 步「丙」" in text and "类型 agent" in text
    assert "在等谁：交付确认" in text
    assert "丙.dxf" in text


def test_build_messages_puts_snapshot_in_system_and_question_last():
    m = _machine()
    m.feed({"type": "task_step", "index": 0, "label": "甲", "total": 3})
    history = [{"role": "user", "content": f"旧问{i}"} for i in range(12)]
    msgs = build_messages(m.snapshot(), history, "现在到哪了？")
    assert msgs[0]["role"] == "system"
    assert "状态机快照" in msgs[0]["content"] and "甲" in msgs[0]["content"]
    assert msgs[-1] == {"role": "user", "content": "现在到哪了？"}
    assert len(msgs) == 1 + 8 + 1             # 历史只留最近 8 条


def test_manager_never_asks_the_model_to_act():
    """只读：系统提示里必须写明不能改任务、不能中止、不能调工具。"""
    msgs = build_messages(ManagerMachine().snapshot(), [], "停掉它")
    system = msgs[0]["content"]
    for word in ("不能改任务", "不能中止任务", "不能调工具", "只依据快照"):
        assert word in system, f"系统提示少了这条约束：{word}"


# ---------- 流式协议 ----------

class _Delta:
    def __init__(self, content=None, reasoning=None):
        self.content = content
        self.reasoning_content = reasoning


class _Choice:
    def __init__(self, delta):
        self.delta = delta
        self.finish_reason = None


class _Chunk:
    def __init__(self, choices=None, usage=None):
        self.choices = choices or []
        self.usage = usage


class _FakeCompletions:
    def __init__(self, chunks, error=None):
        self._chunks = chunks
        self._error = error
        self.kwargs = None

    def create(self, **kw):
        self.kwargs = kw
        if self._error is not None:
            raise self._error
        return iter(self._chunks)


def _fake_client(chunks, error=None):
    completions = _FakeCompletions(chunks, error)
    client = types.SimpleNamespace(model="fake-model",
                                   chat=types.SimpleNamespace(completions=completions))
    return client, completions


def test_stream_answer_speaks_the_chat_protocol():
    chunks = [
        _Chunk([_Choice(_Delta(reasoning="先看看"))]),
        _Chunk([_Choice(_Delta(content="现在在"))]),
        _Chunk([_Choice(_Delta(content="第 2 步"))]),
        _Chunk([], usage=types.SimpleNamespace(prompt_tokens=11, completion_tokens=5)),
    ]
    client, completions = _fake_client(chunks)
    events = []
    answer = stream_answer("到哪了？", _machine().snapshot(), [], events.append,
                           client=client)
    assert answer == "现在在第 2 步"
    kinds = [e["type"] for e in events]
    assert kinds[0] == "turn_start" and kinds[-1] == "final_answer"
    assert kinds.count("thinking") == 2 and kinds.count("reasoning") == 1
    final = events[-1]
    assert final["content"] == "现在在第 2 步"
    assert final["usage"]["prompt"] == 11 and final["usage"]["total"] == 16
    assert completions.kwargs["stream"] is True
    assert completions.kwargs["model"] == "fake-model"


def test_stream_answer_reports_an_empty_response_as_an_error():
    client, _ = _fake_client([_Chunk([_Choice(_Delta(reasoning="只想不说"))])])
    events = []
    assert stream_answer("到哪了？", ManagerMachine().snapshot(), [], events.append,
                         client=client) == ""
    assert events[-1]["type"] == "error"
    assert "没有给出正文" in events[-1]["content"]


def test_stream_answer_never_leaks_the_raw_exception():
    client, _ = _fake_client([], error=RuntimeError("connect http://10.0.0.1:8080/v1 failed"))
    events = []
    assert stream_answer("到哪了？", ManagerMachine().snapshot(), [], events.append,
                         client=client) == ""
    content = events[-1]["content"]
    assert events[-1]["type"] == "error"
    assert "10.0.0.1" not in content and "RuntimeError" in content


def test_manager_stays_out_of_the_flow_and_the_tasks():
    """流程之外：模块不许 import 注册表 / 内核 / 任务包，也不许出现 flow.yaml。"""
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    banned = {"registry", "kernel", "tasks", "engine", "spec"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or ""]
        else:
            continue
        for name in names:
            parts = set(name.split("."))
            assert not (parts & banned), f"Manager 不该 import {name}"
    assert "flow.yaml" not in SRC.read_text(encoding="utf-8").split('"""')[2]


def test_every_phase_has_a_label():
    from framework.manager import PHASE_LABELS
    assert set(PHASES) == set(PHASE_LABELS)


# ---------- 传话人：Manager → 作业 Agent ----------

FIXTURE = ROOT / "tests" / "fixtures" / "flow_yaml_features"


def test_split_relay_recognises_the_marker_line():
    note, plain = split_relay("【转述】\n先把末端的角度放保守一点")
    assert note == "先把末端的角度放保守一点" and plain == ""


def test_split_relay_accepts_inline_marker():
    note, _ = split_relay("【转述】别动 A_01")
    assert note == "别动 A_01"


def test_split_relay_leaves_plain_answers_alone():
    note, plain = split_relay("现在到第 5/7 步「迭代求解」。")
    assert note is None and plain.startswith("现在到第")


def test_inbox_only_accepts_while_the_loop_is_open():
    box = RelayInbox()
    assert box.post("早点收手") is None          # 通道关着：收了也送不进去
    box.set_active(True)
    ev = box.post("早点收手")
    assert ev["kind"] == "posted" and box.snapshot()["pending"] == 1
    box.set_active(False)
    assert box.post("再来一句") is None


def test_drain_hands_notes_over_once_and_records_delivery():
    box = RelayInbox()
    box.set_active(True)
    box.post("甲")
    box.post("乙")
    assert box.drain() == ["甲", "乙"]
    assert box.drain() == []                    # 取走就没了，不许重复注入
    kinds = [e["kind"] for e in box.snapshot()["events"]]
    assert kinds == ["posted", "posted", "delivered"]
    assert box.snapshot()["pending"] == 0


def test_inbox_events_are_capped_but_seq_keeps_counting():
    box = RelayInbox()
    box.set_active(True)
    for i in range(20):
        box.post(f"第{i}句")
    snap = box.snapshot()
    assert len(snap["events"]) == 12 and snap["seq"] == 20


def test_brief_reports_the_relay_channel():
    snap = ManagerMachine().snapshot()
    assert "转述通道" not in brief(snap)         # 没接信箱就别编一条通道
    snap["relay"] = {"active": True, "pending": 2}
    assert "转述通道：开着" in brief(snap) and "待转述 2 条" in brief(snap)
    snap["relay"] = {"active": False, "pending": 0}
    assert "转述通道：关着" in brief(snap)


def test_system_prompt_teaches_the_relay_protocol():
    msgs = build_messages(ManagerMachine().snapshot(), [], "告诉它别动 A_01")
    system = msgs[0]["content"]
    assert RELAY_MARK in system
    assert "转述通道：开着" in system and "忠实转述" in system


def _node_with_inbox(hook):
    from framework.llm_node import NodeSpec, ToolSpec
    return NodeSpec(
        name="迭代", system="x", record=None,
        tools=[ToolSpec("ping", "校核", {"type": "object", "properties": {}},
                        lambda a, s: json.dumps({"ok": True}))],
        max_rounds=6, max_attempts=1, stream=False, timeout=30.0,
        manager_inbox=hook)


def _drain_hook(box):
    def _hook():
        notes = box.drain()
        return "📨 用户通过 Manager 转述：" + "；".join(notes) if notes else ""
    return _hook


def test_loop_injects_manager_note_before_next_sampling():
    from framework.llm_node import run_node
    from framework.testing import FakeModel
    box = RelayInbox()
    box.set_active(True)
    box.post("fore 端保守一点")
    client = FakeModel([("tool", "ping", {}), ("text", "好")])
    res = run_node(_node_with_inbox(_drain_hook(box)), instruction="开始",
                   base_state={}, ctx=None, client=client)
    assert res.ok
    assert not any("fore 端保守一点" in m["content"] for m in client.requests[0])
    assert any(m["role"] == "user" and "fore 端保守一点" in m["content"]
               for m in client.requests[1]), "转述没赶在下一次采样前进对话"


def test_loop_does_not_repeat_a_drained_note():
    from framework.llm_node import run_node
    from framework.testing import FakeModel
    box = RelayInbox()
    box.set_active(True)
    box.post("只说一次")
    client = FakeModel([("tool", "ping", {}), ("tool", "ping", {}), ("text", "好")])
    run_node(_node_with_inbox(_drain_hook(box)), instruction="开始",
             base_state={}, ctx=None, client=client)
    hits = sum("只说一次" in m["content"] for m in client.requests[2])
    assert hits == 1, f"同一句转述被注入了 {hits} 次"


def _io_for(wf, step, ctx):
    class _Data:
        def __init__(self):
            self.d = {"seed": 17}

        def raw(self):
            return dict(self.d)

        def update(self, patch, by=""):
            self.d.update(patch)

    class _IO:
        workflow = wf

        def __init__(self):
            self.ctx = ctx
            self.data = _Data()
            self.step = step

        def raw(self):
            return self.data.raw()

        def task_dir(self):
            return str(FIXTURE)

    return _IO()


def test_agent_step_opens_and_closes_the_relay_channel():
    from framework.kernel import agent as K
    from framework.kernel.flow_yaml import load_flow
    from framework.testing import FakeCtx
    wf = load_flow(FIXTURE.resolve())
    step = wf.step("判一判")
    ctx = FakeCtx()
    ctx.sid = "relay-window-test"
    seen = {}
    real = K.run_node

    def _capture(node, **kw):
        seen["active"] = relay_of(ctx.sid).active
        seen["hook"] = callable(node.manager_inbox)

        class _Out:
            ok = True
            message = "ok"
            values = {"score": 1}
            changed = ["score"]
            tools_called = []
            rounds = 1
            attempts = 1
            timed_out = False
            exhausted = False
        return _Out()

    K.run_node = _capture
    try:
        K.run_agent_step(step, _io_for(wf, step, ctx))
        assert seen["active"] is True, "迭代期间转述通道必须开着"
        assert seen["hook"] is True, "轮循环没拿到 Manager 的传话接口"
        assert relay_of(ctx.sid).active is False, "整步退出后通道必须关上"
    finally:
        K.run_node = real
        drop_relay(ctx.sid)


def test_relay_hook_acks_once_per_batch():
    from framework.kernel import agent as K
    from framework.testing import FakeCtx, FakeModel
    box = RelayInbox()
    box.set_active(True)
    box.post("甲")
    box.post("乙")
    client = FakeModel([("text", "收到，这一轮就照办")])
    hook = K._manager_inbox(box, FakeCtx(), types.SimpleNamespace(name="迭代求解"),
                            client, types.SimpleNamespace(scope=None, model=None))
    text = hook()
    assert "甲" in text and "乙" in text and "Manager 转述" in text
    assert client.calls == 1, "一批转述只该回应一次"
    acks = [e for e in box.snapshot()["events"] if e["kind"] == "ack"]
    assert len(acks) == 1 and "收到" in acks[0]["text"]
    assert hook() == "" and client.calls == 1    # 没话了就不再回应


def test_ack_failure_is_recorded_honestly():
    from framework.kernel import agent as K
    from framework.testing import FakeCtx

    def _boom(**kw):
        raise RuntimeError("connect http://10.0.0.1:8080/v1 failed")

    client = types.SimpleNamespace(
        model="m", chat=types.SimpleNamespace(completions=types.SimpleNamespace(create=_boom)))
    box = RelayInbox()
    K._ack_once(box, FakeCtx(), types.SimpleNamespace(name="步"), client,
                types.SimpleNamespace(scope=None, model=None), ["甲"])
    acks = [e for e in box.snapshot()["events"] if e["kind"] == "ack"]
    assert len(acks) == 1 and "RuntimeError" in acks[0]["text"]
    assert "10.0.0.1" not in acks[0]["text"]


def test_worker_reply_is_one_independent_call():
    from framework.testing import FakeModel
    client = FakeModel([("text", "收到，会照办")])
    text, usage = worker_reply(client, "m", "别动 A_01", "迭代求解")
    assert text == "收到，会照办" and client.calls == 1
    msgs = client.requests[0]
    assert msgs[0]["role"] == "system" and "作业 Agent" in msgs[0]["content"]
    assert "别动 A_01" in msgs[-1]["content"]
    assert usage["total"] == 0                   # 假后端没回 usage 就不猜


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
