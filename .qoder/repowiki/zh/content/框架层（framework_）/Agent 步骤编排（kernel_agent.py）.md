# Agent 步骤编排（framework/kernel/agent.py）

<cite>
**本文档引用的文件**
- [agent.py](file://framework/kernel/agent.py)
- [skills.py](file://framework/kernel/skills.py)
- [flow_yaml.py](file://framework/kernel/flow_yaml.py)
- [spec.py](file://framework/kernel/spec.py)
- [flow_schema.py](file://framework/kernel/flow_schema.py)
- [llm_node.py](file://framework/llm_node.py)
- [refresh.py](file://tests/fixtures/flow_yaml_features/2_agent/refresh.py)
- [instruction.py](file://tests/fixtures/flow_yaml_features/2_agent/instruction.py)
- [prompt.py](file://tests/fixtures/flow_yaml_features/2_agent/prompt.py)
- [system.py](file://tests/fixtures/flow_yaml_features/2_agent/system.py)
- [contract.py](file://tests/fixtures/flow_yaml_features/2_agent/contract.py)
- [test_episode_timeout.py](file://tests/test_episode_timeout.py)
- [test_refresh_every.py](file://tests/test_refresh_every.py)
</cite>

## 目录
1. [简介](#简介)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能考量](#性能考量)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)

## 简介

本文聚焦于框架中"LLM 单模型步骤"的编排实现。一个 `agent` 类型步骤在框架中被视为**一次 LLM 调用 + 若干轮工具交互**：声明驱动，不手写循环。本文说明 `run_agent_step` 如何把 `AgentSpec` 翻译成 `NodeSpec`，并在此基础上完成 episode 级迭代、事实刷新、停止判据判定、进度上报、Nudge 提醒与 Manager 传话等能力。

关键设计取舍：
- **只有一层**：`agent.py` 只做"声明 → NodeSpec 调用"的翻译，真正的工具循环继承 `llm_node` 已有保证，不新造循环。
- **数据最小化**：通过 `sees` / `needs` 与 `sanitize_state` 逐值截断，避免把整份运行态塞进上下文。
- **episode 是"重新看一眼当前结论"**：每轮重新渲染 instruction 与 base_state，而不是让大循环无限延长（上下文不能无限长）。
- **刷新口径二选一**：`refresh_every=episode` 只在 episode 之间重算指令；`refresh_every=round` 则每次工具往返后插入一张"这之间变了什么"的事实卡。

**Section sources**
- [agent.py:1-40](file://framework/kernel/agent.py#L1-L40)

## 项目结构

```mermaid
graph TB
    subgraph "框架层 framework/kernel"
        SPEC["spec.AgentSpec<br/>AgentSpec 字段定义"]
        FLOWYAML["flow_yaml.load_flow<br/>流程 YAML → Step/AgentSpec"]
        SCHEMA["flow_schema.validate<br/>needs/sees 校验"]
        SKILLS["skills.skills_block<br/>技能装配"]
        AGENT["agent.run_agent_step<br/>episode 编排主循环"]
        LN["llm_node.NodeSpec/run_node<br/>工具循环、Nudge、心跳"]
    end

    subgraph "任务包 tests/fixtures/.../2_agent"
        PROMPT["prompt.py::PROMPT<br/>静态任务书"]
        SYSTEM["system.py::render_system<br/>动态 system"]
        INSTRUCT["instruction.py::build<br/>每轮指令"]
        CONTRAC["contract.py::RECORD<br/>输出契约"]
        REFRESH["refresh.py::refresh/note<br/>事实刷新钩子"]
    end

    FLOWYAML --> SPEC
    FLOWYAML --> SCHEMA
    SPEC --> AGENT
    FLOWYAML --> AGENT
    AGENT --> LN
    AGENT --> SKILLS
    AGENT --> PROMPT
    AGENT --> SYSTEM
    AGENT --> INSTRUCT
    AGENT --> CONTRAC
    AGENT --> REFRESH
```

**图示来源**
- [agent.py:60-120](file://framework/kernel/agent.py#L60-L120)
- [flow_yaml.py:169-240](file://framework/kernel/flow_yaml.py#L169-L240)
- [specs.py:107-160](file://framework/kernel/spec.py#L107-L160)

**章节来源**
- [agent.py:60-160](file://framework/kernel/agent.py#L60-L160)
- [flow_yaml.py:169-256](file://framework/kernel/flow_yaml.py#L169-L256)

## 核心组件

`run_agent_step(step, io, client=None)` 是编排入口，其职责可拆成三段：

1. **拼装 system prompt**：按 `prompt` → `system(data)` → `skills` 的顺序拼接。其中 `prompt` 以 `.md/.txt` 结尾被视为文件引用，否则按内联文本处理；`system()` 由 `spec.render_system(data)` 返回；技能块来自 `skills_block`，多份技能时只内联第一份，其余挂 `load_skill` 工具做渐进式披露。
2. **构造 `NodeSpec`**：把 `name/system/record/tools/temperature/max_tokens/scope/max_rounds/max_attempts/stream/timeout/heartbeat/progress/nudge_after` 透传给 `llm_node.NodeSpec`。`record` 非 None 时走"参数补丁语义"，否则走"工具提交语义"。
3. **episode 外层循环**：从 `episodes` 决定最大轮数，每轮计算 deadline、刷新事实、渲染 instruction、必要时追加 Nudge，然后调用 `run_node`。

`sanitize_state(data, keys)` 负责挑出给模型看的那部分数据，并对超长字符串与序列化结果做截断（上限 `PROMPT_VALUE_CHARS = 1200` 字符），尾部附加长度提示，防止上下文被撑爆。

**章节来源**
- [agent.py:40-60](file://framework/kernel/agent.py#L40-L60)
- [agent.py:60-120](file://framework/kernel/agent.py#L60-L120)
- [agent.py:120-200](file://framework/kernel/agent.py#L120-L200)

## 架构总览

下图展示一次 agent 步骤调用的完整时序：从流程加载到 episode 外层的判断分支，再到内部的工具循环与事实刷新。

```mermaid
sequenceDiagram
    participant Engine as "Engine._dispatch"
    participant Agent as "agent.run_agent_step"
    participant Spec as "AgentSpec"
    participant Skills as "skills.skills_block"
    participant Refresher as "_round_refresher"
    participant Node as "llm_node.run_node"

    Engine->>Agent: 传入 step/io/client
    Agent->>Agent: 解析 base_dir / env
    Agent->>Spec: render_system(data)
    Agent->>Skills: skills_block(skill_names)
    Skills-->>Agent: skill block / loaded_names
    Agent->>Agent: tools_for(...)
    alt 技能 > 1
        Agent->>Agent: 追加 load_skill 工具
    end
    Agent->>Agent: sanitize_state(data, keys)
    Agent->>Agent: 构造 NodeSpec 并设置 before_round
    loop episodes 轮
        Agent->>Agent: _episode_deadline()
        opt refresh_every=round
            Agent->>Refresher: before_round()
            Refresher-->>Agent: "事实卡" 或 ""
        end
        Agent->>Agent: render_instruction(data)
        opt stalled ≥ nudge_after
            Agent->>Agent: nudge_text()
        end
        Agent->>Node: run_node(node, instruction, base_state, stop_when)
        Node-->>Agent: {ok, values, changed, rounds, attempts}
        Agent->>Agent: _already_done(stop_check) ? break : continue
        Agent->>Agent: 写入 writes 键 / 累积 values
    end
    Agent-->>Engine: 返回聚合后的 values
```

**图示来源**
- [agent.py:120-300](file://framework/kernel/agent.py#L120-L300)
- [llm_node.py:404-460](file://framework/llm_node.py#L404-L460)

## 详细组件分析

### LLM 节点构建与调用链路

`run_agent_step` 在组装好 `NodeSpec` 之后，通过 `run_node(node, instruction=..., base_state=..., ctx=ctx, client=client, stop_when=_stop_check(spec, io, env))` 发起调用。注意 `stop_when` 是**闭包形式**传入，因此每轮都能读到最新运行态。

`NodeSpec` 负责维护工具循环的状态机：它持有 `max_rounds`、`timeout`、`before_round`、`manager_inbox` 等元信息，并在每一轮采样前执行 `before_round` 插卡、读取 `manager_inbox`、执行空转提醒（Nudge）以及 `stop_when` 判据检查。

| 组件 | 所在文件 | 在编排中的作用 |
| --- | --- | --- |
| `prompt.py` | 任务文件夹 | 提供静态任务书 `PROMPT`，优先于 `prompt.md`，作为 system prompt 第一段 |
| `system.py` | 任务文件夹 | 提供 `render_system(data)`，拼入"动态系统上下文"（如种子、旁证） |
| `instruction.py` | 任务文件夹 | 提供 `build(data)`，每个 episode 前重新渲染，携带上一轮结论 |
| `refresh.py` | 任务文件夹 | 提供 `refresh(io, env)` 与可选 `note(io, env, before, after)`，决定"这一轮给模型的新事实是什么" |
| `contract.py` | 任务文件夹 | 提供 `RECORD`，非 None 时启用参数补丁语义（base 为当前数据，模型只改该改字段） |
| `skill/*.md` | 任务包 `skill/` 或全局 `skills/` | 按优先级搜索，第一份内联进 system，其余通过 `load_skill(name)` 按需加载 |

**章节来源**
- [agent.py:120-200](file://framework/kernel/agent.py#L120-L200)
- [llm_node.py:291-360](file://framework/llm_node.py#L291-L360)
- [flow_yaml.py:13-17](file://framework/kernel/flow_yaml.py#L13-L17)

### refresh 刷新机制与 refresh_every 定时策略

刷新有两条独立但互补的路径：

- **路径一（episode 之间）**：外层 for 循环里先调用 `refresh(refresh, io, env)`，把返回值并入运行态；随后重新渲染 instruction 与 base_state。这是"每轮重新看一眼当前结论"的核心。
- **路径二（每轮工具往返之后）**：当 `model.refresh_every == "round"` 且 `callable(refresh)` 时，`_round_refresher` 被安装为 `NodeSpec.before_round`。它在**每次工具往返之后、下一次采样之前**执行：先跑一遍 `refresh`，比对 `keys` 对应的视图变化，若无变化则返回空串（不插话），否则输出一张事实卡或走任务的 `note` 措辞。

`refresh_every` 的取值在 `flow_yaml` 中解析并严格校验：只允许 `"episode"` 或 `"round"`，拼写错误直接抛 `KernelError`；若声明了 `refresh_every: round` 却没有 `refresh`，同样抛 `KernelError`。这是刻意的设计——静默退化为默认值会让行为差异难以察觉。

下表列出两类刷新对上下文的实际影响差异：

| 维度 | `episode` | `round` |
| --- | --- | --- |
| 触发时机 | episode 之间一次 | 每轮工具往返之后一次 |
| 是否重发 system | 是（整份重新拼装） | 否（只插一条 user 消息） |
| 代价 | 较高 | 低（仅一张卡片） |
| 适合场景 | 需要模型重读完整系统口令 | 只需提醒"这之间变了什么" |

`_facts_delta(before, after, *, width, limit)` 生成通用兜底卡片，只列出 `after` 中变化的键（值用 `_brief_value` 截断至 `width=90` 字，条目封顶 `limit=6`），避免重述上下文。

**章节来源**
- [agent.py:200-300](file://framework/kernel/agent.py#L200-L300)
- [agent.py:300-360](file://framework/kernel/agent.py#L300-L360)
- [agent.py:360-400](file://framework/kernel/agent.py#L360-L400)
- [flow_yaml.py:201-211](file://framework/kernel/flow_yaml.py#L201-L211)
- [refresh.py:18-31](file://tests/fixtures/flow_yaml_features/2_agent/refresh.py#L18-L31)

### stop_when 停止条件与 episode 超时控制

停止条件由 `AgentSpec.stop_when` 表达：它是 `(io, env) -> bool` 的可调用对象，在 `flow_yaml` 中经 `refs.resolve_attr` 解析，再被 `_stop_check` 包装为 `() -> bool` 闭包。

判定点有三处：

1. **轮次开始前**：`_already_done` 在新一轮 `run_node` 之前就调用判据，已满足则 `break`，省一次模型调用也防止白改。
2. **本轮结束后**：`run_node` 返回后再次 `check()`，若满足则打印"✅ …不再继续下一轮"并 `break`。
3. **每轮内部**：`llm_node` 的工具循环中也会周期性的 `stop_when()`。

超时控制分两层：

- **整步超时 `deadline`**：进入外层前记 `t_step`，每轮开始算 `step_deadline`，到点即 `break`，并把手中已有结论交给下一步定稿。
- **单轮超时 `episode_timeout`**：由 `_episode_deadline` 计算本轮 deadline，取"整步剩余时间"与"本轮预算（now + episode_timeout）"二者更早者，交给 `NodeSpec.timeout`。

**关键语义**：单个 episode 超时 **≠** 整步失败。只要还有 episode 预算且整步 deadline 未到，就刷新事实继续下一轮；只有最后一轮（`ep < episodes` 为假）或整步 deadline 已到才 `break`。

关于"轮次预算耗尽"（`max_rounds` 用完，对应 `res.exhausted`）：这**不**表示这一步办砸了，因为模型可能已经交了几批校核、超限值一路在降。正确处理是刷新事实再开一轮，除非已是最后一轮。

**章节来源**
- [agent.py:280-340](file://framework/kernel/agent.py#L280-L340)
- [agent.py:340-360](file://framework/kernel/agent.py#L340-L360)

### episodes 参数对工作量与轮次的限制

`episodes = max(1, int(spec.episodes or 1))`，保证至少 1 轮。它控制的是"给它几次机会"：

- 每轮都重新渲染 instruction、重新 `sanitize_state`、重新求 `_stop_check`，因此能真正"收敛"。
- 没有 `refresh` 的 episodes 只是"拿同一份上下文重问一次"，收益有限——此时应改用更大的 `max_rounds` 让模型在一次调用里用工具自己迭代。

配合使用建议：
- 复杂收敛任务：`episodes > 1` + `refresh_every=round` + `refresh` 产出增量事实。
- 简单任务：`episodes=1`，靠工具循环 + `nudge_after` 收敛。

**章节来源**
- [agent.py:200-240](file://framework/kernel/agent.py#L200-L240)

### progress 进度上报与 SSE 事件的对应关系

框架通过 `ctx.progress(text, kind)` 上报进度。`agent.py` 中的 `_progress` 统一转发，异常被吞掉以保证不影响主流程。关键上报点与 `kind`：

| 触发点 | `kind` | 说明 |
| --- | --- | --- |
| episode 启动 | `"round"` | 第 ep/episodes 轮 |
| Nudge 触发 | `"round"` | 连续空转提醒 |
| LLM 调用 span | 由 `_time_span` 记录 meta (`rounds/attempts/ok`) | timing 落盘 |
| 提交事实计数 | `"round"` | 含"连续 X 轮空转" |
| 超时代码块（本轮超时继续） | `"round"` | ⏳ 刷新事实继续 |
| 超时代码块（不再继续） | `"round"` | 带已有结论收束 |
| 轮次预算用完 | `"round"` | 刷新事实继续 / 带着已有结论收束 |
| 模型未交出可用结果 | `"problem"` | ⚠️ 交由下一步决定是否报错 |
| 无字段产出 | `"problem"` | ⚠️ |
| 交付字段名 | `"round"` | 🧩 交出… |
| 判据已满足 | `"round"` | ✅ |
| 刷新钩子抛错（`task_progress` 事件） | `"problem"` | ⚠️ |
| LLM 不可用 | 由上层处理 | 永久降级 |

SSE 侧会把这些事件序列化为 `task_progress` 类型事件（`event.type == "task_progress"`，`event.kind` 为上述 kind），前端据此渲染轨道行、折叠问题组、展开轮次明细。`test_refresh_every.py` 中明确要求⚠️ 必须带 `problem` 类型，否则会被折叠组埋掉而看不见出事。

**章节来源**
- [agent.py:240-290](file://framework/kernel/agent.py#L240-L290)
- [agent.py:380-400](file://framework/kernel/agent.py#L380-L400)
- [test_refresh_every.py:190-215](file://tests/test_refresh_every.py#L190-L215)

### 技能（skills/*.md）与名词（nouns/）如何装配进 LLM 上下文

技能装配集中在 `skills.py`，被 `agent.run_agent_step` 与 `AgentSpec` 共享：

- **搜索顺序**：`<任务包>/skill/<name>.md` 优先于 `<仓库根>/skills/<name>.md`（任务私有技能覆盖全局）。
- **直接文件路径支持**：`entry` 若包含 `/`、`\` 或以 `.md/.txt` 结尾，则当作相对于 `base_dir` 的文件路径。
- **缓存**：按 `(path, mtime)` 缓存 `load_skill_text` 的结果，改手册无需重启服务。
- **失败策略**：找不到时抛 `SkillNotFound`，消息中列出所有候选路径，便于排查。

`skills_block(names, task_dir, base_dir)` 返回 `(block, loaded_names)`：第一份技能内联为 `## 技能手册：<name>` 段落（含"有疑问先查它，不要猜实现"提示），其余名字以 `另有手册可按需加载：X、Y。需要时调用 load_skill(name) 读取` 的形式挂在 head 上。因此：

- 0 份技能 → 空 block，`loaded_names = []`。
- 1 份技能 → 内联正文。
- ≥2 份技能 → 内联首份，其余通过 `load_skill` 工具按需加载（渐进式披露）。

`load_skill_tool(task_dir, names, base_dir)` 由 `agent.py` 创建，其 `fn(args, state)` 接收 `name` 参数字符串，校验后调用 `load_skill_text`，失败时返回含 `error` 与 `可用` 列表的 JSON，不会中断主流程。

名词（`nouns/`）不在 `agent.py` 中直接处理；它们属于上游数据契约的一部分，随 `base_state` 一并经由 `sanitize_state` 以截断字符串形式进入提示词。若需要让模型看到某个 noun 的定义，应在任务的 `needs` / `sees` 中显式暴露该键。

**章节来源**
- [skills.py:1-118](file://framework/kernel/skills.py#L1-L118)
- [agent.py:80-110](file://framework/kernel/agent.py#L80-L110)
- [agent.py:60-90](file://framework/kernel/agent.py#L60-L90)

### 流程图：单条请求内的决策分支

```mermaid
flowchart TD
    Start(["run_agent_step 入口"]) --> BuildPrompt["拼装 system prompt<br/>prompt → system → skills"]
    BuildPrompt --> ToolsFor["tools_for(...) + load_skill 工具"]
    ToolsFor --> Sanitize["sanitize_state(data, keys)"]
    Sanitize --> MakeNode["构造 NodeSpec 并设置 before_round / manager_inbox"]
    MakeNode --> LoopEp{"还有 episode?"}
    LoopEp -->|"否"| ReturnValues(["返回 aggregated values"])
    LoopEp -->|"是"| CheckDeadline["检查 step_deadline"]
    CheckDeadline -->|"到点"| BreakEp["记录进度并 break"]
    BreakEp --> ReturnValues
    CheckDeadline --> RefreshData["refresh() → 更新运行态"]
    RefreshData --> AlreadyDone{"_already_done 判据"}
    AlreadyDone -->|"已满足"| BreakEp
    AlreadyDone --> RenderIns["render_instruction + nudge"]
    RenderIns --> CallLLM["run_node(..., stop_when)"]
    CallLLM --> ResultOk{"res.ok?"}
    ResultOk -->|"否且 timed_out"| TimeOutCheck{"ep < episodes 且未整步超时?"}
    TimeOutCheck -->|"是"| ContinueEp["continue 下一轮"]
    TimeOutCheck -->|"否"| BreakEp
    ResultOk -->|"否且 exhausted"| ExhaustedCheck{"ep < episodes?"}
    ExhaustedCheck -->|"是"| ContinueEp
    ExhaustedCheck -->|"否"| BreakEp
    ResultOk -->|"否且其他"| ProblemExit["返回 None（引擎判失败）"]
    ResultOk -->|"是"| GotCheck{"values 非空?"}
    GotCheck -->|"否"| ProblemExit
    GotCheck -->|"是"| Accumulate["accumulated values + changed"]
    Accumulate --> StopAgain{"_stop_check()"}
    StopAgain -->|"已满足"| BreakEp
    StopAgain -->|"未满足"| WriteBack["写入 writes 键"]
    WriteBack --> LoopEp
```

**图示来源**
- [agent.py:200-300](file://framework/kernel/agent.py#L200-L300)

### 类图：AgentSpec 与其字段

```mermaid
classDiagram
    class AgentSpec {
        +str name
        +tuple needs
        +tuple sees
        +tuple delivers
        +Any output
        +tuple skills
        +int max_rounds
        +float timeout
        +bool stream
        +int max_attempts
        +float temperature
        +int max_tokens
        +Any scope
        +str prompt
        +any system
        +any instruction
        +any stop_when
        +str writes
        +str refresh_every
        +float episode_timeout
        +tuple progress
        +int nudge_after
        +float heartbeat
        +render_system(data) str
        +render_instruction(data, fallback, base_dir) str
        +tools_for(data, base_dir, env, io) list
    }

    class Skill {
        +str name
        +str path
    }

    class NodeSpec {
        +str name
        +str system
        +any record
        +list tools
        +float temperature
        +int max_tokens
        +any scope
        +int max_rounds
        +int max_attempts
        +bool stream
        +float timeout
        +float heartbeat
        +any progress
        +any before_round
        +any manager_inbox
    }

    AgentSpec --> NodeSpec : "run_agent_step 实例化"
    AgentSpec --> Skill : "skills 装配"
```

**图示来源**
- [spec.py:107-160](file://framework/kernel/spec.py#L107-L160)
- [llm_node.py:291-360](file://framework/llm_node.py#L291-L360)

### 最小配置示例

一个最简可用的 agent 步骤只需三份文件：`contract.py`、`instruction.py`、`prompt.py`。参考夹具结构，它们的职责如下：

- **contract.py**：导出 `RECORD = Record(...)`，定义输出字段及约束（如整数范围）。
- **instruction.py**：导出 `build(data) -> str`，描述本轮指令，例如带上上一轮结论并要求交出字段。
- **prompt.py**：定义 `PROMPT = ...` 静态任务书（或在 `prompt.md` 中放全文），说明角色边界与"只能交契约里字段"的约束。

在 `flow.yaml` 中通过 `type: agent`、`folder:`、`delivers:`、`model.{max_rounds, timeout}` 绑定即可，无需额外声明 `system.py` / `refresh.py`（它们均可选，遵循自动发现约定）。

| 文件 | 导出目标 | 是否必需 | 说明 |
| --- | --- | --- | --- |
| `contract.py` | `RECORD` | 建议 | 缺省时走"工具提交语义"，不走参数补丁 |
| `instruction.py` | `build(data)` | 建议 | 缺省为空字符串 |
| `prompt.py` | `PROMPT` | 可选 | 优于 `prompt.md` |
| `system.py` | `render_system(data)` | 可选 | 动态 system，自动发现 |
| `refresh.py` | `refresh(io, env)`、`note(io, env, before, after)` | 可选 | 刷新钩子与事实卡措辞 |
| `tool/*.py` | 工具函数 | 可选 | `tools_for` 中装载 |
| `skill/*.md` | 技能手册 | 可选 | 首份内联，其余按需加载 |

**章节来源**
- [flow_yaml.py:13-17](file://framework/kernel/flow_yaml.py#L13-L17)
- [flow_yaml.py:186-240](file://framework/kernel/flow_yaml.py#L186-L240)
- [contract.py:1-10](file://tests/fixtures/flow_yaml_features/2_agent/contract.py#L1-L10)
- [instruction.py:1-8](file://tests/fixtures/flow_yaml_features/2_agent/instruction.py#L1-L8)
- [prompt.py:1-5](file://tests/fixtures/flow_yaml_features/2_agent/prompt.py#L1-L5)

## 依赖关系分析

```mermaid
graph LR
    AGENT["agent.py<br/>run_agent_step"] --> LN["llm_node.py<br/>NodeSpec / run_node"]
    AGENT --> SKILLS["skills.py<br/>skills_block"]
    AGENT --> MANAGER["manager.py<br/>relay_of / worker_reply"]
    AGENT --> FACADE["facade.py<br/>ctx_of / data_of / workflow_of"]
    AGENT --> TIMING["timing.py<br/>span"]
    FLOW["flow_yaml.py"] --> AGENT
    FLOW --> REF["refs.py"]
    SCHEMA["flow_schema.py"] --> FLOW
    SPEC["spec.py"] --> AGENT
```

**图示来源**
- [agent.py:20-40](file://framework/kernel/agent.py#L20-L40)
- [flow_yaml.py:160-240](file://framework/kernel/flow_yaml.py#L160-L240)

**章节来源**
- [agent.py:20-40](file://framework/kernel/agent.py#L20-L40)

### 模块耦合要点

- `agent.py` 对外只导出 `run_agent_step` 与 `sanitize_state`，与 `llm_node` 形成清晰的"编排层 vs 运行时"边界。
- `AgentSpec` 是纯声明对象，不含任何 I/O；`flow_yaml.load_flow` 负责把 YAML 映射到它。
- `skills.py` 与 `spec.SkillNotFound` 松耦合，仅通过函数签名交互，且缓存状态独立。
- `stop_when` 以闭包形式穿过 `agent → node`，保持零拷贝与最小依赖。

## 性能考量

- **提示词体积**：`PROMPT_VALUE_CHARS = 1200` 的单值截断有效防止大值吃掉上下文；`sees: all` 虽排障友好但也最容易撑爆，生产慎用。
- **刷新粒度**：`refresh_every=round` 的优势在于"一个字都没变就不插话"，比全量重发 system 便宜得多；但若每轮必然变化，卡片本身也可能过长，可通过任务的 `note` 裁剪。
- **Nudge 成本**：仅在 `stalled ≥ nudge_after` 时追加提示文案，且不重复发送同文案。
- **缓存**：技能文本按 `(path, mtime)` 缓存；`clear_cache()` 供测试/重载场景清理。
- **时间预算**：`deadline` 与 `episode_timeout` 双层保护，避免失控采样拖住整个工作流。
- **会话通道**：Manager 传话在 episode 期间打开通道（`set_active(True)`），最终统一关闭，减少频繁建立/销毁连接。

[本节为通用指导，不直接分析具体代码文件]

## 故障排查指南

### LLM 调用超时

**现象**：日志中出现 `⏳ 「step」第 X 轮超时：刷新事实后继续第 Y 轮` 或 `不再继续迭代`。

**成因与处置**：
1. 确认 `model.timeout`（单次请求）是否过短。`AgentSpec` 默认 `600.0` 秒，全断面校核可能几十秒，取值不能太紧。
2. 确认 `model.episode_timeout`：它只限制**本轮**生成时长，不会抹掉后续 episode 机会。若希望每轮更短，调小它；若希望整步整体更快，调 `deadline`。
3. 检查是否是 `exhausted`（`max_rounds` 用完）：这类情况下应刷新事实再开一轮，而非 return None。

**章节来源**
- [agent.py:240-300](file://framework/kernel/agent.py#L240-L300)
- [agent.py:340-360](file://framework/kernel/agent.py#L340-L360)

### 刷新间隔不生效

**现象**：写了 `refresh_every: round` 却没有任何事实卡；或改了值但行为没变。

**成因与处置**：
1. **拼写错误**：`refresh_every` 必须是 `"episode"` 或 `"round"`，否则 `flow_yaml` 抛出 `KernelError`，报错信息含 `refresh_every`。
2. **缺少 `refresh`**：`refresh_every: round` 但没有 `refresh` 时同样抛 `KernelError`，报错含 `refresh`。
3. **没有差异**：`before_round` 对比的是 `keys`（来自 `step.sees`）对应的视图，`seen == now_seen` 时返回空串不发卡。
4. **默认不动作**：`refresh_every = "episode"` 时**不装** `before_round` 钩子，旧行为一字不改。

**章节来源**
- [flow_yaml.py:201-211](file://framework/kernel/flow_yaml.py#L201-L211)
- [agent.py:300-360](file://framework/kernel/agent.py#L300-L360)
- [test_refresh_every.py:280-320](file://tests/test_refresh_every.py#L280-L320)

### episode 耗尽

**现象**：出现 `「step」{episodes} 轮的轮次预算都用完仍未消解完，带着已有结论收束`。

**成因与处置**：
- 这并非失败：模型可能已经交了几批校核，超限值一路在降。正确做法是让下游步骤基于已有 `values` 定稿，而非强制回退。
- 若想增加收敛空间，调大 `max_rounds` 或 `episodes`；若每轮确实需要新事实，务必配上 `refresh`。

**章节来源**
- [agent.py:260-300](file://framework/kernel/agent.py#L260-L300)
- [test_episode_timeout.py:60-90](file://tests/test_episode_timeout.py#L60-L90)

### 技能未注入导致角色偏移

**现象**：模型不按手册行事，或报"不知道这份手册"。

**成因与处置**：
1. **名称后缀**：`AgentSpec.skills` 应传不带 `.md` 的名字，或传相对 `base_dir` 的文件路径。
2. **搜索路径**：先到 `task_dir/skill/<name>.md`，再到 `仓库根/skills/<name>.md`；任务私有技能优先。
3. **多份技能**：只有第一份会内联进 system，其余必须调用 `load_skill(name)`；直接让模型猜第二份内容会失败。
4. **编码问题**：不是 UTF-8 时会抛 `SkillNotFound`，提示"技能文件不是 UTF-8"。
5. **权限/缺失**：找不到时抛出 `SkillNotFound` 并列出全部候选路径。

**章节来源**
- [skills.py:1-118](file://framework/kernel/skills.py#L1-L118)
- [agent.py:80-110](file://framework/kernel/agent.py#L80-L110)

### 常见问题速查表

| 问题 | 定位位置 | 典型表现 | 解决思路 |
| --- | --- | --- | --- |
| LLM 超时 | `_episode_deadline` / `node.timeout` | ⏳ 超时继续 / 不再继续 | 调整 `model.timeout` 或 `episode_timeout` |
| 刷新间隔无效 | `flow_yaml.py:201-211` | 无任何事实卡 | 修正拼写 / 补充 `refresh` |
| episode 耗尽 | `agent.py:280-300` | 带着已有结论收束 | 上调 `max_rounds` / `episodes` |
| 技能未注入 | `skills.py` / `agent.py:80-110` | 角色偏移 | 检查名称/路径/编码/多份技能加载 |
| 空转提醒 | `agent.py:240-260` / `nudge_text` | 📈 连续 X 轮空转 | 调整 `nudge_after` / `progress` |
| 停止条件不生效 | `_stop_check` / `_already_done` | 模型继续思考 | 确认 `stop_when` 可调用且返回布尔 |

**章节来源**
- [agent.py:240-400](file://framework/kernel/agent.py#L240-L400)
- [skills.py:1-118](file://framework/kernel/skills.py#L1-L118)

## 结论

`agent.py` 的编排逻辑围绕四个支柱展开：**system prompt 分层装配**（prompt → system → skills）、**episode 级重算**（每轮重新渲染 instruction/base_state）、**双轨刷新**（episode 之间 vs 每轮工具往返）以及**多层停止/超时守卫**（`stop_when`、`deadline`、`episode_timeout`、`max_rounds`、`progress`）。配合 `skills.py` 的技能装配与 `flow_yaml` 的强校验，这套设计既保证了"任务不必自己写循环"的易用性，又保留了足够细粒度的收敛控制与可视化观测。

对使用者的三条实践建议：
1. 用 `contract.Record` 明确输出约束，获得参数补丁语义；无 contract 时使用"工具提交语义"，并注意不把历史数据当成 base。
2. 用 `refresh_every=round` + `refresh` + 可选 `note` 精准控制事实卡，默认不插话是最安静的形态。
3. 用 `progress` 声明哪些工具算"提交了新事实"，让空转统计真实反映进展，同时配合 `nudge_after` 让模型尽早收敛。

[本节为总结性内容，不直接分析具体代码文件]