# -*- coding: utf-8 -*-
"""llm · 工具协议的形状（`ToolSpec` 定义在 `llm/node.py`，此处统一导出）。

`ToolSpec` 是框架与任务之间的工具契约：
    name / description / parameters（OpenAI function schema）/ fn(args, state) -> str

实现纪律（框架保证，不靠任务自觉）：
    · `fn` 抛异常 → 转成 `{"error": …}` 回给模型，**不许掀任务**；
    · 返回值不是字符串 → 序列化成 JSON；
    · 参数不是 dict → 当空参（并照样回 error 给模型）。
"""

from __future__ import annotations

from .node import ToolSpec, openai_tool_schema

__all__ = ["ToolSpec", "openai_tool_schema"]
