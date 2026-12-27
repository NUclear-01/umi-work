# -*- coding: utf-8 -*-
"""llm —— 模型节点与工具协议。

    node.py     单节点执行：往返、工具循环、截断、重试、流式、心跳、事实卡、round_inbox
    tool.py     ToolSpec 与 openai_tool_schema 导出
    client.py   客户端与配置解析（经 Ports 注入）
"""

from __future__ import annotations

from .tool import ToolSpec, openai_tool_schema  # noqa: F401

__all__ = ["ToolSpec", "openai_tool_schema"]
