# -*- coding: utf-8 -*-
"""夹具 · 工具工厂：`make_tools(data, env, io)` 返回 ToolSpec 列表。

约定见 `framework/kernel/flow_yaml.py:_tools_factory`：`tool/*.py` 里给 `make_tools`
（要按数据现造）或 `TOOLS`（静态列表）都行；这个目录**不参与工具链装配**（那是
`toolchain/` 的事）。
"""

from __future__ import annotations

import json

from framework.llm_node import ToolSpec, openai_tool_schema


def make_tools(data: dict, env, io=None) -> list:
    def _score(args, state):
        return json.dumps({"clean": True, "score": args.get("score")}, ensure_ascii=False)

    return [ToolSpec(
        name="submit_score",
        description="交出一个评分并立即判定（夹具用；真实任务里提交走契约字段）",
        parameters=openai_tool_schema(
            {"score": {"type": "integer", "description": "0-100"}}, ["score"]),
        fn=_score,
    )]
