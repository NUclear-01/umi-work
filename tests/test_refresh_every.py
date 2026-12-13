# -*- coding: utf-8 -*-
"""`model.refresh_every`：事实按 episode 刷，还是按每次工具往返刷。

要治的症状：一个 episode 里 `max_rounds: 14` 次来回，模型自己提交了几批校核，结论只写进
任务的运行态。到第 5 次来回时它**看不见**第 3 次测出来的数（那些 tool 消息早已掉出注意
范围），于是"重新看一眼事实再规划"退化成"凭草稿重新想一遍"。

必须钉住的几条：
  · 默认口径 `episode` **不装**钩子 —— 这条能力出现之前的行为一字不变（别的任务不受影响）；
  · `round` 时卡片说的是"变了什么"，一个字都没变就**不插话**（一轮塞一条已经够多了）；
  · 措辞优先用任务写在 refresh 同文件里的 `note`（框架只会按键名比差异，说人话是领域的事）；
  · 钩子坏了不许把整步带崩（播一行 ⚠️ 当这轮没事实），但**用户停止**不许被吞掉；
  · 插入点真的在 llm_node 的轮循环里 —— 用假客户端数"第二条请求里多了一条 user 消息"。

夹具是 `tests/fixtures/flow_yaml_features/` 的「判一判」：框架特性不寄生在业务包上。
"""

from __future__ import annotations

import json
import pathlib
import sys
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import _support as S                                    # noqa: E402
from framework.context import TaskStopped               # noqa: E402
from framework.kernel import agent as K                 # noqa: E402
from framework.kernel.flow_yaml import load_flow        # noqa: E402
from framework.kernel.spec import KernelError           # noqa: E402
from framework.testing import FakeCtx, FakeModel, fake_multi_llm  # noqa: E402

fake_multi_llm()   # 干净机器（没填任何槽位）也能构造客户端：占位、不拨号

FIXTURE = ROOT / "tests" / "fixtures" / "flow_yaml_features"


# ——— 夹具与假件 ————————————————————————————————————————————————

def _io_for(wf, step, data=None):
    """`run_agent_step` 认的最小门面（形状抄 `test_workflow_builds` 的同名替身）。"""

    class _Data:
        def __init__(self):
            self.d = dict(data if data is not None else {"seed": 17, "note_text": "旧话"})

        def raw(self):
            return dict(self.d)

        def update(self, patch, by=""):
            self.d.update(patch)

    class _Ctx:
        def __init__(self):
            self.lines: list[tuple[str, str]] = []

        def progress(self, text, kind=""):
            self.lines.append((str(text), kind))

    class _IO:
        workflow = wf

        def __init__(self, st):
            self.ctx = _Ctx()
            self.data = _Data()
            self.step = st

        def raw(self):
            return self.data.raw()

        def task_dir(self):
            return str(FIXTURE)

    return _IO(step)


def _capturing_run_node(seen: list):
    """换掉 `run_node`，只为拿到框架真正交给它的那个 `NodeSpec`。"""
    def _fn(node, *, instruction, base_state, ctx=None, client=None, stop_when=None):
        seen.append(node)

        class _Out:
            ok = True
            message = "ok"
            values = {"score": 61}
            changed = ["score"]
            tools_called: list = []
            rounds = 1
            attempts = 1
            timed_out = False
        return _Out()
    return _fn


def _run_with(step, io, seen):
    real = K.run_node
    K.run_node = _capturing_run_node(seen)
    try:
        K.run_agent_step(step, io)
    finally:
        K.run_node = real


# ——— 1. 口径与安装 ——————————————————————————————————————————————

class _Store:
    """只给 `_round_refresher` 用的最小运行态（`data_of(io)` 取的是 `io.data`）。"""

    def __init__(self, d: dict):
        self.d = dict(d)

    def raw(self):
        return dict(self.d)

    def update(self, patch, by=""):
        self.d.update(patch)


def _bare_io(d: dict):
    return SimpleNamespace(data=_Store(d), step=SimpleNamespace(name="判"),
                           workflow=None, ctx=FakeCtx())


def _refresher(state: dict, fresh: dict, keys=("verdict",), note=None):
    """直接造一个 `before_round` 闭包：不经过流程，只验这张卡该说什么。"""
    step = SimpleNamespace(name="判",
                           resolve_refresh_note=lambda base_dir="": note)
    io = _bare_io(state)
    once = K._round_refresher(step, io, None, "",
                              lambda io_, env_: dict(fresh), list(keys))
    return once, io

def test_round_cadence_installs_the_card():
    wf = load_flow(FIXTURE.resolve())
    step = wf.step("判一判")
    assert step.agent.refresh_every == "round", "夹具声明了 round，说明解析没落到默认值"
    io = _io_for(wf, step)
    seen: list = []
    _run_with(step, io, seen)
    assert callable(getattr(seen[0], "before_round", None)), "round 口径没装事实钩子"


def test_default_cadence_installs_nothing():
    """**默认必须什么都不装**。其它任务一个字没改，就不该突然多出一条用户消息。"""
    wf = load_flow(FIXTURE.resolve())
    step = wf.step("判一判")
    step.agent.refresh_every = "episode"
    io = _io_for(wf, step)
    seen: list = []
    _run_with(step, io, seen)
    assert getattr(seen[0], "before_round", None) is None, "episode 口径被偷偷升级了"


def test_a_card_names_the_change_and_merges_the_new_fact():
    wf = load_flow(FIXTURE.resolve())
    step = wf.step("判一判")
    io = _io_for(wf, step)
    seen: list = []
    _run_with(step, io, seen)
    card = seen[0].before_round()
    assert card.startswith("⚡ 夹具事实卡"), f"措辞没走任务的 note：{card!r}"
    # 不写死"第 N 次"：夹具的计数是模块级的，别的用例也问过几轮。要钉的是
    # "卡里说的就是刚并进运行态的那句话"。
    assert card.split("｜", 1)[1] == io.data.raw()["note_text"], \
        f"卡片与运行态对不上：{card} vs {io.data.raw()['note_text']}"
    assert io.data.raw()["note_text"] != "旧话", "新事实没并进运行态"


def test_nothing_changed_means_no_card():
    """一个字都没变就别插话 —— 每轮都发"什么都没变"比不发更吵。"""
    once, _io = _refresher({"verdict": {"clean": False}}, {"verdict": {"clean": False}},
                           keys=["verdict"])
    assert once() == "", "内容相同却发了一张卡"


def test_the_generic_card_only_lists_what_changed():
    """任务没写 `note` 时的兜底：只列变了的那几项，别把整份上下文重发一遍。"""
    once, _io = _refresher({"verdict": {"clean": False}, "plan": ["a"]},
                           {"verdict": {"clean": True}}, keys=["verdict", "plan"],
                           note=None)
    card = once()
    assert card.startswith("⚡ 事实更新"), card
    assert "verdict" in card and "clean" in card, card
    assert "plan" not in card, f"没变的键也写进卡里了：{card}"


def test_the_note_wins_over_the_generic_card():
    """有 `note` 就用它：框架只会写 `verdict：{…}`，那不是领域口径。"""
    once, _io = _refresher({"verdict": {"clean": False}},
                           {"verdict": {"clean": False, "n": 2}},
                           keys=["verdict"],
                           note=lambda io_, env_, before, after: "① 影响 1010mm → 80mm")
    assert once() == "① 影响 1010mm → 80mm", "任务给的措辞被通用兜底盖掉了"


# ——— 2. 钩子坏了不许带崩这一步 ——————————————————————————————————

def _note(spec, ctx) -> str:
    """`llm_node._round_note`：插入点在轮循环里，这里单测它的取舍。"""
    from framework.llm_node import _round_note
    return _round_note(spec, ctx, 3)


def _throws(exc: BaseException):
    def _fn():
        raise exc
    return _fn


def test_a_broken_refresher_only_costs_this_rounds_facts():
    ctx = FakeCtx()
    spec = SimpleNamespace(name="决策节点", before_round=_throws(RuntimeError("读不到账本")))
    assert _note(spec, ctx) == "", "刷不出事实却把异常抛进了轮循环"
    assert any(t.startswith("⚠️") for t in ctx.progress_lines), \
        f"没有 ⚠️ 读数，坏了没人知道：{ctx.progress_lines}"
    kinds = {e.get("kind") for e in ctx.events if e.get("type") == "task_progress"}
    assert "problem" in kinds, "⚠️ 必须声明 problem，否则会被折叠组埋掉（看不见出事）"


def test_the_card_size_lands_in_timings():
    """卡片多大要落盘（`kind=note` + `note_chars`）：不记就没人答得了"每轮塞进去的
    东西是不是太长"—— 这种数只能回头查，靠临时起服务现量不出来。"""
    import json

    from framework.context import TaskContext

    tmp = S.sandbox("note_timing") / "sess"
    ctx = TaskContext(emit=lambda ev: None, session_dir=tmp)
    spec = SimpleNamespace(name="决策节点", before_round=lambda: "⚡ 事实更新\nverdict：不合格")
    _note(spec, ctx)
    rows = [json.loads(x) for x in
            (tmp / "timings.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    got = [r for r in rows if r["kind"] == "note"]
    assert len(got) == 1, f"事实卡没落进 timings.jsonl：{rows}"
    assert got[0]["meta"]["note_chars"] == len("⚡ 事实更新\nverdict：不合格"), got[0]


def test_a_stop_is_not_swallowed_by_the_refresher():
    """人按了停止：这必须穿过去，不能被"刷新失败"糊成一次普通报错。"""
    ctx = FakeCtx()
    spec = SimpleNamespace(name="决策节点", before_round=_throws(TaskStopped()))
    try:
        _note(spec, ctx)
        raise AssertionError("TaskStopped 被吞了")
    except TaskStopped:
        pass


# ——— 3. 插入点：真的进了这一轮的消息 ————————————————————————————

def test_the_note_sees_real_structures_not_prompt_shaped_strings():
    """`note` 收到的必须是原始 dict，不是 `sanitize_state` 压过的 JSON 串。

    `sanitize_state` 是给提示词做尺寸治理的（dict → 截断字符串）。拿它喂措辞函数就等于
    让任务在字符串上 `.get("regions")`：每轮抛一次，界面上只有一行 ⚠️，事实卡从此不再有
    —— 而流程一切照常，这种坏法最难发现。（写这条之前它就真的错了。）
    """
    def _note(io_, env_, before, after):
        return "影响 %smm" % after["verdict"]["regions"]["REGION_A"]["span_mm"]

    once, _io = _refresher({"verdict": {"clean": False}},
                           {"verdict": {"clean": False,
                                        "regions": {"REGION_A": {"span_mm": 80}}}},
                           keys=["verdict"], note=_note)
    assert once() == "影响 80mm", once()


def test_a_card_lands_in_the_next_request_as_one_user_message():
    from framework.llm_node import NodeSpec, ToolSpec, run_node

    cards = iter(["⚡ 事实更新\nverdict：不合格 3 条", "⚡ 事实更新\nverdict：合格"])
    node = NodeSpec(name="决策节点", system="x",
                    tools=[ToolSpec("run_tool", "校核",
                                    {"type": "object", "properties": {}},
                                    lambda a, s: json.dumps({"clean": False}))],
                    max_rounds=5, max_attempts=1, timeout=30.0,
                    before_round=lambda: next(cards, ""))
    model = FakeModel([("tool", "run_tool", {}), ("text", "就这样")])
    res = run_node(node, instruction="开始", base_state={}, ctx=None, client=model)
    assert res.ok, res.message

    second = model.requests[1]
    got = [m for m in second if m.get("role") == "user"
           and str(m.get("content") or "").startswith("⚡")]
    assert len(got) == 1, f"一轮应当只插一条事实卡：{second}"
    tail = [m.get("role") for m in second[len(second) - 3:]]
    assert tail == ["assistant", "tool", "user"], f"卡片没排在工具结果之后：{tail}"


# ——— 4. 声明面的错误要当场报 ————————————————————————————————————

def _flow(yaml_body: str):
    d = S.sandbox("refresh_every")
    (d / "1_agent").mkdir(exist_ok=True)
    (d / "1_agent" / ".keep").write_text("", encoding="utf-8")
    (d / "hook.py").write_text("def refresh(io, env):\n    return {}\n", encoding="utf-8")
    (d / "flow.yaml").write_text(
        "name: 口径夹具\nsteps:\n"
        "  - name: 判\n    type: agent\n    folder: 1_agent\n    delivers: [decision]\n"
        + yaml_body, encoding="utf-8")
    return d


def test_a_typo_in_refresh_every_is_a_load_error():
    """拼错不许退回默认 —— 那会把"每轮刷事实"静默变成"每 episode 刷一次"，
    而界面上一切照常，只是模型又开始凭草稿想。"""
    d = _flow("    refresh: hook.py:refresh\n    model:\n      refresh_every: rippled\n")
    try:
        load_flow(d.resolve())
        raise AssertionError("错值被放过了")
    except KernelError as e:
        assert "refresh_every" in str(e), e


def test_round_cadence_without_a_refresh_is_a_load_error():
    """写了 `refresh_every: round` 却没有 `refresh`：没有东西可刷，这句话只会骗人。"""
    d = _flow("    model:\n      refresh_every: round\n")
    try:
        load_flow(d.resolve())
        raise AssertionError("空声明被放过了")
    except KernelError as e:
        assert "refresh" in str(e), e


def test_the_note_is_discovered_next_to_the_refresh_not_as_a_yaml_key():
    """`note` 与 `refresh` 同文件 ⇒ 自动发现（与 `system.py` / `instruction.py` 同一约定）。"""
    wf = load_flow(FIXTURE.resolve())
    step = wf.step("判一判")
    note = step.resolve_refresh_note(str(FIXTURE.resolve()))
    assert callable(note), "同文件里的 note 没被发现"
    assert "事实卡" in note(None, None, {}, {"note_text": "x"}), "发现的不是那个 note"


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
            except Exception as e:            # noqa: BLE001
                failed += 1
                print(f"ERROR {name}\n  {type(e).__name__}: {e}")
    print(f"\n{failed} failed")
    sys.exit(1 if failed else 0)
