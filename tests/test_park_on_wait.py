# -*- coding: utf-8 -*-
"""`flow.yaml` 的 `park:` 与门面 `io.parked()`：等人期间收资源，退出时**一定**起回来。

要治的错误很具体：常驻子进程的 cwd 是会话工作目录，人在环一停就是几分钟到几小时，
这期间它白占进程、还让这个会话目录删不掉。于是"问人之前 `pause()`、答完再起"成了
每个人在环步骤都要写的两段 —— 而这两段最容易只写前半截：

  · 只收不起：下一步的工具拿到一个空句柄，模型开始拿着一串 error 转圈；
  · 异常路径漏起：问人的面板/服务一断，这一步从此调不动工具；
  · 起了又不该起：人已经说"停"，还白起一次（起一次几秒）。

分工是照着这三条切的：**收不收**只有任务知道（一次人在环可能连问好几轮，每轮都重启
常驻进程会把等待变成几十秒），所以 `park:` 由步骤点名；**成不成对**是机制，交给框架。

`park(io, env)` 返回"怎么起回来"；块内 `stay(False)` 明说这次不必起。
"""

from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _support import sandbox  # noqa: E402
from framework.kernel.spec import Step, Workflow  # noqa: E402
from framework.testing import FakeCtx, fake_io  # noqa: E402


def _io(tmp, *, declared=True):
    """一个真 `StepIO`：`declared=False` 时本步没写 `park:`（解析由用例接管）。"""
    step = Step("等人", run=lambda io, env: {}, park="inline:park" if declared else "")
    wf = Workflow([step], base_dir=str(tmp), env=object())
    return fake_io(FakeCtx(tmp), step, wf)


def _park_fn(events, *, resume_ok=True):
    def park(io, env):
        events.append("park")

        def _resume():
            if not resume_ok:
                raise RuntimeError("起不来")
            events.append("resume")
        return _resume
    return park


def test_park_and_resume_are_paired():
    ev: list = []
    io = _io(sandbox("park1"))
    import framework.kernel.spec as S
    real = S.Step.resolve_park
    S.Step.resolve_park = lambda self, base_dir="": _park_fn(ev)
    try:
        with io.parked() as stay:
            ev.append("ask")
            stay(True)
    finally:
        S.Step.resolve_park = real
    assert ev == ["park", "ask", "resume"], f"收 / 问 / 起 没成对：{ev}"


def test_nothing_is_parked_when_the_step_declares_none():
    """没写 `park:` 的步骤就是空操作 —— 别为了一个没有的资源发明一次副作用。"""
    io = _io(sandbox("park2"), declared=False)
    with io.parked() as stay:
        stay(True)


def test_resume_happens_even_when_the_question_blows_up():
    """问人那一段抛了也要起回来：面板断了不该顺手把整步的工具废掉。"""
    ev: list = []
    io = _io(sandbox("park3"))
    import framework.kernel.spec as S
    real = S.Step.resolve_park
    S.Step.resolve_park = lambda self, base_dir="": _park_fn(ev)
    try:
        try:
            with io.parked():
                raise RuntimeError("面板断了")
        except RuntimeError as e:
            assert "面板断了" in str(e), e
        assert ev == ["park", "resume"], f"异常路径没把资源起回来：{ev}"
    finally:
        S.Step.resolve_park = real


def test_the_task_can_say_no_need_to_bring_it_back():
    """人回"停"：本步马上中断，不必白起一次（起一次几秒），收尾交给 teardown。"""
    ev: list = []
    io = _io(sandbox("park4"))
    import framework.kernel.spec as S
    real = S.Step.resolve_park
    S.Step.resolve_park = lambda self, base_dir="": _park_fn(ev)
    try:
        with io.parked() as stay:
            ev.append("ask")
            stay(False)
    finally:
        S.Step.resolve_park = real
    assert ev == ["park", "ask"], ev


def test_default_is_to_bring_it_back():
    """块内没表态 ⇒ 照常恢复。默认值必须是"不漏起"，反过来就会造出只收不起。"""
    ev: list = []
    io = _io(sandbox("park5"))
    import framework.kernel.spec as S
    real = S.Step.resolve_park
    S.Step.resolve_park = lambda self, base_dir="": _park_fn(ev)
    try:
        with io.parked():
            ev.append("ask")
    finally:
        S.Step.resolve_park = real
    assert ev == ["park", "ask", "resume"], ev


def test_a_failed_resume_says_so_instead_of_failing_silently():
    """起不回来得更响：下一步全是「worker 未启动」，那时没人会想到原因在这儿。"""
    ev: list = []
    io = _io(sandbox("park6"))
    import framework.kernel.spec as S
    real = S.Step.resolve_park
    S.Step.resolve_park = lambda self, base_dir="": _park_fn(ev, resume_ok=False)
    try:
        with io.parked() as stay:
            stay(True)
    finally:
        S.Step.resolve_park = real
    assert "resume" not in ev
    warn = [(e.get("content"), e.get("kind")) for e in io._ctx.events
            if e.get("type") == "task_progress"]
    assert any("恢复本步资源失败" in str(t) for t, _k in warn), warn
    assert any(k == "problem" for _t, k in warn), "⚠️ 必须声明 problem，否则会被折叠组埋掉"


def test_park_is_a_step_key_that_resolves_like_the_others():
    """`park:` 走的是和 `refresh:` 同一套：写在 yaml、解析成 callable、拼错当场报。"""
    import tempfile

    from framework.kernel.flow_yaml import load_flow
    from framework.kernel.spec import KernelError

    d = pathlib.Path(tempfile.mkdtemp(prefix="park_key_"))
    (d / "1_ask").mkdir()
    (d / "1_ask" / "step.py").write_text(
        'def run(io, env):\n    return {"x": 1}\n', encoding="utf-8")
    (d / "hook.py").write_text("def park(io, env):\n    return lambda: None\n", encoding="utf-8")
    (d / "flow.yaml").write_text(
        "name: 挂起夹具\nsteps:\n  - name: 等\n    type: code\n    folder: 1_ask\n"
        "    delivers: [x]\n    park: hook.py:park\n", encoding="utf-8")
    step = load_flow(d.resolve()).steps[0]
    assert step.park == "hook.py:park", step.park
    assert callable(step.resolve_park(str(d.resolve()))), "park 没解析成 callable"

    (d / "flow.yaml").write_text(
        "name: 挂起夹具\nsteps:\n  - name: 等\n    type: code\n    folder: 1_ask\n"
        "    delivers: [x]\n    parkk: hook.py:park\n", encoding="utf-8")
    try:
        load_flow(d.resolve())
        raise AssertionError("拼错的 park 键被放过了")
    except KernelError as e:
        assert "park" in str(e), e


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
