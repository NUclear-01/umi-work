# -*- coding: utf-8 -*-
"""运行期环境（`task.yaml` 的 `env: env.py:build_env`）。

框架在 `load_flow` **之前**算好底座 `EnvBase`（只读），然后调一次 `build_env(base)`，
把它原样递给每个 `run(io, env)` / `refresh(io, env)` / `make_tools(data, env, io)` /
`stop_when(io, env)` / `teardown(env)` —— **框架不认识里面的字段**。

这个示例为什么需要它：agent 步的"人已交卷"这个标记必须放在一个**跨轮次、跨工具**活着的地方，
而 `EnvBase` 是 `frozen` 的（不能往上挂东西）。所以"要挂活对象"的判据就是这里：
`stop_when` 要读的东西 → 放自己的 `Env`。真实任务的对应物还要放常驻子进程与判据账本
（见 `tasks/demo_hello_gate/` 与 `task/docs/02-task-authoring.md`）。

路径与名字一律从 `base` 取，不要再抄一份第二真值。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class Env:
    base: Any                       # framework.store.session.EnvBase（只读）
    submitted: bool = False         # 人已交卷（submit 工具置位，stop_when 读它）
    note: str = ""                  # 人最后那一句结论（交付说明里带上）


def build_env(base) -> Env:
    return Env(base=base)
