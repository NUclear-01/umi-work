# QCARD —— 提问卡

<cite>
**本文档引用的文件**
- [static/app.js](file://static/app.js)
- [tests/frontend/QCARD.js](file://tests/frontend/QCARD.js)
- [docs/static-inventory.json](file://docs/static-inventory.json)
</cite>

## 目录

1. [引言](#引言)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能考量](#性能考量)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)

## 引言

「提问卡」(QCard) 是前端界面的一个半模态交互区块：它不盖住整屏，而是紧贴主输入框上方，把“需要用户回答”的选项、自定义文本框与辅助按钮集中呈现。它由四个构造器组成——`taskQCardHead()`（卡头）、`taskQCardOptionRow(option, index)`（选项行）、`taskQCardCustomRow()`（自定义作答行）与 `taskQCardFoot()`（卡脚）。这四个构造器全部在 `static/app.js` 中定义，由 `renderTaskQuestionCard()` 组装后挂载到宿主元素 `taskQuestionHost`；测试用例集中在 `tests/frontend/QCARD.js`，通过 DOM 子树查找断言每个子树的约定不变。

本章节面向两类读者：希望理解卡片各子节点语义的前端开发者，以及希望确认界面可读性/无障碍性的非技术读者。所有约定均以源码实现为准。

## 项目结构

提问卡相关代码集中在两条路径：

- 实现侧：`static/app.js` 中的四个 `taskQCard*` 构造器及其调度函数；
- 验证侧：`tests/frontend/QCARD.js` 中的行为断言。

此外 `docs/static-inventory.json` 记录这四个构造器的公开命名清单，用于静态资产盘点与契约校验。

```mermaid
graph TB
    subgraph "实现 (static/app.js)"
        HEAD["taskQCardHead()"]
        ROW["taskQCardOptionRow(option, index)"]
        CUSTOM["taskQCardCustomRow()"]
        FOOT["taskQCardFoot()"]
        ASSEMBLE["renderTaskQuestionCard()"]
        HOST["确保宿主 taskQuestionHost"]
    end
    subgraph "验证 (tests/frontend/QCARD.js)"
        ASSERT["子树类名 / 文案 / 监听器断言"]
    end
    ASSEMBLE --> HOST
    ASSEMBLE --> HEAD
    ASSEMBLE --> ROW
    ASSEMBLE --> CUSTOM
    ASSEMBLE --> FOOT
    ASSERT --> HEAD
    ASSERT --> ROW
    ASSERT --> CUSTOM
    ASSERT --> FOOT
```

**图表来源**
- [static/app.js:2287-2440](file://static/app.js#L2287-L2440)
- [tests/frontend/QCARD.js:1-63](file://tests/frontend/QCARD.js#L1-L63)

**章节来源**
- [static/app.js:2287-2440](file://static/app.js#L2287-L2440)
- [tests/frontend/QCARD.js:1-63](file://tests/frontend/QCARD.js#L1-L63)

## 核心组件

| 组件 | 构造器 | 返回类型 | 职责 |
| --- | --- | --- | --- |
| 卡头 | `taskQCardHead()` | `HTMLHeaderElement` | 渲染标题区“需要你的回答”与收起按钮 |
| 选项行 | `taskQCardOptionRow(option, index)` | `HTMLButtonElement` | 渲染一行可单选的回答项 |
| 自定义作答 | `taskQCardCustomRow()` | `{ customRow, custom }` | 渲染独立文本输入行 |
| 卡脚 | `taskQCardFoot()` | `HTMLFooterElement` | 渲染跳过/停止两个辅助按钮与提示行 |

四个构造器均无副作用（除内部添加事件监听器），可被多次调用而不污染状态，这正是测试能够直接调用它们做切片校验的基础。

**章节来源**
- [static/app.js:2338-2440](file://static/app.js#L2338-L2440)
- [tests/frontend/QCARD.js:16-54](file://tests/frontend/QCARD.js#L16-L54)

## 架构总览

```mermaid
flowchart TD
    Start(["renderTaskQuestionCard(prompt, options, skill)"])
    CheckHost["ensureQuestionCardHost()<br/>定位 taskQuestionHost"]
    Clear["清空宿主 / 去隐藏"]
    Section["创建 section.task-qcard<br/>role=group, aria-label=任务需要你的回答"]
    Head["append child: taskQCardHead()"]
    Title["创建 title 行并 renderMarkdown(prompt)"]
    Options["遍历 options:<br/>taskQCardOptionRow(opt, i)"]
    Custom["customPart = taskQCardCustomRow()<br/>append customRow"]
    Foot["append child: taskQCardFoot()"]
    HostAppend["host.appendChild(card)"]
    Focus["聚焦 custom.input"]
    Scroll["scrollBottom(true)"]

    Start --> CheckHost
    CheckHost --> Clear
    Clear --> Section
    Section --> Head
    Head --> Title
    Title --> Options
    Options --> Custom
    Custom --> Foot
    Foot --> HostAppend
    HostAppend --> Focus
    Focus --> Scroll
```

**图表来源**
- [static/app.js:2300-2333](file://static/app.js#L2300-L2333)

**章节来源**
- [static/app.js:2300-2333](file://static/app.js#L2300-L2333)

## 详细组件分析

### 卡头：`taskQCardHead()`

卡头是一个 `<header>` 元素，类名为 `task-qcard-head`，包含两件事：

- **肩章文案**：一个 `div.task-qcard-eyebrow`，其 `textContent` 固定为“需要你的回答”，向读屏用户明确这是一条“等待人类回答”的状态行。
- **收起按钮**：一个 `button.task-qcard-fold`，文案为“收起”，且显式设置 `type="button"`。这一步非常重要——`<button>` 在不指定 `type` 时会被浏览器视为表单提交按钮，从而在 `form` 内意外提交表单。按钮同时设置了 `title` 说明“先收起这张卡（问还在，对话列里点一下就能拿回来）”，并把 `click` 监听器挂到 `collapseQuestionCard()`。

`collapseQuestionCard()` 仅给宿主加 `collapsed` 类并显示“还有一问没答”的小气泡，不会丢失问题本身，因此用户可随时用气泡重新展开卡片。

**章节来源**
- [static/app.js:2338-2355](file://static/app.js#L2338-L2355)
- [static/app.js:2471-2479](file://static/app.js#L2471-L2479)
- [static/app.js:2460-2465](file://static/app.js#L2460-L2465)

### 选项行：`taskQCardOptionRow(option, index)`

选项行是一行可选的“单选”按钮，类名 `task-qcard-option`，并通过 `role="radio"` 与 `aria-checked="false"` 让读屏软件识别为一组单选控件（`answerQuestionCard()` 会统一禁用全卡按钮，完成状态回写）。

- **序号**：`span.task-qcard-num` 显示 `i + 1`，即按传入的位置 1 基编号，让人可以直接对照“第几项”。
- **标签优先于 value**：标签取自 `option.label`；若 `label` 不存在则回退到 `option.value`；两者都没有则为空串。这保证了即使 `value` 为空，也有一条可见行。
- **说明字段是 `description`**：说明文字来自 `option.description`，**不是** `desc`、`hint` 等别名。当 `description` 为空或假值时，根本不会创建 `span.task-qcard-desc`，避免出现空行。
- **点击即前进**：行上挂了 `click` 监听器，点击后调用 `answerQuestionCard(opt.value, { option: true })`，把当前 `opt.value` 作为答案交出去。

```mermaid
classDiagram
    class OptionRow {
        +string className "task-qcard-option"
        +string role "radio"
        +string ariaChecked "false"
        +number index
        +string label
        +string description
        +clickHandler()
    }
    class Subtree {
        +num "task-qcard-num"
        +copy "task-qcard-copy"
        +line "task-qcard-line"
        +label "task-qcard-label"
        +desc "task-qcard-desc" optional
    }
    OptionRow --> Subtree : "拥有"
```

**图表来源**
- [static/app.js:2356-2388](file://static/app.js#L2356-L2388)

**章节来源**
- [static/app.js:2356-2388](file://static/app.js#L2356-L2388)
- [tests/frontend/QCARD.js:25-41](file://tests/frontend/QCARD.js#L25-L41)

### 自定义作答：`taskQCardCustomRow()`

自定义作答区域是一个**独立的行**，而不是嵌入在某个选项内部，这一点在文档注释中被刻意强调。它返回一个对象 `{ customRow, custom }`，调用方需分别 `appendChild`。

- **容器行**：`div.customRow` 类名为 `task-qcard-custom`，并在其内部放置编辑图标（`span.task-qcard-num task-qcard-num-edit`，`aria-hidden=true`）。
- **文本框**：`input.custom`，`type="text"`，类名 `task-qcard-input`，`placeholder` 固定为“输入你的答案”，`autocomplete="off"` 避免浏览器自动填充历史答案干扰。
- **行包裹约定**：外部必须存在 `task-qcard-input` 这一层包裹（测试以 `has(part.customRow, "task-qcard-input")` 断言），这是样式对齐与布局的关键。
- **监听器**：
  - `input` 变更：根据内容是否为空，在 `customRow` 上切换 `active` 类，使行高亮反馈；
  - `keydown` 回车：仅在 `Enter` 且未按住 `Shift` 时 `preventDefault`，把 trim 后的值交给 `answerQuestionCard(t, { custom: true })`；若内容为空，不做回答，仅重新 focus 回输入框，避免误触发空回答。

```mermaid
flowchart TD
    KeyDown(["用户 keydown Enter"])
    ShiftCheck{"按住 Shift ?"}
    Prevent["preventDefault()"]
    Trim["trim(value)"]
    HasValue{"有内容?"}
    Submit["answerQuestionCard(text, { custom: true })"]
    Refocus["focus() 回输入框"]

    KeyDown --> ShiftCheck
    ShiftCheck -->|否| Prevent
    ShiftCheck -->|是| Refocus
    Prevent --> Trim
    Trim --> HasValue
    HasValue -->|是| Submit
    HasValue -->|否| Refocus
```

**图表来源**
- [static/app.js:2389-2418](file://static/app.js#L2389-L2418)

**章节来源**
- [static/app.js:2389-2418](file://static/app.js#L2389-L2418)
- [tests/frontend/QCARD.js:44-52](file://tests/frontend/QCARD.js#L44-L52)

### 卡脚：`taskQCardFoot()`

卡脚是一个 `<footer>`（`task-qcard-foot`），恰好渲染**两个按钮**，并且都使用次要样式类 `task-qcard-skip`，目的是“不抢选项的视觉位置”——让用户的注意力仍然落在选项上。

- **跳过按钮**：`task-qcard-skip`，文案为“跳过”，title 为“跳过这一问（等于没回答）”，点击后 `answerQuestionCard("", { skip: true })` 即空回答。
- **停止按钮**：同样是 `task-qcard-skip`，文案通过 `iconLabel("i-stop", "停止这次运行")` 生成（图标走 `<use>` sprite，文案转义后拼接）。点击时先判断 `taskWaiting`，再调用 `abortTask()` 并调用 `markChoiceModalAborting()` 中止流程。
- **提示行**：`span.task-qcard-hint`，内含引导语“点一项直接作答；也可以在上面写一句要求或问题，或直接用下面输入框”。
- 两个按钮都用 `type="button"`，同样避免隐式提交表单。

```mermaid
stateDiagram-v2
    [*] --> 可见
    可见 --> 已跳过 : "点击'跳过'"
    可见 --> 进行中 : "选择选项/回车作答"
    可见 --> 中止中 : "点击'停止这次运行'"
    已跳过 --> [*]
    进行中 --> [*]
    中止中 --> [*]
```

**图表来源**
- [static/app.js:2419-2440](file://static/app.js#L2419-L2440)

**章节来源**
- [static/app.js:2419-2440](file://static/app.js#L2419-L2440)
- [tests/frontend/QCARD.js:54-62](file://tests/frontend/QCARD.js#L54-L62)

### 子树搜索工具 `_all()` / `find()` 的使用约定

在 `tests/frontend/QCARD.js` 中，测试以根节点上的 `_all()` 方法（若存在）枚举该根的子树，再以 `className` 做精确匹配：

- `has(root, cls, why)`：如果根节点的 `_all()` 结果里没有 `className` 包含 `cls` 的元素，则把失败原因记入 `__fails`。它是**断言存在性**的工具。
- `find(root, cls)`：返回第一个匹配的节点，找不到返回 `undefined`。它是**取值比对**的工具。

两者都以 `root._all ? root._all() : []` 作为兜底，这样在真实 DOM 环境（原生 Element 没有 `_all`）下也不会抛错。测试通过这一约定实现了“对任意子树切片做 CSS class 契约校验”，而无需硬编码层级深度。

```mermaid
flowchart TD
    Root["test 根节点"]
    Check["_all() 是否存在?"]
    All["root._all()"]
    Empty["[]"]
    Filter["过滤出 className 包含目标类的节点"]
    Assert{匹配成功?}
    Pass["通过"]
    Fail["写入 __fails 并标注原因"]

    Root --> Check
    Check -->|是| All
    Check -->|否| Empty
    All --> Filter
    Empty --> Filter
    Filter --> Assert
    Assert -->|是| Pass
    Assert -->|否| Fail
```

**图表来源**
- [tests/frontend/QCARD.js:1-15](file://tests/frontend/QCARD.js#L1-L15)

**章节来源**
- [tests/frontend/QCARD.js:1-15](file://tests/frontend/QCARD.js#L1-L15)

## 依赖关系分析

```mermaid
graph LR
    TASKFLOW["questionCardHost / ensureQuestionCardHost"]
    HEAD["taskQCardHead"]
    ROW["taskQCardOptionRow"]
    CUSTOM["taskQCardCustomRow"]
    FOOT["taskQCardFoot"]
    ANSWER["answerQuestionCard"]
    COLLAPSE["collapseQuestionCard"]
    LABEL["questionCardRowLabel"]
    ICON["iconLabel / iconHtml"]
    RENDER["renderTaskQuestionCard"]

    RENDER --> TASKFLOW
    RENDER --> HEAD
    RENDER --> ROW
    RENDER --> CUSTOM
    RENDER --> FOOT
    HEAD --> COLLAPSE
    ROW --> ANSWER
    ROW --> LABEL
    CUSTOM --> ANSWER
    FOOT --> ANSWER
    FOOT --> ICON
    CELL["submitTaskResponse / abortTask"] --> ANSWER
```

**图表来源**
- [static/app.js:2300-2333](file://static/app.js#L2300-L2333)
- [static/app.js:2494-2506](file://static/app.js#L2494-L2506)
- [static/app.js:2287-2292](file://static/app.js#L2287-L2292)
- [static/app.js:1933-1936](file://static/app.js#L1933-L1936)

**章节来源**
- [static/app.js:2300-2333](file://static/app.js#L2300-L2333)
- [static/app.js:2494-2506](file://static/app.js#L2494-L2506)

## 性能考量

提问卡的渲染发生在一次 `renderTaskQuestionCard()` 调用中：创建少量元素（`<header>`、`<section>`、若干 `div/span/button/input`）并一次性挂载到宿主。由于每次只处理一页内的一个问题，DOM 操作规模很小，没有递归查询，也没有频繁重排。需要关注的是：

- **事件监听器数量**：每个选项行、每行输入框和收起按钮都只挂载一次监听器，不会重复绑定；
- **关闭清理**：`closeQuestionCard()` 会把宿主置为 `hidden` + `collapsed` 并清空 `textContent`，配合 `clearQuestionChip()` 移除重开入口，避免残留引用导致的事件泄漏；
- **输入防抖**：`input` 监听只做一次 `classList.toggle`，不涉及 layout 计算；
- **无障碍属性**：`role="radio"` 与 `aria-checked` 只在初始化时设置一次，运行时不再抖动 DOM 属性。

[本节为通用性能指导，不直接分析具体文件]

## 故障排查指南

以下是最常见的“改坏了却看不见报错”的问题，均可由 `tests/frontend/QCARD.js` 的断言快速发现：

| 现象 | 可能原因 | 定位方式 |
| --- | --- | --- |
| 收起按钮在 form 内触发表单提交 | 忘记 `type="button"` | 检查 `task-qcard-fold` 的 `type` |
| 点击收起没有任何反应 | 未挂载 `click` 监听器 | 检查 `fold.listeners.click` 长度 |
| 选项没有编号 | `task-qcard-num` 未被创建 | 检查 `String(i + 1)` 赋值位置 |
| 说明文字不出现 | 用了错误的字段名（`desc` 而非 `description`） | `questionCardRowLabel` 只认 `description` |
| 选项点击不前进 | 缺少 `click` 监听 | 检查 `r0.listeners.click` 长度 |
| 自定义框被浏览器记住历史答案 | `autocomplete` 未设为 `off` | 检查 `part.custom.autocomplete` |
| 取消回车仍触发回答 | 未阻止默认行为或未判空 | 检查 `keydown` 分支 |
| 卡脚多出来第三个按钮 | 新增按钮未用 `task-qcard-skip` 或未计 2 | 断言 `btns.length === 2` |
| 提示行丢失 | 未创建 `task-qcard-hint` | 检查 `find(foot, "task-qcard-hint")` |

测试通过执行 `devtools/frontend_slice.py --run QCARD` 运行，失败信息格式为“断言名：得到 X，应为 Y”，便于直接定位。

**章节来源**
- [tests/frontend/QCARD.js:1-63](file://tests/frontend/QCARD.js#L1-L63)
- [static/app.js:2494-2506](file://static/app.js#L2494-L2506)

## 结论

提问卡通过四个纯粹、可复用的构造器把“等待人类回答”这一场景拆成清晰的四层：标题区、选项行、自定义输入、辅助动作。每一层都有明确的 class 约定（`task-qcard-*` 前缀）、无障碍约定（`role="radio"`、`aria-checked`）与监听器契约（收起、选项点击、回车、input 变更、跳过/停止）。这些约定不仅体现在源码中，也由 `tests/frontend/QCARD.js` 以“子树类名断言”的形式固化为回归防护，使后续调整难以静默破坏交互语义。

[本节为总结性内容，不直接分析具体文件]