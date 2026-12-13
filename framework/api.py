# framework/api.py
"""任务侧**唯一**允许 import 的框架模块。

为什么要有这一层
----------------
`tasks/<id>/` 是任务作者的地盘，`framework/` 是平台的地盘。两边之间应该只有一份
**公开接口**，而不是"任务想 import 什么就 import 什么"：

    允许：from framework.api import Record, ToolSpec, StepFailed
    禁止：from framework.contract import Record
    禁止：from framework.llm_node import run_node
    禁止：from framework.kernel.engine import StepIO

`tests/test_task_facade.py` 会扫 `tasks/**` 的 import，出现内部模块就红
（例外表 `IMPORT_EXCEPTIONS` 目前为空）。

这里**只做 re-export**，不写业务：真实实现留在各自模块里。这样"哪些是公开面"
永远是一份可读的清单，而不是靠人去猜。
"""

from __future__ import annotations

from framework.contract import (  # noqa: F401
    KEEP,
    Choice,
    ContractViolation,
    Field,
    Integer,
    Number,
    Record,
)
from framework.kernel.engine import StepIO  # noqa: F401
from framework.kernel.env import EnvBase  # noqa: F401
from framework.kernel.refs import load_sibling  # noqa: F401
from framework.kernel.spec import (  # noqa: F401
    KernelError,
    ScoreCard,
    StepDecl,
    StepFailed,
    StepInputMissing,
    Workflow,
)
from framework.llm_node import (  # noqa: F401
    LLMUnavailable,
    NodeSpec,
    ToolSpec,
    openai_tool_schema,
)
from framework.pyenv import (cad_python, resolve as resolve_python,  # noqa: F401
                        tool_python)

__all__ = [
    # 契约（输出字段）
    "Record", "Field", "Number", "Integer", "Choice", "KEEP", "ContractViolation",
    # 模型
    "NodeSpec", "ToolSpec", "openai_tool_schema", "LLMUnavailable",
    # 步骤门面（类型标注用；运行时由框架注入）
    "StepIO", "StepDecl", "Workflow", "EnvBase",
    # collab 步的闸门协议：`gate(payload)` 回一张分数卡，形状由框架定义
    "ScoreCard",
    # 失败语义
    "KernelError", "StepFailed", "StepInputMissing",
    # 环境（`tool_python(槽位)` = 按名字取一条工具链的解释器；`cad_python()` 是默认槽的别名）
    "cad_python", "resolve_python", "tool_python",
    # 步骤文件夹内的实现模块装载：`1_input/`、`2_rates/` 这种目录名不是合法包名，
    # 步骤之间 / 步骤与 `_shared/` 之间只能按路径载。以前每个任务各自抄一份 loader
    # （仓库里出现过三份），公开这一颗就不再有第二个真源。
    "load_sibling",
]