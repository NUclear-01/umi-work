# -*- coding: utf-8 -*-
"""code 范式：调用步骤文件夹内声明的 `run(io, env)` 确定性程序。"""

from __future__ import annotations

from .base import Paradigm


class CodeParadigm(Paradigm):
    name = "code"
    executor = "code"

    def run(self, step, io):
        flow = io._workflow
        fn = step.resolve_run(getattr(flow, "base_dir", "") or "")
        out = fn(io, getattr(flow, "env", None))
        if out is None or isinstance(out, dict):
            return out
        return {step.name: out}
