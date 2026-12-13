# FORMFIELD —— 表单输入项

<cite>
**本文档引用的文件**
- [FORMFIELD.js](file://tests/frontend/FORMFIELD.js)
- [app.js](file://static/app.js)
- [contract.py](file://framework/contract.py)
- [GUIDE.js](file://tests/frontend/GUIDE.js)
- [QCARD.js](file://tests/frontend/QCARD.js)
- [style.css](file://static/style.css)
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
10. [附录：端到端示例](#附录端到端示例)

## 引言

`FORMFIELD` 是前端运行时中最小的“字段 → 控件”装配单元。它把后端事件（或 `task.yaml` / 任务代码）里声明的字段描述，翻译成页面里的真实 DOM 元素（`input`、`textarea`、`select`、文件上传区），并保证在引导（guide）、问答卡（qcard）、普通表单这三种不同场景下语义一致。

本文聚焦于两个纯函数：

- `fieldWidget(f, guideMode)`：**纯函数**，只产出字段控件规格对象，零 DOM 操作。它是整条规则链的可断言部分。
- `buildFormField(f, guideMode)`：**DOM 构建函数**，拿到规格后创建标签、占位符、提示、数据键（`data-key`）和交互钩子。

所有行为结论均由 `tests/frontend/FORMFIELD.js` 中的断言钉死。该测试文件的注释明确记录了每条断言对应的“真事故”，例如 `rows` 用单行 `input` 会被浏览器吃掉换行、导入回填时多行数据糊成一串；指引模式下 `select` 加空白项会把“用默认”和“改用别的类型”混成一个态；`int` 不给 `step=1` 就会允许浏览器输入小数，被后端契约再打回来。

## 项目结构定位

`FORMFIELD` 相关代码位于单文件前端主包中，职责划分非常清晰：

| 文件 | 角色 | 关键位置 |
| --- | --- | --- |
| `static/app.js` | 字段规格计算与 DOM 构建 | `fieldWidget`、`buildFormField`、`normalizeGuide`、`submitTaskForm` |
| `tests/frontend/FORMFIELD.js` | 断言所有映射规则与健壮性兜底 | 42 行，覆盖 rows / file / select / int / number / 脏输入 |
| `tests/frontend/GUIDE.js` | 断言多页向导与字段白名单行为 | 类型选择器、分组映射、显隐规则 |
| `tests/frontend/QCARD.js` | 断言问答卡的选项与交互契约 | 单选 radio、编号、自定义作答 |
| `framework/contract.py` | 后端契约，生成 `form_fields()` 字段列表 | `Record.form_fields()` |

**Section sources**
- [FORMFIELD.js:1-42](file://tests/frontend/FORMFIELD.js#L1-L42)
- [app.js:3430-3465](file://static/app.js#L3430-L3465)
- [contract.py:421-452](file://framework/contract.py#L421-L452)

## 核心组件

### `fieldWidget`：类型到控件规格的纯映射

`fieldWidget(f, guideMode)` 的入口参数为：

| 参数 | 含义 | 缺省处理 |
| --- | --- | --- |
| `f` | 字段描述对象 | `undefined` 时按 `{}` 处理 |
| `guideMode` | 是否为引导模式 | 仅影响 `select` 的空白项与选中值 |

函数内部依次判断，命中即 `return`，形成一条短路规则链。返回值是一个“控件规格”对象，供 `buildFormField` 消费。

**核心断言与实现对应表**

| 字段类型 | 返回规格 | 依据 |
| --- | --- | --- |
| `file` | `{ widget: "file" }` | `tests/frontend/FORMFIELD.js` 检查 `widget === "file"` |
| `rows` | `{ widget: "rows", tag: "textarea", rows: 4, newlineMark: " \u23ce " }` | 必须输出 `textarea`，placeholder 换行标记为 ` ⏎ ` |
| `select`（有选项） | `{ widget: "select", tag: "select", blankOption, selected }` | 见下文 |
| `number` | `{ widget: "number", tag: "input", type: "number", step: "", inputMode: "decimal" }` | `steps` 为空字符串 |
| `int` | `{ widget: "number", tag: "input", type: "number", step: "1", inputMode: "decimal" }` | `step = "1"` + `inputMode = "decimal"` |
| 其它（包括未指定） | `{ widget: "text", tag: "input", type: "text", step: "", inputMode: "text" }` | 未写 `type` 退化为文本 |

**健壮性兜底**（`tests/frontend/FORMFIELD.js` 最后两条断言）：

- `fieldWidget(undefined, false).widget` 返回 `"text"`——字段整个缺失也不抛错。
- `fieldWidget({ type: "select" }, true).widget` 返回 `"text"`——`options` 不是数组时视为空，回退为 `select` 但选项长度为 0，因此走 `select && opts.length` 分支失败后落入 `numeric` 分支的 text 路径，即 widget 为 `text`。（注意：此处实际落点是 `numeric ? "number" : "text"`，即 widget 为 `text`。）

这些兜底之所以重要，是因为字段来自后端事件，**缺键是常态**。与其在渲染期抛错中断界面，不如静默降级为可输入的文本框，让任务流程继续运行。

```mermaid
flowchart TD
    Start(["fieldWidget(f, guideMode)"]) --> F["field = f || {}"]
    F --> T["t = String(field.type || \"\")"]
    T --> O["opts = Array.isArray(field.options) ? field.options : []"]
    O --> C1{"t === \"file\"?"}
    C1 -->|是| R1["return { widget: \"file\" }"]
    C1 -->|否| C2{"t === \"rows\"?"}
    C2 -->|是| R2["return { widget: \"rows\", tag: \"textarea\", rows: 4, newlineMark: \" \\u23ce \" }"]
    C2 -->|否| C3{"t === \"select\" 且 opts.length > 0?"}
    C3 -->|是| R3["return { widget: \"select\", tag: \"select\",<br/>blankOption: !guideMode,<br/>selected: 指引模式 ? default 或首项 : \"\" }"]
    C3 -->|否| C4["numeric = t === \"number\" 或 t === \"int\""]
    C4 --> R4["return { widget: numeric?\"number\":\"text\",<br/>tag: \"input\", type: numeric?\"number\":\"text\",<br/>step: t===\"int\" ? \"1\" : \"\",<br/>inputMode: numeric ? \"decimal\" : \"text\" }"]
```

**图表来源**
- [app.js:3440-3465](file://static/app.js#L3440-L3465)

**Section sources**
- [FORMFIELD.js:10-42](file://tests/frontend/FORMFIELD.js#L10-L42)
- [app.js:3440-3465](file://static/app.js#L3440-L3465)

### `buildFormField`：把规格拼装成真实 DOM

`buildFormField(f, guideMode)` 接收同样的两个参数，负责：

1. 读取 `f.default_label || f.default` 作为给人看的“默认值” `shown`。
2. 调用 `fieldWidget(f, guideMode)` 得到规格 `w`。
3. 若 `w.widget === "file"`，转调 `buildFileField(f)` 获取隐藏输入容器与上传按钮。
4. 否则按 `w.widget` 分支：
   - **`rows`**：创建 `textarea`，设置 `rows`、`spellcheck=false`、`autocomplete="off"`，并将 placeholder 中的换行替换为 `w.newlineMark`（` ⏎ `）。
   - **`select`**：当 `w.blankOption` 为真时插入一个值为空字符串的“不选/默认”选项；再循环 `f.options` 生成每个 `<option>`，当 `o.value === w.selected` 时置 `opt.selected = true`。
   - **其它**：设置 `type`、可选的 `step`、`inputMode`、`autocomplete="off"`，placeholder 使用 `shown`。
5. 统一设置 `className = "task-form-input"` 和 `dataset.key = f.key`，并把 `value = f.value || ""` 写入控件。
6. 附加 hint 区域（拼接 `f.hint` 与 `默认 shown`）。

**提交读值约定**（`submitTaskForm`）：遍历 `fields`，通过 `box.querySelector(\`.task-form-input[data-key="${f.key}"]\`)` 取值，`String(el.value == null ? "" : el.value).trim()` 作为最终值；留空的字段会追加 `is-default` 类名，视觉标注为“用默认值”。

```mermaid
sequenceDiagram
    participant Caller as "表单构造者"
    participant BF as "buildFormField"
    participant FW as "fieldWidget"
    participant DOM as "DOM 节点"
    participant SUB as "submitTaskForm"

    Caller->>BF: buildFormField(f, guideMode)
    BF->>FW: fieldWidget(f, guideMode)
    FW-->>BF: 控件规格对象
    alt widget === "file"
        BF->>DOM: buildFileField(f) 产出生成器与隐藏 input
    else widget === "rows"
        BF->>DOM: 创建 textarea，rows/placeholder=speical
    else widget === "select"
        BF->>DOM: 创建 select + blank option + options
    else
        BF->>DOM: 创建 input（type/step/inputMode）
    end
    BF->>DOM: 写入 data-key、value、class、hint
    DOM-->>Caller: label 包裹的行节点
    SUB->>DOM: querySelector(".task-form-input[data-key]")
    DOM-->>SUB: 原始值
    SUB-->>Caller: values[key] = trimmed value
```

**图表来源**
- [app.js:3704-3760](file://static/app.js#L3704-L3760)
- [app.js:3303-3330](file://static/app.js#L3303-L3330)

**Section sources**
- [app.js:3704-3760](file://static/app.js#L3704-L3760)
- [app.js:3303-3330](file://static/app.js#L3303-L3330)

## 架构总览

`FORMFIELD` 不是孤立模块，它与 GUIDE（多页向导）和 QCARD（问答卡）共享同一份字段规范，但用途截然不同：

- **GUIDE（引导）**：由 `normalizeGuide` 做白名单过滤与规范化，再通过 `buildFormField(def, true)` 以**引导模式**渲染。它承担“带图、分页、类型分组切换”的向导体验。
- **QCARD（问答卡）**：提供 `taskQCardHead`、`taskQCardOptionRow`、`taskQCardCustomRow`、`taskQCardFoot` 等独立构造器，是“一次只问一件事”的卡片式提问。
- **FORMFIELD**：三者都被调用的最小输入单元，纯函数形式保证了 `fieldWidget` 在任何上下文中都返回相同规格。

三者的共同契约点在于：字段最终通过 `.task-form-input[data-key=...]` 这一选择器被统一读值，再由 `submitTaskResponse` 发回后端。

```mermaid
graph TB
    subgraph "后端契约"
        Contract["Record.form_fields()<br/>生成 key/label/hint/type/default/value"]
    end

    subgraph "前端规范层"
        FW["fieldWidget<br/>纯函数：类型→规格"]
        NF["normalizeGuide<br/>白名单 + 脏数据丢弃"]
    end

    subgraph "UI 呈现层"
        FF["buildFormField<br/>规格→DOM"]
        BFF["buildFileField<br/>文件上传通道"]
        GUIDE["GUIDE 向导<br/>多页 + 类型分组切换"]
        QCARD["QCARD 问答卡<br/>单选选项 + 自定义作答"]
    end

    subgraph "提交链路"
        STF["submitTaskForm<br/>按 data-key 收集值"]
        TSR["submitTaskResponse"]
    end

    Contract --> NW["form_fields()"]
    NW --> GUIDE
    NW --> QCARD
    NW --> FF
    FW --> FF
    NF --> FW
    FF --> BFF
    FF --> GUIDE
    GUIDE --> STF
    QCARD --> STF
    STF --> TSR
```

**图表来源**
- [app.js:3440-3465](file://static/app.js#L3440-L3465)
- [app.js:3620-3638](file://static/app.js#L3620-L3638)
- [app.js:3704-3760](file://static/app.js#L3704-L3760)
- [contract.py:421-452](file://framework/contract.py#L421-L452)

## 详细组件分析

### `rows` 类型：必须是 `textarea`

**问题背景**：如果 `rows` 渲染成单行 `input`，浏览器会吞掉换行符；当通过“导入 input_data.py”回填多行数值时，几行数据会糊成一串数字。

**实现契约**：

- `fieldWidget` 在 `t === "rows"` 时返回 `{ widget: "rows", tag: "textarea", rows: 4, newlineMark: " \u23ce " }`。
- `buildFormField` 在 `w.widget === "rows"` 分支中设置 `input.rows = 4`、`input.spellcheck = false`、`input.autocomplete = "off"`，并把 placeholder 中的 `\r?\n` 替换为 `newlineMark`。

**测试钉住的三条断言**：

- `rows.widget === "rows"`（走多行控件）
- `rows.tag === "textarea"`（必须是 `textarea`，不是 `input`）
- `rows.newlineMark === " \u23ce "`（placeholder 里换行要看得见）

```mermaid
flowchart TD
    A["字段 type === \"rows\""] --> B["返回 tag=textarea<br/>rows=4<br/>newlineMark=\" \\u23ce \""]
    B --> C["buildFormField 中写入：<br/>rows / spellcheck=false / autocomplete=off"]
    C --> D["placeholder 经 replace(/\\r?\\n/g, w.newlineMark)<br/>换行显示为可视标记"]
```

**图表来源**
- [app.js:3440-3465](file://static/app.js#L3440-L3465)
- [app.js:3704-3760](file://static/app.js#L3704-L3760)

**Section sources**
- [FORMFIELD.js:10-14](file://tests/frontend/FORMFIELD.js#L10-L14)
- [app.js:3445-3447](file://static/app.js#L3445-L3447)
- [app.js:3722-3727](file://static/app.js#L3722-L3727)

### `file` 类型：隐藏 input + 上传选择器

`fieldWidget` 对 `t === "file"` 直接返回 `{ widget: "file" }`——没有任何 tag/type/step 等信息，因为它的展示形态完全由 `buildFileField` 决定。

`buildFormField` 中：

- 调用 `buildFileField(f)`，取回 `holder` 和 `input` 两个节点并追加到行内。
- 隐藏的值载体带 `data-key`，提交时仍由 `submitTaskForm` 按 `data-key` 找到。根据源码注释，**文件字段的提交值固定是“会话内文件名”**，语义在这一处写死。

**Section sources**
- [FORMFIELD.js:17](file://tests/frontend/FORMFIELD.js#L17)
- [app.js:3444](file://static/app.js#L3444)
- [app.js:3715-3719](file://static/app.js#L3715-L3719)
- [app.js:3668-3669](file://static/app.js#L3668-L3669)

### `select` 类型：指引模式与普通表单的差异

这是本组件最微妙的分支。`fieldWidget` 只在 `t === "select" && opts.length` 时进入该分支；选项为空数组时整体落入 numeric/text 分支，表现为 widget 为 `text`。

**指引模式（`guideMode === true`）**：

- `blankOption = !true = false` —— **不加空白项**。
- `selected = String(default != null && default !== "" ? default : (opts[0] && opts[0].value) || "")` —— 默认值必须真的被选中；没有 default 就取第一项，保证“展示与提交值一致”。

**普通表单模式（`guideMode === false`）**：

- `blankOption = !false = true` —— **保留空项**，内容为 `(默认 X)` 或 `(不选)`，用于表达“用默认”。
- `selected = ""` —— **不预设选中**，留出空选项才等于“用默认”。

**选项为空数组**：`t === "select"` 成立但 `opts.length === 0`，跳过 select 分支，最终落到 text 分支 → widget 为 `text`。这避免了“空下拉”这种无意义的 UI。

**Section sources**
- [FORMFIELD.js:20-36](file://tests/frontend/FORMFIELD.js#L20-L36)
- [app.js:3449-3457](file://static/app.js#L3449-L3457)
- [app.js:3728-3742](file://static/app.js#L3728-L3742)

### `int` / `number` 类型：键盘与步长

- **`int`**：`step = "1"`，`inputMode = "decimal"`（弹出数字键盘），widget 为 `"number"`，HTML 的 `type` 也是 `"number"`。
- **`number`**：`step = ""`（不限制步长），同样 `inputMode = "decimal"`。

这样设计的原因是：`int` 交给浏览器做粗粒度校验（不接受小数），而是否真正强制整数由后端契约在提交时再打回来；`number` 则完全放开小数，交给后端做约束。

**未指定 `type`**：`t = String(undefined || "")` 为空字符串，既不匹配 file/rows/select/number/int，最终落在 text 分支 → widget 为 `text`、`type` 为 `text`、`inputMode` 为 `text`。

**Section sources**
- [FORMFIELD.js:38-42](file://tests/frontend/FORMFIELD.js#L38-L42)
- [app.js:3458-3465](file://static/app.js#L3458-L3465)

### 健壮性兜底：脏输入一律降级为 text

`fieldWidget` 开头的三段防御：

1. `const field = f || {};` —— `fieldWidget(undefined, ...)` 安全。
2. `const t = String(field.type || "");` —— `type` 非字符串也安全。
3. `const opts = Array.isArray(field.options) ? field.options : [];` —— `options` 不是数组时等价于空数组。

因此 `fieldWidget(undefined, false)` 返回 widget 为 `text`，`fieldWidget({ type: "select" }, true)` 返回 widget 为 `text`。这一点的存在前提是：**字段来自后端事件，缺键是常态**，前端绝不能为此抛错。

**Section sources**
- [FORMFIELD.js:40-42](file://tests/frontend/FORMFIELD.js#L40-L42)
- [app.js:3441-3443](file://static/app.js#L3441-L3443)

### 与 GUIDE / QCARD 的协作关系

| 组件 | 职责 | 与 `buildFormField` 的关系 |
| --- | --- | --- |
| `buildFormField` | 最小输入单元：单个字段的完整标签+控件 | 被 GUIDE、表单渲染、问答卡各自复用 |
| GUIDE | 多页向导：带图片、分组、类型选择器 | 通过 `normalizeGuide` 做白名单过滤后，批量 `buildFormField(f, true)` |
| QCARD | 问答卡：单选选项 + 自定义作答 | 有自己的选项行/卡头/卡脚构造器，但也复用 `.task-form-input` 样式与读值约定 |

`normalizeGuide` 的关键守卫：只有 `[“number”, “int”, “select”, “file”, “rows”].includes(f.type)` 的类型才会原样透传，其余一律被写成 `"text"`；`key` 必须是非空字符串，重复键直接丢弃，`options` 必须为数组否则为空。这与 `fieldWidget` 的兜底逻辑互相呼应，形成双重防护。

**Section sources**
- [app.js:3620-3638](file://static/app.js#L3620-L3638)
- [GUIDE.js:1-56](file://tests/frontend/GUIDE.js#L1-L56)
- [QCARD.js:1-63](file://tests/frontend/QCARD.js#L1-L63)

## 依赖关系分析

```mermaid
graph LR
    CF["contract.py<br/>Record.form_fields()"] --> FW["app.js<br/>fieldWidget"]
    CF --> BF["app.js<br/>buildFormField"]
    NW["app.js<br/>normalizeGuide"] --> FW
    NW --> BF
    TF["app.js<br/>submitTaskForm"] --> BF
    G["GUIDE 向导"] --> BF
    Q["QCARD 问答卡"] --> TF
    BF --> STF["submitTaskForm"]
    STF --> TSR["submitTaskResponse"]
    TFW["tests/frontend/FORMFIELD.js"] --> FW
```

**图表来源**
- [contract.py:421-452](file://framework/contract.py#L421-L452)
- [app.js:3440-3465](file://static/app.js#L3440-L3465)
- [app.js:3303-3330](file://static/app.js#L3303-L3330)
- [FORMFIELD.js:1-42](file://tests/frontend/FORMFIELD.js#L1-L42)

**Section sources**
- [contract.py:421-452](file://framework/contract.py#L421-L452)
- [app.js:3440-3465](file://static/app.js#L3440-L3465)

## 性能考量

- `fieldWidget` 是**零 DOM 操作的纯函数**，每次调用只做常数次属性读取与比较，时间复杂度 O(1)，空间复杂度 O(1)。这正是把它从渲染代码中拆出来的价值所在——只有纯函数才能被单元测试静态执行，无需创建真实 DOM。
- `buildFormField` 为每个字段创建一次 DOM 节点树，属于按需创建的增量渲染；`submitTaskForm` 通过一次 `querySelectorAll` 风格的选择器集合遍历取值，避免逐字段重复查询。
- `is-default` 类名仅在提交时追加到空值控件上，不影响初始渲染开销。

[本节为通用性能建议，不直接分析具体源码文件]

## 故障排查指南

| 现象 | 可能原因 | 排查方向 |
| --- | --- | --- |
| 多行导入回填变成一串数字 | 字段被错误地渲染成单行 `input` 而非 `textarea` | 检查 `fieldWidget` 对 `rows` 的判断是否命中，确认 `tag` 为 `textarea` |
| placeholder 换行不可见 | `newlineMark` 被篡改 | 检查 `fieldWidget` 的 `rows` 分支返回值 |
| 指引弹窗里 `select` 多出一行“（不选）” | 指引模式被误传 `false` | 检查所有 `buildFormField(..., true)` 调用点 |
| `select` 默认没选中 | `default` 为 `null`/`""` 或被截断 | 检查后端 `Record.form_fields()` 传入的 `default` |
| 空下拉毫无作用 | 传入了空 `options` 数组 | 期望是退化为 text，否则上游应保证至少一项 |
| `int` 能输入小数 | `step` 没有被设为 `"1"` | 检查 `fieldWidget` 的 numeric 分支 |
| 手机键盘没出数字面板 | `inputMode` 不是 `"decimal"` | 检查 numeric 分支的 `inputMode` 赋值 |
| 文件上传后提交的是本地路径 | 上传结果未写入隐藏 input 的 `value` | 检查 `buildFileField` 上传回调中对 `input.value` 的赋值 |

**Section sources**
- [FORMFIELD.js:10-42](file://tests/frontend/FORMFIELD.js#L10-L42)
- [app.js:3440-3465](file://static/app.js#L3440-L3465)
- [app.js:3668-3760](file://static/app.js#L3668-L3760)

## 结论

`fieldWidget` / `buildFormField` 是一对职责分离良好的配对：前者负责“类型到控件规格”的确定性映射，后者负责“规格到 DOM”的装配。两者都被 `tests/frontend/FORMFIELD.js` 的 42 行断言全面钉住，覆盖了五类核心类型（rows / file / select / int / number）、一种默认情况（未指定 type）、以及三类健壮性兜底（字段缺失、options 非数组、缺失 key）。

这套设计的核心思想是：**让无法验证的行为保持为纯函数**，从而可以被静态断言；同时把所有后端来源的数据（缺键、未知类型、空选项）在入口处尽早拦截，把异常收敛为可控的降级（退化为 text），保证用户界面不会因后端事件的任意性而崩溃。

[本节为总结性内容，不直接分析具体源码文件]

## 附录：端到端示例

下面给出从 `task.yaml` / 任务代码的字段定义到最终 DOM 元素的简化链路示意（以 `int` 与 `select` 为例）：

```mermaid
flowchart LR
    Yaml["task.yaml / Record.fields<br/>定义 key, label, integer 等"] --> RF["Record.form_fields()<br/>生成 spec 对象"]
    RF --> BW["fieldWidget(spec, guideMode)<br/>纯函数 → 规格对象"]
    BW --> BFD["buildFormField(spec, guideMode)<br/>创建标签 + input/textarea/select"]
    BFD --> DOM["最终 DOM 元素"]
    DOM --> SF["submitTaskForm<br/>按 data-key 收集 values"]
    SF --> BACK["后端契约校验并回写"]
```

**具体到这一步的细节**：

1. 后端 `Record.form_fields()` 为 `integer` 字段写出 `type: "int"`，为有选项的字段写出 `type: "select"` 并附带 `options[]`；`default` 由契约自身决定。
2. 前端 `fieldWidget` 把 `int` 翻译为 `{ widget: "number", step: "1", inputMode: "decimal" }`，把 `select` 翻译为 `{ widget: "select", tag: "select", blankOption, selected }`。
3. `buildFormField` 据此创建 `<input type="number" step="1" inputmode="decimal">` 或 `<select>`（指引模式下含 `selected` 的实际值，普通模式下含空选项表示“用默认”）。
4. 每个控件都带有 `class="task-form-input"` 与 `dataset.key`，`submitTaskForm` 据此按 `key` 收齐 `values` 对象并提交。

**图表来源**
- [contract.py:421-452](file://framework/contract.py#L421-L452)
- [app.js:3440-3465](file://static/app.js#L3440-L3465)
- [app.js:3704-3760](file://static/app.js#L3704-L3760)
- [app.js:3303-3330](file://static/app.js#L3303-L3330)