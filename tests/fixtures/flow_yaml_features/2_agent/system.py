# -*- coding: utf-8 -*-
"""夹具 · 动态 system：按当前数据拼（框架把它拼在任务书之后、手册之前）。"""

from __future__ import annotations


def render_system(data: dict) -> str:
    return (f"当前种子 seed={data.get('seed')!r}；"
            f"旁证 note_text={str(data.get('note_text') or '')[:40]!r}。")
