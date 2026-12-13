# -*- coding: utf-8 -*-
"""第 4 步的停止判据（`flow.yaml` 的 `stop_when:` 指这里）。

只看**事实**：人有没有通过 `submit` 交卷（标记在 `env` 上），不听模型自述"我已经问清楚了"。

`stop_when(io, env) -> bool` 由框架在两处问：一次模型调用收束之后、
以及每个 episode 开始之前（这一步 `episodes: 1`，只有前一处会生效）。
"""

from __future__ import annotations


def submitted(io, env) -> bool:
    return bool(getattr(env, "submitted", False))
