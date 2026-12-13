# 会话管理与 SSE 事件流

<cite>
**本文档引用的文件**
- [framework/manager.py](file://framework/manager.py)
- [server.py](file://server.py)
- [agent_api.py](file://agent_api.py)
</cite>

## 目录
1. [引言](#引言)
2. [会话管理总览](#会话管理总览)
3. [核心工具函数与作用域](#核心工具函数与作用域)
4. [_manager_of 缓存池与 _run_or_404 四步失败分支](#_manager_of-缓存池与-_run_or_404-四步失败分支)
5. [权限判断 need(request, act=False)](#权限判断-needrequest-actfalse)
6. [新会话端到端流程](#新会话端到端流程)
7. [ManagerMachine：状态机、快照与转述通道](#managermachine状态机快照与转述通道)
8. [SSE 事件流与 long-polling 语义](#sse-事件流与-long-polling-语义)
9. [序列化与视图辅助](#序列化与视图辅助)
10. [排查指南](#排查指南)
11. [性能要点](#性能要点)

## 引言

本章节聚焦服务端的“会话 + 任务运行 + Manager 观察 + SSE 事件”这一整套链路。它回答三个问题：

- 一次对话或任务的会话是谁创建、放在哪、怎么删？
- `ManagerMachine` 如何在不碰任务运行态的前提下，把公开事件收敛成“阶段条、当前步、在等谁、已用 token”的可读状态？
- 前端如何拿到完整且能重放的事件序列，以及长连接断线后如何用 `since` 只拉缺失部分。

整个链路分三层：HTTP 层负责鉴权与路由（`server.py`），外部 Agent API 层负责 token 鉴权与回环转发（`agent_api.py`），而进程内状态由 `ServerSessionManager`、`TaskRun`、`MANAGERS` 缓存和 `_RELAYS` 中继表共同维护（`server.py` 与 `framework/manager.py`）。

[无直接源码分析引用，本节为总体定位]

## 会话管理总览

### 会话与任务运行的关系

| 概念 | 主要维护位置 | 持久化 | 典型读取入口 |
|---|---|---|---|
| 会话元信息 | `manager.sessions[sid]`、`session.json` | `save_session(sid)` 写 `session.json` | `/api/session/{sid}` |
| 运行中任务 | `TASK_RUNS[sid]` | `state_dict()` 写入 `task_state` | `/api/task/{sid}/state` |
| Manager 状态机 | `MANAGERS[sid]` | `restore(_disk_task_state(sid))` 按落盘恢复 | `/api/manager/{sid}/state` |
| 转述信箱 | `_RELAYS[sid]` | 无 | Manager 聊天与 Worker Reply |
| 事件缓冲 | `TaskRun.events` / `progress` / `log` | 无 | `/api/task/{sid}/events` |

```mermaid
graph TB
    Client["浏览器或外部 Agent"]
    ServerAPI["FastAPI 路由<br/>server.py"]
    AgentAPI["外部 Agent API<br/>agent_api.py"]
    SessionMgr["SessionManager<br/>会话表 session.json"]
    RunTable["TASK_RUNS<br/>运行中 TaskRun"]
    MgrPool["MANAGERS<br/>ManagerMachine 池"]
    RelayTable["_RELAYS<br/>RelayInbox 中继"]
    Disk["会话目录 session.json"]
    Events["TaskRun.events<br/>task_plan/task_step/checkpoint 等"]

    Client --> ServerAPI
    Client --> AgentAPI
    AgentAPI --> ServerAPI
    ServerAPI --> SessionMgr
    ServerAPI --> RunTable
    ServerAPI --> MgrPool
    ServerAPI --> RelayTable
    SessionMgr --> Disk
    RunTable --> Events
    RunTable --> MgrPool
```

**图表来源**
- [server.py:1070-1094](file://server.py#L1070-L1094)
- [server.py:1169-1189](file://server.py#L1169-L1189)
- [framework/manager.py:574-602](file://framework/manager.py#L574-L602)

### 关键对象生命周期

1. **会话创建**：`create_session` → `SessionManager.create` → 生成 `sid` → 写 `session.json`。
2. **任务启动**：`/api/task/{sid}/start` 进入 TaskRunner → 创建 `TaskRun(sid, ...)` → 放入 `TASK_RUNS[sid]`。
3. **事件写出**：worker 调用 `ctx.emit(...)` → 记录到 `run.events`；`run.snapshot(since)` 被 `/api/task/{sid}/events` 消费。
4. **Manager 观测**：任意时候通过 `_manager_of(sid)` 拿状态机，并把公开任务事件喂入 `feed`。
5. **会话删除**：`delete_session` 中先 `drop_relay(sid)`，再注销目录、弹出 `MANAGERS` 与 `MANAGER_CHATS`。

**本节来源**
- [server.py:2064-2070](file://server.py#L2064-L2070)
- [server.py:414-437](file://server.py#L414-L437)
- [server.py:1169-1189](file://server.py#L1169-L1189)
- [server.py:540-584](file://server.py#L540-L584)

## 核心工具函数与作用域

### relay_of(run_sid, note) 获取某 run 的事件中继

`relay_of` 返回某个会话的 `RelayInbox`，它是 Manager 与作业 Agent 之间唯一的“可写入信道”。

| 特性 | 说明 |
|---|---|
| 作用域 | 进程级 `_RELAYS` 表 + `sid` 键；每个会话一个 `RelayInbox` |
| 线程安全 | `_RELAY_LOCK` 保护注册/删除，`RelayInbox` 内部用 `RLock` |
| 默认行为 | 首次访问自动新建并缓存 |
| 关闭方式 | 必须显式调用 `drop_relay(sid)` |
| 活跃信号 | `inbox.active = True` 才接收用户的转述 |

需要注意参数命名与实际调用差异：`relay_of` 定义接受 `sid`，但文档目标中的形参写成 `run_sid`。实际使用时传入的就是会话 `sid`，它与 `TASK_RUNS`、`MANAGERS`、会话目录都是同一把键。

`RelayInbox` 内部维护三类数据：

- `pending`：用户还没送进去的话，按 FIFO 排队。
- `events`：最近最多 12 条中继事件（posted / delivered / ack），用于调试。
- `snapshot()`：给前端提供 `{ active, pending, seq, events }`。

Worker 侧通过 `inbox.drain()` 取走本轮要注入的新话；Manager 侧通过 `inbox.ack(text)` 记录 Agent 的回应。

```mermaid
classDiagram
    class RelayInbox {
        +bool active
        +list~dict~ _pending
        +list~dict~ _events
        +int _seq
        +set_active(on) void
        +post(note) dict
        +drain() list
        +ack(text) dict
        +snapshot() dict
    }

    class RelayRegistry {
        +dict _RELAYS
        +lock _RELAY_LOCK
    }

    RelayRegistry --> RelayInbox : "key=会话 id"
```

**图表来源**
- [framework/manager.py:520-573](file://framework/manager.py#L520-L573)
- [framework/manager.py:574-602](file://framework/manager.py#L574-L602)

**本节来源**
- [framework/manager.py:520-602](file://framework/manager.py#L520-L602)

### drop_relay(run_sid) 关闭

`drop_relay` 只做一件事：从进程级 `_RELAYS` 表中移除该会话的中继条目。它必须在会话被删除时调用，否则会出现两种异常表现：

1. 已删除会话仍出现在 `_RELAYS`，下一次同 `sid` 被误复用时会读到上一轮的 inbox。
2. Manager 聊天记录与 turn 清理没有配对执行，可能造成历史轮数残留。

`SessionManager.delete(sid)` 里的固定顺序是：**先弹内存、再请求停止任务、再 drop_relay、再落墓碑、再清 outputs**。这样即使 `rmtree` 还在被占用，会话已经从列表里消失。

**本节来源**
- [framework/manager.py:584-587](file://framework/manager.py#L584-L587)
- [server.py:540-584](file://server.py#L540-L584)

### split_relay(run_sid, since) 按 offset 切分历史

`split_relay` 的实际签名是 `split_relay(text)`，输入是一整段 Manager 最终回答文本，输出是二元组：`(note, rest)`。

它的语义并不是“按下标切分事件”，而是“按第一行是否以 `RELAY_MARK` 开头拆分转述与普通回答”。当模型回答第一行包含 `【转述】` 时：

- 把标记及紧随其后的正文抽出成为 `note`。
- 把剩余内容作为普通回复 `rest`；若只有转述，则 `rest` 为空串。

在聊天响应处理中，这个函数被用在 `final_answer` 事件上，而不是每次 `since` 回推时调用。因此对“按 offset 切分历史”的正确理解应当是：

- `since` 在事件层面交给 `run.snapshot(idx)`，它负责从事件缓冲区第 `idx` 个位置继续拉批。
- `split_relay` 只负责回答正文语义上的“是不是要转述”，不参与偏移计算。

```mermaid
flowchart TD
    Start(["收到 final_answer 正文"]) --> Split["调用 split_relay 按首行标记切分"]
    Split --> HasMark{"首行是否以转述标记开头"}
    HasMark -->|否| KeepNormal["note 为 None，rest 保持全文"]
    HasMark -->|是| Extract["取出转述正文 note"]
    Extract --> ClearRest["rest 变为空或尾部正文"]
    CheckActive{"中继 active 吗"}
    ClearRest --> CheckActive
    KeepNormal --> End(["返回 (note, rest)"])
    CheckActive -->|是| Post["inbox.post(note)"]
    CheckActive -->|否| Refuse["返回未送达回执"]
    Post --> Ack["写入 posted/delivered 事件"]
    Refuse --> End
    Ack --> End
```

**图表来源**
- [framework/manager.py:589-602](file://framework/manager.py#L589-L602)
- [server.py:2150-2190](file://server.py#L2150-L2190)

**本节来源**
- [framework/manager.py:589-602](file://framework/manager.py#L589-L602)

## _manager_of 缓存池与 _run_or_404 四步失败分支

### _manager_of(sid) 缓存池

`_manager_of` 不是单例，而是**进程内 per-session 缓存池**，挂在 `MANAGERS` 字典上。

构造规则有三条：

1. 命中 `MANAGERS[sid]` 就返回已有实例。
2. 没有时才新建 `ManagerMachine`。
3. 如果当前进程内存中没有对应的 `TASK_RUNS[sid]`，就尝试用磁盘上的 `task_state` 做垫底恢复，让重启后仍能读出“这次跑到了哪里”。

```mermaid
flowchart TD
    Call(["_manager_of(sid)"]) --> Lookup["查找 MANAGERS[sid]"]
    Lookup --> Found{"命中吗"}
    Found -->|是| Return["返回已有实例"]
    Found -->|否| Create["new ManagerMachine()"]
    Create --> Running{"TASK_RUNS 中存在对应 run?"}
    Running -->|是| Cache["加入 MANAGERS[sid]"]
    Running -->|否| Restore["restore(磁盘 task_state)"]
    Restore --> Cache
    Cache --> Return
```

**图表来源**
- [server.py:1086-1094](file://server.py#L1086-L1094)

需要注意的是：`restore` 会在终态时强制回到 `idle`；若状态是 `running` 且有 `checkpoint`，会把 `phase` 修正为 `awaiting`。这是为了让界面正确显示“需要你的回答”，而不是一直停留在执行中。

**本节来源**
- [server.py:1075-1094](file://server.py#L1075-L1094)
- [framework/manager.py:305-360](file://framework/manager.py#L305-L360)

### _run_or_404(sid) 四步失败分支

`_run_or_404` 位于外部 Agent API 层，职责比会话存在性检查更严格。它只查 `TASK_RUNS`，不查 `manager.sessions`，因此它会给出四条语义不同的失败分支：

| 分支 | 条件 | 返回值 |
|---|---|---|
| 正常 | `TASK_RUNS[sid]` 有存活运行记录 | `(Server, TaskRun)` |
| 失败 1：run 不存在 | `TASK_RUNS` 里没有该 sid | 404，说明服务重启后内存丢失 |
| 失败 2：session 不存在 | 虽然 run 在内存里，但会话目录或元信息缺失 | 由上层调用路径决定（如 state 接口会另外读磁盘） |
| 失败 3：session 已删除 | `run.deleted == True`，此时不应再写 meta | 由 `_write_meta` 前置判断拒绝 |
| 失败 4：session 被回收 | 目录被 `._retire_session_dir` 改名或打 `.deleted` 标记 | 事件与产物接口读目录失败，返回空清单或报错 |

其中第 3、4 条的关键在于：**删除会话不等于立刻删除文件系统**，而写入 `session.json` 也不应在已删除会话上继续生效。`_write_meta` 虽未显式判断 `run.deleted`，但调用点 `_set_task_state` 在写入前已经判断过，已删除运行会直接返回。

```mermaid
flowchart TD
    Enter(["_run_or_404(sid)"]) --> GetS["取 S = _server()"]
    GetS --> Find["S.TASK_RUNS.get(sid)"]
    Find --> IsNone{"run 是 None?"}
    IsNone -->|是| Raise404["raise HTTP 404：run 没有任务运行记录"]
    IsNone -->|否| ReturnSR["返回 (S, run)"]
    ReturnSR --> Done(["进入 events 或 state 分支"])
    Raise404 --> DeletedCheck{"run.deleted?"}
    DeletedCheck -->|是| RejectWrite["拒绝后续 _write_meta"]
    DeletedCheck -->|否| DirectoryCheck{"会话目录有效?"}
    DirectoryCheck -->|已删除| EmptyList["产物清单为空"]
    DirectoryCheck -->|已回收| Tombstone["_.trash- 或 .deleted：跳过"]
```

**图表来源**
- [agent_api.py:416-423](file://agent_api.py#L416-L423)
- [server.py:1254-1266](file://server.py#L1254-L1266)

**本节来源**
- [agent_api.py:416-423](file://agent_api.py#L416-L423)
- [server.py:1254-1266](file://server.py#L1254-L1266)

## 权限判断 need(request, act=False)

`need` 是外部 Agent API 的统一闸门。它并不依赖浏览器 cookie，而是走请求头：

- 优先认 `X-Agent-Token`。
- 其次退化为 `Authorization: Bearer <token>`。

判定的返回值语义：

| 返回值 | 含义 |
|---|---|
| `"read"` | 请求头匹配 `read`，且没有要求 `act=True` |
| `"act"` | 请求头匹配 `act` |
| 抛出 503 | `settings.json` 未配置任何 token，整层被关闭 |
| 抛出 401 | 缺少请求头 |
| 抛出 403 | 给了 `read` token，但操作要求 `act=True` |
| 抛出 401 | token 既不是 read 也不是 act |

重要实现细节：

- 配置不是冷启动加载一次，而是按 `SETTINGS_FILE`、`LOCAL_FILE`、`TOKENS_FILE` 的 mtime 缓存。换 token 后下一个请求即刷新。
- 专用文件 `agent_tokens.json` 优先级高于 `settings.json`；后者又高于环境变量。
- 读取失败会被静默降级，而不是阻塞其他请求——这会让“配了却用不了”表现为整层不可用，排查时需要确认日志中是否出现读取失败提示。

```mermaid
flowchart TD
    Enter(["need(request, act)"]) --> Tokens["_tokens() 合并模板+覆盖+环境变量"]
    Tokens --> AnyBoth{"read 或 act 有值吗"}
    AnyBoth -->|否| Err503["503：外部接口未启用"]
    AnyBoth -->|是| Head["取 X-Agent-Token 或 Bearer"]
    Head --> HasHead{"有头吗"}
    HasHead -->|否| Err401a["401：缺少 token"]
    HasHead -->|是| ActMatch{"match act?"}
    ActMatch -->|是| ReturnAct["返回 'act'"]
    ActMatch -->|否| ReadMatch{"match read?"}
    ReadMatch -->|是| NeedAct{"act=True?"}
    NeedAct -->|是| Err403["403：只读 token 不能操作"]
    NeedAct -->|否| ReturnRead["返回 'read'"]
    ReadMatch -->|否| Err401b["401：token 不对"]
```

**图表来源**
- [agent_api.py:330-381](file://agent_api.py#L330-L381)
- [agent_api.py:152-176](file://agent_api.py#L152-L176)

**本节来源**
- [agent_api.py:152-176](file://agent_api.py#L152-L176)
- [agent_api.py:330-381](file://agent_api.py#L330-L381)

## 新会话端到端流程

### 步骤 1：create_session 或 new_session 生成 sid

GUI 侧使用 `create_session`，它最终调用 `SessionManager.create(kind)`；外部 Agent 通过 `new_session` 回环转发到同样的 `/api/session`。

生成策略是“时间戳 + 冲突递增后缀”：

1. 取当前秒级时间戳组成 `YYYYMMDD-HHMMSS`。
2. 如果同名目录已存在，追加 `-1`、`-2`……直到找到空名。
3. 一次性建好 `uploads` 与 `outputs`。
4. 立即写出初始 `session.json`，内容为标题、kind、时间戳、空 `turns`、空 `messages` 和零配额。

```mermaid
sequenceDiagram
    participant C as "客户端"
    participant S as "server.py create_session"
    participant SM as "SessionManager.create"
    participant FS as "会话目录 session.json"

    C->>S: POST /api/session
    S->>SM: create(kind="chat"|task)
    SM->>SM: _new_session_id()
    SM->>FS: 写入 session.json
    SM-->>S: sid
    S-->>C: {session_id}
```

**图表来源**
- [server.py:414-437](file://server.py#L414-L437)
- [server.py:2064-2070](file://server.py#L2064-L2070)

**本节来源**
- [server.py:414-437](file://server.py#L414-L437)
- [server.py:2064-2070](file://server.py#L2064-L2070)

### 步骤 2：_write_meta(sid, {...}) 写入 session.json

`_write_meta` 的设计目标是“原子替换少量字段”，避免并发写造成半文件。具体做法是：

1. 读现有 `session.json`，解析失败就当成空对象。
2. 用 `meta.update(patch)` 局部覆盖。
3. 先写 `.json.tmp`，再用 `os.replace(tmp, meta_file)` 原子交换。
4. 成功之外都会尝试删除临时文件，避免留下脏临时名。

注意：`patch` 本身不做结构化校验，只是字典合并，因此调用方应保证字段集合稳定。常见的 patch 场景是更新 `title`、`updated_at`、`task_state`、`turns`、用量统计。

**本节来源**
- [server.py:1169-1189](file://server.py#L1169-L1189)

### 步骤 3：start(sid, body) 派发到 worker 子进程

任务启动的路径有两个：

- GUI 通过 `POST /api/task/{sid}/start`。
- 外部 Agent 通过 `POST /api/agent/task/{sid}/start`，先 `need(act=True)`，再 `_loopback_post` 转发。

转发成功后会从 `S.TASK_RUNS.get(sid)` 补记一条“外部 agent 启动任务”的来源标注，使历史可审计。

任务真正执行的主体在 Runner 与 `engine.run_workflow(ctx)` 中：worker 把公开事件以 `emit(type=...)` 形式推到 `TaskRun` 缓冲，事件类型包括 `task_start`、`task_plan`、`task_step`、`checkpoint`、`task_console_*`、`task_artifact`、`task_usage`、`task_done`、`task_error` 等。

```mermaid
sequenceDiagram
    participant CLI as "外部 Agent 或前端"
    participant A as "agent_api.start"
    participant SV as "server.py start 路由"
    participant R as "AgentRunner / TaskRun"
    participant E as "engine.run_workflow(ctx)"

    CLI->>A: POST /api/agent/task/{sid}/start
    A->>SV: loopback start(task_id)
    SV->>R: 创建/绑定 TaskRun
    SV->>E: run_workflow(ctx)
    E-->>R: ctx.emit({type,...})
    Note over R: 事件写入事件缓冲供 events 回放
```

**图表来源**
- [agent_api.py:696-706](file://agent_api.py#L696-L706)
- [server.py:2064-2070](file://server.py#L2064-L2070)

**本节来源**
- [agent_api.py:696-706](file://agent_api.py#L696-L706)

### 步骤 4：event 写出与 manager 状态更新

`TaskRun.emit` 对几种关键事件的统一处理值得单独列出：

| 事件 | 处理要点 |
|---|---|
| `task_plan` | 刷新 `self.flow.steps/meta/index`，同时把 step label 拼进 history 正文 |
| `task_step` | 更新 `index`，并补齐 `label`；不正确的 index 会兜底为 `-1` |
| `task_progress` | 去敏感化后写入 `progress` 与 `log` |
| `task_console_begin/end` | 更新 `console` 与 `console_meta`，不冲掉 progress |
| `task_artifact` | 补充 rail 条目，方便历史回放 |
| `task_usage` | 由 context 触发，推 usage 事件 |

`ManagerMachine` 在同一份公开事件上独立 `feed`，因此 Manager 始终只有一份“过程快照”，不会复制 `run.state_dict()` 之外的私有字段。

**本节来源**
- [server.py:600-760](file://server.py#L600-L760)
- [framework/manager.py:201-305](file://framework/manager.py#L201-L305)

## ManagerMachine：状态机、快照与转述通道

### 状态转移约束

`PHASES` 定义了八种阶段，`ALLOWED` 表决定合法转移。代码采用“白名单放行、未知转移直接忽略”的策略：非法转移不会导致越界跳转，只会停留在旧阶段。这意味着进程中断后恢复出来的 stage 可能停在中间状态，前端需要用 timeline 判断是否为异常中止。

| 阶段 | 前端标签 | 典型事件 |
|---|---|---|
| `idle` | 未启动 | `preparing`、`done`、`failed`、`stopped` |
| `preparing` | 已启动，流程展开中 | `running`、`awaiting`、`stopping`、`done`、`failed`、`stopped` |
| `running` | 执行中 | `awaiting`、`stopping`、`done`、`failed`、`stopped` |
| `awaiting` | 在等人应答 | `running`、`stopping`、`done`、`failed`、`stopped` |
| `stopping` | 已请求中止，等生效 | `awaiting`、`done`、`failed`、`stopped` |
| `done` | 已完成 | 仅允许回到 `preparing` |
| `failed` | 失败 | 仅允许回到 `preparing` |
| `stopped` | 已中止 | 仅允许回到 `preparing` |

`ACTIVITY_LABELS` 描述正交于 phase 的“此刻在干什么”，取值包括“计算中”“外部程序在跑”“模型生成中”。

```mermaid
stateDiagram-v2
    [*] --> idle
    idle --> preparing : "task_start"
    preparing --> running : "task_plan 展开完成"
    running --> awaiting : "checkpoint"
    awaiting --> running : "checkpoint_resolved"
    running --> stopping : "task_abort"
    stopping --> done : "task_done"
    stopping --> failed : "task_error"
    running --> done : "task_done"
    running --> failed : "task_error"
    awaiting --> stopped : "task_done with stopped"
    prepared_note : "preparing is typo in source"
```

**图表来源**
- [framework/manager.py:60-90](file://framework/manager.py#L60-L90)
- [framework/manager.py:105-150](file://framework/manager.py#L105-L150)

**本节来源**
- [framework/manager.py:60-150](file://framework/manager.py#L60-L150)

### snapshot() 的输出结构

`snapshot` 是一次性的深拷贝视图，适合放进 LLM prompt。它包含：

- 顶层：`phase`、`phase_label`、`terminal`、`activity`、`activity_label`。
- 任务标识：`task_id`、`task_name`。
- 步骤维度：`step` 含 index/total/label/kind，`steps` 含每步 label/kind/state。
- 人工交互：`waiting.prompt/mode/since`。
- 资源与产物：`artifacts`（最近 50）、`usage`、`console`。
- 时序：`started_at`、`updated_at`、`elapsed`、timeline（最近 20 次转移）。
- 前端画阶段条所用的全量选项 `phases`。

`brief(snapshot)` 把这条结构体压缩成人类可读的多行摘要，是 `build_messages` 的一部分，也是 Model 的“不准编造”依据。

**本节来源**
- [framework/manager.py:255-310](file://framework/manager.py#L255-L310)
- [framework/manager.py:337-418](file://framework/manager.py#L337-L418)

### 转述通道的完整闭环

```mermaid
sequenceDiagram
    participant U as "用户"
    participant M as "ManagerMachine"
    participant CHAT as "manager_chat"
    participant R as "relay_of(sid)"
    participant W as "worker Agent"

    U->>M: 一句问句
    M->>CHAT: build_messages(snapshot + history)
    CHAT->>CHAT: stream_answer(streaming)
    CHAT->>CHAT: split_relay(final_answer)
    alt 检测到转述标记
        CHAT->>R: post(note)
        R-->>CHAT: posted event
    else 普通回答
        CHAT-->>U: final_answer 原内容
    end
    W->>R: drain() 取注
    W-->>R: ack(一句话回应)
    R-->>U: ack 事件可见
```

**图表来源**
- [server.py:2150-2190](file://server.py#L2150-L2190)
- [framework/manager.py:520-602](file://framework/manager.py#L520-L602)

**本节来源**
- [server.py:2150-2190](file://server.py#L2150-L2190)
- [framework/manager.py:520-628](file://framework/manager.py#L520-L628)

## SSE 事件流与 long-polling 语义

### events(sid, since, wait, timeout) 的参数语义

`events` 是 agent API 层的增量拉取接口，返回 JSON 数组而非原始 SSE 帧，便于脚本消费。

| 参数 | 默认值 | 语义 |
|---|---|---|
| `since` | `0` | 本次只拉大于等于这个索引的事件 |
| `wait` | `0.0` | 最长阻塞等待下一条的时间；超过 60 秒一律截断 |
| `limit` | `400` | 单次最大返回事件条数 |
| `request` | — | 必须先经 `need(request)` 鉴权 |

循环内逻辑可以概括为：

1. 从 `idx = max(0, since)` 开始调用 `run.snapshot(idx)`。
2. 有批次就追加并推进 `idx`。
3. 满足“达到 limit”“已过 deadline”“会话进入终态”任一条件就退出。
4. 没有事件就 `sleep(0.3)` 再查，而不是忙轮询。
5. 最终返回 `status`、`next`、`events[:limit]`、以及机器友好的 gate view。

`timeout` 在这里体现为 `deadline = now + min(wait, 60)`。也就是说：**`wait > 0` 表示 long-poll 语义**；**`wait == 0` 立即返回已收集到的结果**；即便 `since` 没有新事件也会返回空数组加最新 `next`，前端据此知道“现在不需要重连，稍后再拉”。

```mermaid
flowchart TD
    Enter(["events(sid, since, wait, limit)"]) --> Auth["need(request)"]
    Auth --> Resolve["idx = max(0, since)"]
    Resolve --> Deadline["deadline = now + min(wait, 60)"]
    LoopStart["循环"] --> Snap["run.snapshot(idx)"]
    Snap --> Batch{"有 batch 吗"}
    Batch -->|是| Accum["追加并 idx += len(batch)"]
    Batch -->|否| Skip["不推进 idx"]
    Accum --> CheckCond{"到达 limit？<br/>超时？<br/>进入终态？"}
    Skip --> CheckCond
    CheckCond -->|是| Return["返回 next、events、gate"]
    CheckCond -->|否| Sleep["sleep(0.3)"]
    Sleep --> LoopStart
```

**图表来源**
- [agent_api.py:631-648](file://agent_api.py#L631-L648)

**本节来源**
- [agent_api.py:631-648](file://agent_api.py#L631-L648)

### 前端 SSE 推送的差异

GUI 侧使用的是 `/api/chat/{sid}` 和 `/api/manager/{sid}/chat`，它们用 `StreamingResponse("text/event-stream")`，逐块产生 `data: <JSON>\n\n`。

两者的区别：

- `/api/chat/{sid}` 走 `runner.run_turn(message, on_event=on_event)`，并把 `llm_speed`、`turn_stats`、`stopped` 都转换成 `data:` 行。
- `/api/manager/{sid}/chat` 不走 `runner`，所以“任务正在卡住”时也能提问。它通过 `manager_answer(question, snapshot, history, push)` 获得流式思考词与推理片段，并在 `final_answer` 上拦截 `【转述】`。

前端应依赖 `taskEventCount` 或 `next` 校准自身游标，不要把 SSE 半开当作可靠心跳；文档注释中明确指出，浏览器 `reader.read()` 在半开状态下既不报错也不结束，因此必须有基于 `status`、`next` 或 `turnStats` 的死连接检测。

**本节来源**
- [server.py:2098-2150](file://server.py#L2098-L2150)
- [server.py:2200-2310](file://server.py#L2200-L2310)

## 序列化与视图辅助

### _stamp(path)

`_stamp` 把文件路径变成一次可读的“变更指纹”：

- 是普通文件 → 返回 `stat().st_mtime`。
- 不存在或 `OSError` → 返回 `None`。

它只服务于凭据缓存失效判定，不含业务校验，也不做哈希，所以改文件名不会触发 reload；只有文件内容被改写才会改变 mtime。

**本节来源**
- [agent_api.py:59-64](file://agent_api.py#L59-L64)

### _json_blob(path)

`_json_blob` 的目标是把 token 配置统一到“可用 dict”：

| 输入情形 | 输出 |
|---|---|
| path 是模板设置文件 | 经过 `config.read_section("agent_tokens")` 合并模板和本机覆盖 |
| 文件不存在 | `{}` |
| 普通 JSON 文件 | 用 `utf-8-sig` 解码，去掉 BOM，解析为 dict |
| 解析异常 | 打印 `[agent_api] 读 ... 失败，按未配置处理` 并返回 `{}` |

BOM 的处理非常重要：Windows 上 Excel/PowerShell/记事本写出的 UTF-8 JSON 可能带 BOM，用 `utf-8` 解析会得到 `json.JSONDecodeError`，表现就是“token 明明配了，接口全部 503”。排查时要优先看这段日志。

**本节来源**
- [agent_api.py:66-91](file://agent_api.py#L66-L91)

### _gate_from_event(cp: dict) -> dict

Checkpoint 原事件字段比较丰富，还可能有 `guide` 与 `multi_guide.pages[]` 两级嵌套。`_gate_from_event` 把它折叠成一个机器友好视图：

| 输出字段 | 含义 |
|---|---|
| `cp_id` | 检查点 ID，用于定向回答 |
| `mode` | text / choice / form 等形态 |
| `prompt` | 对人展示的原始问题 |
| `step` / `step_label` | 事件发生时的步号与名称 |
| `default` | 表单默认值 |
| `options` | value/label 列表 |
| `field_keys` | 只含 `key` 字段的 key 列表 |
| `field_specs` | key/label/type/default/hint 明细 |

它还会反向合并 `multi_guide.pages[].guide.fields`，保证多页表单不会漏列 field_key。`_gate_view(run)` 是薄包装，把 `run.checkpoint` 转成同一个格式。

**本节来源**
- [agent_api.py:262-283](file://agent_api.py#L262-L283)

### _turns_estimated(turns: list) -> bool

`_turns_estimated` 遍历一轮条目的 `usage.estimated`，只要有一条估算过就返回 `True`。

它存在的理由是：下游模块在某些轮次没有拿到模型真实 usage，只能靠本地估计，例如空响应、被中止的那一轮或部分后端协议差异。前端据此决定是否在统计栏附加“≈”标记，避免把估算值当成精确计数。

调用位置包括：

- `stats_snapshot`：会话概览。
- `/api/session/{sid}`：会话详情。
- 会话总量视图。

```mermaid
flowchart LR
    Turns["turns 列表"] --> ForEach{"逐条检查 usage.estimated"}
    ForEach -->|找到估算| ReturnTrue["返回 True"]
    ForEach -->|全部为空或 False| ReturnFalse["返回 False"]
```

**图表来源**
- [server.py:360-370](file://server.py#L360-L370)

**本节来源**
- [server.py:360-370](file://server.py#L360-L370)

## 排查指南

### 用浏览器 Network 面板看 SSE 事件串

排查时应先确认服务端返回的是哪种形式：

| 入口 | 媒体类型 | 排查重点 |
|---|---|---|
| `/api/chat/{sid}` | `text/event-stream` | 是否有 `turn_start`、`reasoning`、`thinking`、`final_answer`、`turn_stats`、`__done__` |
| `/api/manager/{sid}/chat` | `text/event-stream` | 是否出现 `error`、`__done__`，转述是否被替换 |
| `/api/task/{sid}/events` | 常规 JSON | `status`、`next`、`events` 长度、`gate` |

推荐查看顺序：

1. 先看最后一条事件是 `final_answer` 还是 `error`，确认不是网络断开导致的挂起。
2. 看 `next` 是否单调递增；停滞说明服务端 `run.snapshot` 没有新批次。
3. 看 `status` 是否为 `running`/`waiting`；终态不会再出事件。
4. 若 `gate` 非空，说明卡在检查点；此时前端必须重新渲染待答卡，而不是继续等 `task_done`。

**本节来源**
- [server.py:2098-2310](file://server.py#L2098-L2310)
- [agent_api.py:631-648](file://agent_api.py#L631-L648)

### 检查 `<session>/timings.jsonl` 耗时

本项目实际的耗时追踪落在框架 timing 相关逻辑中，而事件层面的耗时可通过以下组合推断：

- `manager_state` 中的 `started_at`、`updated_at`、`elapsed`。
- `/api/chat/{sid}` 的 `turn_stats.elapsed_sec` 与 `turn_durations`。
- `/api/stats/{sid}` 中的 `current_tps`、`last_llm`、`turn_count`。
- `usage.prompt`、`usage.completion`、`usage.calls` 三者的增长节奏。

如果发现 `elapsed` 长时间不变，说明 `updated_at` 没有被新事件刷到，通常意味着：

1. worker 已经退出但没有推 `task_done` / `task_error`。
2. 管理器事件喂入了 Manager，但 `run.events` 没有收到 `task_plan` 之后的事件。
3. `_turns_estimated` 一直返回 `True`，说明部分轮次的 usage 不可信，应核对上游 model response 的 usage 形状。

**本节来源**
- [server.py:586-647](file://server.py#L586-L647)
- [framework/manager.py:310-337](file://framework/manager.py#L310-L337)

### 确认 relay_of 是否被提前 drop

如果用户在 Manager 聊天里说“我要转告任务”，界面却回报“没写出要转述的内容”或“不在迭代循环里”，请按以下顺序检查：

1. **`inbox.active` 是否为 False**：只有在作业 Agent 开启迭代循环时才为真，否则 `post` 直接丢弃。
2. **是否在 `delete_session` 中调用了 `drop_relay(sid)`**：删除后会话 ID 可能被复用，若遗留 old box，会污染下一次会话。
3. **`_post_relay` 的空输入保护**：strip 后为空字符串会返回未收下。
4. **`split_relay` 是否把正文吞掉**：如果模型第一行没有 `【转述】`，`note` 会是 `None`，不会被送入 inbox，也不会破坏普通答案。
5. **`split_relay` 的单行变体**：当标记和内容同行时，`inline` 才是真正转述正文，后面 `\n`.join(lines[1:])` 应该为空或尾注。

```mermaid
flowchart TD
    UserNote["用户给出转述内容"] --> Strip["strip 去空白"]
    Strip --> Empty{"内容为空?"}
    Empty -->|是| Error1["返回：这次没写出要转述的内容"]
    Empty -->|否| Active{"relay.active?"}
    Active -->|否| Error2["返回：不在迭代循环里"]
    Active -->|是| Inbox["relay_inbox.post"]
    Inbox --> Delivered["delivered 事件"]
```

**图表来源**
- [server.py:2143-2153](file://server.py#L2143-L2153)
- [framework/manager.py:540-573](file://framework/manager.py#L540-L573)

**本节来源**
- [server.py:2143-2153](file://server.py#L2143-L2153)
- [framework/manager.py:540-602](file://framework/manager.py#L540-L602)

## 性能要点

### SSE 长连接不逐条 flush

`scheduler.py` 与 `server.py` 中的 SSE 处理都围绕“攒批 + 间隔 sleep”的思想，原因明确：

- 每条事件单独 flush 一次 TCP，高频进度行会造成大量小包。
- 0.3 秒级别的休眠配合 `len(got) >= limit` 判断，可以在 UI 刷新与系统开销之间折中。
- `wait` 上限被硬截断在 60 秒，防止长连接永久挂住。

对外暴露的两条原则是：

1. 前端应以 1～2 秒级刷新为主，不要以毫秒频率发起 `/api/task/{sid}/events`。
2. 长连接断线后用 `next` 重拉，而不是清空并重放第 0 条。

**本节来源**
- [agent_api.py:631-648](file://agent_api.py#L631-L648)

### JSON 体积控制

事件缓冲和快照里有多个明确的体积限制：

| 位置 | 限制 | 原因 |
|---|---|---|
| `ManagerMachine.timeline` | 最近 20 条 | 避免长时间运行后转移链无限增长 |
| `RelayInbox._events` | 最近 12 条 | 中继调试日志不无限堆积 |
| `ManagerMachine.artifacts` | `artifacts[-50:]` | artifact 过多时仍保持快照可传 |
| `history` 喂入 LLM | 最近 `_HISTORY_MAX` 条 | 减少 prompt 体积 |
| `manager_chat` 留存 | 最近 16 轮 | 历史太长会膨胀 prompt |
| `error` 视图 | `str(error)[:300]` | 防止长堆栈放大 JSON |

此外 `task_progress` 内容会做 mask，会话目录路径不会直接落到事件里；控制台输出刻意不进 progress，而是留在 `console` 与事件缓冲里，由前端自行控上限。

**本节来源**
- [framework/manager.py:92-95](file://framework/manager.py#L92-L95)
- [framework/manager.py:400-418](file://framework/manager.py#L400-L418)
- [server.py:586-647](file://server.py#L586-L647)

### since 回推避免全量重放

正确使用 `since` / `next` 的方式是：

1. 首次连接用 `since=0`。
2. 收到响应后记住返回的 `next`。
3. 下次拉取用上一次 `next`。
4. 如果 `events` 长度为 0 但 `next` 前进，说明服务端仍有事件尚未产出，应继续 long-poll。
5. 如果 `next` 原地不动，说明真的没有新事件，应退回空闲或发心跳。

`_run_or_404` 之所以只检查 `TASK_RUNS`，是因为 `events` 本质是在读“进程内运行状态”，而不是读“历史会话元信息”。要读历史，应走 `/api/task/{sid}/state` 或 `/api/session/{sid}`，这些接口会fallback 到磁盘 `task_state` 与 `task_view_state(run)`。

**本节来源**
- [agent_api.py:416-423](file://agent_api.py#L416-L423)
- [agent_api.py:631-648](file://agent_api.py#L631-L648)
- [server.py:1097-1140](file://server.py#L1097-L1140)

## 结论

会话管理与 SSE 事件流的核心设计可以归纳为三点：

1. **会话、运行、Manager、中继是四个不同粒度的键空间。** 都用 `sid` 对齐，但各自生命周期不同：`RUN` 先被弹、`drop_relay` 在删目录前、`MANAGERS` 可按磁盘恢复、`_RELAYS` 只在 delete 时清空。
2. **ManagerMachine 是纯读的状态机。** 它不认识 flow.yaml，只吃公开事件协议，因此换任务也能画出相同的阶段条。真正的执行者仍然是 TaskRun 及其 worker。
3. **事件回放的契约是 next 游标，而不是 SSE 本身。** `wait > 0` 提供 long-polling，`wait == 0` 提供无阻塞探测；前端必须同时保留 `next`、`status`、`gate` 三者才能正确处理断线、闸问答、终止与会话回收。

排障时建议先区分三类错误：鉴权（`need` 返回 503/401/403）、资源（`_run_or_404` 的 404 与 deleted 分支）、事件流（`since`/`next` 不增、long-poll 一直挂、SSE 早结束但 `status` 仍是 running）。前两类可以直接对照本文的失败分支与权限矩阵，第三类则建议从 `next` 演进轨迹与 `snapshot` 中的 `updated_at` 入手。

[无直接源码分析引用，本节为总结陈述]