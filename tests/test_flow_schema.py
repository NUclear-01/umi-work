# -*- coding: utf-8 -*-
"""`flow.yaml` 声明面的守门：**每个键要么真接线，要么当场报错**。

三类问题在这里钉：
    1. 空转键：`prompt:` / `instruction:` / `tools:` / `skill:` 在白名单里却不生效；
    2. 静默误读：`needs: workdir` 被拆成逐字符、`sees: all` 被拆成 `('a','l','l')`；
    3. 声明面残缺：`type: collab` / `task.yaml` 的 `variants:` 只能手写 Python。

纯字典用例不需要临时目录（本机沙箱建不了嵌套目录也能跑）。
"""

from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from framework.kernel.engine import StepIO  # noqa: E402
from framework.kernel.flow_schema import (  # noqa: E402
    SEES_ALL,
    as_tuple,
    normalize_collab,
    normalize_step,
)
from framework.kernel.data import TaskData  # noqa: E402
from framework.kernel.spec import (  # noqa: E402
    AgentSpec,
    CollabSpec,
    KernelError,
    Step,
    Workflow,
)
from framework.contract import Number, Record  # noqa: E402


def _row(**kw) -> dict:
    base = {"name": "A", "type": "code", "folder": "1_a"}
    base.update(kw)
    return base


def _expect_error(fn, needle: str, label: str) -> None:
    try:
        fn()
    except KernelError as e:
        assert needle in str(e), f"{label}: 错误文案没提到 {needle!r}：{e}"
        return
    raise AssertionError(f"{label}: 应该报错却没有")


# ---------------------------------------------------------------- 标量归一
def test_scalar_needs_delivers_are_not_char_split():
    info = normalize_step(_row(needs="workdir", delivers="decision"), 1)
    assert info["needs"] == ("workdir",), info
    assert info["gives"] == ("decision",), info


def test_as_tuple_rules():
    assert as_tuple(None, what="x") == ()
    assert as_tuple("a", what="x") == ("a",)
    assert as_tuple(["a", "b"], what="x") == ("a", "b")
    assert as_tuple(("a", "a"), what="x") == ("a",)          # 去重
    _expect_error(lambda: as_tuple(3, what="x"), "只收字符串或列表", "数字")
    _expect_error(lambda: as_tuple(["a", " "], what="x"), "空键", "空键")


# ---------------------------------------------------------------- 空转键
def test_dead_keys_are_rejected():
    for key, val in (("prompt", "1_a/p.md"), ("instruction", "1_a/i.py:build"),
                     ("tools", "1_a/t.py:make_tools"), ("skill", "manual")):
        _expect_error(lambda k=key, v=val: normalize_step(_row(**{k: v}), 1),
                      "不认识的键", f"{key}:")


# ---------------------------------------------------------------- sees
def test_sees_must_cover_needs_unless_self_delivered():
    # 自己 delivers 的键不必给模型看（它还没算出来）
    normalize_step(_row(needs=["a", "b"], sees=["a"], delivers=["b"]), 1)
    _expect_error(lambda: normalize_step(_row(needs=["a", "b"], sees=["a"]), 1),
                  "超集", "缺 b")


def test_sees_all_is_a_single_special_value():
    info = normalize_step(_row(type="agent", sees="all"), 1)
    assert info["sees"] == (SEES_ALL,), info
    _expect_error(lambda: normalize_step(_row(type="agent", sees=["all", "a"]), 1),
                  "不能和别的键混写", "all + a")
    _expect_error(lambda: normalize_step(_row(type="code", needs="all"), 1),
                  "只能用在 sees", "needs: all")


def test_sees_all_really_passes_everything_to_the_model():
    """`sees: all` = 递全部（逐值截断），不是"什么都不给"。"""
    import framework.kernel.agent as K

    class _Ctx:
        def progress(self, text, kind=""):
            pass

        def emit(self, ev):
            pass

        def check_stopped(self):
            pass

    step = Step("A", agent=AgentSpec(system="sys", output=Record(Number("v", "v", 0))))
    wf = Workflow([step], env=None)
    io = StepIO(_Ctx(), TaskData(), wf, step)
    captured = {}

    def _fake(node, *, instruction, base_state, ctx=None, stop_when=None, client=None):
        captured["base_state"] = dict(base_state)

        class _Out:
            ok = True
            message = "ok"
            values = {"v": 1}
            changed = ["v"]
            rounds = 1
            attempts = 1
        return _Out()

    real = K.run_node
    K.run_node = _fake
    try:
        io.put(a=1, b=2, big="x" * 50)
        K.run_agent_step(step, io)
    finally:
        K.run_node = real
    assert set(captured["base_state"]) == {"a", "b", "big"}, captured["base_state"]


# ---------------------------------------------------------------- 步型与键一致
def test_step_type_owns_its_keys():
    _expect_error(lambda: normalize_step(_row(system="x"), 1), "code 步", "code + system")
    _expect_error(lambda: normalize_step(_row(console=True, type="agent"), 1),
                  "只对 code 步", "agent + console")
    _expect_error(lambda: normalize_step(_row(type="collab"), 1),
                  "缺少 collab", "collab 无块")
    _expect_error(lambda: normalize_step(_row(type="agent", collab={"roles": []}), 1),
                  "agent 步", "agent + collab")
    _expect_error(
        lambda: normalize_step({"name": "A", "type": "collab", "folder": "1_a",
                                "collab": {"roles": [{"name": "r", "system": "hi"}]},
                                "model": {"episodes": 2}}, 1),
        "collab 步", "collab + model")


# ---------------------------------------------------------------- collab 解析
def _collab_step(**extra) -> dict:
    row = {
        "name": "评审", "type": "collab", "folder": "4_review",
        "collab": {
            "rounds": 2, "goal": "选出更好的方案",
            "writes": "review", "deliverable_role": "actor",
            "roles": [
                {"name": "actor", "system": "你是 actor",
                 "submit": {"decision": "方案"}, "temperature": 0.2},
                {"name": "critic", "system": "你是评审，只挑毛病。",
                 "submit": {"issues": "问题"}},
            ],
        },
    }
    row["collab"].update(extra)
    return row


def test_collab_block_parses_into_spec():
    spec = normalize_collab(_collab_step(), pathlib.Path("."), "评审")
    assert isinstance(spec, CollabSpec)
    assert [r.name for r in spec.roles] == ["actor", "critic"]
    assert spec.producer().name == "actor"
    assert spec.roles[0].submit == {"decision": "方案"}
    assert spec.rounds == 2 and spec.writes == "review"

    # `pattern` 不在白名单：它若被解析与校验却没人读（写 relay 得到的行为与 debate
    # 完全一样），就是标准的空转键。"每个角色只发言一次"由 `rounds: 1` 表达。
    # 这条钉住它不许悄悄回来 —— 要回来就必须真的接线。
    _expect_error(lambda: normalize_collab(_collab_step(pattern="debate"), pathlib.Path("."), "评审"),
                  "不认识的键", "pattern 已删")
    _expect_error(lambda: normalize_collab(_collab_step(roles="x"), pathlib.Path("."), "评审"),
                  "至少要有一个角色", "roles 不是列表")
    _expect_error(
        lambda: normalize_collab({"name": "评审", "type": "collab",
                                  "collab": {"roles": [{"name": "r"}]}},
                                 pathlib.Path("."), "评审"),
        "缺 system", "角色缺 system")
    _expect_error(
        lambda: normalize_collab({"name": "评审", "type": "collab",
                                  "collab": {"roles": [{"name": "r", "system": "x"},
                                                       {"name": "r", "system": "y"}]}},
                                 pathlib.Path("."), "评审"),
        "重名", "角色重名")


# ---------------------------------------------------------------- variants
def test_task_variants_expand_from_yaml_spec():
    from framework.kernel.spec import Task, Variant
    from framework.registry import _task_from_spec

    pkg = ROOT / "tasks" / "demo_hello_gate"
    spec = {
        "id": "demo_hello_gate", "name": "示例", "flow": "flow", "workdir": "w",
        "variants": {"demo": {"label": "假数据", "tool_dir": "tool_demo",
                              "workdir": "w_demo"}},
    }
    task = _task_from_spec(pkg, spec)
    entries = task.entries(pkg_dir=pkg)
    assert set(entries) == {"demo_hello_gate", "demo_hello_gate_demo"}, entries
    demo = entries["demo_hello_gate_demo"]
    assert demo["variant_of"] == "demo_hello_gate"
    assert demo["tool_dir"] == "tool_demo" and demo["workdir"] == "w_demo"

    _expect_error(lambda: _task_from_spec(pkg, {**spec, "variants": {"x": {"bogus": 1}}}),
                  "不认识的键", "变体未知键")


def test_the_missing_key_hint_only_names_keys_a_human_can_write():
    """缺键报错是写给**手写 yaml 的人**看的，句里不许出现他写不出来的键名。

    `Step.gives` 是框架内部字段名（那一行在 yaml 里写的是 `delivers`）。这句曾经印成
    "去补那一步的 gives"，照着它找的人永远找不到 —— 内部词汇漏进用户文案就是这么伤人的。
    """
    from framework.kernel.data import DataValueMissing, TaskData

    d = TaskData(producers={"decision": "判一判"})
    try:
        d.require("decision")
        raise AssertionError("缺键应当抛 DataValueMissing")
    except DataValueMissing as e:
        msg = str(e)
    assert "gives" not in msg, f"内部字段名漏进了用户文案：{msg}"
    assert "delivers" in msg and "needs" in msg, f"没告诉用户能改哪个真键：{msg}"
    # 句里点名的键必须都在白名单里（否则又是一次"gives 事件"）
    from framework.kernel.flow_schema import STEP_KEYS
    assert all(k in STEP_KEYS for k in ("delivers", "needs")), "白名单自己变了"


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