# HEARTBEAT —— 心跳检测行

<cite>
**本文档引用的文件**
- [HEARTBEAT.js](file://tests/frontend/HEARTBEAT.js)
- [app.js](file://static/app.js)
</cite>

## 目录
1. [引言](#引言)
2. [设计目标与约束](#设计目标与约束)
3. [整体链路概览](#整体链路概览)
4. [核心函数详解](#核心函数详解)
5. [状态、计时与清理](#状态计时与清理)
6. [依赖关系分析](#依赖关系分析)
7. [故障排查指南](#故障排查指南)
8. [结论](#结论)

## 引言

“心跳”是前端在模型真正输出正文之前，用于回答“它还在想吗”的那一小段反馈。后端并不按秒推送实时秒数，而是每隔一段时间（约定为每 15 秒）向过程流播一条带“生成中 Ns｜思考 … 字 · 正文 … 字”形式的行；**秒数由前端本地每秒补，正文/思考字数只用已经收到的真实数字**。这样做的直接原因是：如果改成后端每秒一条，过程流与会话日志会被刷满；同时把心跳并入“思考”那一行的标题，可以避免在对话区里额外占一行。

本节说明心跳从**产生 → 锚定 → 计时 → 并入思考标题**的完整链路，并覆盖兜底单行显示与正文开始后的清理回收。

**节内来源**
- [app.js:1975-1981](file://static/app.js#L1975-L1981)
- [HEARTBEAT.js:1-6](file://tests/frontend/HEARTBEAT.js#L1-L6)

## 设计目标与约束

- **后端只负责“有进度”，不负责逐秒走表**：心跳行本身仍由后端以较长周期（默认 15 秒）推送。
- **秒数由前端本地补充**：对表成功后，前端用 `setInterval` 每秒读一次系统时间，把秒数累加到表格上；若收到新的后端心跳，则重新对表，已运行的时钟继续走而不重开。
- **字数绝不虚构**：“思考 X 字 / 正文 Y 字”来自已经收到的文本长度或后端真实值，前端不估算、不填充。
- **心跳只进“思考”行标题，不另起一行**：只有当思考行尚未出现时，才临时借一个工具行做兜底，等思考行落地后立刻撤掉。
- **安全兜底**：空字符串与 `null` 输入都返回 `null`，不会抛异常。
- **历史回放不做假计时**：`hbAnchorOf(text, now, fromHistory)` 中的第三参数决定行为——非运行态（例如回放任务）一律跳过，只显示当时那一行。

**节内来源**
- [HEARTBEAT.js:1-6](file://tests/frontend/HEARTBEAT.js#L1-L6)
- [app.js:1980-2003](file://static/app.js#L1980-L2003)

## 整体链路概览

```mermaid
flowchart TD
    Start(["事件进入 addTaskProgress"]) --> Decode["_flattenEchoes 解析文本"]
    Decode --> Decide{"_traceDecide 分类"}
    Decide -->|"beat"| Beat["_beat(line)"]
    Decide -->|"live"| Live["_setNotice(line)"]
    Decide -->|正式内容| Clear["_clearToolChip() 清理兜底"]
    Clear --> Append["_traceRow 追加行"]

    Beat --> Anchor["hbAnchorOf：识别心跳并保存 secs 与 at"]
    Anchor --> Valid{"是否合法心跳且 running？"}
    Valid -->|"否"| Ignore["直接返回，不改任何东西"]
    Valid -->|"是"| SetAnchor["hbAnchor = a<br/>hbTimer 未启动则开启 setInterval(1000ms)"]
    SetAnchor --> Paint["_hbPaint"]
    Paint --> HasThink{"思考行存在？"}
    HasThink -->|"是"| DropNotice["_hbDropNotice 撤掉兜底行"]
    DropNotice --> UpdateLabel["_thinkSummary(..., hbSecs(hbAnchor, Date.now()))"]
    HasThink -->|"否"| Rewrite["hbRewrite：只改写三位秒数"]
    UpdateLabel --> Continue(["等待下一次 _hbTick"])
    Rewrite --> Continue
    Ignore --> End(["结束"])
    UpdateLabel --> End
    Clear --> End
    Live --> End
```

**图源**
- [app.js:2038-2057](file://static/app.js#L2038-L2057)
- [app.js:2007-2035](file://static/app.js#L2007-L2035)
- [app.js:2162-2173](file://static/app.js#L2162-L2173)
- [app.js:2090-2102](file://static/app.js#L2090-L2102)

该链路的关键特征是：**对表只发生在后端真心跳到达时**，而**刷新只发生在每秒定时器与思考行出现时**；二者互不耦合，因此不会形成重复刷屏。

## 核心函数详解

### hbAnchorOf(shown, now, fromHistory)

这是整个心跳链路的入口过滤器。内部使用正则 `/生成中\s*(\d+)\s*s/` 匹配形如“决策节点 生成中 Ns｜思考 … 字 · 正文 … 字”的行。

- 匹配失败时返回 `null`。
- 非运行态（`fromHistory === false`）时返回 `null`，历史回放只显示该行当时样子，不造一个“从回放时刻起算”的假计时器。
- 成功时返回 `{ secs: Number(m[1]), at: nowMs }`，其中 `secs` 是后端报出的原始秒数，`at` 是收到这一行时的系统时间戳（毫秒）。

测试覆盖了以下边界：

| 场景 | 期望 |
|---|---|
| 标准心跳行 | 返回含后端 `secs` 与 `at` 的对象 |
| 工具行 `🛠️ run_tool(...)` | `null` |
| 中止提示 `⏹ 正在中止…` | `null` |
| 轮次小结 `📊 …第 N 轮｜用时 Ns…` | `null` |
| `fromHistory = true` 但任务不在跑 | `null` |
| 空字符串 | `null` |
| `null` 输入 | `null` |
| 开局 `0s` | `secs = 0`，同样起表 |

**图源**
- [app.js:1975-1987](file://static/app.js#L1975-L1987)
- [HEARTBEAT.js:11-23](file://tests/frontend/HEARTBEAT.js#L11-L23)

**节内来源**
- [app.js:1975-1987](file://static/app.js#L1975-L1987)

### hbSecs(anchor, nowMs)

计算“应该显示的秒数”。公式为：

`anchor.secs + floor(max(0, nowMs - anchor.at) / 1000)`

即：

- 以**后端那次心跳的秒数**为起点；
- 加上自收到心跳以来的整秒数；
- `nowMs < anchor.at`（系统时钟回拨）时用 `max(0, ...)` 保底，**不会出现比后端更小、也不会出现负数的秒数**。

| 条件 | 结果 |
|---|---|
| 刚对表 | 等于后端 `secs` |
| 未满一秒 | 原地不动 |
| 满一秒 | 递增 |
| 经过很长时段（如超过 45.5 秒） | 正确累加 |
| 进入三位数时长 | 支持 |
| 时钟回拨 | 保持不小于后端 `secs` |

**图源**
- [app.js:1989-1991](file://static/app.js#L1989-L1991)
- [HEARTBEAT.js:25-32](file://tests/frontend/HEARTBEAT.js#L25-L32)

**节内来源**
- [app.js:1989-1991](file://static/app.js#L1989-L1991)

### hbThinkLabel(secs, charCount)

构造“思考”行的标题标签，格式固定为：

`"思考 · 生成中 " + secs + "s｜" + charCount + " 字"`

注意这里只是**拼装标签字符串**，真正的渲染落到 `_thinkSummary`，而**字符数 `charCount` 永远来自已经收到的正文长度**，不估算。

**节内来源**
- [app.js:1993-1995](file://static/app.js#L1993-L1995)
- [HEARTBEAT.js:34-37](file://tests/frontend/HEARTBEAT.js#L34-L37)
- [app.js:2162-2173](file://static/app.js#L2162-L2173)

### hbRewrite(rawText, newSecs)

在**兜底那行**上使用：原地把“生成中 Ns”部分替换为新秒数，其余文字——包括模型名字、分隔符、思考/正文字数——**逐字保留**。

由于正则是全局替换 `生成中\s*(\d+)\s*s`，替换串写为 `"生成中 " + newSecs + "s"`，所以：

- 个位数 `Ns`、十位数、三位数都能被整段替换（不会只换一位数字）；
- 非心跳行不会被误改（因为不命中正则）；
- 前端**绝不借此写入字数**，只改秒。

**节内来源**
- [app.js:1997-2002](file://static/app.js#L1997-L2002)
- [HEARTBEAT.js:39-42](file://tests/frontend/HEARTBEAT.js#L39-L42)

### _beat、_hbTick 与 _hbPaint

三者构成心跳的运行期控制流：

- `_beat(text)`：调用 `hbAnchorOf`；失败就返回（静默忽略）。成功则更新 `hbAnchor`；若 `hbTimer` 尚未创建，就启动每秒一次的 `setInterval(_hbTick, 1000)`；最后尝试 `_hbPaint()` —— 如果能找到合适的绘制位置就完成，否则 `_setNotice(text)` 建出兜底行。
- `_hbTick()`：每次触发先判断 `taskRunning` 与 `hbAnchor`，任一不存在就 `_hbStop()`；然后 `_hbPaint()`，画不出去也 `_hbStop()`。
- `_hbPaint()`：优先写入已有思考行的标题（并撤掉兜底行），其次找兜底线；找不到就不做任何改动。

```mermaid
sequenceDiagram
    participant Server as "后端"
    participant Process as "appendTaskProcessLine"
    participant Beat as "_beat"
    participant Anchor as "hbAnchorOf"
    participant Timer as "setInterval / _hbTick"
    participant Paint as "_hbPaint"
    participant Think as "_thinkSummary"

    Server->>Process: "进度事件"
    Process->>Process: "_traceDecide(kind=beat)"
    Process->>Beat: "_beat(trimmedLine)"
    Beat->>Anchor: "hbAnchorOf(line, Date.now(), taskRunning)"
    Anchor-->>Beat: "{secs, at}"
    Beat->>Beat: "hbAnchor = a<br/>必要时启动 1000ms 定时器"
    Beat->>Paint: "_hbPaint()"
    Paint->>Think: "thinking 行存在时写入 .tr-flow-sum"
    Note over Think: "用 hbSecs(hbAnchor, Date.now()) 作为 secs"
    Timer->>Paint: "每秒触发一次"
    Paint->>Think: "刷新标题中的秒数"
```

**图源**
- [app.js:2038-2057](file://static/app.js#L2038-L2057)
- [app.js:2007-2035](file://static/app.js#L2007-L2035)
- [app.js:2162-2173](file://static/app.js#L2162-L2173)

**节内来源**
- [app.js:2038-2057](file://static/app.js#L2038-L2057)
- [app.js:2007-2035](file://static/app.js#L2007-L2035)

## 状态、计时与清理

### 状态保存点

| 名称 | 类型 | 语义 |
|---|---|---|
| `hbAnchor` | `{secs, at}` 或 `null` | 上次对表的后端秒数与收到时刻；为空表示尚未成功对过表 |
| `hbTimer` | `number \| null` | `setInterval` 句柄；没有心跳就不再白白计时 |
| `toolChip` | DOM 元素或 `null` | 心跳的唯一载体：只在兜底时占用一行，答完/换阶段即销毁 |

### 定时器的生命周期

1. 第一次收到合法心跳时，`_beat` 创建 `hbTimer`（1000ms 间隔）。
2. `_hbTick` 每秒检查 `taskRunning && hbAnchor`；只要任一项不成立就停止计时。
3. 正文开始或任务切换时，`_clearToolChip` 会调 `_hbStop()`，清空 `hbAnchor` 与 `hbTimer`。

### 正文开始与清理

`appendTaskProcessLine` 对每个事件做分诊：

- `kind === "beat"`：走 `_beat`。
- `kind === "live"`：走 `_setNotice`，用这条“活行”刷新当前提示条。
- 其他正式内容：**首先调用 `_clearToolChip()`，把兜底的心跳行拆掉**，再走正常的 `_traceRow` 流程。

这意味着：**心跳只在两种地方出现**

1. “思考”行的标题（`.tr-flow-sum`），通过 `_thinkSummary(ref, true, hbSecs(hbAnchor, Date.now()))` 更新；
2. 正文/思考行尚未出现时的兜底行，通过 `_setNotice` 创建并通过 `hbRewrite` 原地刷新。

`_hbDropNotice` 是两者衔接处：一旦检测到思考行可用，就从 DOM 中移除 `toolChip`，并把指针置空。

```mermaid
stateDiagram-v2
    [*] --> 空闲 : 任务启动
    空闲 --> 已对表 : "收到合法心跳"
    已对表 --> 已对表 : "每秒 _hbTick 刷新"
    已对表 --> 已对表 : "下次心跳重新对表"
    已对表 --> 思考行定位 : "思考行出现"
    已对表 --> 删除心跳 : "正文开始"
    思考行定位 --> 已对表 : "仍在运行"
    删除心跳 --> 空闲 : "清理 toolChip / hbAnchor / hbTimer"
    空闲 --> 空闲 : "心跳未到或 already null"
```

**图源**
- [app.js:2007-2064](file://static/app.js#L2007-L2064)
- [app.js:2090-2102](file://static/app.js#L2090-L2102)

**节内来源**
- [app.js:2007-2064](file://static/app.js#L2007-L2064)
- [app.js:2090-2102](file://static/app.js#L2090-L2102)

## 依赖关系分析

```mermaid
graph TB
    Add["addTaskProcessLine<br/>过程流分诊"] --> TraceDecide["_traceDecide(kind)"]
    TraceDecide --> Beat["_beat"]
    TraceDecide --> Notice["_setNotice"]
    TraceDecide --> Clear["_clearToolChip"]
    Beat --> Anchor["hbAnchorOf"]
    Beat --> Paint["_hbPaint"]
    Timer["_hbTick<br/>setInterval(1000ms)"] --> Paint
    Paint --> Drop["_hbDropNotice"]
    Paint --> Summary["_thinkSummary"]
    Paint --> Rewrite["hbRewrite"]
    Summary --> Label["hbThinkLabel"]
    Summary --> RawLen[".raw 字符串长度"]
    Label --> SumEl[".tr-flow-sum"]
```

**图源**
- [app.js:2038-2057](file://static/app.js#L2038-L2057)
- [app.js:2007-2064](file://static/app.js#L2007-L2064)
- [app.js:2162-2173](file://static/app.js#L2162-L2173)

## 故障排查指南

| 现象 | 可能原因 | 排查方式 |
|---|---|---|
| 心跳一直不走秒 | 没有收到后端心跳；或非运行态导致 `hbAnchorOf` 返回 `null`；或计时器未启动 | 确认进程处于运行态；检查心跳行是否满足“生成中 Ns”正则 |
| 心跳行消失后不再出现 | 正文已开始，`_clearToolChip` 已清理 `hbAnchor` 与 `hbTimer` | 属预期：心跳只存在于“思考行”出现之前的过渡阶段 |
| 秒数比后端还小，甚至为负 | 应不可能发生 | 检查系统时间回拨；`hbSecs` 中已有 `max(0, ...)` 兜底 |
| 历史回放时秒数乱跳 | `hbAnchorOf` 在非运行态直接返回 `null` | 不要期望回放能补计时；回放只显示当时文本 |
| 工具执行中断后秒数仍在增长 | `_hbTick` 在 `_hbPaint()` 找不到绘制目标时会 `_hbStop()` | 若持续增长，检查 `taskRunning` 与思考行是否存在 |
| 思考标题里的字数不对 | 前端不应填充字数 | 确认渲染来源是 `.raw` 长度而非估算 |

**节内来源**
- [app.js:1980-2003](file://static/app.js#L1980-L2003)
- [app.js:2033-2035](file://static/app.js#L2033-L2035)
- [app.js:2162-2173](file://static/app.js#L2162-L2173)
- [HEARTBEAT.js:11-42](file://tests/frontend/HEARTBEAT.js#L11-L42)

## 结论

心跳机制把“后端提供节拍、前端负责走秒”的职责切得很清晰：

1. **产生**：后端定期广播一行含“生成中 Ns”的心跳行，被 `_traceDecide` 识别为 `beat`。
2. **锚定**：`hbAnchorOf` 只做两件事——匹配正则与判运行态，然后把“后端秒数 + 收到时刻”存入 `hbAnchor`。
3. **计时**：`hbTimer` 每秒拉一次 `hbSecs(hbAnchor, Date.now())`，保证时钟不回拨越界；新心跳到来只重新对表、不重启计数器。
4. **并入思考标题**：有思考行时走 `_thinkSummary`，没有时才用 `hbRewrite` 原地刷新兜底行，正文一开始立即 `_clearToolChip` 撤销。

由此得到一组稳定、可测、避免刷满日志的行为：心跳只在过渡期占用一行，秒数由前端按秒补，而“思考多少字 / 正文多少字”始终忠实于已经收到的数据。

**节内来源**
- [app.js:1975-2102](file://static/app.js#L1975-L2102)
- [app.js:2162-2173](file://static/app.js#L2162-L2173)
- [HEARTBEAT.js:1-42](file://tests/frontend/HEARTBEAT.js#L1-L42)