# framework/testing.py
"""测试替身：**不起后端、不跑 CAD、不连模型**也能把一条流程跑到底。

为什么放进框架
--------------
"跑一步看看"这件事只能有一份实现：每个测试文件各写一份 `FakeCtx` / `_IO` /
`fake_model`，一改门面就要全改一遍。这里给一份公共的：

    ctx  = FakeCtx(session_dir)                 # 收事件、回答 checkpoint
    env  = fake_env(session_dir, pkg_dir=...)   # 步骤的 (io, env) 里的 env 替身
    wf   = load_flow(flow_dir, env=env)
    data = run_flow(wf, ctx)                    # 跑完整条流程（模型按脚本回字段）
    with fake_llm({"v": 1}): ...                # 整只换掉模型调用（不跑工具循环）
    run_agent_step(step, io, client=FakeModel([("tool", "try_pick", {}), ("text", "好了")]))
                                                # 跑**真工具循环**：判据、事实卡、空转提醒

任务作者写冒烟测试时只用这些；框架自己的测试也用它。
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from types import SimpleNamespace

__all__ = ["FakeCtx", "FakeModel", "fake_env", "fake_io", "fake_llm", "run_flow",
           "fake_multi_llm"]


class FakeCtx:
    """`TaskContext` 的最小替身：收事件、回答人在环、不碰磁盘以外的东西。

    `answers` 按顺序消费（checkpoint 的返回值）；用完就用 `default`。
    """

    def __init__(self, session_dir=None, *, answers=None, task_dir=None):
        # session_dir=None：不落任何文件（计时日志也不写），纯内存跑
        self.session_dir = Path(session_dir) if session_dir else None
        self.outputs_dir = (self.session_dir / "outputs") if self.session_dir else None
        self.task_dir = task_dir
        self.events: list = []
        self.progress_lines: list[str] = []
        self.artifacts: list[dict] = []
        self.delivered: list[str] = []
        self.asked: list[dict] = []
        self._answers = list(answers or [])
        self.workdir = ""
        self.workdir_path = None
        self.variant = ""
        self.tool_dir = None
        self.data = None
        self.artifact_count = 0
        self.step_artifacts = None
        self.step_delivered = set()
        self.flow = {"steps": [], "meta": [], "index": -1}
        self.pending_import = None
        self.pending_import_name = ""
        self._stopped = False

    # ---- 事件 ----
    def emit(self, ev, *extra):
        self.events.append(ev)

    def progress(self, text, kind=""):
        self.progress_lines.append(str(text))
        self.events.append({"type": "task_progress", "content": str(text), "kind": kind})

    def plan(self, steps, meta=None):
        self.flow = {"steps": list(steps), "meta": list(meta or []), "index": -1}
        self.events.append({"type": "task_plan", "steps": list(steps), "meta": list(meta or [])})

    def step(self, name):
        steps = self.flow.get("steps") or []
        text = str(name)
        self.flow["index"] = steps.index(text) if text in steps else -1
        self.events.append({"type": "task_step", "index": self.flow["index"], "label": text})

    # ---- 产物 ----
    def artifact(self, filename, url=None, label=""):
        self.artifact_count += 1
        self.artifacts.append({"filename": filename, "label": label})
        self.events.append({"type": "task_artifact", "filename": filename,
                            "url": url, "label": label})

    def deliver(self, filename):
        self.delivered.append(filename)
        self.artifact(filename, label=self._declared_label(filename))
        self.step_delivered.add(filename)
        return filename

    def _declared_label(self, filename):
        declared = self.step_artifacts or {}
        return declared.get(filename, filename)

    # ---- 人在环 ----
    def checkpoint(self, prompt, default=None, skill="", mode="text", options=None,
                   fields=None, guide=None, multi_guide=None):
        self.asked.append({"prompt": prompt, "mode": mode,
                           "options": [o.get("label") for o in (options or [])]})
        if self._answers:
            ans = self._answers.pop(0)
        else:
            ans = default if default is not None else ""
        return {"value": ans, "content": ans}

    def ask(self, prompt, default=None, skill="", mode="text", options=None):
        resp = self.checkpoint(prompt, default=default, mode=mode, options=options)
        raw = resp.get("content") if isinstance(resp, dict) else resp
        text = str(raw or "").strip()
        return text or ("" if default is None else str(default))

    def ask_form(self, prompt, fields, **kw):
        resp = self.checkpoint(prompt, mode="form", fields=fields)
        raw = resp.get("value") if isinstance(resp, dict) else None
        out = {}
        for spec in fields or ():
            key = spec.get("key")
            val = (raw or {}).get(key) if isinstance(raw, dict) else None
            out[key] = str(val if val is not None else spec.get("default", ""))
        return out

    def ask_number(self, prompt, default=0.0, is_int=False, **kw):
        raw = self.ask(prompt, default=default, **kw)
        try:
            val = float(raw)
        except (TypeError, ValueError):
            val = float(default)
        return int(round(val)) if is_int else val

    # ---- 中止 ----
    def check_stopped(self):
        if self._stopped:
            raise RuntimeError("任务已被用户中止")

    def request_stop(self):
        self._stopped = True


def fake_env(session=".", *, pkg_dir=None, flow_dir=None, workdir_name="work", **extra):
    """步骤 `(io, env)` 里的 env 替身：只给**框架底座**那些键。

    任务自己的字段（账本、常驻 worker…）由调用方用 `**extra` 传进来 —— 公共替身不认识
    任何具体任务，否则就又变成"框架里出现任务键名"那一类漏点。
    """
    session = Path(session)
    env = SimpleNamespace(
        workdir=session / workdir_name,
        session=session,
        session_dir=session,
        outputs=session / "outputs",
        outputs_dir=session / "outputs",
        uploads=session / "uploads",
        uploads_dir=session / "uploads",
        sessions_root=session.parent,
        workdir_name=workdir_name,
        pkg_dir=Path(pkg_dir) if pkg_dir else None,
        flow_dir=Path(flow_dir) if flow_dir else None,
        base=SimpleNamespace(
            task_id=str(extra.get("task_id") or "test"),
            pkg_dir=Path(pkg_dir) if pkg_dir else session,
            flow_dir=Path(flow_dir) if flow_dir else session,
            session_dir=session,
            sessions_root=session.parent,
            outputs_dir=session / "outputs",
            uploads_dir=session / "uploads",
            workdir=session / workdir_name,
            workdir_name=workdir_name,
            variant="", tool_dir=None,
            notify=lambda text, kind="": None,
            zwcad_bindings=lambda: [],
        ),
        # 这里**不写任何任务字段**。以前塞过 `worker / last_verdict / last_state /
        # trial_log / issued / notes` —— 那是把某个任务的账本漏进了公共替身（框架的自述
        # 不变量："框架里不出现任何任务的键名"）。任务要就用 `**extra` 传：
        #     fake_env(session, worker=FakeWorker(), trial_log=[])
        notify=lambda text, kind="": None,
        zwcad_bindings=lambda: [],
    )
    for k, v in (extra or {}).items():
        if k != "task_id":
            setattr(env, k, v)
    return env


def fake_io(ctx, step, workflow):
    """给单步测试用的真 `StepIO`（内部件是测试替身，任务代码看不到）。"""
    from framework.kernel.data import TaskData
    from framework.kernel.engine import StepIO

    data = getattr(ctx, "data", None)
    if not isinstance(data, TaskData):
        data = TaskData(emit=getattr(ctx, "emit", None))
        ctx.data = data
    io = StepIO(ctx, data, workflow, step)
    io._task_dir = getattr(ctx, "task_dir", None)
    return io


class _FakeMsg:
    def __init__(self, content="", tool_calls=None, reasoning=""):
        self.content = content
        self.tool_calls = tool_calls
        if reasoning:
            self.reasoning_content = reasoning


class _FakeCall:
    def __init__(self, name, args, tag):
        self.id = f"call_{tag}"
        self.type = "function"
        self.function = SimpleNamespace(
            name=name, arguments=json.dumps(args or {}, ensure_ascii=False))


class _FakeResp:
    def __init__(self, msg, finish):
        self.choices = [SimpleNamespace(message=msg, finish_reason=finish)]
        self.usage = None


class FakeModel:
    """脚本化的假模型客户端：跑**完整的工具循环**（`fake_llm` 恰恰测不到那一层）。

        model = FakeModel([("tool", "try_pick", {"pick": 3}),
                           ("tools", [("a", {}), ("b", {})]),   # 一次回多个调用
                           ("text", "就这样")])
        run_agent_step(step, io, client=model)       # 或 run_node(node, ..., client=model)
        model.requests                               # 每次请求当时的 messages

    为什么框架要给这一份：`fake_llm` 是整只替换 `run_node`，拿它测"模型调工具 → 判据收束
    → 事实插回对话"等于把被测对象一起换掉了。于是同一份假客户端在三个测试文件里各抄一遍
    （`_Client/_Msg/_Resp`）—— 假件也只该有一份。

    脚本用完还问，就回一句空正文（让循环自然收尾，不抛）。**流式不在这一份里**：测心跳与
    掐断要的是一条会慢慢吐 chunk 的流（见 `tests/test_iteration_budget.py` 的 `_Stream`），
    形状不同、目的不同，硬并进来只会两边都别扭。用它请关掉 `stream`。
    """

    def __init__(self, script=()):
        self.script = list(script)
        self.calls = 0
        self.requests: list[list[dict]] = []
        self.chat = SimpleNamespace(completions=self)

    def create(self, **kw):
        self.calls += 1
        self.requests.append([dict(m) if isinstance(m, dict) else m
                              for m in (kw.get("messages") or [])])
        if not self.script:
            return _FakeResp(_FakeMsg(""), "stop")
        item = self.script.pop(0)
        kind = item[0]
        if kind == "tool":
            _, name, args = item
            return _FakeResp(_FakeMsg("", [_FakeCall(name, args, self.calls)]), "tool_calls")
        if kind == "tools":
            items = item[1]
            # 形状要验：`("tools", "ping")` 会被 enumerate 成 'p','i','n','g' 造出一串
            # 不存在的工具名，然后"看起来跑完了" —— 假件自己骗人比没假件更坏。
            if not isinstance(items, (list, tuple)) or any(
                    not (isinstance(x, (list, tuple)) and len(x) == 2) for x in items):
                raise ValueError('FakeModel 的 ("tools", …) 要写成 ("tools", [(名字, 参数), …])，'
                                 f"收到 {item[1]!r}")
            calls = [_FakeCall(n, a, f"{self.calls}_{i}") for i, (n, a) in enumerate(items)]
            return _FakeResp(_FakeMsg("", calls), "tool_calls")
        if kind == "text":
            return _FakeResp(_FakeMsg(item[1]), "stop")
        raise ValueError(f"FakeModel 的脚本项不认：{item!r}"
                         "（可用 ('tool', 名, 参数) / ('tools', [(名, 参数)…]) / ('text', 正文)）")


@contextlib.contextmanager
def fake_llm(values=None, *, ok=True, message="ok", changed=None,
             tools_called=(), submitted=None, rounds=1, attempts=1):
    """把模型调用换成脚本返回值（同时补 `agent` 与 `llm_node` 两处入口）。"""
    import framework.kernel.agent as _agent
    import framework.llm_node as _llm

    class _Out:
        def __init__(self):
            self.ok = bool(ok)
            self.message = message
            self.values = dict(values or {})
            self.changed = list(changed if changed is not None else (values or {}).keys())
            self.tools_called = list(tools_called)
            # 默认按"调过的都交出了"算：只关心"这轮有没有交卷"的测试不用多写一个参数
            self.submitted = list(tools_called if submitted is None else submitted)
            self.rounds = rounds
            self.attempts = attempts
            self.timed_out = False
            self.exhausted = False
            self.usage = {}

    def _fn(node, *, instruction=None, base_state=None, ctx=None, client=None, stop_when=None):
        return _Out()

    real_agent, real_llm = _agent.run_node, _llm.run_node
    _agent.run_node = _fn
    _llm.run_node = _fn
    try:
        yield _fn
    finally:
        _agent.run_node = real_agent
        _llm.run_node = real_llm


def run_flow(workflow, ctx=None, *, answers=None, values=None, changed=None):
    """跑完整条流程；返回数据快照。模型调用按 `values` 脚本返回。"""
    ctx = ctx or FakeCtx(getattr(workflow, "base_dir", None) or None,
                         answers=answers)
    with fake_llm(values or {}, changed=changed):
        return workflow.run(ctx)


def fake_multi_llm(*, base_url="http://127.0.0.1:8000/v1", model="test-model") -> None:
    """让没配任何 settings 覆盖的干净机器也能跑需要**构造**真客户端的测试。

    开发机通常有 `settings.local.json` 把 multi_llm 槽位填了，"新克隆没有本机
    覆盖"这个场景就被掩盖：不注入假模型、直接走到客户端构造那步的测试会当场
    `LLMUnavailable`。测试一律零网络 —— 这份槽位只要求**能构造**，永不被拨号。

    用的是框架给宿主的正式注入缝（`settings.bind_multi_llm`，见其模块 docstring）；
    设置文件里填了的字段原样透传，只把没填的补成占位值。
    """
    from . import settings
    from .config import merged

    def _slot(slot: str) -> dict:
        raw = (merged().get("multi_llm") or {}).get(slot) or {}
        out = {k: str(raw.get(k) or "") for k in ("base_url", "model", "api_key")}
        out["base_url"] = out["base_url"] or base_url
        out["model"] = out["model"] or model
        return out

    settings.bind_multi_llm(_slot)