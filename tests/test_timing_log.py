# -*- coding: utf-8 -*-
"""计时落盘：`<任务工作目录>/timings.jsonl`。

要守的其实是三件容易写坏的事：
1. **不许把任务带崩**——日志目录不存在、是个文件、只读……都只能丢掉日志；
2. **没有会话上下文就不许落盘**——否则测试一跑，仓库里多出谁都不认识的 jsonl；
3. **一次跑一份**（重跑覆盖，不是越滚越长）——日志描述的是"最近这一次"。

`out_chars`/`args_chars` 落盘的理由：只在内存事件流里有的话，会话一结束就查不到，
"某工具一次吐多少字"只能另起 worker 现量。
"""

from __future__ import annotations

import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from framework.timing import Recorder, recorder, span  # noqa: E402


class Ctx:
    """够用的假 ctx：真实 ctx 还有 ask/emit 等，这里只用到计时会碰的那几个。"""

    def __init__(self, workdir=None, session=None):
        if workdir is not None:
            self.workdir_path = workdir
        if session is not None:
            self.session_dir = session
        self.emitted = []

    def emit(self, ev):
        self.emitted.append(ev)


def _rows(p: pathlib.Path):
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def test_tool_and_step_rows_land_in_the_session_dir(tmp):
    c = Ctx(session=tmp / "sess")
    with span(c, "tool", "arrangement_facts", round=2, args_chars=17) as h:
        h.meta["out_chars"] = 6479
    with span(c, "step", "迭代求解"):
        pass
    f = tmp / "sess" / "timings.jsonl"
    assert f.is_file(), "会话目录里没有 timings.jsonl —— 下次又得现量一遍"
    rows = _rows(f)
    tool = [r for r in rows if r["kind"] == "tool"]
    assert len(tool) == 1 and tool[0]["name"] == "arrangement_facts"
    assert tool[0]["meta"]["out_chars"] == 6479, "返回字数没落盘，动机就白做了"
    assert tool[0]["meta"]["args_chars"] == 17
    assert tool[0]["meta"]["round"] == 2
    assert any(r["kind"] == "step" for r in rows), "步骤也该落（慢在哪一步是同一份数据）"
    assert "ts" in rows[0] and "seconds" in rows[0]
    assert c.emitted and c.emitted[0]["type"] == "task_timing", "事件流那份不能被我写没了"


def test_only_one_place_writes_the_log(tmp):
    """落点唯一（会话目录）。只给工作目录就**不写**：
    `workdir_path` 是跑起来之后才赋的，按它优先会把同一个 run 的日志劈成两份。
    """
    c = Ctx(workdir=tmp / "job_work")
    with span(c, "tool", "whatever"):
        pass
    assert not (tmp / "job_work" / "timings.jsonl").exists(), "落点不该是工作目录"
    assert not any(tmp.rglob("timings.jsonl")), "更不许在别处偷偷冒出来"


def test_no_context_means_no_file(tmp):
    """没有工作目录也没有会话目录：不落盘，也不许往当前目录吐文件。"""
    import os

    old = pathlib.Path.cwd()
    try:
        os.chdir(tmp)
        before = {p.name for p in pathlib.Path.cwd().glob("*.jsonl")}
        c = Ctx()
        with span(c, "tool", "whatever"):
            pass
        assert recorder(c).items(), "内存里还是要记（summary 还要能算）"
        after = {p.name for p in pathlib.Path.cwd().glob("*.jsonl")}
        assert after == before, f"往进程当前目录吐了文件：{after - before}"
    finally:
        os.chdir(old)


def test_a_bad_path_never_breaks_the_task(tmp):
    """路径上是个**文件**：mkdir/open 都会炸，但任务必须照常跑完。"""
    blocked = tmp / "occupied"
    blocked.write_text("我不是目录", encoding="utf-8")
    c = Ctx()
    rec = Recorder(path=blocked / "sub")
    with rec.span("tool", "x"):
        pass
    assert rec.items(), "日志写不了，账还是要记"
    assert blocked.read_text(encoding="utf-8") == "我不是目录"


def test_rerun_overwrites_rather_than_appends(tmp):
    for name in ("第一次", "第二次"):
        c = Ctx(session=tmp / "sess")
        with span(c, "tool", name):
            pass
    rows = _rows(tmp / "sess" / "timings.jsonl")
    names = [r["name"] for r in rows]
    assert names == ["第二次"], f"重跑应当覆盖（日志描述最近一次），实得 {names}"


def test_disabled_recorder_writes_nothing(tmp):
    f = tmp / "sess" / "timings.jsonl"
    rec = Recorder(path=f, enabled=False)
    with rec.span("tool", "x"):
        pass
    assert not f.exists(), "关掉计时就该一个字都不写"


def _run(tmpdir):
    fns = [(n, f) for n, f in sorted(globals().items())
           if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in fns:
        try:
            fn(tmpdir)
            print(f"PASS {name}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL {name}\n  {e}")
        except Exception as e:                              # noqa: BLE001
            failed += 1
            print(f"ERROR {name}\n  {type(e).__name__}: {e}")
    print(f"\n{failed} failed")
    return failed


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        sys.exit(1 if _run(pathlib.Path(td)) else 0)
