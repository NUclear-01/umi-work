# HISTORY —— 会话历史浏览

<cite>
**本文档引用的文件**
- [app.js](file://static/app.js)
- [HISTORY.js](file://tests/frontend/HISTORY.js)
</cite>

## 目录

1. [引言](#引言)
2. [会话历史的数据入口](#会话历史的数据入口)
3. [纯规则函数总览](#纯规则函数总览)
4. [状态归一：historyOutcome](#状态归一historyoutcome)
5. [步号钳位：historyStepIndex](#步号钳位historystepindex)
6. [右栏条目过滤：historyRailState](#右栏条目过滤historyrailstate)
7. [下载记录摊平与去重：historyDownloads / historyUniqueDownloads](#下载记录摊平与去重historydownloads--historyuniquedownloads)
8. [Token 用量脚注：historyMetaText](#token-用量脚注historymetatext)
9. [sessionCache 遍历如何驱动列表与回放面板](#sessioncache-遍历如何驱动列表与回放面板)
10. [解析流程图](#解析流程图)
11. [常见问题排查](#常见问题排查)

## 引言

`HISTORY` 子功能负责“打开一条已结束任务”后的只读还原。它不负责收集数据，而是回答一个问题：**服务端落盘字段可能长什么样，前端怎么把它变成稳定、可验证、不会出现假数据的界面**。

这些逻辑集中在 `static/app.js` 中一段被 `[HISTORY-BEGIN]` / `[HISTORY-END]` 包裹的代码块里，全部是接收原始字段、返回简单值/数组的纯函数：

- `historyOutcome(status)`：把任何可能的 `status` 归一成 `done` / `stopped` / `failed`。
- `historyStepIndex(flow, steps)`：决定“步骤条指针放在第几格”。
- `historyRailState(rail)`：从 `rail` 中挑出带 `kind` 的结构化产物项。
- `historyDownloads(turns)` / `historyUniqueDownloads(turns)`：按轮次摊平 `agent_downloads` 并去重。
- `historyMetaText(usage)`：在 token 用量完整时才拼接 total / prompt / completion。

它们只被 `renderTaskHistory(...)` 调用，而 `renderTaskHistory(...)` 又由 `loadSessionContent(...)` 在检测到会话是 `task` 类型且未处于运行态时被选中。因此这组函数的职责边界非常窄：**输入是旧会话 JSON，输出是 UI 渲染所需的干净视图片段**。

**Section sources**
- [app.js:4450-4560](file://static/app.js#L4450-L4560)

## 会话历史的数据入口

```mermaid
flowchart TD
    A["浏览器打开应用"] --> B["pollSessionStates 或手动加载"]
    B --> C["GET /api/sessions → sessionCache = items"]
    C --> D{"用户点击某行"}
    D --> E["switchSession(sid)"]
    E --> F["GET /api/session/{id}"]
    F --> G{"会话 kind == task 且未结束?"}
    G -->|是| H["attachTaskView → 实时模式"]
    G -->|否| I["renderTaskHistory(s)"]
    I --> J["调用 historyOutcome / historyStepIndex<br/>historyRailState / historyDownloads<br/>historyUniqueDownloads / historyMetaText"]
    J --> K["渲染步骤条、日志、产物、下载行、Token 脚注"]
```

**Diagram sources**
- [app.js:4800-5030](file://static/app.js#L4800-L5030)
- [app.js:4556-4650](file://static/app.js#L4556-L4650)

进入回放的关键分支发生在 `loadSessionContent(...)`：只有当 `s.kind === "task"` 且 `s.task_state` 不在 `UNFINISHED_STATUS`（即不是 `running` 或 `waiting`）时，才会走 `renderTaskHistory(...)`。这条分支同时承担“服务端落盘的总量字段权威填充”的任务：`prompt` 来自 `total_prompt_tokens`，`completion` 来自 `total_completion_tokens`；当后者为 0 但存在 `total_tokens` 与正数 `prompt` 时，用差值反推 `completion`。这样历史页上的用量数字和服务端统计保持对齐。

**Section sources**
- [app.js:4800-5030](file://static/app.js#L4800-L5030)

## 纯规则函数总览

| 函数 | 输入 | 输出 | 不抛错 | 典型使用位置 |
|---|---|---|---|---|
| `historyOutcome(status)` | `st.status` | `"done"` / `"stopped"` / `"failed"` | 是 | `renderTaskHistory` |
| `historyStepIndex(flow, steps)` | `{ index }` + 步名数组 | 整数索引，空表返回 `-1` | 是 | `renderTaskHistory` |
| `historyRailState(rail)` | `rail` 数组 | 只含 `artifact` / `input` 的对象数组 | 是 | `renderTaskHistory` |
| `historyDownloads(turns)` | `turns` 数组 | 按轮序展开的 `agent_downloads` 元素 | 是 | `historyUniqueDownloads` / `legacyRailItems` |
| `historyUniqueDownloads(turns)` | `turns` 数组 | 同名文件去重后的下载对象 | 是 | `renderHistoryOutputs` |
| `historyMetaText(usage)` | `usage` 对象 | 脚注字符串 | 是 | `renderTaskHistory` 末尾追加 |

这些函数刻意不关心 DOM 或路由，只做字段清洗。好处有两点：一是单元测试可以直接断言返回值，见 `tests/frontend/HISTORY.js`；二是装配层可以随意组合多次调用而不产生副作用。

**Section sources**
- [app.js:4510-4560](file://static/app.js#L4510-L4560)

## 状态归一：historyOutcome

### 三态语义

`status` 来自 `task_state.status`，可能是服务端正常写入的终态，也可能是中断于重启后残留的中间态。函数把传入值分成三类：

| 输入 | 返回值 | 含义 |
|---|---|---|
| `"done"` | `"done"` | 任务成功完成 |
| `"stopped"` | `"stopped"` | 用户主动中止 |
| `undefined` | `"failed"` | 落盘不完整，视为失败 |
| `""` | `"failed"` | 同上 |
| `"running"` | `"failed"` | 历史记录里出现 running 说明进程崩溃或被杀，终态没来得及写 |
| `"waiting"` | `"failed"` | 等待应答的记录如果以快照形式落到历史，也按失败展示 |
| 其他任意值 | `"failed"` | 防御性默认：宁可不成功，也不把未知态画成成功 |

这个设计体现了“历史优先保守”的原则：只要终态信息不可靠，就把整条会话标记为失败，而不是根据半截日志自行推断结论。

### 与显示文本的关系

`taskHistoryStatusText(st)` 会先用原值区分四类：

- `done` → “已完成”
- `stopped` → “已中止”
- `failed` → “已失败”
- `running` / `waiting` → “中断于执行中（服务已重启）”
- 其它 → “已结束”

注意这里和 `historyOutcome` 的处理方向相反：`taskHistoryStatusText` 负责“尽可能表达真实”，`historyOutcome` 负责“画进度条时统一失败”。二者共同确保用户既能看到“服务确实断了”，又不会误以为那条会话成功结束。

**Section sources**
- [app.js:4479-4495](file://static/app.js#L4479-L4495)
- [app.js:4510-4515](file://static/app.js#L4510-L4515)

## 步号钳位：historyStepIndex

### 算法步骤

```mermaid
flowchart TD
    Start(["historyStepIndex(flow, steps)"]) --> ListInit["list = steps || []"]
    ListInit --> GetIdx["idx = flow.index<br/>无 index 则 idx = -1"]
    GetIdx --> Clamp{"idx >= list.length ?"}
    Clamp -->|是| ToLast["idx = list.length - 1"]
    Clamp -->|否| KeepIdx["保留原索引"]
    ToLast --> HasList{"list.length > 0 ?"}
    KeepIdx --> HasList
    HasList -->|否| ReturnMinusOne["返回 -1"]
    HasList -->|是| ReturnIdx["返回 idx"]
```

**Diagram sources**
- [app.js:4515-4522](file://static/app.js#L4515-L4522)

### 规则细节

1. **空步骤表永远返回 `-1`**。这一步表示“准备阶段 / 尚无步骤”。返回 `-1` 而非 `0` 的意义是：后续拿到 `steps[0]` 能安全得到 `undefined`，从而不画出空白标签。
2. **`flow.index` 必须存在且是数字**才用。`flow` 为空对象、没有 `index`、或者 `index` 是非数字类型时都回退到 `-1`。
3. **超过最后一格就钳住**。这是最关键的一条——当任务流程定义有 3 步，而落盘的 `index` 是 5（例如后来增加了新步，老会话快照却记住了更大的位置）时，直接下标访问会导致 `steps[5] === undefined`，界面出现空位。钳到 `list.length - 1` 让老快照也能正确停在高亮位置。
4. **空步骤表时不占位格子**。虽然返回的是 `-1`，但 `renderTaskHistory` 会用 `(flow.steps || []).map(String)` 构造实际显示列表，因此不会出现一个名字为 `undefined` 的格子。

### 为什么没有抛错

流式运行时 `flow` 也可能尚未完全装配；历史回溯时 `flow` 甚至可能根本不存在。把这些判断收敛到几个 `typeof` 检查里，保证旧会话、新会话、残缺会话都能走到兜底分支，而不是在加载历史时抛出异常打断界面切换。

**Section sources**
- [app.js:4515-4522](file://static/app.js#L4515-L4522)
- [app.js:4560-4590](file://static/app.js#L4560-L4590)

## 右栏条目过滤：historyRailState

### 过滤条件

`rail` 预期是一个数组，每项代表一个“结构化产物条目”。函数只保留满足以下全部条件的元素：

| 条件 | 表达式 | 丢弃原因 |
|---|---|---|
| 整体不是 null/undefined | `(rail || [])` | 兼容老会话根本没有 `rail` 字段 |
| 元素不是 null | `r && ...` | 防止 `[null, {kind}]` 这类脏数据 |
| 元素是普通对象 | `typeof r === "object"` | 筛掉字符串 `"artifact"`、数字 `1` 等 |
| kind 合法 | `r.kind === "artifact" \|\| r.kind === "input"` | 丢弃 `note`、`progress`、自定义扩展等杂条 |

最终返回的数组可直接交给 `normalizeRailItem(r, true)`，其中第三个参数 `true` 表示“历史路径一律终态”，避免回放时再触发一次动态行为。

### 与“下载重建”的协作

若过滤结果为空数组，`renderTaskHistory` 会回退到基于下载记录重建产物的路径：

- 用 `historyDownloads(s.turns)` 从每轮的 `agent_downloads` 取出下载项；
- 传给 `legacyRailItems(...)`，给每个下载补上“准备阶段”的归属描述。

这套 fallback 的价值在于：即使服务端版本升级或日志采集变化导致 `rail` 结构丢失，产物仍然能从“曾经被当作下载附件”的事实恢复显示，只是不再拥有精确的步骤归属。**宁可少说是哪一步产生的，也不编造归属关系。**

**Section sources**
- [app.js:4522-4528](file://static/app.js#L4522-L4528)
- [app.js:4590-4620](file://static/app.js#L4590-L4620)

## 下载记录摊平与去重：historyDownloads / historyUniqueDownloads

### 双层函数职责分离

- `historyDownloads(turns)` 只做一件事：**逐轮遍历 `turns`，再把每轮的 `t.agent_downloads` 顺序压进结果**。它不做筛选、不去重，因此调用方仍可拿到“带重复项”的完整事件流。
- `historyUniqueDownloads(turns)` 依赖前者，用一个 `seen` 对象以 `filename` 为键做 O(1) 查重，并额外丢弃两类记录：
  1. `d` 本身为 falsy；
  2. `d.filename` 为 falsy；
  3. 该文件名已经出现过。

时间复杂度为 O(n)，n 是所有轮次的下载项总数。

### 没有 filename 的记录不占行

这个约束很重要。历史上有些下载记录只有 `url` 而没有文件名，若在列表里强行渲染会显示空白按钮、产生无效链接。规则选择静默丢弃，而不是写出“未知文件”之类的占位文案——因为历史图的目标是展示“可确认的成果”，不能为了填满行数而引入幻觉。

### 没有 turns 时

`(turns || [])` 保证传入 null、undefined、非数组时不抛错，外层 `for (const t of ...)` 直接跳过，两个函数都返回空数组。下游 `for (const d of historyUniqueDownloads(s.turns))` 同样不会出错，`renderHistoryOutputs` 也就自然什么都不画，再由 `noteNoOutputs("这次任务没有留下成果文件")` 提示用户。

```mermaid
flowchart LR
    Input["turns 数组"] --> DL["historyDownloads"]
    DL --> Flat["按轮次摊平<br/>保留顺序与重复项"]
    Flat --> FD["historyUniqueDownloads"]
    FD --> Filter["丢弃 null / 无 filename / 重复 filename"]
    Filter --> Out["唯一下载对象数组"]
```

**Diagram sources**
- [app.js:4528-4546](file://static/app.js#L4528-L4546)

**Section sources**
- [app.js:4528-4546](file://static/app.js#L4528-L4546)
- [app.js:4635-4650](file://static/app.js#L4635-L4650)

## Token 用量脚注：historyMetaText

### 输出形态

| usage 内容 | 输出前缀 | 用量后缀 |
|---|---|---|
| 完全没有 `usage` | “只读记录 · 想继续改图请新建任务” | 无 |
| `{}` | 同上 | 无 |
| `{ total: 0 }` | 同上 | 无 |
| 有 total | 同上 | ` · 共 X tokens（输入 Y / 输出 Z）` |

关键约束是：**只要 `usage.total` 为 falsy，就不拼接任何 token 数字**。这意味着即便 `prompt` 或 `completion` 被意外填了 `0`，也不会出现“共 0 tokens（输入 0 / 输出 0）”这种看似真实、实则空转的信息。代码注释明确指出，这类“像真数的空话”会让读者误以为数据采集到了，实际上只是落盘里没有。

另一个实现要点是 `{ total: 0 }` 的情况：由于 `total` 是数值 `0`，其布尔值为 `false`，所以仍被判定为“没有用量记录”。只有显式大于 0 的 `total` 才触发拼接。拼接时使用 `fmtNum(u.total)`、`fmtNum(u.prompt)`、`fmtNum(u.completion)`，对非法值做 `Number(... || 0)` 后再本地化格式化，保证即便后端传了字符串或 `NaN`，界面上也是稳定的数字格式。

### 它与实时视图的差异

实时对话的用量来自 `task_usage` 增量推送，历史回放则读取 `task_state.usage` 快照，两者来源不同，但最终都由 `paintTaskUsage()` 呈现。`historyMetaText` 只管那行出现在底部灰色区块里的固定话术，不包含交互逻辑。

**Section sources**
- [app.js:4546-4555](file://static/app.js#L4546-L4555)
- [app.js:4616-4645](file://static/app.js#L4616-L4645)

## sessionCache 遍历如何驱动列表与回放面板

左侧会话列表并不直接查询数据库，而是维护一份内存缓存 `sessionCache`。它有两个来源：

1. **轮询**：`pollSessionStates()` 定时请求 `/api/sessions`，拿到 `{ sessions: [...] }` 后整体替换 `sessionCache`。为避免频繁重绘，内部用 `sessionsSignature(items)` 生成签名串做浅比较，只有 id/title/kind/status 发生变化时才重新渲染。
2. **会话切换**：`loadSessionContent(sid)` 成功取得单条会话后，也通过 `sessionCache = items` 更新缓存并刷新列表。

`renderSessionList(items, meta)` 遍历这一份缓存，为每一项创建一个 `.session-item` 节点：标题、创建时间（来自 `created_at`）、轮数（来自 `message_count`），以及任务会话特有的红点标识（来自 `task_state.status`）。任务的 `title` 前还插了一个剪贴板图标，以便视觉区分聊天与会话型任务。

当某行被点击时调用 `switchSession(sid)`，它会先解除当前任务流，然后取 `loadSessionContent(sid)` 拿到的完整对象。这个对象中的 `task_state` 会被送入 `renderTaskHistory(s)`，从而成为上述五个历史规则的输入源。

```mermaid
sequenceDiagram
    participant Browser as "浏览器"
    participant API as "/api/sessions"
    participant Cache as "sessionCache"
    participant List as "renderSessionList"
    participant Single as "/api/session/{id}"
    participant Task as "renderTaskHistory"
    Rules as "history* 纯规则"

    Browser->>API: GET
    API-->>Browser: { sessions: [...] }
    Browser->>Cache: 替换 sessionCache
    Browser->>List: 遍历并绘制行
    Browser->>Single: 点击行后 GET
    Single-->>Browser: { task_state, turns, rail, ... }
    Browser->>Task: 检测 kind=task 且未运行
    Task->>Rules: 调用 5 个函数
    Rules-->>Task: 归一状态 / 步号 / rail / 下载 / 用量脚注
    Task-->>Browser: 渲染步骤条、日志、产物、下载与脚注
```

**Diagram sources**
- [app.js:4800-5030](file://static/app.js#L4800-L5030)
- [app.js:4556-4650](file://static/app.js#L4556-L4650)

值得注意的是，`renderTaskHistory` 内部还做了几条与历史一致性有关的清理：

- 强制关闭任务输入绑定（`clearTaskInputBinding`），并把 `chatInner` 加上 `bulk` 类，去掉“逐条入场动画”，让大批历史一次性铺开。
- 重置控制台面板（`restoreHistoryConsole`），因为服务端只保存尾部约 200 行，总比全没有好。
- 使用 `(flow.steps || []).map(String)` 保证步名一定是字符串，避免 `undefined` 被渲染为字面量。
- 明确不调用 `paintFlow()`，以免历史日志还没回填时多闪一版空进度栏——真正的一次性渲染落在末尾的 `renderRail()`。
- 把 `lockInputReadonly(...)` 设为“任务记录为只读，想改参数请新建任务”，从行为层面封死编辑入口。

**Section sources**
- [app.js:4556-4650](file://static/app.js#L4556-L4650)
- [app.js:969-1005](file://static/app.js#L969-L1005)
- [app.js:4800-5030](file://static/app.js#L4800-L5030)

## 解析流程图

下图从会话元数据出发，覆盖五条解析路径，体现“谁在什么时候被调用、输入输出是什么”。

```mermaid
graph TB
    Entry["loadSessionContent(sessionId)"] --> CheckKind{"s.kind == task<br/>且未运行?"}
    CheckKind -->|否| ChatPath["renderTurns(s.turns)"]
    CheckKind -->|是| TaskEntry["renderTaskHistory(s)"]

    TaskEntry --> Outcome["historyOutcome(st.status)<br/>→ done / stopped / failed"]
    TaskEntry --> Step["historyStepIndex(flow,<br/>flow.steps.map(String))"]
    TaskEntry --> Rail["historyRailState(st.rail)"]
    TaskEntry --> DL["historyDownloads(s.turns)"]
    TaskEntry --> UD["historyUniqueDownloads(s.turns)"]
    TaskEntry --> Meta["historyMetaText(st.usage)"]

    Rail --> RailCheck{"rail 过滤后是否为空?"}
    RailCheck -->|非空| UseRail["normalizeRailItem(r,true)<br/>作为右栏条目"]
    RailCheck -->|空| Legacy["legacyRailItems(historyDownloads)<br/>按文件名补准备阶段归属"]

    DL --> Legacy
    UD --> Outputs["renderHistoryOutputs<br/>一行一个文件"]
    Step --> Plan["taskPlan = { steps, meta, index }"]
    Outcome --> Status["taskHistoryStatusText<br/>步骤条 outcome"]
    Meta --> Foot["底部脚注：只读 + 可选用量"]
```

**Diagram sources**
- [app.js:4556-4650](file://static/app.js#L4556-L4650)
- [app.js:4479-4495](file://static/app.js#L4479-L4495)

## 常见问题排查

| 现象 | 可能原因 | 定位方式 |
|---|---|---|
| 历史会话步骤条停在最后一个格子，但步骤数比之前少 | `flow.index` 指向已被删除的后置步骤，被钳位到末格 | 检查 `historyStepIndex` 的钳位逻辑与 `flow.steps` 长度 |
| 步骤条只有一个格子，内容全是空 | 流程声明被清空，`steps` 为空数组 | 确认 `historyStepIndex` 对空表的返回是 `-1`，且 `steps` 用 `map(String)` |
| 右栏没有任何产物项 | `rail` 字段缺失，或条目是 `note`/脏类型，或老会话没带结构化 `rail` | 查看 `historyRailState` 的过滤条件；为空时会回退到下载重建 |
| 某个产物只显示一次，但 log 里出现多次 | `historyUniqueDownloads` 按 `filename` 去重 | 属预期行为，不要试图去重前先改文件名 |
| 下载行完全空白 | 下载记录中没有 `filename` | 遵循“无 filename 不占行”规则，改用 `label` 显示 |
| 历史顶部出现“共 0 tokens（输入 0 / 输出 0）” | `usage.total` 本应为 falsy 却被填成了 `0`，或规则被改动 | 应通过 `historyMetaText` 的判断，只在 `total` 有意义时拼接 |
| 历史页面卡住或报错 | `flow` / `steps` / `index` / `rail` / `usage` / `turns` 缺失 | 各函数均已有 `(x || [])` 或 `typeof` 防护，若仍抛错需检查上游传入类型是否被绕过 |
| 列表里任务一直标红 | `task_state.status` 仍是 `running` / `waiting`，服务重启后快照未刷新 | 检查 `UNFINISHED_STATUS` 及 `pollSessionStates` 是否正常轮询 |

测试侧建议以 `tests/frontend/HISTORY.js` 的断言为准：由于这组函数是纯函数，可以把任意历史快照喂进去验证五类边界情况——空状态、空步骤、脏 rail、空 turns、零用量——而不需要真实启动服务器。

**Section sources**
- [app.js:4510-4560](file://static/app.js#L4510-L4560)
- [HISTORY.js](file://tests/frontend/HISTORY.js)

## 结论

`HISTORY` 子章节的“纯规则”核心可以用一句话概括：**所有历史数据都是旧系统留下的可能不完整的东西，解析函数必须做到“宁漏勿错”**。

- `historyOutcome` 把一切不确定统一成“失败”，因为历史里没有终态就是失败。
- `historyStepIndex` 钳制下标并让空表回到准备期，避免越界与空格子。
- `historyRailState` 只收带 `artifact` / `input` 归属的对象，其余丢给下载重建。
- `historyDownloads` / `historyUniqueDownloads` 摊平轮次、剔除无名记录并同名去重。
- `historyMetaText` 没有用量就绝不说用量，避免制造伪精度。

它们被 `renderTaskHistory` 集中消费，而 `renderTaskHistory` 又被 `sessionCache` 驱动的两条路径（列表轮询、点击切换会话）所触发，最终共同完成“左侧列表 + 右侧回放面板”的历史渲染。把它们从原来的装配逻辑中拆出来，既让测试可断言，也让后续修改不必再动 99 行的拼装函数。