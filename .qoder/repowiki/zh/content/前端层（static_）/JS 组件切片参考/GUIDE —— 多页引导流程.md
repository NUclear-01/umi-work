# GUIDE —— 多页引导流程

<cite>
**本文档引用的文件**   
- [app.js](file://static/app.js)
- [GUIDE.js](file://tests/frontend/GUIDE.js)
</cite>

## 目录
1. [引言](#引言)
2. [项目结构定位](#项目结构定位)
3. [核心组件：四个引导算法函数](#核心组件四个引导算法函数)
4. [架构总览](#架构总览)
5. [详细实现分析](#详细实现分析)
6. [依赖关系分析](#依赖关系分析)
7. [配置示例：含 image_fields_map 的 flow step](#配置示例含-image_fields_map-的-flow-step)
8. [性能与健壮性](#性能与健壮性)
9. [故障排查](#故障排查)
10. [结论](#结论)

## 引言

`multi_guide` 是引导交互的一种强化形态：它把“单页 guide”拆成多页，所有页面一次性渲染进表单，再用页签和上一页、下一页按钮浏览，最终统一提交。这一模式对前端的四项核心要求是：**路径必须安全拼接**、**选择器必须有可计算的默认值**、**按图行分组不能丢下标信息**、**行的可见性不能崩溃也不应误显**。

四个函数共同组成这套机制的核心约定：

| 函数 | 职责 | 失败时的行为 |
|---|---|---|
| `guideImageSrc(stageId, imageName)` | 生成 `/guide_img/<会话 id>/<图名>` 链接 | 缺参退化为合法空 URL |
| `guideToggleDefaults(fields)` | 从字段表抽“类型选择器”及其默认档 | 空/脏入参返回 `{}` |
| `groupGuideMappings(imageFieldsMap)` | 按下标重建分组映射 | 无图或脏行直接跳过/当普通行处理 |
| `guideRowVisible(mapping, toggles)` | 计算某行是否显示 | `null` mapping 视为真 |

测试文件集中断言了这四条契约，任何一处解释错误都不会抛异常，而是表现为“图片配错、字段被藏”，因此这份文档也承担“契约说明书”的职责。

## 项目结构定位

`multi_guide` 的生命周期集中在前端脚本中：服务端通过 `checkpoint` 事件把 `mode`、`options`、`fields` 以及 `guide` / `multi_guide` 描述一并推送，前端在 `onCheckpointEvent` 中识别两条分支，再进入弹窗、翻页与统一提交的流程。

```mermaid
flowchart TD
    Server["服务端 checkpoint 事件"] --> OnCp["onCheckpointEvent<br/>解析 mode、guide、multi_guide"]
    OnCp --> ModeJudge{"mode == "form" / "guide" / "multi_guide" ?"}
    ModeJudge --> GuideMode["mode = guide<br/>单页引导"]
    ModeJudge --> MultiMode["mode = multi_guide<br/>多页引导弹窗"]
    GuideMode --> SingleRender["renderGuidePageBody<br/>image_fields_map → images → fields"]
    MultiMode --> OpenModal["openTaskMultiGuideModal"]
    OpenModal --> RenderAllPages["逐页 renderGuidePageBody<br/>data-page + CSS 切换"]
    RenderAllPages --> Pager["createGuidePager<br/>页签与上下页"]
    Pager --> Submit["wireGuideSubmit<br/>收集 allFields 统一提交"]
```

**图表来源**
- [app.js:1567-1579](file://static/app.js#L1567-L1579)
- [app.js:1753-1762](file://static/app.js#L1753-L1762)
- [app.js:2509-2512](file://static/app.js#L2509-L2512)
- [app.js:2738-2810](file://static/app.js#L2738-L2810)

`mode=choice`、`mode=ask_number`、`mode=ask_form` 与引导分支的差别在于它们根本不进入引导渲染链路：

- `mode=choice` 走选项面板；
- `mode=ask_number` 走数字输入；
- `mode=ask_form` 由字段数决定是否为常规表单，而引导逻辑只看 `ev.guide` 和 `ev.multi_guide` 是否存在且结构完整。

判断入口集中在 `checkpointInputKind` 的入参对象中：`guide` 为真则走带图的表单，`multi_guide` 同理。若都不成立，引导渲染会在更早的判断处短路。

```mermaid
flowchart TD
    Start["检查点到达"] --> Kind["checkpointInputKind({ mode, options, fields, guide, multi_guide })"]
    Kind --> IsFree{"是否为 free 输入？"}
    IsFree -->|"是"| Free["解锁自由输入框"]
    IsFree -->|"否"| IsForm{"是否为 form 输入？"}
    IsForm -->|"是"| FormPath["表单通道（可能仍带 guide/multi_guide）"]
    IsForm -->|"否"| OtherPath["引导/其他通道<br/>mode 不是 form/guide/multi_guide 直接返回"]
    FormPath --> Branch{"有 guide 还是 multi_guide？"}
    Branch -->|"只有 guide"| GuideBranch["mode = guide"]
    Branch -->|"同时存在 multi_guide"| MultiBranch["mode = multi_guide"]
```

**图表来源**
- [app.js:1567-1579](file://static/app.js#L1567-L1579)
- [app.js:1579-1586](file://static/app.js#L1579-L1586)
- [app.js:1753-1762](file://static/app.js#L1753-L1762)

`mode="guide"` 与 `mode="multi_guide"` 的两条分支最终都汇聚到 `renderGuidePageBody` 与 `renderGuideMapLayout`，区别只是前者只渲染一页数据流，后者先把全部 `pages` 渲染完成再由分页器控制可见性。

**章节来源**
- [app.js:1567-1586](file://static/app.js#L1567-L1586)
- [app.js:1743-1762](file://static/app.js#L1743-L1762)
- [app.js:2509-2512](file://static/app.js#L2509-L2512)
- [app.js:2738-2810](file://static/app.js#L2738-L2810)

## 核心组件：四个引导算法函数

### guideImageSrc(stageId, imageName)

该函数负责把会话 id 和任务作者提供的图名拼成稳定 URL。两段都要经过转义：

- 空格必须编码，否则浏览器会把路径切成子段；
- `/` 必须编码，防止拼出跨目录引用；
- `../` 这类片段同样需要整体转义，而不是放行其语义；
- 任一段缺省都应返回合法 URL，最多只是一张加载失败的图，不中断后续字段。

默认回退为 `/guide_img//`，这保证模板变量始终能展开、不会留下未转义斜杠。

**章节来源**
- [GUIDE.js:17-23](file://tests/frontend/GUIDE.js#L17-L23)
- [app.js:2866-2872](file://static/app.js#L2866-L2872)

### guideToggleDefaults(fields)

这个函数回答“当前每个组应该选哪个档”。遍历输入字段表时只做一件事：只要字段携带 `group_toggle`，就把“组名 → 档位值”写入结果表，取值为 `f.default || "type1"`。

含义很明确：

| 入参字段 | 结果表中的项 |
|---|---|
{ key: "t1", group_toggle: "side", default: "fore" } | side: fore |
| { key: "t2", group_toggle: "stern" } | stern: type1 |
| 没有 `group_toggle` | 不写入 |
| 条目为空、不为对象 | 跳过 |
| 整个入参为空或 `undefined` | 返回 `{}` |

这意味着选择器是“显式声明才有默认值”，普通文本、数字、多选等字段不会污染档位表。

**章节来源**
- [GUIDE.js:26-35](file://tests/frontend/GUIDE.js#L26-L35)
- [app.js:2872-2881](file://static/app.js#L2872-L2881)

### groupGuideMappings(imageFieldsMap)

这是下标约定的核心。给定 `image_fields_map` 数组后，函数返回两件事：

1. `typeGroups`：键为 `type_group`，值为该组内的**原数组下标**；
2. `regularMappings`：不含 `type_group` 的行索引。

之所以保留下标而不是复制 mapping，是因为后续更新可见性时需要从原始映射表中取出 `type_value`，再通过 DOM 上的 `data-type-value` 匹配对应行。这样既节省一次拷贝，又避免新构造的对象和原始数据脱节。

同组顺序等于原表出现顺序；没有组的项进入 `regularMappings`，不参与分组显示逻辑，始终参与渲染。

**章节来源**
- [GUIDE.js:38-51](file://tests/frontend/GUIDE.js#L38-L51)
- [app.js:2881-2899](file://static/app.js#L2881-L2899)

### guideRowVisible(mapping, toggles)

显隐规则用一句话概括：

- `mapping` 为空：视为显示；
- 没 `type_group`：总是显示；
- 有 `type_group`：比较 `mapping.type_value` 与“当前选中档”；
- “当前选中档”先取用户已改动的档，取不到就回退 `type1`。

关键边界是“默认档被改走后，默认档行也要被隐藏”。因为选择表的默认值是 `type1`，但一旦用户选了别的值，`toggleValues[type_group]` 就被覆盖成那个新值，此时 `type1` 映射自然不再命中，从而被隐藏。

```mermaid
flowchart TD
    Entry(["guideRowVisible(mapping, toggles)"]) --> NullCheck{"mapping 是否为空？"}
    NullCheck -->|"是"| ShowTrue["返回 true"]
    NullCheck -->|"否"| GroupCheck{"是否有 type_group？"}
    GroupCheck -->|"否"| ShowTrue
    GroupCheck -->|"是"| ResolveSelected["解析当前档：<br/>toggles[type_group] 或 'type1'"]
    ResolveSelected --> Compare{"mapping.type_value === selected ?"}
    Compare -->|"是"| ShowTrue
    Compare -->|"否"| Hide["返回 false"]
```

**图表来源**
- [app.js:2899-2907](file://static/app.js#L2899-L2907)

**章节来源**
- [GUIDE.js:53-56](file://tests/frontend/GUIDE.js#L53-L56)
- [app.js:2899-2907](file://static/app.js#L2899-L2907)

## 架构总览

四函数形成清晰的上下游关系：外层先收集选择器并建立默认档位，再把映射按组拆分，渲染完 DOM 后依据分组下的原下标取值进行可见性判定，最后把两个数据源绑起来。

```mermaid
graph TB
    Fields["pageFields"] --> Defaults["guideToggleDefaults()"]
    Defaults --> Toggles["toggleValues"]
    Mapping["image_fields_map"] --> Grouping["groupGuideMappings()"]
    Grouping --> TypeGroups["typeGroups：组名→下标数组"]
    Grouping --> Regular["regularMappings：未分组下标"]
    TypeGroups --> Renderer["renderGuideImageRow"]
    Regular --> Renderer
    Renderer --> RowEl[".task-guide-image-row"]
    Toggles --> Visible["guideRowVisible(mapping, toggleValues)"]
    Visible --> Style["设置 display"]
```

**图表来源**
- [app.js:2972-3010](file://static/app.js#L2972-L3010)
- [app.js:2980-3000](file://static/app.js#L2980-L3000)

## 详细实现分析

### 生命周期阶段拆解

#### 阶段一：检查点到来

服务端发送 `mode`、`options`、`fields` 及可选的 `guide` / `multi_guide`。前端立即区分三种用途：

- `guide` 只在 `mode === "guide"` 且 `ev.guide.fields` 存在并非空时启用；
- `multi_guide` 只在 `mode === "multi_guide"` 且 `ev.multi_guide.pages` 是有效数组时启用；
- 其余情况按 `form`、自由输入或其他输入模式处理。

这一步决定了后面走哪条渲染管道，也是 `mode=choice`、`mode=ask_number`、`mode=ask_form` 与引导流程的真正分界点。

**章节来源**
- [app.js:1567-1579](file://static/app.js#L1567-L1579)

#### 阶段二：进入引导渲染

对于 `mode="guide"`，引导内容直接挂载在当前步骤上；  
对于 `mode="multi_guide"`，先进入 `openTaskMultiGuideModal`，把所有页面的字段放进同一个表单容器，并用 `data-page` 标记页码。

每一页都调用 `normalizeGuide` 取得统一结构，再交给 `renderGuidePageBody`，内部按以下优先级选路：

1. `image_fields_map` 有效时走新布局；
2. 其次 `norm.images` 有内容时走旧左右布局；
3. 两者都没有时直接渲染字段列表。

**章节来源**
- [app.js:2972-3070](file://static/app.js#L2972-L3070)
- [app.js:2738-2770](file://static/app.js#L2738-L2770)

#### 阶段三：选择器与默认档

`renderGuideMapLayout` 先从字段表中筛选出 `group_toggle` 字段，创建类型选择器，并记录为已使用字段键。随后调用 `guideToggleDefaults` 生成初始 `toggleValues`，其中每组如果没有显式 `default` 就是 `type1`。

选择器会放在页面最前面，且 `buildFormField` 传入“只读表单”构建模式，使它们看起来像控件但仍是表单值的一部分，便于后续统一提交。

**章节来源**
- [app.js:2979-2995](file://static/app.js#L2979-L2995)

#### 阶段四：映射分组与 DOM 渲染

拿到 `typeGroups` 与 `regularMappings` 后，函数遍历两组索引分别调用 `renderGuideImageRow`。每行如果带有 `type_group`，会在容器上写两个属性：

- `data-type-group`
- `data-type-value`

这两个属性是后续查询对应行的唯一锚点。垂直布局还会加上额外类名，并把图放上方、字段放右侧。

**章节来源**
- [app.js:2990-3016](file://static/app.js#L2990-L3016)

#### 阶段五：显隐判定与绑定

初始化时先执行一次 `updateTypeGroupRows`，之后给每个类型选择器挂 `change` 监听。监听器直接修改 `toggleValues` 中的组值，然后重新运行可见性计算。

这里有一段关键的延迟查找：由于 `buildFormField` 创建的 select 元素可能尚未加入 DOM，查询用了 50ms 延迟。找到后才会绑定事件，找不到就直接返回，不会报错。

```mermaid
sequenceDiagram
    participant Layout as "renderGuideMapLayout"
    participant Groups as "groupGuideMappings"
    participant Rows as "renderGuideImageRow"
    participant Default as "guideToggleDefaults"
    participant Visible as "guideRowVisible"

    Layout->>Default: "读取 pageFields 默认档"
    Default-->>Layout: "toggleValues"
    Layout->>Groups: "分组 image_fields_map"
    Groups-->>Layout: "typeGroups + regularMappings"
    loop "每组下标"
        Layout->>Rows: "按索引渲染映射行"
        Rows-->>Layout: "带 data-type-group/value 的 row"
    end
    Layout->>Visible: "对每个 mapping 计算可见性"
    Visible-->>Layout: "true 或 false"
    Layout->>Layout: "更新 style.display"
```

**图表来源**
- [app.js:2979-3040](file://static/app.js#L2979-L3040)

**章节来源**
- [app.js:3000-3040](file://static/app.js#L3000-L3040)

#### 阶段六：缺失字段兜底

凡是没有出现在任何 `mapping.fields` 中的键，都会被归为剩余字段并追加到页面末尾。这样即使任务作者漏配图片，也不会丢失用户填写的内容；同时会排除已经用于类型选择器的字段。

最终，本页字段全部推进 `allFields`，以便统一提交。

**章节来源**
- [app.js:3040-3070](file://static/app.js#L3040-L3070)

#### 阶段七：翻页与统一提交

`multi_guide` 的关键特性是：DOM 里存在所有页面，翻页只是切换 `display`。因此：

- 页码位于标题栏，显示“第 n / m 页 — 标题”；
- 上一页、下一页按钮受页码范围限制；
- 焦点随页面移动，到新页第一个输入框自动聚焦；
- 提交时不是按页收集，而是直接提交之前累积的 `allFields`。

这一点解释了为什么四个引导算法函数可以在 `multi_guide` 下正常工作：它们接收的都是“当前页面字段 + 全局可见性状态”，翻页不会改变真实值。

```mermaid
stateDiagram-v2
    [*] --> 初始化 : "openTaskMultiGuideModal"
    初始化 --> 第1页 : "go(0)"
    第1页 --> 第n页 : "点击下一页"
    第n页 --> 第n页 : "修改选择器，更新 visible"
    第n页 --> 第n页 : "填写表单字段"
    第n页 --> 上一页 : "点击上一页"
    上一页 --> 前一页 : "go(index - 1)"
    第n页 --> 提交 : "点击提交全部参数"
    提交 --> 关闭 : "提交成功或取消"
    关闭 --> [*]
```

**图表来源**
- [app.js:2770-2850](file://static/app.js#L2770-L2850)

**章节来源**
- [app.js:2770-2850](file://static/app.js#L2770-L2850)

## 依赖关系分析

四个函数之间不存在循环依赖，整体呈单向分层：

```mermaid
graph LR
    App["app.js 主流程"] --> Image["guideImageSrc"]
    App --> Defaults["guideToggleDefaults"]
    App --> Grouping["groupGuideMappings"]
    App --> Visible["guideRowVisible"]
    Defaults --> Visible
    Grouping --> Visible
    Image --> Row["renderGuideImageRow"]
    Grouping --> Row
    Defaults --> MapLayout["renderGuideMapLayout"]
    Grouping --> MapLayout
    Visible --> MapLayout
```

依赖特征如下：

| 函数 | 被谁调用 | 是否被其它函数依赖 |
|---|---|---|
| `guideImageSrc` | 旧布局与新布局的图片行 | 否 |
| `guideToggleDefaults` | 地图布局 | 是 |
| `groupGuideMappings` | 地图布局 | 否 |
| `guideRowVisible` | 地图布局的显隐函数 | 否 |

`guideRowVisible` 是唯一同时消费其他两个函数产物的节点，这说明它是整套显隐系统的收敛点。

**章节来源**
- [app.js:2972-3010](file://static/app.js#L2972-L3010)

## 配置示例：含 image_fields_map 的 flow step

以下为符合契约的最小说明，实际字段以 `flow.yaml` 中对应 step 的 `guide.image_fields_map` 为准。

`image_fields_map` 是一个 mapping 数组，每项可用字段如下：

| 字段 | 类型 | 含义 | 必要性 |
|---|---|---|---|
| `image` | 字符串 | 图名称 | 作为 URL 路径尾段，会被编码 |
| `type_group` | 字符串 | 所属类型组 | 留空表示普通行 |
| `type_value` | 字符串 | 该组档名，如 `type1`、`fore` | 配合 `type_group` 使用 |
| `fields` | 字符串数组 | 引用 `pageFields[].key` | 可省略 |
| `caption` | 字符串 | 图片说明与 alt | 可省略 |
| `layout` | 字符串 | `vertical` 时图在上方 | 默认左右排列 |

一个最小示意如下（仅展示结构，不包含具体业务字段定义）：

- `pageFields` 中包含若干带 `group_toggle` 的选择字段；
- `image_fields_map` 第一项为第一组的 `type1` 行；
- 第二项为同一组的另一档，共享相同的 `type_group` 但不同 `type_value`；
- 第三项没有 `type_group`，始终参与渲染；
- 第四项可指定 `layout` 为 `vertical`，让图示和字段上下排布。

```mermaid
erDiagram
  MAPPING {
    string image
    string type_group
    string type_value
    array fields
    string caption
    string layout
  }
  PAGE_FIELD {
    string key
    string label
    string type
    any value
    string group_toggle
    any default
  }
  PAGE_FIELD ||--o{ MAPPING : "fields 反向引用"
```

[本图为契约说明，不对应单一代码结构，无需图表来源]

## 性能与健壮性

四个函数的时间复杂度均为线性：

- `guideToggleDefaults`：遍历字段表一次；
- `groupGuideMappings`：遍历一次数组，只做布尔分组与索引记录；
- `guideRowVisible`：常数时间，只查一个分组键；
- `guideImageSrc`：每次调用做一次转义与拼接，调用频率等于行数。

空间方面，`groupGuideMappings` 只保存索引而不是对象副本，这是刻意优化。真正的 DOM 操作量取决于行数与字段数，但 `multi_guide` 中所有页面都在首次渲染时完成挂载，翻页不再重建表单。

健壮性体现为统一的静默降级：

| 坏输入 | 实际结果 |
|---|---|
| 图名为 `undefined` | URL 尾部变成空段 |
| 会话 id 为空 | 仍然得到合法 URL |
| 字段表为 `undefined` | 默认档位为空对象 |
| 单个字段为 `null` | 整条跳过 |
| `image_fields_map` 为 `undefined` | 退回旧布局或纯字段 |
| `image_fields_map` 中有 `null` 项 | 该行作为普通行索引，渲染时会静默跳过无效映射 |
| `mapping` 为 `null` | 行始终显示 |
| 选择器对应的 select 延迟 50ms 还没找到 | 绑定直接跳过 |

这种设计保证了“任务作者写错配置”不会导致页面崩溃，只会表现为图加载失败或某个分组行不可见。代价是在调试时需要打开网络控制台确认 URL 是否正确编码。

## 故障排查

| 现象 | 检查点 | 建议 |
|---|---|---|
| 图 URL 中出现未编码空格 | 是否使用 `guideImageSrc` 而非手动拼接 | 确保图名来自任务作者时也走转义 |
| `../secret.png` 成了越级路径 | 检查后端路由是否允许未编码的 `../` | 前端已在调用处编码，不应自行拼接 |
| 选择器没有默认值 | 是否写了 `default` | 未写会回退 `type1` |
| 普通字段跑到档位表里 | 是否把无 `group_toggle` 的字段误当作选择器 | 只有带 `group_toggle` 才收录 |
| 某组行全被隐藏 | 检查 `type_group` 与 `type_value` 是否与选择器一致 | 用户改动后默认档行也应隐藏 |
| 行未按预期出现 | 检查 `groupGuideMappings` 得到的索引与原表映射是否对齐 | 不要对 map 排序后忘记保持原下标 |
| 选择器改了但行没变 | 检查 `select[data-key]` 是否成功找到 | 可能是 50ms 内还未插入 DOM |
| 翻走页面后值丢了 | 检查是否真的通过 `allFields` 统一提交 | 不应按页单独提交 |
| 导入 input_data 按钮不工作 | 检查导航区是否正确挂载 | 需先创建 pager 导航区域 |

**章节来源**
- [GUIDE.js:17-56](file://tests/frontend/GUIDE.js#L17-L56)
- [app.js:2866-2907](file://static/app.js#L2866-L2907)
- [app.js:2972-3040](file://static/app.js#L2972-L3040)

## 结论

`multi_guide` 的生命周期可以拆成七个环节：检查点解析、引导分支选择、页面渲染、默认档位建立、映射分组、DOM 可见性绑定、翻页与统一提交。

四个算法函数承担的是其中最容易出错的那部分契约：

1. 链接必须双段转义；
2. 选择器必须按 `group_toggle` 收集，且默认档为 `type1`；
3. 分组映射必须保留原下标，脏行不能炸掉整个函数；
4. 可见性在无分组时无条件显示，在选择表为空时按 `type1` 判断，且用户改走后默认档行要真正隐藏。

这两条主要渲染分支——`mode="guide"` 与 `mode="multi_guide"`——在功能上没有差异，只是在生命周期长度与 DOM 复用策略上不同：前者单次渲染，后者批量渲染加分页。无论哪种模式，四个函数都能安全处理缺失字段、脏映射和错误命名，因为它们的防御策略都是“尽可能给出合法但无害的结果”，而不是抛错。这使得测试文件可以用稳定的相等性断言把契约固定下来，成为后续重构时的安全网。