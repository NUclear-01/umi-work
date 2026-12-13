# 外部 Agent 接入层

<cite>
**本文档引用的文件**
- [agent_api.py](file://agent_api.py)
- [agent_mcp.py](file://agent_mcp.py)
- [server.py](file://server.py)
- [mcp_tools.py](file://mcp_tools.py)
- [devtools/agent_probe.py](file://devtools/agent_probe.py)
- [tests/test_agent_api.py](file://tests/test_agent_api.py)
- [README.md](file://README.md)
</cite>

## 目录

1. [协议选型与总览](#协议选型与总览)
2. [鉴权分层](#鉴权分层)
3. [HTTP REST 端点清单与规范](#http-rest-端点清单与规范)
4. [MCP 协议侧](#mcp-协议侧)
5. [代理转发模式（回环）](#代理转发模式回环)
6. [依赖关系分析](#依赖关系分析)
7. [客户端示例](#客户端示例)
8. [故障排查](#故障排查)
9. [安全注意事项](#安全注意事项)

## 协议选型与总览

同一份“能力面”以两种协议对外暴露：**HTTP REST** 与 **MCP**。

- HTTP：`/api/agent/*`，共 17 个端点，面向“脚本/调用方直接打 HTTP”的场景。
- MCP：`/mcp`（streamable-http），共 17 个工具，面向 MCP client 自动发现 + JSON-RPC 调用的场景。

**为什么用两份协议而不是单一份？** HTTP 是最广为人知的协议，接入成本最低；MCP 提供标准能力描述、分组注册和统一的错误约定，适合由另一个 agent 自动编排流程。两者通过**直接调用同一个处理函数**保持语义一致——如果行为出现差异，一定是代码没有走同一实现，因此测试里对这一条有断言检查。

**机读版自述入口**：`GET /api/agent/hello` **不需要 token、不返回任何业务数据**，只返回能力表、token 级别、端点清单与 MCP 挂载情况。这是别的外部 agent 的第一步，用来拿到后续所有地址与鉴权方式。

服务启动时通过 `mount_agent_api(app)` 统一挂载 HTTP 路由与 MCP，若 MCP 加载失败不会把 GUI 主服务拖垮。

```mermaid
graph TB
    Client["外部 Agent"] -->|"HTTP GET /api/agent/hello"| Hello["hello<br/>无 token<br/>能力表"]
    Client -->|"HTTP REST<br/>X-Agent-Token"| Endpoints["/api/agent/*<br/>17 个端点"]
    Client -->|"MCP streamable-http<br/>/mcp + token"| MCP["MCP 工具组<br/>task 组 17 个工具"]
    Hello --> MCPState["MCP_STATE<br/>mounted / groups / tools"]
    Endpoints --> Loopback["_loopback<br/>_loopback_post<br/>_loopback_file"]
    Loopback --> HostAPI["宿主 FastAPI /api/*"]
    MCP --> CallRun["_run() 直调 agent_api 处理函数"]
    CallRun --> Endpoints
```

**图表来源**
- [agent_api.py:552-627](file://agent_api.py#L552-L627)
- [agent_mcp.py:292-344](file://agent_mcp.py#L292-L344)

**本节来源**
- [README.md:15-27](file://README.md#L15-L27)
- [agent_api.py:1-20](file://agent_api.py#L1-L20)
- [agent_mcp.py:1-20](file://agent_mcp.py#L1-L20)

## 鉴权分层

鉴权在两个层面工作：HTTP 层靠请求头里的 token，MCP 层通过外层 ASGI 包装把 token 注入 contextvar，工具从那里取——**token 从不写入工具参数**，避免被客户端记录进对话历史。

### Token 来源优先级

| 顺序 | 来源 | 说明 |
|---|---|---|
| 1 | `agent_tokens.json` | 专用凭据文件（已 gitignore），优先 |
| 2 | `settings.json` 的 `agent_tokens` | 模板 + 本机覆盖，合并读取 |
| 3 | 环境变量 | `CAD_AGENT_READ_TOKEN` / `CAD_AGENT_ACT_TOKEN` |

配置按文件 mtime 热缓存，修改 token 无需重启服务。

### 校验函数 `need(request, act=False)`

`need` 决定能否访问某个端点：

| 情形 | 行为 |
|---|---|
| read 与 act 都为空 | 抛出 **503**，详情提示需要配 `agent_tokens` |
| 请求缺少 token | 抛出 **401**，提示应带 `X-Agent-Token` 或 `Authorization: Bearer` |
| 带 act token 且 `act=True` | 返回 `"act"` |
| 带 read token 但要求 `act=True` | 抛出 **403**，详情含“只读” |
| 其他 | 返回 `"read"` |

Token 从 `X-Agent-Token` 请求头取值，也兼容 `Authorization: Bearer <token>`。

```mermaid
flowchart TD
    Start(["need(request, act)"]) --> ReadTokens["读取 read / act 令牌"]
    ReadTokens --> HasAny{"read 或 act 至少有一个？"}
    HasAny -->|否| E503["抛 503：外部 agent 接口未启用"]
    HasAny -->|是| GetHead["取出 X-Agent-Token 或 Bearer"]
    GetHead --> GotTok{"有 token？"}
    GotTok -->|否| E401["抛 401：缺少 token"]
    GotTok -->|是| MatchAct{"是 act 令牌？"}
    MatchAct -->|是| ActOk["返回 'act'"]
    MatchAct -->|否| MatchRead{"是 read 令牌？"}
    MatchRead -->|否| E401b["抛 401：token 不对"]
    MatchRead -->|是| CheckAct{"要求 act=True？"}
    CheckAct -->|是| E403["抛 403：只读 token 不能执行此操作"]
    CheckAct -->|否| ReadOk["返回 'read'"]
```

**图表来源**
- [agent_api.py:55-110](file://agent_api.py#L55-L110)
- [agent_api.py:111-200](file://agent_api.py#L111-L200)

### 读 vs 写

- **只读端点**：`hello`、`catalog`、`catalog/{task_id}`、`sessions`、`tasks`、`session/{sid}/artifacts`、`session/{sid}/artifact`、`session/{sid}/state`、`session/{sid}/events`、`session/{sid}/console`、`session/{sid}/gate`。
- **可操作端点**：`POST /api/agent/session`、`task/{sid}/start`、`task/{sid}/answer`、`task/{sid}/upload`、`task/{sid}/input_data`、`task/{sid}/stop`。

此外还有 `mount_agent_api()`：把路由挂进宿主 app，同时尝试挂载 MCP；若 MCP 加载失败只记日志并更新 `why_not`，**绝不影响 GUI 主服务**。

**本节来源**
- [agent_api.py:55-110](file://agent_api.py#L55-L110)
- [agent_api.py:170-200](file://agent_api.py#L170-L200)
- [agent_api.py:800-811](file://agent_api.py#L800-L811)
- [tests/test_agent_api.py:162-200](file://tests/test_agent_api.py#L162-L200)

## HTTP REST 端点清单与规范

全部端点定义集中在一处 `CAPABILITIES` 列表，与真实路由一一核对；写操作全部转给宿主自己的 `/api/*`，不在接入层复制闸门应答逻辑。

| # | 方法 | URL | 鉴权 | 说明 |
|---|---|---|---|---|
| 1 | GET | `/api/agent/hello` | 无 | 能力表、MCP 挂载情况与本说明 |
| 2 | GET | `/api/agent/catalog` | read | 可跑任务清单 + 占用额度 |
| 3 | GET | `/api/agent/catalog/{task_id}` | read | 单条任务说明书 |
| 4 | GET | `/api/agent/sessions` | read | 会话列表（`limit`、`task`） |
| 5 | GET | `/api/agent/tasks` | read | 全部运行中任务概览 |
| 6 | GET | `/api/agent/session/{sid}/artifacts` | read | 产物清单 |
| 7 | GET | `/api/agent/session/{sid}/artifact` | read | 取一个产物内容 |
| 8 | GET | `/api/agent/session/{sid}/state` | read | 结构化状态 |
| 9 | GET | `/api/agent/session/{sid}/events` | read | 增量事件流 |
| 10 | GET | `/api/agent/session/{sid}/console` | read | 命令行面板原文 |
| 11 | GET | `/api/agent/session/{sid}/gate` | read | 当前待答闸门 |
| 12 | POST | `/api/agent/session` | act | 新建会话 |
| 13 | POST | `/api/agent/task/{sid}/start` | act | 启动任务 |
| 14 | POST | `/api/agent/task/{sid}/answer` | act | 回答闸门 |
| 15 | POST | `/api/agent/task/{sid}/upload` | act | 上传文件 |
| 16 | POST | `/api/agent/task/{sid}/input_data` | act | 解析输入参数文件 |
| 17 | POST | `/api/agent/task/{sid}/stop` | act | 中止任务 |

### hello

**方法**：GET  
**URL**：`/api/agent/hello`  
**鉴权**：无  
**请求体**：无  
**响应字段**：

| 字段 | 类型 | 含义 |
|---|---|---|
| `ok` | bool | 恒为真 |
| `service` | str | 服务名 |
| `enabled` | bool | read 与 act 是否至少有一个已配 |
| `levels.read` | bool | 只读令牌是否可用 |
| `levels.act` | bool | 可操作令牌是否可用 |
| `upload_by_path` | bool | `path` 分支默认开启（即 `agent_upload_roots` 非空） |
| `how_to_authenticate` | str | 鉴权方式说明 |
| `endpoints` | list | 完整能力清单 |
| `mcp` | dict | MCP 挂载状态（`mounted`、`path`、`transport`、`server_name`、`groups`、`tools`、可选 `why_not`） |
| `first_moves` | list | 建议的前几步动线 |
| `note` | str | 写操作会原样转给宿主 /api/* |

**错误码**：无（该端点永不因鉴权失败）。

**示例**：`curl http://127.0.0.1:8321/api/agent/hello`

**本节来源**
- [agent_api.py:552-627](file://agent_api.py#L552-L627)

### catalog

**方法**：GET  
**URL**：`/api/agent/catalog`  
**鉴权**：read  
**请求体**：无  
**响应字段**：

| 字段 | 类型 | 含义 |
|---|---|---|
| `tasks` | list | 每条含 `task_id`、`name`、`description`、`tags`、`variant`、`variant_of`、`workdir`、`has_form`、`steps`、`products`、`manifest_error` |
| `read_next` | str | 提示如何看某条任务的说明书 |
| `load_errors` | list | 某个任务包加载失败的错误信息 |
| `occupancy.max_suspended` | int | 允许挂起的最大任务数 |
| `occupancy.now` | int | 当前挂起数量 |

**注意**：`step` 数的 `interactive` 字段表示“由模型驱动、**可能**问人”，不问不问只有运行时 gate 说了算。

**错误码**：

| 状态码 | 含义 |
|---|---|
| 503 | 未配 token |
| 401 | 缺 token |

**本节来源**
- [agent_api.py:629-693](file://agent_api.py#L629-L693)

### catalog\{task_id}

**方法**：GET  
**URL**：`/api/agent/catalog/{task_id}`  
**鉴权**：read  
**请求体**：无  
**响应字段**：`task_id`、`name`、`description`、`tags`、`workdir`、`variant`、`form_module`、`steps[]`、`products[]`、`inputs_known`、`how_to_run`、`occupancy`、`manifest_error`。

**错误码**：

| 状态码 | 含义 |
|---|---|
| 404 | 该 task_id 不存在，错误详情附带可用的任务 id 前缀 |

**本节来源**
- [agent_api.py:695-721](file://agent_api.py#L695-L721)

### sessions

**方法**：GET  
**URL**：`/api/agent/sessions?limit=&task=`  
**鉴权**：read  
**参数**：

| 参数 | 类型 | 默认 | 含义 |
|---|---|---|---|
| `limit` | int | 50 | 最多返回行数，上限 200 |
| `task` | str | 空 | 按 task_id 过滤 |

**响应字段**：

| 字段 | 类型 | 含义 |
|---|---|---|
| `sessions` | list | 每条含 `session_id`、`title`、`task_id`、`status`、`updated_at`、`artifact_count` |
| `filter_task` | str/null | 本次过滤的 task_id |

**注意**：当列表为空时不抛错，返回空数组。

**错误码**：

| 状态码 | 含义 |
|---|---|
| 401 | 缺 token |
| 503 | 未配 token |

**本节来源**
- [agent_api.py:723-743](file://agent_api.py#L723-L743)

### tasks

**方法**：GET  
**URL**：`/api/agent/tasks`  
**鉴权**：read  
**请求体**：无  
**响应字段**：`runs[]`（复用宿主的 `task_view_state`）、`waiting[]`（status 为 waiting 的 sid 列表）。

**错误码**：同 `sessions`。

**本节来源**
- [agent_api.py:763-771](file://agent_api.py#L763-L771)

### artifacts

**方法**：GET  
**URL**：`/api/agent/session/{sid}/artifacts`  
**鉴权**：read  
**请求体**：无  
**响应字段**：

| 字段 | 类型 | 含义 |
|---|---|---|
| `sid` | str | 会话 id |
| `artifacts` | list | 每项含 `path`、`bytes`、`kind`、`mtime` |
| `root` | str | 相对父级的工作根路径（在白名单内时才返回） |
| `how_to_fetch` | str | 取值提示 URL |

`kind` 有三种：`deliverable`（右栏登记交付物）、`session`（会话根目录下文件）、`work`（`*_work` 中间文件，排除 uploads）。

**错误码**：404 时无此会话目录则 `artifacts` 为空并带 `note`。

**本节来源**
- [agent_api.py:120-168](file://agent_api.py#L120-L168)
- [agent_api.py:745-752](file://agent_api.py#L745-L752)

### artifact

**方法**：GET  
**URL**：`/api/agent/session/{sid}/artifact?path=<path>&text=1&max_mb=20`  
**鉴权**：read  
**参数**：

| 参数 | 类型 | 默认 | 含义 |
|---|---|---|---|
| `path` | str | 必填 | 会话目录下的**相对路径** |
| `text` | int | 0 | 为 1 时回 `content` 文本；二进制传 1 会 415 |
| `max_mb` | float | 20 | 体积上限 MB，可调到 ≤100 |

**响应字段**：`ok`、`sid`、`path`、`bytes`、`mtime`、`sha256`，以及 `b64`（默认）或 `content`（`text=1`）。

**三条硬性规则**：
1. 只能在会话目录内；绝对路径、`..`、越界软链一律 **403**。
2. 默认 20MB，超限 **413**。
3. `text=1` 遇到非 UTF-8 文件回 **415**。

**错误码**：

| 状态码 | 含义 |
|---|---|
| 400 | 未传或传了绝对路径 |
| 403 | 路径越出会话根 |
| 404 | 文件不存在 |
| 413 | 超出 `max_mb` |
| 415 | 非文本被当作文本请求 |

**本节来源**
- [agent_api.py:754-784](file://agent_api.py#L754-L784)

### state

**方法**：GET  
**URL**：`/api/agent/session/{sid}/state`  
**鉴权**：read  
**请求体**：无  
**响应字段**：`sid`、`title`、`kind`、`status`、`error`、`usage`、`finished_at`、`started_at`、`steps[]`、`verdict`、`gate`、`log_tail[-12]`、`rail[-6]`、`deliverables`、`layouts`、`trials`、可选 `live`（活 run 视图）。

**关键行为**：
- 有活 run 时用 `run.state_dict()`；否则回退磁盘 `session.json.task_state`。
- `gate` 字段使用机器友好视图（`field_keys`、`field_specs`）。
- 产物统一走 `_artifacts()`，不再硬编码任务命名。

**错误码**：无明确错误，会话不存在时状态为 `None` 的 `task_state`。

**本节来源**
- [agent_api.py:773-803](file://agent_api.py#L773-L803)

### events

**方法**：GET  
**URL**：`/api/agent/session/{sid}/events?since=0&wait=0&limit=400`  
**鉴权**：read  
**参数**：

| 参数 | 类型 | 默认 | 含义 |
|---|---|---|---|
| `since` | int | 0 | 游标，下次从该下标继续 |
| `wait` | float | 0 | 最长等待多少秒等新事件（上限 60） |
| `limit` | int | 400 | 最多返回条数 |

**响应字段**：`sid`、`status`、`next`、`events[]`、`gate`。

**语义**：内部用轮询（每 0.3 秒），不调 SSE；调用方只需存 `next` 下一次传 `since`。

**错误码**：会话无运行记录 → **404**。

**本节来源**
- [agent_api.py:805-823](file://agent_api.py#L805-L823)

### console

**方法**：GET  
**URL**：`/api/agent/session/{sid}/console?since=-1&tail=200`  
**鉴权**：read  
**参数**：

| 参数 | 类型 | 默认 | 含义 |
|---|---|---|---|
| `since` | int | -1 | 负数时取最后 tail 行；给定值时从那一下标往后 |
| `tail` | int | 200 | 回取的最大行数 |

**响应字段**：`sid`、`total`、`next`、`lines[]`。

**线程安全**：通过 `run.lock` 与宿主保持一致，不会读到半行。

**错误码**：无运行记录 → **404**。

**本节来源**
- [agent_api.py:825-836](file://agent_api.py#L825-L836)

### gate

**方法**：GET  
**URL**：`/api/agent/session/{sid}/gate`  
**鉴权**：read  
**请求体**：无  
**响应字段**：`sid`、`live`（bool）、`status`、`gate`。

**核心机制**：优先取活 run 上的 checkpoint；若无活 run 则回落到磁盘上的 `session.json.task_state.checkpoint`，这样历史/中断会话也能看到卡在哪个闸门上。

**gate 机器友好视图**：`cp_id`、`mode`、`prompt`、`step`、`step_label`、`default`、`options[{value,label}]`、`field_keys[]`、`field_specs[{key,label,type,default,hint}]`。

**错误码**：无运行记录 → **404**。

**本节来源**
- [agent_api.py:773-784](file://agent_api.py#L773-L784)
- [agent_api.py:838-853](file://agent_api.py#L838-L853)

### new_session

**方法**：POST  
**URL**：`/api/agent/session`  
**鉴权**：act  
**请求体**：`{}`（空对象）  
**响应**：直接透传宿主 `/api/session` 的结果。

**错误码**：透传给宿主，常见如 409 等。

**本节来源**
- [agent_api.py:855-859](file://agent_api.py#L855-L859)

### start

**方法**：POST  
**URL**：`/api/agent/task/{sid}/start`  
**鉴权**：act  
**请求体**：

| 字段 | 类型 | 含义 |
|---|---|---|
| `task_id` | str | 从 `catalog` 取的合法 id |

**响应**：透传宿主 `/api/task/{sid}/start` 的结果。

**前置校验**：若本会话已有未结束任务 → **409 "本会话已有未结束的任务"**。成功后会在时间线上留痕"外部 agent 启动任务"。

**本节来源**
- [agent_api.py:861-877](file://agent_api.py#L861-L877)

### answer

**方法**：POST  
**URL**：`/api/agent/task/{sid}/answer`  
**鉴权**：act  
**请求体**：

| 字段 | 类型 | 默认 | 含义 |
|---|---|---|---|
| `text` | str | 空 | choice/text 型答案 |
| `fields` | dict | null | 表单型答案 `{键:值}` |

**响应**：透传宿主 `/api/task/{sid}/respond`。

**重要行为**：先鉴权再查资源（顺序反了会变成拿 404 试探 sid）；成功时在界面标注"🤖 外部 agent 代答"。

**错误码**：会话无运行记录 → **404**。

**本节来源**
- [agent_api.py:879-888](file://agent_api.py#L879-L888)

### upload

**方法**：POST  
**URL**：`/api/agent/task/{sid}/upload`  
**鉴权**：act  
**请求体**：

| 字段 | 类型 | 默认 | 含义 |
|---|---|---|---|
| `name` | str | 空 | 落盘文件名（不提供则用 path 的名字） |
| `path` | str | 空 | 服务端本机绝对路径（本机 agent 最省事） |
| `b64` | str | 空 | 远程客户端上传内容的 base64 |

**两条路**：
- `path`：先在 `agent_upload_roots` 白名单校验，再判文件存在，然后读取。
- `b64`：直接 base64 解码。
- 都不传 → **400 "要 path 或 b64，二选一"**。

**体积上限**：读取宿主 `MAX_UPLOAD_BYTES`（默认 50MB），超量 → **413**。

**错误码**：

| 状态码 | 含义 |
|---|---|
| 400 | 未传 path/b64、b64 解不开、本机文件不存在 |
| 403 | `path` 不在 `agent_upload_roots` 白名单内；或未配置白名单 |
| 413 | 超过上传大小上限 |

**本节来源**
- [agent_api.py:890-932](file://agent_api.py#L890-L932)
- [server.py:95](file://server.py#L95)

### input_data

**方法**：POST  
**URL**：`/api/agent/task/{sid}/input_data`  
**鉴权**：act  
**请求体**：

| 字段 | 类型 | 含义 |
|---|---|---|
| `filename` | str | 必须已在本次会话的 uploads/ 中 |

**响应**：透传宿主 `/api/task/{sid}/import_input_data`。

**错误码**：会话无运行记录 → **404**。

**本节来源**
- [agent_api.py:934-942](file://agent_api.py#L934-L942)

### stop

**方法**：POST  
**URL**：`/api/agent/task/{sid}/stop`  
**鉴权**：act  
**请求体**：`{}`  
**响应**：透传宿主 `/api/task/{sid}/stop`。

**行为**：成功后留下"外部 agent 请求中止任务"痕迹。

**错误码**：会话无运行记录 → **404**。

**本节来源**
- [agent_api.py:944-949](file://agent_api.py#L944-L949)

### mount_agent_api

**签名**：`mount_agent_api(app)`  
**作用**：
1. `app.include_router(router)` 挂载 `/api/agent` 前缀。
2. 尝试导入 `agent_mcp.describe` 与 `mount_mcp_into` 并挂载 MCP；异常仅记日志，同时把 `why_not` 写入 `MCP_STATE`。
3. 打印启动横幅：是否挂载了 MCP、只读与可操作 token 分别是否已配、整层是否暂时关闭。

**本节来源**
- [agent_api.py:800-811](file://agent_api.py#L800-L811)

## MCP 协议侧

### build_mcp

**返回值**：若 `mcp` 包缺失则返回 `None`（HTTP 层照常可用）。构造时逐个降级尝试不同关键字组合：`stateless_http=True`、`streamable_http_path="/"`、`transport_security=...`。

**关键点**：`streamable_http_path="/"` 是必须的——因为子应用本身挂在 `/mcp`，会被我 mount 成 `/mcp`，若不重置就会变成 `/mcp/mcp`，症状是 `/mcp` 返回 307、`/mcp/` 返回 404。

每个能力组注册失败只记日志，不拖累其余组。

**本节来源**
- [agent_mcp.py:345-381](file://agent_mcp.py#L345-L381)

### describe

**返回值**：`mounted`、`path`（固定 `/mcp`）、`transport`、`server_name`、`groups`、`tools`、`instructions`（`mounted=true` 时）或 `why_not`（`mounted=false` 时）。

**用途**：`/api/agent/hello` 的 `mcp` 段与启动横幅都来自这里，保证人机一致。

**本节来源**
- [agent_mcp.py:383-398](file://agent_mcp.py#L383-L398)

### register_task_tools

把任务模块的能力动态注册成一个 MCP 工具组，返回注册的工具个数。目前暴露的工具（共 17 个）：

| 工具名 | 对应 agent_api 函数 | 是否需要 act |
|---|---|---|
| `list_capabilities` | `hello` | 否 |
| `list_catalog` | `catalog` | read |
| `task_manifest` | `catalog_one` | read |
| `list_sessions` | `sessions` | read |
| `list_tasks` | `tasks` | read |
| `task_state` | `state` | read |
| `task_events` | `events` | read |
| `task_console` | `console` | read |
| `task_gate` | `gate` | read |
| `list_artifacts` | `artifacts` | read |
| `fetch_artifact` | `artifact` | read |
| `create_session` | `new_session` | act |
| `start_task` | `start` | act |
| `answer_gate` | `answer` | act |
| `upload_file` | `upload` | act |
| `import_input_data` | `input_data` | act |
| `stop_task` | `stop` | act |

每个工具的描述文档本身就是 MCP 层的"API 规范"，调用方可直接展示给用户。

**本节来源**
- [agent_mcp.py:127-200](file://agent_mcp.py#L127-L200)
- [agent_mcp.py:202-240](file://agent_mcp.py#L202-L240)

### mount_mcp_into

把 MCP 的 streamable-http 应用挂载到 `/{MCP_PATH}`（即 `/mcp`）。由于 Starlette 不会把 lifespan 传给被 mount 的子应用，此处显式把两者的 lifespan 串起来，否则会表现为"连接建立后所有请求永远挂着"。挂载时同时做 token 捕获：从 `X-Agent-Token` 或 `Authorization: Bearer` 或查询串 `token=` 取值，放入 `contextvar` 供工具使用。

**本节来源**
- [agent_mcp.py:399-407](file://agent_mcp.py#L399-L407)

### _transport_security

Host 头白名单校验，默认放行 localhost / 127.0.0.1 / `[::1]` / IPv6 全零的任意端口。跨机部署需在 `settings.json` 配置 `agent_mcp_allowed_hosts`；支持 `*` 前后缀通配。

**未正确配置时的现象**：从另一台机器访问 `http://10.x.x.x:8321/mcp` 会收到 **421 Misdirected Request / "Invalid Host header"**——服务明明活着、token 也对了，却像"没挂 MCP"。本地 `TestClient` 用 `Host: testserver` 也会撞这堵墙。

**安全警告**：不要把服务直挂公网后写 `*`。

**本节来源**
- [agent_mcp.py:241-306](file://agent_mcp.py#L241-L306)

## 代理转发模式（回环）

三个 `_loopback*` 函数用于**以 HTTP 原样转调服务自身的 `/api/*`**，保证写语义与人在浏览器点一次完全一致。

| 函数 | 用途 |
|---|---|
| `_loopback(request, path, body, ctype)` | 通用转发，携带 `Cookie: cad_agent_access=<ACCESS_ID>` |
| `_loopback_post(request, path, payload)` | JSON 载荷转发 |
| `_loopback_file(request, path, filename, content)` | multipart 转发 |

**为什么必须这样做**：`server.respond_checkpoint` 支持 `form`/`guide`/`multi_guide`/`choice`/`text` 五种形态，还带字段白名单、label 反查、分页字段合并——如果在接入层自己实现一遍，必定与 GUI 漂移，后果是"agent 答了但任务卡着"。

**安全要点**：转发时使用 `request.base_url` 拼出的本地地址（形如 `localhost`），不信任外部传入的目标地址；cookie 使用 `S.ACCESS_ID` 与浏览器一致。

**错误处理**：上游返回的非 2xx 统一折成 **502 "上游拒绝"**；解析失败时返回 `raw` 截断，避免阻塞链路。

```mermaid
sequenceDiagram
    participant Client as "外部 Agent"
    participant Router as "/api/agent"
    participant LB as "_loopback_post"
    participant Host as "宿主 /api/*"
    Client->>Router: "POST /api/agent/task/{sid}/start {task_id}"
    Router->>Router: "need(request, act=True)"
    Router->>LB: "_loopback_post(..., '/api/task/{sid}/start', payload)"
    LB->>Host: "POST /api/task/{sid}/start (Cookie: cad_agent_access)"
    Host-->>LB: "JSON 结果"
    LB-->>Router: "JSON 结果"
    Router->>Router: "_mark_provenance('外部 agent 启动任务')"
    Router-->>Client: "透传宿主结果"
```

**图表来源**
- [agent_api.py:202-254](file://agent_api.py#L202-L254)
- [agent_api.py:861-877](file://agent_api.py#L861-L877)

**本节来源**
- [agent_api.py:202-254](file://agent_api.py#L202-L254)

## 依赖关系分析

```mermaid
graph LR
    Server["server.py<br/>FastAPI app + MAX_UPLOAD_BYTES"] --> Mount["mount_agent_api(app)"]
    Mount --> Router["/api/agent/*<br/>17 个端点"]
    Mount --> MCPWrap["_token_capture<br/>ASGI 包装"]
    MCPWrap --> FastMCP["FastMCP.streamable_http_app()"]
    FastMCP --> ToolGroups["register_task_tools()<br/>17 个工具"]
    ToolGroups --> Run["_run() 调 agent_api 处理函数"]
    Run --> Router
    Router --> Loopback["_loopback*"]
    Loopback --> Server
    ToolGroups --> MCDesc["describe()<br/>groups + tools"]
    MCDesc --> Hello["hello.mcp"]
```

**图表来源**
- [agent_api.py:552-627](file://agent_api.py#L552-L627)
- [agent_mcp.py:241-407](file://agent_mcp.py#L241-L407)

**本节来源**
- [README.md:31-36](file://README.md#L31-L36)
- [server.py:2762-2764](file://server.py#L2762-L2764)

## 客户端示例

### curl 调 hello

```bash
curl http://127.0.0.1:8321/api/agent/hello
```

返回 `ok`、`enabled`、`levels`、`endpoints`、`mcp.mounted`、`first_moves`，**不带 token 即可**。

### 带 token 读 catalog

```bash
curl -H "X-Agent-Token: <READ_TOKEN>" \
     http://127.0.0.1:8321/api/agent/catalog
```

### 用 MCP client 自动发现

MCP 能力在 `describe()` 中集中报出，client 应先调用 `list_capabilities` 获取 `endpoints` 与 `mcp` 段，再从 `groups`/`tools` 知道有哪些工具可用。`instructions` 给出固定动线：`list_catalog` → `create_session` → `(upload_file)` → `start_task` → `task_events` → `task_gate` + `answer_gate` → `list_artifacts` + `fetch_artifact`。

### devtools/agent_probe.py 自检

脚本名称就是"接入方自检"，**只跑只读动线**（五步 + MCP 握手），全程只用只读 token 与 GET，所以可以反复跑、不会动任何状态、也不会烧模型额度。

| 步骤 | 检查点 | 期望 |
|---|---|---|
| 1 | hello | `code == 200`、`ok` 为真 |
| 2 | catalog | 列出任务项 + 占用额度 |
| 2.5 | manifest | 某条任务的 steps/products/form_module |
| 3 | sessions | 会话列表 + 最新带产物的 sid |
| 4 | artifacts | 产物清单 + kind 分组 |
| 5 | 取一个文本产物 | 验证能真下载到文本 |

用法：

```bash
python devtools/agent_probe.py
python devtools/agent_probe.py --base http://10.x.x.x:8321 --token <READ_TOKEN>
python devtools/agent_probe.py --no-mcp
```

它三级找只读 token：命令行 → 环境变量 `CAD_AGENT_READ_TOKEN` → `agent_tokens.json` 的 `read` 字段，任一失败都不抛到顶层，只显示 `FAIL` 与原因。

**本节来源**
- [devtools/agent_probe.py:1-200](file://devtools/agent_probe.py#L1-L200)
- [agent_mcp.py:383-398](file://agent_mcp.py#L383-L398)

## 故障排查

### `mounted=false` 时 `why_not`

`hello.mcp.mounted` 只有在 MCP 真正挂载成功时才为真。失败时 `why_not` 内容为：

| 原因 | 表现 |
|---|---|
| 未安装 `mcp` 包 | `why_not` = `没装 mcp 包（pip install mcp）；HTTP 接入层不受影响` |
| MCP 层整体 import 失败 | `why_not` = `异常类名: 信息（≤200 字符）` |

**排障思路**：先看 `hello.mcp.mounted`。若为假，`why_not` 告诉你具体原因；此时 `/api/agent/*` 的 17 个 HTTP 端点**依然可用**，只是没了 MCP 自动发现与工具分组。不要误以为整个接入层都挂了。

### 未配 token 整层关闭

当 `settings.json` 的 `agent_tokens.read` 与 `agent_tokens.act` 都为空时，`need()` 抛 **503**，详情含 `agent_tokens`。这不是 bug，而是设计——这层能启停任务、替人回答闸门，默认敞开等于把方向盘交给局域网任何人。

**恢复方式**：在 `settings.json` 添加 `agent_tokens`，或在 `agent_tokens.json` 填 `read`/`act`；改完下一个请求就生效，无需重启。

**注意**：`hello` 是例外——即使整层关闭，`hello.enabled=false` 仍返回 200，且不返回 `levels` 之外的业务数据。

### 跨机访问报 421

从另一台机器访问 `/mcp` 收到 **421 Invalid Host header**：这是因为 `TransportSecuritySettings` 做了 DNS rebinding 保护，默认只放行本机地址。

**解决方式**：在 `settings.json` 中加入白名单：

```json
{ "agent_mcp_allowed_hosts": ["192.168.x.*:8321", "<your-host>:8321"] }
```

支持 `*` 通配（前缀或后缀）。

### 上传 path 始终 403

`path` 分支**默认关闭**。未配置 `agent_upload_roots` 时一律返回：

> 按 path 搬服务端本机文件默认关闭：请先在 settings.local.json 的 `agent_upload_roots` 里列出允许的目录，或改用 `{b64, name}` 上传。

另外，白名单外还会返回：

> path 不在服务端允许的目录里（agent_upload_roots）。

**正确做法**：远程客户端用 `{b64, name}`；本机 agent 才用 `path`，并把受信任目录加入白名单。

**本节来源**
- [agent_api.py:170-200](file://agent_api.py#L170-L200)
- [agent_api.py:890-932](file://agent_api.py#L890-L932)
- [agent_mcp.py:241-306](file://agent_mcp.py#L241-L306)

## 安全注意事项

| 风险面 | 防护策略 |
|---|---|
| 整层默认敞开 | 未配 `agent_tokens` 时 `need()` 抛 503 |
| 只读凭证泄露 | `need(act=True)` 在 read token 下抛 403 |
| 上传越权读盘 | `path` 分支要求 `agent_upload_roots` 非空；`_under(target, root)` 确保目标在白名单目录之下 |
| 产物越权读取 | `artifact` 的 `path` 必须相对会话根，绝对路径、`..`、越界软链一律 **403** |
| 大产物撑上下文 | `artifact` 默认 20MB、可调到 100MB，超限 **413** |
| 上传撑内存 | 上传端按宿主 `MAX_UPLOAD_BYTES`（默认 50MB）拦截，**413** |
| Host 头欺骗 | `agent_mcp_allowed_hosts` 白名单，缺省放行本机地址；跨机需显式声明 |
| 鉴权与资源校验顺序 | 鉴权在查资源之前，避免用 404 探测 sid |
| 代答冒认身份 | `answer` 与 `upload` 都会先写"🤖 外部 agent"痕迹，绝不假装是人本人 |
| MCP 工具参数泄漏 token | token 经 contextvar 注入，**不入工具参数** |
| 写操作语义漂移 | 全部走 `_loopback` 回环到宿主 /api/*，不复制闸门应答逻辑 |
| MCP 加载失败 | 不影响 HTTP 层，`why_not` 写明原因 |

**`_under(target, root)` 的语义**：判断 `target` 是否在 `root` 之下（基于 `Path.relative_to`）；任一侧不存在、或不在其下都返回假。`agent_upload_roots` 默认为空数组，所以**path 上传默认一律 403**——这是刻意从"默认允许本机任意可读文件"改来的默认值。

**本节来源**
- [agent_api.py:111-200](file://agent_api.py#L111-L200)
- [agent_api.py:754-784](file://agent_api.py#L754-L784)
- [agent_api.py:890-932](file://agent_api.py#L890-L932)
- [agent_mcp.py:241-306](file://agent_mcp.py#L241-L306)