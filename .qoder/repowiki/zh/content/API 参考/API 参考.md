# API 参考

<cite>
**本文档引用的文件**
- [server.py](file://server.py)
- [agent_api.py](file://agent_api.py)
- [agent_mcp.py](file://agent_mcp.py)
- [framework/api.py](file://framework/api.py)
- [framework/kernel/engine.py](file://framework/kernel/engine.py)
- [framework/kernel/console.py](file://framework/kernel/console.py)
- [framework/kernel/facade.py](file://framework/kernel/facade.py)
</cite>

## 目录

1. [简介](#简介)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细接口说明](#详细接口说明)
6. [依赖分析](#依赖分析)
7. [性能考虑](#性能考虑)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)

## 简介

本 API 参考面向三类调用方：**浏览器 GUI**、**外部 Agent（HTTP）**与 **MCP 工具客户端**。服务基于 FastAPI 提供：

- **HTTP REST API** —— `server.py` 中全部路由（会话、任务运行、事件流、上传、设置、ZWCAD 联动、对话）。
- **SSE 事件流** —— `GET /api/task/{sid}/events` 与 `/api/manager/{sid}/chat`、`POST /api/chat/{sid}`，承载 `task_start`、`task_progress`、`task_step`、`task_plan`、`task_console_info`、`task_console_warn`、`task_console_error`、`task_abort`、`task_usage`、`task_done` / `task_stream_end` 等事件。
- **外部 Agent 接入层** —— `agent_api.py` 中的 `/api/agent/*` 端点与 `agent_mcp.py` 中映射到同一实现函数的 MCP 工具（能力由 `GET /api/agent/hello` 机读版能力表给出）。
- **框架内核门面 StepIO** —— `framework/api.py` 重新导出的 `StepIO` 及 `console.py` 的 `io.console` / `io.program` 调用方式。

**注意**：文档严格依据仓库源码编写；未实现的端点在文中明确标注“尚未在本仓库发现”。

## 项目结构

```mermaid
graph TB
    subgraph "应用层 (server.py)"
        Sess["SessionManager<br/>会话/会话目录"]
        TaskRun["TaskRun<br/>事件缓冲 + 步骤条"]
        Facade["FastAPI 路由层"]
    end
    subgraph "Agent 接入层"
        AApi["agent_api.py<br/>/api/agent/*"]
        AMcp["agent_mcp.py<br>/mcp 工具 → agent_api"]
    end
    subgraph "框架层 (framework/)"
        Reg["registry<br/>tasks/ 注册表"]
        ApiExp["framework/api.py<br/>StepIO re-export"]
        Kernel["kernel/engine.py<br/>StepIO 真实实现"]
        Console["kernel/console.py<br/>io.console/io.program"]
        Mgr["framework/manager.py<br/>stream_answer"]
    end
    subgraph "外部依赖"
        ZWCAD["zwcad_bridge / mcp_tools"]
        LLM["llm_config / tools.py"]
    end

    Facade --> Sess
    Facade --> TaskRun
    Facade --> Reg
    Facade --> Mgr
    Facade --> ZWCAD
    Facade --> LLM
    AMcp --> AApi
    AApi --> Facade
    AApi --> Sess
    ApiExp --> Kernel
    Console --> Kernel
```

**图表来源**
- [server.py:80-110](file://server.py#L80-L110)
- [agent_api.py:1-60](file://agent_api.py#L1-L60)
- [agent_mcp.py:1-40](file://agent_mcp.py#L1-L40)
- [framework/api.py:1-30](file://framework/api.py#L1-L30)

**小节来源**
- [server.py:1-120](file://server.py#L1-L120)

## 核心组件

### SessionManager（会话与历史）

维护进程内存中的会话字典与落盘的 `session.json`。关键方法：

| 方法 | 说明 |
| --- | --- |
| `create(title, kind)` | 新建会话，返回 session_id |
| `list_sessions()` | 列出本地会话，并标记被占额度会话 |
| `get(sid)` | 取会话，不存在抛 404 |
| `rename(sid, title)` | 重命名，标题截断到 80 字符 |
| `delete(sid)` | 中止运行、注销目录、同步删除 outputs |
| `save_session(sid)` | 持久化消息、token 用量、任务状态 |
| `stats_snapshot(sid)` | 单轮用时、token、预估命中率快照 |
| `set_zwcad_bindings(sid, bindings)` | 带数量/结构校验绑定 ZWCAD 文档 |

**小节来源**
- [server.py:430-660](file://server.py#L430-L660)

### TaskRun（一次任务运行）

独立于 HTTP 连接的生命体，事件先缓冲再回放。关键字段与行为：

| 成员 | 作用 |
| --- | --- |
| `sid` / `task_def` / `session_dir` | 归属 |
| `status` | `running \| waiting \| done \| failed \| stopped` |
| `events` / `progress` / `log` | 事件缓冲、进度正文、中间列日志 |
| `flow` | 步骤条骨架 `{steps, meta, index}` |
| `rail` | 右栏清单（artifact / input 条目） |
| `console` / `console_meta` | 命令行逐行输出（不在 progress 里，避免冲掉过程流） |
| `checkpoint` | 待应答检查点（`mode` = form/guide/multi_guide/choice/text） |
| `emit(ev)` | 入缓冲并 `_note` |
| `snapshot(idx)` | 从 `idx` 起批量返回事件用于 SSE |
| `state_dict()` | 序列化供落盘（步骤状态、控制台尾部、token 累计） |

**小节来源**
- [server.py:669-780](file://server.py#L669-L780)
- [server.py:985-1050](file://server.py#L985-L1050)

## 架构总览

```mermaid
sequenceDiagram
    participant C as "调用方"
    participant FE as "FastAPI 路由"
    participant SM as "SessionManager"
    participant TR as "TaskRun"
    participant DR as "后台线程 _drive_task"

    C->>FE: POST /api/session
    FE->>SM: create(kind)
    SM-->>FE: session_id

    C->>FE: POST /api/task/{sid}/start {task_id}
    FE->>FE: 校验访问 ID / 占额度 / 文件锁
    FE->>TR: new TaskRun()
    FE->>TR: emit(task_start)
    FE->>DR: threading.Thread(target=_drive_task)
    FE-->>C: {ok:true, session_id, status}

    DR->>TR: run.task_def[\"run\"](context)
    loop 每步/每行日志
        TR->>FE: emit(task_progress / task_step / task_plan)
    end
    TR->>SM: save_session(sid)
    TR->>C: task_done / task_error + artifacts
```

**图表来源**
- [server.py:1666-1765](file://server.py#L1666-L1765)
- [server.py:1767-1798](file://server.py#L1767-L1798)

## 详细接口说明

### 一、HTTP REST API（server.py）

所有路由均需通过 `X-Agent-Token`（或 `Authorization: Bearer`）鉴权的端点，其公共前缀为 `/api/*`。以下为按功能分组的路由表。

#### 1.1 访问控制

| 方法 | 路径 | 说明 | 参数 | 成功响应 | 错误码 |
| --- | --- | --- | --- | --- | --- |
| POST | `/api/access` | 写入 Cookie `cad_agent_access` | Body: `{id}` | `{message, access_id}` | 401 |
| GET | `/api/access/check` | 探测 Cookie 是否有效 | — | `{ok: true/false}` | 401 |

Cookie 值常量 `ACCESS_ID = "cad-agent-2026"`，有效期 `COOKIE_TTL_SEC = 7 * 24 * 3600`。

**小节来源**
- [server.py:1385-1404](file://server.py#L1385-L1404)

#### 1.2 目录与设置

| 方法 | 路径 | 说明 | 参数 | 成功响应 | 错误码 |
| --- | --- | --- | --- | --- | --- |
| GET | `/catalog/skills` | 技能清单 | — | 技能 JSON | — |
| GET | `/catalog/nouns` | 名词清单 | — | 名词 JSON | — |
| GET | `/api/settings` | 当前 LLM 设置 | — | `{model, base_url, api_key, temperature, timeout, max_tokens, ...}` | 401 |
| PUT | `/api/settings` | 覆盖单模型设置 | `LlmSettingsRequest` | 同 GET | 400/401 |
| GET | `/api/settings/memory` | Memory 配置 | — | `{base_url, ...}` | 401 |
| PUT | `/api/settings/memory` | 写 Memory 字段 | `MemorySettingsRequest` | 更新结果 | 400/401 |
| POST | `/api/settings/models` | 拉取可用模型列表 | 可选 Body | `{models}` | 401 |
| POST | `/api/settings/test` | 测连通性 | 可选 Body | `{ok, model}` | 401 |
| GET | `/api/multi-llm` | 多模型角色配置 | — | `{roles}` | 401 |
| PUT | `/api/multi-llm` | 全量替换 | `MultiLlmSettingsRequest` | 结果 | 400/401 |
| POST | `/api/multi-llm/test` | 逐个角色测试 | 可选 Body | 各角色测试结果 | 400/401 |

`temperature` 必须 0~2，`timeout` 必须 1~3600 秒，`max_tokens` 不能为负。

**小节来源**
- [server.py:1405-1586](file://server.py#L1405-L1586)

#### 1.3 任务与会话

| 方法 | 路径 | 说明 | 参数 | 成功响应 | 错误码 |
| --- | --- | --- | --- | --- | --- |
| GET | `/api/tasks` | 全部任务清单 | — | `{tasks:[{id,name,description,skill,variant,variant_of,workdir}]}` | 401 |
| POST | `/api/task/{sid}/start` | 启动任务（异步） | `TaskStartRequest{task_id}` | `{ok:true, session_id, status}` | 401/404/409 |
| GET | `/api/task/{sid}/events` | SSE 事件回放 + 续流 | 查询 `since=0` | `text/event-stream` | 401/404 |
| GET | `/api/task/{sid}/state` | 运行期权威状态 | — | `task_view_state(run)` | 401/404 |
| GET | `/api/task/{sid}/console` | 命令行原文快照 | 查询 `since=0` | `{lines,total,since,meta,status,live}` | 401/404 |
| POST | `/api/task/{sid}/respond` | 应答检查点 | `TaskRespondRequest` | `{ok:true, status}` | 401/409 |
| POST | `/api/task/{sid}/import_input_data` | 解析上传的 input_data.py | `InputImportRequest{filename}` | `{ok,filename,filled,values,notes,ship_no}` | 400/404/409 |
| POST | `/api/task/{sid}/stop` | 请求中止 | — | `{ok:true, status, effective_at}` | 401/404 |

**错误码语义（任务相关）**

| 状态码 | 含义 |
| --- | --- |
| 401 | 未提供或校验失败的准入 ID |
| 404 | 会话无运行记录 / 任务不存在 / 无法连接 |
| 409 | 已有未结束任务；已达挂起额度；会话已被其它进程持有；没有等待中的检查点；任务执行中；非表单态导入输入；任务只读 |

**小节来源**
- [server.py:1588-1765](file://server.py#L1588-L1765)
- [server.py:1767-1853](file://server.py#L1767-L1853)
- [server.py:1854-1911](file://server.py#L1854-L1911)
- [server.py:1979-2038](file://server.py#L1979-L2038)
- [server.py:2039-2062](file://server.py#L2039-L2062)

#### 1.4 会话管理

| 方法 | 路径 | 说明 | 参数 | 成功响应 | 错误码 |
| --- | --- | --- | --- | --- | --- |
| POST | `/api/session` | 新建会话 | `CreateSessionRequest{kind}` | `{session_id}` | 401 |
| GET | `/api/sessions` | 会话列表 | — | `{sessions, suspended_task, max_suspended}` | 401 |
| GET | `/api/session/{sid}` | 会话详情 | — | `{id,title,kind,turns,total_prompt_tokens,...}` | 401/404 |
| PATCH | `/api/session/{sid}` | 修改标题 | `RenameRequest{title}` | `{id,title}` | 400/401 |
| DELETE | `/api/session/{sid}` | 删除（注销+清理） | — | `{ok:true, cleaned}` | 401 |
| GET | `/api/stats/{sid}` | token/轮次统计 | — | `manager.stats_snapshot(sid)` | 401 |

`suspended_task.other_process=true` 表示由另一进程持有机占额度。

**小节来源**
- [server.py:2063-2160](file://server.py#L2063-L2160)

#### 1.5 上传与文件

| 方法 | 路径 | 说明 | 参数 | 成功响应 | 错误码 |
| --- | --- | --- | --- | --- | --- |
| POST | `/api/upload/{sid}` | 分块上传 | `UploadFile` | `{ok,filename,path,size_bytes,preview_data_url}` | 400/401/413 |
| GET | `/api/uploads/{sid}` | 列出上传件 | — | `{count, files[]}` | 401 |
| GET | `/file/{sid}/{filename}` | 下载 / 预览 | — | FileResponse | 400/404 |
| GET | `/download/{sid}/{filename}` | 直接下载 | — | FileResponse | 401 |
| GET | `/preview/{sid}/{filename}` | 缩略图预览 | — | 图片数据 | 401 |
| GET | `/guide_img/{sid}/{name}` | 指引内嵌图 | — | 图片数据 | 401 |

允许后缀 `ALLOWED_EXTS` 含 `.png,.jpg,.jpeg,.gif,.webp,.bmp,.dxf,.txt,.csv,.py,.igs,.iges`；上限 `MAX_UPLOAD_BYTES = 50MB`。

**小节来源**
- [server.py:2162-2280](file://server.py#L2162-L2280)

#### 1.6 ZWCAD 联动

| 方法 | 路径 | 说明 | 参数 | 成功响应 | 错误码 |
| --- | --- | --- | --- | --- | --- |
| GET | `/api/zwcad/documents` | 列出已打开文档（最多绑 3 个） | — | `{documents,count,max_bind,running,...}` | 401 |
| GET | `/api/zwcad/selection` | 读取当前选中图元句柄 | — | `{ok,handles,entities,document}` | 401 |
| GET | `/api/session/{sid}/zwcad_bindings` | 读取绑定 | — | `{session_id,bindings,count,max_bind,linked}` | 401 |
| POST | `/api/session/{sid}/zwcad_bindings` | 写入绑定 | `ZwcadBindingsRequest{documents}` | `{ok,session_id,bindings,count,max_bind,linked}` | 400/401 |

文档名需落在 `manager.get_zwcad_bindings()` 的校验白名单内（运行时比对 `zwcad_bridge.discover().documents`）。

**小节来源**
- [server.py:2327-2390](file://server.py#L2327-L2390)

#### 1.7 Manager 对话（人机协同）

| 方法 | 路径 | 说明 | 参数 | 成功响应 | 错误码 |
| --- | --- | --- | --- | --- | --- |
| GET | `/api/manager/{sid}/state` | Manager 状态机快照 | — | `{...}` + `relay` | 401/404 |
| POST | `/api/manager/{sid}/chat` | 流式问 Manager | `ManagerChatRequest{message}` | `text/event-stream` | 400/401/404 |
| POST | `/api/chat/{sid}` | 流式对话（runner.run_turn） | `ChatRequest{message,image_urls}` | `text/event-stream` | 400/401/409 |
| POST | `/api/chat/{sid}/stop` | 停止对话 | — | `{ok:true,message}` | 401 |

`POST /api/chat/{sid}` 在任务仍 alive 时会返回 409；任务记录 (`kind=task`) 一律 409 只读。

**小节来源**
- [server.py:2391-2491](file://server.py#L2391-L2491)
- [server.py:2492-2757](file://server.py#L2492-L2757)

#### 1.8 静态页面

根路径 `/`、`/app.js`、`/style.css`、`/markdown.js`、各类 logo SVG/PNG 均提供静态资源；开启 GZip（`minimum_size=512`），Duo 类型已补齐 `.dxf`。

**小节来源**
- [server.py:2688-2765](file://server.py#L2688-L2765)

---

### 二、SSE 事件流

事件统一通过 `data: <JSON>\n\n` 形式推送；任务事件流的保活心跳使用 `: ping\n\n`。

#### 2.1 事件名与载荷

| 事件名 | 来源 | 载荷要点 |
| --- | --- | --- |
| `task_start` | start_task | `{type, task_id, name}` |
| `task_plan` | plan()/step() | `{steps, meta[{name,note,skill}]}`，前端另渲染步骤条 |
| `task_progress` | 进度输出 | `{content}` 去隐私掩码，记入 history 与 rail |
| `task_step` | step() | `{index,label}` 驱动步骤条高亮 |
| `task_console_info` | console 通道 | 命令行的 stdout/stderr 合并行 |
| `task_console_warn` | console 通道 | 警告级别输出 |
| `task_console_error` | console 通道 | 错误级别输出 |
| `task_usage` | LLM usage | `{usage:{prompt,completion,total,calls}}` |
| `task_abort` | stop_task | `{content,effective_at:"下一个检查点\|下一步"}` |
| `task_done` | _finish_task(done) | `{status:"done",artifacts}` |
| `task_error` | _finish_task(failed/stopped) | `{status,content:"异常串"}` |
| `task_stream_end` | events 循环退出 | `{status}` |

**常见错误返回**

| 场景 | 状态码/事件 | 说明 |
| --- | --- | --- |
| 缺少访问 ID | 401 `请先输入准许 ID` | 未传或不匹配 |
| 会话已结束 | `task_stream_end.status` 为终态 | 连接自然关闭 |
| 连接丢失恢复 | 服务端回推 `ping` | 每 15 秒一次保活 |

**小节来源**
- [server.py:1767-1798](file://server.py#L1767-L1798)
- [server.py:2049-2062](file://server.py#L2049-L2062)
- [server.py:1607-1665](file://server.py#L1607-L1665)

#### 2.2 客户端连接与断连处理

```mermaid
flowchart TD
    Start(["建立 /api/task/{sid}/events"]) --> Auth{"访问 ID 有效?"}
    Auth -->|否| E401["HTTP 401"]
    Auth -->|是| Find{"TASK_RUNS 有记录?"}
    Find -->|否| E404["HTTP 404"]
    Find -->|是| Stream["启动 stream() 协程"]
    Stream --> Snapshot["run.snapshot(idx) 取 batch"]
    Snapshot --> Emit["yield data: JSON"]
    Emit --> More{"batch 非空?"}
    More -->|是| Stream
    More -->|否| Idle["idle += 0.35"]
    Idle --> Ping{"idle >= 15.0"}
    Ping -->|是| YieldPing["yield : ping"]
    YieldPing --> Stream
    Ping -->|否| Sleep["await asyncio.sleep(0.35)"]
    Sleep --> Stream
    Stream --> Term{"status 为终态且 idx>=total"}
    Term -->|是| End["yield task_stream_end 并结束"]
    Term -->|否| Stream
```

**图表来源**
- [server.py:1776-1798](file://server.py#L1776-L1798)

**本节无小节来源**（流程图汇总上述已引用片段）。

---

### 三、外部 Agent 接入层（/api/agent/*）

`server.py` 在启动末尾尝试 `from agent_api import mount_agent_api(app)`，挂载失败仅打印日志而不中断服务。

鉴权通过头部 `X-Agent-Token` 或 `Authorization: Bearer` 传递，取值来源优先级：`agent_tokens.json`（优先）→ `settings.json` 的 `agent_tokens` → 环境变量 `CAD_AGENT_READ_TOKEN` / `CAD_AGENT_ACT_TOKEN`。

未配置 token 时 `need()` 返回 **503** 并提示配置项；级别不够返回 **401**。

#### 3.1 能力自述与机读能力表

| 方法 | 路径 | 说明 | 参数 | 成功响应 | 错误码 |
| --- | --- | --- | --- | --- | --- |
| GET | `/api/agent/hello` | 能力自述（**无需 token**） | — | `{tool_groups: [{name, tools:[...]}, ...], upload_by_path}` | — |

`upload_by_path` 指示本机直放绝对路径的能力开关（取决于 `agent_upload_roots`）。

**小节来源**
- [agent_api.py:1-120](file://agent_api.py#L1-L120)
- [agent_api.py:120-190](file://agent_api.py#L120-L190)

#### 3.2 端点清单与用途对照

以下端点在 `agent_api.py` 与 `agent_mcp.py` 中以同名 Python 函数成对存在（MCP 工具通过 `_run("函数名", request=_req(), ...)` 桥接），保证 HTTP 与 MCP 行为一致。

| 方法 | 路径 | 参数 | 用途 | 所需 Token |
| --- | --- | --- | --- | --- |
| GET | `/api/agent/catalog` | — | 任务清单（含步数、交付物、占用额度） | read |
| GET | `/api/agent/catalog_one` | `task_id` | 单任务说明书（步骤构成、人在环标记） | read |
| GET | `/api/agent/sessions` | `limit`, `task` | 跨会话浏览产物与上次输入 | read |
| GET | `/api/agent/tasks` | — | 在跑/挂起任务的状态与 token | read |
| GET | `/api/agent/state` | `sid` | 一次运行的结构化状态 | read |
| GET | `/api/agent/events` | `sid`, `since`, `wait`, `limit` | 增量拉事件（心跳/每轮小结/影响区域） | read |
| GET | `/api/agent/console` | `sid`, `since=-1`, `tail=200` | 命令行面板原文 | read |
| GET | `/api/agent/gate` | `sid` | 当前待答闸门（`options[value,label]`、表单键） | read |
| GET | `/api/agent/artifacts` | `sid` | 可取走产物清单（path 相对会话目录） | read |
| GET | `/api/agent/artifact` | `sid`, `path`, `text=0`, `max_mb=0` | 取单个产物（b64 或 content） | read |
| POST | `/api/agent/new_session` | — | 新建会话 | act |
| POST | `/api/agent/start` | `body={task_id}` | 在会话中启动任务 | act |
| POST | `/api/agent/answer` | `body={text,fields}` | 回答人在环闸门 | act |
| POST | `/api/agent/upload` | `body={name,path,b64}` | 放入 uploads（path 分支受 `agent_upload_roots` 限制） | act |
| GET | `/api/agent/hello` | — | 能力表（见 3.1） | 不需要 |
| POST | `/api/agent/import_input_data` | `sid`, `filename` | 解析上传参数文件 | act |
| GET | `/api/agent/history` | `sid`, ... | 会话历史记录 | read |

> 说明：上文端点名称来自 `agent_mcp.py` 中的 `_run("xxx")` 调用与 `GROUPS` 注册顺序（task 组共 17 个工具）。实际 URL 前缀为 `/api/agent`，具体路径由各处理函数定义，若实现中对同一操作使用不同路径名，则以 `agent_api.py` 中的路由声明为准。

**代答留痕约束**：外部 agent 代答前会向事件流播一条 `🤖 外部 agent 代答` 标记，界面上可识别并非操作者本人。

**本节来源**
- [agent_mcp.py:1-80](file://agent_mcp.py#L1-L80)
- [agent_mcp.py:140-200](file://agent_mcp.py#L140-L200)
- [agent_api.py:120-190](file://agent_api.py#L120-L190)

#### 3.3 产物约定

`_ARTIFACT_SUFFIXES` 定义了“可取走”的后缀白名单：`.dxf .dwg .csv .json .txt .md .png .jpg .pdf .xlsx .step .stp .igs .iges`。产物按 `deliverable`（`outputs/`）、`session`（会话根文件）、`work`（`*_work` 工程中间件，排除 `uploads/`）三类上报。

**本节来源**
- [agent_api.py:80-160](file://agent_api.py#L80-L160)

---

### 四、MCP 工具（/mcp）

`agent_mcp.py` 将 `agent_api` 的处理函数原样翻译为 MCP 工具，**不复制语义**——两者是同一份代码。鉴权由外层 ASGI 包装完成，token 经 contextvar 注入 `_TOKEN`，工具参数永不携带 token。

- 工具挂载入口：`register_task_tools(mcp)`，通过 `@tool_group("task")` 注册，返回注册工具数。
- 协议路径常量：`MCP_PATH = "/mcp"`。
- 工具失败一律返回结构化 JSON：`{error, detail}`，而非抛出异常；`HTTPException.status_code/detail` 会被保留以便调用方区分原因。

#### 4.1 task 能力组工具一览

| 工具名 | 参数 | 说明 |
| --- | --- | --- |
| `list_capabilities` | — | 能力自述，等价 `GET /api/agent/hello`，**不需要 token** |
| `list_catalog` | — | 可跑任务清单（含步数、交付物、占用额度） |
| `task_manifest` | `task_id` | 单任务说明书（步骤构成、人在环、命令行、交付物） |
| `list_sessions` | `limit=50`, `task=""` | 会话列表，可按 task_id 过滤 |
| `list_tasks` | — | 所有在跑/挂起任务的状态与 token |
| `task_state` | `sid` | 一次运行的结构化状态 |
| `task_events` | `sid`, `since=0`, `wait=0.0`, `limit=400` | 增量拉事件，自己存 `next` |
| `task_console` | `sid`, `since=-1`, `tail=200` | 命令行面板原文 |
| `task_gate` | `sid` | 当前待答闸门（选项、表单字段键） |
| `list_artifacts` | `sid` | 产物清单 |
| `fetch_artifact` | `sid`, `path`, `as_text=0`, `max_mb=0` | 取产物（默认 b64；越界 403；默认 20MB 上限） |
| `create_session` | — | 新建会话 |
| `start_task` | `sid`, `task_id` | 在该会话启动任务（task_id 必填） |
| `answer_gate` | `sid`, `text=""`, `fields=None` | 回答人在环闸门 |
| `upload_file` | `sid`, `path=""`, `name=""`, `b64=""` | 放入 uploads；`path` 分支需 `agent_upload_roots` 放行 |
| `import_input_data` | `sid`, `filename` | 解析 uploads 参数文件为输入基底 |

#### 4.2 工具注册示意

```mermaid
classDiagram
    class MCP 工具集 {
        +register_task_tools(mcp) int
        +list_capabilities() dict
        +list_catalog() dict
        +task_manifest(task_id) dict
        +list_sessions(limit, task) dict
        +list_tasks() dict
        +task_state(sid) dict
        +task_events(sid, since, wait, limit) dict
        +task_console(sid, since, tail) dict
        +task_gate(sid) dict
        +list_artifacts(sid) dict
        +fetch_artifact(sid, path, as_text, max_mb) dict
        +create_session() dict
        +start_task(sid, task_id) dict
        +answer_gate(sid, text, fields) dict
        +upload_file(sid, path, name, b64) dict
        +import_input_data(sid, filename) dict
    }

    class 桥接器 {
        +_run(fn_name, *args, **kw) dict
        +_req() _Req
    }

    class 处理函数 {
        +hello()
        +catalog()
        +catalog_one(task_id)
        +sessions(limit, task)
        +tasks()
        +state(sid)
        +events(sid, since, wait, limit)
        +console(sid, since, tail)
        +gate(sid)
        +artifacts(sid)
        +artifact(sid, path, text, max_mb)
        +new_session()
        +start(sid, body)
        +answer(sid, body)
        +upload(sid, body)
        +import_input_data(sid, filename)
    }

    MCP 工具集 --> 桥接器 : "每个工具调用"
    桥接器 --> 处理函数 : "getattr(agent_api, fn_name)"
```

**图表来源**
- [agent_mcp.py:140-200](file://agent_mcp.py#L140-L200)
- [agent_mcp.py:40-100](file://agent_mcp.py#L40-L100)

#### 4.3 能力描述字符串（固定顺序）

MCP 层的 `INSTRUCTIONS` 规定了建议工具调用顺序：`list_catalog` → `create_session` → `upload_file`（如需输入）→ `start_task` → 轮询 `task_events` → `task_gate` + `answer_gate` → `list_artifacts` + `fetch_artifact`。

**本节来源**
- [agent_mcp.py:100-160](file://agent_mcp.py#L100-L160)
- [agent_mcp.py:160-200](file://agent_mcp.py#L160-L200)

---

### 五、框架内核门面 StepIO

#### 5.1 公开导出清单

`framework/api.py` 只做 re-export，是任务侧**唯一**允许的框架导入入口。

| 导出名 | 来源 | 用途 |
| --- | --- | --- |
| `Record` / `Field` / `Number` / `Integer` / `Choice` / `KEEP` / `ContractViolation` | `framework.contract` | 契约（输出字段声明） |
| `NodeSpec` / `ToolSpec` / `openai_tool_schema` / `LLMUnavailable` | `framework.llm_node` | LLM 节点与工具规约 |
| `StepIO` | `framework.kernel.engine` | 步骤门面（运行时由框架注入） |
| `EnvBase` | `framework.kernel.env` | 环境基类 |
| `load_sibling` | `framework.kernel.refs` | 同步骤目录下的模块装载 |
| `KernelError` / `ScoreCard` / `StepDecl` / `StepFailed` / `StepInputMissing` / `Workflow` | `framework.kernel.spec` | 步骤声明与失败语义 |
| `cad_python` / `resolve_python` / `tool_python` | `framework.pyenv` | 解释器槽位解析 |

#### 5.2 StepIO 方法签名（门面层）

`StepIO` 是步骤代码的运行时对象，其方法与语义由 `framework/kernel/engine.py` 中真实实现。对外暴露的常用动作如下（名称来自 `agent_api.py`、`server.py` 事件结构与示例任务中的用法）：

| 方法 | 签名形态 | 说明 |
| --- | --- | --- |
| `require` | `require(keys)` | 断言输入槽就位，缺则抛 `StepInputMissing` |
| `get` | `get(key, default=None)` | 读输入槽 |
| `put` | `put(key, value)` | 写输出槽 |
| `artifact` | `artifact(name, path, label=None)` | 登记交付物（右栏 artifact 条目） |
| `deliver` | `deliver(step_label, ...)` | 把结果投递给下一步 |
| `console` | `console(text, level="info")` | 推一行命令行输出 |
| `program` | `program(cmdline, cwd, label)` | 调硬编码程序并产生 console 通道 |
| `parked` | `parked()` | 报告“等待”（check_point） |
| `collection_products` | `collection_products(...)` | 收集一批产物 |

其中 `console` / `program` 由 `framework/kernel/console.py` 统一调度；`artifact` / `deliver` 由 `framework/kernel/engine.py` 组装进 `TaskRun.rail` 与流程状态。

**小节来源**
- [framework/api.py:31-69](file://framework/api.py#L31-L69)

#### 5.3 console.py 的 io.console / io.program 调用方式

```mermaid
flowchart TD
    Start(["任务步骤执行 step()"]) --> CallConsole["调用 io.console(text)"]
    CallConsole --> CheckLevel{"level 判断"}
    CheckLevel --> Info["task_console_info"]
    CheckLevel --> Warn["task_console_warn"]
    CheckLevel --> Error["task_console_error"]
    Info --> Buffer["写入 run.console<br/>并刷新尾部 200 行"]
    Warn --> Buffer
    Error --> Buffer
    Buffer --> Next["继续下一步"]

    Start --> CallProgram["调用 io.program(cmdline)"]
    CallProgram --> Merge["stdout+stderr 合并逐行"]
    Merge --> ConsoleBuffer["走 console 通道，不进 progress"]
    ConsoleBuffer --> Next
```

**图表来源**
- [server.py:700-730](file://server.py#L700-L730)
- [server.py:1814-1853](file://server.py#L1814-L1853)

设计要点：
- 命令行输出**刻意不进 progress**，因为可能数千行会冲掉过程流；全文留在 event 缓冲，`GET /api/task/{sid}/console` 按需拉取最新 N 行。
- `TaskRun.console_total` 作为前端校准计数器；任务已结束则退落到磁盘 `session.json` 中 `task_state.console` 尾部 200 行。

**本节来源**
- [server.py:700-730](file://server.py#L700-L730)
- [server.py:1814-1853](file://server.py#L1814-L1853)

---

### 六、依赖分析

```mermaid
graph LR
    server_py["server.py<br/>FastAPI 路由"] --> registry["framework.registry<br/>tasks/ 自动发现"]
    server_py --> framework_api["framework/api.py<br/>StepIO re-export"]
    server_py --> action_agent["action_agent.py<br/>AgentRunner"]
    server_py --> manager["framework.manager.py<br/>stream_answer"]
    server_py --> llm["llm_config.py<br/>多模型/记忆"]
    server_py --> tools_mod["tools.py<br/>会话/绑定/令牌"]
    agent_api_py["agent_api.py"] --> config_mod["framework.config<br/>模板 ⊕ 本地覆盖"]
    agent_api_py --> server_py["复用 /api/* 实现"]
    agent_mcp_py["agent_mcp.py"] --> agent_api_py["代理调用 agent_api"]
```

**图表来源**
- [server.py:1-50](file://server.py#L1-L50)
- [agent_api.py:60-100](file://agent_api.py#L60-L100)
- [agent_mcp.py:40-70](file://agent_mcp.py#L40-L70)

耦合关系说明：

- `agent_mcp.py` 通过 `getattr(A, fn_name)` 动态调用 `agent_api.py` 的同名函数，因此两条链路不可能行为不一致。
- `agent_api.py` 的 token 热缓存基于文件 mtime，变更后立即生效，无需重启。
- `server.py` 用 `try/except` 包裹 `zwcad_bridge` 与 `mcp_tools` 的导入，任一侧缺失只会进入“联动不可用”分支，不影响主链路。
- 外部 agent 层整体禁用时抛出 `503` 并给出明确提示，而非静默拒绝。

**本节来源**
- [server.py:30-50](file://server.py#L30-L50)
- [server.py:2758-2765](file://server.py#L2758-L2765)
- [agent_mcp.py:40-100](file://agent_mcp.py#L40-L100)
- [agent_api.py:120-190](file://agent_api.py#L120-L190)

---

### 七、性能考虑

- **GZip 压缩**：启用 `GZipMiddleware(minimum_size=512)`，JS/CSS 体积从约 250KB 降至约 30KB。
- **上传分块**：`/api/upload/{sid}` 以 1MB 块循环读取，超 `MAX_UPLOAD_BYTES=50MB` 立即终止，避免整文件驻留内存。
- **SSE 心跳**：`/api/task/{sid}/events` 空闲超过 15 秒才发 `ping`，降低网络开销。
- **缩略图阈值**：默认 `THUMB_TARGET_BYTES = 200KB`；未装 Pillow 时退回原图 base64。
- **任务并发**：`TASK_MAX_SUSPENDED = 1`，同时仅允许一个未结束任务（含跨进程锁检查）。
- **事件回放**：SSE 以批量 snapshot 方式推进游标 `idx`，不断线即不重复推送。
- **会话存储**：`save_session` 只写 `session.json`，大附件不随消息落盘。

**本节无小节来源**（均为通用建议）。

---

### 八、故障排查指南

| 现象 | 可能原因 | 定位位置 |
| --- | --- | --- |
| 401 `请先输入准许 ID` | Cookie 未下发或过期；请求头缺少 token | `_verify_access` |
| 409 `本会话已有未结束的任务` | 已有 run.alive 存在 | `start_task` |
| 409 `最多只允许 1 个挂起任务` | 本进程或另一个进程持有任务 | `start_task` / `_foreign_live_run` |
| 404 `该会话没有可连接的任务运行` | 进程重启后内存中没有 RUN 记录 | `task_events` / `task_state_view` |
| 400 `温度必须在 0 ~ 2 之间` | `temperature` 越界 | `put_settings` |
| 400 `至少要提供一个要修改的字段` | memory 设置为空 patch | `put_memory_settings` |
| 409 `任务正在执行中，当前没有待应答的检查点` | `status != waiting` | `respond_task` |
| 409 `当前这一步不是参数表单` | checkpoint mode 非 form/guide/multi_guide | `import_input_data` |
| 503 `外部 agent 接口未启用` | `agent_tokens` 未配置 | `need()` |
| 403 `路径不在白名单` | `agent_upload_roots` 未放行 | `_upload_roots` |
| 诊断 ZWCAD 联动 | 查看 `/api/zwcad/documents` 的 `link.mode` | `_zwcad_live` |

调试技巧：

- 先看 `GET /api/agent/hello`（无需 token）确认当前能力组与工具挂载情况。
- 用 `GET /api/task/{sid}/state` 对比 `GET /api/task/{sid}/events` 的最新增量，快速定位“界面 vs 事件”差异。
- 控制台输出使用 `GET /api/task/{sid}/console?tail=200` 获取最近 N 行，而不是反复回放 events。
- 外部 agent 报错关注返回的 `{error,detail}`，它保留了 FastAPI `HTTPException` 的 `status_code`，形如 `"http_409"`。

**小节来源**
- [server.py:1702-1765](file://server.py#L1702-L1765)
- [server.py:1854-1911](file://server.py#L1854-L1911)
- [agent_api.py:120-190](file://agent_api.py#L120-L190)
- [agent_mcp.py:40-80](file://agent_mcp.py#L40-L80)

---

### 九、结论

- **HTTP REST API** 集中在 `server.py`，覆盖访问控制、设置、任务运行、会话、上传、ZWCAD 联动、Manager 对话与静态资源；鉴权统一由 `_verify_access` 守卫。
- **SSE 事件流** 是任务运行与对话的主管道，事件名规范完整，心跳保活与回放游标机制使“断线/切对话/刷新页面”都能无缝接续。
- **外部 Agent 接入层** 通过 `agent_api.py` 提供 `/api/agent/*`，并以 `agent_mcp.py` 的 MCP 工具原样复用同一实现；`GET /api/agent/hello` 是无需 token 的能力机读总入口。
- **框架内核门面** `StepIO` 通过 `framework/api.py` 统一 re-export，配合 `console.py` 的 `io.console` / `io.program`，让任务代码只依赖公开契约而不触碰内部模块。

对于新增端点，推荐遵循既有模式：HTTP 路由放在 `server.py` 对应分区、Agent 接入放在 `agent_api.py` 并以同名函数暴露、MCP 工具通过 `_run("同名函数")` 桥接，从而保证三方行为始终一致。

**本节无小节来源**（总结性内容）。