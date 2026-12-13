# 前端层（static/）

<cite>
**本文档引用的文件**
- [index.html](file://static/index.html)
- [app.js](file://static/app.js)
- [markdown.js](file://static/markdown.js)
- [style.css](file://static/style.css)
- [frontend_inventory.py](file://devtools/frontend_inventory.py)
- [frontend_slice.py](file://devtools/frontend_slice.py)
- [test_frontend_boots.py](file://tests/test_frontend_boots.py)
- [test_frontend_inventory.py](file://tests/test_frontend_inventory.py)
- [test_frontend_trace_slices.py](file://tests/test_frontend_trace_slices.py)
- [test_trace_icons.py](file://tests/test_trace_icons.py)
- [test_css_trace_layout.py](file://tests/test_css_trace_layout.py)
- [TRACEROW.js](file://tests/frontend/TRACEROW.js)
- [HEARTBEAT.js](file://tests/frontend/HEARTBEAT.js)
- [GUIDE.js](file://tests/frontend/GUIDE.js)
- [FORMFIELD.js](file://tests/frontend/FORMFIELD.js)
- [HISTORY.js](file://tests/frontend/HISTORY.js)
- [INPUTHINT.js](file://tests/frontend/INPUTHINT.js)
- [QCARD.js](file://tests/frontend/QCARD.js)
- [RAIL.js](file://tests/frontend/RAIL.js)
- [SENDMSG.js](file://tests/frontend/SENDMSG.js)
- [STREAM.js](file://tests/frontend/STREAM.js)
- [TASKFLOW.js](file://tests/frontend/TASKFLOW.js)
</cite>

## 目录

1. [引言](#引言)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [组件详细分析](#组件详细分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能考量](#性能考量)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)

## 引言

`static/` 是 UMI Work 的**纯前端单页应用**，没有任何构建工具链（不引 npm、webpack、Babel），直接由浏览器加载 `index.html`。它承担三类职责：

1. **单页渲染管线**：从 `index.html` 骨架 → `app.js` 主逻辑 → `style.css` 样式 + `markdown.js` 富文本渲染。
2. **任务视图分片渲染**：根据后端事件中的 `task_plan` / `task_artifact` / `checkpoint` 切片，动态决定侧边栏“任务清单”与中间列该显示哪一部分。
3. **一致性保障**：通过一套 Python 侧的“前端清单 + 切片测试 + 快照比对”，在零 JavaScript 运行时自动化覆盖的前提下，让 6000+ 行前端代码不至于静默失效。

这一章先说明三件套如何串起来，再逐组件讲清每个 JS 模块干什么、被谁调用、产出什么 DOM，最后落到四项一致性校验机制上。

## 项目结构

`static/` 目录下只有四件东西：入口 HTML、主脚本、Markdown 渲染器、全局样式；图标以内联 SVG sprite 的形式放在 `index.html` 头部。

```mermaid
graph TB
    subgraph "浏览器加载顺序"
        HTML["index.html<br/>页面骨架 + svg sprite"]
        CSS["style.css<br/>主题、布局、轨迹行样式"]
        MD["markdown.js<br/>window.renderMarkdown"]
        APP["app.js<br/>6000+ 行主逻辑"]
    end

    subgraph "devtools（Python 侧）"
        INV["frontend_inventory.py<br/>生成 static-inventory.json"]
        SLICE["frontend_slice.py<br/>抽切片 + 假 DOM + node 断言"]
    end

    subgraph "tests（闸）"
        TBOOT["test_frontend_boots.py<br/>顶层运行性"]
        TINV["test_frontend_inventory.py<br/>清单是否过期"]
        TSLICE["test_frontend_trace_slices.py<br/>切片断言"]
        TICONS["test_trace_icons.py<br/>marker → sprite 一致性"]
        TCSS["test_css_trace_layout.py<br/>CSS 布局检查"]
    end

    HTML --> MD
    HTML --> CSS
    HTML --> APP
    APP --> MD
    INV -->|读写| "docs/static-inventory.json"
    SLICE -->|"抽取并执行"| APP
    TBOOT -->|"启动桩"| APP
    TINV --> INV
    TSLICE --> SLICE
    TSLICE -->|"按标记抽取"| APP
    TICONS -->|"核对 symbol + TRACE_ICON_IDS"| APP
    TCSS -->|"扫描 CSS 选择器"| CSS
```

**图表来源**
- [index.html:1-82](file://static/index.html#L1-L82)
- [app.js:1-30](file://static/app.js#L1-L30)
- [frontend_inventory.py:1-60](file://devtools/frontend_inventory.py#L1-L60)
- [frontend_slice.py:1-30](file://devtools/frontend_slice.py#L1-L30)

**本节来源**
- [index.html:1-82](file://static/index.html#L1-L82)
- [app.js:1-30](file://static/app.js#L1-L30)

## 核心组件

`app.js` 并非一个框架，而是一份**经典式脚本**（无模块化声明、变量挂全局、函数提升驱动绑定）。它的组织方式是“按视觉块分组 + 注释分段”：

- **状态区**（顶部约 100 行）：`sessionId`、`taskMode` / `taskRunning` / `taskWaiting` 模式标志、`taskPlan` 步骤条、`railItems` 右栏清单、`consoleState` 命令行、`processState` 过程区容器、`toolRows` / `toolSeq` 工具调用行。
- **DOM & 格式化工具**：`el()`、`escapeHtml()`、`fmtNum()`、`formatTime()`、`chatPinnedToBottom()`、`queueScroll()`、`toast()`、`autoGrowInput()`。
- **Token 统计**：`tokenTotals`、`liveTurn`、`setSessionTokens()`、`updateLiveTurn()`、`usageMetaText()`、`setSpeedDisplay()`。
- **思考过程**（thinking row）：`newThinkingRow()`、`appendToThink()`、`finishThinking()`、`ensureProcessContainer()`。
- **流式气泡**：`queueBubbleRender()`、`bubbleText` 累积、`currentBubble` / `currentIndicator`。
- **工具行**：按 `id` 自增索引，同一名的并行调用不串。
- **任务视图**：根据 `task_plan` / `task_artifact` / `checkpoint` 三切片分别渲染。
- **附件上传**：`pendingAttachments` 队列。
- **各子组件**：FORMFIELD / GUIDE / HEARTBEAT / HISTORY / INPUTHINT / QCARD / RAIL / SENDMSG / STREAM / TASKFLOW / TRACEROW 的逻辑分散在对应段（用 `[名称]-BEGIN` / `[名称]-END` 标记切出）。

**本节来源**
- [app.js:1-190](file://static/app.js#L1-L190)

## 架构总览

下面这张图把“页面装载 → 任务视图分片 → 一致性闸”的主干串起来。HTML 负责静态骨架（访问校验遮罩、侧栏、对话区、命令面板、设置弹窗、任务清单轨道），JS 负责填充与行为；`markdown.js` 提供富文本能力；`style.css` 提供暗色/亮色两套外观与轨迹行排版。

```mermaid
sequenceDiagram
    participant Browser as "浏览器"
    participant HTML as "index.html"
    participant MD as "markdown.js"
    participant APP as "app.js"
    participant Server as "server.py"

    Browser->>HTML: 请求 /
    HTML-->>Browser: 返回 HTML + link style.css
    Browser->>MD: 加载 markdown.js
    MD-->>Browser: 把 window.renderMarkdown 挂到全局
    Browser->>APP: 加载 app.js
    APP->>Server: 建 WebSocket / 拉 session list
    Server-->>APP: event (type + payload)
    APP->>APP: 按 type 分发到不同分支
    alt 普通聊天
        APP->>APP: appendToThink() / renderBubbleMarkdown()
        APP->>Browser: 追加消息气泡 + 思考行
    else 任务 plan / artifact / checkpoint
        APP->>APP: 渲染 taskRail / railItems
        APP->>Browser: 更新右侧清单与中间流程
    else 心跳 stream
        APP->>APP: heartbeat update live thinking row
    end
```

**图表来源**
- [index.html:83-200](file://static/index.html#L83-L200)
- [app.js:1-537](file://static/app.js#L1-L537)

### 单页渲染管线：`index.html → app.js → style.css + markdown.js`

管线有三条“落点”，缺一不可：

1. **`index.html` 是唯一的 UI 骨架**：包含 `svg sprite`（所有 `i-*` 矢量图标）、访问校验遮罩 `accessOverlay`、侧栏 `sidebar`（会话列表、ZWCAD、设置）、`main` 区域（统计栏 `statsBar`、对话滚动区 `chatScroll/chatInner`、命令行 `taskConsole`、附件预览 `attachPreview`、输入栏 `inputBar`）、以及任务清单轨道 `aside.task-rail`。
2. **`markdown.js` 提供富文本能力**：把 Markdown 渲染成安全的 HTML；`app.js` 在加载时先判断 `typeof window.renderMarkdown === "function"`，若缺失就回退成“转义 + 换行转 `<br>`”的安全兜底，避免整站正文崩溃。
3. **`style.css` 提供双主题与轨迹排版**：`color-scheme: light dark` 配合系统切换，轨迹行（think-row、tr-row、process-badge、badge-live）的折叠、扫光、省略、颜色三档都只靠 class 切换。

**本节来源**
- [index.html:1-82](file://static/index.html#L1-L82)
- [index.html:83-200](file://static/index.html#L83-L200)

### 任务视图的分片渲染：`task_plan` / `task_artifact` / `checkpoint`

任务会话与普通对话的关键差异在于：**中间列不只说话，还要同时展示“预设步骤条 + 步骤产物 + 待你回答的检查点”**。前端按三个信号分片：

```mermaid
flowchart TD
    EVT["收到后端 event"] --> CHECK{"event.type"}
    CHECK -->|task_plan| PLAN["渲染步骤条<br/>taskPlan.steps/meta/index"]
    CHECK -->|task_artifact| ART["写入 railItems 清单条目"]
    CHECK -->|checkpoint| CP["renderTaskQuestionCard()<br/>输入框上方小卡"]
    PLAN --> STATE["刷新 railState / railTitle"]
    ART --> RAIL["railItems 排序后渲染右侧清单"]
    CP --> QCARD["QCARD 卡片渲染，用户作答后回填 lastTaskSignal"]
    STATE --> BARSYNC["同步按钮态 + 侧栏开关"]
    RAIL --> BARSYNC
    QCARD --> BARSYNC
```

**图表来源**
- [index.html:200-400](file://static/index.html#L200-L400)
- [app.js:1-190](file://static/app.js#L1-L190)

三个切片各自管一块：

| 切片 | 触发源 | 渲染位置 | 关键副作用 |
| --- | --- | --- | --- |
| `task_plan` | 任务开始 / 每步推进 | 中间列顶部的步骤条 + 右栏标题 | 更新 `taskPlan.index`、`taskPlan.outcome`、`railState` |
| `task_artifact` | 某一步产生产物或参数表单 | 右侧清单 `railLog` 中的条目 | 按 `step` 归属归位，供“重新分节 / 折叠”重放 |
| `checkpoint` | 需要人类确认 / 填空 | 输入栏上方的 `taskQuestionHost`（不是全屏弹窗） | 回填 `lastTaskSignal`，防止原话被误重复发送 |

**本节来源**
- [index.html:200-400](file://static/index.html#L200-L400)
- [app.js:1-190](file://static/app.js#L1-L190)

## 组件详细分析

下面按职责拆分，每个组件给出**职责 → 数据来源 → 产出 DOM / 副作用**。

### 总览类组件

#### FORMFIELD（表单字段）

为任务向导与设置页提供可复用的输入控件：文本、下拉、开关、密码掩码等。它不负责提交，只做“字段 ↔ 数据对象”的双向绑定，并把默认值汇总给上层做校验。

| 关注点 | 说明 |
| --- | --- |
| 入口 | 向导（GUIDE）与设置表单（LLM API / 多 LLM / 记忆 / 技能 / 名词）共同构造 |
| 默认值策略 | 未写 `default` 的选择器组走 `type1`；脏条目跳过 |
| 输出 | 生成对应 class 的 `<div class="llm-field">` 节点，带 `aria-label` / `aria-describedby` |

相关契约见测试用例 `tests/frontend/FORMFIELD.js`。

**本节来源**
- [index.html:200-400](file://static/index.html#L200-L400)
- [app.js:200-537](file://static/app.js#L200-L537)

#### GUIDE（多页向导）

按任务作者写在 flow 里的配置，生成一张一张的引导图片页（比如选左舷/右舷、选类型），并把选中结果收集回向导的数据表。

| 规则 | 说明 |
| --- | --- |
| 图片 URL | `"/guide_img/<session>/<name>"`，名字与服务端 id 都要转义，`../` 必须转义否则能跨目录 |
| 选择器分组 | `group_toggle` 同组的多个 `image_fields_map` 项按出现顺序记索引 |
| 显隐逻辑 | 没 `type_group` 的行一直显示；有分组的行只在 `type_groups[group] == type_value` 时显示，空表时按默认 `type1` 算 |

这些“规则解释错了界面不报错”的地方正是 `GUIDE.js` 测试所咬住的契约。

**本节来源**
- [index.html:200-400](file://static/index.html#L200-L400)
- [GUIDE.js:1-56](file://tests/frontend/GUIDE.js#L1-L56)

#### HEARTBEAT（心跳行补秒）

后端每隔约 15 秒播一条心跳，但具体几秒由**前端本地每秒补齐**——后端不可能真按 1s 打点，否则过程流与会话日志会被刷满。心跳不打新行，而是合并进“思考”行的标题，且字数只报已经收到的数。

| 概念 | 实现要点 |
| --- | --- |
| 锚点 | `hbAnchorOf(text, recvMs, live)`：对匹配的心跳文本取后端报的那个数（如 15s）与接收时刻 |
| 补秒 | `hbSecs(anchor, now)`：`max(15, anchor.secs + floor((now - anchor.at)/1000))`，时钟回拨也不许比后端更小 |
| 标签 | `hbThinkLabel(secs, words)`：拼成 `“思考 · 生成中 Ns｜W 字”` |
| 重写 | `hbRewrite(line, secs)`：**只改秒数字**，名字、分隔符、字数原样保留 |

**本节来源**
- [HEARTBEAT.js:1-42](file://tests/frontend/HEARTBEAT.js#L1-L42)

#### HISTORY（会话历史）

维护左侧侧栏的会话列表，支持新建会话、切换会话、删除会话。会话切换会触发整页重绘：清空当前视图、重建欢迎页、重置 token 统计与过程容器。

**本节来源**
- [index.html:83-200](file://static/index.html#L83-L200)

#### INPUTHINT（输入提示）

输入框底部的“示例指令芯片”与占位文案联动。当用户在输入框里写了内容时，发送按钮从“空闲（浅灰）”变成“可用（高亮）”，让用户一眼看出按下是否会真的发出去；清空后又退回空闲态。长文本自动撑高（上限 200px），不会挤掉上面的对话。

**本节来源**
- [index.html:200-400](file://static/index.html#L200-L400)

#### QCARD（问答检查点卡）

把需要人回答的检查点渲染成**紧贴输入框上方的一张小卡**，而不是盖住整屏的弹窗。卡片里列出可选答案、可填空的字段，用户点答后，前端的 `lastTaskSignal` 会被回填，从而在同一次会话里原话重发能被拦下，避免白跑一次模型。

| 关注点 | 说明 |
| --- | --- |
| 位置 | `#taskQuestionHost`，`hidden` 时隐藏 |
| 交互 | 选项点击 → 回填信号 → 调用发送 |
| 防抖 | `lastCheckpointBox` 与 `lastCpId` 确保同一张卡不会被画两遍 |

**本节来源**
- [index.html:200-400](file://static/index.html#L200-L400)

#### RAIL（任务清单轨道）

右侧 `aside.task-rail`，仅任务会话显示。内容由 `railItems` 数组驱动，每一项形如 `{kind:"artifact"\|"input", step: 预设流程第几步, ...}`，**严格按到达顺序存**，步骤归属一律来自后端事件（`task_artifact` / `checkpoint` 带的 `step`），前端不自己猜。

| 状态 | 含义 |
| --- | --- |
| `railItems` | 清单条目（按到达顺序） |
| `railToggled` | 哪些条目处于展开态 |
| `railLog` | DOM 引用，由 `railItems` 重放 |
| `railTitle` / `railState` | 进度条标题与状态 |

**本节来源**
- [index.html:200-400](file://static/index.html#L200-L400)

#### SENDMSG（发送消息）

收口“发送 / 停止 / 附件粘贴 / 回车发送 / Shift+Enter 换行”。它区分三种模式：普通对话（走 `/api/chat`）、任务模式（走任务事件通道）、以及任务等待中被中断（stop 按钮可见时）。它同时驱动 `sendBtn`、`stopBtn`、`msgInput` 三个元素的状态联动。

**本节来源**
- [index.html:200-400](file://static/index.html#L200-L400)

#### STREAM（流式正文）

负责把服务端逐 chunk 的文本拼成 Markdown 源码 `bubbleText`，再通过 `queueBubbleRender()` 在 rAF 里统一重渲染，避免一帧内多次触发 layout thrashing。流结束后把 `bubbleText` 固化进气泡 DOM，并附上用法摘要（duration、prompt/completion、缓存命中百分比）。

**本节来源**
- [app.js:1-190](file://static/app.js#L1-L190)

#### TASKFLOW（任务流程）

任务模式的完整生命周期：新建任务、拉取状态机快照、轮询推进、在 `checkpoint` 处暂停、中止、归档。它不直接改任务、不发任务事件，只读服务端状态机快照——这让它能在“任务在跑 / 挂在检查点上 / 已经结束”三种状态下都被打开问一句“现在到哪一步了”。

**本节来源**
- [index.html:200-400](file://static/index.html#L200-L400)

#### TRACEROW（轨迹行归类与图标）

这是整个前端最“易踩坑”的一段：**行为准则 + 图标映射 + 分类决策**三者必须和 Python 侧的 `framework/context.py` 的 `TRACE_KINDS` 一字不差。测试用例把三条契约钉死：

1. **7 类 kind 契约**：`step, round, tool, problem, human, output, note`，顺序必须一致。
2. **行为契约**：`round` 成行；心跳只原地更新、不许堆一行；警告描边、硬失败换色（颜色只有 `is-warn` / `is-bad` 三档）；`note` 碎碎念收折叠组，结果行必须露出来；不认识的一律降级为 `note`。
3. **形状契约**：行首 marker 换成 sprite 图标并从显示文本里剥掉；文本走 `textContent` 杜绝注入；原地心跳换图标时不能新增节点。

**本节来源**
- [TRACEROW.js:1-85](file://tests/frontend/TRACEROW.js#L1-L85)

### 各组件依赖关系

```mermaid
classDiagram
    class App {
        +sessionId
        +taskMode
        +taskPlan
        +railItems
        +consoleState
        +processState
        +queueScroll()
        +scrollBottom(force)
        +setupChatHandler()
    }
    class TaskFlow {
        +start()
        +poll()
        +handleCheckpoint()
        +abort()
    }
    class Rail {
        +railItems
        +railToggled
        +renderItem(item)
    }
    class Card {
        +questionData
        +answer(kind, value)
    }
    class TraceRow {
        +TRACE_KINDS
        +_traceDecide(kind, text)
        +_traceRow(kind, cls, text, data)
        +applyTraceIcon(row, text)
    }
    class Stream {
        +bubbleText
        +currentBubble
        +queueBubbleRender()
    }
    class Heartbeat {
        +hbAnchorOf(text, ms, live)
        +hbSecs(anchor, now)
        +hbThinkLabel(secs, words)
        +hbRewrite(line, secs)
    }
    class Guide {
        +guideImageSrc(session, name)
        +guideToggleDefaults(fields)
        +groupGuideMappings(map)
        +guideRowVisible(mapping, toggles)
    }
    class FormField {
        +bind(field, obj)
        +collect()
    }
    class SendMsg {
        +send()
        +stop()
        +onPaste()
    }
    class History {
        +listSessions()
        +switchSession(id)
        +newSession()
    }
    class InputHint {
        +autoGrowInput()
        +updateSendBtn()
    }

    App --> TaskFlow : "创建与轮询"
    App --> Rail : "驱动清单"
    App --> Card : "渲染检查点卡"
    App --> Stream : "流式正文"
    App --> Heartbeat : "心跳补秒"
    App --> Guide : "向导图片页"
    App --> FormField : "设置表单字段"
    App --> SendMsg : "发送/停止"
    App --> History : "会话列表"
    App --> InputHint : "输入框自适应"
    TaskFlow --> Rail : "写入 artifact"
    TaskFlow --> Card : "进入 checkpoint"
    Stream --> TraceRow : "process 行共用"
```

**图表来源**
- [app.js:1-537](file://static/app.js#L1-L537)
- [index.html:83-400](file://static/index.html#L83-L400)

## 依赖关系分析

前端层自身几乎无外部依赖，唯一的外接点是 **WebSocket 事件协议**，由 `server.py`、`action_agent.py`、`agent_api.py` 定义，再由本仓库的 Python 测试与 `frontend_inventory.py` 交叉校验。

```mermaid
graph LR
    SERVER["server.py<br/>WebSocket 路由"] -->|emit(task_plan / task_artifact / checkpoint / stream / stream_token / usage)<br/>app.js| APP["app.js"]
    ACTION["action_agent.py<br/>任务动作"] --> SERVER
    API["agent_api.py<br/>API 封装"] --> SERVER
    APP -->|"case t === / eval(t.type ===")"| APP
    INV["frontend_inventory.py<br/>扫描后端 PY"] -->|对比事件名| APP
    TEST_INV["tests/test_frontend_inventory.py"] -->|"校验清单"| APP
```

**图表来源**
- [frontend_inventory.py:1-60](file://devtools/frontend_inventory.py#L1-L60)
- [frontend_inventory.py:60-120](file://devtools/frontend_inventory.py#L60-L120)
- [app.js:1-190](file://static/app.js#L1-L190)

**本节来源**
- [frontend_inventory.py:1-120](file://devtools/frontend_inventory.py#L1-L120)
- [app.js:1-190](file://static/app.js#L1-L190)

## 性能考量

`app.js` 里至少有四处针对长回复 / 高频事件的显式优化：

| 优化点 | 做法 | 效果 |
| --- | --- | --- |
| 滚动合并 | `_scrollQueued` + `requestAnimationFrame()` 包裹 `scrollBottom()` | 一帧只定位一次，消除 O(n²) 同步布局 |
| Bubble 渲染合并 | `_bubbleRenderQueued` + rAF 包裹 `renderBubbleMarkdown()` | 流式事件一帧内多次到也只渲染一次 Markdown |
| Toast 去堆积 | `while (wrap.children.length > 5) firstElementChild.remove()` | 旧通知不无限增长 |
| 附件输入自适应 | 最大高度 200px，不撑破对话区 | 长文本不下推对话 |
| 令牌统计 | `tokenTotals` + `liveTurn` 分离权威值与本轮实时值 | 权威值未到前不出现“数字回 0”的跳动 |

**本节来源**
- [app.js:1-190](file://static/app.js#L1-L190)
- [app.js:200-537](file://static/app.js#L200-L537)

## 故障排查指南

### “点了全部控件都不响应”

原因通常是 `app.js` **顶层**抛异常。由于 `node --check` 只看语法，这类问题静默通过。所以 `tests/test_frontend_boots.py` 用 `devtools/frontend_boot.js` 在 Node 假环境里真正执行一遍顶层，任何 ReferenceError 都会让整个测试翻红。

| 症状 | 诊断 | 解决方向 |
| --- | --- | --- |
| 按钮全死、控制台无错 | 顶层提前抛，后面的语句一条没执行 | 看 `test_app_js_top_level_runs` 的报错 |
| `node` 不存在 | 测试静默跳过 | 安装 node 后重新跑 |
| 桩本身坏了 | 跑 `test_boot_harness_actually_catches_a_broken_top_level` 自愈检查 | 修复桩路径 / vm 调用 |

**本节来源**
- [test_frontend_boots.py:1-74](file://tests/test_frontend_boots.py#L1-L74)

### 清单读数是错的（删不掉死代码 / 误判死代码）

`tests/test_frontend_inventory.py` 用三重保险：

1. `test_committed_inventory_is_not_stale`：生成的 JSON 必须等于本次采集结果，否则说明“前端改了没重跑清单”。
2. `test_dead_functions_are_really_unreferenced`：**独立复核**每个死函数——原始文本除声明行外不得再出现，注释里提到不算调用。
3. 两条命门夹具：`test_template_interpolation_counts_as_a_call`（模板 `${f()}` 必须算调用）、`test_comments_do_not_count_as_references`（注释不算引用）。

| 债务项 | 集合常量 | 含义 |
| --- | --- | --- |
| 死函数 | `KNOWN_DEAD` | 从任何入口到不了，要删则划掉一行 |
| 前端等但后端不发的事件 | `KNOWN_FRONTEND_ONLY_EVENTS` | 必须为空集 |
| 后端发但前端不管的事件 | `KNOWN_BACKEND_ONLY_EVENTS` | 已知缺省，非缺陷 |
| 缺失的 DOM id | `KNOWN_MISSING_DOM_IDS` | 必须为空集 |
| 超长函数阈值 | `LONG_FUNCTION_BASELINE = 0` | 只降不升 |

**本节来源**
- [test_frontend_inventory.py:1-200](file://tests/test_frontend_inventory.py#L1-L200)

### 切片标记悬而未决

`tests/test_frontend_trace_slices.py` 保证每一段 `[名称]-BEGIN/END` 要么有 `tests/frontend/<名称>.js` 断言，要么列入 `KNOWN_MISSING_SLICES`；新增标记却不写断言这条会立刻翻红。同时它还会**量具自检**：`test_harness_catches_a_broken_policy` 临时把 `note` 策略改成永不命中，断言 `TRACEROW` 必须翻红——如果没翻红，说明测具本身是摆设。

| 测试 | 保的是什么 |
| --- | --- |
| `test_every_slice_marker_has_a_case_or_is_named` | 标记 ⇄ 断言一一匹配 |
| `test_every_case_passes_in_node` | 所有 `.js` 断言在 node 假 DOM 下过 |
| `test_harness_catches_a_broken_policy` | 测具自己真有牙 |
| `test_slice_markers_are_paired_and_not_nested` | 标记配对且不嵌套（嵌套会被整块吞掉） |

**本节来源**
- [test_frontend_trace_slices.py:1-111](file://tests/test_frontend_trace_slices.py#L1-L111)

### trace 图标丢失

`index.html` 里的 `<symbol id="i-...">` 与 `app.js` 里的 `TRACE_ICON_IDS` 必须成对维护。**加一个 marker 要改两处**，漏掉任一处或被 tests `test_trace_icons.py` 发现（sprite 里留了没人用的 symbol 也会上报）。

**本节来源**
- [index.html:1-82](file://static/index.html#L1-L82)
- [test_trace_icons.py](file://tests/test_trace_icons.py)

### CSS 轨迹布局走样

`tests/test_css_trace_layout.py` 扫描 `style.css` 里的轨迹相关选择器，核对 think-row / tr-row / process-badge / badge-live 等类的样式组合是否符合约定（例如颜色三档、展开折叠、扫光、省略号）。任何只靠视觉核对的改动都可能在这里暴露。

**本节来源**
- [test_css_trace_layout.py](file://tests/test_css_trace_layout.py)

## 结论

`static/` 是一个极小但很“硬”的前端：没有包管理器、没有构建链路、也没有单元测试，因此这套一致性体系承担了本该由框架承担的防线——

- `frontend_inventory.py` 把“死函数 / 超长函数 / 事件不对齐 / DOM id 缺失”四个维度变成可核对的清单，并由 `tests/test_frontend_inventory.py` 锁定。
- `frontend_slice.py` 把 `app.js` 里标了 `[NAME-BEGIN/END]` 的片段抽出，配上轻量假 DOM 交给 node 执行，使“可切片验证”从注释变成真测试。
- `tests/test_frontend_boots.py` 保证顶层真的能跑完，避免“语法绿但控件全死”。
- `test_trace_icons.py` 与 `test_css_trace_layout.py` 守住图标 sprite 与轨迹样式这两条最容易随改而走样的线。

理解这四件事，就理解了这份 6000+ 行前端代码为什么能长期保持“看起来不动、实际不断拆”的状态。

[No sources needed since this section summarizes without analyzing specific files]