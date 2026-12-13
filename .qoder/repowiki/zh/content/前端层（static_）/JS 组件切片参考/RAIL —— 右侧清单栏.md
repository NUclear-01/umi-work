# RAIL —— 右侧清单栏

<cite>
**本文档引用的文件**
- [static/app.js](file://static/app.js)
- [tests/frontend/RAIL.js](file://tests/frontend/RAIL.js)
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

本子章节聚焦「RAIL」（Right-side Action/Artifact/Item List，即右栏清单）的四个纯判断函数与折叠态管理，对应文档目标中的四项规则：

- `railSectionClass({state, open}, failClass, aborting)`：整节容器类名，决定"当前那一节"被染红或中止。
- `railMarkText({state}, failClass, aborting)`：记号文本（单色 Unicode 字符），决定每个步骤前的标记符号。
- `railHeadSpec({expandable, open, artifacts, label})`：头部控件的形状规格（`<div>` / `<button>`、title、aria-expanded）。
- `railStepNumText({step})`：步号展示（0 基 → 1 基，准备阶段不显示）。

同时说明 `railItems` 的数据结构与 `railToggled` 折叠态的更新时序，以及状态镜符号 `● ▸ ✓ ✕ ·` 与右栏记号的映射关系。

## 项目结构定位

RAIL 的全部实现位于前端静态资源 `static/app.js` 中，纯判断规则集中在同一模块内；对应的断言脚本在 `tests/frontend/RAIL.js`。这种"纯函数 + 单元测试直接调用"的组织方式，使得每次 UI 改动都能被整栏重建回归覆盖。

```mermaid
graph TB
    subgraph "渲染入口"
        RENDER["renderRail()"]
        GROUP["groupRailItems(...)"]
    end

    subgraph "数据层"
        ITEMS["railItems（数组）"]
        TOGGLED["railToggled（key→布尔）"]
    end

    subgraph "纯判断函数"
        SECCLASS["railSectionClass"]
        MARKTEXT["railMarkText"]
        HEADSPEC["railHeadSpec"]
        STEPNUM["railStepNumText"]
    end

    subgraph "DOM 生成"
        RENDER_STEPS["renderRailSteps(...)"]
        ARTIFACT["railArtifactLine"]
        INPUTLINE["railInputLine"]
    end

    subgraph "测试"
        TESTS["tests/frontend/RAIL.js"]
    end

    RENDER --> GROUP
    GROUP --> ITEMS
    GROUP --> TOGGLED
    RENDER --> RENDER_STEPS
    RENDER_STEPS --> SECCLASS
    RENDER_STEPS --> MARKTEXT
    RENDER_STEPS --> HEADSPEC
    RENDER_STEPS --> STEPNUM
    RENDER_STEPS --> ARTIFACT
    RENDER_STEPS --> INPUTLINE
    TESTS --> SECCLASS
    TESTS --> MARKTEXT
    TESTS --> HEADSPEC
    TESTS --> STEPNUM
```

**图表来源**
- [static/app.js:38-39](file://static/app.js#L38-L39)
- [static/app.js:1680-1702](file://static/app.js#L1680-L1702)
- [static/app.js:3903-3932](file://static/app.js#L3903-L3932)
- [static/app.js:3934-3995](file://static/app.js#L3934-L3995)

**小节来源**
- [static/app.js:38-39](file://static/app.js#L38-L39)
- [static/app.js:1680-1702](file://static/app.js#L1680-L1702)
- [tests/frontend/RAIL.js:1-65](file://tests/frontend/RAIL.js#L1-L65)

## 核心组件

### railSectionClass——终态只染"当前那一节"

该函数的输入是单个分组对象 `{ state, open }` 加两个外部信号 `outcome`（后端落盘结果）与 `aborting`（是否正在中止）。

判定逻辑：

| 条件 | 产出终端片段 |
| --- | --- |
| `g.state !== "current"` | 空串，绝不带 `failed` / `aborted` |
| `g.state === "current"` 且 `outcome === "stopped"` | ` aborted` |
| `g.state === "current"` 且 `outcome === "failed"` | ` failed` |
| `g.state === "current"` 且非 stopped/failed，但 `aborting === true` | ` aborting` |
| `g.state === "current"` 且以上都不是 | 空串（仅 `rail-step current open/closed`） |

最终拼接为 `` `rail-step ${g.state}${g.open ? " open" : " closed"}${terminal}` ``。关键护栏语义：**只有 `state === "current"` 的那一节才可能携带失败/中止标记**，已完成的 `done` 和未来的 `pending` 绝不会被染红。这直接回应了文档目标中"已完成的绝不能跟着染红，还没走到的也不能染红"的要求。此外 `stopped` 输出的是 `aborted` 态（而非 `stopped`），`aborting` 只在未出终态时生效。

**小节来源**
- [static/app.js:3903-3909](file://static/app.js#L3903-L3909)
- [tests/frontend/RAIL.js:20-33](file://tests/frontend/RAIL.js#L20-L33)

### railMarkText——单色字符记号

记号不是 emoji，而是单色 Unicode 字符，与"状态镜"符号保持一致：

| `state` | `outcome` / `aborting` | 产出 |
| --- | --- | --- |
| `done` | 任意 | `✓`（成功） |
| `current` | `stopped` | `■` |
| `current` | `failed` | `✕` |
| `current` | `aborting === true` | `●` |
| `current` | 正常进行中 | `▸` |
| `pending` | 任意 | `·`（一个点） |

两条重要分支：`pending + failed` 仍返回 `·`（它只是没跑到，不代表失败）；`done + failed` 仍返回 `✓`（走完成的那节失败时仍是成功）。

**小节来源**
- [static/app.js:3911-3918](file://static/app.js#L3911-L3918)
- [tests/frontend/RAIL.js:35-45](file://tests/frontend/RAIL.js#L35-L45)

### railHeadSpec——头部控件形状

| 条件 | 返回对象 |
| --- | --- |
| `!g.expandable` | `{ tag: "div", className: "rail-step-head static", ariaExpanded: null, title: g.label }` |
| 可展开 | `{ tag: "button", className: "rail-step-head", ariaExpanded, title }` |

其中 `ariaExpanded` 取 `g.open ? "true" : "false"`；`title` 在有产物时用 `${g.artifacts} 个产物` 形式写明数量，否则用通用提示 `"点击展开 / 收起这一节"`。不可展开时 `ariaExpanded` 为 `null`，由调用方跳过设置。

**小节来源**
- [static/app.js:3920-3930](file://static/app.js#L3920-L3930)
- [tests/frontend/RAIL.js:47-60](file://tests/frontend/RAIL.js#L47-L60)

### railStepNumText——步号展示

- `g.step >= 0`：输出 `String(g.step + 1)`（DOM 里的 0 基步号转为对人类的 1 基）。
- `g.step === -1`：输出空串（"准备阶段"那节没有步号）。

**小节来源**
- [static/app.js:3932-3934](file://static/app.js#L3932-L3934)
- [tests/frontend/RAIL.js:62-65](file://tests/frontend/RAIL.js#L62-L65)

### renderRailSteps——整栏重建并消费上述纯函数

`renderRailSteps(groups, host, flow)` 是这四个纯函数的消费侧：从 `flow` 取出 `outcome` 与 `aborting`，逐条创建 `<section>`，通过 `dataset.step` 保存索引以便重建时找回滚动位置；头部标签、记号、步号、名称、产物徽章依次拼装，随后遍历 `g.items`，按 `kind === "artifact"` 或 `"input"` 分别调用 `railArtifactLine` / `railInputLine` 插入行。

特别设计：每次事件都**整栏重建**（`host.textContent = ""`），因此会先记录每个可见 body 的 scrollTop 与 scrollHeight，重建后恢复；若用户一直贴底跟随（未手动上翻），重建后会重新跳到底部。这保证了"用户往上翻过就停在原地，一直跟读的才继续贴底"的体验。

**小节来源**
- [static/app.js:3936-3995](file://static/app.js#L3936-L3995)

## 架构总览

```mermaid
sequenceDiagram
    participant Task as "任务运行 (taskPlan)"
    participant Render as "renderRail()"
    participant Group as "groupRailItems(...)"
    participant Steps as "renderRailSteps(...)"
    participant Pure as "railSectionClass / railMarkText / railHeadSpec / railStepNumText"

    Task->>Render: outcome / aborting / effectiveAt
    Render->>Group: {current, toggled, meta, outcome}
    Group-->>Render: groups[]
    Render->>Steps: flow={outcome, aborting, effectiveAt}
    Steps->>Pure: railSectionClass(group, outcome, aborting)
    Steps->>Pure: railHeadSpec(group)
    Steps->>Pure: railMarkText(group, outcome, aborting)
    Steps->>Pure: railStepNumText(group)
    Steps-->>Render: 完整的 section DOM
    Render->>Render: 恢复 scrollTop / 若贴底则滚动到底
```

**图表来源**
- [static/app.js:1680-1702](file://static/app.js#L1680-L1702)
- [static/app.js:3936-3995](file://static/app.js#L3936-L3995)
- [static/app.js:3903-3934](file://static/app.js#L3903-L3934)

## 详细组件分析

### railItems 数据结构

`railItems` 是一个平铺数组，元素有两种形态：

- **artifact（产物）**：由 `normalizeRailItem(r, terminal)` 归一化，字段包括 `kind = "artifact"`、`step`、`step_label`、`filename`、`url`、`label`、`size_bytes`、`size`。
- **input（参数表单条目）**：由 `pushRailInput(ev)` 推入，字段包括 `kind = "input"`、`cp`、`step`、`mode`、`prompt`、`fields`、`guide`、`multiGuide`、`labels`、`resolved`、`values`、`content`；历史回放时额外设 `dead = true`（已结束任务不再给"填写参数"按钮）。

`legacyRailItems` 处理老会话无 rail 时的降级回退。

**小节来源**
- [static/app.js:38](file://static/app.js#L38)
- [static/app.js:1725-1760](file://static/app.js#L1725-L1760)
- [static/app.js:1800-1840](file://static/app.js#L1800-L1840)

### railToggled 折叠态的更新时序

`railToggled` 是 key → 布尔字典，保存每节的展开/收起。它由 `resetRail()` 在任务重置时清空，并在切换任务/会话时随 `renderRail()` 一起重新求值。`openCheckpointForm(item)` 等入口统一通过 `cp`（检查点编号）定位某条 input 条目；当找不到 cp 时退回到"最后一条尚未应答的表单"，因为同一时刻只有一个检查点在等，这个回退是确定性而非猜测。`markRailInputResolved(cp, value, content)` 把找到项标记为 `resolved` 并写入值与内容，然后重新渲染。

折叠态的按键路径落在 `renderRailSteps` 之后（同文件 `6114` 行处对 `railToggled[key]` 做 `!wasOpen` 翻转），即每次重建后由外层逻辑根据点击事件刷新该键的值。

**小节来源**
- [static/app.js:1696-1702](file://static/app.js#L1696-L1702)
- [static/app.js:1712-1745](file://static/app.js#L1712-L1745)
- [static/app.js:1760-1815](file://static/app.js#L1760-L1815)

### 状态镜符号与右栏记号的对应关系

| 状态镜符号 | 含义 | 右栏 `railMarkText` 输出 | 说明 |
| --- | --- | --- | --- |
| `●` | 中止请求中（尚未停） | `●`（`current` + `aborting`） | 还在中止过程中 |
| `▸` | 当前正在执行 | `▸`（`current` + 正常） | 正常进行 |
| `✓` | 已完成 | `✓`（`done`） | 无论后续失败仍为成功 |
| `✕` | 失败 | `✕`（`current` + `failed`） | 仅给"当前那一节" |
| `·` | 未走到 | `·`（`pending`） | 即使后端报 failed 也保持 `·` |

注意：`●` 与右栏记号 `●` 完全一致（中止中），而"停止"态在记号上用 `■` 表达，在容器类名上表达为 `aborted`。两者属于不同维度——`■` 是视觉记号，`aborted` 是语义类名。

**小节来源**
- [static/app.js:3911-3918](file://static/app.js#L3911-L3918)
- [static/app.js:3903-3909](file://static/app.js#L3903-L3909)

### 算法流程：railMarkText

```mermaid
flowchart TD
    Start(["railMarkText(g, outcome, aborting)"]) --> CheckDone{"g.state == 'done'?"}
    CheckDone -->|是| ReturnTick["返回 '✓'"]
    CheckDone -->|否| CheckCurrent{"g.state == 'current'?"}
    CheckCurrent -->|否| ReturnDot["返回 '·' （pending）"]
    CheckCurrent -->|是| CheckStopped{"outcome == 'stopped'?"}
    CheckStopped -->|是| ReturnSquare["返回 '■'"]
    CheckStopped -->|否| CheckFailed{"outcome == 'failed'?"}
    CheckFailed -->|是| ReturnX["返回 '✕'"]
    CheckFailed -->|否| CheckAborting{"aborting ?"}
    CheckAborting -->|是| ReturnBullet["返回 '●'"]
    CheckAborting -->|否| ReturnArrow["返回 '▸'"]
    ReturnTick --> End(["结束"])
    ReturnDot --> End
    ReturnSquare --> End
    ReturnX --> End
    ReturnBullet --> End
    ReturnArrow --> End
```

**图表来源**
- [static/app.js:3911-3918](file://static/app.js#L3911-L3918)

### 算法流程：railSectionClass

```mermaid
flowchart TD
    Start(["railSectionClass(g, outcome, aborting)"]) --> IsCur{"g.state == 'current'?"}
    IsCur -->|否| NoTerminal["terminal = ''"]
    IsCur -->|是| CheckStop{"outcome == 'stopped'?"}
    CheckStop -->|是| Aborted["terminal = ' aborted'"]
    CheckStop -->|否| CheckFail{"outcome == 'failed'?"}
    CheckFail -->|是| Failed["terminal = ' failed'"]
    CheckFail -->|否| CheckAbort{"aborting ?"}
    CheckAbort -->|是| Aborting["terminal = ' aborting'"]
    CheckAbort -->|否| EmptyTerm["terminal = ''"]
    NoTerminal --> Join["拼接 class 串"]
    Aborted --> Join
    Failed --> Join
    Aborting --> Join
    EmptyTerm --> Join
    Join --> End(["返回 class 字符串"])
```

**图表来源**
- [static/app.js:3903-3909](file://static/app.js#L3903-L3909)

## 依赖关系分析

```mermaid
graph LR
    app["static/app.js"]
    tests["tests/frontend/RAIL.js"]

    app --> rail_section["railSectionClass"]
    app --> rail_mark["railMarkText"]
    app --> rail_head["railHeadSpec"]
    app --> rail_num["railStepNumText"]
    app --> rail_steps["renderRailSteps"]
    rail_steps --> rail_section
    rail_steps --> rail_mark
    rail_steps --> rail_head
    rail_steps --> rail_num

    tests --> rail_section
    tests --> rail_mark
    tests --> rail_head
    tests --> rail_num

    app --> rail_items["railItems"]
    app --> rail_toggled["railToggled"]
    app --> group_fn["groupRailItems"]
    app --> normalize["normalizeRailItem"]
```

**图表来源**
- [static/app.js:38-39](file://static/app.js#L38-L39)
- [static/app.js:1680-1702](file://static/app.js#L1680-L1702)
- [static/app.js:3903-3995](file://static/app.js#L3903-L3995)
- [tests/frontend/RAIL.js:20-65](file://tests/frontend/RAIL.js#L20-L65)

**小节来源**
- [static/app.js:38-39](file://static/app.js#L38-L39)
- [static/app.js:1680-1702](file://static/app.js#L1680-L1702)
- [tests/frontend/RAIL.js:20-65](file://tests/frontend/RAIL.js#L20-L65)

## 性能考量

- **整栏重建的成本控制**：每次事件都会清空宿主再重建全部 `<section>`，因此必须预先缓存每个可见 body 的 scrollTop/scrollHeight，避免用户在翻页时视图被弹回顶部。这是 `renderRailSteps` 首段的核心开销所在，但代价是保证视觉正确性（规则在 DOM 上可见，便于回归）。
- **纯判断外置**：`railSectionClass` / `railMarkText` / `railHeadSpec` / `railStepNumText` 是纯函数，可在 Node 环境下被 `tests/frontend/RAIL.js` 直接调用断言，无需启动浏览器。这也让每次 UI 变更能一次性覆盖这些"人眼看得出、代码改坏没人知道"的规则。
- **最小化 reflow**：`head.appendChild` 顺序虽与最终显示顺序不同（DOM 上 num 排最后，靠 CSS `order` 调整到名字前面），但避免了二次布局。
- **`textContent` 替换**：步骤名、徽章、记号都用 `textContent` 赋值，避免 XSS 与冗余解析。

[本节提供一般性指导，不引用具体源码]

## 故障排查指南

| 现象 | 可能原因 | 排查路径 |
| --- | --- | --- |
| 已完成步骤也被染红 | `railSectionClass` 错误地给非 `current` 加了 `failed` | 查看 `static/app.js:3903-3909` 的 `isCur` 分支；对照 `tests/frontend/RAIL.js:20-33` |
| 未完成步骤被染红 | `pending` 意外进入 `current` 分支 | 检查 `groupRailItems` 中 `g.state` 的计算（`step < current` → `done`，`step > current` → `pending`） |
| 停止态显示为 `stopping` 而非 `aborted` | `stopped` 分支未触发 | 确认 `outcome === "stopped"` 比较与 `railSectionClass` 输入 |
| 记号出现 emoji 而非 `✓▸■✕·` | `railMarkText` 返回值被模板替换 | 检查 `static/app.js:3911-3918`，确保 `textContent` 直写 |
| `pending+failed` 仍为 `·` 被误认为 bug | 实际为预期行为 | 见 `tests/frontend/RAIL.js:41-43` 注释："它没失败，是没跑到" |
| 点击头部无法切换折叠 | `expandable` 为 `false` 或未传 `open` | 检查 `railHeadSpec` 与外层传入的 `expandable` |
| 标题不显示产物数 | `artifacts` 为空/缺失 | 检查 `railHeadSpec` 的 title 拼接分支 |
| 步骤号错位 | `step` 传 `-1` 之外的负数 | `railStepNumText` 只对 `>= 0` 加 1，负数为空 |
| 输入表单点不开 | `findRailInput` 未命中任何 item | 确认 `cp` 是否匹配，或回退到"最后一条未应答表单"逻辑 |

**小节来源**
- [static/app.js:3903-3934](file://static/app.js#L3903-L3934)
- [static/app.js:1712-1745](file://static/app.js#L1712-L1745)
- [tests/frontend/RAIL.js:20-65](file://tests/frontend/RAIL.js#L20-L65)

## 结论

RAIL 右栏清单栏通过四个纯判断函数 (`railSectionClass`、`railMarkText`、`railHeadSpec`、`railStepNumText`) 将"终态只染当前一节""单色记号""头部形状""步号转换"四条易错规则从建 DOM 的循环中彻底抽离，并由 `tests/frontend/RAIL.js` 直接断言。`railItems` 承载 artifact/input 两种条目，`railToggled` 以 key→布尔的形式维护每节折叠态。状态镜符号 `● ▸ ✓ ✕ ·` 与右栏记号一一对应，而 `stopped` 与 `aborted`、`aborting` 则分别在"视觉记号"与"语义类名"两个维度上体现中止态。整栏重建 + 滚动位置缓存的组合，既保证了规则的可回归性，也维持了"跟随阅读"的体验连续性。

[本节总结全文，不引用具体源码]