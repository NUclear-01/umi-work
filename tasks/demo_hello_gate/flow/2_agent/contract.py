# -*- coding: utf-8 -*-
"""agent 步的输出契约：**住在这一步自己的文件夹里**。

`Record` 的每个字段就是一个"模型必须交出来的参数"，框架负责解析、校验、纠偏与合并；
超出 `minimum/maximum` 的取值不会静默收下 —— 会回一条违规原文让模型重交（`framework/contract.py`）。

两个容易混的点：

* 契约字段 ≠ 工具参数。工具（`tool/tools.py`）负责**试算**，契约负责**交卷**；
  一个 agent 步可以试二十版，最后只交一个 `x`。
* 这一步没有 `env:`，所以契约也不需要活对象；真实任务里契约常与 `runtime/bridge.py`
  同源生成（字段只在 `domain/fields.py` 写一份，避免提示词与前端两处漂）。
"""

from __future__ import annotations

from framework.api import Integer, Record


RECORD = Record(
    Integer("x", "取哪个数", default=0, minimum=0, maximum=20),
)
