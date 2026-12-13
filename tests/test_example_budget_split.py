# -*- coding: utf-8 -*-
"""示例任务二（`demo_budget_split`）的验收：骨架的每一条特性都要真的被走到。

为什么值得单独一份测试：这份示例存在的理由是"演示那些**至今没有使用者**的声明面特性"
（`form.py` 宿主契约、三种问法、`retry`/`default`/`optional`、`io.program`、
`io.collect_products`）。没有测试的话，它们就会重新变回"schema 里认识、没人跑过"的空转键。

三条特别的：

* `default:` 与 `optional:` 各配一个用例 —— 而且**断言流程照样跑完**（这才是容错的全部意义）；
* 人在环三种问法用工具直接单测验一遍：`fake_llm` 不跑工具，所以端到端那条测试**盖不到**它们；
* 脚本与 `domain` 口径是**两份实现**（脚本要能独立跑），所以加一条"两边必须给同一个结果"。
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from _support import sandbox                      # noqa: E402

from framework.api import load_sibling            # noqa: E402
from framework.testing import FakeCtx, fake_io, run_flow   # noqa: E402
from framework.kernel.flow_yaml import load_flow  # noqa: E402

PKG = ROOT / "tasks" / "demo_budget_split"
FLOW = PKG / "flow"
STEP_NAMES = ["收输入", "读换算表（可选）", "算分配", "听人的意见", "出交付", "归档（可能失败）"]


def _ctx(session, answers=None):
    ctx = FakeCtx(session, answers=answers or [])
    ctx.task_dir = PKG
    ctx.workdir = "demo_budget_split_work"
    return ctx


def test_six_steps_and_the_three_fault_modes_are_declared():
    wf = load_flow(FLOW.resolve())
    assert [s.name for s in wf.steps] == STEP_NAMES
    by = {s.name: s for s in wf.steps}
    assert by["算分配"].retry == 1 and by["算分配"].console is True
    assert by["读换算表（可选）"].default == {"rates": {}}, "default 没解析成 dict"
    assert by["归档（可能失败）"].optional is True
    # 三种产物：两份必出、一份可能出
    assert [d["file"] for d in by["出交付"].deliverables] == ["alloc.csv", "report.md", "draft.csv"]
    assert by["出交付"].deliverables[2].get("optional") is True
    # agent 步：契约 + stop_when，且没有 step.py（agent 步放 step.py 会被 test_steps_wire 咬）
    assert by["听人的意见"].agent is not None and by["听人的意见"].agent.writes == "change"
    assert not (FLOW / "4_adjust" / "step.py").exists()
    # 这份示例没有常驻资源，所以**不写** teardown（写了就得真有个东西要收，别假装有）
    assert wf.teardown is None, "demo_budget_split 没有要收尾的东西，别挂 teardown"


def test_form_host_contract_is_complete():
    """宿主按名字找表单函数，少一个前端就点不动（同一份名单见 test_app_integration）。"""
    from tasks.demo_budget_split import form
    need = ("parse_input_data", "import_report", "load_base",
            "collect_values", "serialize_input_data", "sync_session_files")
    missing = [n for n in need if not hasattr(form, n)]
    assert not missing, f"form.py 缺宿主需要的函数：{missing}"
    base = form.load_base()
    assert isinstance(base, dict) and base["total"] > 0, "load_base() 无参读不到默认值"

    text = form.serialize_input_data({"total": 9000, "min_share": 100,
                                      "weights": {"甲": 2, "乙": 1}, "round_mode": "整数"})
    parsed, notes = form.parse_input_data(text, "budget_config.py")
    assert parsed["total"] == 9000 and parsed["weights"] == {"甲": 2, "乙": 1}, parsed
    assert not notes, notes                          # 自己写的文件必须自己读得回来


def test_end_to_end_delivers_and_survives_the_optional_archive():
    session = sandbox("budget-ok")
    (session / "outputs").mkdir(parents=True, exist_ok=True)
    answers = [{"total": "24000", "weights": "甲=3,乙=1", "min_share": "5000"}]
    ctx = _ctx(session, answers)
    data = run_flow(load_flow(FLOW.resolve()), ctx=ctx,
                    values={"which": 0, "amount": 0, "note": "就这么分"})
    assert data["total"] == 24000 and data["weights"] == {"甲": 3, "乙": 1}, data["weights"]
    # 第 2 步缺换算表 ⇒ default 生效，不是失败
    assert data.get("rates") == {}, f"default 没兜住：{data.get('rates')}"
    final = data.get("final") or {}
    assert final.get("clean") is True, final
    assert final["总合"] == 24000, final
    arts = sorted(p.name for p in (session / "outputs").iterdir())
    assert "alloc.csv" in arts and "report.md" in arts, arts
    assert "draft.csv" not in arts, f"达标却冒出草稿：{arts}"
    assert data.get("delivered") == ["alloc.csv", "report.md"], data.get("delivered")
    # 第 6 步没配归档目标 ⇒ optional：播一条 ⚠️、不写值、流程跑完
    assert "archived" not in data, "optional 步骤失败却写了值"
    assert any("归档目标" in line for line in ctx.progress_lines), \
        f"归档失败没让人看见：{ctx.progress_lines[-6:]}"
    assert any("失败已跳过" in line or "optional" in line for line in ctx.progress_lines), \
        f"框架没按 optional 收口：{ctx.progress_lines[-6:]}"


def test_unmet_floor_produces_the_optional_draft():
    session = sandbox("budget-draft")
    (session / "outputs").mkdir(parents=True, exist_ok=True)
    answers = [{"total": "24000", "weights": "甲=10,乙=1", "min_share": "5000"}]
    data = run_flow(load_flow(FLOW.resolve()), ctx=_ctx(session, answers),
                    values={"which": 0, "amount": 0})
    final = data.get("final") or {}
    assert final.get("clean") is False, f"乙 只有 2181，应该判 NG：{final}"
    assert any("下限" in x for x in final.get("reasons") or []), final
    arts = sorted(p.name for p in (session / "outputs").iterdir())
    assert "draft.csv" in arts, f"未达标却没交草稿：{arts}"


def test_human_in_the_loop_three_asks_reach_the_facade():
    """三种问法各验一次（`fake_llm` 不跑工具，端到端那条测试盖不到这里）。

    注意 `io` 必须是**真门面**：工具调的是 `io.check_stop()`（StepIO 的方法），
    直接把 `FakeCtx` 当 io 传进去会"测试替身比真件宽"——那种测试绿了也没用。
    """
    session = sandbox("budget-ask")
    (session / "outputs").mkdir(parents=True, exist_ok=True)
    ctx = _ctx(session, answers=["2", "9000", {"which": "2", "amount": "9000"}])
    wf = load_flow(FLOW.resolve())
    io = fake_io(ctx, wf.step("听人的意见"), wf)
    tools = load_sibling(FLOW / "4_adjust" / "tool" / "tools.py", "tools.py")
    env = load_sibling(PKG / "env.py", "env.py").build_env(base=None)
    specs = {t.name: t for t in tools.make_tools(
        {"alloc": {"clean": True, "rows": [{"unit": "甲", "amount": 18000, "权重": 3},
                                           {"unit": "乙", "amount": 6000, "权重": 1}],
                   "reasons": []}, "total": 24000, "min_share": 5000}, env, io)}
    for name in ("show_plan", "ask_human", "ask_amount", "ask_change", "submit", "abort"):
        assert name in specs, f"工具表缺 {name}：{sorted(specs)}"

    state: dict = {}
    got_human = json.loads(specs["ask_human"].fn({}, state))
    assert got_human["answer"] == "2", got_human
    got_amount = json.loads(specs["ask_amount"].fn({"which": 2}, state))
    assert got_amount["amount"] == 9000, got_amount                       # io.ask_number
    got_change = json.loads(specs["ask_change"].fn({}, state))
    assert (got_change["which"], got_change["amount"]) == (2, 9000), got_change   # io.ask_form

    modes = [a["mode"] for a in ctx.asked]
    assert "choice" in modes and "form" in modes and "text" in modes, modes   # 三种问法都到了门面
    json.loads(specs["submit"].fn({"which": 2, "amount": 9000, "note": "乙再给一点"}, state))
    assert state == {"which": 2, "amount": 9000}, f"交卷没写进契约底座：{state}"
    assert env.submitted is True, "stop_when 读的标记没置位"
    raised = False
    try:
        specs["abort"].fn({"reason": "先别定"}, {})
    except RuntimeError:
        raised = True
    assert raised, "abort 必须抛（停下是失败态，不许当完成）"


def test_script_and_domain_give_the_same_answer():
    """口径抄了两份（脚本要能独立跑）⇒ 必须钉住它们给出同一个结果。"""
    rule = load_sibling(FLOW / "_shared" / "rule.py", "rule.py")
    script = FLOW / "3_allocate" / "script" / "allocate.py"
    out = sandbox("budget-script") / "alloc.json"
    # 子进程不设 PYTHONUTF8 就按本地码页吐中文，父进程按 utf-8 解就炸 ——
    # 框架的 io.program 自己会补这两个变量（kernel/console.py），这里手工补一次
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.run([sys.executable, str(script), "--total", "24000",
                           "--weights", "甲=3,乙=2,丙=1", "--min-share", "1000",
                           "--out", str(out)],
                          capture_output=True, text=True, encoding="utf-8",
                          env=env, timeout=60)
    assert proc.returncode == 0, proc.stderr[-400:]
    got = json.loads(out.read_text(encoding="utf-8"))
    want = rule.allocate(24000, {"甲": 3, "乙": 2, "丙": 1}, 1000)
    assert got == want, f"脚本与口径不一致：\n脚本 {got}\n口径 {want}"
    assert rule.check_total(want["rows"], 24000), "加总必须等于总额"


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
            except Exception as e:                       # noqa: BLE001 骨架阶段先看形状
                failed += 1
                print(f"ERROR {name}\n  {type(e).__name__}: {e}")
    print(f"\n{failed} failed")
    sys.exit(1 if failed else 0)
