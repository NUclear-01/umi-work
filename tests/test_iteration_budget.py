# -*- coding: utf-8 -*-
"""迭代范式：时间预算、心跳、每轮小结、进展判定。

生成失控的形态：模型在「迭代求解」里**只输出一轮思考就没动静**，人只能手动中止。
思考型模型单轮就能烧掉上万 token，而框架既没有时间预算、也没有"这一轮到底有没有
进展"的概念，界面在两行 🛠️ 之间完全静默。

这四件事归框架管（不是每个任务自己写一遍）：

| 声明（flow.yaml 的 model:） | 治什么 |
|---|---|
| `heartbeat: 15`     | 生成期间每 15s 播一条"还在动"，别让人对着静止界面猜死活 |
| `episode_timeout`   | 单轮到点**掐断这次生成**，不让一次失控采样拖死整步 |
| `deadline`          | 整步到点不再迭代，带着已有结论继续（不是失败） |
| `progress: [工具名]` | "读过资料"不算进展，"提交新事实"才算；空转会被提醒并计数 |
"""

from __future__ import annotations

import pathlib
import shutil
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from framework.kernel.flow_yaml import load_flow  # noqa: E402
from framework.kernel.spec import KernelError  # noqa: E402
from framework.llm_node import NodeSpec, ToolSpec, run_node  # noqa: E402
from framework.testing import fake_multi_llm  # noqa: E402

fake_multi_llm()   # 干净机器（没填任何槽位）也能构造客户端：占位、不拨号

TMP = pathlib.Path(tempfile.mkdtemp(prefix="iter-"))


def _tool(name="run_tool"):
    return ToolSpec(name, "把当前方案交给程序复测",
                    {"type": "object", "properties": {}},
                    lambda args, state: '{"clean": false}')


class _Ctx:
    """假任务上下文：只收 progress 与心跳。"""

    def __init__(self):
        self.lines: list[str] = []

    def progress(self, text, kind=""):
        self.lines.append(str(text))

    def check_stopped(self):
        return None

    def emit(self, ev):
        return None

    def joined(self):
        return "\n".join(self.lines)


# ---------------------------------------------------------------- 假流式客户端

class _Delta:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _Choice:
    def __init__(self, delta, finish_reason=None):
        self.delta = delta
        self.finish_reason = finish_reason


class _Chunk:
    def __init__(self, delta, finish_reason=None):
        self.choices = [_Choice(delta, finish_reason)]
        self.usage = None


class _Stream:
    """按 delay 一条条吐出去的假流；chunk 里塞思考/正文增量。"""

    def __init__(self, n=30, delay=0.02, think="想", text=""):
        self.items = []
        for i in range(n):
            if think:
                self.items.append(_Chunk(_Delta(reasoning_content=think * 40)))
            if text:
                self.items.append(_Chunk(_Delta(content=text)))
        self.items.append(_Chunk(_Delta(content="结论：可以"), finish_reason="stop"))
        self.delay = delay
        self.closed = False

    def __iter__(self):
        for c in self.items:
            if self.delay:
                time.sleep(self.delay)
            yield c

    def close(self):
        self.closed = True


class _Completions:
    def __init__(self, factory):
        self.factory = factory

    def create(self, **kwargs):
        return self.factory(**kwargs)


class _Client:
    def __init__(self, factory):
        self.chat = type("C", (), {"completions": _Completions(factory)})()


def _spec(**kw):
    base = dict(name="决策节点", system="你是分析工程师", tools=[_tool()],
                max_rounds=2, max_attempts=1, stream=True, max_tokens=512, heartbeat=15.0)
    base.update(kw)
    return NodeSpec(**base)


# ---------------------------------------------------------------- 心跳

def test_heartbeat_proves_the_model_is_still_thinking():
    """两条都要：流一开就有一条（否则开局那一段仍是静止界面），
    以及超过 heartbeat 间隔之后还会再播（字数是真值，在往上涨）。"""
    ctx = _Ctx()
    cli = _Client(lambda **kw: _Stream(n=12, delay=0.03, think="嗯"))
    res = run_node(_spec(heartbeat=0.08), instruction="开始", base_state={},
                   ctx=ctx, client=cli)
    beats = [l for l in ctx.lines if "生成中" in l]
    assert beats, f"跑了 {res.rounds} 轮却没有一条心跳：{ctx.lines}"
    assert "生成中 0s" in beats[0], f"第一条该是开局那条 0s：{beats[0]}"
    assert len(beats) >= 2, f"跑了 0.36s 而间隔只有 0.08s，却只播了一条：{beats}"
    assert any("思考" in b for b in beats[1:]), f"后面该有带字数的那条：{beats}"


def test_heartbeat_off_is_silent():
    ctx = _Ctx()
    cli = _Client(lambda **kw: _Stream(n=12, delay=0.02, think="嗯"))
    run_node(_spec(heartbeat=0.0), instruction="开始", base_state={}, ctx=ctx, client=cli)
    assert not [l for l in ctx.lines if "生成中" in l], "heartbeat=0 还播心跳，就是没关掉"


# ---------------------------------------------------------------- 时间预算

def test_episode_deadline_cuts_a_runaway_generation():
    """到点必须**掐断**：不掐，一次思考失控的采样能把整步拖到天荒地老。"""
    ctx = _Ctx()
    stream = _Stream(n=400, delay=0.004, think="没完没了")   # 约 1.6s
    cli = _Client(lambda **kw: stream)
    node = _spec(heartbeat=0.0)
    node.deadline_at = time.monotonic() + 0.15
    t0 = time.monotonic()
    res = run_node(node, instruction="开始", base_state={}, ctx=ctx, client=cli)
    spent = time.monotonic() - t0
    assert res.timed_out, f"该被时间预算掐断，实际 ok={res.ok} msg={res.message}"
    assert not res.ok, "超时不该被当成「交出了可用结果」"
    assert spent < 1.0, f"掐断不彻底，花了 {spent:.1f}s"
    assert stream.closed, "流没关掉：连接会一直挂着"
    assert any("超过时间预算" in l for l in ctx.lines), ctx.lines


def test_silence_still_beats_and_can_be_cut():
    """上游静默（一个 chunk 都没有）时：心跳照发、deadline 照掐。

    心跳与 deadline 若只写在 `for chunk in stream` 的循环体里，上游一挂起就既没有
    心跳、也永远掐不断 —— 界面看上去就是"服务死了"，只能干等 SDK 的读超时。
    """
    class _Silent:
        """先吐一条，然后卡住不动（模型服务挂起的那种）。"""

        def __init__(self):
            self.closed = False

        def __iter__(self):
            yield _Chunk(_Delta(reasoning_content="想" * 40))
            time.sleep(2.0)
            yield _Chunk(_Delta(content="结论：可以"), finish_reason="stop")

        def close(self):
            self.closed = True

    ctx = _Ctx()
    stream = _Silent()
    node = _spec(heartbeat=0.1, max_rounds=1)
    node.deadline_at = time.monotonic() + 0.4
    t0 = time.monotonic()
    res = run_node(node, instruction="开始", base_state={}, ctx=ctx,
                   client=_Client(lambda **kw: stream))
    spent = time.monotonic() - t0
    assert res.timed_out, f"静默时也该被时间预算掐断：ok={res.ok} msg={res.message}"
    assert spent < 1.5, f"掐断不彻底：{spent:.1f}s"
    assert stream.closed, "流没关掉：连接会一直挂着"
    beats = [l for l in ctx.lines if "生成中" in l]
    assert len(beats) >= 3, f"静默期间没有心跳：{beats}"
    assert any("没有新内容" in b for b in beats), f"静默的心跳该说清是上游没动静：{beats}"


def test_round_summary_shows_what_the_model_actually_did():
    """每轮要有小结：调了哪些工具、有没有提交新事实（只有 🛠️ 就看不出空转）。"""
    ctx = _Ctx()
    cli = _Client(lambda **kw: _Stream(n=3, delay=0, think="想", text="好"))
    run_node(_spec(progress=("run_tool",), heartbeat=0.0),
             instruction="开始", base_state={}, ctx=ctx, client=cli)
    joined = ctx.joined()
    assert "📊" in joined, joined
    assert "思考" in joined and "用时" in joined, joined
    # 这轮只回了正文、没调工具 ⇒ 不该谎报"提交新事实"
    assert "不再调工具" in joined, joined


# ---------------------------------------------------------------- 声明层

def _flow(name: str, yaml: str, files: dict | None = None) -> pathlib.Path:
    d = TMP / name
    (d / "flow" / "1_agent").mkdir(parents=True, exist_ok=True)   # agent 步要有自己的文件夹
    (d / "flow" / "flow.yaml").write_text(yaml, encoding="utf-8")
    for rel, body in (files or {}).items():
        p = d / "flow" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
    return d / "flow"


AGENT_YAML = """
name: 迭代预算夹具
steps:
  - name: 迭代
    type: agent
    folder: 1_agent
    delivers: [decision]
    model:
      name: 决策
      episodes: 2
      max_rounds: 3
      heartbeat: 7
      episode_timeout: 90
      deadline: 600
      progress: [submit]
      nudge_after: 2
"""


def test_new_iteration_keys_are_declared_not_hardcoded():
    d = _flow("keys", AGENT_YAML)
    step = load_flow(d).step("迭代")
    ag = step.agent
    assert ag.heartbeat == 7.0, ag.heartbeat
    assert ag.episode_timeout == 90.0, ag.episode_timeout
    assert ag.deadline == 600.0, ag.deadline
    assert ag.progress == ("submit",), ag.progress      # 列表 → 元组
    assert ag.nudge_after == 2, ag.nudge_after


def test_nudge_after_not_declared_uses_framework_default():
    """不声明 = 用框架默认（不是"不提醒"）；默认值只有一处真值 `llm_node.NUDGE_AFTER`。"""
    from framework.llm_node import NUDGE_AFTER

    d = _flow("keys_default", AGENT_YAML.replace("nudge_after: 2\n", ""))
    assert load_flow(d).step("迭代").agent.nudge_after == -1, "未声明应留 -1"
    assert NodeSpec("n", "s").nudge_after == NUDGE_AFTER
    assert NodeSpec("n", "s", nudge_after=-1).nudge_after == NUDGE_AFTER
    assert NodeSpec("n", "s", nudge_after=0).nudge_after == 0, "0 = 显式关掉提醒"


def test_progress_accepts_a_bare_string():
    d = _flow("keys_str", AGENT_YAML.replace("progress: [submit]", "progress: submit"))
    assert load_flow(d).step("迭代").agent.progress == ("submit",)


def test_typo_in_a_budget_key_is_rejected_not_ignored():
    """拼错的 `episode_timout:` 必须当场红 —— 静默忽略等于预算根本不存在。"""
    d = _flow("keys_typo", AGENT_YAML.replace("episode_timeout: 90", "episode_timout: 90"))
    try:
        load_flow(d)
    except KernelError as e:
        assert "episode_timout" in str(e), e
        return
    raise AssertionError("model 里的未知键必须报错")


# ---------------------------------------------------------------- 进展判定与提醒

def test_stalled_episode_gets_a_nudge_next_round():
    """只读工具不算进展：下一轮开头必须被提醒"先交卷"，且界面上数得清空转。"""
    import framework.kernel.agent as K

    seen: list[str] = []

    def _fake_run_node(node, *, instruction, base_state, ctx=None, client=None, stop_when=None):
        seen.append(instruction)

        class _Out:
            ok = True
            message = "ok"
            values = {"decision": {}}
            changed = ["decision"]
            tools_called = ["read_facts"]        # 只读，没交卷
            timed_out = False
        return _Out()

    # 提醒阈值声明成 1：空转一轮，下一个 episode 就该带上提醒
    d = _flow("nudge", AGENT_YAML.replace("nudge_after: 2", "nudge_after: 1"))
    step = load_flow(d).step("迭代")

    class _IO:
        ctx = None
        workflow = type("W", (), {"base_dir": str(d.parent)})()

        def __init__(self):
            self.data = _D()
            self.step = step

        def task_dir(self):
            return d.parent

    class _D:
        def raw(self):
            return {"note": "当前结论"}

        def update(self, values, by=""):
            return None

    real = K.run_node
    K.run_node = _fake_run_node
    try:
        K.run_agent_step(step, _IO())
    finally:
        K.run_node = real

    assert len(seen) == 2, f"episodes=2 应问两次，实际 {len(seen)}"
    assert "只读资料" in seen[1] and "submit" in seen[1], \
        f"第二轮指令里没有「先交卷」的提醒：{seen[1][-160:]}"
    assert "只读资料" not in seen[0], "第一轮不该有提醒（还没有空转记录）"


def test_timeout_ends_iteration_instead_of_failing_the_step():
    """超时不该把整步判死：带着已有结论继续，比"任务失败"符合迭代语义。"""
    import framework.kernel.agent as K

    def _fake_run_node(node, *, instruction, base_state, ctx=None, client=None, stop_when=None):
        class _Out:
            ok = False
            message = "超过时间预算"
            values = {}
            changed = []
            tools_called = []
            timed_out = True
        return _Out()

    d = _flow("timeout_break", AGENT_YAML)
    step = load_flow(d).step("迭代")

    calls = {"n": 0}

    def _counting(*a, **kw):
        calls["n"] += 1
        return _fake_run_node(*a, **kw)

    class _IO:
        ctx = None
        workflow = type("W", (), {"base_dir": str(d.parent)})()

        def __init__(self):
            self.step = step

        def task_dir(self):
            return d.parent

        class data:
            @staticmethod
            def raw():
                return {}

            @staticmethod
            def update(values, by=""):
                return None

    real = K.run_node
    K.run_node = _counting
    try:
        out = K.run_agent_step(step, _IO())
    finally:
        K.run_node = real
    # 单个 episode 超时 ≠ 整步超时：夹具 episodes=2，所以第 1 轮超时后还会开第 2 轮；
    # 最后一轮仍超时 → 收束，返回已有结论（空）。整步 deadline 才是硬闸。
    assert calls["n"] == 2, f"episode 超时只该结束这一轮，不该一连抹掉后面所有轮：跑了 {calls['n']} 次"
    assert out == {}, f"超时收束应返回已有结论（空），实际 {out}"


def test_round_budget_exhaustion_is_not_reported_as_not_understood():
    """轮数用尽要说实话，不能套"没听懂这条指令，换个说法试试"。

    模型可能连着交了好几批校核、把超限值一路压下来，只是这一轮的来回次数用完了。
    这时报"没听懂这条指令"对用户是误导（话术来自参数抽取节点），对上层是误判
    （于是 episodes 全废）。
    """
    from framework.llm_node import _ShimCall, _ShimChoice, _ShimMsg, _ShimResp

    def _always_a_tool_call(**kw):
        return _ShimResp(_ShimChoice("tool_calls",
                                     _ShimMsg("", [_ShimCall("c1", "run_tool", "{}")])),
                         None)

    ctx = _Ctx()
    node = _spec(stream=False, max_rounds=2, max_attempts=1, heartbeat=0.0)
    res = run_node(node, instruction="开始", base_state={}, ctx=ctx,
                   client=_Client(_always_a_tool_call))
    assert not res.ok and res.exhausted, "轮数用尽要标 exhausted，让上层知道该开下一轮"
    assert "没听懂" not in res.message, res.message
    assert "来回次数用完" in res.message, res.message


def test_stalled_episode_ends_iteration_but_exhaustion_continues():
    """空转/失败可以终止；**轮次用尽必须进入下一个 episode**（episodes 的意义所在）。"""
    import framework.kernel.agent as K

    calls = {"n": 0}

    def _fake_run_node(node, *, instruction, base_state, ctx=None, client=None, stop_when=None):
        calls["n"] += 1

        class _Out:
            ok = calls["n"] > 1
            message = "这一轮的来回次数用完了（14 次）" if calls["n"] == 1 else "ok"
            values = {} if calls["n"] == 1 else {"decision": {"param_x": 120}}
            changed = [] if calls["n"] == 1 else ["decision"]
            tools_called = []
            timed_out = False
            exhausted = calls["n"] == 1
            rounds = node.max_rounds if calls["n"] == 1 else 2
        return _Out()

    d = _flow("exhausted_next", AGENT_YAML)
    step = load_flow(d).step("迭代")

    class _IO:
        ctx = None
        workflow = type("W", (), {"base_dir": str(d.parent)})()

        def __init__(self):
            self.step = step

        def task_dir(self):
            return d.parent

        class data:
            @staticmethod
            def raw():
                return {}

            @staticmethod
            def update(values, by=""):
                return None

    real = K.run_node
    K.run_node = _fake_run_node
    try:
        out = K.run_agent_step(step, _IO())
    finally:
        K.run_node = real
    assert calls["n"] == 2, f"轮次用尽后应该开第 2 个 episode，实际只跑了 {calls['n']} 次"
    assert out.get("decision"), f"第二个 episode 的结论应该交回来，实际 {out}"


def test_exhaustion_on_the_last_episode_collects_instead_of_failing():
    """最后一个 episode 也只是预算到了：收束交给人，不该把整步判死。"""
    import framework.kernel.agent as K

    calls = {"n": 0}

    def _fake_run_node(node, *, instruction, base_state, ctx=None, client=None, stop_when=None):
        calls["n"] += 1

        class _Out:
            ok = False
            message = "这一轮的来回次数用完了"
            values = {}
            changed = []
            tools_called = []
            timed_out = False
            exhausted = True
            rounds = node.max_rounds
        return _Out()

    d = _flow("exhausted_last", AGENT_YAML.replace("episodes: 2", "episodes: 3"))
    step = load_flow(d).step("迭代")

    class _IO:
        ctx = None
        workflow = type("W", (), {"base_dir": str(d.parent)})()

        def __init__(self):
            self.step = step

        def task_dir(self):
            return d.parent

        class data:
            @staticmethod
            def raw():
                return {}

            @staticmethod
            def update(values, by=""):
                return None

    real = K.run_node
    K.run_node = _fake_run_node
    try:
        out = K.run_agent_step(step, _IO())     # 不该抛，也不该提前退出
    finally:
        K.run_node = real
    assert calls["n"] == 3, f"三个 episode 都该被用到，实际 {calls['n']}"
    assert out == {}, f"预算耗尽应带空结论收束（由人在环定夺），实际 {out}"


def test_truncated_tool_arguments_are_never_run_as_empty():
    """参数被截断（生成断在 JSON 中间）绝不能退化成 {} 照跑。

    退化成 {} 的后果：工具白跑一趟回一句 error，模型以为交过卷了、事实却没刷新，
    下一轮照着旧账再想一遍。这里要求：工具一次都不被调用，并且带着原因重问。
    """
    from framework.llm_node import _ShimCall, _ShimChoice, _ShimMsg, _ShimResp

    ran, asked = [], {"n": 0}

    def _factory(**kw):
        asked["n"] += 1
        if asked["n"] == 1:
            return _ShimResp(_ShimChoice("tool_calls", _ShimMsg("", [
                _ShimCall("c1", "submit", '{"candidates":')])), None)
        return _ShimResp(_ShimChoice("stop", _ShimMsg("重发", [])), None)

    submit = ToolSpec("submit", "交方案", {"type": "object", "properties": {}},
                      lambda args, state: (ran.append(args), '{"clean": false}')[1])
    ctx = _Ctx()
    node = _spec(stream=False, max_rounds=3, max_attempts=1, heartbeat=0.0,
                 tools=[submit], progress=("submit",))
    run_node(node, instruction="开始", base_state={}, ctx=ctx, client=_Client(_factory))

    assert not ran, f"参数残缺却把工具跑了：{ran}"
    assert asked["n"] == 2, f"该带着原因重问一次，实际请求 {asked['n']} 次"
    assert any("参数不完整" in l for l in ctx.lines), ctx.lines


def test_a_tool_that_returns_an_error_is_not_progress():
    """工具回 error = 事实没被刷新：不能记成"提交了新事实"。

    按工具名记进展会让空转计数清零、该有的"先交卷"提醒被吞掉，人看到的却是
    "提交新事实 1 次" —— 一句假话。
    """
    from framework.llm_node import _ShimCall, _ShimChoice, _ShimMsg, _ShimResp

    asked = {"n": 0}

    def _factory(**kw):
        asked["n"] += 1
        if asked["n"] == 1:
            return _ShimResp(_ShimChoice("tool_calls", _ShimMsg("", [
                _ShimCall("c1", "submit", '{"pick": 3}')])), None)
        return _ShimResp(_ShimChoice("stop", _ShimMsg("结束", [])), None)

    submit = ToolSpec("submit", "交方案", {"type": "object", "properties": {}},
                      lambda args, state: '{"error": "candidates 要传数组"}')
    ctx = _Ctx()
    node = _spec(stream=False, max_rounds=3, max_attempts=1, heartbeat=0.0,
                 tools=[submit], progress=("submit",), nudge_after=1)
    res = run_node(node, instruction="开始", base_state={}, ctx=ctx, client=_Client(_factory))

    assert res.submitted == [], f"回了 error 却记成交出：{res.submitted}"
    assert any("提交失败" in l for l in ctx.lines), ctx.lines
    assert any("没交卷" in l for l in ctx.lines), f"该提醒它先交卷：{ctx.lines}"


def test_episode_progress_counts_only_what_was_really_submitted():
    """episode 之间那笔账也只认"真交出"：调过 submit 但一次都没交出，不算进展，
    下一轮必须被提醒先交卷（否则就是那句"提交新事实 1 次"的假话）。"""
    import framework.kernel.agent as K

    seen: list[str] = []

    def _fake_run_node(node, *, instruction, base_state, ctx=None, client=None, stop_when=None):
        seen.append(instruction)

        class _Out:
            ok = True
            message = "ok"
            values = {"decision": {}}
            changed = ["decision"]
            tools_called = ["submit"]        # 调过
            submitted = []                   # 但一次都没真交出（工具回 error）
            timed_out = False
        return _Out()

    d = _flow("submitted", AGENT_YAML.replace("nudge_after: 2", "nudge_after: 1"))
    step = load_flow(d).step("迭代")

    class _D:
        def raw(self):
            return {"note": "当前结论"}

        def update(self, values, by=""):
            return None

    class _IO:
        ctx = None
        workflow = type("W", (), {"base_dir": str(d.parent)})()

        def __init__(self):
            self.data = _D()
            self.step = step

        def task_dir(self):
            return d.parent

    real = K.run_node
    K.run_node = _fake_run_node
    try:
        K.run_agent_step(step, _IO())
    finally:
        K.run_node = real

    assert len(seen) == 2, f"episodes=2 应问两次，实际 {len(seen)} 次"
    assert "只读资料" in seen[1], \
        f"调过但没交出也该算空转，第二轮指令里却没有提醒：{seen[1][-160:]}"


def test_intra_episode_nudge_reaches_the_model_after_two_idle_rounds():
    """**同一个 episode 内**只读一轮不交卷，框架就该在对话里提醒（默认 1 轮）。

    只读工具返回的都是**全量事实**，读到第二轮往往是在重复读。默认值因此是 1：
    第 1 轮读资料、第 2 轮再读，两轮之间就该有提醒。
    """
    from framework.llm_node import _ShimCall, _ShimChoice, _ShimMsg, _ShimResp

    seen, calls = [], {"n": 0}

    def _factory(**kw):
        calls["n"] += 1
        seen.append(list(kw.get("messages") or []))
        if calls["n"] >= 2:                      # 被提醒之后立刻交卷
            return _ShimResp(_ShimChoice("stop", _ShimMsg("已交卷", [])), None)
        return _ShimResp(_ShimChoice("tool_calls", _ShimMsg("", [
            _ShimCall(f"c{calls['n']}", "read_docs", "{}")])), None)

    read = ToolSpec("read_docs", "读规则", {"type": "object", "properties": {}},
                    lambda args, state: '{"rules": "…"}')
    submit = ToolSpec("submit", "交方案", {"type": "object", "properties": {}},
                      lambda args, state: '{"clean": false}')
    ctx = _Ctx()
    node = _spec(stream=False, max_rounds=5, max_attempts=1, heartbeat=0.0,
                 tools=[read, submit], progress=("submit",), nudge_after=1)
    res = run_node(node, instruction="开始", base_state={}, ctx=ctx, client=_Client(_factory))

    assert calls["n"] == 2, f"应该读一轮、被提醒后交卷，实际请求 {calls['n']} 次"
    second = seen[1]
    nudges = [m for m in second if m.get("role") == "user" and "只读资料" in str(m.get("content"))]
    assert nudges, f"第 2 次请求的对话里该有提醒，实际 roles={[m.get('role') for m in second]}"
    assert "submit" in str(nudges[0]["content"]), "提醒必须点名该调哪个工具"
    assert "💡" in ctx.joined(), f"界面要播一条提醒，实际：{ctx.joined()[:200]}"
    early = [m for m in seen[0] if "只读资料" in str(m.get("content"))]
    assert not early, "还没空转，第 1 次请求里不该有提醒"


def test_nudge_after_zero_silences_the_hint():
    """`nudge_after: 0` = 明确不要提醒（有的步骤确实该慢慢读资料）。"""
    from framework.llm_node import _ShimCall, _ShimChoice, _ShimMsg, _ShimResp

    seen, calls = [], {"n": 0}

    def _factory(**kw):
        calls["n"] += 1
        seen.append(list(kw.get("messages") or []))
        if calls["n"] > 3:
            return _ShimResp(_ShimChoice("stop", _ShimMsg("结束", [])), None)
        return _ShimResp(_ShimChoice("tool_calls", _ShimMsg("", [
            _ShimCall(f"c{calls['n']}", "read_docs", "{}")])), None)

    read = ToolSpec("read_docs", "读规则", {"type": "object", "properties": {}},
                    lambda args, state: '{"rules": "…"}')
    ctx = _Ctx()
    node = _spec(stream=False, max_rounds=5, max_attempts=1, heartbeat=0.0,
                 tools=[read], progress=("submit",), nudge_after=0)
    run_node(node, instruction="开始", base_state={}, ctx=ctx, client=_Client(_factory))
    assert not any("只读资料" in str(m.get("content")) for ms in seen for m in ms), \
        "关掉了就不该出现提醒"
    assert "💡" not in ctx.joined()


if __name__ == "__main__":
    failed = 0
    try:
        for name, fn in sorted(globals().items()):
            if name.startswith("test_") and callable(fn):
                try:
                    fn()
                    print(f"PASS {name}")
                except AssertionError as e:
                    failed += 1
                    print(f"FAIL {name}\n  {e}")
                except Exception as e:            # noqa: BLE001
                    failed += 1
                    print(f"ERROR {name}\n  {type(e).__name__}: {e}")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{failed} failed")
    sys.exit(1 if failed else 0)
