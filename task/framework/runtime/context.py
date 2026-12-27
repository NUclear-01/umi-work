# -*- coding: utf-8 -*-
"""单次任务运行的内部上下文 `RunContext` 与只读环境底座 `EnvBase`。

`RunContext` 承载一次运行的全部可变状态：事件发射、流程预告、进度/产物、token 用量、
人在环检查点（含 FormDraft 表单草稿与导入合并）、停止旗标与 `Ports` 端口。
它不属于任务公开 API（任务只拿 `StepIO`）。
"""

from __future__ import annotations

import copy
import json
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..ports import Ports, get_ports
from ..spec.model import KernelError
from .bus import TaskData
from .forms import FormDraft, form_field_keys, validate_form_values

TRACE_KINDS = ("step", "round", "tool", "problem", "human", "output", "note")

__all__ = ["TaskStopped", "EnvBase", "RunContext", "TRACE_KINDS", "prepare_environment"]


class TaskStopped(Exception):
    """任务被人主动中止时抛出。"""


def _noop_notify(text: str, kind: str = "") -> None:
    return None


@dataclass(frozen=True)
class EnvBase:
    """任务运行环境底座（只读）：路径、变体名与播报回调。"""

    task_id: str
    pkg_dir: Path
    flow_dir: Path
    session_dir: Path
    outputs_dir: Path
    uploads_dir: Path
    workdir: Path
    workdir_name: str
    variant: str = ""
    tool_dir: Path | None = None
    notify: Callable[[str, str], None] = _noop_notify


def _summarize(value, content="") -> str:
    if content and str(content).strip():
        text = str(content).strip()
    elif isinstance(value, dict):
        parts = [f"{k}={json.dumps(v, ensure_ascii=False, default=str) if isinstance(v, (dict, list)) else v}"
                 for k, v in list(value.items())[:8]]
        text = "，".join(parts)
    elif value is None:
        text = ""
    else:
        text = str(value)
    text = " ".join(text.split())
    return text if len(text) <= 300 else text[:297] + "…"


class RunContext:
    """一次任务运行的上下文（仅供框架内部引擎/范式/节点使用）。"""

    def __init__(self, *, session_dir, workdir_path=None, task_dir=None, pkg_dir=None,
                 flow_dir=None, task_id: str = "", outputs_dir=None, uploads_dir=None,
                 ports: Ports | None = None, event_sink=None, env=None,
                 variant: str = "", tool_dir=None, form_path: str | None = None,
                 sid: str | None = None):
        self._lock = threading.RLock()
        self._event_sink = event_sink if callable(event_sink) else (lambda ev: None)
        self.session_dir = Path(session_dir).resolve()
        self.session_dir.mkdir(parents=True, exist_ok=True)
        self._outputs_dir = Path(outputs_dir) if outputs_dir else self.session_dir / "outputs"
        self.uploads_dir = Path(uploads_dir) if uploads_dir else self.session_dir / "uploads"

        self.task_id = str(task_id or "")
        self.pkg_dir = Path(pkg_dir) if pkg_dir else (Path(task_dir) if task_dir else None)
        self.task_dir = Path(task_dir) if task_dir else self.pkg_dir
        self.flow_dir = Path(flow_dir) if flow_dir else None
        self.workdir_path = Path(workdir_path) if workdir_path else self.session_dir
        self.workdir = str(self.workdir_path)
        self.sid = str(sid if sid is not None else self.session_dir.name)

        self.ports = ports if isinstance(ports, Ports) else get_ports()
        self.env = env
        self.variant = str(variant or "")
        self.tool_dir = Path(tool_dir) if tool_dir else None
        self.form_path = form_path

        self._stopped = False
        self.stop_requested = False
        self._checkpoint_event: threading.Event | None = None
        self._checkpoint_response = None
        self._pending: dict | None = None
        self._form_drafts: dict[str, FormDraft] = {}

        self.usage = {"prompt": 0, "completion": 0, "calls": 0,
                      "last_prompt": 0, "last_completion": 0, "total": 0}
        self.context_stats = {
            "peak_prompt": 0, "peak_context": 0,
            "episode_peak_prompt": 0, "episode_peak_context": 0,
        }
        self.prompt_components: dict = {}
        self.on_usage = None
        self.signals = {"last_response": "", "next_action": ""}
        self.flow = {"steps": [], "meta": [], "index": -1}

        self._data = TaskData(emit=self.emit)
        self.artifact_count = 0
        self.step_artifacts = None
        self.step_delivered: set = set()

    # ---------------- 事件与播报 ----------------
    def emit(self, ev, *extra):
        if extra or not isinstance(ev, dict):
            raise TypeError("RunContext.emit() 只接受一个事件字典")
        with self._lock:
            return self._event_sink(ev)

    def progress(self, text, kind=""):
        k = kind if kind in TRACE_KINDS else "note"
        return self.emit({"type": "task_progress", "content": str(text), "kind": k})

    # ---------------- 用量与峰值 ----------------
    def add_usage(self, prompt, completion):
        with self._lock:
            try:
                p = int(prompt or 0)
                c = int(completion or 0)
            except (TypeError, ValueError):
                return
            self.usage["prompt"] += p
            self.usage["completion"] += c
            self.usage["calls"] += 1
            self.usage["last_prompt"] = p
            self.usage["last_completion"] = c
            self.usage["total"] = self.usage["prompt"] + self.usage["completion"]
            stats = self.context_stats
            stats["peak_prompt"] = max(stats["peak_prompt"], p)
            stats["peak_context"] = max(stats["peak_context"], p + c)
            stats["episode_peak_prompt"] = max(stats["episode_peak_prompt"], p)
            stats["episode_peak_context"] = max(stats["episode_peak_context"], p + c)
        self.emit({"type": "task_usage", "usage": dict(self.usage)})
        cb = self.on_usage
        if callable(cb):
            try:
                cb(self)
            except TypeError:
                try:
                    cb()
                except Exception:
                    pass
            except Exception:
                pass

    def reset_episode_peaks(self):
        with self._lock:
            self.context_stats["episode_peak_prompt"] = 0
            self.context_stats["episode_peak_context"] = 0

    # ---------------- 停止 ----------------
    def request_stop(self):
        with self._lock:
            self._stopped = True
            self.stop_requested = True
            ev = self._checkpoint_event
        if ev is not None:
            ev.set()

    def check_stopped(self):
        if self._stopped:
            raise TaskStopped("任务已被用户中止")

    # ---------------- 目录与数据总线 ----------------
    @property
    def outputs_dir(self) -> Path:
        with self._lock:
            self._outputs_dir.mkdir(parents=True, exist_ok=True)
            return self._outputs_dir

    @property
    def data(self) -> TaskData:
        return self._data

    @data.setter
    def data(self, value):
        self._data = value

    def run_program(self, argv, **kw):
        from .console import run_program
        return run_program(self, argv, **kw)

    # ---------------- 流程预告与产物 ----------------
    @staticmethod
    def _step_label_meta(item):
        if isinstance(item, str):
            return item.strip(), {}
        if isinstance(item, dict):
            return str(item.get("name") or "").strip(), dict(item)
        label = str(getattr(item, "name", "") or "").strip()
        meta = item.meta() if callable(getattr(item, "meta", None)) else {}
        return label, dict(meta or {})

    def plan(self, steps, meta=None):
        labels, metas = [], []
        for item in (steps or []):
            label, m = self._step_label_meta(item)
            if not label:
                continue
            labels.append(label)
            metas.append(m)
        if isinstance(meta, (list, tuple)):
            metas = [dict(m or {}) for m in meta][:len(labels)]
            metas += [{}] * (len(labels) - len(metas))
        if not labels:
            self.progress("⚠️ plan() 收到空步骤列表，已忽略", "problem")
            return
        with self._lock:
            old = self.flow.get("steps") or []
            self.flow = {"steps": labels, "meta": metas, "index": -1}
        if old and old != labels:
            self.progress("⚠️ 流程被重新声明：" + " → ".join(old) + " 改为 " + " → ".join(labels), "problem")
        self.emit({"type": "task_plan", "steps": labels, "index": -1, "meta": metas})

    def step(self, name):
        if not self.flow.get("steps"):
            self.progress(f"⚠️ 没预告流程就直接进入了步骤「{name}」，步骤条从这一步开始显示", "problem")
            self.plan([name])
        steps = self.flow["steps"]
        if isinstance(name, int):
            idx = name
        else:
            text = str(name).strip()
            idx = steps.index(text) if text in steps else -1
        if not (0 <= idx < len(steps)):
            self.progress(f"⚠️ 步骤「{name}」不在预告的流程里（{' → '.join(steps)}），步骤条不前进", "problem")
            return
        with self._lock:
            self.flow["index"] = idx
        self.emit({"type": "task_step", "index": idx, "label": steps[idx], "total": len(steps)})

    def artifact(self, filename, url=None, label=""):
        declared = self.step_artifacts
        if declared is not None and str(filename) not in declared:
            raise KernelError(
                f"产物 {filename} 没有在本步 steps.yaml 的 artifacts 里声明"
                f"（这一步声明了：{sorted(declared) or '无'}）。")
        with self._lock:
            self.artifact_count += 1
        self.emit({"type": "task_artifact", "filename": filename, "url": url, "label": label})

    def deliver(self, filename):
        name = str(filename)
        declared = self.step_artifacts
        if not declared:
            raise KernelError(f"本步没有在 steps.yaml 里声明任何产物，不能登记 {name}")
        if name not in declared:
            raise KernelError(f"产物 {name} 没有在本步 steps.yaml 的 artifacts 里声明"
                              f"（这一步声明了：{sorted(declared)}）")
        if not (self.outputs_dir / name).is_file():
            raise KernelError(f"产物 {name} 不在 outputs/ 下，登记不了（先写文件再登记）")
        self.artifact(name, label=declared[name])
        self.step_delivered.add(name)
        return name

    # ---------------- 人在环检查点 ----------------
    @property
    def pending_checkpoint(self) -> dict | None:
        with self._lock:
            if self._pending is None:
                return None
            info = copy.deepcopy(self._pending)
            draft = self._form_drafts.get(info.get("checkpoint_id", ""))
            if draft is not None:
                info["values"] = copy.deepcopy(draft.values)
            return info

    def checkpoint(self, prompt, default=None, mode="text", options=None, **kw):
        self.check_stopped()
        cid = uuid.uuid4().hex
        ev_obj = threading.Event()
        ev = {
            "type": "checkpoint",
            "checkpoint_id": cid,
            "prompt": prompt,
            "mode": mode,
            "options": options or [],
            "default": default,
        }
        for extra_key in ("skill", "fields", "guide", "multi_guide"):
            if extra_key in kw:
                ev[extra_key] = kw[extra_key]

        draft = None
        if mode == "form" and kw.get("form_schema") is not None:
            base_values = kw.get("base_values")
            if base_values is None:
                base_values = kw.get("base") or {}
            draft = FormDraft(cid, kw["form_schema"], base_values)
            ev["form_schema"] = draft.schema
            ev["values"] = copy.deepcopy(draft.values)

        with self._lock:
            self._checkpoint_event = ev_obj
            self._checkpoint_response = None
            self._pending = {k: v for k, v in ev.items() if k != "type"}
            if draft is not None:
                self._form_drafts[cid] = draft

        self.emit(ev)

        try:
            while not ev_obj.wait(0.3):
                if self._stopped:
                    raise TaskStopped("任务已被用户中止")
            self.check_stopped()
            with self._lock:
                resp = self._checkpoint_response
        finally:
            with self._lock:
                if self._pending is not None and self._pending.get("checkpoint_id") == cid:
                    self._pending = None
                self._form_drafts.pop(cid, None)

        if not isinstance(resp, dict):
            resp = {"value": resp, "content": "" if resp is None else str(resp)}
        value = resp.get("value")
        content = resp.get("content", "")

        if mode != "form":
            is_empty = content is None or str(content).strip() == ""
            if is_empty and default is not None:
                self.progress(f"↩️ 未输入，已使用默认值 {default}", "human")
                value, content = str(default), str(default)
                resp = {"value": value, "content": content}

        with self._lock:
            self.signals["last_response"] = _summarize(value, content)
        if "value" not in resp:
            resp["value"] = value
        if "content" not in resp:
            resp["content"] = "" if content is None else str(content)
        return resp

    def resolve_checkpoint(self, value, content="") -> bool:
        with self._lock:
            pending = self._pending
            if pending is None or self._checkpoint_event is None or self._checkpoint_event.is_set():
                return False
            cid = str(pending.get("checkpoint_id") or "")
            draft = self._form_drafts.get(cid)
            if draft is not None:
                submitted = value if isinstance(value, dict) else ({} if value is None else {})
                merged = draft.merge_submit(submitted)
                try:
                    clean_fields = validate_form_values(draft.schema, merged)
                except KernelError as exc:
                    # 校验失败绝不唤醒 worker：保留检查点、回送草稿与错误提示让前端继续编辑
                    for k in form_field_keys(draft.schema):
                        if k in submitted:
                            draft.values[k] = copy.deepcopy(submitted[k])
                    pending["values"] = copy.deepcopy(draft.values)
                    # 在锁外/同线程 RLock 均可发射
                    self.progress(f"表单校验未通过：{exc}", "problem")
                    self.emit({
                        "type": "form_draft",
                        "checkpoint_id": cid,
                        "values": copy.deepcopy(draft.values),
                        "notes": [f"表单校验未通过：{exc}"],
                        "errors": [str(exc)],
                    })
                    return False
                for k in clean_fields:
                    if k in draft.values:
                        draft.values[k] = copy.deepcopy(clean_fields[k])
                final_value = {**copy.deepcopy(draft.extras), **clean_fields}
                final_content = str(content or "") or _summarize(final_value)
                self._checkpoint_response = {"value": final_value, "content": final_content}
            else:
                final_value = value
                final_content = str(content if content is not None else "")
                if not final_content and value is not None and not isinstance(value, (dict, list)):
                    final_content = str(value)
                self._checkpoint_response = {"value": final_value, "content": final_content}

            resolved_ev = {
                "type": "checkpoint_resolved",
                "checkpoint_id": cid,
                "value": self._checkpoint_response["value"],
                "content": self._checkpoint_response["content"],
            }
            ev_obj = self._checkpoint_event
            self._pending = None
            self.emit(resolved_ev)
            ev_obj.set()
            return True

    def apply_form_import(self, parsed_values, notes=None, source_name: str = "") -> dict:
        with self._lock:
            draft = None
            cid = ""
            if self._pending is not None:
                cid = str(self._pending.get("checkpoint_id") or "")
                draft = self._form_drafts.get(cid)
            if draft is None:
                return {"ok": False, "error": "当前没有打开的参数表单，导入未生效",
                        "patch": {}, "values": {}, "notes": list(notes or [])}
            res = draft.apply_import(parsed_values or {}, notes=notes, source_name=source_name)
            self._pending["values"] = copy.deepcopy(draft.values)
            self.emit({
                "type": "form_draft",
                "checkpoint_id": cid,
                "values": copy.deepcopy(draft.values),
                "notes": res["notes"],
            })
            return res

    # ---------------- 便捷问答 ----------------
    @staticmethod
    def response_text(resp, default="") -> str:
        if resp is None:
            return default
        if isinstance(resp, dict):
            raw = resp.get("content") or resp.get("value") or ""
        else:
            raw = resp
        text = str(raw).strip()
        return text if text else default

    def ask(self, prompt, default=None, skill="", mode="text", options=None, **kw):
        resp = self.checkpoint(prompt=prompt, default=default, skill=skill,
                               mode=mode, options=options, **kw)
        return self.response_text(resp, "" if default is None else str(default))

    def ask_number(self, prompt, default=0.0, is_int=False, **kw):
        default_num = float(int(default)) if is_int else float(default)
        default_text = str(int(default_num)) if float(default_num).is_integer() else repr(default_num)
        raw = self.ask(prompt, default=default_text, **kw)
        try:
            value = float(raw)
        except (TypeError, ValueError):
            self.progress(f"⚠️ 输入内容 '{raw}' 不是数字，已使用默认值 {default_text}", "problem")
            value = default_num
        return int(round(value)) if is_int else value

    def ask_form(self, prompt, fields, title="参数", **kw):
        resp = self.checkpoint(prompt=prompt, mode="form", fields=fields, **kw)
        raw = resp.get("value") if isinstance(resp, dict) else None
        if not isinstance(raw, dict):
            raw = {}
        out = {}
        for spec in fields:
            key = spec["key"]
            text = "" if raw.get(key) is None else str(raw.get(key)).strip()
            out[key] = text or str(spec.get("default", ""))
        return out


def prepare_environment(task_entry: dict, session_dir: Path, notify: callable) -> tuple[object, EnvBase]:
    """预建会话工作目录与 `EnvBase`；声明了 `env` 槽位则惰性调用 `build_env(base)`。

    返回 `(env, base)`：未声明 `env` 时 `env` 就是只读的 `base`。
    """
    from ..spec.refs import resolve_callable

    entry = task_entry or {}
    session = Path(session_dir)
    outputs = session / "outputs"
    uploads = session / "uploads"
    outputs.mkdir(parents=True, exist_ok=True)
    uploads.mkdir(parents=True, exist_ok=True)

    pkg = Path(entry["pkg_dir"]).resolve()
    flow_dir = Path(entry.get("flow_dir") or (pkg / "flow")).resolve()
    tid = str(entry.get("variant_of") or entry.get("id") or "").strip()
    workdir_name = str(entry.get("workdir") or f"{tid}_work")
    workdir = session / workdir_name
    workdir.mkdir(parents=True, exist_ok=True)

    td = entry.get("tool_dir")
    tool_dir = None
    if td:
        p = Path(str(td))
        tool_dir = p if p.is_absolute() else (pkg / p).resolve()

    def _notify(text: str, kind: str = "") -> None:
        if callable(notify):
            try:
                notify(str(text), str(kind or ""))
            except TypeError:
                try:
                    notify(str(text))  # type: ignore[misc]
                except Exception:
                    pass
            except Exception:
                pass

    base = EnvBase(
        task_id=tid or str(entry.get("id") or ""),
        pkg_dir=pkg,
        flow_dir=flow_dir,
        session_dir=session.resolve(),
        outputs_dir=outputs.resolve(),
        uploads_dir=uploads.resolve(),
        workdir=workdir.resolve(),
        workdir_name=workdir_name,
        variant=str(entry.get("variant") or ""),
        tool_dir=tool_dir,
        notify=_notify,
    )

    env = base
    env_ref = str(entry.get("env") or entry.get("env_ref") or "").strip()
    if env_ref:
        fn = resolve_callable(env_ref, str(pkg), what=f"任务 {entry.get('id')!r} 的 env 装配")
        env = fn(base)
    return env, base
