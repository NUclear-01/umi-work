# framework/kernel/facade.py
"""门面内部的取值器（只在框架内部用；任务代码**不许** import 这个模块）。

`StepIO` 的 `ctx / data / step / workflow` 已经私有化（`_ctx/_data/_step/_workflow`），
任务侧要用什么就走门面上的方法。这里单独包一层是为了**测试替身**：测试里的假 io
往往只实现门面方法、内部件仍叫 `ctx/data/step/workflow`，框架读属性时容错一下。

这层容错只服务于测试替身：`framework/testing.py` 的 `fake_io()` 造的真 `StepIO`
内部件仍是私有名，而测试里的假 io 常常只实现门面方法、内部件叫 `ctx/data/step/workflow`。
"""

from __future__ import annotations


def _part(io, name):
    v = getattr(io, "_" + name, None)
    return v if v is not None else getattr(io, name, None)


def ctx_of(io):
    return _part(io, "ctx")


def data_of(io):
    return _part(io, "data")


def step_of(io):
    return _part(io, "step")


def workflow_of(io):
    return _part(io, "workflow")


__all__ = ["ctx_of", "data_of", "step_of", "workflow_of"]