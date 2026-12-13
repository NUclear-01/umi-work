# 示例任务 demo_hello_gate（三步：code → agent → code）

<cite>
**本文档引用的文件**
- [task.yaml](file://tasks/demo_hello_gate/task.yaml)
- [flow/flow.yaml](file://tasks/demo_hello_gate/flow/flow.yaml)
- [flow/1_read/step.py](file://tasks/demo_hello_gate/flow/1_read/step.py)
- [flow/2_agent/instruction.py](file://tasks/demo_hello_gate/flow/2_agent/instruction.py)
- [flow/2_agent/prompt.py](file://tasks/demo_hello_gate/flow/2_agent/prompt.py)
- [flow/2_agent/contract.py](file://tasks/demo_hello_gate/flow/2_agent/contract.py)
- [flow/2_agent/tool/tools.py](file://tasks/demo_hello_gate/flow/2_agent/tool/tools.py)
- [flow/2_agent/refresh.py](file://tasks/demo_hello_gate/flow/2_agent/refresh.py)
- [flow/3_check/step.py](file://tasks/demo_hello_gate/flow/3_check/step.py)
- [flow/_shared/lifecycle.py](file://tasks/demo_hello_gate/flow/_shared/lifecycle.py)
- [flow/_shared/rule.py](file://tasks/demo_hello_gate/flow/_shared/rule.py)
- [devtools/new_task.py](file://devtools/new_task.py)
</cite>

## 目录
1. [简介](#简介)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能与迭代开销](#性能与迭代开销)
8. [排错指南](#排错指南)
9. [结论](#结论)
10. [附录](#附录)

## 简介

`demo_hello_gate` 是整套 LLM Agent 流程框架的「最小可用样板」：**读入目标分数 → 让大模型迭代找数 → 代码判定并出报告**。它的价值不在于功能复杂，而在于把「新手照着抄一份就能跑通」所需的全部约定一次性暴露出来——契约、指令、工具、刷新/停止三件套、可选产物、重试、teardown。

整个任务由 `task.yaml` 注册（`framework/registry.py::discover()` 扫描到目录下存在 `task.yaml` 即注册进前端列表），再由框架按 `flow: flow` 装配 `Workflow`。任务本身**没有 Python 入口**，也不需要调用任何 CAD 或外部系统——这正是「复制一份改 id 与 steps 就是新任务」的承诺。

端到端运行方式为 `python devtools/new_task.py demo_hello_gate ...`（脚手架生成任务后复测），或直接进入交互态在界面上点选该任务。

**本节来源**
- [task.yaml:1-22](file://tasks/demo_hello_gate/task.yaml#L1-L22)
- [flow/flow.yaml:1-10](file://tasks/demo_hello_gate/flow/flow.yaml#L1-L10)

## 项目结构

`demo_hello_gate` 只用了 `task.yaml` + `flow/` 两个入口，刻意不引入 env、表单、CAD 桥等外部依赖，以降低对照成本：

```mermaid
graph TB
    A["task.yaml<br/>id/name/flow/workdir/tags"] --> B["flow/flow.yaml<br/>steps / teardown / model"]
    B --> C["1_read/step.py<br/>输出 target"]
    B --> D["2_agent/<br/>contract.py / prompt.py<br/>instruction.py / refresh.py<br/>tool/tools.py"]
    D --> E["_shared/rule.py<br/>score / measure"]
    B --> F["3_check/step.py<br/>deliver report/draft"]
    B --> G["_shared/lifecycle.py<br/>close_session(teardown)"]
    H["devtools/new_task.py<br/>脚手架"] --> A
```

**图表来源**
- [task.yaml:1-22](file://tasks/demo_hello_gate/task.yaml#L1-L22)
- [flow/flow.yaml:1-71](file://tasks/demo_hello_gate/flow/flow.yaml#L1-L71)
- [flow/_shared/rule.py:1-52](file://tasks/demo_hello_gate/flow/_shared/rule.py#L1-L52)
- [flow/_shared/lifecycle.py:1-32](file://tasks/demo_hello_gate/flow/_shared/lifecycle.py#L1-L32)

`flow.yaml` 中的 `steps` 声明了三步，每一步都有明确职责，且 `needs`/`sees`/`delivers` 三个键各司其职：

| 步骤 | folder | type | needs | sees | delivers | 关键辅助 |
| --- | --- | --- | --- | --- | --- | --- |
| 读入目标 | 1_read | code | 无 | 无 | `target` | 常量值作为输入 |
| 模型找数 | 2_agent | agent | `target` | `target, verdict, checks` | `decision, verdict` | contract/instruction/refresh/prompt/tool |
| 校验并出报告 | 3_check | code | `target, decision` | 无 | `report` | deliverables / retry / optional |

其中 `2_agent` 的 `model.progress: [try_x]` 把工具名暴露给框架——这是「区分在读资料 vs 在交卷」的唯一依据，也是 `nudge_after` 能生效的原因。

**本节来源**
- [flow/flow.yaml:20-71](file://tasks/demo_hello_gate/flow/flow.yaml#L20-L71)
- [flow/1_read/step.py:1-21](file://tasks/demo_hello_gate/flow/1_read/step.py#L1-L21)
- [flow/3_check/step.py:1-54](file://tasks/demo_hello_gate/flow/3_check/step.py#L1-L54)

## 核心组件

### 1_read —— 第一步：读入目标（code 步）

`1_read/step.py` 是最轻的代码步：导出一对 `run(io, env)` 签名函数，向运行态写入一个 `target` 键。它不写产物清单，因为 `flow.yaml` 中这步 `delivers: [target]` 已经声明了数据契约——下游只能按 `needs` 点名读取。

要点：

- `io.progress(text, kind)` 用来在时间线上播报进度（这里是 `step` 级别）；
- `env` 来自 `task.yaml` 的 `env:` 键，本例没写，所以框架传底座的 `EnvBase`；
- **返回值会并入运行态**，这就是步骤之间唯一的数据契约（对应 `docs/15-task-abi.md`）。

`TARGET = 45` 即真实任务里「表单填进来的判据口径」。

**本节来源**
- [flow/1_read/step.py:1-21](file://tasks/demo_hello_gate/flow/1_read/step.py#L1-L21)

### 2_agent —— 第二步：让 LLM 做判断（agent 步）

这一步是整个示例的骨架所在，由五份文件协同完成：

#### contract.py —— 输出契约（Record 字段类型与 default）

`2_agent/contract.py` 定义 `RECORD = Record(Integer("x", "取哪个数", default=0, minimum=0, maximum=20))`。关键点：

- 每个 `Record` 字段都是一个「模型必须交出来的参数」；
- `default=0` 表示未提供时回退为 0；
- `minimum=0, maximum=20` 超出范围时框架**不会静默收下**，而是返回违规原文让模型重交；
- 契约字段 ≠ 工具参数：工具负责试算，契约负责交卷。

契约放在**这一步自己的文件夹**下，与 `prompt.py`、`instruction.py`、`tool/` 一起走“按文件夹自动发现”的约定。

**本节来源**
- [flow/2_agent/contract.py:1-22](file://tasks/demo_hello_gate/flow/2_agent/contract.py#L1-L22)

#### instruction.py —— 每轮重建指令（利用上一轮 verdict）

`2_agent/instruction.py` 的 `build(data)` 在每次调用模型前被重新执行，因此可以带着“这一轮最新的事实”拼指令：

- 从 `data.get("target")` 拿目标分；
- 从 `data.get("verdict") or {}` 拿到上轮实测结果；
- 若已有 `verdict`，拼出 `x=… 得分 …｜说明`；否则告诉模型“还没有任何实测得分：先 try_x 交一版”；
- 同时带上 `checks` 刷新计数，让模型知道之前刷了多少次事实。

**这是最容易丢的一行**：如果漏了 `refresh`，模型第二轮只能凭第一轮自己写的草稿回忆“我刚才交的是几”，于是反复原地打转。

`PEAK_VALUE` 不是本地常量，而是通过 `load_sibling(__file__, "../_shared/rule.py").PEAK_VALUE` 单源引用——避免提示词与规则两处的数字漂成两份真值。

**本节来源**
- [flow/2_agent/instruction.py:1-33](file://tasks/demo_hello_gate/flow/2_agent/instruction.py#L1-L33)

#### prompt.py —— 静态任务书

`2_agent/prompt.py` 提供拼在 `system prompt` 最前面的 `PROMPT`。两条口径：

1. 只写不变的东西（目标、分工、禁忌）；
2. 必须说清“结论归程序”。若不强调，模型会自己心算一个数当作结论交上来——而本项目里确实发生过这类翻车。

具体禁令包括：得分只能从 `try_x` 返回里读、想改方向就试一版再决定、`read_rules` 不算交卷、达标就停下不必追求满分、最后按契约字段交出 `x`。

**本节来源**
- [flow/2_agent/prompt.py:1-22](file://tasks/demo_hello_gate/flow/2_agent/prompt.py#L1-L22)

#### tool/tools.py —— 工具工厂（ToolSpec 列表与 error 形状约定）

`tool/tools.py` 导出 `make_tools(data, env, io) -> list`，返回 `framework.api.ToolSpec` 列表。约定四条：

- 参数表用普通 dict 写（框架转 JSON Schema）；
- 实现接收 `(args, state)`，**别往 state 里塞私货**，要交的东西走契约字段；
- 返回 dict 或 JSON 字符串都行；**失败形状必须是 `{"error": "…"}`**，模型看得懂并会调整；
- 工厂每个 agent 步调一次，`io` 只在这里可用（问人/登记产物/查中止），**不要把它存到 `env` 上**——`env` 是跨步单例，会串。

这里刻意提供两个工具以演示 `model.progress` 的意义：

| 工具名 | 语义 | 是否计入 progress |
| --- | --- | --- |
| `read_rules` | 读候选域、满分、目标（只读，不产生新事实） | 否 |
| `try_x` | 交一个候选 x，拿程序算出的得分与达标判断 | 是 |

`flow.yaml` 的 `progress: [try_x]` 只点名 `try_x`，这样框架才能区分“在读资料”和“在交卷”——缺少这条声明，`nudge_after` 就没有依据，用户界面会出现长时间静止。

`try_x` 的错误分支也覆盖了 `None`、非整数、越界三类情况，全部返回 `{"error": "..."}` 形式的 JSON 字符串。

**本节来源**
- [flow/2_agent/tool/tools.py:1-70](file://tasks/demo_hello_gate/flow/2_agent/tool/tools.py#L1-L70)

#### refresh.py —— 迭代范式：refresh / note / stop_when

`2_agent/refresh.py` 实现了**声明式迭代**的三个钩子，分别被 `flow.yaml` 的 `refresh:` 与 `stop_when:` 绑定：

```mermaid
flowchart TD
    Start(["Episode 开始"]) --> Refresh["refresh(io, env)<br/>算出 verdict / 累加 checks"]
    Refresh --> CallLLM["调用 LLM"]
    CallLLM --> Tools{"是否调用工具?"}
    Tools -->|"read_rules"| LoopTools["note 不插消息"]
    Tools -->|"try_x"| Note["note(before, after)<br/>插入事实卡"]
    Note --> CallLLM
    Tools -->|"无工具调用"| StopCheck{"stop(io, env)<br/>verdict.clean ?"}
    LoopTools --> StopCheck
    StopCheck -->|"True"| End(["结束 episode"])
    StopCheck -->|"False"| NextEP["打开下一个 episode"]
    NextEP --> Refresh
```

- `refresh(io, env) -> dict`：从运行态读出 `target` 与 `decision`，用 `measure(x, target)` 算出 `verdict`，并把 `checks` 自增 1 写回运行态。这样模型下一轮能看到刚算出来的结果，而不必靠草稿记忆。
- `note(io, env, before, after) -> str`：当 `refresh_every: round` 时，每次工具往返之后往对话里插一条“变了什么”。措辞可读性由任务自己决定。
- `stop(io, env) -> bool`：只要运行态 `verdict.clean` 为真就收手，不等模型自己说“可以了”。框架在两处问它——一次模型调用收束之后，一次每个 episode 开始之前。

**这是整套范式最容易被抄漏的地方**：只写 `model.episodes: 3` 而没有 `refresh`，就等于“拿同一份上下文重问三遍”，模型每一轮看到的都是第一轮的旧话。

**本节来源**
- [flow/2_agent/refresh.py:1-64](file://tasks/demo_hello_gate/flow/2_agent/refresh.py#L1-L64)
- [flow/flow.yaml:29-61](file://tasks/demo_hello_gate/flow/flow.yaml#L29-L61)

### 3_check —— 第三步：判定是否放行（code 步）

`3_check/step.py` 负责“最终裁决”并产出报告：

- 通过 `io.raw()` 取出运行态里的 `target` 与 `decision.x`；
- 复用 `_shared/rule.py` 的 `measure` 得到 `clean` 与 `说明`；
- 写 `report.txt` 并 `io.deliver("report.txt")`——label 取自 `flow.yaml` 的 `deliverables`，不在代码里重复声明；
- 若未达标则额外写 `draft.txt` 并 `io.deliver("draft.txt")`；
- 返回 `{report: {clean, 得分, x, text}}` 给下游使用。

产物两种声明两种收口（框架在步骤成功后核对）：

- **非 optional**：必然产出，文件没落进 `outputs/` 就算这一步失败，框架当场报错；
- **optional**：可能产出，框架不自动登记，只认代码里的 `io.deliver`。因此“未达标才有草稿”这种条件产物必须自己点名。

`retry: 1` 只对“抛异常”的那类失败生效；想用兜底值继续走用 `default:`，想失败也不拦后续用 `optional:`。三者都在 yaml 里声明，不藏在任务代码中。

**本节来源**
- [flow/3_check/step.py:1-54](file://tasks/demo_hello_gate/flow/3_check/step.py#L1-L54)
- [flow/flow.yaml:62-71](file://tasks/demo_hello_gate/flow/flow.yaml#L62-L71)

### lifecycle.py —— teardown 与“恢复/可选/重试”语义

`_shared/lifecycle.py` 演示了流程级收尾（`flow.yaml` 顶层 `teardown:` 指这里）。框架在 `Workflow.run` 的 `finally` 里调用一次，**失败与中止也算跑完**。它收到任务挂在 `env` 上的活对象（worker 子进程、命令行面板）。

本例没有常驻资源，那为什么还要写？

1. 让“这一步会收尾”在**声明面**上看得见——新用户抄 `flow.yaml` 时抄得到这一行，等真要挂子进程时不会漏掉；
2. 顺带演示 `env` 的两副面孔：`task.yaml` 没写 `env:` 时框架原样传底座 `EnvBase`（所以这里能拿到 `notify`）；写了 `env:` 时传的是任务自己 `build_env(base)` 建的对象。

`notify(text, kind)` 是 `EnvBase` 给任务的一行播报能力（背后是宿主的 progress）。收尾里**不许抛**：那时真正的原因还在往外冒，别让一句播报把它盖掉。真实任务的对应物在这里做的是关闭子进程与命令行面板，否则会删不掉会话工作目录。

**本节来源**
- [flow/_shared/lifecycle.py:1-32](file://tasks/demo_hello_gate/flow/_shared/lifecycle.py#L1-L32)

### rule.py —— _shared 口径统一被 load_sibling 引用

`_shared/rule.py` 保存这个示例唯一的“判据真身”：

- `_PEAK = 7`（峰的位置，不导出、不进提示词）；
- `PEAK_VALUE = 50`（满分，公开给模型看）；
- `X_MIN, X_MAX = 0, 20`（候选域，契约与工具都按这一条校验）；
- `score(x)` 返回抛物线得分；
- `measure(x, target)` 返回 `{x, 得分, 目标, clean, 还差, 说明}`。

之所以单独一个文件且住在 `flow/_shared/`：`2_agent/` 这种目录名以数字开头，不是合法 Python 包名，步骤文件夹之间不能互相 import。刷新钩子、工具、下游校验步要用**同一条算式**，就必须让它能被各方按路径载起——抄两份早晚漂成两种口径。

引用方式统一为：

```text
from framework.api import load_sibling
_rule = load_sibling(__file__, "../_shared/rule.py")
```

真实任务的对应物通常落在 `tasks/<id>/domain/`（合法包名，可直接 import）。

**本节来源**
- [flow/_shared/rule.py:1-52](file://tasks/demo_hello_gate/flow/_shared/rule.py#L1-L52)

## 架构总览

下图展示三步之间的数据流、以及 agent 内部工具调用与刷新钩子的时序：

```mermaid
sequenceDiagram
    participant User as "用户"
    participant Framework as "框架 Workflow"
    participant S1 as "1_read/step.py"
    participant S2 as "2_agent/refresh.py"
    participant Tool as "tool/tools.py"
    participant Rule as "_shared/rule.py"
    participant S3 as "3_check/step.py"

    User->>Framework: 启动 demo_hello_gate
    Framework->>S1: run(io, env)
    S1-->>Framework: {"target": 45}
    Framework->>S2: refresh(io, env)
    S2->>Rule: measure(x, target)
    Rule-->>S2: verdict
    S2->>S2: checks += 1
    S2-->>Framework: {verdict, checks}
    loop episodes: max_rounds
        Framework->>Tool: make_tools(...)
        Tool->>Tool: read_rules()
        Tool->>Tool: try_x(args, state)
        Tool->>Rule: score(x)
        Rule-->>Tool: 得分
        Tool-->>Framework: 含 verdict 的结果
        Framework->>S2: note(before, after)
        Framework->>S2: stop(io, env)
        S2-->>Framework: clean?
    end
    Framework->>S3: run(io, env)
    S3->>Rule: measure(x, target)
    S3-->>Framework: {report: {...}}
    Framework->>S3: deliver(report / draft)
    Framework->>Framework: teardown close_session
```

**图表来源**
- [flow/1_read/step.py:1-21](file://tasks/demo_hello_gate/flow/1_read/step.py#L1-L21)
- [flow/2_agent/refresh.py:1-64](file://tasks/demo_hello_gate/flow/2_agent/refresh.py#L1-L64)
- [flow/2_agent/tool/tools.py:1-70](file://tasks/demo_hello_gate/flow/2_agent/tool/tools.py#L1-L70)
- [flow/3_check/step.py:1-54](file://tasks/demo_hello_gate/flow/3_check/step.py#L1-L54)
- [flow/_shared/rule.py:1-52](file://tasks/demo_hello_gate/flow/_shared/rule.py#L1-L52)

**本节来源**
- [flow/flow.yaml:20-71](file://tasks/demo_hello_gate/flow/flow.yaml#L20-L71)

## 详细组件分析

### 三步流程如何对齐

`flow.yaml` 的 `needs` / `sees` / `delivers` 与 `step.py` 返回值必须精确对齐，否则会在加载期或运行期报错：

| 键 | 含义 | 在本例的表现 |
| --- | --- | --- |
| `needs` | 数据依赖（缺了这一步不允许开跑） | `2_agent` 需要 `target`；`3_check` 需要 `target, decision` |
| `sees` | 模型可见范围 | `2_agent` 给模型看 `target, verdict, checks` |
| `delivers` | 承诺写入运行态的键 | `1_read` 交付 `target`；`2_agent` 交付 `decision, verdict` |

注意 `2_agent` 的 `delivers: [decision, verdict]` 中 `verdict` 是由 `refresh` 写出的——既然声明了就同样必须真的写出来。

**本节来源**
- [flow/flow.yaml:20-61](file://tasks/demo_hello_gate/flow/flow.yaml#L20-L61)

### 模型视角：system prompt + instruction + tools

```mermaid
classDiagram
    class Contract {
        +Integer x
        +default = 0
        +minimum = 0
        +maximum = 20
    }
    class Prompt {
        +PROMPT
        +"结论归程序"
    }
    class Instruction {
        +build(data)
        +uses target / verdict / checks
    }
    class Tools {
        +make_tools(data, env, io)
        +read_rules()
        +try_x(x)
    }
    class Refresh {
        +refresh(io, env)
        +note(io, env, before, after)
        +stop(io, env)
    }
    Contract <-- Instruction : "字段约束"
    Prompt <.. Instruction : "拼接在 system 前面"
    Tools ..> Rule : "score / measure"
    Refresh ..> Rule : "measure"
```

**图表来源**
- [flow/2_agent/contract.py:1-22](file://tasks/demo_hello_gate/flow/2_agent/contract.py#L1-L22)
- [flow/2_agent/prompt.py:1-22](file://tasks/demo_hello_gate/flow/2_agent/prompt.py#L1-L22)
- [flow/2_agent/instruction.py:1-33](file://tasks/demo_hello_gate/flow/2_agent/instruction.py#L1-L33)
- [flow/2_agent/tool/tools.py:1-70](file://tasks/demo_hello_gate/flow/2_agent/tool/tools.py#L1-L70)
- [flow/2_agent/refresh.py:1-64](file://tasks/demo_hello_gate/flow/2_agent/refresh.py#L1-L64)

### 新增一个 agent 步的最容易踩的三个坑

根据脚手架模板（`devtools/new_task.py`）与本例的实际写法，以下三条坑最容易在新手任务里出现：

**坑一：缺少 prompt/system 与 instruction**

脚手架模板里有 `AGENT_PROMPT`、`AGENT_INSTRUCTION`、`AGENT_CONTRACT`、`AGENT_TOOLS`、`AGENT_REFRESH` 五个部分，但 `prompt.py` 与 `instruction.py` 都不是框架自动发现的**必需项**——真正强制的是 `contract`（`flow.yaml` 里声明 `contract: 2_agent/contract.py:RECORD`）和 `refresh`（当使用了 `episodes`）。

后果：缺失 prompt 会导致模型缺乏“结论归程序”的约束；缺失 instruction 则意味着 `build(data)` 不存在或没有用上 `verdict`，从而第二回合仍凭草稿记忆。前者会让模型自作聪明地编一个数，后者会让 `episodes` 完全退化。

**坑二：output 非 Record 导致的契约错位**

`RECORD` 的字段就是模型**必须**交出的参数，框架负责解析、校验、纠偏与合并。如果把 `default`/`minimum`/`maximum` 写得与实际输出不一致（例如默认值超出边界，或契约里的字段名与 `decision` 下实际写入的 key 不一致），就会触发框架的违规原文返回，模型被迫重交。典型问题：`contract.py` 里 `default=0` 但业务期望非 0；或者契约字段名与 `instruction.py` 拼进指令的名字不一致，导致模型“照抄却对不上字段”。

**坑三：忘记声明 `model.progress` 里的工具名，导致 `nudge_after` 没有依据**

`flow.yaml` 的 `progress: [try_x]` 是唯一让框架知道“哪个工具代表交了新事实”的依据。如果没有这一行，框架分不清“在读资料”和“在交卷”，`nudge_after: 1` 那条提醒也就没有触发依据，界面上会出现长时间静止——用户在界面看不到任何推进，误以为任务卡死。脚手架模板注释里也明确写死了这条警告。

**本节来源**
- [devtools/new_task.py:1-472](file://devtools/new_task.py#L1-L472)
- [flow/2_agent/contract.py:1-22](file://tasks/demo_hello_gate/flow/2_agent/contract.py#L1-L22)
- [flow/2_agent/instruction.py:1-33](file://tasks/demo_hello_gate/flow/2_agent/instruction.py#L1-L33)
- [flow/2_agent/tool/tools.py:1-70](file://tasks/demo_hello_gate/flow/2_agent/tool/tools.py#L1-L70)
- [flow/flow.yaml:29-61](file://tasks/demo_hello_gate/flow/flow.yaml#L29-L61)

## 依赖关系分析

`_shared/rule.py` 是被多个位置按路径引入的唯一权威源，其他模块都依赖它而非各自维护一套计算逻辑：

```mermaid
graph LR
    Rule["rule.py<br/>score / measure"] --> Instr["instruction.py<br/>PEAK_VALUE"]
    Rule --> Tools["tool/tools.py<br/>measure"]
    Rule --> Refresh["refresh.py<br/>measure"]
    Rule --> Check["3_check/step.py<br/>measure"]
```

**图表来源**
- [flow/_shared/rule.py:1-52](file://tasks/demo_hello_gate/flow/_shared/rule.py#L1-L52)
- [flow/2_agent/instruction.py:1-33](file://tasks/demo_hello_gate/flow/2_agent/instruction.py#L1-L33)
- [flow/2_agent/tool/tools.py:1-70](file://tasks/demo_hello_gate/flow/2_agent/tool/tools.py#L1-L70)
- [flow/2_agent/refresh.py:1-64](file://tasks/demo_hello_gate/flow/2_agent/refresh.py#L1-L64)
- [flow/3_check/step.py:1-54](file://tasks/demo_hello_gate/flow/3_check/step.py#L1-L54)

依赖方向单向朝下：所有消费方都用 `load_sibling` 相对本文件路径查找 `_shared/rule.py`，因此即使 `2_agent/` 这样的目录无法作为模块被 `import`，也能稳定拿到算式。

**本节来源**
- [flow/_shared/rule.py:1-52](file://tasks/demo_hello_gate/flow/_shared/rule.py#L1-L52)
- [flow/2_agent/tool/tools.py:38-42](file://tasks/demo_hello_gate/flow/2_agent/tool/tools.py#L38-L42)

## 性能与迭代开销

本例的设计直接体现了三条降低 token 与轮次开销的原则：

1. **梯度是真的，不必求最优**。目标 `target`（默认 45）之上存在 5 个可行解（`-(x - 7)^2 + 50 ≥ 45` 在 `0 ≤ x ≤ 20` 范围内成立），因此 `stop_when` 在达标那一轮直接结束，不让模型继续烧 token 去够顶点；
2. **峰不泄露**：`_PEAK` 既不导出、也不出现在提示词、也不出现在事实卡里，只有程序知道，模型必须每轮真交一版拿结论，于是 `model.progress` 的“只读资料不算进展”判定有了对象；
3. **`max_attempts: 1` 配合 `max_rounds: 5`**：限制每个 episode 内模型的尝试次数，结合 `stop_when` 在达标时立即收手，避免无界搜索。

此外，`timeout: 120.0` 控制单次请求超时，`stream: true` 让前端尽早看到流式内容。

**本节来源**
- [flow/_shared/rule.py:20-52](file://tasks/demo_hello_gate/flow/_shared/rule.py#L20-L52)
- [flow/flow.yaml:29-61](file://tasks/demo_hello_gate/flow/flow.yaml#L29-L61)

## 排错指南

| 现象 | 可能原因 | 检查位置 |
| --- | --- | --- |
| 任务不出现在前端列表 | 目录名以 `_` 或 `.` 开头会被跳过 | `task.yaml` 所在目录名；注册见 `framework/registry.py::discover()` |
| 第二回合模型仍在重复第一版 | 缺少 `refresh` 或 `build(data)` 未读 `verdict` | `flow.yaml` 的 `refresh:` 与 `instruction.py` 的 `v = data.get("verdict") or {}` |
| 界面长时间静止、无“已提交”提示 | `model.progress` 未列出工具名 | `flow.yaml` 的 `progress: [try_x]` |
| 工具返回 `{error}` 不停返回 | `try_x` 的参数名不对或非整数 | `tool/tools.py` 的 `_try_x` 分支 |
| 契约校验失败返回违规原文 | `default/minimum/maximum` 与产出行为不一致 | `flow/2_agent/contract.py` |
| 步骤成功但 `deliver` 报错 | `delivers` 未写全、或 `deliverables` 与 `io.deliver` 不一致 | `flow.yaml` 与 `flow/3_check/step.py` |
| 任务结束后仍有目录不可删 | 子进程未关闭，`teardown` 抛异常被吞 | `flow/_shared/lifecycle.py:close_session` |
| `refresh` 改写运行态被框架丢弃 | 只在 `refresh` 里改，其他钩子里改 | `refresh(io, env) -> dict` 的返回值 |

**本节来源**
- [flow/flow/flow.yaml:29-71](file://tasks/demo_hello_gate/flow/flow.yaml#L29-L71)
- [flow/3_check/step.py:1-54](file://tasks/demo_hello_gate/flow/3_check/step.py#L1-L54)
- [flow/_shared/lifecycle.py:1-32](file://tasks/demo_hello_gate/flow/_shared/lifecycle.py#L1-L32)

## 结论

`demo_hello_gate` 用最小的文件集合完整演示了一套 LLM Agent 任务该有的全部契约：`code` 步的数据交接、`agent` 步的契约/指令/工具/刷新三件套、`code` 步的产物声明与容错，再加一个流程级的 teardown。它的可迁移价值在于——脚手架 `devtools/new_task.py` 正是按这套约定生成的模板，只要复制一份、改 `id` 与 `steps` 即可上线新任务。对于想要理解该框架的人而言，这份示例把“声明式迭代”的核心机制（`episodes` + `refresh` + `stop_when` + `progress` + `nudge_after`）以最直观的方式铺了出来，是所有上游文档的最佳反查入口。

## 附录

### 端到端运行命令（脚手架 + 验证）

按本例的约定，新建任务的脚手架用法如下（`devtools/new_task.py` 顶部 docstring 给出的标准形式）：

```
python devtools/new_task.py my_task "我的任务" \
    --steps read,measure,report --agent measure --tool dxf_measure.py
```

它会在 `tasks/<id>/` 下生成：`task.yaml`、`flow/flow.yaml`、`flow/1_read/step.py`、`flow/2_measure/`（含 `contract / prompt / instruction / skill / tool`）、`flow/3_report/step.py`、`tests/test_<id>.py`。

对本示例的验证方式则是先按上述命令生成一份等价结构，再回到 `flow.yaml` 对照本任务确认 `needs`/`sees`/`delivers`/`model` 各块是否正确——脚手架的输出可以作为“新任务应有的形态”的参考基准。

### 前端看到的步骤条形态

`flow.yaml` 中每一步的 `name` 即为前端显示名称（`读入目标` / `模型找数` / `校验并出报告`），`type` 决定渲染形态（`code` 直出产物，`agent` 展开为可迭代的子步骤条）。`description` 会作为整体描述出现在任务卡片上。`tags`（`example, template`）用于筛选。

### 三个关键字段的速查表

| 概念 | 本例取值 | 位置 |
| --- | --- | --- |
| `target` | 45 | `flow/1_read/step.py` |
| `decision.x` | 0–20 整数 | `flow/2_agent/contract.py` |
| `verdict` | `{x, 得分, 目标, clean, 还差, 说明}` | `flow/_shared/rule.py` |
| `refresh` | `2_agent/refresh.py:refresh` | `flow/flow.yaml` |
| `stop_when` | `2_agent/refresh.py:stop` | `flow/flow.yaml` |
| `progress` | `[try_x]` | `flow/flow.yaml` |
| `nudge_after` | `1` | `flow/flow.yaml` |
| `deliverables` | `report.txt` / `draft.txt(optional)` | `flow/flow.yaml` |
| `retry` | `1` | `flow/flow.yaml` |
| `teardown` | `_shared/lifecycle.py:close_session` | `flow/flow.yaml` |

**本节来源**
- [flow/flow.yaml:1-71](file://tasks/demo_hello_gate/flow/flow.yaml#L1-L71)
- [flow/1_read/step.py:1-21](file://tasks/demo_hello_gate/flow/1_read/step.py#L1-L21)
- [flow/_shared/rule.py:1-52](file://tasks/demo_hello_gate/flow/_shared/rule.py#L1-L52)