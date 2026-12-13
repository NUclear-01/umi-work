# -*- coding: utf-8 -*-
"""单个 episode 超时 ≠ 整步超时。

`episode_timeout: 600` 只结束**这一轮**：刷新事实后开下一轮，`episodes: 7` 剩下的
机会不许一起抹掉。只有最后一轮 / 整步 `deadline: 1800` 到了才收束——否则整步预算
还剩一大半，框架却说"不再继续迭代"。
"""

from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import framework.kernel.agent as K  # noqa: E402
from framework.contract import Number, Record  # noqa: E402
from framework.kernel.spec import AgentSpec, Step, Workflow  # noqa: E402
from framework.testing import FakeCtx, fake_env, fake_io  # noqa: E402


class _Out:
    def __init__(self, *, ok=True, values=None, timed_out=False):
        self.ok = ok
        self.message = "超时" if timed_out else "ok"
        self.values = dict(values or {})
        self.changed = list(self.values)
        self.rounds = 1
        self.attempts = 1
        self.tools_called = []
        self.timed_out = timed_out
        self.exhausted = False


def _run(spec, results):
    step = Step("A", agent=spec)
    wf = Workflow([step])
    io = fake_io(FakeCtx(), step, wf)
    calls = []
    real = K.run_node

    def _fake(node, *, instruction, base_state, ctx=None, client=None, stop_when=None):
        calls.append(node)
        return results[min(len(calls) - 1, len(results) - 1)]

    K.run_node = _fake
    try:
        values = K.run_agent_step(step, io)
    finally:
        K.run_node = real
    return values, calls


def _spec(episodes):
    return AgentSpec(system="s", output=Record(Number("v", "v", 0)), episodes=episodes)


def test_timeout_continues_with_next_episode():
    values, calls = _run(_spec(3), [_Out(ok=False, timed_out=True),
                                    _Out(ok=False, timed_out=True),
                                    _Out(values={"v": 7})])
    assert len(calls) == 3, f"超时那一轮不该抹掉后面的 episode：只跑了 {len(calls)} 次"
    assert values == {"v": 7}, values


def test_last_episode_timeout_still_stops_cleanly():
    values, calls = _run(_spec(3), [_Out(ok=False, timed_out=True)])
    assert len(calls) == 3, calls
    assert values == {}, values


def test_single_episode_timeout_stops_after_one_call():
    values, calls = _run(_spec(1), [_Out(ok=False, timed_out=True)])
    assert len(calls) == 1, calls
    assert values == {}, values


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