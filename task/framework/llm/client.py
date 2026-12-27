# -*- coding: utf-8 -*-
"""模型客户端与配置的公开转手（实现位于 `llm/node.py`，配置经 `Ports` 注入）。"""

from __future__ import annotations

from .node import LLMUnavailable, build_client, resolve_llm_config

__all__ = ["build_client", "resolve_llm_config", "LLMUnavailable"]
