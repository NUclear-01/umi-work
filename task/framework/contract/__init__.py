# -*- coding: utf-8 -*-
"""contract —— 输出契约：`Record`/`Field` 系列字段定义与参数补丁校验语义（record.py）。"""

from __future__ import annotations

from .record import (  # noqa: F401
    KEEP,
    Choice,
    ContractViolation,
    Field,
    Integer,
    Number,
    Record,
)

__all__ = ["Record", "Field", "Number", "Integer", "Choice", "KEEP",
           "ContractViolation"]
