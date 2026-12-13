# JS 组件切片参考

<cite>
**本文档引用的文件**
- [app.js](file://static/app.js)
- [frontend_slice.py](file://devtools/frontend_slice.py)
- [FORMFIELD.js](file://tests/frontend/FORMFIELD.js)
- [GUIDE.js](file://tests/frontend/GUIDE.js)
- [HEARTBEAT.js](file://tests/frontend/HEARTBEAT.js)
- [HISTORY.js](file://tests/frontend/HISTORY.js)
- [INPUTHINT.js](file://tests/frontend/INPUTHINT.js)
- [QCARD.js](file://tests/frontend/QCARD.js)
- [RAIL.js](file://tests/frontend/RAIL.js)
- [SENDMSG.js](file://tests/frontend/SENDMSG.js)
- [STREAM.js](file://tests/frontend/STREAM.js)
- [TASKFLOW.js](file://tests/frontend/TASKFLOW.js)
- [TRACEROW.js](file://tests/frontend/TRACEROW.js)
</cite>

## 目录

1. [引言](#引言)
2. [项目结构](#项目结构)
3. [核心组件总览](#核心组件总览)
4. [架构概览](#架构概览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能考量](#性能考量)
8. [故障排查指南](#故障排查指南)
9. [结语](#结语)

## 引言

`static/app.js` 是一个单文件、约七千行的前端应用，承载 CAD Agent Web GUI 的完整逻辑。它的规模决定了它无法被整体当成可执行测试——任何"可切片直接验证"的承诺若不落地，都会退化为口头保证。因此代码里用 `// ==== [名字-BEGIN]…[名字-END]` 标记了一组**零依赖片段**，并把每个片段的契约写成 `tests/frontend/<名字>.js` 的断言，由 `devtools/frontend_slice.py` 在 node 假 DOM 环境中执行。

本文聚焦其中十个被切片的前端组件：**FORMFIELD、GUIDE、HEARTBEAT、HISTORY、INPUTHINT、QCARD、RAIL、SENDMSG、STREAM、TASKFLOW、TRACEROW**。对每个组件说明：功能描述、触发事件与 API、DOM class 约定、props/state 字段，以及快照断言期望。最后解释切片抽取机制与按行扫描的必要动机。

## 项目结构

切片体系由三块组成：

| 层次 | 位置 | 职责 |
| --- | --- | --- |
| 源代码 | [app.js](file://static/app.js) | 真实运行时；以行级标记包裹可独立切出的纯函数或 DOM 逻辑 |
| 切片抽取器 | [frontend_slice.py](file://devtools/frontend_slice.py) | 按 `BEGIN/END` 配对抽出片段、注入假 DOM 与共享常量，交给 node 运行 |
| 断言用例 | [tests/frontend/*.js](file://tests/frontend/) | 针对某一组件的行为假设；每条断言都钉着一次真实事故 |

```mermaid
graph TB
    subgraph "切片源"
        APP["static/app.js<br/>含 BEGIN/END 标记"]
    end

    subgraph "切片框架"
        SLICE["devtools/frontend_slice.py<br/>scan / run_one / SHIM"]
        SHIM["假 DOM：<br/>createElement / setAttribute / addEventListener / querySelectorAll"]
        CONSTS["escapeHtml / iconHtml / iconLabel<br/>LOGO_* 常量"]
    end

    subgraph "断言用例"
        FF["FORMFIELD.js"]
        GU["GUIDE.js"]
        HB["HEARTBEAT.js"]
        HS["HISTORY.js"]
        IH["INPUTHINT.js"]
        QC["QCARD.js"]
        RL["RAIL.js"]
        SM["SENDMSG.js"]
        ST["STREAM.js"]
        TF["TASKFLOW.js"]
        TR["TRACEROW.js"]
    end

    APP --> SLICE
    SLICE --> SHIM
    SLICE --> CONSTS
    SLICE --> FF
    SLICE --> GU
    SLICE --> HB
    SLICE --> HS
    SLICE --> IH
    SLICE --> QC
    SLICE --> RL
    SLICE --> SM
    SLICE --> ST
    SLICE --> TF
    SLICE --> TR
```

**图表来源**
- [frontend_slice.py:1-20](file://devtools/frontend_slice.py#L1-L20)
- [frontend_slice.py:21-120](file://devtools/frontend_slice.py#L21-L120)
- [frontend_slice.py:201-261](file://devtools/frontend_slice.py#L201-L261)

**章节来源**
- [frontend_slice.py:1-261](file://devtools/frontend_slice.py#L1-L261)
- [app.js:408-408](file://static/app.js#L408-L408)

## 核心组件总览

下表给出十个组件的定位速查。"是否含 DOM"一列说明该切片是纯函数（可在全局无状态环境下断言）还是必须挂载到假 DOM。

| 组件 | app.js 标记范围 | 输出/副作用 | 主要断言目标 |
| --- | --- | --- | --- |
| FORMFIELD | `// ==== [FORMFIELD-BEGIN]` → `// ==== [FORMFIELD-END]` | 返回控件形状规格对象 | `rows` 用 `textarea`、`select` 空白项、`int step=1`、缺参不炸 |
| GUIDE | `// ==== [GUIDE-BEGIN]` → `// ==== [GUIDE-END]` + 其后的布局函数 | DOM：图片 + 字段的分组显隐 | URL 转义、默认 `type1`、按出现顺序记下标、分组显隐 |
| HEARTBEAT | `// ==== [HEARTBEAT-BEGIN]` → `// ==== [HEARTBEAT-END]` | 心跳锚点/秒数/标题重写 | 锚点存后端秒数、时钟回拨不倒退、只改兜底行秒数 |
| HISTORY | `// ==== [HISTORY-BEGIN]` → `// ==== [HISTORY-END]` | 历史视图归一值 | 三态终态、步号钳位、右栏结构化过滤、下载去重、脚注 |
| INPUTHINT | `// ==== [INPUTHINT-BEGIN]` → `// ==== [INPUTHINT-END]` | `"free" \| "form" \| "plain"` | 同一条判断在两条路径产出同一类别 |
| QCARD | `// ==== [QCARD-BEGIN]` → `// ==== [QCARD-END]` | 提问卡 head/option/custom/foot | 卡头 header、选项 radio、自定义文本框占位话术、卡脚图标文案 |
| RAIL | `// ==== [RAIL-BEGIN]` → `// ==== [RAIL-END]` | 右栏清单分组 + 纯判断 | 终态只染当前节、记号 ✓▸✕·●、展开控件条件、步号 1 基 |
| SENDMSG | `// ==== [SENDMSG-BEGIN]` → `// ==== [SENDMSG-END]` | 拼好的模型消息字符串 | 纯文本、文本+附件、只发文件三条路径 |
| STREAM | `// ==== [STREAM-BEGIN]` → `// ==== [STREAM-END]` | 重连延迟、看门狗决策 | 翻倍封顶 15s、45s 判死、20s 冷却 |
| TASKFLOW | `// ==== [TASKFLOW-BEGIN]` → `// ==== [TASKFLOW-END]` | 思考披露 + 答复正文 | 折起而非删除、半截话带走、轮次隔离 |
| TRACEROW | `// ==== [TRACEROW-BEGIN]` → `// ==== [TRACEROW-END]` | 轨迹行、图标映射、原地换图 | 7 类契约、marker→矢量图标、心原地换图标 |

**章节来源**
- [app.js:1840-1980](file://static/app.js#L1840-L1980)
- [app.js:1974-2002](file://static/app.js#L1974-L2002)
- [app.js:2134-2223](file://static/app.js#L2134-L2223)
- [app.js:2268-2507](file://static/app.js#L2268-L2507)
- [app.js:2862-2905](file://static/app.js#L2862-L2905)
- [app.js:3433-3464](file://static/app.js#L3433-L3464)
- [app.js:4111-4111](file://static/app.js#L4111-L4111)
- [app.js:4506-4553](file://static/app.js#L4506-L4553)
- [app.js:5440-5453](file://static/app.js#L5440-L5453)

## 架构概览

切片执行链路如下：Python 侧先扫描 [app.js](file://static/app.js) 中的所有 `BEGIN/END` 标记，构造 `{名字: 代码}` 表；当通过 `--run <名字>` 触发时，把**假 DOM（SHIM）**、**共享常量与工具函数**、**切片代码本身**、**对应断言文件**拼接成一个临时 `.js`，交给 `node` 执行，并以末行打印的失败数决定退出码。

```mermaid
flowchart TD
    Start(["python devtools/frontend_slice.py --run NAME"]) --> Scan["scan()<br/>逐行正则匹配标记"]
    Scan --> Pair{"BEGIN/END 配对正确？"}
    Pair -->|"否"| Problems["记录问题列表<br/>退出码 2"]
    Pair -->|"是"| Body["取出名字对应的代码体"]
    Body --> FindCase{"tests/frontend/NAME.js 存在？"}
    FindCase -->|"否"| Missing["提示缺断言文件"]
    FindCase -->|"是"| Build["拼装脚本：<br/>SHIM + consts + helpers + 切片 + 断言"]
    Build --> Node["node 临时文件执行"]
    Node --> Fails{"__fails.length > 0？"}
    Fails -->|"是"| Fail["输出失败详情<br/>exit(1)"]
    Fails -->|"否"| Ok["输出 0 failed<br/>exit(0)"]
    Problems --> Exit2(["exit(2)"])
    Missing --> Exit2
```

**图表来源**
- [frontend_slice.py:21-60](file://devtools/frontend_slice.py#L21-L60)
- [frontend_slice.py:121-197](file://devtools/frontend_slice.py#L121-L197)
- [frontend_slice.py:238-261](file://devtools/frontend_slice.py#L238-L261)

### 为何必须按行扫描

跨行正则 `[X-BEGIN](.*)[X-END]` 看起来更简洁，但它会**吞掉嵌套块**。例如外层是 `[CARDS]`（跨上百行），内层后加的 `[FORMFIELD]` 会被整个吸进外层的 `(.*)`，于是 `--list` 少一个名字，写好的断言永远不被执行，而用户以为已经测到了。

按行扫描通过维护一个 `open_name / start` 栈来检测两种错误：

1. **未关闭**：`BEGIN` 遇到后直到文件尾没有配对 `END`，报告为 `"[开名]-BEGIN 到文件尾都没关"`；
2. **嵌套**：`BEGIN` 已打开时又出现 `BEGIN`，立即记录 `"[新名]-BEGIN（行 i）嵌在 [旧名] 里"`，并跳过这一对，让后续配对仍能继续统计。

这样缺陷从"静默丢失"变成了"运行即报错"，且 `--check` 模式能统一列出全部片段与问题。

**章节来源**
- [frontend_slice.py:21-60](file://devtools/frontend_slice.py#L21-L60)

## 详细组件分析

### FORMFIELD —— 表单输入项

`fieldWidget(field, guideMode)` 是唯一对外输出的纯函数：喂后端下发的字段定义，返回控件形状规格，**不产生任何 DOM**。这条契约的意义在于——所有"字段类型 → 控件形状"的规则都可以被 `tests/frontend/FORMFIELD.js` 断言，而不用启动浏览器。

**功能描述**

把形如 `{ key, type, options, default }` 的字段转为控件规格。支持四种形态：

| `type` | 返回值特征 | 用途 |
| --- | --- | --- |
| `file` | `{ widget: "file" }` | 隐藏 input + 上传选择器 |
| `rows` | `widget:"rows"`、`tag:"textarea"`、`rows:4`、`newlineMark:" ⏎ "` | 多行备注 |
| `select`（带选项） | `widget:"select"`、`tag:"select"`、`blankOption`、`selected` | 单选下拉 |
| `number` / `int` / 其他 | `widget:"number"/"text"`、`tag:"input"`、`step`、`inputMode` | 数字键盘 / 普通文本 |

**触发的事件或 API 调用**

无。它是被 `buildFormField()` 调用的计算步骤；真正的渲染与 `form_field_*` 事件派发发生在卡片构建阶段之外，不在本切片范围内。

**DOM class 约定**

本节不产生 DOM，但产物中携带供上层使用的语义：

- `tag` 决定创建哪种元素（`textarea` / `select` / `input`）；
- `inputMode` 控制移动端的数字键盘（`decimal` 或 `text`）；
- `newLineMark` 提供可见的换行提示（` ⏎ `）。

**props/state 字段**

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `f.key` | string | 绑定键名 |
| `f.type` | string | `text` / `number` / `int` / `rows` / `file` / `select` |
| `f.options` | array | select 的可选项，非数组时退回文本 |
| `f.default` | any | 指引模式下的选中初始值 |
| `guideMode` | boolean | 是否在「引导弹窗」里，决定是否加空白项 |

返回值中的关键字段包括 `widget`、`tag`、`step`、`inputMode`、`blankOption`、`selected`、`newlineMark`。

**断言期望（tests/frontend/FORMFIELD.js）**

- `rows` 必须是 `textarea`，否则导入回填会把多行糊成一串数字；
- `rows.placeholder` 为 ` ⏎ `；
- `select` 在指引模式下 `blankOption=false` 且 `selected` 取 `default` 或首项；
- 普通表单的 `select` 要有空白项，且 `selected=""`；
- 无选项的 `select` 退回 `text`；
- `int` 的 `step="1"`、`inputMode="decimal"`；`number` 不限步长；
- 缺失字段、`options` 不是数组等脏输入一律不抛错，退回 `text`。

```mermaid
flowchart TD
    In(["fieldWidget(field, guideMode)"]) --> CheckFile{"type == 'file' ?"}
    CheckFile -->|"是"| FileOut["{ widget:'file' }"]
    CheckFile -->|"否"| CheckRows{"type == 'rows' ?"}
    CheckRows -->|"是"| RowsOut["{ widget:'rows', tag:'textarea', rows:4,<br/>newlineMark:' \u240e ' }"]
    CheckRows -->|"否"| CheckSelect{"type == 'select'<br/>且 options 长度>0 ?"}
    CheckSelect -->|"是"| SelOut["{ widget:'select', tag:'select',<br/>blankOption=!guideMode,<br/>selected=default或首项或'' }"]
    CheckSelect -->|"否"| NumCheck{"type=='number'||type=='int' ?"}
    NumCheck -->|"是"| NumOut["{ widget:'number', type:'number',<br/>step:int?'1':'', inputMode:'decimal' }"]
    NumCheck -->|"否"| TextOut["{ widget:'text', type:'text',<br/>inputMode:'text' }"]
```

**图表来源**
- [app.js:3433-3464](file://static/app.js#L3433-L3464)

**章节来源**
- [app.js:3433-3464](file://static/app.js#L3433-L3464)
- [FORMFIELD.js:1-42](file://tests/frontend/FORMFIELD.js#L1-L42)

### GUIDE —— multi_guide 引导流程

`GUIDE` 切片覆盖了 `multi_guide` 的多页向导：**URL 生成、类型选择器默认值、图片-字段映射分组、行显隐规则**四个环节。这些规则由任务作者写在 flow YAML 中，前端只是忠实解释——解释错不会报错，只会静默地把图配错字段、把该填的藏起来。

**功能描述**

- `guideImageSrc(sid, image)`：把 `sid` 与图片名一起 `%20` 转义，拼成 `/guide_img/S1/a.png`；
- `guideToggleDefaults(fields)`：筛出带 `group_toggle` 的选择器，值为 `default` 或缺省时填 `type1`；
- `groupGuideMappings(map)`：按 `type_group` 累计下标形成 `typeGroups`，没分组的归入 `regularMappings`；
- `guideRowVisible(mapping, toggleValues)`：按组内当前取值判定行是否显示。

**触发的事件或 API 调用**

`renderGuideMapLayout()` 会：

- 读取 `image_fields_map`，若为空则走旧 `images` 兼容分支；
- 在页面顶部插入 `task-guide-type-toggles` 容器并挂 `change` 监听；
- 调用 `guideFieldRows()` 渲染各行的 `fields`，最后把剩余字段补到 `task-guide-extra-fields`；
- 调用 `allFields.push(...pageFields)` 让外部拿到完整字段表。

此外还有独立的 `mountInputDataImport(nav, modal, gotoFirst)`，用于挂载"导入 input_data.py"按钮：点击上传 `.py` 后 POST 到 `/api/task/{sid}/import_input_data`，解析成功则高亮回填的行并刷新导航文字。

**DOM class 约定**

| class | 作用 |
| --- | --- |
| `task-guide-figure` | 图片容器 |
| `task-guide-row-vertical` / `task-guide-row-horizontal` | 行布局方向 |
| `task-guide-image-panel` / `task-guide-fields-panel` | 左右两格 |
| `task-guide-images` | 图片面板 |
| `task-guide-type-toggles` | 类型选择器容器 |
| `task-guide-extra-fields` | 无配图字段的尾部补位 |

行上还挂 `data-type-group` 与 `data-type-value` 数据属性，供选择器切换时按 `querySelector` 命中。

**props/state 字段**

| 字段 | 含义 |
| --- | --- |
| `mapping.image` | 图片文件名 |
| `mapping.caption` | 图片说明 |
| `mapping.layout` | `vertical` 时上下排 |
| `mapping.fields` | 该行绑定的字段键名 |
| `mapping.type_group` / `type_value` | 分组开关与其取值 |
| `pageFields[].group_toggle` | 选择器的分组归属 |
| `pageFields[].default` | 默认档取值 |

**断言期望（tests/frontend/GUIDE.js）**

- 空格与 `../`、`/` 都要转义，`undefined` 参数不抛错；
- 选择器进表、普通字段不进；空输入与脏条目要安全；
- `typeGroups.side` 按出现顺序记下标，`regularMappings` 收集未分组行；
- 分组行命中才显示，空选择表时按 `type1` 算，被改走后默认档也要藏；
- `mapping` 为 `null` 也不抛错。

```mermaid
stateDiagram-v2
    [*] --> 解析映射
    解析映射 --> 建类型选择器 : 有 group_toggle
    建类型选择器 --> 渲染映射行 : 分组与普通行分别 render
    渲染映射行 --> 补充尾部字段 : 未出现在 mapping 的字段
    补充尾部字段 --> 等待切换
    等待切换 --> 更新显隐 : change 事件改写 toggleValues
    更新显隐 --> 等待切换
```

**图表来源**
- [app.js:2905-3150](file://static/app.js#L2905-L3150)

**章节来源**
- [GUIDE.js:1-56](file://tests/frontend/GUIDE.js#L1-L56)
- [app.js:2905-3150](file://static/app.js#L2905-L3150)

### HEARTBEAT —— 心跳检测行

心跳来自后端：每隔约 15 秒播一条"第 N 秒"，但界面不能真的 15 秒动一下，否则人分不清"在想"还是"死了"；把后端改成每秒一条又会把过程流和会话日志刷满。解法是把秒数归到前端本地推进。

**功能描述**

| 函数 | 语义 |
| --- | --- |
| `hbAnchorOf(shown, atMs, running)` | 从"生成中 N s"原行中抠出秒数，建立锚点；非心跳原地行或回放时回 `null` |
| `hbSecs(anchor, nowMs)` | 从锚点起秒，时钟回拨不小于后端报的值、绝不负 |
| `hbThinkLabel(secs, chars)` | 合成"思考 · 生成中 N s｜M 字" |
| `hbRewrite(shown, secs)` | 只改兜底行的秒数，其余逐字保留 |

**触发的事件或 API 调用**

心跳读数由 `_hbPaint()` 驱动：当思考行存在且可用时就合并进去，否则落到 `toolChip` 上的 `.tr-text` 兜底。`_hbDropNotice()` 在收到第一条正文时移除兜底行。

**DOM class 约定**

- 思考行标题类：`tr-flow-sum` / `tr-flow-sum-text`（任务流通道）、`think-title` / `think-summary-text`（旧思考通道）；
- 兜底行类：`.tr-text`（位于 tool chip 内）；
- 思考行通过 `toggle("live")` 切换图标帧：`running` 绕圈、定型后换静止帧。

**props/state 字段**

| 字段 | 含义 |
| --- | --- |
| `hbAnchor` | 上次对齐的 `{secs, at}` 对象 |
| `hbTimer` | `setInterval` 定时器句柄 |
| `running` | 是否在实时运行（决定要不要造假计时器） |

**断言期望（tests/frontend/HEARTBEAT.js）**

- 锚点存的是后端报的那个数，`at` 是收到时刻；
- 工具执行行 `🛠️ run_tool`、中止行 `⏹ 正在中止…`、轮次小结行都不是心跳；
- 历史回放不造假计时器；
- `0s` 开局也要起表；空串与 `null` 安全；
- 一秒不跳、满一秒才走一秒、315 秒能累加、时钟回拨不倒退；
- 兜底行只改秒数，名字、字数、分隔符逐字保留。

```mermaid
flowchart TD
    Tick(["_hbPaint() 定时器"]) --> HasThink{"思考行 isConnected ?"}
    HasThink -->|"是"| Drop["移除兜底行"]
    Drop --> Merge["合并标题：hbThinkLabel(secs, chars)"]
    HasThink -->|"否"| HasAnswer{"答复引用可用 ?"}
    HasAnswer -->|"是"| Skip(["结束"])
    HasAnswer -->|"否"| Chip{"toolChip 有 .tr-text ?"}
    Chip -->|"否"| Noop(["结束"])
    Chip -->|"是"| Rewrite["hbRewrite(textContent, hbSecs)"]
    Rewrite --> Diff{"文本变化 ?"}
    Diff -->|"是"| Set(["写入 span.textContent"])
    Diff -->|"否"| End(["结束"])
```

**图表来源**
- [app.js:1974-2030](file://static/app.js#L1974-L2030)

**章节来源**
- [HEARTBEAT.js:1-42](file://tests/frontend/HEARTBEAT.js#L1-L42)
- [app.js:1974-2030](file://static/app.js#L1974-L2030)

### HISTORY —— 会话历史浏览器

历史视图只做一件事：**解释落盘数据**。打开已结束任务时，后端吐出来的是 JSON 快照（`status`、`flow.steps`、`rail`、`agent_downloads`、`usage`），需要把它翻译成人看得懂的终态与列表。

**功能描述**

| 函数 | 语义 |
| --- | --- |
| `historyOutcome(status)` | 三态归一：只有 `done`/`stopped` 成立，其余一律 `failed` |
| `historyStepIndex(flow, steps)` | 越界钳到最后一格，空步骤表回 `-1` |
| `historyRailState(rail)` | 只收 `kind` 为 `artifact` / `input` 的结构化条目 |
| `historyDownloads(turns)` | 按轮次摊平 `agent_downloads` |
| `historyUniqueDownloads(turns)` | 同名只留一次 |
| `historyMetaText(usage)` | 脚注：无 total 就不写 tokens |

**触发的事件或 API 调用**

`renderTaskHistory(s)` 由历史入口调用：设置 `taskMode=true`、`attachedTaskSid=null`、清空聊天区并加上 `bulk` 类、重置过程区与右栏，再依次填充步骤条、头部、卡片、控制台与右栏；最后把历史 rail 与下载记录走同一条渲染路径。

**DOM class 约定**

- 历史聊天区容器：`chatInner.bulk`；
- 步骤条与步骤条的 `taskPlan` 结构：`{ steps, meta, index, aborting, outcome, effectiveAt }`；
- 右栏通过 `showTaskRail(true, name, true)` 进入只读模式。

**props/state 字段**

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `st.status` | string | 终态：`done` / `stopped` / `failed` |
| `st.flow.steps` | string[] | 预设步骤标签 |
| `st.rail` | artifact/input 对象数组 | 结构化右栏条目 |
| `st.turns[].agent_downloads` | object[] | 下载记录 |
| `usage.total/prompt/completion` | number | token 用量 |

**断言期望（tests/frontend/HISTORY.js）**

- 未给出终态、`""`、`"running"` 都按 `failed` 画；
- 越界步号钳到最后格，空步骤表不回 `-1`；
- `null` / 数字 / 字符串都不当成条目；
- 下载按轮次摊平，同名去重，无名记录不占行；
- `total=0` 等同于没有记录，脚注不含 tokens 字样。

**章节来源**
- [HISTORY.js:1-60](file://tests/frontend/HISTORY.js#L1-L60)
- [app.js:4506-4600](file://static/app.js#L4506-L4600)

### INPUTHINT —— 输入框底部提示文案

`checkpointInputKind(cp)` 返回三个类别之一：`free`、`form`、`plain`。**类别必须由同一个判断得出**，因为事件到达与断线重联后对账两条路径各自用自己的提示语，如果分类结果不一致就会出现"一边说可以写，一边锁住"的矛盾。

**功能描述**

- `choice` 且有选项 → `free`（仍允许自由写一句）；
- `form` 且有字段、或带了 `guide`、`multi_guide` → `form`；
- 其余 → `plain`。

**触发的事件或 API 调用**

被调用处有两处：一轮新的检查点到来时；以及 `reconcileTaskState` 对账完成后。两者都只关心类别，不关心文案。

**DOM class 约定**

本切片不产 DOM，但返回值由上层决定：`form` 时显示"填写参数 / 用默认值"入口，`plain` 时仅提示文字，`free` 时既给提示也允许自由输入。

**props/state 字段**

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `cp.mode` | string | `choice` / `form` / `guide` / `multi_guide` / `text` |
| `cp.options` | array | choice 选项 |
| `cp.fields` | array | form 字段 |
| `cp.guide` | object | 模块表单 |
| `cp.multi_guide` | object | 多页指引 |

**断言期望（tests/frontend/INPUTHINT.js）**

- `choice` 有选项 = `free`；空选项 = `plain`；
- `form` 有字段 = `form`，空字段 = `plain`；
- `guide` 与 `multi_guide` 均归 `form`；
- 缺失 `mode`、`null`、`undefined`、`options=null` 都不抛错，统一退 `plain`。

**章节来源**
- [INPUTHINT.js:1-25](file://tests/frontend/INPUTHINT.js#L1-L25)
- [app.js:1360-1375](file://static/app.js#L1360-L1375)

### QCARD —— 问题卡

提问卡取代弹窗，显示在输入框上方（composer seat）。它以四个构造器组织：`taskQCardHead()`、`taskQCardOptionRow()`、`taskQCardCustomRow()`、`taskQCardFoot()`。

**功能描述**

- **卡头**：`<header>` + `task-qcard-eyebrow`（固定文案"需要你的回答"）+ `task-qcard-fold` 收起按钮；
- **选项行**：每项一行，编号从 `1` 开始、label 优先，无 description 就不输出说明行；
- **自定义作答**：单独一行情文本框，`placeholder="输入你的答案"`，`autocomplete="off"`；
- **卡脚**：两个次要按钮"跳过"与"停止这次运行"，附带 `task-qcard-hint` 提示行。

**触发的事件或 API 调用**

- 卡头收起按钮挂 `click`；
- 选项行挂 `click`，点一项即前进；
- 自定义行的 `keydown`（回车提交）与 `input`（写了字就亮起）；
- 卡脚按钮分别调用下游任务响应接口（切片环境只断言"挂了谁"，不真正发送）。

**DOM class 约定**

| class | 含义 |
| --- | --- |
| `task-qcard-option` | 选项行 |
| `task-qcard-num` | 编号 |
| `task-qcard-label` | label |
| `task-qcard-desc` | 说明文字 |
| `task-qcard-custom` / `task-qcard-input` | 自定义作答行与输入框 |
| `task-qcard-skip` | 次要按钮样式类（跳过 / 停止共用） |
| `task-qcard-hint` | "还有别的路可走"提示 |

**props/state 字段**

| 字段 | 含义 |
| --- | --- |
| option.value | 实际提交的值 |
| option.label | 展示文案；缺失时退回 value |
| option.description | 说明行，字段名必须叫这个（不是 desc） |
| rowIdx | 选项序号（显示为 idx+1） |

**断言期望（tests/frontend/QCARD.js）**

- 卡头是 `<HEADER>`，收起按钮 `type="button"`，恰有 1 个 click 监听；
- 选项行 `role="radio"`、`aria-checked="false"`，编号按位置，缺少说明不输出；
- `desc` 不是说明字段名，空 label 退回 value；
- 自定义行是 `text`，`placeholder="输入你的答案"`，`autocomplete="off"`，同时有 `keydown` 与 `input` 监听；
- 卡脚恰好 2 个 `BUTTON`，都用 `task-qcard-skip`，文案含"跳过"与"停止这次运行"，且含 `task-qcard-hint`。

**章节来源**
- [QCARD.js:1-63](file://tests/frontend/QCARD.js#L1-L63)
- [app.js:2268-2507](file://static/app.js#L2268-L2507)

### RAIL —— 右侧清单栏

右栏清单按**步骤标题 + 本步产物**组织，数据结构是 `railItems`，折叠态是 `railToggled`。每次事件整栏重建，所以行为完全由这几个纯函数决定。

**功能描述**

- `groupRailItems(items, steps, opts)`：按 `item.step` 把 artifact / input 归到桶中，生成“准备阶段”前置节与各步骤节；
- `railSectionClass(g, outcome, aborting)`：一节的所有 class；
- `railMarkText(g, outcome, aborting)`：节头的符号 ✓ ▸ ■ ✕ ● ·；
- `railHeadSpec(g)`：静态头还是可展开 button 的形状；
- `railStepNumText(g)`：`step+1`，`-1` 不留号；
- `railArtifactLine(item)` / `railInputLine(item)`：产物行与输入行。

**触发的事件或 API 调用**

- `renderRailSteps()` 整栏重建，先记录每节的 `scrollTop` 以便展开的节不弹回顶部；
- `resetTaskArtifactLines()` / `resetRail()` 随会话切换归零；
- 产物由 `addTaskArtifactLine(a)` 推入 `railItems` 并调 `renderRail()`；
- 输入行挂 `data-cp`，由 `#taskLog` 上的委托处理器找回条目，点击调用 `openCheckpointForm(item)`。

**DOM class 约定**

| class | 含义 |
| --- | --- |
| `rail-step` | 一节 |
| `rail-step open` / `rail-step closed` | 折叠态 |
| `rail-step current` / `rail-step done` / `rail-step pending` | 生命周期态 |
| `rail-step-name` / `rail-step-mark` / `rail-step-no` / `rail-step-badge` | 节头四件套 |
| `rail-abort` | 中止提示 |
| `task-progress-line` / `task-artifact-line` / `task-input-line` | 条目行 |
| `download-btn` / `task-input-open-btn` / `rail-input-default` / `rail-input-dead` | 操作与只读 |

**props/state 字段**

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `railItems` | array | `{ kind, step, ... }` |
| `railToggled` | object | 手动开合态 |
| `taskPlan` | object | 含 `steps`、`meta`、`index`、`outcome`、`effectiveAt` |
| `g.state` | string | `head` / `pending` / `current` / `done` |
| `g.expandable` | boolean | 是否有交付物 |
| `g.artifacts` / `inputs` | number | 两类条目计数 |

**断言期望（tests/frontend/RAIL.js）**

- 终态只染当前节；`failed` 不污染已完成与未到过的节；`stopped` → `aborted`；
- 记号集合只能是 ✓ ▸ ■ ✕ ● · 中的一种；
- 无交付物的步骤不给 `aria-expanded`；
- 第 1 节显示 `1`（`step=-1` 为空）；
- 展开控件条件：`deliverable` 为真或有产物；不可展开时常显有内容、无内容则整节收起。

```mermaid
classDiagram
    class RailGroup {
        +number step
        +string state
        +string label
        +array items
        +number artifacts
        +number inputs
        +boolean deliverable
        +boolean expandable
        +boolean open
        +railSectionClass(outcome, aborting)
        +railMarkText(outcome, aborting)
        +railStepNumText()
        +railBadge()
    }

    class RailItem {
        +string kind
        +number step
        +string filename
        +string url
        +string label
        +string size
    }

    RailGroup "1" --> "*" RailItem : "items 持有"
```

**图表来源**
- [app.js:3807-4111](file://static/app.js#L3807-L4111)

**章节来源**
- [RAIL.js:1-65](file://tests/frontend/RAIL.js#L1-L65)
- [app.js:3807-4111](file://static/app.js#L3807-L4111)

### SENDMSG —— 发送消息、附件上传与禁用态

`agentMessageFor(text, uploadedNames, prefix)` 是纯函数：三种情形以前混在 140 行的 `send()` 里，拆出来后每一条都能被断言。

**功能描述**

| 输入组合 | 输出行为 |
| --- | --- |
| 无附件 | 返回 `prefix + text`，一字不加 |
| 文本 + 附件 | 保留原话，追加一段系统提示，指明 `read_uploaded_image` / `list_uploads` 两个工具 |
| 只有附件 | 替用户向模型说明收到了什么，不假装他说了话 |

**触发的事件或 API 调用**

`send()` 的完整流程：校验 `sessionId`、组装 `attachments`、调用 `sendTaskReply(input, text)`（任务模式不走 `/api/chat`），否则 `busy=true` 并禁用 `#sendBtn`、调 `showStopButton()` 切换为"中止"按钮。

**DOM class 约定**

- `#sendBtn` 在 busy 时获得 `disabled` 与 `hidden` 类；
- `#msgInput` 在空闲态由上层挂上 `idle` 类（由 `autoGrowInput()` 根据内容调整）；
- 附件由 `pendingAttachments` 累积，经 `uploadFile(f, f.name, sid)` 上传后再拼入消息。

**props/state 字段**

| 字段 | 含义 |
| --- | --- |
| `sessionId` | 当前对话会话 id |
| `busy` | 是否已发送未完成 |
| `taskMode` | 任务模式下走任务通道 |
| `pendingAttachments` | 待上传的文件队列 |
| `prefix` | CAD 选中的句柄 + 图层前缀 |

**断言期望（tests/frontend/SENDMSG.js）**

- 纯文本原样送；选中信息在最前；
- 文本+附件时原话不被挤掉，路径是 `uploads/xxx`，提示包含两个读取工具名；
- 只有附件时列全文件名、不含"系统提示"，也不含说话痕迹；
- `uploadedNames` 缺失不炸；空文本无附件只剩前缀；附件顺序保持不变。

```mermaid
sequenceDiagram
    participant User as "用户"
    participant Send as "send()"
    participant Task as "sendTaskReply()"
    participant Uploader as "uploadFile()"
    participant Model as "模型接口"

    User->>Send: 点击发送
    Send->>Send: 校验 sessionId
    Send->>Task: 传 input 与 trimmed text
    alt 任务模式
        Task-->>Send: 已处理
    else 普通对话
        Send->>Send: 取 pendingAttachments
        Send->>Send: busy=true，禁用 sendBtn
        Send->>Uploader: 上传附件
        Uploader-->>Send: 上传结果
        Send->>Model: POST /api/chat（含消息）
        Send-->>User: 清空输入框
    end
```

**图表来源**
- [app.js:5440-5470](file://static/app.js#L5440-L5470)

**章节来源**
- [SENDMSG.js:1-35](file://tests/frontend/SENDMSG.js#L1-L35)
- [app.js:5440-5470](file://static/app.js#L5440-L5470)

### STREAM —— 流式 Markdown 追加与 `appendTaskReasoning` 的两通道

`STREAM` 切片只包含事件流的自愈规则：退避翻倍封顶，以及 45 秒看门狗 + 20 秒冷却。

**功能描述**

| 常量 | 值 | 含义 |
| --- | --- | --- |
| `RECONNECT_BASE_MS` | 1500 | 基础退避 |
| `RECONNECT_CAP_MS` | 15000 | 重连上限 |
| `WATCHDOG_SILENCE_MS` | 45000 | 无字节判死阈值 |
| `WATCHDOG_COOLDOWN_MS` | 20000 | 冷却窗口 |

| 函数 | 语义 |
| --- | --- |
| `nextReconnectDelay(current)` | `min((current || 1500)*2, 15000)` |
| `watchdogDecision(now, lastByteAt, lastReattachAt)` | `alive` / `cooldown` / `reattach` |

**触发的事件或 API 调用**

这两个函数被 attach-task-view 的重连循环消费：收到 SSE 字节时更新 `lastByteAt`；超时未收到字节且冷却已过则 `reattach`。`prepareTaskView()` 负责在换会话时 `detachTaskStream()` 并归零所有与上一条会话相关的状态。

**DOM class 约定**

`appendTaskReasoning()` 产生的两类节点：

| 通道 | 根节点类 | 定型类 |
| --- | --- | --- |
| 思考 | `tr-think` | 无（收起用 `open`） |
| 正文 | `tr-answer` | `is-done` |

**props/state 字段**

| 字段 | 含义 |
| --- | --- |
| `thinking` | 是否为 thinking 通道 |
| `round` | 所属轮次 |
| `done` | 是否收尾 |
| `answerBoxes` | 全局悬挂的正文框：新一轮开始时只撤没收尾者 |
| `answerRef` / `thinkRef` | 当前轮的正文/思考引用 |

**断言期望（tests/frontend/STREAM.js）**

- 1500 → 3000 → 6000 → 15000（封顶，不是 16000）；
- 封顶之后不再增长；`undefined` 走起步档；
- 45 秒以内 alive；46 秒 reattach；5 秒前刚重发的 cooldown；
- 20 秒冷却到点可以再发；从未重发过不算刚重发。

```mermaid
flowchart TD
    Byte(["收到字节 / 定时"]) --> Update["更新 lastByteAt"]
    Update --> Check{"now - lastByteAt <= 45000 ?"}
    Check -->|"是"| Alive["alive"]
    Check -->|"否"| Cool{"now - lastReattachAt < 20000 ?"}
    Cool -->|"是"| Cooldown["cooldown"]
    Cool -->|"否"| Reattach["reattach"]
    Reattach --> Delay["nextReconnectDelay()"]
    Delay --> Wait(["等待重连])
```

**图表来源**
- [app.js:1167-1215](file://static/app.js#L1167-L1215)

**章节来源**
- [STREAM.js:1-27](file://tests/frontend/STREAM.js#L1-L27)
- [app.js:1167-1215](file://static/app.js#L1167-L1215)

### TASKFLOW —— 思考块折起来而非删除的定型语义

这是最关键的视觉契约：**思考不是用完就删，而是折起来**，答复则在收尾后一直留在流里；半截话会被下一轮带走，实现收敛。

**功能描述**

| 函数 | 语义 |
| --- | --- |
| `_flowBox(kind)` | think 用 `<details>` 以 `open` 控制可见；answer 用 `<div>` |
| `_thinkSummary(ref, live, secs)` | 写标题：`思考 · 生成中 N s｜M 字` 或 `思考 · M 字`，同时 `toggle("live")` 换图标帧 |
| `_flowAppend(ref, token)` | 增量重渲 markdown，滚动跟随；出错回退纯文本 |
| `appendTaskReasoning(token, round, done, channel)` | 入口：新建或续写、收尾定型 |

**触发的事件或 API 调用**

- `ensureTaskProcessHost().querySelector(".task-process-body")` 拿到本轮容器；
- `queueScroll(false)` 跟随最新行；
- `queueBubbleRender()` 与 `queueScroll(force)` 在 frame 边界合并，避免 `O(n²)` 同步布局。

**DOM class 约定**

| class | 含义 |
| --- | --- |
| `tr-think` | 思考行根 |
| `tr-answer` | 正文行根 |
| `tr-md` | markdown 正文容器 |
| `is-done` | 正文已完成，不会被下一轮带走 |
| `tr-flow` / `tr-flow-sum` / `tr-flow-ico` / `tr-flow-sum-text` | 任务流专用 |
| `think-row running open` / `think-body` | 旧思考通道 |

**props/state 字段**

| 字段 | 含义 |
| --- | --- |
| `channel` | `"thinking"` 或 `"content"` |
| `round` | 后端给出的轮次 |
| `ref.box` | 根 DOM |
| `ref.text` | 正文容器，带 `_raw` 累积源码 |

**断言期望（tests/frontend/TASKFLOW.js）**

- 思考期间一份打开的披露，标题只有"生成中"不带轮次；
- 收尾后 `open=false`，节点仍在 `__body.children` 中（折叠≠删除）；
- 正文收尾加 `is-done`；新一轮另外起一块，已定型的留下；
- 半截话（没收尾）在第三轮时被第四轮带走，最终保持"3 个 in-list − 1 半截 + 1 新"；
- 思考与答复使用不同节点；
- 无头像、无 `task-process-who`、无 `task-process-bubble`；
- 正文开始时清理掉心跳位（`__clears >= 1`）。

```mermaid
stateDiagram-v2
    [*] --> 空闲
    空闲 --> 思考中 : appendTaskReasoning(channel=thinking)
    思考中 --> 思考中 : 追加 token
    思考中 --> 已折叠 : done=true，open=false
    已折叠 --> 思考中 : 新 segment 续写
    思考中 --> 正文中 : channel=content（清除心跳）
    正文中 --> 已定型 : done=true，加 is-done
    已定型 --> 正文中 : 新一轮另起一块
    已定型 --> 空闲 : 下一轮到来，保留
    正文中 --> 已定型 : done=true
    正文中 --> 正文中 : 追加 token
```

**图表来源**
- [app.js:2134-2223](file://static/app.js#L2134-L2223)

**章节来源**
- [TASKFLOW.js:1-64](file://tests/frontend/TASKFLOW.js#L1-L64)
- [app.js:2134-2223](file://static/app.js#L2134-L2223)

### TRACEROW —— 工具调用行与图标映射

TRACEROW 定义了**一条 task_progress = 一行**的形状语言：颜色只有三档（amber/red/accent/muted），按事件自带的 `kind` 分类，marker 换成 sprite 矢量图标并从显示文本里剥掉。

**功能描述**

| 函数 / 常量 | 语义 |
| --- | --- |
| `TRACE_KINDS` | `step,round,tool,problem,human,output,note`，与 Python 侧 `framework/context.py` 一字不差 |
| `_traceKind(kind, text)` | 优先走显式 kind；`human` 由 `👤 用户：` 识别；兜底认 `🛠️` / `🤖` 为 `tool`，否则 `note` |
| `_traceDecide(kind, text)` | 返回 `{ action, cls }`：`beat` / `live` / `result` / `notes` / `row` |
| `traceIconFor(text)` | 行首 marker → `{ id, rest }` |
| `applyTraceIcon(row, text)` | 原地换图标，节点数量不变 |
| `_traceRow(kind, cls, text, mask)` | 构造行：图标 + `tr-text` |

**触发的事件或 API 调用**

- `_traceDecide` 把 `round + 生成中` 判为 `beat`，让心跳并进思考行标题而不新增一行；
- `heartbeats`（`🤖 正在`、`⏹`）走 `live`，原地替换；
- `problem` 只看 `❌` / `Traceback` / `异常` 为 `is-bad`，其余 `is-warn`；
- `note` 用 `结论：`、✔、✅、❌、📐、🧾、🎉 等开头作为 `result`，露出默认只留一行；
- `iconLabel(id, label)` 只转义 label，禁止把 HTML 灌进文本。

**DOM class 约定**

| class | 含义 |
| --- | --- |
| `tr-row tr-{kind}` | 行基础类 |
| `tr-ico` | 行首图标 |
| `tr-text` | 正文 |
| `is-warn` / `is-bad` / `tr-live` | 状态修饰 |

**props/state 字段**

| 字段 | 含义 |
| --- | --- |
| `kind` | 后端事件自带 |
| `cls` | 修饰类数组 |
| `text` | 原始文案 |
| `dataset.icon` | 图标 id，原地换图标时靠它比对 |

**断言期望（tests/frontend/TRACEROW.js）**

- 7 类契约与 Python 侧一致；
- 轮次要成行，心跳原地更新不堆串；
- 警告走 amber，硬失败走 red；
- note 碎碎念进 `notes`，结论归档走 `result`；
- step / human 成行且 human 不描边；
- 不认识 kind 降级为 note，`undefined` 旧工具事件仍认作 tool；
- 行只有图标和文本两个子节点，marker 不上屏，整行不碰 innerHTML；
- marker → 矢量图标：变体选择符被吃掉、行首空白不算偏移、句中 emoji 不改；
- 原地心跳换图标不换节点，marker 消失时图标也要撤销。

```mermaid
flowchart TD
    In(["_traceDecide(kind, text)"]) --> Kind["_traceKind()"]
    Kind --> Beat{"kind==round 且匹配生成中 ?"}
    Beat -->|"是"| BeatOut["action:'beat'"]
    Beat -->|"否"| LiveCheck{"tool 或 round 匹配 heartbeat ?"}
    LiveCheck -->|"是"| LiveOut["action:'live'"]
    LiveCheck -->|"否"| Prob{"kind==problem ?"}
    Prob -->|"是"| ProbOut["action:'row'，cls:is-bad 或 is-warn"]
    Prob -->|"否"| Note{"kind==note ?"}
    Note -->|"是"| Result{"是 result 行 ?"}
    Result -->|"是"| ResOut["action:'result'"]
    Result -->|"否"| NotesOut["action:'notes'"]
    Note -->|"否"| RowOut["action:'row'，cls:[]"]
```

**图表来源**
- [app.js:1840-1980](file://static/app.js#L1840-L1980)

**章节来源**
- [TRACEROW.js:1-85](file://tests/frontend/TRACEROW.js#L1-L85)
- [app.js:1840-1980](file://static/app.js#L1840-L1980)

## 依赖关系分析

十一个组件并非彼此孤立：它们共同消费几棵全局状态树，并由若干公共小函数提供基础设施。

```mermaid
graph LR
    subgraph "全局状态"
        StateApp["sessionId / busy / chatAutoFollow"]
        StateTask["taskMode / taskRunning / taskWaiting<br/>lastCpId / attachedTaskSid"]
        StatePlan["taskPlan: steps/meta/index/outcome"]
        StateRail["railItems / railToggled"]
        StateConsole["consoleState / consoleOpen"]
        StateTool["toolRows / toolSeq"]
        StateBubble["bubbleText / currentBubble / hasReceivedToken"]
        StateFlow["thinkRef / answerRef / answerBoxes"]
        StateHb["hbAnchor / hbTimer"]
    end

    subgraph "公共工具"
        El["el(tag, cls)"]
        Escape["escapeHtml"]
        Fmt["fmtNum / formatTime"]
        Scroll["queueScroll / scrollBottom / updateScrollBottomBtn"]
        Toast["toast"]
        Icon["iconLabel / iconHtml / traceIconSvg"]
    end

    StateApp --> Flow
    StateTask --> Flow
    StatePlan --> Flow
    StateRail --> Flow
    StateTool --> Heartbeat
    StateFlow --> Stream
    StateHb --> Heartbeat
    StateConsole --> Rail
    Bubble --> Stream
    Tool --> TraceRow

    El --> FormField
    Escape --> TraceRow
    Icon --> TraceRow
    Scroll --> Stream
    Toast --> Guide
    Fmt --> History
```

**图表来源**
- [app.js:1-120](file://static/app.js#L1-L120)
- [app.js:2134-2223](file://static/app.js#L2134-L2223)
- [app.js:3807-4111](file://static/app.js#L3807-L4111)

**章节来源**
- [app.js:1-120](file://static/app.js#L1-L120)
- [app.js:2134-2223](file://static/app.js#L2134-L2223)
- [app.js:3807-4111](file://static/app.js#L3807-L4111)

### 组件间耦合点

| 上游 | 下游 | 耦合方式 |
| --- | --- | --- |
| HEARTBEAT | TASKFLOW | `appendTaskReasoning()` 收尾时清除心跳位；`_thinkSummary` 消费 `hbThinkLabel` |
| STREAM | TASKFLOW | `prepareTaskView()` 切会话时 `detachTaskStream()` 复位 |
| RAIL | TASKFLOW | 产物通过 `railItems.push(...)` 触发 `renderRail()` |
| SENDMSG | HEARTBEAT | `send()` 禁态与 `showStopButton()` 联动 |
| GUIDE | FORMFIELD | 指引页调用 `buildFormField(def, true)` 构造字段控件 |
| TRACEROW | HEARTBEAT | 心跳类 event 经 `_traceDecide` 归 `beat`，进而走心跳合并 |

## 性能考量

切片注释中明确记录了若干性能陷阱及其解法，这些也是理解组件行为的关键：

| 现象 | 原因 | 做法 |
| --- | --- | --- |
| 长回复 O(n²) 抖动 | 每次 chunk 全量重渲 markdown + 读布局 + 写 scrollTop | `queueScroll(force)` 与 `queueBubbleRender()` 用 `requestAnimationFrame` 合并，一帧最多一次 |
| 订阅通知无限堆积 | 每次 toast 都 push | `while (wrap.children.length > 5) wrap.firstElementChild.remove()` |
| 终端输出一屏溢出 | 输出达上限 | `CONSOLE_MAX_LINES = 4000`，超出的记入 `dropped` |
| 心跳刷屏 | 后端每秒一条 | 后端固定 ~15s 一次，秒数由前端本地推进 |
| 重连风暴 | 服务端重启后每秒重连 | `nextReconnectDelay` 翻倍封顶 15s，`watchdogDecision` 加 20s 冷却 |
| 右栏产物名顶爆 | 文件名带时间戳 | `railFileName` 统一截断，扩展名与开头关键位保留 |

```mermaid
flowchart TD
    Chunk(["stream chunk 到达"]) --> Enq["enqueueBubbleRender / queueScroll"]
    Enq --> Already{"帧内已有请求 ?"}
    Already -->|"是"| Wait(["等待 rAF"])
    Already -->|"否"| RAF["requestAnimationFrame"]
    RAF --> Render["renderBubbleMarkdown()"]
    Render --> Position["scrollBottom()"]
    Position --> Done(["完成"])
```

**图表来源**
- [app.js:120-190](file://static/app.js#L120-L190)

## 故障排查指南

下表汇总各组件在 `tests/frontend/*.js` 中刻意覆盖的"安静失效"场景。它们是回归的优先区，也是最容易改坏的一批。

| 组件 | 症状 | 根因线索 | 相关断言 |
| --- | --- | --- | --- |
| FORMFIELD | 导入回填后多行变成一串数字 | `rows` 用了单行 `input` | 断言 `tag === "textarea"` |
| FORMFIELD | 指引弹窗里"用默认"和"换类型"混在一起 | select 被加了空白项 | 断言 `blankOption === false` |
| FORMFIELD | `int` 能输小数后被后端打回 | `step` 未设为 `1` | 断言 `step === "1"` |
| GUIDE | 配图 URL 报 404 | 图名空格/`..`/`/` 未转义 | 断言 `%2F` 与 `%20` |
| GUIDE | 某张图片旁边的字段凭空消失 | 键名不匹配 | `guideFieldRows` 静默跳过 |
| INPUTHINT | 输入框显示"正在想"却锁着 | 两处判断分歧 | 断言类别单一出口 |
| HEARTBEAT | 心跳行 15 秒才跳动 | 秒数归后端 | 断言 `hbAnchorOf` 与 `hbRewrite` |
| HEARTBEAT | 时钟回拨后秒数倒退 | `anchor.at` 被忽略 | `hbSecs` 用 `max(0, ...)` |
| HISTORY | 历史里画出一个根本不存在的步骤 | 越界索引没钳位 | `historyStepIndex` |
| HISTORY | 右栏出现"准备阶段"里的杂质 | 非结构化条目没过滤 | `historyRailState` |
| HISTORY | 下载页重复出现同名文件 | 未去重 | `historyUniqueDownloads` |
| HISTORY | 脚注出现"共 0 tokens" | `total` 为空仍拼了字串 | `historyMetaText` |
| QCARD | 选项说明行没有出现 | 字段名写成 `desc` | 断言必须用 `description` |
| RAIL | 整个右栏突然全红 | 终态误染到已完成与未到过的节 | `railSectionClass` |
| RAIL | 点击一个没内容的步骤却展开空区域 | 无交付物仍给了 `aria-expanded` | `railHeadSpec` |
| SENDMSG | 只发附件时模型对着空消息瞎猜 | 消息被拼成空串 | 断言 `agentMessageFor` 三段路径 |
| STREAM | 服务端重启后前端每秒重连接日志 | 没有封顶与冷却 | `nextReconnectDelay`、`watchdogDecision` |
| TASKFLOW | 历史里没有思考内容 | 收尾时整行 `remove` | 断言折叠后节点仍在 |
| TASKFLOW | 第 4 轮开头第 3 轮还没说完的内容还在 | 半截话未带走 | `answerBoxes` 清理 |
| TRACEROW | 消息体被注入执行 | 用了 `innerHTML` 塞文本 | 断言 `_usedInnerHTML === undefined` |
| TRACEROW | 心跳换工具调用后多出一个图标 | 换图标不判断 `dataset.icon` | `applyTraceIcon` 短路 |

**章节来源**
- [FORMFIELD.js:1-42](file://tests/frontend/FORMFIELD.js#L1-L42)
- [GUIDE.js:1-56](file://tests/frontend/GUIDE.js#L1-L56)
- [HEARTBEAT.js:1-42](file://tests/frontend/HEARTBEAT.js#L1-L42)
- [HISTORY.js:1-60](file://tests/frontend/HISTORY.js#L1-L60)
- [INPUTHINT.js:1-25](file://tests/frontend/INPUTHINT.js#L1-L25)
- [QCARD.js:1-63](file://tests/frontend/QCARD.js#L1-L63)
- [RAIL.js:1-65](file://tests/frontend/RAIL.js#L1-L65)
- [SENDMSG.js:1-35](file://tests/frontend/SENDMSG.js#L1-L35)
- [STREAM.js:1-27](file://tests/frontend/STREAM.js#L1-L27)
- [TASKFLOW.js:1-64](file://tests/frontend/TASKFLOW.js#L1-L64)
- [TRACEROW.js:1-85](file://tests/frontend/TRACEROW.js#L1-L85)

## 结语

这十个组件的共同特征是：**把最容易改错的规则抽成纯函数，再用 node 假 DOM 直接断言**。`app.js` 本身六千多行、没有运行时自动化，如果没有这套切片机制，任何"可切片直接验证"都只能是空头承诺。

关键点回顾：

1. **标记配对是安全网**。按行扫描能把"嵌套被吞导致断言从不执行"的事故变成显式报错；
2. **假 DOM 越小越接近真相**。只实现 `createElement`、`setAttribute`、`addEventListener`、`classList.toggle/add/contains`、`querySelectorAll`、`_all()` 递归、`innerHTML` getter/setter 记账；事件不执行，只记账，从而区分"挂了什么"与"点了以后怎样"；
3. **共享实现不抄副本**。`consts()` 与 `helpers()` 从 `app.js` 原文按名字 regex 抽出 `LOGO_LIVE_HTML` / `LOGO_STILL_HTML` / `BADGE_LIVE_HTML` 以及 `escapeHtml` / `iconHtml` / `iconLabel`。改名一处两边一起变，防止"绿得没有意义"；
4. **每条断言钉着一次真实事故**。`FORMFIELD` 的换行、`GUIDE` 的 URL 转义、`INPUTHINT` 的分类一致性、`HEARTBEAT` 的秒数本地推进、`HISTORY` 的三态归一、`RAIL` 的终态染色、`SENDMSG` 的纯文本/附件三路、`STREAM` 的重连风暴、`TASKFLOW` 的折叠语义、`TRACEROW` 的 marker→图标——这些都不是理论风险，而是已经被观察到的回归点。

掌握这张表格后，阅读 [app.js](file://static/app.js) 时可以沿着标记走到对应的断言文件，反过来也可以从断言反推出该组件的输入输出契约。