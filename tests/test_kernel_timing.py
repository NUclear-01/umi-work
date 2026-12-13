# -*- coding: utf-8 -*-
"""框架级计时的测试（任务侧一行代码都不参与）。

三层：
    1. 采集器本身：span / 异常记账 / 聚合口径
    2. 引擎集成：跑一条 2 步的流程，自动出现 2 条 step 计时
    3. 结构性断言：LLM 与工具调用在框架里埋点（不在任务里）
"""

from __future__ import annotations

import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _support import task_packages as _task_packages  # noqa: E402
from _support import sandbox  # noqa: E402
from framework.kernel import Step, Workflow  # noqa: E402
from framework.timing import Recorder, span, summary  # noqa: E402


class FakeCtx:
    """最小可用 ctx：只实现引擎与计时会碰到的东西。"""

    def __init__(self):
        self.events = []
        self.steps = []
        self.plan_ = None
        self.outputs_dir = sandbox("timing-out")
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        self.artifact_count = 0

    # 引擎要的
    def emit(self, ev):
        self.events.append(ev)

    def progress(self, text, kind=""):
        self.events.append({"type": "task_progress", "text": text})

    def step(self, name):
        self.steps.append(name)

    def plan(self, steps, meta=None):
        self.plan_ = (list(steps), meta)

    def check_stopped(self):
        return None

    def artifact(self, filename, label=""):
        self.artifact_count += 1


# ---------------------------------------------------------------- 1 采集器


def test_span_records_seconds():
    rec = Recorder()
    with rec.span("step", "慢步骤"):
        t0 = time.perf_counter()
        time.sleep(0.05)
        manual = time.perf_counter() - t0
    items = rec.items()
    assert len(items) == 1
    t = items[0]
    assert t.kind == "step" and t.name == "慢步骤"
    # 下界跟"这次真的睡了多久"比，不跟 sleep 的参数比：Windows 的时钟粒度会把
    # `sleep(0.01)` 压到不足 10ms，写死 0.01 就是一条负载高时必炸的假红。
    assert t.seconds >= manual * 0.5, (t.seconds, manual)


def test_span_records_failure_but_reraises():
    rec = Recorder()
    try:
        with rec.span("step", "会炸"):
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    assert rec.items()[0].meta.get("ok") is False


def test_span_meta_can_be_enriched_inside():
    rec = Recorder()
    with rec.span("llm", "决策") as sp:
        sp.meta["rounds"] = 3
    assert rec.items()[0].meta["rounds"] == 3


def test_summary_aggregates_by_kind_and_name():
    rec = Recorder()
    for _ in range(3):
        with rec.span("tool", "run_tool"):
            time.sleep(0.001)
    with rec.span("step", "迭代求解"):
        time.sleep(0.001)
    s = {(r["kind"], r["name"]): r for r in rec.summary()}
    tool = s[("tool", "run_tool")]
    # 查的是"聚合算得对"，不是"sleep 够久"：count/total/avg/max 自洽即可。
    assert tool["count"] == 3 and tool["total"] > 0, tool
    assert tool["total"] >= tool["max"] - 1e-9, tool
    # summary() 把 total/avg/max 都 round 到 4 位，所以这里只能用**取整精度级**的容差，
    # 拿 1e-6 去卡是在考四舍五入，不是考聚合。
    assert abs(tool["avg"] * tool["count"] - tool["total"]) <= 1e-4 * tool["count"], tool
    assert tool["avg"] <= tool["max"]
    assert ("step", "迭代求解") in s


def test_sink_emits_event():
    got = []
    rec = Recorder(sink=got.append)
    with rec.span("step", "X"):
        pass
    assert got and got[0]["type"] == "task_timing"
    assert got[0]["name"] == "X" and "seconds" in got[0]


class _Ctx:
    """给 `span(ctx, ...)` 用的空 ctx（会自己建 Recorder）。"""


# ---------------------------------------------------------------- 2 引擎集成


def _wf():
    return Workflow([
        Step("第一步", gives=("a",), run=lambda io, env: {"a": 1}),
        Step("第二步", needs=("a",), gives=("b",), run=lambda io, env: {"b": 2}),
    ])


def test_engine_times_every_step():
    ctx = FakeCtx()
    _wf().run(ctx)
    rows = {(r["kind"], r["name"]): r for r in summary(ctx)}
    assert ("step", "第一步") in rows, rows
    assert ("step", "第二步") in rows, rows
    assert rows[("step", "第一步")]["count"] == 1
    # 事件也外发了
    assert any(e.get("type") == "task_timing" for e in ctx.events)


def test_engine_times_each_retry_attempt():
    """重试会计成多条（attempt 在 meta 里），不会把 3 次合成一次。"""
    ctx = FakeCtx()
    calls = {"n": 0}

    def flaky(io, env):
        calls["n"] += 1
        if calls["n"] < 2:
            raise RuntimeError("第一次失败")
        return {"c": 1}

    Workflow([Step("重试步", retry=1, run=flaky)]).run(ctx)
    rows = [r for r in summary(ctx) if r["name"] == "重试步"]
    assert rows and rows[0]["count"] == 2, rows


# ---------------------------------------------------------------- 3 结构断言


def test_llm_and_tool_are_instrumented_in_the_framework():
    """埋点必须在框架里：`agent.py` 计 llm，`llm_node.py` 计 tool。"""
    agent_src = (ROOT / "framework" / "kernel" / "agent.py").read_text(encoding="utf-8")
    node_src = (ROOT / "framework" / "llm_node.py").read_text(encoding="utf-8")
    assert '_time_span(ctx, "llm"' in agent_src
    assert '_time_span(ctx, "tool"' in node_src


def test_task_package_does_not_hand_roll_timing():
    """**我们自己写的**任务代码里不许掐表 —— 那是框架的事。

    范围：`domain/` `runtime/` `flow/`（这三层是我们维护的）。
    `tool/` 是原样搬来的工程脚本（黑盒、只在 worker 子进程里跑），不在此列。

    区别对待两种"时间"：
        perf_counter / monotonic / process_time   → 量时长，**禁止**
        time.time()                              → 打时间戳，只允许 `runtime/state.py`
    """
    own_dirs = [pkg / d for pkg in _task_packages() for d in ("domain", "runtime", "flow")]
    bad = []
    for base in own_dirs:
        if not base.is_dir():
            continue
        for p in base.rglob("*.py"):
            if "__pycache__" in p.parts:
                continue
            if "legacy" in p.parts:        # legacy 内核，不归我们管
                continue
            if "toolchain" in p.parts:     # 原样搬来的工程脚本（外部工具链，不归框架管）
                continue
            src = p.read_text(encoding="utf-8")
            for needle in ("perf_counter(", "monotonic(", "process_time("):
                if needle in src:
                    bad.append(f"{p.relative_to(ROOT)}: {needle}")
            if "time.time(" in src and p.name != "state.py":
                bad.append(f"{p.relative_to(ROOT)}: time.time()（只有 runtime/state 可以打时间戳）")
    assert not bad, "任务层出现了手写计时：" + "；".join(bad)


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