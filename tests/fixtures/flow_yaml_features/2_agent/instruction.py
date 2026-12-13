# -*- coding: utf-8 -*-
"""夹具 · 每轮指令：每个 episode 前重算，所以能带最新事实。"""

from __future__ import annotations


def build(data: dict) -> str:
    return f"上一轮结论：{data.get('verdict')!r}。请交出 score（0-100）。"
