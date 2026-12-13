# INPUTHINT —— 输入框底部提示文案

<cite>
**本文引用的文件**   
- [static/app.js](file://static/app.js)
- [tests/frontend/INPUTHINT.js](file://tests/frontend/INPUTHINT.js)
- [docs/14-next-work.md](file://docs/14-next-work.md)
</cite>

## 目录
1. [引言](#引言)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构概览](#架构概览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能考虑](#性能考虑)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)

## 引言

`INPUTHINT` 是界面「输入框底部提示文案」这一小块体验的代号，它解决一个很具体的问题：**检查点（checkpoint）到达后，用户应该看到什么样的输入入口？**

同一个检查点有两种完全不同的来源：

- **路径一：事件到达时**——前端收到 `checkpoint` 事件，边渲染卡片、边给输入框解锁并写下一句提示语。
- **路径二：断线重连后对账**——连接恢复，前端去服务端拉一次任务状态，从 `st.checkpoint` 把那张欠着的应答卡补画回来。

这两条路径拿到的可能是同一张卡，也可能因为中间丢过事件而拿到的是服务器上的权威版本。**规则只有一条：两条路径判出的类别必须完全一致。** 话术可以各说各的（比如一条写"要细填点右栏「填写参数」…"，另一条写"表单打不开就直接回复「用默认值」继续…""），但类别不能漂移——否则会出现"对账时显示自由文本框，实际却是表单"这种错配。

`checkpointInputKind(checkpoint)` 就是这条统一判断原则的唯一落地处。它是一个纯函数，只返回三类之一：`free`、`form`、`plain`。

## 项目结构

这段逻辑不在独立模块里，而是嵌在一份经典脚本风格的单页前端代码中，测试则放在按名称切片的前端测试目录下。

```mermaid
graph TB
    subgraph "前端源码"
        APP["static/app.js<br/>checkpointInputKind + 两条调用方"]
    end
    subgraph "前端测试（Node 内执行）"
        TEST["tests/frontend/INPUTHINT.js<br/>覆盖全部分支与边界"]
    end
    subgraph "工程约定文档"
        DOC["docs/14-next-work.md<br/>前端切片断言机制说明"]
    end
    APP --> TEST
    TEST --> DOC
```

**图表来源**
- [static/app.js:1361-1374](file://static/app.js#L1361-L1374)
- [tests/frontend/INPUTHINT.js:1-25](file://tests/frontend/INPUTHINT.js#L1-L25)
- [docs/14-next-work.md:100-108](file://docs/14-next-work.md#L100-L108)

**本节来源**
- [static/app.js:1361-1374](file://static/app.js#L1361-L1374)
- [tests/frontend/INPUTHINT.js:1-25](file://tests/frontend/INPUTHINT.js#L1-L25)
- [docs/14-next-work.md:100-108](file://docs/14-next-work.md#L100-L108)

## 核心组件

### 类别判定函数 checkpointInputKind

`checkpointInputKind(cp)` 接收一张检查点对象，返回字符串类别。它内部只做四件事：

1. 读 `mode`，缺省为 `"text"`；
2. 读 `options`，缺省为空数组；
3. 读 `fields`，缺省为空数组；
4. 按规则返回三个类别之一。

注意它**不关心右侧是否真的能打开表单弹窗**——它只负责回答"这到底算什么类型的输入"，具体怎么渲染由调用方决定。表单是否能打开，是别处的职责。

#### 返回值速查表

| checkpoint 模式 | 附加字段条件 | 返回类别 | 设计理由 |
|---|---|---|---|
| `mode="choice"` | `options.length > 0` | `free` | 选项题也能直接写一句要求或问题，不能只许点一项 |
| `mode="choice"` | `options` 为空或不存在 | `plain` | 挂着 choice 却一个选项都没有，不能谎称有选项可点 |
| `mode="form"` | `fields.length > 0` | `form` | 有字段就要走"填写参数"入口 |
| `mode="form"` | `fields` 为空或缺失 | `plain` | form 但没字段 = 没什么可填 |
| `mode="guide"` | `guide.fields` 非空且是数组 | `form` | 模块表单（带说明与配图）走表单入口 |
| `mode="multi_guide"` | `multi_guide.pages` 非空且是数组 | `form` | 多页指引也走表单入口 |
| `mode="text"` | — | `plain` | 纯文本问答就是 plain |
| 未写 `mode` | — | `plain` | 默认 text，落到 plain |
| `null` / `undefined` / 无 `mode` | — | `plain` | 服务侧没有给检查点也不许炸 |
| `mode="choice"`，`options === null` | — | `plain` | 读成空数组，落到 plain 分支 |
| `mode` 说要表单但什么都没带 | — | `plain` | 不给一个点开是空的入口 |

三条关键判断分别是：`mode === "choice" && options.length` 返回 `free`；`mode === "form" && fields.length`、`cp.guide` 存在、`cp.multi_guide` 存在 三者任一返回 `form`；其余一律 `plain`。

**本节来源**
- [static/app.js:1361-1374](file://static/app.js#L1361-L1374)
- [tests/frontend/INPUTHINT.js:1-25](file://tests/frontend/INPUTHINT.js#L1-L25)

### 两类调用方

函数被两处使用，它们共用同一个判断基准：

- **路径一：事件到达时**——`onCheckpointEvent` 解析出 `mode`、`options`、`fields`、`guide`、`multi_guide` 后构造入参，取得 `kind`，再按 `free` / `form` / 其他 分别解锁提示语。
- **路径二：对账时**——`applyReconcileWaiting` 从 `st.checkpoint` 取出同样的字段，同样传入 `checkpointInputKind`，同样按三类分桶给出不同的解锁提示语。

两套分支各自保留自己的话术，但**类别决策只在函数内部做一处**。这就是"同一件事在两条路径上判出类别一致"的工程实现方式：不是复制一遍 if 链，而是抽成一个纯函数让两边调用。

**本节来源**
- [static/app.js:1540-1590](file://static/app.js#L1540-L1590)
- [static/app.js:1470-1540](file://static/app.js#L1470-L1540)

## 架构概览

下图展示检查点如何从后端走到 UI 的底部提示区，以及两条路径在何处汇合到同一个类别判定函数。

```mermaid
flowchart TD
    CP["后端检查点 checkpoint"] --> EVT["路径一：<br/>onCheckpointEvent 处理事件"]
    CP --> RQ["路径二：<br/>reconcileTaskState 拉取 st.checkpoint"]
    EVT --> PARSE1["解析 mode / options / fields / guide / multi_guide"]
    RQ --> PARSE2["从 st.checkpoint 抽取同名字段"]
    PARSE1 --> K1["checkpointInputKind<br/>返回 free / form / plain"]
    PARSE2 --> K2["checkpointInputKind<br/>返回 free / form / plain"]
    K1 --> HINT1{"类别分支"}
    K2 --> HINT2{"类别分支"}
    HINT1 --> F1["free：自由文本提示"]
    HINT1 --> G1["form：参数表单提示"]
    HINT1 --> P1["plain：普通回复提示"]
    HINT2 --> F2["free：自由文本提示"]
    HINT2 --> G2["form：参数表单提示"]
    HINT2 --> P2["plain：普通回复提示"]
    F1 -.-> U["右侧输入区渲染"]
    G1 -.-> U
    P1 -.-> U
    F2 -.-> U
    G2 -.-> U
    P2 -.-> U
```

**图表来源**
- [static/app.js:1361-1374](file://static/app.js#L1361-L1374)
- [static/app.js:1470-1590](file://static/app.js#L1470-L1590)
- [static/app.js:2500-2560](file://static/app.js#L2500-L2560)

## 详细组件分析

### 设计要点：两条路径的一致性保证

这个函数的注释把设计意图写得很直白：**同一条判断以前在"事件到达"与"断线重连后对账"两处各写一遍，措辞还慢慢长得不一样了**。因此现在把判断收进一个只返回"类别"的函数，两处各自保留自己的话术——类别必须一致，话术要不要统一交给别处管。

这个约定的好处是：以后只要有一个场景需要"两种路径结果不一样"，改动会立刻集中在一个函数里，而不是散落在两处手写 if 链。测试 `tests/frontend/INPUTHINT.js` 也在头文件注释里强调这一点："断的是'同一件事在两条路径上判得一样'：事件到达时与断线重连后对账时，输入框该给哪类提示，必须由同一个判断给出（话术可以不同，类别不许不同）"。

**本节来源**
- [static/app.js:1361-1374](file://static/app.js#L1361-L1374)
- [tests/frontend/INPUTHINT.js:1-6](file://tests/frontend/INPUTHINT.js#L1-L6)

### 各类模式的返回行为

#### 选择型 `choice`

当 `mode` 是 `"choice"` 且 `options` 至少有一个元素时，返回 `free`。理由是"选项题也能直接写一句（不能只许点一项）"——用户既能从卡片里点选项，也能直接在输入框底部写一段补充要求。所以这里给的是自由文本入口，不做锁定。

反过来，`choice` 但 `options` 为空数组时，返回 `plain`。测试注释写得很清楚："挂着 choice 却一个选项都没有：别谎称有选项可点"。

`options` 为 `null` 时，由于读取语句把它兜成空数组，最终落到 `plain`，不会抛出异常。

#### 表单型 `form`

`mode="form"` 且 `fields` 非空时返回 `form`。此时右侧不是自由文本入口，而是"填写参数"入口——主列会放一个临时按钮触发 `openCheckpointForm`，右栏登记一条待填清单。

`form` 但 `fields` 为空时返回 `plain`，对应测试断言"form 但没字段＝没什么可填"。这是一个很重要的防御点：如果任务方声明了 `form` 却忘了传字段，不能弹出一个空表单让用户体验一次"点击 → 没有字段 → 关不掉"。

#### 指引型 `guide` 与 `multi_guide`

`mode="guide"` 且 `ev.guide` 存在、`ev.guide.fields` 是数组且长度大于 0 时，归类为 `form`。这类表单"带说明文字、配图与文件选择器"，适合一次性填很多参数的场景。

`mode="multi_guide"` 且 `ev.multi_guide` 存在、`pages` 是数组时，同样归类为 `form`。多页指引"所有页面一次展示，翻页浏览，统一提交"，所以入口形态与单页指引一致。

需要注意的是：这里的形参与对账分支里的变量名并不完全对称——事件分支传的是 `multi_guide`，而调用方内部用的是 `multiGuide`，两者通过属性名对齐。

#### 文本型 `text` 与缺省 `mode`

`mode="text"` 时走最后一条 else 分支，返回 `plain`。没有写 `mode` 时，读取语句退化为 `"text"`，同样得到 `plain`。

#### 健壮性兜底

三种情况都会稳返回 `plain`，绝不抛异常：

| 传入值 | 原因 |
|---|---|
| `null` | `cp.mode` 读出来是 `undefined`，回退到 `"text"` |
| `undefined` | 同上 |
| 无 `mode` | 显式回退到 `"text"` |

这些兜底的直接价值体现在 `applyReconcileWaiting` 的取值语句里：`cp || null` 再读 `mode`，哪怕服务端这次没发检查点也不会中断对账流程，而是安静地回退到 `plain`，把判断权交给事件流那条通道。

**本节来源**
- [static/app.js:1361-1374](file://static/app.js#L1361-L1374)
- [static/app.js:1470-1540](file://static/app.js#L1470-L1540)
- [tests/frontend/INPUTHINT.js:7-25](file://tests/frontend/INPUTHINT.js#L7-L25)

### 类别如何决定右侧渲染

类别本身不负责画图，它只是下游一系列分支的第一个判断。下游的渲染逻辑有三层：

1. **`addTaskCheckpoint` 决定卡片类型**
   - 若是 `choice` 且 `options` 有内容：渲染上方的小卡片（标题 + 编号选项行 + 每行的输入框 + 跳过脚标），不弹窗。
   - 若是 `isForm` / `isGuide` / `isMultiGuide`：在主列渲染临时按钮，右栏登记参数表单入口，点击后调用 `openCheckpointForm`。
   - 其余情况：渲染普通的"需要你的响应"卡片，`choice` 分支在卡片里再挂选择按钮。

2. **`onCheckpointEvent` / `applyReconcileWaiting` 决定提示语**
   - `free`：解锁为"也可以直接在下面写一句要求或问题，按 Enter 提交…"
   - `form`：解锁为"要细填点右栏「填写参数」；表单打不开就直接回复「用默认值」继续…"
   - 其它（即 `plain`）：解锁为"在此输入你的回复，按 Enter 提交…"

3. **对账分支额外决定是否重画选择题卡**
   - 仅当 `mode === "choice"` 且 `options` 有内容时才重新渲染选择卡，避免把已答掉的选项遗留到下一次请求。

```mermaid
sequenceDiagram
    participant Client as "浏览器"
    participant App as "static/app.js"
    participant Kind as "checkpointInputKind"
    participant Hint as "输入区提示分支"
    participant Box as "checkPoint 卡片区"

    Note over Client,Box: "路径一：事件到达"
    Client->>App: checkpoint 事件
    App->>App: 解析 mode/options/fields/guide/multi_guide
    App->>Kind: 传入四个关键字段
    Kind-->>App: 返回 free/form/plain
    App->>Hint: 按类别设置解锁提示语
    App->>Box: addTaskCheckpoint(mode, …)
    Box-->>Client: 渲染卡片或参数按钮

    Note over Client,Box: "路径二：断线对账"
    Client->>App: reconcileTaskState()
    App->>App: fetch /api/task/{sid}/state
    App->>App: applyReconcileWaiting(st)
    App->>Kind: 用 st.checkpoint 再次判定
    Kind-->>App: 返回相同类别
    App->>Hint: 设置另一套话术
    App->>Box: addTaskCheckpoint(…)
```

**图表来源**
- [static/app.js:1361-1374](file://static/app.js#L1361-L1374)
- [static/app.js:1540-1590](file://static/app.js#L1540-L1590)
- [static/app.js:2500-2560](file://static/app.js#L2500-L2560)

### 判定流程图

下图把 `checkpointInputKind` 的全部决策树展开，含所有边界分支。

```mermaid
flowchart TD
    START(["进入 checkpointInputKind(cp)"]) --> READ["读取 mode / options / fields<br/>缺失时回退"]
    READ --> MODECHECK{"mode 是否为 choice？"}
    MODECHECK -->|"是"| OPTCHK{"options 是否有元素？"}
    OPTCHK -->|"是"| FREE["返回 free<br/>允许自由追加输入"]
    OPTCHK -->|"否"| PLAINA["返回 plain"]
    MODECHECK -->|"否"| FORMCHK{"是否满足以下任一？"}
    FORMCHK -->|"- form 且 fields 非空"| ISFORM["返回 form<br/>走参数表单入口"]
    FORMCHK -->|"- cp.guide 存在"| ISGUIDE["返回 form<br/>引导式参数表单"]
    FORMCHK -->|"- cp.multi_guide 存在"| ISMULTI["返回 form<br/>多页指引表单"]
    FORMCHK -->|"都不满足"| PLAINB["返回 plain"]
    FREE --> END(["结束"])
    PLAINA --> END
    ISFORM --> END
    ISGUIDE --> END
    ISMULTI --> END
    PLAINB --> END
```

**图表来源**
- [static/app.js:1361-1374](file://static/app.js#L1361-L1374)

**本节来源**
- [static/app.js:1361-1374](file://static/app.js#L1361-L1374)
- [static/app.js:2500-2560](file://static/app.js#L2500-L2560)

## 依赖关系分析

`checkpointInputKind` 几乎不依赖任何外部模块，但它被两个关键流程消费，同时它的契约又影响三块渲染：

```mermaid
graph LR
    FUNC["checkpointInputKind<br/>纯函数"] --> ONCP["onCheckpointEvent"]
    FUNC --> APPLY["applyReconcileWaiting"]
    ONCP --> ADDCP["addTaskCheckpoint"]
    APPLY --> ADDCP
    ADDCP --> OPEN["openCheckpointForm"]
    ONCP --> UNLOCK["unlockInput 提示语"]
    APPLY --> UNLOCK
    TEST["tests/frontend/INPUTHINT.js"] --> FUNC
```

**图表来源**
- [static/app.js:1361-1374](file://static/app.js#L1361-L1374)
- [static/app.js:1540-1590](file://static/app.js#L1540-L1590)
- [static/app.js:2500-2560](file://static/app.js#L2500-L2560)
- [tests/frontend/INPUTHINT.js:1-25](file://tests/frontend/INPUTHINT.js#L1-L25)

**本节来源**
- [static/app.js:1361-1374](file://static/app.js#L1361-L1374)
- [tests/frontend/INPUTHINT.js:1-25](file://tests/frontend/INPUTHINT.js#L1-L25)

## 性能考虑

这个函数的复杂度是 O(1)，不含循环、DOM 访问和网络请求。它唯一的"副作用"是创建了几个本地变量，代价可以忽略。

它对性能的贡献主要体现在两点：

1. **避免重复计算。** 事件到达和对账都走同一个函数，不需要维护两份 if 链，未来任何新增分支只需改一处，减少维护成本带来的退化风险。
2. **避免无效渲染。** 把 `options` 误判成非空、或者把空表单判成表单，都会导致 `addTaskCheckpoint` 渲染多余的按钮或卡片，进而触发一次 DOM 重排。正确分类从源头省掉了这些无用布局。

另外，整个脚本用了 requestAnimationFrame 合并滚动和气泡渲染，与本函数无关，但它保证了即使对账期间大量重建卡片也不会产生 layout thrashing。

## 故障排查指南

| 现象 | 可能原因 | 定位方式 |
|---|---|---|
| 断线重连后提示语与之前不一致 | 两条路径走了不同的判定逻辑 | 核对 `onCheckpointEvent` 与 `applyReconcileWaiting` 是否都调用了 `checkpointInputKind`，而不是各自写了一遍分支 |
| `mode="choice"` 但没有 `options` 时出现空选择卡 | 未做空数组保护 | 确认 `options` 读取回退到了空数组，使 `free` 分支不可达 |
| `mode="form"` 却没有字段，却弹出空表单 | `fields` 检查被绕过 | 检查判定条件里是否仍要求 `fields.length > 0` |
| 传入 `null` 或 `undefined` 报错 | `cp` 为空时访问了成员 | 确认 `cp && cp.xxx` 短路保护仍在 |
| 多选题无法自由追加输入 | 选了 `plain` 分支 | 确认 `options.length` 先于其它分支判断 |
| `options` 传 `null` 导致崩溃 | 未回退为数组 | 确认读取语句兜到了 `[]` |
| 对账后忘记清空上一问的选项 chip | 对账分支遗漏清理 | 核对 `applyReconcileWaiting` 中的 `clearChoiceChip()` |

测试文件 `tests/frontend/INPUTHINT.js` 覆盖了全部正例与反例，包括 `null`、`undefined`、缺失 `mode`、`options` 为 `null`、`guide` 与 `multi_guide` 同为 `null` 等情况。运行方式为 devtools 的切片工具通过 `--run INPUTHINT` 执行：该测试断言"同一件事在两条路径上判得一样"，一旦新加分支漏掉任意一处，就会立即失败。

**本节来源**
- [tests/frontend/INPUTHINT.js:1-25](file://tests/frontend/INPUTHINT.js#L1-L25)

## 结论

`checkpointInputKind` 是一个极小的纯函数，但它承担了整个输入提示系统的单一真相源职责：

- 它只输出 `free`、`form`、`plain` 三个词，不碰 DOM；
- 它被事件到达与断线对账两条路径共同消费，保证"同一件事类别不变"；
- 它对 `null`、`undefined`、缺失 `mode`、空 `options` 等坏数据一律静默回退到 `plain`，不把网络异常变成界面崩溃；
- 下游据此决定右侧是自由文本、下拉选择还是参数表单入口，并在每种情况下给出语义准确的提示语。

修改时请遵守三条纪律：任何关于"这是什么类型输入"的判断都要经过这个函数；新增分支要让 `tests/frontend/INPUTHINT.js` 中对应的 `eq` 通过；不要复制一份 if 链，那会让两条路径再次偏离。