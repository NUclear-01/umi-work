# -*- coding: utf-8 -*-
"""第 1 步 · 读入目标（code 步）。

约定：`def run(io, env) -> dict`。

* `io` 是框架给的**唯一门面**（进度播报、产物登记、问人、运行态读写、路径、跑程序）；
  `ctx / step / workflow / data` 全是私有件，任务摸不到（有测试钉着）。
* `env` 是 `task.yaml` 的 `env:` 建的那个运行期对象（本示例是 `env.py:Env`，只管收尾）；
  不写 `env:` 的任务收到的是框架的底座 `EnvBase`（这里不用它，照样能跑）。
* **返回值会并进运行态**；下游只能用 `delivers` 里点名的键做 `needs` —— 这就是步骤之间
  唯一的数据契约，`task/docs/02-task-authoring.md`。
"""

from __future__ import annotations

TARGET = 45               # 真实任务的对应物：表单填进来的判据口径（见 tasks/demo_budget_split/form.py）


def run(io, env) -> dict:
    io.progress(f"读入目标分数：{TARGET}（真实任务里这一步通常是表单或上传件）", "step")
    return {"target": TARGET}
