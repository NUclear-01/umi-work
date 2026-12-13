# STREAM —— 流式 Markdown 与自愈

<cite>
**本文档引用的文件**   
- [static/app.js](file://static/app.js)
- [tests/frontend/STREAM.js](file://tests/frontend/STREAM.js)
- [tests/frontend/TASKFLOW.js](file://tests/frontend/TASKFLOW.js)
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

本章节聚焦 `static/app.js` 中事件流子系统（SSE / 长连接任务事件流）的「自愈」能力，以及流式 Markdown 追加的两条关键规则：

- **退避翻倍 + 封顶**（`nextReconnectDelay`）——防止服务端重启时前端以 1 Hz 的速度把日志刷满却接不上。
- **看门狗判死 + 冷却**（`watchdogDecision`）——在 `reader.read()` 半开（既不 resolve、也不报错、也不结束）的情况下，靠「多久没收到任何字节」判定断线并重新接流，同时用冷却期把自己拖出重连风暴。

两条规则原本被埋在 `attachTaskView` 的闭包里，各自对应一次真实事故；后来被提升到模块级纯函数（见 `tests/frontend/STREAM.js`），从而可独立回归测试。本章节还要说明流式收尾语义（思考折叠 vs 答复定型）、两条通道（思考通道 `thinking` 与正文通道 `content`）的职责边界，以及与 HEARTBEAT、TASKFLOW、TRACEROW 三类机制的协作点。

## 项目结构定位

流式自愈代码集中在 `static/app.js` 的一个名为 `[STREAM-BEGIN] ... [STREAM-END]` 的注释区块内，其调用方是 `attachTaskView`，消费方是 `handleTaskEvent` → `TASK_EVENT_HANDLERS` → `appendTaskReasoning` 等。单元测试位于 `tests/frontend/STREAM.js`，流程形状验证位于 `tests/frontend/TASKFLOW.js`。

```mermaid
graph TB
    subgraph "静态资源"
        APP["static/app.js"]
    end
    subgraph "测试套件"
        STEST["tests/frontend/STREAM.js"]
        TTEST["tests/frontend/TASKFLOW.js"]
    end
    subgraph "后端 API"
        EVT["/api/task/{sid}/events?since=n"]
        STATE["/api/task/{sid}/state"]
    end

    STEST -->|"断言"| APP
    TTEST -->|"断言"| APP
    APP -->|"fetch 长连接"| EVT
    APP -->|"对账 GET"| STATE
```

**图表来源**
- [static/app.js:1160-1190](file://static/app.js#L1160-L1190)
- [static/app.js:1276-1345](file://static/app.js#L1276-L1345)
- [tests/frontend/STREAM.js:1-27](file://tests/frontend/STREAM.js#L1-L27)
- [tests/frontend/TASKFLOW.js:1-64](file://tests/frontend/TASKFLOW.js#L1-L64)

**小节来源**
- [static/app.js:1160-1190](file://static/app.js#L1160-L1190)
- [static/app.js:1276-1345](file://static/app.js#L1276-L1345)
- [tests/frontend/STREAM.js:1-27](file://tests/frontend/STREAM.js#L1-L27)

## 核心组件

本节列出与本子章节相关的五个关键点：常量定义、两条自愈纯函数、看门狗工厂、流连接主循环、流式追加器。

| 名称 | 位置 | 职责 |
| --- | --- | --- |
| `RECONNECT_BASE_MS` | `static/app.js:1170` | 初始重连档位 1500ms |
| `RECONNECT_CAP_MS` | `static/app.js:1171` | 重连延迟封顶 15000ms |
| `WATCHDOG_SILENCE_MS` | `static/app.js:1172` | 看门狗沉默阈值 45000ms |
| `WATCHDOG_COOLDOWN_MS` | `static/app.js:1173` | 两次 reattach 之间冷却 20000ms |
| `nextReconnectDelay(current)` | `static/app.js:1179` | 退避翻倍 + 封顶 |
| `watchdogDecision(now, lastByteAt, lastReattachAt)` | `static/app.js:1184` | 判 alive / cooldown / reattach |
| `createTaskReconnector(sid, connect)` | `static/app.js:1203` | 定时重连调度器 |
| `createStreamWatchdog(sid, onDead)` | `static/app.js:1236` | 5s 周期心跳看门狗 |
| `attachTaskView(sid, taskName)` | `static/app.js:1276` | 建连接、读流、收尾、挂 watchdog |
| `appendTaskReasoning(token, round, done, channel)` | `static/app.js:2192` | 流式追加 token，负责思考/正文两道通道 |

**小节来源**
- [static/app.js:1160-1190](file://static/app.js#L1160-L1190)
- [static/app.js:1200-1295](file://static/app.js#L1200-L1295)
- [static/app.js:2188-2225](file://static/app.js#L2188-L2225)

## 架构总览

下图展示事件流从建立到自愈的完整路径，以及两条自愈规则在其中的介入点。

```mermaid
sequenceDiagram
    participant UI as "用户界面"
    participant ATV as "attachTaskView"
    participant RC as "createTaskReconnector"
    participant WD as "createStreamWatchdog"
    participant SSE as "server.py /events"
    participant HTE as "handleTaskEvent"

    UI->>ATV: 启动任务视图
    ATV->>RC: createTaskReconnector(sid, connectTaskStream)
    ATV->>WD: createStreamWatchdog(sid, onDead=attachTaskView)
    ATV->>SSE: fetch ?since=taskEventCount
    ATV->>WD: start()
    loop 每 5s
        WD->>WD: watchdogDecision(Date.now(), lastByteAt, lastReattachAt)
    end
    SSE-->>ATV: data: {type,...} 字节流
    ATV->>WD: touch()
    ATV->>HTE: handleTaskEvent(ev)
    HTE-->>ATV: 可能触发 appendTaskReasoning
    note over WD,SSE: 若 45s 无字节 → reattach；但距上次 attach <20s 则 cooldown
    note over RC,SSE: 若 reader.read() 抛错 → schedule(nextReconnectDelay)
```

**图表来源**
- [static/app.js:1276-1345](file://static/app.js#L1276-L1345)
- [static/app.js:1184-1190](file://static/app.js#L1184-L1190)
- [static/app.js:1203-1265](file://static/app.js#L1203-L1265)
- [static/app.js:1473-1500](file://static/app.js#L1473-L1500)

## 详细组件分析

### 1. 退避翻倍策略：`nextReconnectDelay(prevMs)`

#### 行为语义

`nextReconnectDelay(current)` 接受「本次已等待时长」，返回「下次应等待时长」。实现是一行：`(current || RECONNECT_BASE_MS) * 2` 取 `Math.min(..., RECONNECT_CAP_MS)`。等价逻辑为：

```mermaid
flowchart TD
    Start(["接收 current"]) --> Coalesce["用 RECONNECT_BASE_MS (1500) 兜底 current 为 0/undefined"]
    Coalesce --> Double["翻倍 = value * 2"]
    Double --> Cap{"是否超过 RECONNECT_CAP_MS (15000)?"}
    Cap -->|否| Return["返回翻倍结果"]
    Cap -->|是| ReturnCap["返回 15000"]
```

#### 表格化的用例

| 输入 | 期望输出 | 断言语义 |
| --- | --- | --- |
| `1500` | `3000` | 1.5s → 3s |
| `3000` | `6000` | 3s → 6s |
| `8000` | `15000` | 8s → 封顶 15s（不是 16s） |
| `15000` | `15000` | 封顶之后不再涨 |
| `0` | `3000` | 没记录时按起步档翻倍 |
| `undefined` | `3000` | 首次也走同一套 |

注意第 3 行：`8000 * 2 = 16000`，但被封顶截到 `15000`。**这不是简单的「翻倍上限 15000」，而是「最终值 ≤ 15000」**，因此 8000 这一档不会得到 16000。

#### 设计动机

注释明确指出历史事故：服务端重启那晚，前端每秒重连一次，日志刷满也没能真正接上。解决思路是把重试间隔做指数退避并把上限封顶，避免「越等越久却没有上限」的重连风暴。`1500` 作为起步档保证了第一次失败也不会立刻 0 秒重试。

**小节来源**
- [static/app.js:1160-1182](file://static/app.js#L1160-L1182)
- [tests/frontend/STREAM.js:7-14](file://tests/frontend/STREAM.js#L7-L14)

### 2. 看门狗判死：`watchdogDecision(now, lastByteAt, lastReattachAt)`

#### 行为语义

该函数接收当前时间、最近一次收到字节的时刻、最近一次 reattach 的时刻，返回三个状态之一：`"alive"`、`"cooldown"`、`"reattach"`。实现是两段守卫判断：

```mermaid
flowchart TD
    Start(["now, lastByteAt, lastReattachAt"]) --> SilenceCheck{"now - lastByteAt <= 45000 ?"}
    SilenceCheck -->|是| Alive["返回 'alive'"]
    SilenceCheck -->|否| CoolCheck{"now - lastReattachAt < 20000 ?"}
    CoolCheck -->|是| Cooldown["返回 'cooldown'"]
    CoolCheck -->|否| Reattach["返回 'reattach'"]
```

#### 表格化的用例

| `lastByteAt` 相对值 | `lastReattachAt` | 期望 | 理由 |
| --- | --- | --- | --- |
| `T0 - 10_000` | `0` | `alive` | 10 秒前刚有字节 |
| `T0 - 45_000` | `0` | `alive` | 正好 45s 不算死（严格 >45 才判死） |
| `T0 - 46_000` | `0` | `reattach` | 46s 没动静 |
| `T0 - 46_000` | `T0 - 5_000` | `cooldown` | 5 秒前刚重发过 |
| `T0 - 46_000` | `T0 - 20_000` | `reattach` | 冷却正好到点（20s）可以再来一次 |
| `T0 - 600_000` | `0` | `reattach` | 从未重发过（`0`）不算「刚重发过」 |
| `T0` | `0` | `alive` | 刚 touch 过当然活着 |

两个数值都有明确的设计依据：`45000` 是「服务端每 15s 保活一次 ping，3 个周期加余量」；`20000` 是「别让自己拖进重连风暴」的冷却窗口。`lastReattachAt = 0` 表示「从未重发过」，此时它小于任意正数差值会被误判为冷却，但由于 45s 未字节会先命中 `alive`，所以正常路径下不会误入冷却分支；显式地用 `0` 覆盖也是为了让未来改动不改变语义。

#### 看门狗的落地

`createStreamWatchdog` 内部维护 `lastByteAt` 与 `lastReattachAt`，每 5s 调用一次 `watchdogDecision`。当判定为 `reattach` 时，更新 `lastReattachAt = Date.now()`、停止定时器、打印进度提示，然后回调 `onDead`（即 `attachTaskView`），从而实现「从头再连 + since=0 全量回放与服务器对账」。

**小节来源**
- [static/app.js:1184-1190](file://static/app.js#L1184-L1190)
- [static/app.js:1236-1265](file://static/app.js#L1236-L1265)
- [tests/frontend/STREAM.js:16-27](file://tests/frontend/STREAM.js#L16-L27)

### 3. 两条通道：思考通道与正文通道

`appendTaskReasoning(token, round, finished, kind="thinking")` 通过第四参数区分通道：

| 通道值 | DOM 类名 | 行为 |
| --- | --- | --- |
| `"thinking"` | `tr-think` | 折成 `<details>`；`done=true` 时 `open=false`（折叠而非删除） |
| `"content"`（默认） | `tr-answer` | 普通 `div`；`done=true` 时加 `is-done` 标志，留在流里 |

#### 思考通道的职责

- 首段调用时创建含 `tr-flow tr-think` 的节点，标题显示「生成中 · Xs | Y 字」，`open=true` 可见。
- 每次追加 token 都刷新标题字数与耗时（心跳驱动的增量）。
- `done=true` 时 `_thinkSummary(ref, false)` 收起，只保留一份可展开的披露；`thinkRef = null`。
- 旧实现是在一轮结束时整条 `remove`，导致历史里找不到，因此改为「折叠 ≠ 删除」。

#### 正文通道的职责

- 首段调用时创建 `tr-flow tr-answer` 节点，推入 `answerBoxes`。
- `done=false` 时标记为半截话。
- `done=true` 时给节点加 `is-done` 类，并清空 `answerRef`——这代表「这条答复已经定型，供人类阅读」。
- 新一轮开始时，只清理那些「没收尾」的半截话（既不在 DOM 中或不含 `is-done` 的条目），`answerBoxes` 复位，保证定型的答复不被下一轮带走。

```mermaid
flowchart TD
    Call(["appendTaskReasoning(token, round, done, channel)"]) --> Chan{"channel == 'thinking'?"}
    Chan -->|是| ThinkCreate["确保 think 节点"]
    Chan -->|否| ContentCreate["清除未收尾半截答案"]
    ThinkCreate --> Append["_flowAppend(ref, token)"]
    ContentCreate --> Append
    Append --> DoneCheck{"done ?"}
    DoneCheck -->|否| End([结束])
    DoneCheck -->|是| ThinkDone{"是 thinking ?"}
    ThinkDone -->|是| Fold["折起来 open=false<br/>thinkRef = null"]
    ThinkDone -->|否| MarkDone["加 is-done<br/>answerRef = null"]
    Fold --> End
    MarkDone --> End
```

**图表来源**
- [static/app.js:2192-2225](file://static/app.js#L2192-L2225)

**小节来源**
- [static/app.js:2192-2225](file://static/app.js#L2192-L2225)
- [tests/frontend/TASKFLOW.js:17-52](file://tests/frontend/TASKFLOW.js#L17-L52)

### 4. 流式收尾语义

收尾由 `done === true` 触发，不同通道的语义不同：

- **思考收尾**：`_thinkSummary(ref, false)` 更新标题为仅含字数的披露标题，然后把 `ref.box.open = false` 折叠。节点留在 DOM 树中，`thinkRef` 被清空，后续同一轮的新思考段会通过 `processState.lastThinkingRow` 续写到同一份披露。
- **正文收尾**：加 `is-done` 标志，`answerRef = null`。定型后的块留在流里，成为人类可读的答复。下一轮起始时只移除那些尚未 `is-done` 的半截话。

这一语义由 `tests/frontend/TASKFLOW.js` 逐条断言：思考折叠后节点仍在流里、折叠标题只报字数不带轮次、定型答复不会被下一轮带走、第二轮半截话被第三轮带去但第三轮的半截又被第四轮带走。

```mermaid
stateDiagram-v2
    [*] --> 思考_进行中 : "channel=thinking, done=false"
    思考_进行中 --> 思考_已定型 : "done=true → open=false"
    思考_已定型 --> 思考_已定型 : "同轮续写同一份披露"
    [*] --> 正文_半截 : "channel=content, done=false"
    正文_半截 --> 正文_半截 : "继续追加"
    正文_半截 --> 正文_定型 : "done=true → 加 is-done"
    正文_定型 --> 正文_定型 : "留在流里供人类阅读"
    正文_半截 --> 正文_半截 : "新轮起手时被清理"
```

**图表来源**
- [static/app.js:2192-2225](file://static/app.js#L2192-L2225)

**小节来源**
- [static/app.js:2192-2225](file://static/app.js#L2192-L2225)
- [tests/frontend/TASKFLOW.js:28-52](file://tests/frontend/TASKFLOW.js#L28-L52)

### 5. 与 HEARTBEAT、TASKFLOW、TRACEROW 的协作点

#### HEARTBEAT（清空心跳位）

心跳位是一条由 TRACEROW 产生的临时提示行（`tr-live` 类），用于「模型还没有吐任何字」的阶段。协作点有两处：

1. **正文开启时撤掉**：`appendTaskReasoning` 在非 thinking 通道首段时调用 `_clearToolChip()`，把心跳位彻底移除，因为文字本身已经在动。
2. **心跳写入思考行标题**：HEARTBEAT 的 `_hbPaint` 优先把秒数绘进正在 live 的思考行标题（`hbThinkLabel`），如果思考行还没出现才借心跳行兜底。因此 HEARTBEAT 与思考通道天然融合为一行，而不是额外多占一行。

#### TASKFLOW（思考折叠与回合隔离）

TASKFLOW 提供流式块的形状语言：无头像、无「生成器 · 第 N 轮」标签、无气泡边框（`task-process-bubble`、`task-process-who`、`avatar` 都不应出现在过程流中）。`appendTaskReasoning` 中的 `ensureTaskProcessHost` / `_flowBox` 即来自这套语言。回合隔离由 `round` 字段驱动——`thinkRef` 在收尾后置空，下一轮思考自然另起一份披露；`answerBoxes` 则保存各轮定型结果。

#### TRACEROW（tool_call_start / tool_result 并行走心跳位）

TRACEROW 负责工具调用行，心跳位（`toolChip`）与其共享宿主。`appendTaskReasoning` 的正文入口调用 `_clearToolChip()`，正是「模型开始说话：把正在执行那条心跳撤掉」——心跳位不能和正文内容共存。`handleTaskEvent` 中的 `task_reasoning` 处理器直接透传到 `appendTaskReasoning`，而 tool 相关事件由 TRACEROW 侧处理，两者互不干扰，仅通过 `toolChip` 的生命周期同步。

```mermaid
graph LR
    HB["HEARTBEAT<br/>_hbTick / _beat"] --> TK["TASKFLOW<br/>appendTaskReasoning"]
    TR["TRACEROW<br/>tool_call_start / tool_result"] --> HB
    TR --> HK["_clearToolChip 撤心跳位"]
    TK --> HK
    TK --> FL["DOM<br/>tr-think / tr-answer"]
    FL --> TT["测试<br/>TASKFLOW.js"]
```

**图表来源**
- [static/app.js:1473-1500](file://static/app.js#L1473-L1500)
- [static/app.js:1990-2180](file://static/app.js#L1990-L2180)
- [static/app.js:2188-2225](file://static/app.js#L2188-L2225)

**小节来源**
- [static/app.js:1990-2180](file://static/app.js#L1990-L2180)
- [static/app.js:2188-2225](file://static/app.js#L2188-L2225)
- [tests/frontend/TASKFLOW.js:54-64](file://tests/frontend/TASKFLOW.js#L54-L64)

## 依赖关系分析

```mermaid
graph TB
    STREAM["STREAM 自愈<br/>app.js:1160-1265"] --> NEXT["nextReconnectDelay"]
    STREAM --> WDG["watchdogDecision"]
    STREAM --> RTD["createTaskReconnector"]
    STREAM --> SWG["createStreamWatchdog"]
    RTEC["attachTaskView<br/>app.js:1276"] --> STREAM
    RTEC --> CC["createTaskReconnector"]
    RTEC --> SD["createStreamWatchdog"]
    RTEC --> CT["connectTaskStream"]
    CT --> WDG["watchdog.touch()"]
    CT --> HTE["handleTaskEvent"]
    HTE --> AR["appendTaskReasoning<br/>app.js:2192"]
    AR --> HC["HEARTBEAT _clearToolChip"]
    AR --> TF["TASKFLOW 流式块"]
```

**图表来源**
- [static/app.js:1160-1265](file://static/app.js#L1160-L1265)
- [static/app.js:1276-1345](file://static/app.js#L1276-L1345)
- [static/app.js:1473-1500](file://static/app.js#L1473-L1500)
- [static/app.js:2192-2225](file://static/app.js#L2192-L2225)

从耦合角度看，`nextReconnectDelay` 与 `watchdogDecision` 是**纯函数**，不读取模块变量，因此可以脱离 UI 运行并由 `tests/frontend/STREAM.js` 直接断言——这是把它们从 `attachTaskView` 闭包中提取出来的根本原因。它们唯一的副作用入口在工厂函数 `createTaskReconnector` / `createStreamWatchdog` 内。

**小节来源**
- [static/app.js:1160-1265](file://static/app.js#L1160-L1265)
- [tests/frontend/STREAM.js:1-27](file://tests/frontend/STREAM.js#L1-L27)

## 性能考量

流式渲染的另一个重要优化点与自愈并列存在：`queueBubbleRender` / `queueScroll` 利用 `requestAnimationFrame` 做帧合并。流式事件一帧内可能到达多次，如果每次 chunk 都全量重渲染 Markdown 再读一次 `getBoundingClientRect` 写 `scrollTop`，对长回复会退化为 O(n²) 加持续的同步布局（layout thrashing）。合并后一帧最多渲染一次、定位一次。这与自愈的两条规则共同构成「不断线、不刷屏」的体验保障。

此外，`createStreamWatchdog` 的扫描周期固定为 5s，`WATCHDOG_SILENCE_MS = 45000` 恰好是 3 个周期，因此判死决策的粒度就是 5s，不会产生高频抖动。

[本节为通用指导，无需源码引用]

## 故障排查指南

下表汇总两类自愈相关问题的症状、根因与建议排查手段：

| 现象 | 可能原因 | 检查点 |
| --- | --- | --- |
| 服务端重启时日志刷屏、始终接不上 | 重连间隔没退避 | 查看日志中 `↻ 事件流断开` 的时间戳间隔是否呈 1500→3000→6000 增长 |
| 连接长时间冻住不恢复 | 看门狗未触发 | 确认 `lastByteAt` 是否在 `touch()` 后被更新（含心跳 ping） |
| 断线后立即反复重连（重连风暴） | 冷却期失效 | 确认 `lastReattachAt` 在 `reattach` 分支被设为 `Date.now()` |
| 对话卡片写着「需要你响应」但实际已完成 | 半开连接未被察觉 | 检查 45s 沉默阈值是否被服务端保活 ping 持续刷新 |
| 历史翻不到某次思考块 | 思考块被删除而非折叠 | 确认节点类名仍含 `tr-think` 且 `__body.children.indexOf(tb) >= 0` |
| 定型答复被下一轮冲掉 | `is-done` 未设置或早清 | 检查 `answerBoxes` 过滤条件是否排除了含 `is-done` 的元素 |
| 心跳位在正文出现后仍然可见 | 未调用 `_clearToolChip` | 检查非 thinking 通道首段分支 |

**小节来源**
- [static/app.js:1160-1265](file://static/app.js#L1160-L1265)
- [static/app.js:1276-1345](file://static/app.js#L1276-L1345)
- [static/app.js:2192-2225](file://static/app.js#L2192-L2225)

## 结论

STREAM 子系统的自愈能力由三条相互独立的防线组成：

1. **连接层退避**：`nextReconnectDelay` 以 `(value || 1500) * 2` 取 15000 封顶，解决了服务端重启导致的 1Hz 重连风暴。
2. **链路层判死**：`watchdogDecision` 以 45s 沉默阈值 + 20s 冷却窗口判定半开连接，并在 `reattach` 后重置冷却计数，把自己从中拉出。
3. **渲染层通道化**：`appendTaskReasoning` 以 `channel` 区分思考与正文两条通道，分别承担「折叠而非删除」与「定型后即人读」两种收尾语义。

两条纯函数被提升出 `attachTaskView` 闭包后，获得了独立的测试契约（`tests/frontend/STREAM.js`）与更清晰的职责边界；而思考折叠、答复定型、心跳位清理则由 `tests/frontend/TASKFLOW.js` 与 HEARTBEAT/TRACEROW 三方共同收敛。这种「规则可测 + 通道分明 + 收尾语义清晰」的组合，是事件流在长连接、断线与半开连接场景下保持自愈能力的核心。

[本节为总结性内容，无需源码引用]