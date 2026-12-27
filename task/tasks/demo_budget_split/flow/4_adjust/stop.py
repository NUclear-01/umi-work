# -*- coding: utf-8 -*-
"""第 4 步停止判据：人通过 submit 工具交卷（标记在 `env.submitted`）即收束。"""

from __future__ import annotations


def stop(io, env) -> bool:
    return bool(getattr(env, "submitted", False))
