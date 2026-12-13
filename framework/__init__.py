"""框架层（framework）：工作流内核、模型调用、契约、上下文、计时、任务注册表。

这里是**机制**，不是业务：本包不许 import `tasks/` 下的任何任务包
（守门：`tests/test_layering.py::test_framework_does_not_import_task_packages`）。
依赖方向单向 —— 任务认识框架，框架不认识任何具体任务。

| 模块 | 职责 |
|---|---|
| `kernel/spec.py` | 形状：Task / Workflow / Step / AgentSpec / 异常 |
| `kernel/flow_yaml.py` | `flow.yaml` → Workflow（**声明的入口**，字段真值在这份代码里） |
| `kernel/engine.py` | 驱动：StepIO + run_workflow（数据、事件、容错、产物登记） |
| `kernel/agent.py` | 单模型步骤执行器（prompt 拼装、技能绑定、结构化输出） |
| `kernel/collab.py` | 多模型协作执行器（`flow.yaml` 里以 `type: collab` 声明） |
| `kernel/data.py` refs.py skills.py console.py | 数据总线 / 引用解析 / 手册解析 / 外部程序与终端流 |
| `contract.py` | 参数契约：值类型、纠偏、必须朗读出来的违规说明 |
| `llm_node.py` | 一次模型调用的治理：工具循环、重试、停止判据、token 记账 |
| `context.py` | 会话上下文：事件外发、问人（checkpoint/ask）、产物、停止 |
| `timing.py` | 计时（step / tool / llm 三处自动埋点，任务侧一行不写） |
| `registry.py` | 任务自动发现与注册表 `TASKS` |
| `paths.py` | 仓库级目录常量（outputs / uploads / user_history / static / skills / nouns） |

任务侧请读 `../docs/09-new-task.md`（新建任务）与
`../docs/11-alpha-architecture.md`（架构总览）。
"""
