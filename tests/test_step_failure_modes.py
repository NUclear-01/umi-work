# -*- coding: utf-8 -*-
"""步骤"没交出东西"时的收口：#3 引擎不许自己崩，#4 人在环步不许被一句闲聊打死。

两条都是**症状与原因无关**的失败：#3 报的是一句 AttributeError（和"步骤没 return"
毫无关系），#4 是人刚打的那段话白丢、整条任务终止。
"""

from __future__ import annotations

import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from framework.kernel.spec import Step, StepFailed, Workflow   # noqa: E402
from framework.llm_node import NodeSpec, ToolSpec, run_node     # noqa: E402
from framework.testing import FakeCtx, FakeModel, fake_multi_llm  # noqa: E402

fake_multi_llm()   # 干净机器（没填任何槽位）也能构造客户端：占位、不拨号


# ---------- #3 步骤正常返回 None ----------

def test_a_step_that_returns_nothing_does_not_crash_the_engine():
    """只 `io.put()` 不 return 的 code 步：跑成了，只是没交出字段。"""
    seen: list[str] = []

    def only_runs(io, env):
        seen.append("跑了")
        return None

    wf = Workflow([Step("只跑不交", run=only_runs),
                   Step("后", run=lambda io, env: {"ok": 1})])
    data = wf.run(FakeCtx())            # 以前这里抛 AttributeError: 'NoneType' has no 'keys'
    assert seen == ["跑了"], seen
    assert dict(data).get("ok") == 1, "后面的步骤该照常跑完"


def test_a_step_that_declares_but_returns_nothing_fails_with_a_real_message():
    """声明了 `delivers` 却什么都没交：当场说清楚，不许抛一句无关的 AttributeError。"""
    wf = Workflow([Step("上半", run=lambda io, env: None, gives=("wanted",))])
    try:
        wf.run(FakeCtx())
    except AttributeError as e:                      # 旧症状，必须不再出现
        raise AssertionError(f"引擎自己崩了：{e}")
    except StepFailed as e:
        assert "上半" in str(e) and "wanted" in str(e), e
    else:
        raise AssertionError("声明要写 wanted 却没写，居然一路放过去了")


# ---------- #4 模型只回话、不调工具 ----------

def _tool_node(max_rounds=6):
    return NodeSpec(
        name="人在环", system="x", record=None,
        tools=[ToolSpec("ask_human", "问人", {"type": "object", "properties": {}},
                        lambda a, s: json.dumps({"answer": "好"}))],
        max_rounds=max_rounds, max_attempts=1, stream=False, timeout=30.0)


def _nudged(messages) -> bool:
    return any(m.get("role") == "user" and "还没有调用任何工具" in str(m.get("content"))
               for m in messages)


def test_a_text_only_reply_gets_a_nudge_instead_of_ending_the_step():
    client = FakeModel([("text", "我先回答你：底图没问题"),
                        ("tool", "ask_human", {}),
                        ("text", "好，交卷")])
    res = run_node(_tool_node(), instruction="开始", base_state={}, ctx=None, client=client)
    assert client.calls == 3, f"该提醒一次再让它接着干，实际调了 {client.calls} 次"
    assert _nudged(client.requests[1]), "第二次请求里没带提醒"
    assert res.ok


def test_a_model_that_never_calls_a_tool_is_nudged_at_most_twice():
    client = FakeModel([("text", "一句"), ("text", "两句"), ("text", "三句"), ("text", "四句")])
    res = run_node(_tool_node(max_rounds=4), instruction="开始", base_state={},
                   ctx=None, client=client)
    assert client.calls == 3, f"提醒上限是两次，第三次该照旧收尾（实际 {client.calls} 次）"
    assert res.ok and not (res.values or {}), "没调工具就不该凭空交出字段"


def test_a_reply_after_a_tool_call_still_ends_the_step_normally():
    """调过工具之后的正文是正常收尾，不该再被提醒（不然白烧一轮）。"""
    client = FakeModel([("tool", "ask_human", {}), ("text", "好，交卷")])
    res = run_node(_tool_node(), instruction="开始", base_state={}, ctx=None, client=client)
    assert client.calls == 2, f"调过工具后的正文不该再触发提醒（实际 {client.calls} 次）"
    assert not _nudged(client.requests[1])
    assert res.ok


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
