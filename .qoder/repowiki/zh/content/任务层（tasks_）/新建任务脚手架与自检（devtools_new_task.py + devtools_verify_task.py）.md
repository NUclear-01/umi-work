# 新建任务脚手架与自检（devtools/new_task.py + devtools/verify_task.py）

<cite>
**本文档引用的文件**
- [new_task.py](file://devtools/new_task.py)
- [verify_task.py](file://devtools/verify_task.py)
- [task.yaml](file://tasks/demo_hello_gate/task.yaml)
- [flow.yaml](file://tasks/demo_hello_gate/flow/flow.yaml)
- [1_read/step.py](file://tasks/demo_hello_gate/flow/1_read/step.py)
- [2_agent/instruction.py](file://tasks/demo_hello_gate/flow/2_agent/instruction.py)
- [2_agent/contract.py](file://tasks/demo_hello_gate/flow/2_agent/contract.py)
- [2_agent/prompt.py](file://tasks/demo_hello_gate/flow/2_agent/prompt.py)
- [2_agent/tool/tools.py](file://tasks/demo_hello_gate/flow/2_agent/tool/tools.py)
- [3_check/step.py](file://tasks/demo_hello_gate/flow/3_check/step.py)
- [rule.py](file://tasks/demo_hello_gate/flow/_shared/rule.py)
- [test_scaffold.py](file://tests/test_scaffold.py)
- [test_layering.py](file://tests/test_layering.py)
- [test_flow_schema.py](file://tests/test_flow_schema.py)
</cite>

## 目录
1. [引言](#引言)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [关键组件详解](#关键组件详解)
6. [依赖关系分析](#依赖关系分析)
7. [性能考虑](#性能考虑)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)
10. [附录：从零创建任务的完整流程](#附录从零创建任务的完整流程)

## 引言

本指南面向“从零创建一个可运行、可自检的任务”的开发者。它只关注两个开发期脚本：

- `devtools/new_task.py`：无状态脚手架，接收命令参数后生成任务骨架。
- `devtools/verify_task.py`：运行时前校验器，检查声明、解析与门面依赖，不真实执行 CAD、不连接模型。

两者配合的最小目标很明确：**让新任务的报错尽量出现在编辑期和 CI 自检阶段，而不是运行期或前端页面里**。

脚手架负责“写出能跑的空壳”，自检器负责“确认这份空壳能被框架装载”。任务真正能产出结果时，还要补充步骤实现、刷新钩子、工具与冒烟测试；但在这之前，任何一份能通过 `verify_task.py` 的任务都可以被注册并进入前端列表。

## 项目结构

脚手架把所有产出放在 `tasks/<id>/` 下，没有 Python 入口文件，注册完全依赖 `task.yaml` 的存在与 `flow:` 指向的文件夹：

```mermaid
graph TB
    NewTask["devtools/new_task.py<br/>scaffold()"] --> TaskYaml["tasks/<id>/task.yaml"]
    NewTask --> FlowDir["tasks/<id>/flow/"]
    FlowDir --> FlowYaml["flow/flow.yaml"]
    FlowDir --> StepCode1["flow/1_<name>/step.py"]
    FlowDir --> AgentStep["flow/2_<name>/"]
    AgentStep --> Contract["contract.py : RECORD"]
    AgentStep --> Prompt["prompt.py : PROMPT"]
    AgentStep --> Instruction["instruction.py : build(data)"]
    AgentStep --> Refresh["refresh.py : refresh / stop"]
    AgentStep --> Tools["tool/tools.py : make_tools()"]
    AgentStep --> Skill["skill/manual.md"]
    FlowDir --> Shared["_shared/rule.py : judge(candidate)"]
    NewTask --> SmokeTest["tests/test_<id>.py"]
```

**图表来源**
- [new_task.py:30-110](file://devtools/new_task.py#L30-L110)
- [new_task.py:201-360](file://devtools/new_task.py#L201-L360)
- [new_task.py:360-472](file://devtools/new_task.py#L360-L472)
- [task.yaml:1-22](file://tasks/demo_hello_gate/task.yaml#L1-L22)
- [flow.yaml:1-71](file://tasks/demo_hello_gate/flow/flow.yaml#L1-L71)

### 生成的文件树

以 `python devtools/new_task.py my_task "我的任务" --steps read,measure,report --agent measure --tool dxf_measure.py` 为例，脚手架会生成以下主要产物：

| 路径 | 作用 |
|---|---|
| `tasks/my_task/task.yaml` | 注册表唯一真源：`id`、`name`、`description`、`flow`、`workdir`、`tags`。 |
| `tasks/my_task/flow/flow.yaml` | 步骤清单、数据依赖与 agent 配置；`needs` 已按顺序串好。 |
| `tasks/my_task/flow/1_read/step.py` | code 步模板，签名 `run(io, env)`。 |
| `tasks/my_task/flow/2_measure/` | agent 步模板：`contract.py`、`prompt.py`、`instruction.py`、`refresh.py`、`skill/manual.md`、`tool/tools.py`。 |
| `tasks/my_task/flow/3_report/step.py` | code 步模板，末尾带输出登记。 |
| `tasks/my_task/flow/_shared/rule.py` | 所有 agent 步共用的一条判据口径，避免代码分叉。 |
| `tasks/my_task/flow/_shared/toolchain/README.md` | 使用 `--tool` 时才生成；说明工程脚本放哪儿、怎么加指纹。 |
| `tests/test_my_task.py` | 用假模型跑通整条链的最小冒烟测试。 |

脚手架要求 `--agent` 必须在 `--steps` 中出现，并把该位置改写成 agent 步文件组；其余位置写入 code 步模板。最后一步若非 agent，会自动追加“写入报告 + 登记产物 + `deliverables` 声明”。

**本节来源**
- [new_task.py:260-472](file://devtools/new_task.py#L260-L472)
- [test_scaffold.py:30-90](file://tests/test_scaffold.py#L30-L90)

## 核心组件

### `scaffold(task_id, name, desc, steps, agent="", tool="", force=False)`

这是脚手架的唯一公共编排函数，`main()` 只做参数切分，调用点只有一处：

```mermaid
flowchart TD
    Start(["开始"]) --> ParseId["清洗 task_id"]
    ParseId --> CheckId["小写字母开头<br/>仅保留字母数字下划线"]
    CheckId --> Valid{"id 合法？"}
    Valid -->|否| ExitId["SystemExit：id 不合法"]
    Valid -->|是| Exist{"目录已存在且未传 force？"}
    Exist -->|是| ExitExist["SystemExit：目录已存在"]
    Exist -->|否| Plan["按步骤生成 folder 计划"]
    Plan --> CheckAgent{"--agent 在步骤里？"}
    CheckAgent -->|否| ExitAgent["SystemExit：--agent 不在 --steps 里"]
    CheckAgent -->|是| BuildFlow["写 flow.yaml 每步 needs / delivers"]
    BuildFlow --> CodeOrAgent{"是否为 agent 步？"}
    CodeOrAgent -->|code| WriteStep["写 step.py 模板"]
    CodeOrAgent -->|agent| WriteAgent["写契约、提示词、指令、刷新、技能、工具"]
    WriteStep --> NextStep{"还有下一步？"}
    WriteAgent --> NextStep
    NextStep -->|是| BuildFlow
    NextStep -->|否| LastCheck{"最后一步是 code？"}
    LastCheck -->|是| AppendDeliver["追加 deliverables 与产出一行"]
    LastCheck -->|否| WriteYaml
    AppendDeliver --> WriteYaml["写 flow/flow.yaml"]
    WriteYaml --> WriteManifest["写 task.yaml"]
    WriteManifest --> ToolTool{"收到 --tool？"}
    ToolTool -->|是| WriteToolchain["写 _shared/toolchain/README.md"]
    ToolTool -->|否| WriteSmoke
    WriteToolchain --> WriteSmoke["写 tests/test_<id>.py"]
    WriteSmoke --> Done(["返回 pkg 目录"])
```

**图表来源**
- [new_task.py:260-472](file://devtools/new_task.py#L260-L472)

### `verify(pkg_dir) -> dict`

自检的核心返回值固定为四个字段：

| 字段 | 类型 | 含义 |
|---|---|---|
| `id` | `str` | 任务包的目录名。 |
| `ok` | `bool` | `problems` 为空则为真。 |
| `problems` | `list[str]` | 所有可读错因。 |
| `manifest` | `dict \| None` | `task.yaml` 解析结果；装配失败时为 `None`。 |

```mermaid
flowchart TD
    Entry(["verify(pkg_dir)"]) --> Resolve["规范化绝对路径"]
    Resolve --> Manifest["manifest_for_dir(pkg)"]
    Manifest --> OkM{"成功？"}
    OkM -->|否| FailM["返回 ok=False<br/>manifest=None"]
    OkM -->|是| LoadFlow["load_flow(flow/)"]
    LoadFlow --> KernelOk{"KernelError？"}
    KernelOk -->|是| FailF["返回 problems=[错误信息]"]
    KernelOk -->|否| Steps["_check_steps(wf)"]
    Steps --> Deps["_check_dependencies(wf)"]
    Deps --> Facade["_check_facade(package)"]
    Facade --> Problems{"问题列表为空？"}
    Problems -->|是| ReturnOK["ok=True"]
    Problems -->|否| ReturnBad["ok=False"]
```

**图表来源**
- [verify_task.py:90-140](file://devtools/verify_task.py#L90-L140)

**本节来源**
- [new_task.py:300-472](file://devtools/new_task.py#L300-L472)
- [verify_task.py:90-140](file://devtools/verify_task.py#L90-L140)

## 架构总览

脚手架和自检器之间没有直接 import 关系，它们通过文件系统契约协作：

```mermaid
graph TB
    DevOps["开发者命令行"] --> NewTask["new_task.py"]
    DevOps --> Verify["verify_task.py"]
    NewTask --> FileSystem["tasks/<id>/"]
    Verify --> FileSystem
    FileSystem --> Manifest["task.yaml"]
    FileSystem --> FlowYaml["flow/flow.yaml"]
    FlowYaml --> Steps["flow/<n>/*"]
    Steps --> CodeSteps["code 步 step.py : run"]
    Steps --> AgentSteps["agent 步 contract / prompt / instruction / refresh / tools"]
    Steps --> CollabSteps["collab 步 roles"]
    Steps --> Shared["_shared/rule.py"]
    NewTask --> Smoke["tests/test_<id>.py"]
    Verify --> Registry["framework.registry.discover"]
    Verify --> Schema["framework.kernel.flow_yaml.load_flow"]
    Verify --> Lint["devtools/lint_names.check_tree"]
```

**图表来源**
- [new_task.py:1-30](file://devtools/new_task.py#L1-L30)
- [verify_task.py:1-40](file://devtools/verify_task.py#L1-L40)
- [verify_task.py:90-176](file://devtools/verify_task.py#L90-L176)

需要特别指出：**脚手架不修改框架源码**。任务侧只有纯数据声明和 Python 文件；`flow:` 由框架按 `framework/kernel/flow_yaml.py::load_flow` 装配，这一步正是 `verify_task.py` 中检测 `KernelError` 的位置。

## 关键组件详解

### 脚手架生成的关键模板

#### code 步模板的 `io` 能力边界

`STEP_DOC` 不是业务文档，而是生成到每个 `step.py` 文件头的约束。它把运行时可访问的门面列成白名单式清单，明确列出：

| 分组 | 代表成员 | 语义 |
|---|---|---|
| 进度与用户交互 | `progress`、`ask`、`ask_form`、`ask_number`、`checkpoint` | 时间线日志、表单与暂停式检查点。 |
| 中止 | `check_stop` | 长循环每圈调用一次，中断后立即抛异常。 |
| 运行态快照 | `raw`、`get`、`put`、`del` | 读是只读快照；写会进入当前步骤上下文。 |
| 产物 | `deliver`、`decl` | 产物文件名已在 `flow.yaml` 声明后才可以登记。 |
| 流程元信息 | `flow`、`outputs_dir`、`session_dir`、`task_dir` | 只读布局能力。 |
| 外部进程 | `program`、`console` | 面向子进程的流式面板。 |

同时，注释明确要求：不要直接使用 `io.ctx`、`io.step`、`io.workflow`。这些内部属性已经关闭，`verify_task.py` 的 AST 门面检查也会继续追踪非法引用。

#### agent 契约中的 `RECORD`

`AGENT_CONTRACT` 使用 `framework.api.Record` 描述模型必须输出的字段。示例使用 `Integer("value", ...)`，并给出三个关键字段：

| 字段 | 用途 |
|---|---|
| `default` | 缺省值。 |
| `minimum` | 下界。 |
| `maximum` | 上界。 |

契约本身不会自动限制 LLM 文本，它定义的是**框架校验与下游读取时的结构化边界**。因此生成模板中，工具的 `_try_candidate` 先用 `int(raw)` 计算判定，再把 `{clean, 候选, 余量}` 包装回 JSON，而 `Contract.RECORD` 则保证最终落盘给下游的数据形状稳定。

#### `AGENT_PROMPT` 与 `AGENT_INSTRUCTION.build(data)`

`PROMPT` 是静态初始任务书，只在首轮发送，模板中填入步骤名即可。

`build(data)` 才是本轮决策的关键。它从 `data["verdict"]` 取出上一轮的实测结论：

- 有结论时：打印候选值、余量和是否合格。
- 没有结论时：告诉模型先交一版候选。
- 无论哪条分支，最后一句都要求“最后按契约字段交出 value”。

模板注释特别提醒：如果缺少 `refresh`，即使 `episodes` 设为多轮，模型也只是拿到同一份上下文重问 N 遍，第二轮看到的仍可能是第一轮草稿里的自述值。**这一行判断是“模型以为自己的草稿是事实”的典型根因**。

#### `AGENT_TOOLS.make_tools` 与 `error` 字典约定

工具工厂接收 `(data, env, io)`，返回 `ToolSpec` 列表。示例中只返回一个 `try_candidate`，其实现要点：

1. 从 `args.get("value")` 取候选；
2. 不存在时返回字符串化错误字典：`{"error": "..."}`；
3. 存在时调 `_shared/rule.py` 的 `judge(candidate)`，再用 `json.dumps` 返回结果。

`flow.yaml` 的 `model.progress` 必须包含这个工具名，否则框架无法区分“在读资料”和“这轮提交了候选”，`nudge_after` 提醒就会失去依据。

#### `_shared/rule.py` 的一次判卷格式

`SHARED_RULE` 要求把唯一真值放在 `flow/_shared/` 而不是某个带数字编号的步骤目录中——因为 `2_xxx` 不是合法模块名，`step.py` 之间无法互相 import。

`judge(candidate)` 返回一个 dict：

| 键 | 语义 |
|---|---|
| `clean` | 是否落在允许范围。 |
| `候选` | 本轮候选值。 |
| `余量` | 上限减去候选后的剩余空间。 |

这一字典既被 refresh 写进运行态，又被 instruction 用于重建每轮事实，还是工具返回值的主体形态。**一旦这里和 step 各自维护一份副本，就会出现“模型认为合格、程序算不合格”的问题。**

**本节来源**
- [new_task.py:30-110](file://devtools/new_task.py#L30-L110)
- [new_task.py:200-260](file://devtools/new_task.py#L200-L260)
- [new_task.py:300-360](file://devtools/new_task.py#L300-L360)
- [rule.py:1-40](file://tasks/demo_hello_gate/flow/_shared/rule.py#L1-L40)

### verify_task.py 的五项检查

| 编号 | 检查内容 | 实现位置 |
|---|---|---|
| 1 | `task.yaml` 合法性、`env:` 可解析 | `manifest_for_dir` 失败时直接返回装配失败。 |
| 2 | `flow.yaml` schema 与步型 | `load_flow` 抛出的 `KernelError` 会原样进入 `problems`。 |
| 3 | 每一步实现可解析 | `_check_steps`。 |
| 4 | `needs` 闭合性 | `_check_dependencies`。 |
| 5 | 门面 lint | `_check_facade` 复用 `lint_names.check_tree`。 |

其中第 3 项细分为三类执行器：

- `code`：尝试 `resolve_run(base)`，若不可调用记为“run 不可调用”；载入期抛异常记为“载入失败”。
- `llm`：要求 `prompt` 或 `system` 非空白；`tools` 必须是可调用或序列；若有 `output`，必须具备 `prompt_schema` 属性。
- `collab`：必须有角色；每个角色的 `system` 可为 callable 或非空字符串；`tools` 若是非空值则需可解析。

第 4 项采用累积集合：对每一步收集尚未出现过的 `needs`，命中即记“输入没人产出”。注意这里的“产出”是**在当前步骤之前已经 by `gives` 登记过**的键，而不是任意历史键。

第 5 项通过动态导入 `devtools/lint_names.py`，再调用 `check_tree(package)`，合并 `undefined` 与 `paths` 两类结果。这意味着 **AST 级 `undefined` 引用和非法路径会被统一汇总到同一份 `problems` 列表**。

**本节来源**
- [verify_task.py:40-90](file://devtools/verify_task.py#L40-L90)
- [verify_task.py:90-140](file://devtools/verify_task.py#L90-L140)

### 命令行用法与机器可读输出

| 命令 | 含义 |
|---|---|
| `python devtools/verify_task.py demo_hello_gate` | 检查 `tasks/demo_hello_gate`。 |
| `python devtools/verify_task.py tasks/demo_hello_gate` | 检查绝对/相对路径。 |
| `python devtools/verify_task.py --all` | 扫描 `registry.TASKS`，排除 variant。 |
| `python devtools/verify_task.py --all --json` | 输出机器可读结果数组。 |

当 `--json` 开启时，不再打印彩色摘要，也不打印“通过数量”，而是直接输出一段 JSON 数组：

| 字段 | 类型 |
|---|---|
| `id` | 任务 id。 |
| `ok` | 是否通过。 |
| `problems` | 全部错误条目。 |
| `manifest` | `task.yaml` 的完整解析结果，可能为 `None`。 |

非 JSON 模式下，CLI 会把 `kind == "llm"` 映射回 `type: agent` 显示，避免把执行器名误当作第三种步型。

```mermaid
sequenceDiagram
    participant User as "开发者"
    participant CLI as "verify_task.main()"
    participant Targets as "_targets()"
    participant Verifier as "verify()"
    participant Registry as "framework.registry"
    participant Flow as "flow_yaml.load_flow"

    User->>CLI: 传入 targets / --all / --json
    alt --all
        CLI->>Registry: discover()
        Registry-->>CLI: TASKS
        CLI->>Targets: 提取 non-variant pkg_dir
    else 显式目标
        CLI->>Targets: 任务 id 或目录
    end
    Targets-->>CLI: Path 列表
    loop 每个包
        CLI->>Verifier: verify(pkg)
        Verifier->>Verfier: manifest_for_dir
        Verifier->>Flow: load_flow(flow_dir)
        Flow-->>Verifier: Workflow 或 KernelError
        Verifier->>Verifier: steps / needs / AST 检查
        Verifier-->>CLI: {id, ok, problems, manifest}
    end
    CLI->>User: 人类摘要或 JSON
```

**图表来源**
- [verify_task.py:110-176](file://devtools/verify_task.py#L110-L176)

**本节来源**
- [verify_task.py:1-176](file://devtools/verify_task.py#L1-L176)

### 与前端联调的最小闭环

脚手架和 `verify_task.py` 都不启动 Web 服务。最小验证链路可以拆成四步：

1. 运行脚手架生成骨架。
2. 运行 `python devtools/verify_task.py <id>`，直到 `ok` 为真。
3. 确保 `test_<id>.py` 用假模型也通过，这能覆盖“框架能装载但实现不可解析”的情形。
4. 启动后端服务，进入前端任务列表，点击刚生成的任务；此时应能看到步骤条执行、agent 刷新卡片、以及右侧产物面板。

前端只是消费框架暴露的流程事件：`task_step`、`task_artifact`、`stream_chunk` 等。因此 `verify_task.py` 通过不了时不应去查前端；而通过后仍要重点观察 refresh 卡片和产物是否对应 `flow.yaml` 中的 `sees` 与 `deliverables`。

[本节属于操作流程说明，不直接分析具体源码]

## 依赖关系分析

```mermaid
graph LR
    A["devtools/new_task.py"] --> B["tasks/<id>/task.yaml"]
    A --> C["tasks/<id>/flow/flow.yaml"]
    A --> D["tests/test_<id>.py"]
    E["devtools/verify_task.py"] --> F["devtools/lint_names.py"]
    E --> G["framework.kernel.spec.KernelError"]
    E --> H["framework.describe.manifest_for_dir"]
    E --> I["framework.kernel.flow_yaml.load_flow"]
    C --> J["framework.kernel.flow_schema.normalize_*"]
    J --> K["framework.kernel.spec.StepSpec"]
    subgraph "校验方向"
        E --> G
        E --> H
        E --> I
    end
```

**图表来源**
- [new_task.py:1-30](file://devtools/new_task.py#L1-L30)
- [verify_task.py:1-40](file://devtools/verify_task.py#L1-L40)
- [verify_task.py:90-140](file://devtools/verify_task.py#L90-L140)

### verify_task.py 与两份 test 文件的分工边界

| 文件 | 职责 | 典型断言 | 不做什么 |
|---|---|---|---|
| `verify_task.py` | 单任务包自检 | `task.yaml`、`flow.yaml`、实现解析、`needs` 闭合、AST 门面。 | 不执行 CAD、不真正连模型。 |
| `tests/test_flow_schema.py` | 声明面规则回归 | `as_tuple`、`normalize_step`、`normalize_collab`、`SEES_ALL`、`variants`。 | 不扫描磁盘任务包。 |
| `tests/test_layering.py` | 分层守门 | `domain` 不依赖机制层、`runtime` 不出现领域名词、不允许非法 import 与调用。 | 不校验任务声明语法。 |

三者最关键的差异在于**数据来源和失败代价**：

- `test_flow_schema.py` 是轻量级字典用例，直接调用 `normalize_step`、`normalize_collab`，适合快速发现键拼写、标量归一和 `sees: all` 这类硬规则退化。
- `test_layering.py` 强调零依赖、先红早报警，它用 AST 扫描真实仓库目录，守护跨层依赖方向。
- `verify_task.py` 是唯一把“任务包文件系统 + framework 装载器”组合起来的东西，它的失败通常意味着“这份任务包没法成为前端可用的任务”。

也就是说：**schema 规则退化的回归靠 `test_flow_schema.py`，任务之间的依赖方向靠 `test_layering.py`，任务包能否被装载靠 `verify_task.py`**。三者互补，而不是重复。

**本节来源**
- [test_flow_schema.py:1-40](file://tests/test_flow_schema.py#L1-L40)
- [test_layering.py:1-60](file://tests/test_layering.py#L1-L60)
- [verify_task.py:1-40](file://devtools/verify_task.py#L1-L40)

## 性能考虑

这两个脚本都不是执行期热路径：

- 脚手架只做一次模板渲染和少量 `mkdir/write_text`；任务数极少，不需要缓存。
- `verify_task.py` 的耗时主要来自：加载 registry、解析全部任务的 `flow.yaml`、导入每一步的实现，以及 AST 扫描任务包树。
- `--all` 会在没有 `discover()` 时一次性扫描全部任务；首次扫描比逐任务扫描更稳定，因为它避免了遗漏已注册但未被显式指定的包。
- AST 检查走 `importlib.util.spec_from_file_location` 动态导入 `lint_names`，而不是在库初始化期导入，这样可以把成本压到真正调用时。
- `_check_facade` 会对每个包分别加载 `check_tree` 的结果；对于大仓库，建议优先用单个任务 id 定位，而不是每次都 `--all`。

优化建议：

1. 编写任务时先改一个小范围 id，跑 `verify_task.py <id>`。
2. 确认 schema 变化时用 `tests/test_flow_schema.py`。
3. 提交前再用 `--all` 做一次全量确认。
4. 若自定义 `env: env.py:build_env`，注意它是每次装载都会被解析的装配环节，错误会从 `manifest_for_dir` 向上弹出为“装配失败”。

[本节提供通用指导，不绑定特定实现细节]

## 故障排查指南

| 错误 | 触发条件 | 定位方式 |
|---|---|---|
| 「X」的 step.py 里 run 不可调用 | `executor == "code"` 且 `resolve_run(base)` 不可调用 | 打开 `flow/<X>/step.py`，检查函数体缩进与导出名称。 |
| 「X」的 step.py 载入失败 | `resolve_run` 前的导入阶段抛异常 | 看 `Exception.__name__` 和异常消息，通常是 import 路径或语法错误。 |
| 「X」既没有 prompt 也没有 system | `executor == "llm"` 且两者均空白 | 补 `prompt.py` 或 `system.py`；二者至少留其一。 |
| 「X」的工具表没解析成 callable/列表 | `tools` 既不是可调用也不是序列 | 检查 `tool/tools.py` 是否正确命名 `make_tools`，或 `contract.py` 是否能被正常导入。 |
| 「X」的 input 没人产出 | `_check_dependencies` 在 `gives` 积累前看到 `needs` | 核对上一轮是否写了 `delivers` 对应 key，或是否需要调整 `needs` 顺序。 |
| 装配失败 | `manifest_for_dir` 抛异常 | 检查 `task.yaml` 的 `env:` 是否存在 `build_env(base)`。 |
| KernelError | `load_flow` 抛 kernel 层错误 | 把错误文案粘贴到 `flow.yaml` 最近修改的键附近。 |
| 静默“一轮等于什么都没发生” | 有 `episodes` 但缺少 refresh | 确认 `refresh.py` 存在、`refresh_every` 不为 episode 级别默认行为。 |
| 产物面板没有文件 | 只声明了 `deliverables` 但没有 `io.deliver` | optional 产物尤其要注意框架只会认代码里的 `deliver`，不会自动登记旧文件。 |

关于“**的输入没人产出**”这条，最容易踩坑的是把 `needs` 当成逻辑前置条件。`needs` 只表示“我需要用哪些上游键”，框架在每个步骤开始前扫描 `have` 集合；这个集合只由前面步骤的 `gives` 累积而来。因此 `flow.yaml` 中每一行的 `delivers` 都必须被真正写入运行态，否则下一跳一定报“输入没人产出”。

`flow.yaml` 顶部示例还特别标注了三类复制任务时常见错误：

- `delivers` 是承诺，不只是注释；
- `needs` 是数据依赖，`sees` 才是模型可见范围；
- 少配 `refresh` 会让 `episodes` 退化成重复提问。

**本节来源**
- [verify_task.py:40-90](file://devtools/verify_task.py#L40-L90)
- [verify_task.py:90-140](file://devtools/verify_task.py#L90-L140)
- [flow.yaml:1-25](file://tasks/demo_hello_gate/flow/flow.yaml#L1-L25)

## 结论

`new_task.py` 和 `verify_task.py` 的组合体现了这套框架对“新手友好 + 契约清晰”的设计取向：

- 脚手架不碰框架，只输出能被框架装载的最小文件集。
- agent 步强制出三件套：契约、静态提示词、每轮重建指令、刷新与停止判据。
- 工具与刷新钩子共用 `_shared/rule.py` 中的单一 `judge` 入口，减少“模型说的”和“程序算的”两真值问题。
- 自检器不做运行期推理，只做装载、解析、依赖与 AST 门面检查。
- `verify_task.py`、`test_flow_schema.py`、`test_layering.py` 各司其职：前者面向单任务包装载，后者两个面向声明规则和分层依赖。

日常工作中，建议把“生成本地 id → `verify_task.py` → 冒烟测试 → 启动服务 → 前端运行 → 观察步骤与产物”作为固定顺序。任何一个步骤变红，都应该在对应层级止损，而不是跳到 UI 或 CAD 环境里去查。

## 附录：从零创建任务的完整流程

```mermaid
flowchart TD
    S0(["开始"]) --> S1["python devtools/new_task.py 你的任务 \"中文名\"<br/>--steps read,measure,report<br/>--agent measure --tool dxf_measure.py"]
    S1 --> S2["检查 tasks/<id>/task.yaml 和 flow/flow.yaml"]
    S2 --> S3["填写 code 步：<br/>run(io, env) 写入 deliverable key"]
    S3 --> S4["填写 agent 步：<br/>contract.py、prompt.py、<br/>instruction.build(data)、rule.py"]
    S4 --> S5["填写 _shared/rule.py<br/>judge(candidate) 返回 clean/候选/余量"]
    S5 --> S6["可选：补充 tool/tools.py 与 skill/manual.md"]
    S6 --> S7["python devtools/verify_task.py <id>"]
    S7 --> OK{"ok 为真？"}
    OK -->|否| Fix["根据 problems 修改对应文件"]
    Fix --> S7
    OK -->|是| S8["python tests/test_<id>.py"]
    S8 --> S9{"冒烟通过？"}
    S9 -->|否| Fix
    S9 -->|是| S10["启动后端并打开前端"]
    S10 --> S11["任务列表中找到新任务"]
    S11 --> S12["点击运行，查看步骤条与产物面板"]
    S12 --> End(["完成"])
```

**图表来源**
- [new_task.py:380-472](file://devtools/new_task.py#L380-L472)
- [verify_task.py:120-176](file://devtools/verify_task.py#L120-L176)
- [test_scaffold.py:30-120](file://tests/test_scaffold.py#L30-L120)

推荐的操作要点：

1. `task_id` 会被清洗为小写字母开头的字母数字下划线字符串；已有同名目录会拒绝，除非加 `--force`。
2. `--agent` 必须属于 `--steps`，否则脚手架立刻退出。
3. 最后一次 code 步会自动追加产出一行和 `deliverables` 块；agent 步不会生成 `step.py`。
4. `--tool` 只生成 `_shared/toolchain/README.md`，实际二进制脚本由任务自己放进该目录。
5. 生成后会立即输出四步后续建议：改 `flow.yaml`、填 `step.py`、注册预览、运行冒烟测试。
6. `verify_task.py` 返回码：至少一个失败包为 1，全部通过为 0；JSON 模式下仍以 exit code 表达整体结果，便于 CI 使用。

**本节来源**
- [new_task.py:380-472](file://devtools/new_task.py#L380-L472)
- [test_scaffold.py:30-121](file://tests/test_scaffold.py#L30-L121)
- [verify_task.py:120-176](file://devtools/verify_task.py#L120-L176)