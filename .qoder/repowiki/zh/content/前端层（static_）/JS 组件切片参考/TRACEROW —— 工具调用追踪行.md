# TRACEROW —— 工具调用追踪行

<cite>
**本文档引用的文件 **
- [static/app.js](file://static/app.js)
- [framework/context.py](file://framework/context.py)
- [tests/frontend/TRACEROW.js](file://tests/frontend/TRACEROW.js)
- [tests/test_trace_icons.py](file://tests/test_trace_icons.py)
- [tests/test_frontend_inventory.py](file://tests/test_frontend_inventory.py)
- [static/index.html](file://static/index.html)
</cite>

## 目录
1. [简介](#简介)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能考量](#性能考量)
8. [故障排查](#故障排查)
9. [结论](#结论)

## 简介

TRACEROW 是前端过程区（中间对话列）的"追踪行"子系统，负责把后端 `task_progress` 事件渲染成一排排的文本行：思考、轮次摘要、工具调用、问题告警、人类话术、输出与碎碎念。整个子系统的行为由一套"契约 + 纯函数策略"驱动：前端用 `TRACE_KINDS = ["step", "round", "tool", "problem", "human", "output", "note"]` 七类词做分类决策，再由 `_traceDecide()` 把每条消息决定为 `row`（新行）、`live`（原地心跳更新）、`beat`（并入思考行标题）、`result`（结果行必须外露）或 `notes`（收进折叠组），最后由 `_traceRow()` 产出带图标容器 `tr-ico` 与文本 `tr-text` 的子树，并一律走 `textContent` 杜绝注入。

工具调用场景下，`tool_call_start` 与 `tool_result` 成对到达，共用同一个 `id`，通过 `applyTraceIcon()` 在已存在的 `toolChip` 上原地换图标——从「笔」的心跳态换成「扳手」的工具态，再在结束时一并清理。

## 项目结构

TRACEROW 相关代码集中在 `static/app.js` 中，以 `[TRACEROW-BEGIN] … [TRACEROW-END]` 区块包裹；Python 侧的同类声明位于 `framework/context.py` 的 `TRACE_KINDS` 元数据，并由两处闸测试双向咬住：

- Python 侧 `tests/test_frontend_inventory.py::test_frontend_and_backend_agree_on_trace_kinds` 读前后端两处 `TRACE_KINDS`，做对称差断言。
- Python 侧同一文件 `test_trace_kinds_are_the_seven_we_agreed` 断言后端确实只发出这 7 个 kind。
- 前端侧 `tests/frontend/TRACEROW.js` 直接调用 `_traceDecide` / `_traceRow` / `_traceKind` / `traceIconFor` 等接口做行为断言。
- 图标一致性闸 `tests/test_trace_icons.py` 保证所有线上 marker 都有 sprite 中的 symbol，且所有 symbol 都被引用、风格统一（24 网格 / currentColor / 描边）。

```mermaid
graph TB
    subgraph "前端静态资源"
        APP["static/app.js<br/>_traceDecide / _traceRow / applyTraceIcon"]
        HTML["static/index.html<br/>SVG sprite <symbol> 清单"]
    end
    subgraph "框架"
        CTX["framework/context.py<br/>TRACE_KINDS 元数据"]
    end
    subgraph "测试闸"
        TRJ["tests/frontend/TRACEROW.js<br/>API 行为断言"]
        TTI["tests/test_trace_icons.py<br/>marker→icon 一致性闸"]
        TFN["tests/test_frontend_inventory.py<br/>前后端 kind 对齐闸"]
    end
    APP -->|"消费 |"| TRJ
    TTI -->|"校验 TRACE_ICON_IDS → symbol"| HTML
    TTI -->|"校验 TRACE_ICON_IDS ← marker"| APP
    TFN -->|"对称差比对 TRACE_KINDS"| CTX
    TFN -->|"读取 const TRACE_KINDS"| APP
    CTX -->|"kind 取值 |"| APP
    HTML -->|"sprite symbol 被 iconHtml 使用"| APP
```

**图源**
- [static/app.js:1848-1956](file://static/app.js#L1848-L1956)
- [framework/context.py:30-32](file://framework/context.py#L30-L32)
- [tests/test_trace_icons.py:1-40](file://tests/test_trace_icons.py#L1-L40)
- [tests/test_frontend_inventory.py:325-350](file://tests/test_frontend_inventory.py#L325-L350)

**章节来源**
- [static/app.js:1848-1956](file://static/app.js#L1848-L1956)
- [framework/context.py:30-32](file://framework/context.py#L30-L32)

## 核心组件

| 名称 | 作用 | 关键点 |
| --- | --- | --- |
| `TRACE_KINDS` | 前后端统一的 7 类契约 | 顺序 `step, round, tool, problem, human, output, note`，Python 侧另有一条闸核对 |
| `_traceKind(kind, text)` | 兜底归类：未知 kind 按 emoji 粗分 | `👤 用户` → `human`；`🛠️`/`🤖` 系列 → `tool`；其余 → `note` |
| `_traceDecide(kind, text)` | 策略核心：返回 `{action, cls}` | 值域 `beat / live / row / notes / result` |
| `TRACE_ICON_IDS` | 行首 marker → sprite symbol id 表 | 形如 `"⚠": "i-warn"` |
| `traceIconFor(text)` | marker 前缀识别 + 文本剥离 | 只认行首；变体选择符与空白一起吃掉 |
| `traceIconSvg(id)` | 拼出 `<svg><use href="#id"></use></svg>` | 固定 `stroke="currentColor"` |
| `_traceIconEl(id)` | 构建 `.tr-ico` 节点并写 `dataset.icon` | 供原地心跳比对 |
| `applyTraceIcon(row, text)` | 原地替换图标而不增加额外节点 | 同 id 不移植；无 marker 则整体删除 |
| `_traceRow(kind, cls, text, mask)` | 拼装行树：`.tr-row .tr-{kind}` + `tr-ico` + `tr-text` | 文本一律 `textContent` |
| `appendTaskProcessLine(text, kind)` | 入口：走 `_traceDecide` → 分支落地 | `notes` 进折叠组，`result` 贴底 |

**章节来源**
- [static/app.js:1848-2140](file://static/app.js#L1848-L2140)

## 架构总览

下图展示了单条 `task_progress` 事件从进入入口到落盘的完整数据流，包括 `tool_call_start` → `tool_result` 这对事件的 ID 去串逻辑。

```mermaid
flowchart TD
    Start(["appendTaskProcessLine(text, kind)"]) --> Flat["_flattenEchoes<br/>压缩 [selected:...]"]
    Flat --> Decide["_traceDecide(kind, line)<br/>返回 {action, cls}"]
    Decide --> IsBeat{"action == beat ?"}
    IsBeat -->|是| Beat["_beat()<br/>秒数并入思考行标题"]
    IsBeat -->|否| IsLive{"action == live ?"}
    IsLive -->|是| SetNotice["_setNotice()<br/>原地 toolChip 换文本+换图标"]
    IsLive -->|否| Clear["_clearToolChip()"]
    Clear --> IsNotes{"action == notes ?"}
    IsNotes -->|是| NotesBox["_notesBox()<br/>details.tr-notes 折叠组"]
    IsNotes -->|否| Result{"action == result ?"}
    Result -->|是| RowResult["_traceRow(tr-result-row + cls)"]
    Result -->|否| RowOther["_traceRow(cls)"]
    RowResult --> Bottom(["body.scrollTop=scrollHeight;<br/>scrollBottom(true)"])
    RowOther --> Bottom
    SetNotice --> End(["结束"])
    Beat --> End
    NotesBox --> End
    Bottom --> End
```

**图源**
- [static/app.js:1848-2140](file://static/app.js#L1848-L2140)

## 详细组件分析

### ① 七类契约 `TRACE_KINDS`

`static/app.js` 中的 `const TRACE_KINDS = ["step", "round", "tool", "problem", "human", "output", "note"]` 与 `framework/context.py` 的 `TRACE_KINDS = ("step", "round", "tool", "problem", "human", "output", "note")` 一字不差。Python 侧另有两条闸保障该契约稳定：

- `tests/test_frontend_inventory.py::test_trace_kinds_are_the_seven_we_agreed`：确认 `kind_coverage.contract` 仍为那 7 项，说明 `context.py` 没有被改动。
- `tests/test_frontend_inventory.py::test_frontend_and_backend_agree_on_trace_kinds`：同时读取 `context.py` 的 `TRACE_KINDS` 与 `app.js` 的 `const TRACE_KINDS`，算差集后断言为空，即"两边没有漂移"。

此外 `context.py::progress()` 里 `k = kind if kind in TRACE_KINDS else "note"` 是第二道安全网：即使任务侧传了非法 kind，也会被钳制回 `note`，保证不会制造"前端不认识的类型"这一类脏数据。

**章节来源**
- [static/app.js:1848-1850](file://static/app.js#L1848-L1850)
- [framework/context.py:26-32](file://framework/context.py#L26-L32)
- [framework/context.py:185-200](file://framework/context.py#L185-L200)
- [tests/test_frontend_inventory.py:325-350](file://tests/test_frontend_inventory.py#L325-L350)

### ② `_traceDecide(kind, message)` 分类动作

`_traceDecide` 是整段的纯函数核心，返回 `{ action: "beat"|"live"|"row"|"notes"|"result", cls: [] }`。其分支逻辑如下：

| kind | 匹配条件 | action | cls |
| --- | --- | --- | --- |
| `round` | 命中 `TRACE_MODEL_BEAT_RE` (`✍️ * 生成中`) | `beat` | `["round"]` |
| `round` | 命中 `TRACE_HEARTBEAT_RE` (`⏹` 等) | `live` | `["round"]` |
| `tool` | — | `live` | `["tool"]` |
| `problem` | 以 `❌`、`Traceback`、`异常` 开头 | `row` | `is-bad` |
| `problem` | 其他 | `row` | `is-warn` |
| `note` | 命中 `TRACE_RESULT_RE` (`结论:`/`✔`/`✅`/`❌`/`📐`/`🧾`/`🎉`) | `result` | `[]` |
| `note` | 其他 | `notes` | `[]` |
| 其它 | — | `row` | `[]` |

其中 `is-warn`（amber 描边）与 `is-bad`（red 着色）是**唯二带视觉强调**的两档；注释明确写出"颜色只有三档：出事(amber/red)、和人有关(accent)、其余 muted"。

对于"不认识的一律降级为 note"：`_traceKind()` 先判 `kind in TRACE_KINDS`，否则回退到 `^👤\s*用户[：:]` 识别 `human`，再查 `TRACE_LEGACY_KIND`（`🛠️` 或 `🤖 正在/只读回答`）→ `tool`，最终保底 `note`。这一"宁可少归类不可瞎归类"的策略让旧宿主与历史回放也能安静地作为碎碎念显示。

```mermaid
flowchart TD
    Entry(["_traceDecide(kind, text)"]) --> Trim["t = trim(text)"]
    Trim --> K["_traceKind(kind, t)"]
    K --> RoundBeat{"k==round 且命中<br/>✍️ ... 生成中 ?"}
    RoundBeat -->|是| RetBeat["return {action:'beat', cls:['round']}"]
    RoundBeat -->|否| ToolOrHeart{"k==tool<br/>或 k==round 且命中 ⏹ ?"}
    ToolOrHeart -->|是| RetLive["return {action:'live', cls:[k]}"]
    ToolOrHeart -->|否| Problem{"k==problem ?"}
    Problem -->|是| ProbBad{"以 ❌ 或 Traceback 或 异常 开头 ?"}
    ProbBad -->|是| RetWarn["return {action:'row', cls:'is-bad'}"]
    ProbBad -->|否| RetWarn["return {action:'row', cls:'is-warn'}"]
    Problem -->|否| NoteCheck{"k==note ?"}
    NoteCheck -->|是| ResCheck{"命中 结论:/✔/✅/❌/📐/🧾/🎉 ?"}
    ResCheck -->|是| RetRes["return {action:'result', cls:[]}"]
    ResCheck -->|否| RetNotes["return {action:'notes', cls:[]}"]
    NoteCheck -->|否| RetRow["return {action:'row', cls:[]}"]
```

**图源**
- [static/app.js:1855-1890](file://static/app.js#L1855-L1890)

**章节来源**
- [static/app.js:1855-1890](file://static/app.js#L1855-L1890)

### ③ 行的形状与节点约束

`_traceRow(kind, cls, text, mask)` 产出的 DOM 树严格遵循以下不变式，这些都在 `tests/frontend/TRACEROW.js` 中被逐条断言：

- 根 className 拼接为 `tr-row tr-{kind}` 再追加外部传入的修饰类（如 `is-bad`）。
- 若 marker 能对上图标，行首插入一个 `.tr-ico` 的 `span`，其 `dataset.icon` 记原始 symbol id（例 `i-x`）。
- 紧随其后的是 `.tr-text` 的 `span`，内容走 `textContent`（禁止 `innerHTML` 注入），内容为剥掉 marker 后的剩余文本，再经可选的 `mask`（服务器路径脱敏）。
- 因此完整行的子节点数为 2（图标 + 文本）；如果完全没有 marker，则只有一个文本子节点。
- 断言 `r._usedInnerHTML === undefined`，表明**整行绝不靠 innerHTML 塞文案**。

```mermaid
flowchart LR
    A["_traceRow(kind, cls, text, mask)"] --> B["row.className = 'tr-row tr-'+kind + cls"]
    B --> C{"traceIconFor(text).id 非空 ?"}
    C -->|是| D["row.appendChild(_traceIconEl(id))<br/>span.tr-ico + dataset.icon"]
    C -->|否| E["跳过"]
    D --> F["span.tr-text (textContent)"]
    E --> F
    F --> G["row.appendChild(span)"]
    G --> H(["返回 root node"])
```

**图源**
- [static/app.js:1960-1968](file://static/app.js#L1960-L1968)
- [static/app.js:1951-1959](file://static/app.js#L1951-L1959)

**章节来源**
- [static/app.js:1960-1968](file://static/app.js#L1960-L1968)
- [tests/frontend/TRACEROW.js:60-75](file://tests/frontend/TRACEROW.js#L60-L75)

### ④ `traceIconFor(message)` —— marker 变图标的前缀表

`traceIconFor(text)` 负责三件事：

1. **计算缩进偏移**：用 `raw.length - raw.replace(/^\s+/, "").length` 拿到前导空白字符数，之后用 `body = raw.slice(lead)` 切掉它们，从而让 `  ✔ 行首有缩进` 这类消息仍然能匹配到 `✔`。
2. **逐前缀匹配 `body` 是否以 `TRACE_ICON_IDS` 中的 key 开头**，并把紧随其后的变体选择符 `0xFE0F`（emoji 的 U+FE0F）和连续空白一起吞掉，得到 `rest`。
3. **未登记的上屏原样**：找不到任何前缀时返回 `{ id: "", rest: raw }`。这意味着"没登记的前缀"会原样显示 emoji，而不是静默吃掉内容——这也正是 `tests/test_trace_icons.py` 里"宁可上屏一个 emoji，也不把内容吃掉"的设计意图。

配套 `traceIconSvg(id)` 生成的 SVG 带 `stroke="currentColor"`，使图标随所在行的类别色（如 `is-bad` 的 red、`is-warn` 的 amber）自动变色，无需每类重写样式。

`TRACE_ICON_IDS` 表覆盖了警告 `⚠`/`❗` → `i-warn`，错误 `❌`/`✖` → `i-x`，完成 `✔`/`☑`/`✅` → `i-check` 等，以及 `✍` → `i-pen`、`🛠` → `i-wrench`、`🎉` → `i-sparkle` 等与过程流相关的 marker。

**章节来源**
- [static/app.js:1892-1936](file://static/app.js#L1892-L1936)
- [tests/frontend/TRACEROW.js:77-92](file://tests/frontend/TRACEROW.js#L77-L92)
- [tests/test_trace_icons.py:17-39](file://tests/test_trace_icons.py#L17-L39)

### ⑤ 原地心跳换图标的不变式：`applyTraceIcon(chip, msg)`

这是工具调用"成行但不清行"的关键。它的实现要点是：

- 取 `id = traceIconFor(text).id`。
- 查找已有的 `.tr-ico` 节点，**仅当 `old.dataset.icon === id` 时才直接 return**——同一种心跳反复刷新不移植新节点。
- 如果已有节点但 icon 变了，则 `old.remove()` 再 `insertBefore(_traceIconEl(id), row.firstChild)` 原地替换。
- 如果 new 的 id 为空（例如 `"没有 marker 的一句话"`），就不重建，此时图中已无 `.tr-ico` 子节点——**marker 消失后图标也要一起撤掉**，满足 `chip.children.some(c => c.className === "tr-ico") === false` 的断言。

这条规则被 `_setNotice()` 用于心跳行：它先把 `.tr-text` 内容设为 `maskServerPaths(ico.rest)`，再调用 `applyTraceIcon(toolChip, text)`，保证心跳从 `✍️ 决策节点 生成中 Ns` 切换到 `🛠️ run_tool({...})` 时图标也跟着变，并且不产生第二个图标节点。

```mermaid
sequenceDiagram
    participant EV as "事件流"
    participant APP as "static/app.js"
    participant CHIP as "toolChip (.tr-row)"
    participant ROW as "_traceRow()"
    participant ICO as "applyTraceIcon()"

    EV->>APP: task_progress(tool_call_start, text="✍️ 决策节点 生成中 Ns")
    APP->>APP: _traceDecide → {action:"beat",cls:["round"]}
    APP->>APP: _beat() → _setNotice()
    APP->>ROW: _traceRow("tool", ["tr-live"], text)
    ROW-->>APP: chip (tr-ico.i-pen + tr-text)
    APP->>APP: 记录 hbAnchor (秒数锚点)
    EV->>APP: task_progress(tool_result, text="🛠️ run_tool({trials:6})")
    APP->>APP: _traceDecide → {action:"live",cls:["tool"]}
    APP->>ICO: applyTraceIcon(chip, "🛠️ run_tool(...)")
    ICO->>CHIP: 替换 .tr-ico i-pen → i-wrench
    ICO-->>APP: 不新增节点
    APP-->>EV: 就地刷新完成
    EV->>APP: 后续 tool_result 刷新
    APP->>ICO: applyTraceIcon(chip, 相同 marker)
    ICO-->>APP: dataset.icon 一致，直接 return
```

**图源**
- [static/app.js:1951-1959](file://static/app.js#L1951-L1959)
- [static/app.js:2109-2122](file://static/app.js#L2109-L2122)

**章节来源**
- [static/app.js:1951-1959](file://static/app.js#L1951-L1959)
- [static/app.js:2109-2122](file://static/app.js#L2109-L2122)
- [tests/frontend/TRACEROW.js:94-103](file://tests/frontend/TRACEROW.js#L94-L103)

### 工具调用的 ID 去串与并行渲染示意

工具调用在 `toolRows` 中按自增 `toolSeq` 编号索引，`tool_call_start` 与 `tool_result` 携带相同的 `id`，保证同一名的并行调用互相不串：

- `tool_call_start` 时：若已有同名条目则复用其 `row`/`summaryEl`/`ioCard` 等引用；否则新建 `_traceRow("tool", ["tr-live"], text, maskServerPaths)`，写入 `toolRows[id]`。
- `tool_result` 时：按 `id` 取出条目，更新 `summaryEl`（输入卡片）、`outputWrap`（输出）与 `name`；最后根据 `name` 判断收尾，必要时清空对应条目。
- 心跳位 `live` 由 `toolChip` 承载，`toolChip` 在整个过程中只有一份，`_clearToolChip()` 在完成或阶段切换时被调用。

```mermaid
flowchart TD
    A["tool_call_start{ id, name, args }"] --> B{"toolRows[id] 存在 ?"}
    B -->|是| C["复用 row / summaryEl / ioCard / inputEl"]
    B -->|否| D["toolSeq++ 分配新 id"]
    D --> E["row = _traceRow('tool',['tr-live'], text, maskServerPaths)"]
    E --> F["写入 toolRows[id] = {row, summaryEl, ioCard, name, args}"]
    C --> G["更新 summaryEl"]
    F --> G
    G --> H["toolChip = row (唯一心跳载体)"]
    H --> I["tool_result{id, name, output}"]
    I --> J{"toolRows[id] 存在 ?"}
    J -->|否| K["丢弃，无对应 start"]
    J -->|是| L["更新 summaryEl / outputWrap / name"]
    L --> M["按 name 收尾，必要时清空条目"]
    M --> N["_clearToolChip()"]
```

**图源**
- [static/app.js:2040-2065](file://static/app.js#L2040-L2065)
- [static/app.js:2125-2130](file://static/app.js#L2125-L2130)

**章节来源**
- [static/app.js:2040-2065](file://static/app.js#L2040-L2065)

### 前端 API 断言速览（`tests/frontend/TRACEROW.js`）

这份测试直接断言各内部接口的返回值形状，是理解行为的最短参考路径：

| 断言目标 | 期望行为 |
| --- | --- |
| `TRACE_KINDS.join(",")` | `"step,round,tool,problem,human,output,note"` |
| `_traceDecide("round", "...第 5 轮…")` | `action == "row"` |
| `_traceDecide("round", "...交出：…")` | `action == "row"` |
| `_traceDecide("round", "✍️ 决策节点 生成中 12s")` | `action == "beat"` |
| `_traceDecide("round", "⏹ 已请求中止任务…")` | `action == "live"` |
| `_traceDecide("tool", "🛠️ run_tool(...)")` | `action == "live"` |
| `_traceDecide("problem", "⚠️ …")` 首元素 | `is-warn` |
| `_traceDecide("problem", "❌ …")` 首元素 | `is-bad` |
| `_traceDecide("note", "结论：…")` | `result` |
| `_traceDecide("note", "📐 已出图归档…")` | `result` |
| `_traceDecide("note", "🎉 任务完成")` | `result` |
| `_traceDecide("step", …)` / `_traceDecide("human", …)` | `row` |
| 未登记 kind（如 `"verdict"`） | `_traceKind` 返回 `"note"` |
| `_traceKind(undefined, "🛠️ …")` | `"tool"` |
| `traceIconFor("  ✔ …")` | `id == "i-check"` |
| `traceIconFor("结论：通过")` | `id == ""` |
| `traceIconSvg("i-warn")` | 含 `stroke="currentColor"` |
| `_traceRow` 产物 | `className == "tr-row tr-problem is-bad"`，子节点 2 个 |

**章节来源**
- [tests/frontend/TRACEROW.js:1-85](file://tests/frontend/TRACEROW.js#L1-L85)

## 依赖关系分析

TRACEROW 的依赖面很小，但处处有闸：

```mermaid
graph LR
    APP["app.js"] -->|"导入 |"| SPRITE["index.html<br/>SVG sprite"]
    APP -->|"使用 |"_TD["_traceDecide/_traceKind"]
    APP -->|"使用 |"_TR["_traceRow/_traceIconEl"]
    APP -->|"使用 |"TIF["traceIconFor/applyTraceIcon"]
    APP -->|"被断言 |"TRJ["tests/frontend/TRACEROW.js"]
    CON["framework/context.py<br/>TRACE_KINDS"] -->|"协议源 |"_TD
    INF["test_frontend_inventory.py"] -->|"对照差集 |"CON
    INF -->|"对照差集 |"APP
    ICON["test_trace_icons.py"] -->|"校验 marker→symbol"| APP
    ICON -->|"校验 symbol 引用"| SPRITE
```

**图源**
- [static/app.js:1848-2140](file://static/app.js#L1848-L2140)
- [framework/context.py:30-32](file://framework/context.py#L30-L32)
- [tests/test_frontend_inventory.py:325-350](file://tests/test_frontend_inventory.py#L325-L350)
- [tests/test_trace_icons.py:17-40](file://tests/test_trace_icons.py#L17-L40)

**章节来源**
- [framework/context.py:30-32](file://framework/context.py#L30-L32)
- [tests/test_frontend_inventory.py:325-350](file://tests/test_frontend_inventory.py#L325-L350)

## 性能考量

- **一帧一次 Markdown 重渲染**：`queueBubbleRender()` 用 `requestAnimationFrame` 合并连续 chunk，避免 `getBoundingClientRect` + `scrollTop` 导致的 O(n²) 同步布局抖动。
- **心跳行唯一载体**：`toolChip` 只留最新一条，`_setNotice()` 只在 `!toolChip.isConnected` 时才创建新行，否则就地更新 `.tr-text` 与图标——这是"原地心跳换图标不移植新节点"的核心开销控制点。
- **秒级本地时钟**：`hbTimer` 每秒刷新一次，`hbSecs(anchor, nowMs)` 用本机时间补秒数，避免服务端被迫每秒推送导致事件流刷屏。
- **折叠组按需重建**：`_notesBox()` 只在 `notesBox` 不存在且仍在 DOM 时新建 `details`，换步骤/任务时 `_resetNotesBox()` 置空以分段。
- **`contentEditable` 防抖**：`_hbPaint()` 仅在 `next !== span.textContent` 时才赋值，避免无变化时的无效写入。

[本节为通用性能指导，不直接分析具体源码片段，故不提供章节来源]

## 故障排查

| 现象 | 可能原因 | 排查路径 |
| --- | --- | --- |
| 行首出现系统 emoji 而非矢量图标 | `TRACE_ICON_IDS` 漏加前缀，或 marker 不在行首 | 运行 `tests/test_trace_icons.py::test_no_pictograph_reaches_the_screen` 检查；确认 marker 在 `trim()` 后仍以图形符号开头 |
| 图标变成空洞（浅色主题下看不见） | `TRACE_ICON_IDS` 指向 sprite 中不存在的 symbol | 运行 `test_every_icon_points_to_a_real_symbol`，检查 `index.html` 是否有对应 `<symbol>` |
| sprite 中存在无人使用的 symbol | 遗留资产或未接入 | 运行 `test_no_dead_symbols_in_the_sprite` |
| 工具心跳不换图标 / 多出第二个图标 | `applyTraceIcon` 未正确 `remove` 或重复 `appendChild` | 检查 `_setNotice()` 与 `_traceIconEl()` 的使用，对照 `tests/frontend/TRACEROW.js` 的"同 id 不移植""marker 没了图标要撤掉"两条断言 |
| 警告没有描边 | 文案没有以 `❌`、`Traceback`、`异常` 开头，或误用了 `note` | 用 `problem` 并带上前述前缀，参见 `tests/test_frontend_inventory.py::test_problem_must_be_typed` |
| 前后端 kind 不一致 | 改了 `context.py` 忘了改 `app.js`，或反之 | 运行 `test_frontend_and_backend_agree_on_trace_kinds`，它会打印两边集合的差集 |
| `note` 行没有露出结果行 | 文案未命中 `TRACE_RESULT_RE` | 确保以 `结论:`、`✔`、`✅`、`❌`、`📐`、`🧾`、`🎉` 之一开头 |

**章节来源**
- [tests/test_trace_icons.py:42-177](file://tests/test_trace_icons.py#L42-L177)
- [tests/test_frontend_inventory.py:325-365](file://tests/test_frontend_inventory.py#L325-L365)
- [static/app.js:1951-1959](file://static/app.js#L1951-L1959)

## 结论

TRACEROW 子模块用极其克制的契约保证了过程流的稳定性：**七类 kind 一词不落、两个纯函数承担全部归类与落盘、`textCont ent` 杜绝注入、marker 与图标通过一张映射表与 sprite 绑定并由三道闸咬死**。工具调用的心跳态（`✍️` 笔）与执行态（`🛠️` 扳手）通过 `applyTraceIcon()` 在同一 DOM 节点上原地切换，既避免了重复布局开销，也满足了"同 id 不复建、marker 消失图标一起撤"的不变式。只要 `TRACE_KINDS` 保持同步、`TRACE_ICON_IDS` 与 sprite 保持配对、`_traceDecide` 的三类颜色约定不被破坏，这套流程就能在不引入 UI 噪声的前提下给出可追溯、可归档、可断言的工具调用过程。

[本节为总结性内容，不直接分析具体源码片段，故不提供章节来源]