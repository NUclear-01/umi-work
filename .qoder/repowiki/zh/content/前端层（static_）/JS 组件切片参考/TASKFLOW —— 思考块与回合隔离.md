# TASKFLOW —— 思考块与回合隔离

<cite>
**本文档引用的文件**   
- [static/app.js](file://static/app.js)
- [tests/frontend/TASKFLOW.js](file://tests/frontend/TASKFLOW.js)
- [devtools/frontend_slice.py](file://devtools/frontend_slice.py)
- [framework/manager.py](file://framework/manager.py)
- [framework/llm_node.py](file://framework/llm_node.py)
</cite>

## 目录
1. [引言](#引言)
2. [项目结构定位](#项目结构定位)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖分析](#依赖分析)
7. [性能考量](#性能考量)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)

## 引言

本章节聚焦于前端链路中**最容易改坏的定型语义**——`TASKFLOW`：思考块（reasoning）与答复正文（answer）在流式渲染过程中的节点生命周期、回合隔离规则以及形状语言约束。它的核心风险在于：**旧实现会在"一轮结束"时把整条元素 `remove`，导致历史回放和 DOM 对账找不到这条推理痕迹**；同时正文通道与心跳位混用，会造成"模型开口"时无心跳提示或重复显示。

本文档逐条给出定型规则、代码位置与测试断言的对应关系，便于回归定位。

## 项目结构定位

该语义横跨三层：

- **后端事件源**：`framework/llm_node.py` 通过 `task_reasoning` 事件下发流式 token，携带 `content`、`round`、`done`、`channel`；`framework/manager.py` 把它分派给前端处理器。
- **前端调度**：`static/app.js` 的 `TASK_EVENT_HANDLERS` 表把 `task_reasoning` 路由到 `appendTaskReasoning`。
- **测试切片**：`tests/frontend/TASKFLOW.js` 由 `devtools/frontend_slice.py --run TASKFLOW` 驱动，复用同一个 `TASKFLOW-BEGIN`…`TASKFLOW-END` 标记范围内的前端代码进行快照校验。

```mermaid
graph TB
    subgraph "后端"
        LLM["llm_node.py<br/>task_reasoning 事件"]
        MGR["manager.py<br/>事件分发"]
    end
    subgraph "前端 (app.js)"
        HANDLER["TASK_EVENT_HANDLERS<br/>task_reasoning"]
        APPEND["appendTaskReasoning"]
        FLOW["_flowBox / _flowAppend"]
        HEART["hb 相关函数"]
    end
    subgraph "测试"
        TF["TASKFLOW.js"]
        SLICE["frontend_slice.py"]
    end
    LLM --> MGR
    MGR --> HANDLER
    HANDLER --> APPEND
    APPEND --> FLOW
    APPEND --> HEART
    TF --> SLICE
    SLICE --> HANDLER
```

**图表来源**
- [framework/llm_node.py:843](file://framework/llm_node.py#L843)
- [static/app.js:1488](file://static/app.js#L1488)

**本节来源**
- [framework/llm_node.py:843](file://framework/llm_node.py#L843)
- [framework/manager.py:242](file://framework/manager.py#L242)
- [static/app.js:1488](file://static/app.js#L1488)
- [devtools/frontend_slice.py:150](file://devtools/frontend_slice.py#L150)

## 核心组件

### 1. `appendTaskReasoning(token, round, done, channel)`

这是定型语义的唯一入口，承担了四件事：

1. 若 `channel !== "thinking"`（即正文通道），先调用 `_clearToolChip()` 把上一轮的心跳位撤掉，保证"正文开始"这一动作不遗留独立行。
2. 通过 `ensureTaskProcessHost().querySelector(".task-process-body")` 拿到本轮宿主体。
3. 用 `thinkRef` / `answerRef` 引用当前行；首次命中时走新建分支：**正文通道会先遍历 `answerBoxes`，移除所有仍连通且不带 `is-done` 的"半截话"**，再清空数组重建。思考通道则不做清理。
4. 收尾时：思考走 `_thinkSummary(ref, false)` + `ref.box.open = false`（折起来）**而非删除**，并置空 `thinkRef`；正文通道加 `is-done` 类名并把 `answerRef` 置空。

**关键判定**：`ref.text.isConnected` 用于判断上一轮留下的流式块是否仍然挂在 DOM 上；断开即视为"上一轮已结束"，需要换新块。

**本节来源**
- [static/app.js:2192](file://static/app.js#L2192)
- [static/app.js:2195](file://static/app.js#L2195)
- [static/app.js:2196](file://static/app.js#L2196)

### 2. `_flowBox(kind)` — 形状语言锚点

该工厂决定**过程流里能出现的形态**：

- `kind === "think"`：创建 `<details>`，设置 `className = "tr-row tr-flow tr-think"`，`open = true`，内嵌一个 `summary.tr-flow-sum`，其内部包含图标容器（`tr-flow-ico`，含 LIVE/STATIC 两帧占位）与文案槽 `tr-flow-sum-text`。
- 其余情况：创建 `<div>`，`className = "tr-row tr-flow tr-answer"`。

两段共用一个 `div.tr-md` 作为 Markdown 正文容器。**这就是形状语言契约**：过程流里只有 `tr-think` 与 `tr-answer`，不含 `avatar`、`task-process-who`、`task-process-bubble`。

**本节来源**
- [static/app.js:2142](file://static/app.js#L2142)

### 3. 心跳机制 — `_hbPaint` / `_beat` / `_setNotice` / `_clearToolChip`

心跳的设计要点是"并入标题，不再单独成行"：

- `_hbPaint()` 优先画在**已存在的 thinking 行标题**上（`_thinkSummary(ref, true, hbSecs(...))`），其次回退到兜底工具行文本；只要有任何可用落点就返回 `true`，表示"不需要新行"。
- `_beat()` 从后端 `text` 里按正则 `/生成中\s*(\d+)\s*s/` 提取时间戳建立 anchor，每 1 秒 `_hbTick` 刷新一次。
- `_setNotice(text)` 只在没有可画位置时才 `_traceRow("tool", ...)` 开一条 `tr-live` 兜底行；更新时原地改写 `.tr-text`，避免第二帧 emoji 又上屏。
- `_clearToolChip()` 停止计时器、摘除兜底行并把 `toolChip` 置空——**正文通道第一次 `appendTaskReasoning` 就会调用它**。
- `__clears` 计数器在 `devtools/frontend_slice.py` 中拦截 `_clearToolChip` 写入，供测试第⑥断言校验。

**本节来源**
- [static/app.js:1978](file://static/app.js#L1978)
- [static/app.js:2017](file://static/app.js#L2017)
- [static/app.js:2020](file://static/app.js#L2020)
- [static/app.js:2040](file://static/app.js#L2040)
- [static/app.js:2043](file://static/app.js#L2043)
- [static/app.js:2048](file://static/app.js#L2048)
- [devtools/frontend_slice.py:150](file://devtools/frontend_slice.py#L150)

### 4. `_thinkSummary(ref, live, secs)`

负责把"字数 / 时间"写进 `summary.tr-flow-sum-text`：

- `live = true`：文案为 `思考 · 生成中 <secs>s｜<chars> 字`（通过 `hbThinkLabel` 拼装），头部图标保持 LIVE 态。
- `live = false`（收尾）：去掉 LIVE 态，文案变为"只报字数、不带轮次"的形式（正则 `/字/` 通过说明）。
- 收尾后紧接着 `ref.box.open = false`，即**折叠而不是删除**。

**本节来源**
- [static/app.js:2162](file://static/app.js#L2162)
- [static/app.js:1999](file://static/app.js#L1999)
- [static/app.js:2192](file://static/app.js#L2192)

## 架构总览

下图展示一次"思考 → 收尾折叠 → 正文 → 下一轮接力"的完整数据流。

```mermaid
sequenceDiagram
    participant Backend as "llm_node.py"
    participant Manager as "manager.py"
    participant App as "app.js"
    participant Ref as "thinkRef / answerRef"
    participant Body as ".task-process-body"

    Note over Backend,App: 第一轮·思考阶段
    Backend->>Manager: task_reasoning(content="先看", round=1, done=false, channel="thinking")
    Manager->>App: appendTaskReasoning(...)
    App->>Body: _flowBox("think") → .tr-think
    App->>Ref: thinkRef 指向新块
    App->>Ref: open=true，标题"生成中 0s | 0 字"

    Backend->>Manager: task_reasoning(content="", round=1, done=true, channel="thinking")
    Manager->>App: appendTaskReasoning(...)
    App->>App: _thinkSummary(false) → 标题只报字数
    App->>Ref: box.open = false（折起来，不移除）
    App->>Ref: thinkRef = null

    Note over Backend,App: 第一轮·正文阶段（未定型）
    Backend->>Manager: task_reasoning(content="这一版", round=1, done=false, channel="content")
    App->>Body: _flowBox("answer") → .tr-answer（无 is-done）
    App->>Ref: answerRef 指向该块

    Note over Backend,App: 第一轮·正文收尾（定型）
    Backend->>Manager: task_reasoning(content="", round=1, done=true, channel="content")
    App->>App: box.classList.add("is-done")
    App->>Ref: answerRef = null

    Note over Backend,App: 第二轮·接管半截话（未定型会被带走）
    Backend->>Manager: task_reasoning(content="下一轮起手但是半截", round=2, done=false, channel="content")
    App->>App: 遍历 answerBoxes，移除未带 is-done 的块
    App->>Body: _flowBox("answer") 另起一块
    App->>Ref: answerRef 指向第 2 轮的新块
```

**图表来源**
- [static/app.js:2192](file://static/app.js#L2192)
- [static/app.js:2142](file://static/app.js#L2142)
- [static/app.js:1488](file://static/app.js#L1488)

**本节来源**
- [static/app.js:2192](file://static/app.js#L2192)
- [static/app.js:2142](file://static/app.js#L2142)

## 详细组件分析

### 定型语义一：思考块必须"折起"而非"删除"

**意图**：思考流的最后一个 token 到达（`done=true`）时，应把 `<details>` 折叠（`open=false`）以呈现一份披露条目，但**绝不能从 `.task-process-body` 上 `remove`**。因为历史回放、DOM 对账、`indexOf(tb) >= 0` 等全部逻辑都依赖这个节点存在；旧实现一轮结束就 `remove`，会导致历史中找不到这条推理痕迹。

**对应代码位置**：
- `appendTaskReasoning` 收尾分支：`ref.box.open = false; thinkRef = null`（`static/app.js:2192`）。
- `_thinkSummary(ref, false)` 被调用来重算标题只报字数（`static/app.js:2162`）。

**验证方法**：测试第②批直接断言 `eq(__body.children.indexOf(tb) >= 0, true, "折叠 ≠ 删除：节点必须还在流里")`（`tests/frontend/TASKFLOW.js:30`）。

**本节来源**
- [static/app.js:2192](file://static/app.js#L2192)
- [static/app.js:2162](file://static/app.js#L2162)
- [tests/frontend/TASKFLOW.js:28](file://tests/frontend/TASKFLOW.js#L28)

### 定型语义二：折叠标题只报字数、不带轮次

**意图**：标题文案只能描述"多少字"，不能暴露"第 N 轮"。轮次是后端日志坐标，属于调试信息，不应呈现给用户。

**对应代码位置**：
- `hbThinkLabel(secs, chars)` 产出 `"思考 · 生成中 " + secs + "s｜" + chars + " 字"`，其中不含轮次（`static/app.js:1999`）。
- 收尾时用同一句模板覆盖，测试用 `/字/.test(tb.children[0].textContent) && !/轮/.test(tb.children[0].textContent)` 断言（`tests/frontend/TASKFLOW.js:29`）。

**本节来源**
- [static/app.js:1999](file://static/app.js#L1999)
- [tests/frontend/TASKFLOW.js:29](file://tests/frontend/TASKFLOW.js#L29)

### 定型语义三：正文通道与回合隔离

**意图**：

- **每轮定型的答复单独一块且永久保留**。`answerRef` 在收尾时置空，下一轮起笔时 `answerRef.box && answerRef.box.isConnected` 为假，于是 `_flowBox` 重新建块，并先把 `answerBoxes` 里**未带 `is-done` 的半截块**移除，最后把新块推入 `answerBoxes`。
- **未定型的半截话会被下一轮"带走"**：第 3 轮起手时，第 2 轮若未定型则该块消失；新轮另起一块，因此 `tr-answer` 数量 = 定型个数 + 当前半截。
- **定型过的答复绝不因下一轮起笔而被移走**：`if (!old.isConnected || old.classList.contains("is-done")) continue;` 保护了已定型的块（`static/app.js:2200`）。

**对应代码位置**：
- `appendTaskReasoning` 中新块分支（`static/app.js:2196-2211`）。
- 测试第③批覆盖了：首轮一块非定型 → 收尾变 `is-done` → 第二轮另起一块数量=2 → 第二轮收尾定型 → 第三轮"半截被第四轮带走"（`tests/frontend/TASKFLOW.js:32-50`）。

**本节来源**
- [static/app.js:2196](file://static/app.js#L2196)
- [static/app.js:2200](file://static/app.js#L2200)
- [tests/frontend/TASKFLOW.js:32](file://tests/frontend/TASKFLOW.js#L32)

### 定型语义四：两条通道不共用节点

**意图**：`tr-think` 与 `tr-answer` 各自独立，前者 ≠ 后者，且混用会导致 UI 错乱。

**对应代码位置**：
- `let ref = thinking ? thinkRef : answerRef;` 选择引用（`static/app.js:2196`）。
- `_flowBox` 依据 `kind` 区分 `tr-think` / `tr-answer`（`static/app.js:2145`）。
- 测试第④批断言两者长度均 ≥ 1 且不相等（`tests/frontend/TASKFLOW.js:52`）。

**本节来源**
- [static/app.js:2196](file://static/app.js#L2196)
- [static/app.js:2145](file://static/app.js#L2145)
- [tests/frontend/TASKFLOW.js:52](file://tests/frontend/TASKFLOW.js#L52)

### 定型语义五：形状语言

**意图**：过程流里不应再出现头像（`avatar`）、角色标签（`task-process-who`）、气泡外壳（`task-process-bubble`），只有干净的 `tr-think` / `tr-answer` 区块。这是"什么都想展示"旧样式的反面。

**对应代码位置**：
- `_flowBox` 构造的 className 仅包含 `tr-row`、`tr-flow`、`tr-think` / `tr-answer`（`static/app.js:2145`）。
- 测试第⑤批通过 `__classes(__body)` 遍历所有后代节点的 `className` 做否定检查（`tests/frontend/TASKFLOW.js:55`）。

**本节来源**
- [static/app.js:2145](file://static/app.js#L2145)
- [tests/frontend/TASKFLOW.js:55](file://tests/frontend/TASKFLOW.js#L55)

### 定型语义六：心跳清理

**意图**：正文开始时须调用清理接口把心跳位撤掉（`__clears >= 1`）；心跳不再单独成行，而是并进思考标题。

**对应代码位置**：
- `appendTaskReasoning` 第一行：`if (!thinking) _clearToolChip();`（`static/app.js:2193`）。
- `_clearToolChip()` 停止定时器、摘除 `.tr-live` 兜底行并把 `toolChip` 置空（`static/app.js:2053`）。
- `_hbPaint()` 有落点时返回 `true`，不会新增兜底行（`static/app.js:2017`）。
- `devtools/frontend_slice.py` 中 `function _clearToolChip() { __clears += 1; }` 提供计数观测（`static/app.js:151`）。
- 测试第⑥批断言 `eq(__clears >= 1, true, "正文开始要清掉心跳位")`（`tests/frontend/TASKFLOW.js:64`）。

**本节来源**
- [static/app.js:2193](file://static/app.js#L2193)
- [static/app.js:2053](file://static/app.js#L2053)
- [static/app.js:2017](file://static/app.js#L2017)
- [devtools/frontend_slice.py:151](file://devtools/frontend_slice.py#L151)
- [tests/frontend/TASKFLOW.js:64](file://tests/frontend/TASKFLOW.js#L64)

### 流程控制图：`appendTaskReasoning` 的完整分支

```mermaid
flowchart TD
    Start(["appendTaskReasoning(token, round, done, channel)"]) --> CheckChannel{"channel == 'thinking'?"}
    CheckChannel -->|否| ClearHeartbeat["_clearToolChip()<br/>撤心跳兜底行"]
    CheckChannel -->|是| GetBody
    ClearHeartbeat --> GetBody["取 .task-process-body"]
    GetBody --> GetRef{"thinking ? thinkRef : answerRef"}
    GetRef --> RefValid{"ref 存在且 text.isConnected ?"}
    RefValid -->|是| AppendToken
    RefValid -->|否| NewBranch["新建分支"]
    NewBranch --> CleanHalf{"是否正文通道？"}
    CleanHalf -->|是| RemoveUnfinished["遍历 answerBoxes：<br/>移除未带 is-done 的半截块<br/>reset array"]
    CleanHalf -->|否| SkipClean
    RemoveUnfinished --> MakeBox["_flowBox(kind)<br/>追加到 body"]
    SkipClean --> MakeBox
    MakeBox --> SetRefs["设置 thinkRef / answerRef<br/>thinking 则 _thinkSummary(true)"]
    SetRefs --> AppendToken["_flowAppend(ref, token)"]
    AppendToken --> DoneCheck{"done ?"}
    DoneCheck -->|否| End(["返回"])
    DoneCheck -->|是| ThinkOrAnswer{"thinking ?"}
    ThinkOrAnswer -->|是| FoldThink["_thinkSummary(false)<br/>box.open = false<br/>thinkRef = null"]
    ThinkOrAnswer -->|否| MarkDone["box.classList.add('is-done')<br/>answerRef = null"]
    FoldThink --> End
    MarkDone --> End
```

**图表来源**
- [static/app.js:2192](file://static/app.js#L2192)
- [static/app.js:2142](file://static/app.js#L2142)

## 依赖分析

```mermaid
graph LR
    LLM["framework/llm_node.py<br/>task_reasoning 事件"] --> MGR["framework/manager.py<br/>_on_task_reasoning"]
    MGR --> HANDLER["static/app.js<br/>TASK_EVENT_HANDLERS"]
    HANDLER --> APPEND["appendTaskReasoning"]
    APPEND --> FBOX["_flowBox"]
    APPEND --> CLEAR["_clearToolChip"]
    CLEAR --> NOTICE["_setNotice"]
    APPEND --> SUM["_thinkSummary"]
    SUBSYS["static/app.js<br/>_hbPaint / _beat / HB_SEC_RX"] --> APPEND
```

**图表来源**
- [framework/llm_node.py:843](file://framework/llm_node.py#L843)
- [framework/manager.py:242](file://framework/manager.py#L242)
- [static/app.js:1488](file://static/app.js#L1488)
- [static/app.js:2192](file://static/app.js#L2192)
- [static/app.js:1978](file://static/app.js#L1978)

**本节来源**
- [framework/llm_node.py:843](file://framework/llm_node.py#L843)
- [framework/manager.py:242](file://framework/manager.py#L242)
- [static/app.js:1488](file://static/app.js#L1488)

## 性能考量

- **心跳归前端**：后端每 15 秒才发一条心跳，若让界面每 15 秒刷新一次，人分不清"在想"还是"死了"。改为每秒本地递增，但不编造字符数——只统计实际收到的 token 数（`static/app.js:1978`）。
- **不刷满日志**：如果改成后端每秒广播一条，过程流与会话日志都会被冲满；心跳只作为时间标注而不进入主通道。
- **`_hbPaint` 短路**：只要有 thinking 或 answer 行存在就立即返回，避免每次都创建新的兜底行（`static/app.js:2017`）。
- **`_flowBox` 轻量**：每次新建只做一次 `createElement` + 一次 `appendChild`；思考路径只在首轮新建，后续复用同节点 `innerHTML` 拼接。

## 故障排查指南

| 现象 | 可能原因 | 核查位置 |
| --- | --- | --- |
| 历史回放找不到某条推理痕迹 | 思考收尾走了 `remove` 而非 `open=false` | `static/app.js:2192` |
| 折叠标题中出现"第 N 轮" | 标题模板误插了 `round` | `static/app.js:1999` |
| 第二轮开始后第一轮答复消失了 | 正文收尾分支没给 `is-done`，被新一轮清理 | `static/app.js:2200` |
| `tr-answer` 数量少于预期 | 未定型块被"带走"属正常；需确认定型标志 | `tests/frontend/TASKFLOW.js:32` |
| `tr-think` 与 `tr-answer` 指向同一节点 | 两处通道复用了同一 `ref` 变量 | `static/app.js:2196` |
| 页面出现 `avatar` / `task-process-who` / `task-process-bubble` 类名 | 形状语言被绕过 | `tests/frontend/TASKFLOW.js:55` |
| 正文开始后仍有 "生成中 …s" 单行 | `_clearToolChip()` 未调用或 `__clears` 未累加 | `static/app.js:2193`、`devtools/frontend_slice.py:151` |
| 心跳秒数回拨为负 | `hbSecs` 未用 `Math.max(0, ...)` 保护 | `static/app.js:1990` |

**本节来源**
- [static/app.js:2192](file://static/app.js#L2192)
- [static/app.js:1999](file://static/app.js#L1999)
- [static/app.js:2200](file://static/app.js#L2200)
- [static/app.js:2193](file://static/app.js#L2193)
- [devtools/frontend_slice.py:151](file://devtools/frontend_slice.py#L151)
- [static/app.js:1990](file://static/app.js#L1990)

## 结论

TASKFLOW 的定型语义可以浓缩为一句话：**思考块永远保留、只是折叠；正文块按回合隔离、定型永不回收；两条通道各自拥有独立节点；心跳并入标题、正文开启即清除兜底行。** 这六条规则分别落在 `static/app.js` 的 `appendTaskReasoning`、`_flowBox`、`_thinkSummary`、心跳函数族，并被 `tests/frontend/TASKFLOW.js` 的六个断言批次逐一锁定。任何改动都应先跑通这六批断言，才能避免"一处修改、全屏错位"的退化。

**本节来源**
- [tests/frontend/TASKFLOW.js:1](file://tests/frontend/TASKFLOW.js#L1)
- [static/app.js:2192](file://static/app.js#L2192)