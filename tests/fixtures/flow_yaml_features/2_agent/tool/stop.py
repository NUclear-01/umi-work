# -*- coding: utf-8 -*-
"""夹具 · 确定性停止判据（flow.yaml 的 `stop_when:` 指向这里）。

签名按 `kernel/agent.py:_stop_check`：先试 `fn(io, h, ctx=...)`，不吃关键字再退
`fn(io, h)`。返回 True = "已经不用再改了"，框架立刻收束，不给模型继续想的机会。
"""

from __future__ import annotations


def verdict_clean(io, env) -> bool:
    verdict = io.get("verdict") or {}
    return bool(verdict.get("clean"))
