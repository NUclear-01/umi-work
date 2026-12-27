# -*- coding: utf-8 -*-
"""工作流引擎：`StepIO` 任务门面、`run_workflow` 逐步驱动与 `RunHandle` 单次运行句柄。"""

from __future__ import annotations

import copy
import shutil
from pathlib import Path

from .bus import DataValueMissing, TaskData
from .context import RunContext, TaskStopped
from .timing import span as _time_span
from ..ports import Ports, resolve_python_slot
from ..spec.model import KernelError, NotDelivered, StepFailed, StepInputMissing

__all__ = ["StepIO", "run_workflow", "RunHandle"]


class StepIO:
    """步骤代码唯一可见的门面（公开方法严格限于契约白名单）。"""

    __slots__ = ("_ctx", "_data", "_step", "_workflow", "_task_dir")

    def __init__(self, ctx, data, workflow, step):
        self._ctx = ctx
        self._data = data
        self._step = step
        self._workflow = workflow
        self._task_dir = getattr(ctx, "task_dir", None) or getattr(ctx, "pkg_dir", None)

    # ---------------- 路径 ----------------
    def task_dir(self):
        """本任务包根目录。"""
        return self._task_dir

    def session_dir(self):
        return self._ctx.session_dir

    def outputs_dir(self):
        return Path(self._ctx.outputs_dir)

    def data_dir(self):
        path = getattr(self._ctx, "workdir_path", None)
        return Path(path) if path else Path(self._ctx.session_dir)

    # ---------------- 数据 ----------------
    def require(self, *keys):
        return self._data.require(*keys)

    def get(self, key, default=None):
        return self._data.get(key, default)

    def put(self, key=None, value=None, **kw):
        if kw and key is not None:
            raise KernelError("io.put() 一次只用一种写法：位置参数或关键字参数")
        if kw:
            self._data.update(kw, by=getattr(self._step, "name", ""))
        elif key is not None:
            self._data.put(key, value)

    def raw(self):
        return self._data.raw()

    # ---------------- 单次模型调用 ----------------
    def complete(self, system, user, *, name="单次文本调用", scope="LLM1",
                 max_tokens=2048, temperature=0.1, timeout=120.0, **meta):
        from ..llm.node import build_client

        client, cfg = build_client(scope, timeout=timeout, ctx=self._ctx)
        with _time_span(self._ctx, "llm", name, rounds=0, **meta) as sp:
            resp = client.chat.completions.create(
                model=cfg.get("model") or "",
                messages=[{"role": "system", "content": str(system or "")},
                          {"role": "user", "content": str(user or "")}],
                stream=False, temperature=float(temperature),
                max_tokens=int(max_tokens or 1),
            )
            try:
                text = (resp.choices[0].message.content or "").strip()
            except Exception:                    # noqa: BLE001
                text = ""
            usage = getattr(resp, "usage", None)
            if isinstance(usage, dict):
                p = usage.get("input_tokens") or usage.get("prompt_tokens") or 0
                c = usage.get("output_tokens") or usage.get("completion_tokens") or 0
            else:
                p = (getattr(usage, "input_tokens", None)
                     or getattr(usage, "prompt_tokens", None) or 0)
                c = (getattr(usage, "output_tokens", None)
                     or getattr(usage, "completion_tokens", None) or 0)
            try:
                p, c = int(p or 0), int(c or 0)
            except (TypeError, ValueError):
                p = c = 0
            if p or c:
                self._ctx.add_usage(p, c)
            sp.meta.update({"prompt": p, "completion": c, "rounds": 0, "role": "complete"})
            return text

    # ---------------- 声明 ----------------
    def decl(self):
        return self._step.decl()

    def flow(self):
        return tuple(s.decl() for s in (self._workflow.steps or ()))

    # ---------------- 界面 ----------------
    def progress(self, text, kind=""):
        try:
            self._ctx.progress(text, kind)
        except Exception:                    # noqa: BLE001
            pass

    def deliver(self, filename):
        return self._ctx.deliver(filename)

    def collect_products(self, src_dir) -> list:
        src = Path(str(src_dir))
        out = Path(self.outputs_dir())
        out.mkdir(parents=True, exist_ok=True)
        got: list[str] = []
        for item in self.decl().deliverables:
            name = str((item or {}).get("file") or "").strip()
            if not name:
                continue
            here = src / name
            if here.is_file():
                shutil.copyfile(here, out / name)
                self.deliver(name)
                got.append(name)
            elif not (item or {}).get("optional"):
                self.progress(f"⚠️ 没生成 {name}（右栏不会有这一项）", "problem")
        return got

    def program(self, argv, **kw):
        from .console import run_program
        argv_list = list(argv) if isinstance(argv, (list, tuple)) else argv
        if "python_slot" in kw:
            slot = kw.pop("python_slot")
            py = resolve_python_slot(slot, ports=getattr(self._ctx, "ports", None))
            if isinstance(argv_list, list) and argv_list:
                argv_list[0] = py
            else:
                argv_list = [py, argv]
        return run_program(self._ctx, argv_list, **kw)

    def console(self, label="", cmdline=(), cwd="〈本会话目录〉"):
        from .console import Console
        return Console(self._ctx, label=label, cmdline=cmdline, cwd=cwd)

    # ---------------- 交互 ----------------
    def _with_lifecycle(self, fn):
        env = getattr(self._workflow, "env", None)
        if env is None:
            env = getattr(self._ctx, "env", None)
        park = getattr(env, "park", None)
        resume = getattr(env, "resume", None)
        parked = False
        if callable(park):
            try:
                park()
                parked = True
            except Exception as e:                   # noqa: BLE001
                self.progress(f"⚠️ 挂起本步资源失败（{type(e).__name__}: {e}）；照常问人", "problem")
        try:
            return fn()
        finally:
            if parked and callable(resume):
                try:
                    resume()
                except Exception as e:               # noqa: BLE001
                    self.progress(f"⚠️ 恢复本步资源失败（{type(e).__name__}: {e}）："
                                  "下一步的工具可能调不动", "problem")

    def ask(self, prompt, default=None, **kw):
        return self._with_lifecycle(lambda: self._ctx.ask(prompt, default=default, **kw))

    def ask_form(self, prompt, fields, **kw):
        return self._with_lifecycle(lambda: self._ctx.ask_form(prompt, fields, **kw))

    def ask_number(self, prompt, default=0.0, is_int=False, **kw):
        return self._with_lifecycle(
            lambda: self._ctx.ask_number(prompt, default=default, is_int=is_int, **kw))

    def checkpoint(self, prompt, **kw):
        return self._with_lifecycle(lambda: self._ctx.checkpoint(prompt, **kw))

    def check_stop(self):
        return self._ctx.check_stopped()

    def __repr__(self):                      # pragma: no cover
        return f"<StepIO step={self._step.name}>"


def _ensure_data(ctx, workflow) -> TaskData:
    data = ctx.data
    if not isinstance(data, TaskData):
        data = TaskData(emit=getattr(ctx, "emit", None))
        ctx.data = data
    data.set_producers(workflow.producers_map())
    return data


def _dispatch(step, io):
    from ..paradigms import for_step
    return for_step(step).run(step, io)


def _require_declared(step, data) -> None:
    missing = [k for k in (step.gives or ()) if k not in data.raw()]
    if missing:
        raise StepFailed(f"步骤「{step.name}」声明产出 {'、'.join(missing)}，"
                         "却没写进运行态（`delivers` 只是声明，值要靠 return 或 io.put()）")


def _short(e: BaseException) -> str:
    text = f"{type(e).__name__}: {e}"
    return text if len(text) <= 400 else text[:397] + "..."


def run_workflow(workflow, ctx, *, plan: bool = True):
    """按顺序跑完整条流程，返回 `data.raw()` 快照。`ctx` 为 `RunContext`。"""
    if plan:
        ctx.plan(workflow.plan, meta=workflow.meta)
    data = _ensure_data(ctx, workflow)
    produced = []

    for step in workflow.steps:
        ctx.check_stopped()
        ctx.step(step.name)
        data.set_step(step.name)
        ctx.step_artifacts = ({d["file"]: d.get("label") or d["file"]
                               for d in step.deliverables} or None)
        ctx.step_delivered = set()
        io = StepIO(ctx, data, workflow, step)
        if step.note and step.console:
            io.progress(f"ℹ️ {step.note}", "step")

        # ---- 1) 输入必到
        try:
            if step.needs:
                io.require(*step.needs)
        except DataValueMissing as e:
            if step.optional:
                io.progress(f"⚠️ 跳过「{step.name}」：{e}", "problem")
                continue
            raise StepInputMissing(f"「{step.name}」开始前就缺输入：{e}") from e

        before_artifacts = _artifact_count(ctx)

        # ---- 2) 分派（带重试）
        result = None
        last_error = None
        attempts = max(0, int(step.retry)) + 1
        for attempt in range(1, attempts + 1):
            ctx.check_stopped()
            ctx.step_delivered = set()
            try:
                with _time_span(ctx, "step", step.name, attempt=attempt):
                    result = _dispatch(step, io)
                last_error = None
                break
            except (TaskStopped, NotDelivered):
                raise                                   # 人的决定绝不重试或兜底吞掉
            except Exception as e:                      # noqa: BLE001
                from ..llm.node import LLMUnavailable
                if isinstance(e, (StepInputMissing, DataValueMissing)):
                    raise
                if isinstance(e, LLMUnavailable) and step.default is None and not step.optional:
                    raise
                last_error = e
                if attempt < attempts:
                    io.progress(f"🔁 「{step.name}」第 {attempt} 次失败，重试：{_short(e)}", "problem")

        # ---- 3) 失败收口与数据并账
        if result is None and last_error is not None:
            if step.default is not None:
                io.progress(f"⚠️ 「{step.name}」失败，改用兜底值：{_short(last_error)}", "problem")
                data.update(step.default, by=step.name)
            elif step.optional:
                io.progress(f"⚠️ 「{step.name}」失败已跳过（optional）：{_short(last_error)}", "problem")
            else:
                raise StepFailed(f"步骤「{step.name}」失败：{_short(last_error)}") from last_error
        elif result:
            data.update(result, by=step.name)

        if not (result is None and last_error is not None):
            try:
                _require_declared(step, data)
            except StepFailed as e:
                if step.default is not None:
                    io.progress(f"⚠️ {e}；改用兜底值", "problem")
                    data.update(step.default, by=step.name)
                elif step.optional:
                    io.progress(f"⚠️ {e}；这一步是 optional，先认下", "problem")
                else:
                    raise
            produced.append((step.name, list((result or {}).keys())))

        if step.deliverables and not (result is None and last_error is not None):
            _register_deliverables(io, step)

        if step.deliverable and not step.deliverables \
                and _artifact_count(ctx) <= before_artifacts:
            io.progress(f"⚠️ 「{step.name}」声明了交付物，但这一步没有登记任何产物"
                        "（应调用 io.deliver(...) 或把它写进 steps.yaml 的 artifacts）", "problem")

    return data.raw()


def _register_deliverables(io, step) -> None:
    ctx = io._ctx
    out_dir = ctx.outputs_dir
    delivered = getattr(ctx, "step_delivered", set()) or set()
    for d in step.deliverables:
        fn = d["file"]
        if fn in delivered or d.get("optional"):
            continue
        path = Path(out_dir) / fn if out_dir else None
        if path is not None and path.is_file():
            ctx.artifact(fn, label=d.get("label") or fn)
        else:
            raise StepFailed(
                f"「{step.name}」声明的交付物没有生成：{fn}"
                "（步骤应把文件写到 outputs/；声明见 steps.yaml）")


def _artifact_count(ctx) -> int:
    try:
        return int(getattr(ctx, "artifact_count", 0) or 0)
    except Exception:
        return 0


class RunHandle:
    """单次任务运行句柄：宿主在后台线程里调用 `.run()`。"""

    def __init__(self, workflow, *, session_dir: Path, workdir_path: Path | None = None,
                 task_id: str = "", pkg_dir: Path | None = None, flow_dir: Path | None = None,
                 task_dir=None, ports: Ports | None = None, event_sink=None, env=None,
                 variant: str = "", tool_dir=None, form_path: str | None = None):
        self.workflow = workflow
        run_env = env if env is not None else getattr(workflow, "env", None)
        self.env = run_env
        workflow.env = run_env

        session_dir = Path(session_dir)
        wd_name = str(getattr(workflow, "workdir_name", "") or
                      getattr(run_env, "workdir_name", "") or "").strip()
        if workdir_path is None:
            workdir_path = Path(getattr(run_env, "workdir", None) or
                                (session_dir / wd_name if wd_name else session_dir))

        cand_pkg = pkg_dir or task_dir or getattr(workflow, "pkg_dir", None) or getattr(run_env, "pkg_dir", None)
        pkg_dir = Path(cand_pkg) if cand_pkg else None
        tdir = Path(task_dir) if task_dir else pkg_dir
        fid = Path(flow_dir) if flow_dir else (
            Path(workflow.base_dir) if getattr(workflow, "base_dir", "") else None)
        tid = str(task_id or getattr(workflow, "task_id", "") or getattr(run_env, "task_id", "") or "")

        self._ctx = RunContext(
            session_dir=session_dir,
            workdir_path=Path(workdir_path),
            task_dir=tdir,
            pkg_dir=pkg_dir,
            flow_dir=fid,
            task_id=tid,
            ports=ports,
            event_sink=event_sink,
            env=run_env,
            variant=variant or str(getattr(workflow, "variant", "") or ""),
            tool_dir=tool_dir,
            form_path=form_path if form_path is not None else getattr(workflow, "form_path", None),
        )
        self._ctx.data.set_producers(workflow.producers_map())
        self._closed = False

    def run(self) -> dict:
        status, error = "done", ""
        try:
            run_workflow(self.workflow, self._ctx, plan=True)
        except TaskStopped as e:
            status, error = "stopped", str(e) or "任务已被用户中止"
        except NotDelivered as e:
            status, error = "not_delivered", str(e) or "人决定不交付"
        except Exception as e:                      # noqa: BLE001
            status, error = "failed", f"{type(e).__name__}: {e}"
        finally:
            self._close_env_once()
        return {"status": status, "error": error, "data": self.data_snapshot()}

    def _close_env_once(self) -> None:
        if self._closed:
            return
        self._closed = True
        close = getattr(self.env, "close", None)
        if not callable(close):
            return
        try:
            close()
        except Exception as e:                      # noqa: BLE001
            try:
                self._ctx.progress(f"⚠️ 收尾（env.close）失败：{type(e).__name__}: {e}", "problem")
            except Exception:
                pass

    def request_stop(self) -> None:
        self._ctx.request_stop()

    def answer_checkpoint(self, value, content="") -> bool:
        return self._ctx.resolve_checkpoint(value, content)

    @property
    def pending_checkpoint(self) -> dict | None:
        return self._ctx.pending_checkpoint

    def apply_form_import(self, parsed_values: dict, notes: list | None = None,
                          source_name: str = "") -> dict:
        return self._ctx.apply_form_import(parsed_values, notes=notes, source_name=source_name)

    def data_snapshot(self) -> dict:
        return dict(self._ctx.data.raw())

    def state_snapshot(self) -> dict:
        ctx = self._ctx
        return {
            "usage": dict(ctx.usage),
            "context_stats": dict(ctx.context_stats),
            "flow": copy.deepcopy(ctx.flow),
            "signals": dict(ctx.signals),
        }
