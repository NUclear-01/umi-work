# -*- coding: utf-8 -*-
"""夹具 · agent 步的输出契约（flow.yaml 的 `contract:` 指向这里的 RECORD）。"""

from __future__ import annotations

from framework.contract import Integer, Record

RECORD = Record(
    Integer("score", "评分", default=50, minimum=0, maximum=100),
)
