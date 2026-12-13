# 对话 Agent 链路

<cite>
**本文档引用的文件**
- [action_agent.py](file://action_agent.py)
- [tools.py](file://tools.py)
- [memory_store.py](file://memory_store.py)
- [llm_config.py](file://llm_config.py)
</cite>

## 目录
1. [引言](#引言)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能考量](#性能考量)
8. [故障排查清单](#故障排查清单)
9. [结论](#结论)

## 引言

本章串起一次"用户发消息 → 模型思考 → 调用工具 → 继续推理"的完整对话链路，从入口 `chat(sid, req)`（由上层 server 转发到 `AgentRunner.run_turn`）开始，经 `ManagerMachine.answer`、`create_action_agent` 构建 langgraph 状态图，最终落到 `ReasoningChatOpenAI` 对流式 token 的处理与工具的注册/执行。

链路要解决的核心问题有两类：

1. **思考流丢失**：`langchain-openai` 的 Chat Completions 转换器只认 `delta.content` / `delta.tool_calls`，文档明确说明不会提取非标准字段。而 LM Studio / vLLM / llama.cpp 把内部推理放在 `delta.reasoning_content`，于是整条被丢弃，前端只能看到正文。本实现通过继承 `ChatOpenAI` 并覆写 `_convert_chunk_to_generation_chunk`，在同一个转换点把 `reasoning_content` 回填进 `message.additional_kwargs['reasoning_content']`。

2. **状态与安全**：Agent 必须在多轮工具调用中保持有限回合（`MAX_AGENT_TURNS=50`）、在工具连续失败后熔断（`TOOL_FAILURE_LIMIT=20`），并在用户点击"停止"时从回调层一路向上中断到 LLM HTTP 连接。

本节为概念性概述，不直接分析具体代码文件。

## 项目结构

对话链路涉及的四个模块职责清晰：

| 模块 | 角色 | 关键职责 |
| --- | --- | --- |
| [action_agent.py](file://action_agent.py) | Agent 运行时 + LLM 适配器 | `ReasoningChatOpenAI`、`AgentRunner`、`create_action_agent`、token 估算器 |
| [tools.py](file://tools.py) | 工具注册表 + ZWCAD 绑定 | `ALL_TOOLS`、会话/线程目录、`get_last_saved_file` |
| [memory_store.py](file://memory_store.py) | 长期记忆（LanceDB） | 懒加载 pyarrow/lance，异常降级 |
| [llm_config.py](file://llm_config.py) | 配置中心 | settings.json > 环境变量 > 默认值 |

```mermaid
graph TB
    subgraph "调用方"
        Server["server.py<br/>转发 chat(sid, req)"]
        ManagerMachine["ManagerMachine.answer"]
    end

    subgraph "Agent 层"
        Runner["AgentRunner<br/>run_turn / _run_turns"]
        App["create_action_agent<br/>StateGraph: agent ↔ tools"]
    end

    subgraph "LLM 适配层"
        Reasoning["ReasoningChatOpenAI<br/>_convert_chunk_to_generation_chunk"]
        Config["llm_config.get_llm_config"]
    end

    subgraph "工具层"
        AllTools["tools.ALL_TOOLS"]
        MemoryStore["memory_store.store/search/delete"]
    end

    subgraph "持久化"
        Lance["lance / pyarrow<br/>memory_store/*.lance"]
        Embedding["embedding 服务<br/>/v1/embeddings"]
    end

    Server --> ManagerMachine
    ManagerMachine --> Runner
    Runner --> App
    App --> Reasoning
    App --> AllTools
    Reasoning --> Config
    AllTools --> MemoryStore
    MemoryStore --> Lance
    MemoryStore --> Embedding
```

**图表来源**
- [action_agent.py:61-120](file://action_agent.py#L61-L120)
- [action_agent.py:846-900](file://action_agent.py#L846-L900)
- [tools.py:725-748](file://tools.py#L725-L748)
- [memory_store.py:200-292](file://memory_store.py#L200-L292)
- [llm_config.py:40-120](file://llm_config.py#L40-L120)

**节来源**
- [action_agent.py:1-60](file://action_agent.py#L1-L60)
- [tools.py:1-30](file://tools.py#L1-L30)

## 核心组件

### ReasoningChatOpenAI —— 思考流的唯一出口

`ReasoningChatOpenAI` 继承 `langchain_openai.ChatOpenAI`，仅覆写一个方法 `_convert_chunk_to_generation_chunk`。它先调用父类的标准转换逻辑生成 `generation`，然后从返回的 `chunk` 中取出 `choices[0].delta.reasoning_content`（或 `reasoning` 备选键），如果是一个非空字符串，就写入 `generation.message.additional_kwargs['reasoning_content']`。

关键点：

- 当后端没有回传该字段时，行为与原生完全一致，零副作用。
- 写入的是 `additional_kwargs`，而非覆盖 `content`，保证原有文本流不受影响。
- 外部包抛异常一律吞掉（`try/except` 包裹整个解析块），避免因第三方实现差异导致主流程中断。

### Token 估算器 —— 无 usage 时的兜底

`_estimate_tokens_from_text` 区分中日文字符（`\u4e00`–`\u9fff` 范围内）与普通字符，分别用 1.5 和 3.0 做压缩率换算，结果至少为 1。配套经验常数：

| 常量 | 含义 | 取值 |
| --- | --- | --- |
| `TOKENS_PER_IMAGE` | 一张图片按固定 token 计 | 300 |
| `TOKENS_PER_MESSAGE` | 角色标记、分隔符等结构开销 | 8 |

`estimate_tokens_from_messages` 遍历消息，累计"文本估算 + 图片固定开销 + 每条消息的结构开销 + tool_calls JSON + tools schema"，避免只数用户一句话导致严重低估。`_flatten_prompts`、`_tools_from_kwargs`、`_is_stream_usage_error` 是辅助函数，分别归一化提示词形状、从 invocation_params 取 tools、以及识别"后端拒绝 `stream_options.include_usage`"的错误。

**节来源**
- [action_agent.py:61-120](file://action_agent.py#L61-L120)
- [action_agent.py:130-220](file://action_agent.py#L130-L220)

### AgentRunner —— 会话状态机

`AgentRunner` 持有会话级状态，核心字段如下：

| 属性 | 类型 | 含义 |
| --- | --- | --- |
| `messages` | list | 当前对话历史 |
| `busy` | bool | 防止同会话并发重复提交 |
| `stop_event` | `threading.Event` | 全局停止信号 |
| `zwcad_bindings` | list | 本轮会话绑定的 ZWCAD 文档（最多 3 个） |
| `shared_context` | dict | 跨轮次的共享上下文 |
| `_app` | StateGraph | 已编译的 langgraph 应用 |

状态机的状态语义：

- `state='idle'`：未在处理请求（`busy=False`）。
- `state='running'`：`run_turn` 已占用锁，正在跑一轮。
- `state='stopping'`：`stop()` 已被调用，`stop_event.set()`。
- `state='stopped'`：`_run_turns` 检测到停止信号并已上报 `stopped` 事件，返回 `"stopped"`。

**熔断与上限**

- `TOOL_FAILURE_LIMIT = 20`：同一工具连续失败达到阈值后，`get_active_tools()` 不再把它加入可见工具列表；成功一次即移除计数。
- `MAX_AGENT_TURNS = 50`：langgraph 状态图的最大轮次保护。
- `MAX_TURNS = 30`：外层循环的保护，配合 `MAX_AGENT_TURNS`。

**UserStopException 传播路径**

`UserStopException` 定义于同一文件。它在多处被抛出/捕获：

- `call_model` 中：迭代前检查、迭代中 break 后关闭 stream 再抛出、`finally` 收尾处。
- `_execute_tool_node`：检测 `stop_event` 后取消未来任务并抛出。
- `_run_turns`：捕获后上报 `stopped` 事件并返回 `"stopped"`。
- `run_turn`：捕获后回滚本轮追加的消息，上报 error 事件并返回 `[ERROR] ...`。

**节来源**
- [action_agent.py:35-45](file://action_agent.py#L35-L45)
- [action_agent.py:73-78](file://action_agent.py#L73-L78)
- [action_agent.py:422-430](file://action_agent.py#L422-L430)
- [action_agent.py:843-1097](file://action_agent.py#L843-L1097)

## 架构总览

下面的时序图展示 `run_turn` 的一次完整调用：从进入、构造 Agent、首次 LLM 调用、进入工具循环，到统计用量与收尾。

```mermaid
sequenceDiagram
    participant Caller as "调用方<br/>chat / ManagerMachine"
    participant Runner as "AgentRunner"
    participant Graph as "create_action_agent<br/>StateGraph"
    participant Node as "call_model / run_tools"
    participant LLM as "ReasoningChatOpenAI"
    participant Tool as "ALL_TOOLS"
    participant Mem as "memory_store"

    Caller->>Runner: run_turn(user_input)
    Runner->>Runner: busy=True, stop_event.clear()
    Runner->>Runner: bind_zwcad_bindings_for_thread()
    Runner->>Graph: invoke(messages)
    Graph->>Node: call_model(首轮)
    Node->>LLM: chain.stream({messages})
    LLM-->>Node: chunk.delta.reasoning_content
    Node->>Node: emit("reasoning") / emit("thinking")
    LLM-->>Node: chunk.content
    Node->>Node: emit("thinking", content)
    Node-->>Graph: messages + tool_calls?
    Graph->>Node: run_tools（有 tool_calls）
    Node->>Tool: ToolNode.invoke
    Tool->>Mem: memory_search / memory_store
    Mem-->>Tool: str 结果
    Tool-->>Node: tool_result 消息
    Graph->>Node: call_model（再次）
    Node-->>Graph: 无 tool_calls → __end__
    Graph-->>Runner: 最终 messages
    Runner->>Runner: 汇总 usage / get_last_saved_file
    Runner-->>Caller: final_answer + downloads
```

**图表来源**
- [action_agent.py:896-945](file://action_agent.py#L896-L945)
- [action_agent.py:580-793](file://action_agent.py#L580-L793)
- [tools.py:707-748](file://tools.py#L707-L748)
- [memory_store.py:200-292](file://memory_store.py#L200-L292)

## 详细组件分析

### 思考流还原：ReasoningChatOpenAI 与 ThinkingCallbackHandler

思考流的读取分为两步：

1. **解码阶段**：`ReasoningChatOpenAI._convert_chunk_to_generation_chunk` 在 `chunk` → `generation` 的转换点上抓取 `delta.reasoning_content`，写入 `additional_kwargs`。这一步发生在语言模型侧，早于 LangChain 回调。

2. **分发阶段**：`ThinkingCallbackHandler.on_llm_new_token` 每次收到 token 时，从 `kwargs["chunk"].message.additional_kwargs` 中取出 `reasoning_content`。若存在，追加到 `_accumulated_reasoning` 并通过 `emit("reasoning", ...)` 单独推送给前端；随后再把普通 token 通过 `emit("thinking", ...)` 推送正文。

这样就实现了"思考流"与"正文流"两条独立通道，前端可分别渲染，而不需要模型自己在正文里写 `<think>` 标签。

```mermaid
flowchart TD
    Start(["chunk 到达"]) --> Parent["调用父类 _convert_chunk_to_generation_chunk"]
    Parent --> HasGen{"generation 为空?"}
    HasGen -->|是| ReturnNone["直接返回 None"]
    HasGen -->|否| Extract["extract choices[0].delta"]
    Extract --> ReasoningKey{"有 reasoning_content<br/>或 reasoning?"}
    ReasoningKey -->|否| ReturnGen["返回 generation"]
    ReasoningKey -->|是| SetArg["写入 message.<br/>additional_kwargs['reasoning_content']"]
    SetArg --> ReturnGen
    ReturnGen --> Callback["ThinkingCallbackHandler<br/>on_llm_new_token"]
    Callback --> Split{"additional_kwargs<br/>有 reasoning_content?"}
    Split -->|是| EmitReason["emit('reasoning')"]
    Split -->|否| EmitText["emit('thinking', content)"]
    EmitReason --> End(["结束"])
    EmitText --> End
```

**图表来源**
- [action_agent.py:61-92](file://action_agent.py#L61-L92)
- [action_agent.py:580-630](file://action_agent.py#L580-L630)

**节来源**
- [action_agent.py:61-92](file://action_agent.py#L61-L92)
- [action_agent.py:580-630](file://action_agent.py#L580-L630)

### AgentRunner 状态机与运行循环

`AgentRunner` 的状态流转如下：

```mermaid
stateDiagram-v2
    [*] --> Idle : 初始化 busy=False
    Idle --> Running : run_turn() busy=True
    Running --> Stopping : stop_event.set()
    Running --> Stopped : _run_turns 检测到停止并上报 stopped
    Running --> Idle : 正常结束 finally busy=False
    Stopping --> Stopped : 已上报 stopped
    Stopped --> Idle : reset 后可复用
```

- `run_turn` 是对外入口：清停信号、记录消息快照、拼接技能/名词目录、`bind_session_for_thread`、按需重建 `_app`，最后调 `_run_turns`。
- `_run_turns` 循环最多 `MAX_TURNS` 次，每次调用 `self._app.invoke`；若中间抛出 `UserStopException` 则上报 `stopped` 并返回 `"stopped"`。
- `call_model` 使用 `chain.stream` 而非 `invoke`，因此可以在检测到停止时 break 循环并 `stream.close()`，真正关闭 HTTP 连接让服务端停发 token。
- 若后端不支持 `stream_options.include_usage`（`_is_stream_usage_error` 命中），会关闭 `stream_usage` 并重试一次，统计退回估算模式。

**节来源**
- [action_agent.py:896-1097](file://action_agent.py#L896-L1097)
- [action_agent.py:580-793](file://action_agent.py#L580-L793)

### 工具注册表 ALL_TOOLS 与命名空间

`tools.py` 暴露两类内容：

1. **会话/线程工具（非 @tool）**：`bind_session_for_thread`、`set_current_session`、`get_uploads_dir`、`get_outputs_dir`、`set_context`、`bind_zwcad_bindings_for_thread`、`get_zwcad_bindings`、`get_last_saved_file`、`reset_last_saved_file`。

2. **LLM 可见工具（@tool 装饰）**：统一注册到 `ALL_TOOLS` 列表，供 `create_action_agent` 中的 `ToolNode(list(ALL_TOOLS) + list(zxcad_tools))` 使用。

`ALL_TOOLS` 包含的工具可分为以下命名空间：

| 命名空间 | 工具 | 用途 |
| --- | --- | --- |
| 绘图 | `init_drawing` / `load_drawing` / `draw_line` / `create_circle` / `draw_arc` / `draw_regular_polygon` / `draw_regular_star` / `draw_pinwheel` / `save_drawing` | 基于 ezdxf 生成 DXF |
| 文件交付 | `write` / `present` / `analyze_drawing` | 写出 HTML/脚本并声明下载 |
| 查询 | `lookup_noun` / `calculate_distance` / `calculate_angle` / `compare_values` | 术语与几何计算 |
| 上传 | `list_uploads` / `read_uploaded_image` | 浏览并读取用户上传的图片 |
| 记忆 | `memory_store` / `memory_search` / `memory_delete` | 封装 memory_store 的公开接口 |

### ZWCAD 绑定与线程隔离

ZWCAD 联动要求"按当前线程取目录"，因为任务可以并发运行，挂起的任务在线程里等检查点。实现方式有三层：

- `_session_local = threading.local()`：会话目录。
- `_zwcad_local = threading.local()` + ContextVar `_zwcad_bindings_var`：ZWCAD 绑定既走线程局部变量，也走 `ContextVar`。原因是 `zwcad_*` 工具是协程，会被投到 MCP 专用事件循环线程上执行，此时线程局部变量丢失，但 `contextvars` 在创建 Task 时会从调用方线程复制。

`bind_zwcad_bindings_for_thread(bindings)` 负责校验并写入这两处；`get_zwcad_bindings()` 的查找顺序是"线程局部 > ContextVar > 全局默认"，其中"空列表"也能盖住全局默认——这意味着某个线程被显式设置为"不联动"。

`normalize_zwcad_bindings` 做数量与去重校验，最多 `MAX_ZWCAD_BINDINGS = 3` 个；`full_name/document/name` 多个字段统一归一化。

`get_last_saved_file()` / `reset_last_saved_file()` 维护 `_last_saved_file` 单例（文件名），`save_drawing` 中更新它，`run_turn` 在收尾时读取并拼入 `downloads`。

**节来源**
- [tools.py:1-40](file://tools.py#L1-L40)
- [tools.py:105-190](file://tools.py#L105-L190)
- [tools.py:201-245](file://tools.py#L201-L245)
- [tools.py:725-748](file://tools.py#L725-L748)

### 长期记忆 memory_store：懒加载与异常降级

`memory_store.py` 的公开契约只有一条：**永不向调用方抛出异常打断对话轮次**。所有公开函数返回 `str`（或 `list[str]`），内部失败折成人话字符串。

关键设计：

- **懒加载**：模块级变量 `_lance = None`，`_require_lance()` 首次访问时才 `import lance`；`_open_table()` 内部才 `import pyarrow`。因此 import 本模块没有任何网络和磁盘副作用。
- **Import 错误区分**：`_import_failure(mod, e)` 区分 `ModuleNotFoundError`（真的没装）与导入期 ImportError（原生 DLL 版本叠了），给出不同的安装/修复建议。
- **配置逐字段三级优先级**：settings.json 的 `memory` 段 > 环境变量 `MEMORY_EMBED_BASE_URL`/`MEMORY_EMBED_MODEL`/`MEMORY_EMBED_API_KEY` > 内置默认。`_embed_cfg()` 每次调用都重新读文件，设置界面保存后立即生效。
- **相似度阈值自定义**：`TOP_N`、`THRESHOLD`、`DELETE_THRESHOLD` 都可环境变量覆盖，注释说明了为什么本项目采用 0.60 而不是英文场景默认的 0.25。

异常处理矩阵：

| 场景 | 表现 | 返回值 |
| --- | --- | --- |
| embedding 服务不可用 | `_embed` 抛 `MemoryUnavailable` | `store`/`delete` 返回 `"长期记忆暂不可用：..."`；`search` 返回带备注的"没有找到相关的长期记忆" |
| table 打不开 | `_open_table` 抛 `MemoryUnavailable` | 同上 |
| table 不存在 | 自动建空表 | `"长期记忆是空的。"` |
| 表文件被换 / 维度不匹配 | `_cosine` 返回 0.0 | `"没有找到相关的长期记忆。"` |
| 查询为空 | `_search_detail` 直接返回 | `"empty-query"` 分支 → 一般人类提示 |

`store` 向量化后追加一行 `{id, text, vector, created_at}`；`search` 做余弦排序并按 `TOP_N` / `THRESHOLD` 截断；`delete` 找最高相似度的行，超过 `DELETE_THRESHOLD` 才删除；`list_memories` 按时间正序列出全部条目。

**节来源**
- [memory_store.py:1-200](file://memory_store.py#L1-L200)
- [memory_store.py:200-292](file://memory_store.py#L200-L292)
- [tools.py:707-724](file://tools.py#L707-L724)

### 配置中心 llm_config

`llm_config.py` 提供两级配置：

- `get_llm_config()`：`base_url` / `model` / `api_key` / `temperature` / `max_tokens` / `timeout` / `stream_usage` / `thinking` 八项，逐字段按 settings.json > 环境变量 > 内置默认合并，并把数值字段做类型兜底（坏值不改整体链路，只回退默认）。
- `get_memory_config()`：`base_url` / `model` / `api_key` 三项，用于 embedding 服务。
- `effective_config_masked()` / `effective_config_with_sources()`：分别用于设置界面的脱敏回显与"来源标注"可视化。
- `save_llm_settings(patch)`：只允许白名单字段，写入本机覆盖（模板文件不变），从而保留多 LLM 角色配置不被清空。

`_as_bool()` 支持多种写法（`0/false/no/off/n/否/关` 与 `1/true/yes/on/y/是/开`）。

**节来源**
- [llm_config.py:1-200](file://llm_config.py#L1-L200)

## 依赖关系分析

```mermaid
graph LR
    AgentRunner["AgentRunner"] --> CreateActionAgent["create_action_agent"]
    CreateActionAgent --> Reasoning["ReasoningChatOpenAI"]
    CreateActionAgent --> ToolNode["ToolNode(ALL_TOOLS)"]
    CreateActionAgent --> McpTools["mcp_tools (可选)"]
    Reasoning --> LlmConfig["llm_config.get_llm_config"]
    ToolNode --> ToolsPy["tools.py<br/>@tool 函数"]
    ToolsPy --> MemoryStore["memory_store<br/>store/search/delete"]
    MemoryStore --> PyArrow["pyarrow/lance (懒加载)"]
    MemoryStore --> Httpx["httpx (embedding 服务)"]
    CreateActionAgent --> Langgraph["langgraph StateGraph"]
    CreateActionAgent --> Langchain["langchain_openai ChatOpenAI"]
```

**图表来源**
- [action_agent.py:1-30](file://action_agent.py#L1-L30)
- [action_agent.py:61-120](file://action_agent.py#L61-L120)
- [tools.py:725-748](file://tools.py#L725-L748)
- [memory_store.py:1-50](file://memory_store.py#L1-L50)
- [llm_config.py:40-120](file://llm_config.py#L40-L120)

**节来源**
- [action_agent.py:1-30](file://action_agent.py#L1-L30)
- [tools.py:725-748](file://tools.py#L725-L748)
- [memory_store.py:1-50](file://memory_store.py#L1-L50)

## 性能考量

本节给出通用指导，不针对具体代码行。

- **Token 估算开销**：`estimate_tokens_from_messages` 会对每条消息做 UTF-8 遍历判断 CJK 区间，同时可能 `json.dumps` tool_calls 与 tools schema。在大历史或大量工具 schema 的场景下会有一定开销，但只在流开始时算一次（`_begin`），不会每 token 重复计算。
- **嵌入服务超时**：`EMBED_TIMEOUT` 默认 120 秒，`_embed_cfg()` 每次读取，可通过环境变量调节。
- **流式 vs 估算**：`stream_usage` 开启时能拿到真实 prompt/completion tokens；关闭后回退到估算，前端会显示 `estimated=True` 提示，避免误导。
- **停止开销**：`stream.close()` 仅在检测到停止时调用，正常路径无额外消耗。
- **懒加载**：memory_store 的 `pyarrow`/`lance` import 推迟到第一次真正使用时，启动成本为零。

## 故障排查清单

### 思考流为空

**症状**：模型确实输出了推理内容，但前端收不到 `reasoning` 事件，或者只有正文。

**排查步骤**

1. 确认后端返回的 delta 中是否含有 `reasoning_content`（LM Studio / vLLM / llama.cpp 均支持）。如果后端回的是其他字段名（例如 `reasoning`），代码里已有备选键 `delta.get("reasoning_content") or delta.get("reasoning")`。
2. 确认 `ThinkingCallbackHandler.on_llm_new_token` 能从 `kwargs["chunk"].message.additional_kwargs` 读到内容。若为 `None` 或字段名拼错，会静默回到 `reasoning = ""`。
3. 确认 `emit` 不是 `None`。`run_turn` 中 `if self._app is None or self._last_emit != emit` 才会重建 app；如果 emit 函数对象变化但未触发重建，旧 handler 不会收到新事件。
4. 如果模型本身未启用 thinking（`thinking=False`），后端不会产出该字段；这是预期行为。

**节来源**
- [action_agent.py:61-92](file://action_agent.py#L61-L92)
- [action_agent.py:580-630](file://action_agent.py#L580-L630)

### 工具链报错

**症状**：某工具反复返回 `Error: ...`，模型一直尝试重试。

**排查步骤**

1. 观察 `run_tools` 的输出事件 `tool_result`，其 `error` 字段是否为 `True`（由 `_is_failure_result` 判定：以 `Error` 开头或含 `Warning:`）。
2. 连续失败达到 `TOOL_FAILURE_LIMIT = 20` 后该工具会从可见列表中移出。可检查是否因误判失败导致工具被过早隐藏。
3. 如果是异步工具（如 zxcad_*），`_execute_tool_node` 会把调用投递到 MCP 事件循环线程；若 `mcp_tools` 导入失败，会直接抛 `RuntimeError("ZWCAD 工具不可用：...")`。
4. `call_model` 中若后端报 `_is_stream_usage_error` 错误，会自动关闭 `stream_usage` 并重试一次；查看控制台是否有 `[ActionAgent] 后端不支持 stream_usage...` 提示。

**节来源**
- [action_agent.py:786-840](file://action_agent.py#L786-L840)
- [action_agent.py:200-225](file://action_agent.py#L200-L225)

### embedding 离线降级

**症状**：`memory_search` 总是返回"没有找到相关的长期记忆"，但用户明明存过。

**排查步骤**

1. 看返回值是否为"长期记忆暂不可用"，这表示 `MemoryUnavailable` 被捕获并转成了人话，而不是抛异常。
2. 检查 embedding 端点地址是否正确（`EMBED_BASE_URL`，默认 `http://127.0.0.1:1234/v1`），以及 `MEMORY_EMBED_TIMEOUT` 是否太短。
3. 若是导入报错：`MemoryUnavailable` 消息会明确区分"未安装"与"已装但 native lib 版本错位"，可按提示重装自洽的一份。
4. 确认 `CAD_AGENT_USER` 环境变量的变更会导致数据目录不同（`_table_path`），看起来像"记忆丢了"。
5. 检查 `MEMORY_TOP_N`、`MEMORY_THRESHOLD`（默认 0.60），若阈值过高会造成大量检索被过滤掉。

**节来源**
- [memory_store.py:1-200](file://memory_store.py#L1-L200)
- [memory_store.py:200-292](file://memory_store.py#L200-L292)

### token 估算不准

**症状**：前端 Prompt Tokens 一直显示 0，或输出 token 明显偏少。

**排查步骤**

1. 优先确认是否开启了 `stream_usage`。未开启时 `on_chat_model_end` 的 `_finalize` 会走估算路径，`last_usage_estimated` 中标记为估算，前端应显示 `estimated=true`。
2. 注意 `prompt_tokens` 的获取优先级：`response.llm_output.token_usage` → `generations[*].message.usage_metadata` → 推算。任何一个路径都需能正确读取字段名（`input_tokens` / `prompt_tokens` / `output_tokens` / `completion_tokens` / `total_tokens` / `cached_tokens`）。
3. 若后端完全不回 `usage`，`prompt_tokens` 会回退到 `_prompt_tokens_est`，即 `estimate_tokens_from_messages(prompt_messages, tools)` 的结果。如果 `prompt_messages` 为空或被 `_flatten_prompts` 归一化出问题，就会得到 0。
4. 图片计数：`_message_text_and_images` 对 `";base64,"` 的内容只计数 1 张图片、不计入文本长度；否则按每个部分 `TOKENS_PER_IMAGE=300` 加。多模态场景下估算偏差主要来自这张片的固定开销。
5. `calculate_angle` 等工具返回的 `args` JSON 也会被计入 prompt token，工具 schema 本身同样计入。

**节来源**
- [action_agent.py:130-220](file://action_agent.py#L130-L220)
- [action_agent.py:632-793](file://action_agent.py#L632-L793)

## 结论

这条对话 Agent 链路通过四个层次的协作完成任务：

- **LLM 适配层**：`ReasoningChatOpenAI` 在不改动原有转换逻辑的前提下，从 `delta.reasoning_content` 恢复思考流，是端到端"能看到思考过程"的唯一技术支撑。
- **Agent 运行时**：`AgentRunner` 以简单明确的布尔 + Event 实现 idle/running/stopping/stopped 四类状态，配合 `TOOL_FAILURE_LIMIT` 与 `MAX_AGENT_TURNS` 保证安全，通过 `UserStopException` 在回调层、迭代层、工具层统一向上冒泡。
- **工具层**：`ALL_TOOLS` 注册表 + `bind_zwcad_bindings_for_thread` 的线程/上下文双重隔离，让并发与会话目录互不干扰；`get_last_saved_file` / `reset_last_saved_file` 打通"上次保存的文件"到前端下载的链路。
- **记忆层**：`memory_store.py` 以懒加载 + 异常降级的严格契约，保证向量库缺失或 embedding 离线时永远不打断对话轮次，并把"真没有"和"坏了"区分开来。

以上各层都遵循"失败不抛异常、失败转人话"的原则，使主链路的鲁棒性高于单次工具调用的可靠性。