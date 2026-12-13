# framework/kernel/__init__.py
"""任务工作流内核：声明式的工作流 / 步骤 / 数据总线 / 执行器。

这是一个**框架包**（没有 `*_main.py`，也不会被 `tasks/__init__.py` 注册成任务）；
任务包单向 import 它，框架不 import 任何任务包。

标准用法（**声明式优先**：顺序在 `flow.yaml`，实现在步骤文件夹）：

    # tasks/myjob/myjob_main.py
    import pathlib
    from framework.kernel import Task
    from framework.kernel.flow_yaml import load_flow

    FLOW_DIR = pathlib.Path(__file__).resolve().parent / "flow"
    TASK = Task(id="myjob", name="示例任务",
                workflow=load_flow(FLOW_DIR.resolve()),
                workdir="myjob_work")

    # flow/flow.yaml      ← 步骤顺序、needs/delivers、产物声明，全在这里
    # flow/1_read/step.py ← code 步：def run(io, env)

`flow.yaml` 认的字段以 `flow_yaml.py` 的解析代码为准（那张表就是真值）。

手写形状对象（不用 yaml）：`Workflow([Step(...)])` 也支持，只在"流程需要
运行时按上下文拼装"时用——变体、动态步骤。手写时字段名与 yaml 一一对应：
`delivers:` 对应 `Step.gives`，产物声明对应 `Step.deliverables`。

    from framework.contract import Number, Record
    PARAMS = Record(Number("radius", "半径", 80.0, minimum=1, maximum=500))
    WF = Workflow([Step("读参数", gives=("params",), run=read_params)])

分工：
    spec.py       形状（Task/Workflow/Step/AgentSpec/CollabSpec/Variant/异常）
    flow_yaml.py  flow.yaml → Workflow（**声明的入口**）
    refs.py       "路径:函数" 引用的解析与存在性校验
    data.py       步骤间数据总线（TaskData）
    engine.py     驱动（StepIO + run_workflow）
    agent.py      单模型步骤执行器（技能绑定、结构化输出）
    collab.py     多模型协作步骤执行器（N 角色、可空闸门）
    skills.py     技能解析（任务包 skill/ 优先，回退全局 skills/）
    console.py    程序执行 + 实时终端流
"""

from .console import Console, ProcResult
from .data import DataValueMissing, TaskData
from .engine import StepIO
from .env import EnvBase, build_base, ensure_workdir
from .spec import (
    STEP_KINDS,
    AgentSpec,
    CollabSpec,
    KernelError,
    Role,
    SkillNotFound,
    Step,
    StepDecl,
    StepFailed,
    StepInputMissing,
    Task,
    Variant,
    VariantError,
    Workflow,
)

__all__ = [
    # 形状
    "Task", "Workflow", "Step", "StepDecl", "AgentSpec", "CollabSpec", "Role", "Variant",
    "STEP_KINDS",
    # 数据与执行
    "TaskData", "StepIO", "ProcResult", "Console", "EnvBase", "build_base", "ensure_workdir",
    # 异常
    "KernelError", "StepInputMissing", "StepFailed", "DataValueMissing",
    "SkillNotFound", "VariantError",
]