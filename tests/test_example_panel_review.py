# -*- coding: utf-8 -*-
"""示例任务三（`demo_panel_review`）的验收：`collab` 与 `variants` 必须**真的生效**。

这两族键在写这份示例之前没有任何真实使用者，所以测试的重点不是"跑不抛"，
而是那几条只有实现里才写着的语义：

    · 只有 `deliverable_role` 那个角色的提交进 payload 并被闸门判（评审的进 transcript）
    · 排名 = (硬约束, 质量分, -违规条数) ⇒ 够好可以**提前停**（`stop` 钩子的停机理由）
    · 连续 `max_no_improvement` 轮无改进 ⇒ 过硬约束记 `converged`、没过记 `no_improvement(N)`
      —— "到顶"与"哑火"必须可区分，这是本步最有价值的一条读数
    · `variants` 展开成三条注册条目，各自独立 workdir / tool_dir；
      同一份评审结果在两个口径下**结论必须不同**（不然变体就是装饰）

模型用脚本替身（`collab.run_node`），闸门与判据是真代码。
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys
import types

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _support import sandbox                        # noqa: E402

from framework import registry                      # noqa: E402
import framework.kernel.collab as COLLAB            # noqa: E402
from framework.kernel.flow_yaml import load_flow    # noqa: E402
from framework.api import ScoreCard                        # noqa: E402
from framework.testing import FakeCtx, fake_io      # noqa: E402

PKG = ROOT / "tasks" / "demo_panel_review"
FLOW = PKG / "flow"
STEP_NAMES = ["出初稿", "评审团出方案", "按口径放行"]


def _res(values, message=""):
    return types.SimpleNamespace(ok=True, values=dict(values or {}), message=message,
                                 changed=list(values or {}), rounds=1, attempts=1,
                                 tools_called=[], timed_out=False, exhausted=False, usage={})


def _scripted(submits_by_round):
    """按 (轮次, 角色) 交回预设结果；主笔的提交才进 payload。"""
    box = {"round": 0, "seen": []}

    def _fn(node, *, instruction=None, base_state=None, ctx=None, client=None,
            stop_when=None):
        name = node.name
        if name == "主笔":                     # 主笔每轮开头 ⇒ 一次完整轮次
            box["round"] += 1
        r = max(1, box["round"])
        table = submits_by_round.get(r) or submits_by_round[max(submits_by_round)]
        box["seen"].append((r, name, "goal" in instruction or "目标" in instruction))
        return _res(table.get(name, {}), message=f"{name} 第 {r} 轮")
    _fn.seen = box["seen"]
    return _fn


def _run(wf, session):
    ctx = FakeCtx(session, answers=[])
    ctx.task_dir = PKG
    ctx.workdir = "demo_panel_review_work"
    wf.run(ctx)
    return ctx


def test_flow_declares_a_collab_step_and_two_variants():
    wf = load_flow(FLOW.resolve())
    assert [s.name for s in wf.steps] == STEP_NAMES
    panel = wf.step("评审团出方案")
    assert panel.collab is not None and panel.executor == "collab", panel.executor
    assert [r.name for r in panel.collab.roles] == ["主笔", "安全评审", "成本评审"]
    assert panel.collab.producer().name == "主笔", "deliverable_role 没解析出来"
    assert panel.collab.writes == "panel" and panel.gives == ("panel",)
    assert callable(panel.collab.gate) and callable(panel.collab.stop)
    assert callable(panel.collab.instruction), "自定义 instruction 钩子没接上"
    # 提交工具由框架生成（工具名 = 角色名 + _submit，可用 submit_name 覆盖）
    submit_tool = COLLAB._submit_tool(panel.collab.roles[0])
    assert submit_tool.name == "主笔_submit", submit_tool.name


def test_registry_expands_variants_into_three_visible_entries():
    registry.discover()
    ids = {k for k, v in registry.TASKS.items() if k.startswith("demo_panel_review")}
    assert ids == {"demo_panel_review", "demo_panel_review_strict",
                   "demo_panel_review_loose"}, sorted(ids)
    strict = registry.TASKS["demo_panel_review_strict"]
    loose = registry.TASKS["demo_panel_review_loose"]
    assert strict["variant"] == "strict" and strict["variant_of"] == "demo_panel_review"
    assert strict["workdir"] == "demo_panel_review_strict_work" != loose["workdir"]
    assert str(strict["tool_dir"]).endswith("panel_strict"), strict["tool_dir"]
    assert "严" in strict["name"] and "松" in loose["name"], (strict["name"], loose["name"])
    assert registry.LOAD_ERRORS == [], registry.LOAD_ERRORS


def test_panel_converges_and_stops_early_when_good_enough():
    """第二版就到了门槛 ⇒ `stop` 钩子提前收，不该把 rounds 预算烧完。"""
    real = COLLAB.run_node
    COLLAB.run_node = _scripted({
        1: {"主笔": {"顺序": ["码头", "泵站", "变电"], "为什么": "先按值班表"},
            "安全评审": {"通过": "过", "意见": "顺序可执行"},
            "成本评审": {"通过": "不过", "意见": "码头→泵站那段最贵，把它拆开"}},
        2: {"主笔": {"顺序": ["泵站", "变电", "码头"], "为什么": "避开了那条 30 小时的远路"},
            "安全评审": {"通过": "过", "意见": "覆盖齐全"},
            "成本评审": {"通过": "过", "意见": "已避开远段"}},
    })
    session = sandbox("panel-ok")
    (session / "outputs").mkdir(parents=True, exist_ok=True)
    try:
        ctx = _run(load_flow(FLOW.resolve()), session)
        panel = ctx.data.raw()["panel"]
        assert panel["rounds"] == 2, f"提前停没生效：{panel['rounds']}"
        assert panel["stop_reason"] == "good_enough", panel["stop_reason"]
        assert panel["best"]["顺序"] == ["泵站", "变电", "码头"], panel["best"]
        assert panel["best_card"].hard_ok is True and panel["best_card"].quality == 90
        assert len(panel["payloads"]) == 2, "主笔每轮都该交一版"
        # 评审的提交进 transcript，但**不进 payloads**（只有产出者进 payload）
        roles_in_transcript = {t["role"] for t in panel["transcript"]}
        assert roles_in_transcript == {"主笔", "安全评审", "成本评审"}, roles_in_transcript
        assert all(seen[2] for seen in COLLAB.run_node.seen), "instruction 没给角色目标"
        # 交付：变体没选 ⇒ 默认口径；质量分 90 ≥ 70 ⇒ 放行
        pub = ctx.data.raw()["publish"]
        assert pub["ok"] is True and pub["variant"] == "", pub
        assert (session / "outputs" / "review.md").is_file()
    finally:
        COLLAB.run_node = real


def test_no_improvement_is_distinguishable_from_converged():
    """两轮交同一版且硬约束没过 ⇒ 记 no_improvement(N)，不能混成 converged。"""
    real = COLLAB.run_node
    stuck = {1: {"主笔": {"顺序": ["泵站", "码头"], "为什么": "只跑两站"},
                 "安全评审": {"通过": "不过", "意见": "漏了变电"},
                 "成本评审": {"通过": "过", "意见": "代价还行"}},
             2: {"主笔": {"顺序": ["泵站", "码头"], "为什么": "还是两站"},
                 "安全评审": {"通过": "不过", "意见": "仍然漏变电"},
                 "成本评审": {"通过": "过", "意见": "没变化"}}}
    COLLAB.run_node = _scripted(stuck)
    session = sandbox("panel-stuck")
    (session / "outputs").mkdir(parents=True, exist_ok=True)
    try:
        ctx = _run(load_flow(FLOW.resolve()), session)
        panel = ctx.data.raw()["panel"]
        assert panel["best_card"].hard_ok is False, panel["best_card"]
        assert str(panel["stop_reason"]).startswith("no_improvement"), panel["stop_reason"]
        assert "漏站" in "；".join(panel["best_card"].hard_violations), panel["best_card"]
        pub = ctx.data.raw()["publish"]
        assert pub["ok"] is False and pub["rule"] == "默认口径（没选变体）", pub
    finally:
        COLLAB.run_node = real


def test_the_same_result_publishes_differently_under_the_two_variants():
    """变体的全部意义：同一份评审结果，两个口径两个结论。"""
    wf = load_flow(FLOW.resolve())
    step = wf.step("按口径放行")
    spec = importlib.util.spec_from_file_location(
        "publish_step", str(FLOW / "3_publish" / "step.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    panel = {"best": {"顺序": ["码头", "泵站", "变电"], "为什么": "带一条远路"},
             "best_card": None, "rounds": 2, "stop_reason": "rounds_exhausted",
             "transcript": [], "payloads": []}
    panel["best_card"] = ScoreCard(hard_ok=True, quality=64.0, metrics={"换乘代价": 36})

    outs = {}
    for variant, tool_dir in (("strict", PKG / "panel_strict"), ("loose", PKG / "panel_loose")):
        session = sandbox(f"panel-{variant}")
        (session / "outputs").mkdir(parents=True, exist_ok=True)
        ctx = FakeCtx(session)
        ctx.task_dir = PKG
        io = fake_io(ctx, step, wf)
        io.put(panel=panel)
        env = types.SimpleNamespace(tool_dir=tool_dir, variant=variant)
        outs[variant] = mod.run(io, env)["publish"]
        body = (session / "outputs" / "review.md").read_text(encoding="utf-8")
        assert f"variant={variant}" in body, body[:200]
    assert outs["strict"]["ok"] is False and outs["loose"]["ok"] is True, outs
    assert "门槛" in "；".join(outs["strict"]["reasons"]), outs["strict"]


def test_a_variant_without_its_rule_file_fails_loudly():
    """变体声明了 tool_dir 却没有 rule.py ⇒ 必须响，不许静默回落默认口径。"""
    wf = load_flow(FLOW.resolve())
    step = wf.step("按口径放行")
    spec = importlib.util.spec_from_file_location(
        "publish_step2", str(FLOW / "3_publish" / "step.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    session = sandbox("panel-missing-rule")
    (session / "outputs").mkdir(parents=True, exist_ok=True)
    ctx = FakeCtx(session)
    ctx.task_dir = PKG
    io = fake_io(ctx, step, wf)
    io.put(panel={"best": {"顺序": ["泵站", "变电", "码头"]}, "best_card": None,
                  "transcript": [], "payloads": []})
    raised = ""
    try:
        mod.run(io, types.SimpleNamespace(tool_dir=PKG / "panel_nope", variant="nope"))
    except FileNotFoundError as e:
        raised = str(e)
    assert "panel_nope" in raised, f"缺口径文件却没报错：{raised!r}"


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
            except Exception as e:                       # noqa: BLE001
                failed += 1
                print(f"ERROR {name}\n  {type(e).__name__}: {e}")
    print(f"\n{failed} failed")
    sys.exit(1 if failed else 0)
