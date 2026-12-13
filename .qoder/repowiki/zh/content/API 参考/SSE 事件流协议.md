# SSE 事件流协议

<cite>
**本文档引用的文件**
- [server.py](file://server.py)
- [framework/kernel/engine.py](file://framework/kernel/engine.py)
- [docs/15-task-abi.md](file://docs/15-task-abi.md)
- [tests/frontend/STREAM.js](file://tests/frontend/STREAM.js)
- [tests/frontend/QCARD.js](file://tests/frontend/QCARD.js)
</cite>

## 目录

1. [简介](#简介)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能考虑](#性能考虑)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)
10. [附录](#附录)

## 简介

本文档描述 UMI Work 任务运行系统提供的 **SSE（Server-Sent Events）事件流协议**。前端通过 `GET /api/task/{sid}/events?since={n}[&limit=...]` 建立长连接，逐条消费服务端推送的事件；断线重连时从上一个已消费的索引 `since` 补拉，从而做到“切页、刷新、换窗口”后仍能完整还原界面。

协议以事件为中心：每条消息是一个 JSON 对象，字段 `type` 决定事件类型，其余字段由类型约定。客户端消费策略按类型区分——有的事件只刷新步骤条，有的要追加历史正文，有的只替换一张参数卡，还有的需要立即请求用户作答。同时，断线重连使用 `since` 游标与 `/api/task/{sid}/state` 对账快照做位移校准，避免因服务重启或进程退出造成事件丢失。

任务运行期状态机定义在 `TaskRun` 中，其 `emit()` 方法承担事件清洗、掩码、右栏条目构造、进度日志记录与 session.json 落盘决策；最终状态由 `TERMINAL_STATUSES = ("done", "failed", "stopped")` 统一判定。

**本节不涉及具体代码文件分析，故无章节来源。**

## 项目结构

SSE 事件流协议的实现集中在宿主服务文件 `server.py` 中：`TaskRun` 类维护事件缓冲、进度日志、流程步序、参数卡集合、命令行输出与 rail 条目；`task_events()` 路由负责回放与续流；`_finish_task()` 负责终态落盘与释放锁；`mask()` 负责路径脱敏；`TERMINAL_STATUSES` 定义终端状态集。框架内核的 `engine.py` 提供步骤门面 `StepIO` 与执行器契约，任务作者只能通过这些公开面产生事件，不能直接拼事件字符串。

```mermaid
graph TB
    Client["浏览器<br/>SSE 客户端"] --> ServerPy["server.py<br/>FastAPI 服务"]
    ServerPy --> TaskRun["TaskRun<br/>事件缓冲 + 右栏 + 控制台"]
    ServerPy --> StateView["/api/task/{sid}/state<br/>状态快照"]
    ServerPy --> Respond["/api/task/{sid}/respond<br/>检查点应答"]
    TaskRun --> Console["Console\n命令端子"]
    TaskRun --> Rail["Rail\n右栏清单"]
    TaskRun --> Progress["Progress\n历史正文"]
    TaskRun --> Log["Log\n中间列日志"]
    ServerPy --> Manager["SessionManager<br/>session.json 持久化"]
```

**图表来源**
- [server.py:660-1060](file://server.py#L660-L1060)
- [server.py:1760-1850](file://server.py#L1760-L1850)

**章节来源**
- [server.py:660-1060](file://server.py#L660-L1060)
- [server.py:1760-1850](file://server.py#L1760-L1850)

## 核心组件

### TaskRun：事件生产者与缓冲持有者

`TaskRun` 是单次任务运行的运行时对象，承载以下关键状态：

| 字段 | 含义 |
|---|---|
| `sid` | 会话 ID |
| `status` | `"running"` / `"waiting"` / `"done"` / `"failed"` / `"stopped"` |
| `events` | 未消费事件的列表，`since` 基于下标读取 |
| `progress` | 历史正文行 |
| `log` | 中间列日志（含 `step` 与 `text`） |
| `flow` | `{"steps": [], "index": -1}`，由 `task_plan`/`task_step` 驱动 |
| `cards` | 参数卡 `card_id -> {title, fields, note}`，只更新不追加 |
| `rail` | 右栏结构化条目（artifact/input） |
| `checkpoint` | 待响应的检查点事件 |
| `console` / `console_meta` / `console_total` | 命令端子数据与累计行数 |
| `_cp_seq` | 检查点编号，用于 `checkpoint` ↔ `checkpoint_resolved` 配对 |
| `lock` | 线程锁，保护事件与运行态写访问 |

**章节来源**
- [server.py:665-760](file://server.py#L665-L760)

### TERMINAL_STATUSES：终端状态集合

终端状态定义为 `("done", "failed", "stopped")`。只有进入这三种状态的某一种，任务才被视为真正结束。`task_stream_end` 只在终态且 `idx >= total` 时才发送；`live` 字段也由是否属于终端状态决定。

**章节来源**
- [server.py:665](file://server.py#L665)
- [server.py:1786-1793](file://server.py#L1786-L1793)

### mask()：目录掩码

`mask(text)` 把真实文件路径替换为占位文字，防止泄露服务器本地路径。默认注册两条掩码：

- `<session_dir>` 及其解析后的绝对路径 → `〈本会话产物目录〉`
- `<USER_DIR>` 及其解析后的绝对值 → `〈用户历史目录〉`

`mask()` 被用于多种文本路径：`task_progress.content`、`task_plan.steps`、`task_plan.meta.*`、`task_step.label`、`task_card.title/note/fields.*`、`task_artifact.filename/label`、`checkpoint.prompt`、`task_console_begin.cmdline/cwd/label`、`task_console.lines`。

**章节来源**
- [server.py:721-730](file://server.py#L721-L730)
- [server.py:786-930](file://server.py#L786-L930)

## 架构总览

SSE 协议的整体交互如下：启动任务后，前端立即另起一条 GET 连接 `/api/task/{sid}/events?since=0`；服务侧返回 `StreamingResponse`，循环调用 `run.snapshot(idx)` 取批，逐条序列化后按 `data: ...` 格式输出；当连续空结果超过约 15 秒时发一个 `: ping` 保活；任务进入终态且缓冲区拉完后返回 `task_stream_end`。

```mermaid
sequenceDiagram
    participant FE as "前端"
    participant API as "FastAPI /events"
    participant RUN as "TaskRun"
    participant SN as "snapshot()"
    participant M as "SessionManager"
    FE->>API: "GET /api/task/{sid}/events?since=0"
    API->>RUN: "获取 run"
    loop 循环消费
        API->>SN: "snapshot(idx)"
        SN-->>API: "批事件、状态、总数"
        API-->>FE: "data: {事件}"
        FE->>FE: "按 type 处理"
    end
    API-->>FE: "data: {type: task_stream_end}"
    Note over RUN,M: "终端状态 + idx>=total 时终止"
```

**图表来源**
- [server.py:1767-1799](file://server.py#L1767-L1799)
- [server.py:1000-1015](file://server.py#L1000-L1015)

**章节来源**
- [server.py:1767-1799](file://server.py#L1767-L1799)

## 详细组件分析

### 事件协议规范

下表汇总全部事件类型的名称、载荷字段、产生时机与消费策略。所有事件均通过 `run.emit()` 产出，因此行为受同一套掩码与过滤规则约束。

| 事件名 | 关键字段 | 产生时机 | 消费方处理策略 |
|---|---|---|---|
| `task_start` | `task_id`、`name` | 启动任务后立即发出 | 初始化标题、会话标题、步骤条容器；开始建立事件流 |
| `task_plan` | `steps[]`、`meta[]` | 步骤计划变更时 | 写入 `flow.steps/meta/index=-1`；仅进 history 文本，不重复渲染聊天行；`meta[i].kind/deliverable/console` 决定 UI 控件 |
| `task_step` | `label`、`index`、`total` | 每步推进时 | 更新 `flow.index`，驱动步骤条；同时记录 `▶ 第 index+1/total: label` 到 history |
| `task_progress` | `content`、`kind` | 框架与任务主动播报时 | `kind=note` 进历史正文；`kind=problem` 进 log；`kind=step` 视为步骤级进展 |
| `task_artifact` | `filename`、`url`、`size_bytes`、`label` | 产物登记时 | 重命名为带时间戳唯一文件名并移入 outputs，更新 `rail` 为 artifact 条目；失败回退为 `task_progress(kind=problem)` |
| `task_console_begin` | `cmdline`、`cwd`、`label`、`step` | 命令行子进程启动 | 开启 `console_meta`，准备累积 `console` 行 |
| `task_console` | `lines[]`、`total` | 子进程有输出 | 追加到 `console` 尾部，累计 `console_total`；服务端只保留尾部固定量 |
| `task_console_end` | `state`、`exit_code`、`elapsed` | 子进程结束 | `state ∈ {exit, timed_out, stopped}`；关闭 `console_meta` 入口 |
| `task_usage` | `usage{}` | 每次模型调用后累计 token | 按 model 维度累加 `prompt/completion/calls/total`，供统计栏展示 |
| `task_card` | `id`、`title`、`note`、`fields[]` | 参数状态变更 | **只更新不追加**历史日志；按 `id` 覆盖卡片 |
| `checkpoint` | `mode`、`text`、`choice`、`form`、`guide`、`multi_guide`、`prompt`、`options`、`fields` | 人在环需人工介入 | 生成 rail input 条目，置 `status=waiting`，阻塞直到应答 |
| `checkpoint_resolved` | `cp_id`、`value`、`content` | 用户应答后 | 恢复对应 rail input 的 `resolved/content/values`，并设 `status=running` |
| `task_abort` | `effective_at`、`content` | 收到中止请求后 | 记录 abort note，`effective_at` 指明生效位置 |
| `task_data` | 业务键值 | 业务数据更新 | 由调用方按需消费 |

**章节来源**
- [server.py:786-986](file://server.py#L786-L986)
- [server.py:1660](file://server.py#L1660)
- [server.py:1762](file://server.py#L1762)

#### task_start 细节

`task_start` 在 `start_task` 中发出，包含 `task_id` 与 `name`。前端应据此初始化任务会话标题与事件消费起点。

**章节来源**
- [server.py:1760-1770](file://server.py#L1760-L1770)

#### task_plan 与 meta

`task_plan` 携带 `steps` 与可选 `meta[]`。`meta` 每项可含 `name`、`note`、`skill`、`kind`、`deliverable`、`console` 等键。其中 `kind`/`deliverable`/`console` 三键共同决定：

- 是否需要展开控件
- 是否需要命令行入口
- 是否显示可下载交付物

没有 `meta` 的旧会话只需保持空数组即可兼容。

**章节来源**
- [server.py:797-813](file://server.py#L797-L813)

#### task_step

`task_step` 用 `label` 更新当前步骤名、`index` 驱动当前位置、`total` 确定总步数。若尚未收到过 `task_plan`，则自动以 `label` 构建单步流程。

**章节来源**
- [server.py:814-828](file://server.py#L814-L828)

#### task_progress

`task_progress` 是唯一可追加历史正文的事件。`content` 会被 `mask()` 掩码并写入 `progress`；同时以 `{step, text}` 形式追加到 `log`，让中间列可按步骤分节折叠。

**章节来源**
- [server.py:787-794](file://server.py#L787-L794)

#### task_artifact

产物登记是最复杂的一次性转换：

1. 读取 `filename`，经 `_safe_name` 校验；
2. 确认目标路径位于 `outputs/` 下；
3. 重命名为带时间戳的唯一文件名，原文件移动过去，避免同名缓存污染；
4. 计算 `size_bytes`；
5. 构造 `rail` 中的 artifact 条目；
6. 记录 `📦 已生成产物` 日志。

如果产物不在 `outputs/` 目录下，则把事件降级为 `task_progress(kind=problem)`，提示产物不可下载。

**章节来源**
- [server.py:849-889](file://server.py#L849-L889)

#### 控制台事件 trio

`task_console_begin` 打开命令行通道，记录 `cmdline/cwd/label/step` 到 `console_meta`；`task_console` 逐批推送 `lines[]`，累计 `console_total`；`task_console_end` 关闭通道，给出 `state ∈ {exit, timed_out, stopped}`、`exit_code` 与 `elapsed`。

**章节来源**
- [server.py:927-940](file://server.py#L927-L940)

#### checkpoint 与 checkpoint_resolved 成对语义

`checkpoint` 先自增 `_cp_seq` 得到 `cp_id`，再写入 rail input 条目（`mode ∈ {form, guide, multi_guide}`），并把 `status` 置 `waiting`。`checkpoint_resolved` 收到后按 `cp_id` 回填 `values`/`content`，并把 `status` 恢复为 `running`。老事件可能不带 `cp_id`，此时回退到「最后一条未应答的 input」，因为任何时刻只可能存在一个等待的检查点，所以该回退是确定性的。

**章节来源**
- [server.py:890-926](file://server.py#L890-L926)

#### task_usage

token 累计由 `TaskContext.add_usage` 触发 `on_usage`，进而调用 `_emit_usage()` 推出一条 `task_usage`。最终落盘时 `manager.save_session(sid)` 会合并进本次 turn 的 usage，并在 `task_done`/`task_error` 前保存 session.json。

**章节来源**
- [server.py:781-785](file://server.py#L781-L785)
- [server.py:1600-1640](file://server.py#L1600-L1640)

### emit()：锁内追加与按需落盘策略

`TaskRun.emit(ev)` 是事件流的唯一入口。其设计要点包括：

1. **在调用方持有的 `run.lock` 内追加**：外部（如 `_drive_task`）在临界区中调用 `emit`，保证多线程写 `events`/`flow`/`rail` 有序且不撕裂。
2. **按类型派洗**：`task_plan`、`task_step`、`task_progress`、`task_card`、`task_artifact`、`checkpoint`、`checkpoint_resolved`、`task_console_begin` 各有专属分支，负责字段掩码、rail 条目构造与 `progress` 记录。
3. **terminal 判断**：若 `ev.type in {"task_start","task_step","task_plan","task_card","task_artifact","task_data"}`，或 `ev.get("status") in TERMINAL_STATUSES`，则额外标记该轮次已完成，从而决定何时落盘 `session.json`。
4. **无条件追加**：无论是否处于终态，事件都先加入 `self.events`，再由消费者决定是否丢弃。

```mermaid
flowchart TD
    Start(["emit(ev)"]) --> ReadType["读取 ev.type"]
    ReadType --> Dispatch{"按类型派发"}
    Dispatch -->|task_plan| Plan["掩码 steps/meta<br/>写入 flow"]
    Dispatch -->|task_step| Step["掩码 label<br/>更新 flow.index"]
    Dispatch -->|task_progress| Prog["掩码 content<br/>追加 progress + log"]
    Dispatch -->|task_card| Card["掩码 title/note/fields<br/>覆盖 cards[id]"]
    Dispatch -->|task_artifact| Art["重命名产物<br/>追加 rail artifact"]
    Dispatch -->|checkpoint| CP["分配 cp_id<br/>追加 rail input<br/>status=waiting"]
    Dispatch -->|checkpoint_resolved| CPR["回填 values/content<br/>status=running"]
    Dispatch -->|console| Ctr["追加 lines<br/>更新 console_total"]
    Plan --> Terminal{"是否为终态事件?"}
    Step --> Terminal
    Prog --> Terminal
    Card --> Terminal
    Art --> Terminal
    CP --> Terminal
    CPR --> Terminal
    Ctr --> Terminal
    Terminal -->|是| Save["标记本轮可落盘"]
    Terminal -->|否| Append["仅追加 events"]
    Save --> Append["追加到 events"]
    Append --> End(["返回"])
```

**图表来源**
- [server.py:786-986](file://server.py#L786-L986)
- [server.py:946-980](file://server.py#L946-L980)

**章节来源**
- [server.py:786-986](file://server.py#L786-L986)

### SSE 连接与 reattach 流程

`task_events(sid, since)` 是 SSE 端点。内部 async generator 的逻辑是：

1. 取 `idx = max(0, int(since or 0))`；
2. 循环调用 `run.snapshot(idx)`，拿到 `(batch, status, total)`；
3. 逐条 `yield f"data: {json.dumps(ev)}\n\n"`；
4. `idx += len(batch)`；
5. 若 `batch` 为空，累计空闲；超过 15 秒发 `: ping` 保活；
6. 若 `status in TERMINAL_STATUSES` 且 `idx >= total`，跳出循环；
7. 发送 `task_stream_end`，携带最终 `status`。

`task_view_state(run)` 暴露给 `/api/task/{sid}/state`，包含 `alive`、`event_count`、`event_size` 等信息，作为断线后的对账快照。

**章节来源**
- [server.py:1767-1799](file://server.py#L1767-L1799)
- [server.py:1096-1140](file://server.py#L1096-L1140)

### 最小完整示例：连接 → 读事件 → 解析 checkpoint → 调 respond

下面以纯步骤描述说明最小可用流程（不展示具体代码）：

1. **创建会话并启动任务**：`POST /api/session` 取得 `session_id`，然后 `POST /api/task/{sid}/start`，传入 `task_id`。成功后立刻建立第二条连接。
2. **建立 SSE 连接**：`GET /api/task/{sid}/events?since=0`。接收第一条 `task_start`，设置任务标题。
3. **解析 plan/step**：收到 `task_plan` 时初始化步骤条；收到 `task_step` 时更新步骤条指针。
4. **检测 checkpoint**：收到 `checkpoint` 时提取 `cp_id`、`mode`、`prompt`、`options`/`form`/`guide`/`multi_guide`，向用户呈现表单。
5. **提交应答**：用户填写完成后调用 `POST /api/task/{sid}/respond`，携带 `cp_id`、`value`（或 `form` 字典）、`content`；后端发出 `checkpoint_resolved`，状态回到 `running`。
6. **处理其他事件**：`task_progress` 追加历史正文；`task_artifact` 更新右栏；`task_console*` 刷新命令行面板；`task_usage` 累计 token。
7. **收尾**：收到 `task_stream_end` 时表示流结束，此时可从 `status` 判断成功/失败/停止，也可改调 `/api/task/{sid}/state` 拿最终快照。

```mermaid
sequenceDiagram
    participant FE as "前端"
    participant API as "FastAPI"
    participant RUN as "TaskRun"
    FE->>API: "POST /api/task/{sid}/start"
    API-->>FE: "{ok, session_id, status}"
    FE->>API: "GET /api/task/{sid}/events?since=0"
    API-->>FE: "data: {type: task_start}"
    API-->>FE: "data: {type: task_plan}"
    API-->>FE: "data: {type: checkpoint}"
    FE->>FE: "解析 cp_id/mode/prompt 展示表单"
    FE->>API: "POST /api/task/{sid}/respond{cp_id, value}"
    API-->>FE: "data: {type: checkpoint_resolved}"
    API-->>FE: "data: {type: task_progress} ... 更多事件"
    API-->>FE: "data: {type: task_stream_end}"
```

**图表来源**
- [server.py:1760-1799](file://server.py#L1760-L1799)
- [server.py:1980-2120](file://server.py#L1980-L2120)

**章节来源**
- [server.py:1760-1799](file://server.py#L1760-L1799)

## 依赖关系分析

SSE 事件流与周边模块的关系如下：

```mermaid
graph TB
    subgraph "宿主页"
        Srv["server.py<br/>TaskRun / API 路由"]
    end
    subgraph "框架层"
        Eng["framework/kernel/engine.py<br/>StepIO / 执行器契约"]
        Api["framework/api.py<br/>public export 面"]
    end
    subgraph "任务侧"
        Task["tasks/<id>/flow/*.py<br/>step.py / tool/*.py"]
    end
    subgraph "持久化"
        Mgr["SessionManager<br/>session.json"]
    end
    Srv --> Mgr
    Srv --> Eng
    Task --> Eng
    Eng --> Api
    Task --> Api
```

**图表来源**
- [server.py:1-60](file://server.py#L1-L60)
- [framework/api.py:1-69](file://framework/api.py#L1-L69)
- [framework/kernel/engine.py:1-80](file://framework/kernel/engine.py#L1-L80)

**章节来源**
- [framework/api.py:1-69](file://framework/api.py#L1-L69)
- [framework/kernel/engine.py:1-80](file://framework/kernel/engine.py#L1-L80)

### 与 StepIO 的边界

`StepIO` 是步骤代码看到的**唯一门面**，`ctx/step/workflow/data` 全私有（`_ctx/_step/_workflow/_data`）。任务只能通过 `io.progress()`、`io.deliver()`、`io.program()`、`io.console()` 等公开方法间接触发事件，而不能手拼 `task_console*` 事件串。这样保证了事件协议只有一份真源。

测试 `tests/test_frontend_inventory.py` 会断言前端事件与控件的一致性；`docs/15-task-abi.md` 的违约表明确列出："手拼 `task_console*` 事件" 属于违约，由门面 lint 咬住。

**章节来源**
- [framework/kernel/engine.py:30-80](file://framework/kernel/engine.py#L30-L80)
- [docs/15-task-abi.md:30-90](file://docs/15-task-abi.md#L30-L90)

## 性能考虑

SSE 实现的几个性能关键点：

1. **事件缓冲按索引增量消费**：每次重连不会从头重建整个事件表，而是从 `since` 起取剩余部分。
2. **空结果保活而非忙轮询**：空闲超 15 秒发一次 `: ping`，既避免 CPU 浪费也避免频繁建连。
3. **心跳周期固定**：心跳间隔约 0.35 秒，15 秒保底。
4. **终端状态短路**：一旦进入 `TERMINAL_STATUSES` 且 `idx >= total`，立即退出循环。
5. **console 只留尾部**：命令行输出刻意不进 `progress`，避免几千行冲刷历史正文；只保留尾部固定量用于状态快照与只读历史。
6. **重连退避**：前端测试 `tests/frontend/STREAM.js` 规定了退避增长与封顶（最大 15 秒），并有 45 秒看门狗 + 20 秒冷却逻辑，避免重连风暴。

```mermaid
flowchart TD
    Conn(["建立 /events"]) --> ReadSnap["读取 snapshot(idx)"]
    ReadSnap --> HasBatch{"有批事件?"}
    HasBatch -->|是| Push["推送 data 行"]
    Push --> ResetIdle["重置空闲计数"]
    HasBatch -->|否| IncIdle["空闲 +0.35s"]
    ResetIdle --> CheckTerm{"终态且 idx>=total ?"}
    IncIdle --> IsLong{"空闲 > 15s?"}
    IsLong -->|是| Ping["发 : ping"]
    IsLong -->|否| Sleep["await sleep(0.35)"]
    Ping --> Sleep
    CheckTerm -->|否| Sleep
    Sleep --> ReadSnap
    CheckTerm -->|是| End["发送 task_stream_end"]
```

**图表来源**
- [server.py:1767-1799](file://server.py#L1767-L1799)
- [tests/frontend/STREAM.js:1-27](file://tests/frontend/STREAM.js#L1-L27)

**章节来源**
- [server.py:1767-1799](file://server.py#L1767-L1799)
- [tests/frontend/STREAM.js:1-27](file://tests/frontend/STREAM.js#L1-L27)

## 故障排查指南

### since 越界

问题：重连时的 `since` 大于当前缓冲长度。防护方式已在入口处兜底：`idx = max(0, int(since or 0))`。即使传了负数也会回退到 0。前端应避免传比 0 更小的值，并尊重 `task_view_state(event_count)` 中的总量字段进行裁剪。

**章节来源**
- [server.py:1777](file://server.py#L1777)

### 事件数超限

由于 `events` 是内存列表，超长会话可能占用较大内存。建议前端定期清理已消费事件（对已消费索引以上做切片或显式 GC），并结合 `task_stream_end` 完成收尾。命令行事件尤其要控制上限：它**不入 `progress`**，只保留尾部以便快照；前端如需全文请自行限定可见范围。

**章节来源**
- [server.py:940-960](file://server.py#L940-L960)
- [server.py:1786-1840](file://server.py#L1786-L1840)

### 长连接不关闭导致 CPU 打满

`task_events` 是异步生成器，每次迭代 `await asyncio.sleep(0.35)`；长时间无数据时会发 `: ping` 保活而非 busy wait，因此单个 idle 连接本身不耗电。真正需要防的是“无限重试”：`tests/frontend/STREAM.js` 规定退避翻倍至 15 秒封顶，并用 watchdog（45 秒无字节判死，但两次重发之间留 20 秒冷却）抑制风暴。前端不应无节流地重试。

**章节来源**
- [server.py:1786-1793](file://server.py#L1786-L1793)
- [tests/frontend/STREAM.js:1-27](file://tests/frontend/STREAM.js#L1-L27)

### 事件丢失时用 state 对账做位移校准

当 SSE 因服务重启或进程退出而中断时，`since` 指向的位置可能已被回收。推荐的校准步骤：

1. 重新调 `/api/task/{sid}/events?since=X`；
2. 若仍 404（进程已结束且被清理），改用 `/api/task/{sid}/state`；
3. `task_view_state()` 返回 `alive`、`event_count`、`event_size`、`status` 等；
4. 若 `alive=false` 但仍有 `event_count`，用该数量作为新的 `since` 重连；
5. 若进程完全不存在，则以 `state_dict()` 的 `task_state` 为准，重新定位到当前 `status` 与 `flow.index`，再以 `since=0` 从头回放。

```mermaid
flowchart TD
    Lost(["SSE 断线"]) --> TryAttach["重连 /events?since=X"]
    TryAttach --> Ok{"连接成功?"}
    Ok -->|是| Resume["继续消费"]
    Ok -->|否| FetchState["调 /api/task/{sid}/state"]
    FetchState --> Alive{"alive == true?"}
    Alive -->|是| UseCount["以 event_count 为新 since 重连"]
    Alive -->|否| Dead["进程已不在内存"]
    Dead --> Replay["以 task_state 重建流程步进<br/>then since=0 重放"]
    UseCount --> Resume
    Replay --> Resume
```

**图表来源**
- [server.py:1096-1140](file://server.py#L1096-L1140)
- [server.py:1800-1850](file://server.py#L1800-L1850)

**章节来源**
- [server.py:1096-1140](file://server.py#L1096-L1140)
- [server.py:1800-1850](file://server.py#L1800-L1850)

## 结论

SSE 事件流协议围绕 `TaskRun.emit()` 这一条主入口，统一了事件形参、掩码、右栏构造、历史正文与 session.json 落盘策略。协议面向消费者给出了清晰的可区分类型：`task_start`、`task_plan`、`task_step`、`task_progress`、`task_artifact`、`task_console_*`、`task_usage`、`task_card`、`checkpoint`、`checkpoint_resolved`、`task_abort` 与 `task_data`。每个事件都有明确的产生时机与消费职责。

`since` 游标提供了幂等回放能力，配合 `task_stream_end` 与 `/api/task/{sid}/state` 的对账快照，使得断线、刷新、切换标签页与服务重启都能得到一致的视图。`mask()` 把真实目录脱敏成 `〈本会话产物目录〉` 与 `〈用户历史目录〉`，避免路径泄露。`TERMINAL_STATUSES = ("done", "failed", "stopped")` 作为统一的终态判定，贯穿事件落盘、流结束判断与 `live` 字段。

对于实现方，最重要的纪律是：**任务代码不得手拼事件字符串**，全部走 `StepIO` 门面；事件形态只有一份真源；前端以 `type` 分流处理，并以 `task_stream_end` 作为稳态收尾信号。

**本节为总结性内容，不直接分析特定代码文件，故无章节来源。**

## 附录

### 状态流转

任务状态机从初始 `running` 出发，可能的到达态为：

```mermaid
stateDiagram-v2
    [*] --> running
    running --> waiting : "checkpoint"
    waiting --> running : "checkpoint_resolved"
    running --> done : "正常结束"
    running --> failed : "抛出异常"
    running --> stopped : "task_abort"
    waiting --> stopped : "task_abort"
    done --> [*]
    failed --> [*]
    stopped --> [*]
```

**图表来源**
- [server.py:665](file://server.py#L665)
- [server.py:946-980](file://server.py#L946-L980)

### 常见问题速查表

| 问题 | 症状 | 建议动作 |
|---|---|---|
| `since` 越界 | 返回空或截断 | 用 `max(0, since)`；以 `state.event_count` 裁剪 |
| 事件数过多 | 内存上升、首屏重 | 前端及时回收已消费区间；命令行事件只看尾部 |
| 长连接不关 | CPU 升高 | 遵循 0.35s 轮询 + 15s 保活；前端加退避与冷却 |
| 事件丢失 | 界面停在旧步 | 用 `/api/task/{sid}/state` 的 `event_count/status` 校正位移 |
| 产线下架 | 404 | 表示进程已结束或被清理；改用 `task_state` 重建视图 |
| 命令行乱码 | 输出错位 | 只使用 `task_console_begin/console/end` 组合，勿单独拼装 |
| 参数卡不刷新 | 卡片不更新 | 应以 `task_card.id` 为键覆盖，而不是追加新行 |

**章节来源**
- [server.py:1767-1850](file://server.py#L1767-L1850)
- [server.py:786-986](file://server.py#L786-L986)