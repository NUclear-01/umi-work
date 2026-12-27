# -*- coding: utf-8 -*-
"""`framework.api`：任务层与应用层共同使用的唯一公开接口（纯 re-export）。"""

from __future__ import annotations

from .contract import (  # noqa: F401
    KEEP,
    Choice,
    ContractViolation,
    Field,
    Integer,
    Number,
    Record,
)
from .llm.node import (  # noqa: F401
    LLMUnavailable,
    NodeSpec,
    ToolSpec,
    openai_tool_schema,
)
from .ports import Ports, configure_ports, get_ports, tool_python  # noqa: F401
from .runtime.context import EnvBase, TaskStopped, TRACE_KINDS, prepare_environment  # noqa: F401
from .runtime.engine import RunHandle, StepIO  # noqa: F401
from .runtime.forms import (  # noqa: F401
    parse_literal_assignments,
    run_form,
)
from .runtime.status import resolve_status_tracker  # noqa: F401
from .spec.describe import task_manifest  # noqa: F401
from .spec.forms import (  # noqa: F401
    load_form_schema,
    parse_task_form_import,
)
from .spec.load import build_workflow  # noqa: F401
from .spec.model import (  # noqa: F401
    KernelError,
    NotDelivered,
    ScoreCard,
    StepDecl,
    StepFailed,
    StepInputMissing,
    VariantError,
)
from .spec.refs import load_sibling  # noqa: F401
from .spec.registry import (  # noqa: F401
    catalog,
    discover_tasks,
    get_task,
)

__all__ = [
    # 输出契约
    "Record", "Field", "Number", "Integer", "Choice", "KEEP", "ContractViolation", "ScoreCard",
    # 异常
    "KernelError", "StepFailed", "StepInputMissing", "NotDelivered", "TaskStopped",
    "LLMUnavailable", "VariantError",
    # 类型与门面
    "StepIO", "EnvBase", "StepDecl", "ToolSpec", "NodeSpec", "openai_tool_schema", "Ports", "TRACE_KINDS",
    # 任务侧辅助函数
    "load_sibling", "tool_python", "run_form", "parse_literal_assignments",
    # 宿主侧接口
    "configure_ports", "get_ports", "discover_tasks", "get_task", "catalog",
    "task_manifest", "prepare_environment", "build_workflow", "RunHandle",
    "load_form_schema", "parse_task_form_import", "resolve_status_tracker",
]
