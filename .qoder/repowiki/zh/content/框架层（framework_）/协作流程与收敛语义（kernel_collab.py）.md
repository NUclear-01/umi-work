# 协作流程与收敛语义（kernel/collab.py）

<cite>
**本文档引用的文件**   
- [framework/kernel/collab.py](file://framework/kernel/collab.py)
- [framework/kernel/spec.py](file://framework/kernel/spec.py)
- [framework/kernel/flow_yaml.py](file://framework/kernel/flow_yaml.py)
- [framework/kernel/flow_schema.py](file://framework/kernel/flow_schema.py)
- [framework/kernel/engine.py](file://framework/kernel/engine.py)
- [framework/api.py](file://framework/api.py)
- [tasks/demo_panel_review/flow/2_panel/gate.py](file://tasks/demo_panel_review/flow/2_panel/gate.py)
- [tasks/demo_panel_review/flow/flow.yaml](file://tasks/demo_panel_review/flow/flow.yaml)
</cite>

## 目录
1. [引言](#引言)
2. [项目结构定位](#项目结构定位)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能考量](#性能考量)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)

## 引言

`type: collab` 是工作流中的"多模型协作步骤"。它把多个角色（比如"主笔 actor + 评审 critic"）放进一个固定形状的单轮循环：每轮每个角色依次发言一次，后发言的角色能看到本轮前面所有人的发言（互馈）。产出者（默认 `roles[0]`，可被 `deliverable_role` 覆盖）的提交进入 `payload`，并被可选的确定性闸门打分；其余角色的结果只进 `transcript` 供下一轮参考。框架负责排名、计数"连续无改进"、调用 `stop(state)` 判定、以及用 `max_no_improvement` 做硬性收敛。

本文件的价值在于：**只定义数据结构（`CollabSpec` / `Role` / `ScoreCard`）**，真正的执行逻辑在 `framework/kernel/collab.py`。这一分层让前端、任务作者和执行器都能消费同一份协议，而不必互相引用实现细节。

## 项目结构定位

collab 模式横跨四层：

| 层次 | 文件 | 职责 |
| --- | --- | --- |
| 协议层 | `spec.py` | 数据结构：`CollabSpec`、`Role`、`ScoreCard` |
| 声明解析层 | `flow_schema.py` / `flow_yaml.py` | YAML → `CollabSpec` 归一化、键校验、`refs.resolve_attr` 懒解析 |
| 执行层 | `collab.py` | 多角色单轮循环、提交工具注入、排名与收敛 |
| 驱动层 | `engine.py` | `run_workflow` 按步骤类型分派，把 collab 返回值写进 `step.writes` |

```mermaid
graph TB
    subgraph "声明层"
        YML["flow.yaml<br/>type: collab"]
        FLOWYAML["flow_yaml.py<br/>load_flow / _build_step"]
        FLOWSCH["flow_schema.py<br/>normalize_collab"]
        SPEC["spec.py<br/>CollabSpec / Role / ScoreCard"]
    end

    subgraph "执行层"
        COLLAB["collab.py<br/>run_collab_step"]
        TOOL["_submit_tool 生成 xxx_submit 工具"]
        RANK["_rank 排名"]
    end

    subgraph "驱动层"
        ENGINE["engine.py<br/>run_workflow"]
    end

    subgraph "示例"
        GATE["gate.py<br/>score / stop"]
    end

    YML --> FLOWYAML
    FLOWYAML --> FLOWSCH
    FLOWSCH --> SPEC
    FLOWSCH --> COLLAB
    SPEC --> COLLAB
    COLLAB --> TOOL
    COLLAB --> RANK
    ENGINE --> COLLAB
    COLLAB --> GATE
```

**图表来源** 
- [flow_yaml.py:120-165](file://framework/kernel/flow_yaml.py#L120-L165)
- [flow_schema.py:150-225](file://framework/kernel/flow_schema.py#L150-L225)
- [spec.py:193-310](file://framework/kernel/spec.py#L193-L310)
- [collab.py:201-281](file://framework/kernel/collab.py#L201-L281)
- [engine.py:1-40](file://framework/kernel/engine.py#L1-L40)

**章节来源**
- [flow_yaml.py:1-115](file://framework/kernel/flow_yaml.py#L1-L115)
- [flow_schema.py:41-49](file://framework/kernel/flow_schema.py#L41-L49)

## 核心组件

### CollabSpec：协作规格

`CollabSpec` 是 collab 步的唯一输入契约，由 `flow_schema.normalize_collab` 从 YAML 归一化而来。关键字段如下：

| 字段 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `roles` | Sequence[Role] | 必填 | 角色列表，`name` 唯一 |
| `rounds` | int | 3 | 最多多少轮；`rounds: 1` 即退化为"每人只说一次"的流水线 |
| `max_no_improvement` | int | 2 | 连续多少轮无改进就停（下限 `max(1, ...)`） |
| `goal` | str | `""` | 传给模型的协作目标 |
| `gate` | callable(payload) → ScoreCard | `None` | 确定性闸门；为空表示纯 LLM 协作 |
| `stop` | callable(state) → str\|None | `None` | 自定义停机判据，返回非空字符串即停机理由 |
| `instruction` | callable(...) → str | `None` | 每轮指令工厂，未给则用 `_default_instruction` |
| `writes` | str | `""` | 结果写入数据的键名（引擎侧生效） |
| `deliverable_role` | str | `""` | 产出者角色名，缺省为 `roles[0]` |

`producer()` 方法按 `deliverable_role` 反查并返回产出角色，否则退回首角色。

**章节来源**
- [spec.py:193-260](file://framework/kernel/spec.py#L193-L260)
- [flow_schema.py:150-225](file://framework/kernel/flow_schema.py#L150-L225)

### Role：单个角色

`Role` 描述一个参模角色，其关键语义是 `submit`：

- 若 `submit` 非空，框架自动注入名为 `{name}_submit`（或自定义 `submit_name`）的工具，参数即为 `submit` 的字段——**模型必须真的调用该工具才算交出结果**，prompt 文字承诺不可靠。
- 若 `submit` 为空，该角色只回正文，适合"只提意见、不交结构化结果"的评审型角色。
- `system` 可以是字符串或 `callable(data) -> str`，`skills`、`tools` 以列表或可调用的方式提供。

```mermaid
classDiagram
    class Role {
        +string name
        +str system
        +tuple skills
        +tools tools
        +dict submit
        +string scope
        +float temperature
        +int max_tokens
        +int max_rounds
        +string submit_name
        +tool_name() string
        +render_system(data) string
    }

    class CollabSpec {
        +Sequence~Role~ roles
        +int rounds
        +int max_no_improvement
        +gate gate
        +stop stop
        +string goal
        +instruction instruction
        +string writes
        +string deliverable_role
        +producer() Role
    }

    class ScoreCard {
        +bool hard_ok
        +float quality
        +list violations
        +list hard_violations
        +dict metrics
        +render() string
    }

    CollabSpec "1" --> "*" Role : "包含"
    CollabSpec ..> ScoreCard : "gate 返回"
```

**图表来源**
- [spec.py:193-260](file://framework/kernel/spec.py#L193-L260)
- [spec.py:258-310](file://framework/kernel/spec.py#L258-L310)

### ScoreCard：分数卡协议

`ScoreCard` 是 `gate(payload)` 的**返回约定**，框架只用 `getattr` 取以下几个字段，不做 `isinstance` 检查，因此任务可以返回带额外能力的对象：

| 字段 | 类型 | 语义 | 排序权重 |
| --- | --- | --- | --- |
| `hard_ok` | bool | 硬约束是否通过 | 排第 1 位（比质量分优先） |
| `quality` | float | 质量分，越大越好 | 排第 2 位 |
| `violations` / `hard_violations` | list | 违规明细（条数参与排名，越少越好） | 排第 3 位（取负长度） |
| `metrics` | dict | 读数，播报行用，最多列 4 个 | 仅展示 |
| `render()` | str | 下一轮角色看到的文本卡（可选，缺失则退化为 `str(card)`） | 仅展示 |

`render()` 的默认实现会先输出"硬约束：全过/未过；质量分 X"，再输出若干读数与违规项，供模型据此修改。

**章节来源**
- [spec.py:258-310](file://framework/kernel/spec.py#L258-L310)
- [tasks/demo_panel_review/flow/2_panel/gate.py:1-48](file://tasks/demo_panel_review/flow/2_panel/gate.py#L1-L48)

## 架构总览

下图展示 `run_workflow` 遇到 `kind == "collab"` 时的完整调用链：从 YAML 声明到最终停机理由。

```mermaid
sequenceDiagram
    participant WF as "run_workflow"
    participant STEP as "Step.collab"
    participant EXEC as "run_collab_step"
    participant NODE as "run_node"
    participant GATE as "gate(payload)"
    participant STOP as "stop(state)"

    WF->>STEP: 取出 collab 规格
    WF->>EXEC: run_collab_step(step, io)
    loop 每轮 rnd = 1..rounds
        EXEC->>EXEC: 构造 brief / transcript
        par 每个角色 role
            EXEC->>NODE: run_node(node, instruction, base_state)
            NODE-->>EXEC: res (values/message/ok)
        end
        EXEC->>GATE: gate(payload) 每轮判一次
        GATE-->>EXEC: ScoreCard
        EXEC->>EXEC: _rank(card) 比较 best_rank
        alt no_improvement >= max_no_improvement
            EXEC->>EXEC: stop_reason = converged / no_improvement(N)
            break
        end
        EXEC->>STOP: stop(state) 自定义判据
        STOP-->>EXEC: str 或 None
    end
    EXEC-->>WF: {rounds, stop_reason, best, payloads, cards, transcript}
```

**图表来源**
- [collab.py:201-281](file://framework/kernel/collab.py#L201-L281)
- [engine.py:1-40](file://framework/kernel/engine.py#L1-L40)
- [flow_yaml.py:120-165](file://framework/kernel/flow_yaml.py#L120-L165)

## 详细组件分析

### 执行模型：多角色互馈 + 每轮评审 + 闸门驱动

`run_collab_step` 的控制流非常扁平：

1. 从 `step.collab` 读取规格，用 `ctx_of(io)` 拿到上下文；
2. 为每个角色构建 `NodeSpec`（`_role_node`），其中 `tools` 追加了本角色的 `xxx_submit` 工具；
3. 从 `data_of(io).raw()` 经 `sanitize_state` 清洗出 `brief`，作为"本步声明过的输入"喂给模型，避免模型凭空猜测上游产出；
4. **外层 for 循环** `rnd in range(1, max(1, int(spec.rounds)) + 1)`：
   - 对每个角色顺序执行 `run_node`，记录 `round_submits[role.name]` 与 `transcript`；
   - 产出者的 `submit` 进入 `payload` 并可能追加到 `payloads`；其它角色把 `submit` 或 `message` 压入 `transcript`，下一轮会切最后三条（`history[-3:]`）拼进提示词；
5. **闸门分支**：若 `spec.gate is not None and payload is not None`，调用 `gate(payload)` 得到 `card`。若闸门抛异常，记录 problem 进度并按"无分"处理（`card = None`）；随后 `_rank(card)` 与 `best_rank` 比较，胜出则复位 `no_improvement = 0`，否则 `no_improvement += 1`。当 `no_improvement >= max(1, int(spec.max_no_improvement))` 时按停机理由跳出；
6. **自定义停机分支**：若 `callable(spec.stop)`，构造状态字典 `{"round", "payload", "card", "best", "best_card", "no_improvement", "transcript"}` 传入，返回非空字符串即设置 `stop_reason` 并跳出；
7. 兜底：若循环自然结束，`stop_reason` 置为 `"rounds_exhausted"`（`rounds_done >= spec.rounds`）或 `"stopped_early"`。

最终返回 `out` 字典，其关键字与含义见下表：

| 返回键 | 类型 | 含义 |
| --- | --- | --- |
| `rounds` | int | 实际完成的轮数 |
| `stop_reason` | str | `"converged"` / `"no_improvement(N)"` / `"rounds_exhausted"` / `"stopped_early"` / 自定义 |
| `best` | any | 最优 `payload`，若无则退化为本轮 `payload` |
| `best_card` | ScoreCard | 对应最优牌的卡 |
| `payloads` | list | 产出者各轮提交序列 |
| `cards` | list | 各轮闸门卡片 |
| `transcript` | list | 每轮每角色的一条记录（含 `round`/`role`/`submit`/`message`/`ok`） |

**章节来源**
- [collab.py:201-281](file://framework/kernel/collab.py#L201-L281)

### 收敛的两种临界条件："到顶"与"哑火"

收敛的核心在于区分两种终止动机：

- **主动收敛（到顶）**：`stop(state)` 返回了非空字符串；或者闸门发现当前最优牌的 `hard_ok` 为真且质量已达标。此时 `stop_reason` 为用户自定义字符串（如 `"good_enough"`），表示"确实够了，不必继续烧 token"。
- **无改进收敛（哑火）**：`no_improvement >= max(1, spec.max_no_improvement)` 触发，`_stop_reason` 根据最优牌是否为真写出 `"converged"`（硬约束已过，只是没再进步）或 `"no_improvement(N)"`（一直没过，也动不了了）。这二者的语义完全不同：前者是"已到顶"，后者是"已经不动了"。

此外还有第三个维度：`rounds` 用尽走 `"rounds_exhausted"`，任意异常提前退出走 `"stopped_early"`。这三个维度共同构成了收敛语义的四象限。

```mermaid
flowchart TD
    Start(["进入 run_collab_step"]) --> Loop["for rnd = 1..rounds"]
    Loop --> Roles["逐个角色 run_node<br/>收集 round_submits / transcript"]
    Roles --> GateCheck{"有 gate 且有 payload ?"}
    GateCheck -->|否| PayloadOnly{"payload 存在且 best 为空 ?"}
    PayloadOnly -->|是| SetBest["best = payload"]
    PayloadOnly -->|否| StopHook
    GateCheck -->|是| Rank["_rank(card) vs best_rank"]
    Rank --> Better{"优于 best ?"}
    Better -->|是| Reset["best=card; no_improvement=0"]
    Better -->|否| Inc["no_improvement += 1"]
    Reset --> CheckNo["no_improvement >= max(1, max_no_improvement) ?"]
    Inc --> CheckNo
    CheckNo -->|是| StopReason["_stop_reason：converged 或 no_improvement(N)"]
    CheckNo -->|否| StopHook{"callable(spec.stop) ?"}
    SetBest --> StopHook
    StopHook -->|返回非空| Custom["stop_reason = 用户字符串"]
    StopHook -->|返回空或无| Loop
    Custom --> End(["返回 out"])
    StopReason --> End
    Loop -->|循环结束| Exhausted["rounds_exhausted"]
    Exhausted --> End
```

**图表来源**
- [collab.py:201-281](file://framework/kernel/collab.py#L201-L281)

### ScoreCard 打分格式与 rule.py 判据函数签名

`rule.py` 所在的示例任务中，判据函数遵循以下签名约定：

- `score(payload) -> ScoreCard`：接收本轮产物，返回分数卡。推荐同时填写 `hard_ok`、`quality`、`violations`/`hard_violations`、`metrics` 四个字段，并给出合理的 `render()`。
- `stop(state) -> str`：接收框架传入的状态字典，返回非空字符串表示停机理由，返回空串表示继续。

示例任务 `demo_panel_review` 的 `gate.py` 同时提供了 `score` 与 `stop`：

- `score` 计算换乘代价并映射为质量分 `max(0, 100 - cost)`，用 `hard_problems(order)` 算硬约束；
- `stop` 在 `best_card.hard_ok` 且 `quality >= GOOD_ENOUGH (85)` 时返回 `"good_enough"`，提前收束，不再浪费 `rounds` 预算。

注意文档里的明确纪律：**分数只在这里算**。评审的通过/意见只进 `transcript`，不参与排名——一旦允许模型自测自报分，"收敛"就会退化为模型自己的主观陈述。

**章节来源**
- [tasks/demo_panel_review/flow/2_panel/gate.py:1-48](file://tasks/demo_panel_review/flow/2_panel/gate.py#L1-L48)

### variant 双口径场景下 collab 如何分别运行并汇总

variant 机制把同一条流程编译成多份"变体"（例如不同参数、不同分支），框架对每个变体各自跑一遍，再汇聚结果。collab 步在此机制下的表现要点：

1. `normalize_collab` 在归一化时只做键校验与引用解析，**不包含任何变体相关逻辑**，因此 collab 的执行路径与变体数量无关——每个变体拿到的都是自己的 `CollabSpec`。
2. 因为 `write`（`writes` 字段）和 `payloads`/`transcript` 都落在 `step.writes` 上，变体之间天然隔离，不会产生跨变体污染。
3. 汇总发生在变体编排层：同一份流程图被实例化多次，每次独立执行 `run_collab_step`，再按变体标识聚合。因此 collab 本身只需保证"**幂等地读数据、写 `writes` 指定的键**"即可。

**章节来源**
- [flow_schema.py:150-225](file://framework/kernel/flow_schema.py#L150-L225)
- [spec.py:1-30](file://framework/kernel/spec.py#L1-L30)

### 与 engine.run_workflow 的集成点及 checkpoint / 中断恢复

- **集成点**：`engine.py` 对 `Step.kind == "collab"` 的分派发回 `run_collab_step(step, io)` 的返回字典，并将其落盘到 `step.writes`。引擎自身的容错策略（`retry` / `default` / `optional`）同样适用，但 `TaskStopped` 与 `LLMUnavailable` 两种异常会直接穿透，不被子句吞掉。
- **checkpoint 语义**：collab 内部维护 `transcript`、`cards`、`payloads`、`best`、`no_improvement`、`stop_reason` 六个变量。由于这些是内存对象而非持久化文件，**协作中途的中断不会自动保留半轮进度**——恢复后从下一个步骤或重新执行整个工作流开始。这一点与 `engine.py` 的 checkpoint（会话级）是正交的：会话能恢复上层状态，但 collab 内部状态随步骤生命周期创建销毁。
- **中断体验**：`ctx.check_stopped()` 在每轮与每个角色前都被调用，因此收到中止信号时会立即跳出当前轮循环而不是等到轮末，从而缩短响应延迟。

```mermaid
stateDiagram-v2
    [*] --> 进行中
    进行中 --> 进行中 : "本轮每个角色 run_node"
    进行中 --> 评分中 : "payload 已存在"
    评分中 --> 无改进+1 : "ranking 不高于 best"
    评分中 --> 最佳复位 : "ranking 高于 best"
    最佳复位 --> 已收敛 : "no_improvement 达标"
    无改进+1 --> 已收敛 : "no_improvement 达标"
    评分中 --> 自定义停机 : "stop(state) 返回非空"
    自定义停机 --> 收尾
    已收敛 --> 收尾
    进行中 --> 收尾 : "rounds 用尽"
    进行中 --> 收尾 : "收到 TaskStopped / LLMUnavailable"
    收尾 --> [*]
```

**图表来源**
- [collab.py:201-281](file://framework/kernel/collab.py#L201-L281)
- [engine.py:1-40](file://framework/kernel/engine.py#L1-L40)

**章节来源**
- [engine.py:1-40](file://framework/kernel/engine.py#L1-L40)

## 依赖关系分析

collab 模块对外暴露的最小接口是 `__all__ = ["run_collab_step"]`，内部耦合关系如下：

- **向上依赖**：`engine.py`（执行入口）、`facade.py`（`ctx_of` / `data_of`）、`llm_node.py`（`NodeSpec` / `ToolSpec` / `run_node`）。
- **横向依赖**：`skills.py`（`skills_block`，用于把角色技能拼进 system）。
- **向下依赖**：`spec.py`（`CollabSpec` / `Role` / `ScoreCard`）、`flow_schema.py`（`normalize_collab` 在 YAML 加载阶段完成，`collab.py` 运行时不再改规格）。
- **示例依赖**：`task.demo_panel_review.flow.2_panel.gate` 的 `score` / `stop`。

```mermaid
graph LR
    ENGINE["engine.py<br/>run_workflow"] --> COLLAB["collab.py<br/>run_collab_step"]
    COLLAB --> FACADE["facade.py<br/>ctx_of / data_of"]
    COLLAB --> LLMNODE["llm_node.py<br/>NodeSpec / ToolSpec / run_node"]
    COLLAB --> SKILLS["skills.py<br/>skills_block"]
    COLLAB --> SPEC["spec.py<br/>CollabSpec / Role / ScoreCard"]
    COLLAB --> FLOWSCH["flow_schema.py<br/>normalize_collab"]
    GATE["gate.py<br/>score / stop"] --> COLLAB
```

**图表来源**
- [collab.py:1-30](file://framework/kernel/collab.py#L1-L30)
- [collab.py:201-281](file://framework/kernel/collab.py#L201-L281)
- [flow_schema.py:150-225](file://framework/kernel/flow_schema.py#L150-L225)

**章节来源**
- [collab.py:1-30](file://framework/kernel/collab.py#L1-L30)

## 性能考量

1. **工具注入是 O(R)**：`_role_node` 在每个角色处追加至多一个 `xxx_submit` 工具，开销可忽略。
2. **指令拼接的 JSON 截断**：`_json(obj, limit)` 会把产物与历史统一序列化成字符串，超过阈值则截断加省略号。这对长产物很有必要，但要留意 `limit=3000` 可能导致信息丢失，从而让模型做出错误判断。
3. **转录只保留最近三条**：`history[-3:]` 限制历史窗口，防止上下文膨胀导致 token 飙升。
4. **闸门异常不会中断主循环**：闸门抛错只记一行 problem 进度并把 `card` 置 None，保证协作不因判据 bug 崩溃。
5. `max_no_improvement` 的最小保障是 `max(1, int(...))`，即至少会试一轮以上才可能因"无改进"而停。

[本节提供通用指导，不直接分析具体源码文件]

## 故障排查指南

### 常见陷阱一：score 格式错误

**现象**：闸门报 `"⚠️ 闸门评分失败（按无分处理）"`，后续每轮 `no_improvement` 持续累加，很快触发 `no_improvement(N)` 停止。

**原因**：
- `gate` 返回的对象缺少 `hard_ok` / `quality` 等字段；
- `quality` 不是数值（`_rank` 里对 `float(quality)` 做了 try/except，非数值会被当作 0.0，于是所有版本并列 0 分，比较时总是命中 `else`，`no_improvement` 单调递增）；
- 返回的是普通 dict 而不是 `ScoreCard` —— 框架用 `getattr` 访问，dict 也能用，所以不会报错，但行为可能与预期不符。

**排查建议**：始终使用 `framework.api.ScoreCard` 构造，并显式填 `hard_ok`、`quality`、`hard_violations`、`metrics` 四项。若任务返回更丰富的对象，确保这四个字段都在。

**章节来源**
- [collab.py:220-235](file://framework/kernel/collab.py#L220-L235)
- [spec.py:258-310](file://framework/kernel/spec.py#L258-L310)

### 常见陷阱二：max_no_improvement 设置过小导致过早终止

**现象**：协作只跑了 1～2 轮就停在 `no_improvement(N)`，质量分还很低。

**原因**：`max_no_improvement` 默认是 2，但 `_rank` 的第一维是 `hard_ok`。若第一轮就是"硬约束没过"，之后几轮只要硬约束仍不过，`no_improvement` 就会逐轮 +1，很快触发上限。

**缓解措施**：
- 如果任务本身就是"容易反复拉锯"的类型，适当调大 `max_no_improvement`；
- 更可靠的做法是补充自定义 `stop(state)`：当质量达到某个阈值或回合已达某个数时主动提前收束，避免硬用 `max_no_improvement` 猜边界。
- 注意 `max(1, int(spec.max_no_improvement))` 的下界保护，即便写成 0 也至少会尝试 1 次。

**章节来源**
- [collab.py:220-235](file://framework/kernel/collab.py#L220-L235)
- [spec.py:221-241](file://framework/kernel/spec.py#L221-L241)

### 常见陷阱三：collab 步骤内未正确 return 产物

**现象**：collab 步骤结束后下游 `needs` 找不到键，或 `step.writes` 为空。

**原因**：collab 的结果由框架统一写回，**不应**在步骤代码里自行 `io.put(...)` 覆盖。若任务代码试图用 `io.put` 同时写 `writes` 对应的键，会与框架登记的产物产生归属不一致，导致 `delivers` 校验报警告。

**排查建议**：
- 产出者角色应通过 `{role_name}_submit` 工具提交字段，由框架把 `payload` 归进 `best`；
- 若需要让下游读到结果，确保 `collab.writes` 指向正确的键；
- 若要登记文件产物，统一用 `io.deliver(文件名)` 或 `io.collect_products(...)`，不要在 collab 内部手写拷贝逻辑。

**章节来源**
- [collab.py:240-281](file://framework/kernel/collab.py#L240-L281)
- [engine.py:1-40](file://framework/kernel/engine.py#L1-L40)

### 常见陷阱四：角色重名或 name 缺失

**现象**：启动时报错，类似"角色重名"或"角色缺 name"。

**原因**：`normalize_collab` 对每个角色做 `seen` 去重与 `check_keys` 校验，任何缺失都会当场抛出 `KernelError`。这类错误发生在 YAML 解析期，不会进入 `run_collab_step`。

**章节来源**
- [flow_schema.py:150-200](file://framework/kernel/flow_schema.py#L150-L200)

### 两角色评审简化流程图

下面的示意图演示典型的 actor/critic 两角色评审，标注了"到顶"与"哑火"两条通路：

```mermaid
flowchart TD
    A["第一轮<br/>actor 提交 payload"] --> B["critic 看到 actor 的输出<br/>给出意见"]
    B --> C["闸门 score(payload)<br/>得出 card"]
    C --> D{"best 是否改善 ?"}
    D -->|是| E["复位 no_improvement"]
    D -->|否| F["no_improvement += 1"]
    E --> G{"stop(state) ?"}
    F --> G
    G -->|"good_enough"| H["收敛：主动收敛"]
    G -->|"继续"| I{"no_improvement 达标 ?"}
    I -->|是| J{"hard_ok ?"}
    J -->|是| K["收敛：到顶"]
    J -->|否| L["收敛：哑火 no_improvement(N)"]
    I -->|否| M["第二轮..."] --> B
    H --> N["返回 out"]
    K --> N
    L --> N
```

**图表来源**
- [collab.py:201-281](file://framework/kernel/collab.py#L201-L281)
- [tasks/demo_panel_review/flow/2_panel/gate.py:1-48](file://tasks/demo_panel_review/flow/2_panel/gate.py#L1-L48)

### flow.yaml 中的 collab 声明要点

参考示例任务的声明片段，`collab:` 块支持 `rounds`、`goal`、`gate`、`writes`、`roles[]`，以及可选的 `max_no_improvement` / `stop` / `instruction`。

**章节来源**
- [tasks/demo_panel_review/flow/flow.yaml:1-40](file://tasks/demo_panel_review/flow/flow.yaml#L1-L40)

## 结论

`type: collab` 把"多模型协作"固化为一种标准控制流：固定形状的单轮循环、每角色依次互馈、可选的确定性闸门打分、以及 `stop` + `max_no_improvement` 的双重收敛判定。理解它的三个关键点就能写好绝大多数协作步：

1. **执行模型**：`rounds` 控制外圈、`roles` 控制内圈、`deliverable_role` 决定谁产出、`gate` 决定是否打分与排名。
2. **收敛语义**：`stop(state)` 为非空即"主动收敛"（到顶）；`no_improvement` 达标后按最优牌的 `hard_ok` 区分 `"converged"`（到顶）与 `"no_improvement(N)"`（哑火）；`rounds` 用尽走 `"rounds_exhausted"`，异常早退走 `"stopped_early"`。
3. **协议契约**：`Gate.payload -> ScoreCard` 只认 `hard_ok`、`quality`、`violations`/`hard_violations`、`metrics`、`render()`；`Rule.stop -> str` 返回非空即停机。

最需要注意的实践陷阱是三点：**score 字段缺失或类型不对会导致静默降级为 0 分**；**`max_no_improvement` 太小会让协作过早判定为"哑火"**；**collab 步骤内不要越权 `io.put` 覆盖产物，应让框架接管 `writes`**。配合 `stop(state)` 做"够好即停"的早收束，可以在保证质量的同时显著降低 token 消耗。

[本节总结全文观点，不直接分析具体源码文件]