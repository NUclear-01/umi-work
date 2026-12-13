# Skills 装载与 Nouns 名词表（kernel/skills.py + skills/ + nouns/）

<cite>
**本文引用的文件**   
- [framework/kernel/skills.py](file://framework/kernel/skills.py)
- [framework/kernel/agent.py](file://framework/kernel/agent.py)
- [framework/kernel/spec.py](file://framework/kernel/spec.py)
- [framework/kernel/refs.py](file://framework/kernel/refs.py)
- [skills/drawing.md](file://skills/drawing.md)
- [skills/task_mcp.md](file://skills/task_mcp.md)
- [nouns/Geometry.md](file://nouns/Geometry.md)
- [tests/fixtures/flow_yaml_features/flow.yaml](file://tests/fixtures/flow_yaml_features/flow.yaml)
- [tests/fixtures/flow_yaml_features/2_agent/system.py](file://tests/fixtures/flow_yaml_features/2_agent/system.py)
</cite>

## 目录

1. [文档定位与目标范围](#文档定位与目标范围)
2. [整体机制总览](#整体机制总览)
3. [技能扫描与加载机制](#技能扫描与加载机制)
4. [技能 Markdown 编写约定](#技能-markdown-编写约定)
5. [Nouns 术语表的组织方式](#nouns-术语表的组织方式)
6. [技能与任务的绑定方式](#技能与任务的绑定方式)
7. [加载后的 LLM 上下文片段](#加载后的-llm-上下文片段)
8. [新增全局技能的完整步骤](#新增全局技能的完整步骤)
9. [依赖关系分析](#依赖关系分析)
10. [常见问题排查](#常见问题排查)
11. [性能与缓存特性](#性能与缓存特性)
12. [结论与最佳实践清单](#结论与最佳实践清单)

## 文档定位与目标范围

本文说明任务驱动型大模型执行过程中，技能手册与名词术语是如何被找到、装配进提示词，并在运行期按需披露的。它不讨论具体的绘图工具实现或外部 MCP 调用细节，而是聚焦以下对象：

| 模块 | 角色 |
|---|---|
| `framework/kernel/skills.py` | 发现技能文件、读文本、按优先级去重、生成渐进式披露段落 |
| `framework/kernel/agent.py` | 把 `prompt`、动态 system 和 `skills` 拼成 model 的 `system prompt` |
| `framework/kernel/spec.py` | 声明技能集合的位置以及异常类型 |
| `framework/kernel/refs.py` | 负责其他引用类型解析，但路径形态判定与 UTF-8 解码策略对技能有参考价值 |
| `skills/*.md` | 全局领域技能手册 |
| `tasks/<包>/skill/*.md` | 任务私有技能手册 |
| `nouns/*.md` | 供领域词汇查询使用的术语定义 |

该设计的核心原则是：**“是否加载技能”由框架负责，而不是由每个任务自己手写一遍读取逻辑。”** 这意味着任务只需要声明技能名称，其余工作都由内核完成；当存在多份技能时，框架只内联第一份，并注入一个 `load_skill` 工具让模型自行选择下一份。

**本节来源**
- [framework/kernel/skills.py:1-118](file://framework/kernel/skills.py#L1-L118)
- [framework/kernel/agent.py:1-40](file://framework/kernel/agent.py#L1-L40)
- [framework/kernel/spec.py:120-180](file://framework/kernel/spec.py#L120-L180)

## 整体机制总览

```mermaid
flowchart TD
    Task["流程声明<br/>AgentSpec.skills"] --> AgentStep["单模型步骤入口"]
    AgentStep --> BuildSystem["拼装 system prompt"]
    BuildSystem --> Prompt["任务书 prompt"]
    BuildSystem --> DynamicSystem["动态 system(data)"]
    BuildSystem --> SkillsBlock["skills_block()"]
    SkillsBlock --> Candidate["按优先级查找候选路径"]
    Candidate --> FirstSkill["加载第一份技能"]
    FirstSkill --> Context["内联到提示词"]
    MultipleSkills{"技能多于一份？"} -->|"是"| Tool["注入 load_skill 工具"]
    MultipleSkills -->|"否"| EndSystem["结束装配"]
    Tool --> Context
    Context --> ModelCall["把 system 交给模型"]
```

该图描述的是从声明到提示词装配的主流程。真正的文件落盘位置、缓存键与错误出口在后续章节展开。

## 技能扫描与加载机制

### 搜索顺序

技能名可以写成纯名称，也可以写成文件路径形式。扫描顺序如下：

| 顺序 | 查找目标 | 说明 |
|---|---|---|
| 1 | `<任务包>/skill/<name>.md` | 任务私有技能优先 |
| 2 | `<仓库根>/skills/<name>.md` | 全局公共技能 |
| 3 | 直接传入的路径 | 形如 `flow/2_decide/skill/manual.md` 的文件引用 |

如果传入值本身已经是绝对路径，或者以 `/`、`\` 结尾 `.md`、`.txt`，它会跳过全局搜索，直接作为单一候选。这个分支的存在是为了让任务可以在自己的 `flow/...` 目录下附带随代码演进的技能手册。

当两个名字都合法且都存在时，`candidates()` 返回的顺序固定为任务私有在前、全局在后。`skill_path()` 取第一个已存在的文件，找不到任何候选则抛出 `SkillNotFound`。

### 关键函数职责

| 函数 | 输入 | 输出或副作用 |
|---|---|---|
| `_root()` | 无 | 返回 `framework/kernel/` 往上两级，即仓库根 |
| `_as_path(entry, base_dir)` | 可能带路径的技能名 | 能解析出 Path 就返回，否则返回 `None` |
| `candidates(name, task_dir, base_dir)` | 技能名及作用域 | 按优先级返回候选路径列表 |
| `skill_path(...)` | 同上 | 命中返回绝对路径；失败列出全部候选后抛异常 |
| `load_skill_text(...)` | 同上 | 返回 UTF-8 文本 |
| `skills_block(names, ...)` | 多个技能名 | 返回标题段加上正文 |
| `clear_cache()` | 无 | 清空内存缓存 |

### 命名规范化

`candidates()` 会从字符串中去除首尾空白，并剥离末尾的 `.md` 后缀。因此：

| 声明写法 | 等价行为 |
|---|---|
| `drawing` | 搜索 `drawing.md` |
| `"drawing.md"` | 先去掉后缀，再搜索 `drawing.md` |
| `"task_mcp"` | 搜索 `task_mcp.md` |
| `"flow/2_decide/skill/a_first.md"` | 直接使用该路径，不走全局搜索 |

需要注意：如果任务目录存在同名文件，任务私有会完全覆盖全局文件；这符合设计意图——随着代码迁移，任务目录内的文件被视为权威版本。

```mermaid
flowchart TD
    Start(["收到 skill name"]) --> HasPath{"含斜杠<br/>或为 .md / .txt"}
    HasPath -->|"是"| Direct["直接构造候选路径"]
    HasPath -->|"否"| Clean["去空格并剥去 .md"]
    Clean --> Empty{"是否为空？"}
    Empty -->|"是"| ReturnEmpty["返回空列表"]
    Empty -->|"否"| TaskFirst{"指定了 task_dir？"}
    TaskFirst -->|"是"| AddTask["加入 task_dir/skill/<name>.md"]
    TaskFirst -->|"否"| SkipTask["跳过任务目录"]
    AddTask --> AddGlobal["加入仓库根 / skills/<name>.md"]
    SkipTask --> AddGlobal
    Direct --> Collect["收集全部候选"]
    AddGlobal --> Collect
    Collect --> Pick{"是否存在文件？"}
    Pick -->|"否"| Raise["抛出 SkillNotFound<br/>附候选清单"]
    Pick -->|"是"| ReturnPath["返回命中路径"]
```

**图表来源**
- [framework/kernel/skills.py:45-75](file://framework/kernel/skills.py#L45-L75)

**本节来源**
- [framework/kernel/skills.py:27-75](file://framework/kernel/skills.py#L27-L75)

## 技能 Markdown 编写约定

### 文档前导元数据

当前示例均使用 YAML front matter 声明 `name` 与 `description`。这种写法使文档同时具备：

- 人类可读说明；
- 面向自动化或知识索引的标识；
- 与任务契约分离的稳定语义。

虽然 `skills_block()` 不会解析 front matter，只输出标题段并拼接原始正文，但规范建议保留这一头部，因为它代表文档的职责边界。

### drawing.md 的结构要点

| 章节 | 用途 |
|---|---|
| `## 0. 什么时候加载本技能` | 明确触发条件，避免“模型以为一直知道规则” |
| `## 1. 铁律` | 放在靠前的约束项，强调禁止手算坐标等高风险行为 |
| `## 2. 边想边画` | 控制过度规划，限制思考时间预算 |
| `## 3. 典型流程` | 给出最小可执行动线 |
| `## 4. 绘图规范` | 图层、单位、init/save 的调用顺序 |
| `## 5. 分析校核流程` | 面向图纸分析与几何校验 |

这条文档最重要的信息不是工具签名，而是**决策顺序**：先加载技能 → 识别图形形状 → 调用专用工具 → 完成后再细化。它同时引入了 `lookup_noun` 的使用场景，这是 Nouns 参与推理的连接点。

### task_mcp.md 的结构要点

| 章节 | 用途 |
|---|---|
| 顶部提示 | 说明读者身份、前置文档与自检脚本 |
| `## 什么时候用` | 限定适用服务与目标 |
| `## 第一步永远是读自述` | 不依赖 token 的连通性与能力探测 |
| 网络与鉴权对照表 | 将常见 HTTP 状态码与处置动作对应 |
| `## 固定动线` | 给接入 agent 提供稳定流程 |
| `## 六条坑` | 记录真实发生过的陷阱 |
| `## 产物怎么调度` | 按 `kind` 区分交付物、会话文件和中间工件 |
| `## 边界` | 明确安全与配额风险 |

这份文档体现了一个重要习惯：**异常响应要具体到 HTTP 状态码、配置字段和排查动作**，而不是笼统地说“连接失败”。这对接外部 agent 尤其重要，因为外部调用方没有调试器。

### 通用约定

| 约定 | 理由 |
|---|---|
| 用 `## 第 N 章` 分段 | 便于模型检索特定规则 |
| 先写触发条件 | 减少误加载或漏加载 |
| 先写禁令 | 模型更容易记住负向约束 |
| 给出最小命令序列 | 降低模型编造调用的概率 |
| 明确失败时的下一步 | 防止死循环 |

**本节来源**
- [skills/drawing.md:1-69](file://skills/drawing.md#L1-L69)
- [skills/task_mcp.md:1-89](file://skills/task_mcp.md#L1-L89)

## Nouns 术语表的组织方式

### 文件位置与作用

`nouns/Geometry.md` 是一个名词术语样例。它的结构包含：

- front matter：`name` 与 `description`；
- 一级标题：术语主题；
- 二级标题：单个概念；
- 正文：简明定义。

需要特别说明：`nouns/` 目前由项目作为领域词典存放；其真正消费端通常是任务侧实现的术语查询工具（例如 `lookup_noun`）。`framework/kernel/skills.py` **并不自动扫描 `nouns/`**，也不会把它注入 system prompt。

### 术语与技能的关系

术语表和技能是两个互补层次：

| 层级 | 文件 | 进入时机 | 内容性质 |
|---|---|---|---|
| 技能手册 | `skills/*.md`、`task/skill/*.md` | 由 `AgentSpec.skills` 触发 | 流程、规范、禁用项 |
| 术语表 | `nouns/*.md` | 由工具按需查询 | 名词定义 |
| 参数化系统提示 | `AgentSpec.system` | 每次 agent 步构建 | 依赖当前数据的指令 |

技能告诉模型**怎么做**，术语表回答**某个词是什么意思**。两者合在一起才能减少模型用错术语。

```mermaid
erDiagram
  SKILL {
    string name
    string description
    text full_content
    path file_location
  }

  TASK_PACKAGE {
    string id
    string folder
    string base_dir
  }

  NOUN_TERM {
    string category
    string term
    string definition
  }

  AGENT_STEP {
    string name
    tuple skills
    string prompt_ref
    callable system_fn
  }

  TASK_PACKAGE ||--o{ SKILL : "拥有私有技能"
  AGENT_STEP ||--o{ SKILL : "声明需要加载"
  SKILL }o--|| NOUN_TERM : "可通过 lookup_noun 引用"
```

**图表来源**
- [skills/drawing.md:1-69](file://skills/drawing.md#L1-L69)
- [nouns/Geometry.md:1-36](file://nouns/Geometry.md#L1-L36)
- [framework/kernel/agent.py:120-155](file://framework/kernel/agent.py#L120-L155)
- [framework/kernel/spec.py:140-170](file://framework/kernel/spec.py#L140-L170)

**本节来源**
- [nouns/Geometry.md:1-36](file://nouns/Geometry.md#L1-L36)
- [skills/drawing.md:55-69](file://skills/drawing.md#L55-L69)

## 技能与任务的绑定方式

### 通过 AgentSpec 声明

`AgentSpec.skills` 的类型是元组，元素可以是：

- 不带 `.md` 的字符串；
- 指向 `<任务包>/skill/*.md` 的文件引用；
- 任意 `base_dir` 下的相对路径。

`AgentSpec.prompt` 和 `AgentSpec.system` 共同构成静态与动态指令，而 `skills` 是第三个组成部分。三者顺序非常重要。

### system prompt 拼接顺序

```mermaid
sequenceDiagram
    participant Engine as "流程引擎"
    participant Agent as "run_agent_step()"
    participant Refs as "refs.read_text"
    participant Skills as "skills_block()"
    participant Model as "LLM 调用层"

    Engine->>Agent: 提交 Step
    Agent->>Refs: 读取 prompt 文件或内联文本
    Refs-->>Agent: 静态任务书
    Agent->>Agent: 调用 render_system(data)
    Agent->>Skills: 传入声明的所有 skill
    Skills->>Skills: 确定候选路径并取首份
    Skills-->>Agent: 技能标题段加正文
    Agent->>Model: system = prompt + system + skills
    Model-->>Agent: 返回执行结果或工具调用
```

**图表来源**
- [framework/kernel/agent.py:120-155](file://framework/kernel/agent.py#L120-L155)
- [framework/kernel/skills.py:88-115](file://framework/kernel/skills.py#L88-L115)
- [framework/kernel/refs.py:65-78](file://framework/kernel/refs.py#L65-L78)

### 为什么顺序不能改

`agent.py` 注释明确指出：`prompt`（静态任务书）→ `system(data)`（契约与动态内容）→ `skills`（领域手册），并把手册放在最后。原因是某些任务会在 system 渲染中产出“小节标题 + 正文”，如果后面再插入其他内容，会把契约正文割裂。因此技能手册必须紧接其后。

### 哪些任务默认携带哪些技能

仓库中的任务夹具没有显式挂载全局 `skills/` 下的文件，也没有在 `AgentSpec.skills` 中出现 `drawing` 或 `task_mcp`。这意味着：

- `skills/*.md` 当前属于**可选的全局领域知识库**；
- 是否生效取决于 `AgentSpec.skills`；
- 如果要让某任务默认携带某技能，应在对应的 step 声明中加入技能名。

测试夹具中的流程展示了 `AgentSpec` 的完整声明面，包括 `contract`、`system`、`stop_when`、`refresh`、`episodes`、`refresh_every`、`writes` 与模型参数。其中并未包含 `skills`，因此它是验证其他字段的夹具，而不是技能绑定示例。

**本节来源**
- [framework/kernel/agent.py:120-155](file://framework/kernel/agent.py#L120-L155)
- [framework/kernel/spec.py:140-180](file://framework/kernel/spec.py#L140-L180)
- [tests/fixtures/flow_yaml_features/flow.yaml:20-55](file://tests/fixtures/flow_yaml_features/flow.yaml#L20-L55)
- [tests/fixtures/flow_yaml_features/2_agent/system.py:1-9](file://tests/fixtures/flow_yaml_features/2_agent/system.py#L1-L9)

## 加载后的 LLM 上下文片段

### 内联部分

当声明了 `skills=("drawing", "task_mcp")` 时，`skills_block()` 会返回一个以 `## 技能手册：drawing` 开头的段落，然后紧跟 `drawing.md` 的全部正文。

若只有一份技能，不会产生额外提示；若有第二份及以后，头部会追加一条“可按需加载”的指引，并给出工具名。

### 渐进式披露行为

| 技能数量 | 放入 system 的内容 | 是否暴露 `load_skill` |
|---|---|---|
| 0 | 无技能段 | 否 |
| 1 | 第一份技能全文 | 否 |
| 2 及以上 | 第一份技能全文 | 是 |

多份技能的工具描述由 `agent.py` 中的 `_load_skill_tool()` 生成，可用技能列表来自 `spec.skills`。该工具要求传入 `name`，且必须是当前 pool 中的名字；否则会返回错误说明与可用列表，而不是抛出异常。

### 工具入参约束

| 检查 | 失败表现 |
|---|---|
| `name` 为空 | 返回错误与可用列表 |
| `name` 不在 pool 中 | 返回错误并列出允许值 |
| 路径不存在 | 返回 `SkillNotFound` 及其消息 |
| 文件不是 UTF-8 | 返回 `UnicodeDecodeError` 相关消息 |

这些失败都在模型调用范围内处理，不会让整个 agent 步立刻中断。

### 实际上下文结构示意

由于本文不复制源文件正文，下面用结构表示加载完成后的提示词组成：

| 序号 | 组成部分 | 来源 |
|---|---|---|
| 1 | 静态任务书 | `AgentSpec.prompt` |
| 2 | 动态系统指令 | `AgentSpec.render_system(data)` |
| 3 | 技能标题段 | `skills_block()` |
| 4 | 第一份技能正文 | `load_skill_text(first)` |
| 5 | 其它技能加载指引 | `SKILL_TOOL_NAME` 说明 |
| 6 | tools 与 observation 历史 | 工具循环阶段 |

第 5 步仅在技能数大于 1 时出现。

**本节来源**
- [framework/kernel/skills.py:88-118](file://framework/kernel/skills.py#L88-L118)
- [framework/kernel/agent.py:65-95](file://framework/kernel/agent.py#L65-L95)

## 新增全局技能的完整步骤

### 步骤一：创建文件

在仓库根的 `skills/` 下新建 `.md`，例如 `skills/my_skill.md`。文件名将直接成为技能名。

### 步骤二：添加 front matter

至少包含：

- `name`
- `description`

### 步骤三：组织可检索的小节

建议结构：

1. 何时加载
2. 强制规则
3. 禁止行为
4. 最小可执行动线
5. 与其他技能或名词术语的配合

### 步骤四：在任务中声明

在对应 `AgentSpec` 的 `skills` 中加入文件短名，不要加 `.md`。如果需要任务私有版本，放到 `<任务包>/skill/` 目录下同名位置，它就会覆盖全局文件。

### 步骤五：选择是否需要多技能渐进披露

| 场景 | 做法 |
|---|---|
| 只需一份手册 | `skills=("my_skill",)` |
| 手册很大或有多份 | 列出所有名称，让框架注入 `load_skill` |
| 想保持旧行为不变 | 只声明第一份 |

### 步骤六：验证方式

| 验证目标 | 方法 |
|---|---|
| 路径正确 | 观察是否抛出 `SkillNotFound` 及候选清单 |
| 编码正确 | 确认保存为 UTF-8，避免 `UnicodeDecodeError` |
| 确实内联 | 检查提示词前部是否出现 `## 技能手册：` |
| 第二份是否延迟 | 确认只有第一份在 system 中，其余走工具 |
| 任务私有是否覆盖 | 在同名位置放新版本后再次加载 |

### 变更时不必重启服务

文件内容会通过 `(path, mtime)` 缓存判断。修改 `mtime` 后，下次读取会自动刷新，无需重启进程。

**本节来源**
- [framework/kernel/skills.py:45-118](file://framework/kernel/skills.py#L45-L118)
- [framework/kernel/agent.py:65-160](file://framework/kernel/agent.py#L65-L160)

## 依赖关系分析

```mermaid
graph TB
    Skills["skills.py"] --> Spec["spec.SkillNotFound"]
    Agent["agent.py"] --> Skills
    Agent --> Refs["refs.py"]
    Agent --> Spec
    Drawing["skills/drawing.md"] --> Agent
    TaskMcp["skills/task_mcp.md"] --> Agent
    Geometry["nouns/Geometry.md"] --> Tools["术语查询工具"]
```

| 依赖方向 | 含义 |
|---|---|
| `skills.py` 仅依赖 `spec.SkillNotFound` | 技能模块保持轻量，不反向依赖任务执行层 |
| `agent.py` 依赖 `skills.py` 和 `refs.py` | 提示词组装统一经过这两层 |
| `nouns/*.md` 不由 `skills.py` 载入 | 术语是独立知识层，需要工具或消费方主动查询 |
| `tasks/<包>/skill` 优先于 `skills/` | 任务私有权高于全局 |

**图表来源**
- [framework/kernel/skills.py:20-30](file://framework/kernel/skills.py#L20-L30)
- [framework/kernel/agent.py:25-40](file://framework/kernel/agent.py#L25-L40)
- [framework/kernel/refs.py:1-30](file://framework/kernel/refs.py#L1-L30)

## 常见问题排查

### 问题一：技能 Markdown 语法错误

症状：模型无法理解结构，或提示词排版断裂。

原因排查顺序：

| 检查项 | 建议 |
|---|---|
| 是否混用全角 Markdown 符号 | 使用英文半角 `#`、`*`、`-` |
| 是否缺少分隔的空行 | 表格、代码块前后留空行 |
| 是否嵌套三层以上无序列表 | 尽量拆成小节 |
| 是否夹带不可见字符 | 用编辑器显示不可见字符检查 |
| 是否保存为非 UTF-8 | 改为 UTF-8，允许 BOM |

如果问题发生在 `prompt` 而非 `skill`，应先看 `refs.py` 抛出的 `KernelError`，因为它承担任务书、代码、工具和文本引用的路径校验。

### 问题二：技能未生效

最常见原因是声明与实际位置不一致。

排查流程：

```mermaid
flowchart TD
    Found{"日志有 SkillNotFound 吗？"}
    Found -->|"是"| List["看“搜过”里的每一条路径"]
    List --> FixPath{"路径拼错？"}
    FixPath -->|"是"| Correct["修正声明或放置位置"]
    FixPath -->|"否"| CheckEncoding["检查 UTF-8 编码"]
    Found -->|"否"| CheckSpec{"AgentSpec.skills 为空？"}
    CheckSpec -->|"是"| Declare["在 steps.agent 中增加 skills"]
    CheckSpec -->|"否"| CheckBaseDir{"任务 base_dir 是否正确？"}
    CheckBaseDir -->|"否"| FixBase["修复 flow.yaml 中文件夹声明"]
    CheckBaseDir -->|"是"| Reload["编辑文件后重新触发一次 agent 步"]
```

**图表来源**
- [framework/kernel/skills.py:60-85](file://framework/kernel/skills.py#L60-L85)
- [framework/kernel/refs.py:40-80](file://framework/kernel/refs.py#L40-L80)
- [framework/kernel/agent.py:120-155](file://framework/kernel/agent.py#L120-L155)

另外注意：

- `tasks/<包>/skill/<name>.md` 会覆盖 `skills/<name>.md`；
- 名称末尾的 `.md` 会被剥离；
- 空字符串和没有扩展名的普通目录名不会被当成文件路径；
- `base_dir` 来源于 workflow，间接受步骤所在文件夹影响。

### 问题三：Nouns 未被 LLM 引用

这说明 Nouns 没有被自动装载。

排查要点：

| 现象 | 原因 |
|---|---|
| `lookup_noun` 报未找到 | `nouns/` 未注册进该工具的词典来源 |
| 提示词里没有几何术语 | `nouns/Geometry.md` 不会由 `skills.py` 自动注入 |
| 同一词在不同工具行为不同 | 各工具维护各自的检索范围 |
| 前端看不到词条 | 前端与后端名词索引不一定共用同一个读取入口 |

解决方案不是改 `AgentSpec.skills`，而是更新术语查询工具读取 `nouns/` 的路径、索引策略和 `name` 字段。如果希望模型**直接阅读整篇名词表**，才应考虑把它加入 `skills`，但这通常会扩大上下文成本。

### 问题四：第二份技能始终没被调用

`skills_block()` 只会返回 `[first]`，多余的名字只是留在 `pool` 里。模型是否调用工具取决于：

- 提示词里是否有调用指引；
- 工具描述是否出现在当前 tool list；
- 第一轮系统提示是否已经够长、导致第二轮被截断；
- 模型是否认为已有足够信息。

若怀疑工具未暴露，可查看 `tools_for()` 与 `_load_skill_tool()` 之间是否存在短路返回。

**本节来源**
- [framework/kernel/skills.py:60-118](file://framework/kernel/skills.py#L60-L118)
- [framework/kernel/agent.py:65-105](file://framework/kernel/agent.py#L65-L105)

## 性能与缓存特性

| 特性 | 行为 | 影响 |
|---|---|---|
| 路径缓存 | `_CACHE[str(path)] = (mtime, text)` | 同次运行中重复加载同一技能不重复读盘 |
| mtime 校验 | 文件修改后缓存失效 | 支持热更新 |
| 编码缓冲 | 只读一次，失败抛 `SkillNotFound` | 编码错误集中展示 |
| 提示词值截断 | 单个值超过 `PROMPT_VALUE_CHARS` 时被截断 | 防止整份运行态撑爆上下文 |
| 渐进式披露 | 第二份起走 `load_skill` | 节省首轮 context，也降低无效技能对模型的干扰 |
| 文件句柄 | 使用 `read_text` 单次加载 | 不会把整个技能库常驻内存 |

对于超大技能文档，推荐采用**第一份给总纲与约束、第二份开始给详细参考**的方式。这样即使第一轮被截断，也能拿到最重要的行为规范。

`sanitize_state()` 还会对超出 `PROMPT_VALUE_CHARS` 的值附加字符总数摘要，使模型在不需要细读时仍能看到体量信息。

**本节来源**
- [framework/kernel/skills.py:27-118](file://framework/kernel/skills.py#L27-L118)
- [framework/kernel/agent.py:35-40](file://framework/kernel/agent.py#L35-L40)

## 结论与最佳实践清单

本次分析的核心结论如下：

1. 技能加载是框架能力，任务侧只能声明，不应重复实现文件查找与提示词拼接。
2. 搜索优先级为任务私有 `skill/` 先于全局 `skills/`；文件直引则跳过常规搜索。
3. `prompt` → `system(data)` → `skills` 的顺序不可随意调换。
4. 多份技能时使用渐进式披露，把最大成本留给真正需要的模型回合。
5. `nouns/` 不属于 `skills.py` 的自动扫描范围，应通过查询工具消费。
6. 技能文件应保存为 UTF-8，并以 `name`、`description` 开头，用清晰小节替代大段落。
7. 故障排查首选 `SkillNotFound` 的候选清单；未生效通常来自声明缺失、路径不规范或命名后缀处理差异。
8. 新全局技能的正确流程是：新建 `skills/<name>.md` → 编写规范 → 在 `AgentSpec.skills` 声明 → 验证提示词片段 → 必要时补充第二份详细手册。

**本节来源**
- [framework/kernel/skills.py:1-118](file://framework/kernel/skills.py#L1-L118)
- [framework/kernel/agent.py:120-160](file://framework/kernel/agent.py#L120-L160)
- [framework/kernel/spec.py:140-180](file://framework/kernel/spec.py#L140-L180)
- [skills/drawing.md:1-69](file://skills/drawing.md#L1-L69)
- [nouns/Geometry.md:1-36](file://nouns/Geometry.md#L1-L36)