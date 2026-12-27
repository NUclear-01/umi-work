# -*- coding: utf-8 -*-
"""confirm 范式：确定性的方案确认（人在环选择，不调用 LLM）。

步骤文件夹 `confirm.py` 导出：
    build_view(io, env) -> dict       必需：{"prompt", "options"?, "items"?, "mode"?}
    on_approve(io, env, resp) -> dict 可选：确认通过时返回要并入数据的额外字段
    on_feedback(io, env, feedback) -> dict  可选：收到修改反馈时执行副作用并返回并入总线的 dict

`confirm.py` 自身绝不修改 `env` 或 `step` 声明对象（修改反馈通过返回值/io.put 落数据总线）。

选项 label 以编号开头（「3 中止，不交付」）时，用户只回编号即选中该项——否则想中止的人
回一个「3」会被当成一条修改意见重新提问。
"""

from __future__ import annotations

import re

from ..spec.refs import load_module
from ..spec.model import KernelError, StepFailed, NotDelivered
from .base import Paradigm

DEFAULT_OPTIONS = [
    {"value": "approve", "label": "1 通过，继续"},
    {"value": "revise", "label": "2 不通过，反馈修改"},
    {"value": "abort", "label": "3 中止，不交付"},
]

# label 开头的编号：「1 通过」「3 中止」取 1 / 3；「3D视图」不取（数字后紧跟字母）。
_LEADING_NUM = re.compile(r"\s*(\d+)(?![0-9A-Za-z])")


def _label_number(text) -> str:
    m = _LEADING_NUM.match(str(text or ""))
    return m.group(1) if m else ""


class ConfirmParadigm(Paradigm):
    name = "confirm"
    executor = "confirm"

    def validate(self, step):
        if not tuple(getattr(step, "gives", ()) or ()):
            return [f"范式 confirm 的步骤「{step.name}」必须声明非空 delivers"]
        return []

    def run(self, step, io):
        flow = io._workflow
        env = getattr(flow, "env", None)
        base_dir = getattr(flow, "base_dir", "") or ""
        ref = str(getattr(step, "confirm_ref", "") or "").strip()
        head = ref.split(":", 1)[0] if ref else ""
        if not head:
            # 兜底：由步骤 label/name 对应目录不猜，报清晰错误
            raise KernelError(f"步骤「{step.name}」缺少 confirm.py 的 build_view 引用")
        mod = load_module(head, base_dir)
        build_view = getattr(mod, "build_view", None)
        if not callable(build_view):
            raise KernelError(f"{head} 里没有可调用的 build_view(io, env)")
        on_approve = getattr(mod, "on_approve", None)
        on_feedback = getattr(mod, "on_feedback", None)

        gives = list(step.gives or ())
        for rnd in range(1, 51):
            io.check_stop()
            view = build_view(io, env)
            if not isinstance(view, dict):
                raise KernelError(f"步骤「{step.name}」的 build_view 必须返回 dict")

            items = view.get("items")
            if items:
                lines = []
                for it in items:
                    if isinstance(it, dict):
                        k = it.get("label") or it.get("key") or it.get("name") or ""
                        v = it.get("value") if "value" in it else (it.get("text") or it.get("content") or "")
                        lines.append(f"{k}：{v}" if k else str(v))
                    else:
                        lines.append(str(it))
                if lines:
                    io.progress("📋 待确认摘要：\n" + "\n".join(lines[:30]), "human")

            options = view.get("options") or DEFAULT_OPTIONS
            mode = view.get("mode") or "choice"
            prompt = str(view.get("prompt") or "请确认这一版是否可交付")
            resp = io.checkpoint(prompt, mode=mode, options=options)
            if not isinstance(resp, dict):
                resp = {"value": resp, "content": "" if resp is None else str(resp)}

            val = self._normalize_value(resp.get("value"), options)
            val_str = str(val or "").strip()

            if val_str.lower() in ("approve", "1"):
                res = {gives[0]: True}
                if callable(on_approve):
                    extra = on_approve(io, env, resp)
                    if isinstance(extra, dict):
                        res.update(extra)
                    elif extra is not None:
                        raise KernelError(f"步骤「{step.name}」的 on_approve 应返回 dict 或 None")
                return res

            if val_str.lower() == "abort":
                reason = str(resp.get("content") or view.get("note") or view.get("prompt") or "").strip()
                raise NotDelivered(reason or f"「{step.name}」由人确认不交付")

            feedback = str(resp.get("content") or val or "").strip()
            if callable(on_feedback):
                extra = on_feedback(io, env, feedback)
                if isinstance(extra, dict) and extra:
                    for k, v in extra.items():
                        io.put(str(k), v)
                continue
            res = {gives[0]: False}
            if len(gives) > 1:
                res[gives[1]] = feedback
            return res

        raise StepFailed(f"「{step.name}」确认反馈超过 50 轮仍未收敛，终止确认")

    @staticmethod
    def _normalize_value(raw, options):
        val = raw
        if isinstance(val, dict):
            val = val.get("value", val.get("option", val.get("key")))
        if isinstance(val, str):
            text = val.strip()
            for o in options or ():
                if isinstance(o, dict) and text == str(o.get("label") or "").strip():
                    return o.get("value")
            # label 带编号时只回编号也应命中该项。此前这里只特判了「1」=approve，
            # 回「3」会被当成一条修改意见重新提问——想中止却止不住。
            num = _label_number(text)
            if num:
                for o in options or ():
                    if isinstance(o, dict) and _label_number(o.get("label")) == num:
                        return o.get("value")
        return val
