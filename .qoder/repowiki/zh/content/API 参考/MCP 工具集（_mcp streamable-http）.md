# MCP 工具集（/mcp streamable-http）

<cite>
**本文档引用的文件**
- [agent_mcp.py](file://agent_mcp.py)
- [zwcad_mcp_server.py](file://zwcad_mcp_server.py)
- [app_main.py](file://app_main.py)
- [server.py](file://server.py)
- [settings.json](file://settings.json)
- [settings.local.json.example](file://settings.local.json.example)
- [agent_api.py](file://agent_api.py)
- [tools.py](file://tools.py)
- [skills/task_mcp.md](file://skills/task_mcp.md)
- [tests/test_agent_api.py](file://tests/test_agent_api.py)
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

本层的职责是：把对外暴露的 `/api/agent/*` HTTP API 原样包装成一套 **MCP（Model Context Protocol）工具集合**，并通过 `fastmcp` 以 `streamable-http` 传输协议挂载到 `/mcp`。因此 HTTP 层与 MCP 层**不会漂移**——两套实现共享同一份处理函数，调用方看到的是同一段代码产生的结果。

鉴权方面，token 由 ASGI 中间件 `_token_capture` 从请求中抽取并写入 `contextvar`，**永不进入工具参数**，从而避免 token 被客户端记录进对话历史。可选的 `chat` 能力组通过动态导入加载，缺失时静默跳过。

DNS-rebinding 保护默认只放行 localhost/127.0.0.1/[::1] 的任意端口；跨机部署需配置 `agent_mcp_allowed_hosts` 白名单，`*` 通配会暴露公网风险，务必配合反代、TLS 和限流使用。

## 项目结构

MCP 相关入口与挂载集中在以下文件：

| 文件 | 职责 |
| --- | --- |
| [agent_mcp.py](file://agent_mcp.py) | MCP 层主体：工具注册、分组、构造降级、安全白名单、ASGI 鉴权桥接 |
| [app_main.py](file://app_main.py) | 统一入口：打印启动横幅、广播外部接入层信息 |
| [server.py](file://server.py) | FastAPI Web 服务宿主，导入即触发各层初始化 |
| [settings.json](file://settings.json) | 运行时配置（含 `agent_mcp_allowed_hosts`） |
| [settings.local.json.example](file://settings.local.json.example) | 本地覆盖示例 |
| [zwcad_mcp_server.py](file://zwcad_mcp_server.py) | ZWCAD 实时联动独立 MCP Server（stdio），供 Agent 侧优先走该链路 |

```mermaid
graph TB
    subgraph "主机进程"
        App["FastAPI 应用<br/>server.py"]
        AgentAPI["Agent HTTP API<br/>/api/agent/*"]
        MCPPy["agent_mcp.py<br/>build_mcp / mount / _token_capture"]
        GroupTask["task 能力组<br/>tool_group('task')"]
        GroupChat["chat 能力组<br/>agent_mcp_chat.py（可选）"]
        Hello["/api/agent/hello<br/>describe()"]
    end

    subgraph "MCP 客户端"
        Client["支持 headers 或 ?token= 的 MCP 客户端"]
    end

    Client -->|"streamable-http POST /mcp"| MCPPy
    MCPPy -->|"contextvar 注入 token/base_url"| AgentAPI
    MCPPy --> GroupTask
    MCPPy --> GroupChat
    AgentAPI --> Hello
    MCPPy -->|"mount /mcp"| App
```

**图示来源**
- [agent_mcp.py:283-406](file://agent_mcp.py#L283-L406)
- [app_main.py:60-92](file://app_main.py#L60-L92)

**章节来源**
- [agent_mcp.py:1-50](file://agent_mcp.py#L1-L50)
- [app_main.py:1-92](file://app_main.py#L1-L92)
- [server.py:1-80](file://server.py#L1-L80)

## 核心组件

### 鉴权与上下文传递

token 的解析优先级为：**请求头 `x-agent-token` 优先**，其次 **`Authorization: Bearer`**，最后退化为查询串 `?token=`。解析出的值写入两个 `contextvar`：

- `_TOKEN`：当前调用的 token 值
- `_BASE`：回环 base_url（形如 `http://<Host>/`，默认 `http://127.0.0.1:8321/`）

随后 `_run()` 把 HTTP 层的处理函数作为闭包调用，并把合成的 `_Req`（仅携带 `headers={"x-agent-token": ...}` 与 `base_url`）交给处理函数，使其对 HTTP 层而言“像一次真正的 HTTP 请求”。

异常统一折成结构化 JSON：HTTP 层的 `HTTPException` 取 `status_code`/`detail` 拼成 `{"error": "http_<code>", "detail": ...}`，其它异常取 `type(e).__name__` + 截断至 300 字符的 `str(e)`。这与 `mcp_tools.py` 的失败约定一致。

**章节来源**
- [agent_mcp.py:42-63](file://agent_mcp.py#L42-L63)
- [agent_mcp.py:357-395](file://agent_mcp.py#L357-L395)

### 能力组与描述

`@tool_group("task")` 装饰器把注册函数登记到 `GROUPS`（`OrderedDict`）。`describe()` 输出 `mounted`、`path`、`transport`、`server_name`、`groups`、`tools` 与 `instructions`，供 `/api/agent/hello` 使用。

**章节来源**
- [agent_mcp.py:64-82](file://agent_mcp.py#L64-L82)
- [agent_mcp.py:341-355](file://agent_mcp.py#L341-L355)

### 构造降级与生命周期桥接

`build_mcp()` 尝试三种构造参数组合降级：先带 `stateless_http=True` 再带不带该关键字，都不成功则退化为空参；同时还会带上 `transport_security` 对象（若可用）。每个构造失败都 `except TypeError` 继续试下一条。

生命周期方面，`mount_mcp_into()` 用 `combined` 的 asynccontextmanager 把父应用的 `lifespan_context` 与子应用 `sub.router.lifespan_context` 串联起来——这是必需的，因为 MCP 的会话管理器必须在 lifespan 里起任务组，否则连接建立后所有请求都会永久挂起。

**章节来源**
- [agent_mcp.py:283-314](file://agent_mcp.py#L283-L314)
- [agent_mcp.py:396-406](file://agent_mcp.py#L396-L406)

## 架构总览

下图展示一次 MCP 工具调用的完整调用链：从流式 HTTP 请求到达，经 ASGI 中间件注入 token，再转发到 HTTP 处理函数，最后返回结构化结果。

```mermaid
sequenceDiagram
    participant C as "MCP 客户端"
    participant S as "Starlette/FastAPI"
    participant T as "_token_capture"
    participant H as "agent_api 处理函数"
    participant E as "业务后端（tasks/settings）"

    C->>S: "POST /mcp {method: 'tools/list' / 'session/request'}"
    S->>T: "调用中间件包装后的 ASGI"
    T->>T: "读 x-agent-token / Authorization / ?token="
    T->>T: "设置 _TOKEN 与 _BASE contextvar"
    T->>S: "透传给子应用 streamable_http_app()"
    S->>H: "根据 tool name 路由到 agent_api.<fn>"
    H->>E: "读取任务清单/会话状态"
    E-->>H: "JSON 数据"
    H-->>S: "dict 或 raise HTTPException"
    S->>T: "finally 重置 contextvar"
    T-->>C: "{result|{error,detail}}"
```

**图示来源**
- [agent_mcp.py:357-406](file://agent_mcp.py#L357-L406)
- [app_main.py:60-92](file://app_main.py#L60-L92)

## 详细组件分析

### task 能力组工具清单

当前只有 `task` 组，由 `@tool_group("task")` 注册，共 17 个工具。下表汇总名称、签名、返回值关键字段、token 级别与调用示例要点。

#### 能力自述与清单

| 工具名 | 参数签名 | 返回值关键字段 | token 级别 | 调用示例与约定 |
| --- | --- | --- | --- | --- |
| `list_capabilities` | 无 | 见 `hello` 输出：`mounted`、`path`、`transport`、`server_name`、`groups`、`tools`、`instructions` | 无需 token | 第一步就调它，读取挂载情况与能力组列表 |
| `list_catalog` | 无（内部合成 request） | `id`、`title`、`steps`、`deliveries`、`quota` 等任务清单字段 | read | `call("list_catalog")`，挑中后用 `task_manifest` 看详情 |
| `task_manifest` | `task_id: str` | `contract`、`flow.steps`、`form_module`、`deliveries`、问答/命令行标注 | read | `call("task_manifest", {"task_id": "<id>"})` |
| `list_sessions` | `limit: int=50`, `task: str=""` | 会话数组，每项含 `session_id`、`task_id`、`status`、`created_at` 等 | read | `call("list_sessions", {"limit": 50, "task": ""})` |
| `list_tasks` | 无（内部合成 request） | 在跑/挂起的任务：状态、待答闸门、token 用量 | read | `call("list_tasks")` |

**章节来源**
- [agent_mcp.py:90-140](file://agent_mcp.py#L90-L140)

#### 会话与事件流

| 工具名 | 参数签名 | 返回值关键字段 | token 级别 | 调用示例与约定 |
| --- | --- | --- | --- | --- |
| `task_state` | `sid: str` | 结构化状态：步骤、判据摘要、交付物、试算统计 | read | `call("task_state", {"sid": "<id>"})` |
| `task_events` | `sid: str`, `since: int=0`, `wait: float=0.0`, `limit: int=400` | 增量事件数组（心跳、每轮小结、影响区域、代答留痕），自行存 `next` 当下次游标 | read | `call("task_events", {"sid": "<id>", "since": 0, "limit": 400})` |
| `task_console` | `sid: str`, `since: int=-1`, `tail: int=200` | 命令行面板原文（生成链 stdout、`[batch] 收到 N 个候选`） | read | `call("task_console", {"sid": "<id>", "tail": 200})` |

**章节来源**
- [agent_mcp.py:140-155](file://agent_mcp.py#L140-L155)

#### 闸门与会话产物

| 工具名 | 参数签名 | 返回值关键字段 | token 级别 | 调用示例与约定 |
| --- | --- | --- | --- | --- |
| `task_gate` | `sid: str` | 问题文本、形态、`options[{value,label}]`、表单字段键 | read | `call("task_gate", {"sid": "<id>"})`，照其返回作答 |
| `list_artifacts` | `sid: str` | 产物清单：`path` 相对会话目录，后续传 `fetch_artifact` | read | `call("list_artifacts", {"sid": "<id>"})` |
| `fetch_artifact` | `sid: str`, `path: str`, `as_text: int=0`, `max_mb: float=0` | base64 字符串（`b64`）或当 `as_text=1` 时 `content` 文本 | read | `call("fetch_artifact", {"sid": "<id>", "path": "<rel>", "max_mb": 0})`；越界返回 403 |

**章节来源**
- [agent_mcp.py:155-170](file://agent_mcp.py#L155-L170)

#### 会话创建与任务控制

| 工具名 | 参数签名 | 返回值关键字段 | token 级别 | 调用示例与约定 |
| --- | --- | --- | --- | --- |
| `create_session` | 无（内部合成 request） | `session_id` | 可操作 | `call("create_session")` 后立即用该 ID 启动任务 |
| `start_task` | `sid: str`, `task_id: str` | 任务启动结果；已被占用时 409，说明谁占着 | 可操作 | `call("start_task", {"sid": "<sid>", "task_id": "<id>"})` |
| `stop_task` | `sid: str` | 中止结果 | 可操作 | `call("stop_task", {"sid": "<sid>"})` |

**章节来源**
- [agent_mcp.py:170-185](file://agent_mcp.py#L170-L185)
- [agent_mcp.py:195-200](file://agent_mcp.py#L195-L200)

#### 输入上传与数据导入

| 工具名 | 参数签名 | 返回值关键字段 | token 级别 | 调用示例与约定 |
| --- | --- | --- | --- | --- |
| `upload_file` | `sid: str`, `path: str=""`, `name: str=""`, `b64: str=""` | 上传结果；服务端路径需 `agent_upload_roots` 白名单才放行，否则 403 | 可操作 | 远程端传 `name`+`b64`；本机 agent 可传绝对路径但需白名单 |
| `import_input_data` | `sid: str`, `filename: str` | 解析后的输入基底（保留表单上没有的键） | 可操作 | 先 `upload_file`，再 `call("import_input_data", {"sid": "<sid>", "filename": "<name>"})` |

**章节来源**
- [agent_mcp.py:170-200](file://agent_mcp.py#L170-L200)

#### 完整流程时序

下面这个时序图概括了典型的“列出 → 新建 → 启动 → 轮询事件 → 回答闸门 → 获取产物”的调用顺序，对应 `list_capabilities` 的 instructions 所述固定顺序。

```mermaid
sequenceDiagram
    participant A as "外部 Agent"
    participant MCP as "/mcp 层"
    participant API as "agent_api"
    participant Task as "任务后端"

    A->>MCP: "list_capabilities()"
    MCP-->>A: "capabilities（不含 token）"
    A->>MCP: "list_catalog()"
    MCP-->>A: "任务清单"
    A->>MCP: "task_manifest(task_id)"
    MCP-->>A: "说明书（不启动）"
    A->>MCP: "create_session()"
    MCP-->>A: "session_id"
    A->>MCP: "start_task(sid, task_id)"
    MCP-->>A: "已启动 / 409 被占"
    loop 轮询
        A->>MCP: "task_events(sid, since, wait)"
        MCP-->>A: "心跳 / 小结 / 影响区域"
    end
    A->>MCP: "task_gate(sid)"
    MCP-->>A: "问题与 options"
    A->>MCP: "answer_gate(sid, text, fields)"
    MCP-->>A: "已应答（标注🤖 外部 agent 代答）"
    A->>MCP: "list_artifacts(sid)"
    MCP-->>A: "产物 path 清单"
    A->>MCP: "fetch_artifact(sid, path)"
    MCP-->>A: "b64 / content"
```

**图示来源**
- [agent_mcp.py:82-200](file://agent_mcp.py#L82-L200)

### 构造降级与可选组加载

`build_mcp()` 的降级策略如下：

```mermaid
flowchart TD
    Start(["build_mcp()"]) --> TryFastMCP["尝试 from mcp.server.fastmcp import FastMCP"]
    TryFastMCP --> Ok{"导入成功?"}
    Ok -->|否| ReturnNone["返回 None（HTTP 层照常）"]
    Ok -->|是| GetSec["_transport_security() 取 DNS-rebinding 白名单"]
    GetSec --> BuildTries["构造 tries：<br/>带 stateless_http/streamable_http_path<br/>+ transport_security 变体"]
    BuildTries --> LoopForTry{"逐条尝试 _FastMPC(...)"}
    LoopForTry -->|TypeError| NextTry["换下一个参数组合"]
    LoopForTry -->|成功| RegGroups["遍历 GROUPS 依次 register(mcp)"]
    LoopForTry -->|全部失败| ReturnNone
    RegGroups --> OptGroup["_try_register_optional_groups(mcp)"]
    OptGroup --> Done(["返回 mcp 实例"])
    NextTry --> LoopForTry
```

**图示来源**
- [agent_mcp.py:283-314](file://agent_mcp.py#L283-L314)

`_try_register_optional_groups()` 通过 `importlib.import_module("agent_mcp_chat")` 加载可选 `chat` 组，要求导出 `register(mcp) -> int`；未找到文件直接返回，出错仅打日志不影响 `task` 组。

**章节来源**
- [agent_mcp.py:315-340](file://agent_mcp.py#L315-L340)

### 安全：DNS-rebinding 保护

`_transport_security()` 默认放行：`127.0.0.1:*`、`localhost:*`、`[::1]:*`、`[0:0:0:0:0:0:0:1]:*`。此外会从 `framework.config.merged()` 读取 `agent_mcp_allowed_hosts` 与 `agent_mcp_allowed_origins` 追加到白名单。

**关键约束**：不要把服务直挂公网然后写 `*`；这道校验存在的意义就是“别让浏览器里的网页驱动你本机的 agent”，真要公网请加反代、TLS、限流。

**章节来源**
- [agent_mcp.py:256-314](file://agent_mcp.py#L256-L314)
- [settings.json:51-55](file://settings.json#L51-L55)
- [settings.local.json.example:25](file://settings.local.json.example#L25)

### 挂载到宿主 FastAPI

`mount_mcp_into(app)` 会：

1. 保存原始 `app.router.lifespan_context`
2. 定义 `combined(a)` 先运行父应用 lifespan，再运行子应用 lifespan
3. 替换 `app.router.lifespan_context = combined`
4. `app.mount(MCP_PATH, _token_capture(sub))` 把 `_token_capture` 包裹的子应用挂载到 `/mcp`

**重要说明**：`streamable_http_path="/"` 是必须的——因为子应用自己默认挂在 `/mcp`，被 mount 到 `/mcp` 会变成 `/mcp/mcp`，症状是 `/mcp` 返回 307、`/mcp/` 返回 404，而客户端只报一个聚合异常看不出路径错误。

**章节来源**
- [agent_mcp.py:396-406](file://agent_mcp.py#L396-L406)

## 依赖关系分析

```mermaid
graph LR
    subgraph "宿主"
        AppMain["app_main.py<br/>uvicorn.run"]
        Server["server.py<br/>FastAPI app"]
    end

    subgraph "MCP 层"
        AgentMCP["agent_mcp.py<br/>build_mcp / describe / mount"]
        CapTask["task 能力组<br/>@tool_group('task')"]
        CapChat["chat 能力组<br/>agent_mcp_chat.py（可选）"]
    end

    subgraph "HTTP 层"
        AgentAPI["agent_api.py<br/>/api/agent/*"]
        Tools["tools.py<br/>catalog/sessions/tasks"]
    end

    subgraph "配置"
        Settings["settings.json"]
        Local["settings.local.json.example"]
    end

    AppMain --> Server
    Server --> AgentMCP
    AgentMCP --> CapTask
    AgentMCP --> CapChat
    AgentMCP --> AgentAPI
    AgentAPI --> Tools
    AgentMCP --> Settings
    Settings --> Local
    AgentMCP -->|"mount /mcp"| AppMain
```

**图示来源**
- [agent_mcp.py:283-406](file://agent_mcp.py#L283-L406)
- [app_main.py:60-92](file://app_main.py#L60-L92)
- [server.py:1-80](file://server.py#L1-L80)

**章节来源**
- [agent_mcp.py:1-50](file://agent_mcp.py#L1-L50)
- [agent_mcp.py:283-406](file://agent_mcp.py#L283-L406)

## 性能考量

- **零拷贝语义**：MCP 层不调任何额外逻辑，只转发调用，因此吞吐与延迟完全等同于直接打 `/api/agent/*`。
- **超时上限**：ZWCAD 侧有 `DEFAULT_TIMEOUT`（环境变量 `ZWCAD_MCP_TIMEOUT`，默认 90）与 `EXPORT_TIMEOUT`（`ZWCAD_MCP_EXPORT_TIMEOUT`，默认 180），由 `mcp_tools.py` 传入，MCP 层自身没有额外休眠。
- **批量产物读取**：`fetch_artifact` 默认上限 20MB，大图应先查看 `bytes` 再决定是否下载，避免把几十 MB 的 base64 灌进上下文。
- **连接复用**：`streamable-http` 的会话常驻在一条专用通道上，重复调用不会产生额外进程/线程开销。

[本节提供一般性指导，无需特定源码引用]

## 故障排查指南

### 已知问题与症状对照

| 现象 | 原因 | 解决办法 |
| --- | --- | --- |
| `421 Misdirected Request` / `Invalid Host header` | FastMCP DNS-rebinding 保护只放行 localhost | 在 `settings.json` 配 `agent_mcp_allowed_hosts`（例如 `["<你的IP>:*"]`），重启服务。这不是 token 问题 |
| 连接建立后所有请求永久挂起 | `lifespan_context` 未桥接，会话管理器任务组未拉起 | 已由 `mount_mcp_into()` 的 `combined` 桥接，确认使用了该挂载函数 |
| 工具注册失败导致整层不可用 | 某个能力组抛出异常 | 单组异常被捕获并打日志，其余组照常；检查 `[agent_mcp] 能力组 xxx 注册失败` 日志 |
| 远端连不上且报包成一坨的 exception group | `streamable_http_path` 未设为 `/`，出现 `/mcp/mcp` 错位 | 检查 `build_mcp()` 的 tries 列表是否生效 |
| MCP 无法初始化，但 HTTP 仍可用 | 未安装 `mcp` 包 | `describe().why_not` 会说明；HTTP 层不受影响 |

### 诊断手段

- 读 `list_capabilities` 或 `GET /api/agent/hello` 的 `mcp` 段：它会返回 `mounted`、`groups`、`tools` 数与 `why_not`。
- 启动横幅 `_mcp_banner()` 会打印同样的状态，便于快速判断。
- 测试用例中覆盖了白名单配置读取与 `TransportSecuritySettings` 字段兼容校验。

**章节来源**
- [agent_mcp.py:256-314](file://agent_mcp.py#L256-L314)
- [agent_mcp.py:341-355](file://agent_mcp.py#L341-L355)
- [agent_mcp.py:396-406](file://agent_mcp.py#L396-L406)
- [app_main.py:44-59](file://app_main.py#L44-L59)
- [settings.json:51-55](file://settings.json#L51-L55)
- [tests/test_agent_api.py:538-550](file://tests/test_agent_api.py#L538-L550)

## 结论

MCP 工具层通过“**把 `/api/agent/*` 的处理函数直接包成 MCP 工具**”这一设计，保证了 HTTP 层与 MCP 层的行为一致性，避免了双实现漂移。鉴权通过 `_token_capture` 的 `contextvar` 注入，token 永不进入工具参数；失败统一返回 `{"error": ..., "detail": ...}` 的结构化 JSON，便于调用方理解。

当前 `task` 能力组包含 17 个工具，覆盖“能力自述 → 任务清单 → 会话管理 → 事件轮询 → 闸门交互 → 产物获取”的完整链路。可选的 `chat` 组通过动态导入加载，不影响主链路健壮性。

安全方面，DNS-rebinding 默认仅放行本地回环地址，跨机部署必须显式配置 `agent_mcp_allowed_hosts`；严禁对公网直挂 `*`。`build_mcp()` 的参数降级与 `lifespan_context` 桥接已补齐 FastMCP 版本差异与连接挂起两类已知问题。

[本节为总结性内容，无需特定源码引用]