# 任务层（tasks/）

<cite>
**本文档引用的文件**   
- [docs/15-task-abi.md](file://docs/15-task-abi.md)
- [devtools/new_task.py](file://devtools/new_task.py)
- [devtools/verify_task.py](file://devtools/verify_task.py)
- [tasks/demo_budget_split/form.py](file://tasks/demo_budget_split/form.py)
- [tasks/demo_hello_gate/flow/_shared/lifecycle.py](file://tasks/demo_hello_gate/flow/_shared/lifecycle.py)
- [tasks/demo_hello_gate/flow/_shared/rule.py](file://tasks/demo_hello_gate/flow/_shared/rule.py)
- [tasks/demo_panel_review/task.yaml](file://tasks/demo_panel_review/task.yaml)
- [tasks/demo_panel_review/panel_strict/rule.py](file://tasks/demo_panel_review/panel_strict/rule.py)
- [tasks/demo_panel_review/panel_loose/rule.py](file://tasks/demo_panel_review/panel_loose/rule.py)
- [tests/test_example_budget_split.py](file://tests/test_example_budget_split.py)
- [tests/test_example_panel_review.py](file://tests/test_example_panel_review.py)
- [tests/test_scaffold.py](file://tests/test_scaffold.py)
</cite>

## 目录

1. [引言](#引言)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [示例任务分工与能力覆盖](#示例任务分工与能力覆盖)
6. [新建与自检全流程](#新建与自检全流程)
7. [依赖关系分析](#依赖关系分析)
8. [性能考量](#性能考量)
9. [故障排查指南](#故障排查指南)
10. [结论](#结论)

## 引言

`tasks/` 目录是框架的任务包仓库。每个子目录是一个可被前端与命令行直接选用的任务，其职责可以一句话概括：**声明自己、定义步骤、提供输入表单和判据，其余由 `framework/` 统一调度**。

文档目标是“只看任务层”：它约定了什么、三个示例分别演示什么能力、如何从 `new_task.py` 起一个新任务、如何用 `verify_task.py` 自检、以及如何让这些任务在前端运行。任务作者通常不需要读 `framework/` 内部实现，只需要遵守 `docs/15-task-abi.md` 中钉住的公开契约。

## 项目结构

任务层按“一个 id 一个目录”组织，约定如下：

| 位置 | 用途 | 是否可选 |
|---|---|---|
| `task.yaml` | 注册键、`id`、`name`、`description`、`flow`、`workdir`、`tags`，以及 `env:` / `variants:` | 必选；`id` 必须等于目录名 |
| `flow/flow.yaml` | 步骤顺序、`needs` / `sees` / `delivers`、`model:`、容错、`refresh` / `stop_when` / `teardown` | 由 `flow:` 指定 |
| `flow/<n_stage>/step.py` | code 步入口，签名 `run(io, env)` | code 步必选 |
| `flow/<n_stage>/contract.py` | agent 步的 `Record` 输出契约 | agent 步常用 |
| `flow/<n_stage>/prompt.py` | agent 步第一次发送的静态提示词 | agent 步常用 |
| `flow/<n_name>/instruction.py` | 每次刷新时按事实重算的指令文本 | agent 步常用 |
| `flow/<n_stage>/tool/*.py` | agent 步工具，暴露 `make_tools(data, env, io)` | 可选；不存在表示不带工具 |
| `flow/<n_stage>/skill/*.md` | agent 步的作业手册 | 可选 |
| `form.py` | 宿主契约：`load_base` / `parse_input_data` / `import_report` / `collect_values` / `serialize_input_data` / `sync_session_files` | 有表单的任务需要 |
| `env.py` | 可选工作区包装对象，导出 `build_env(base)` | 可选 |
| `_shared/` | 代码无法 import 的步骤之间共享的唯一口径 | 推荐 |

```mermaid
graph TB
    A["任务目录 tasks/id"] --> B["task.yaml<br/>注册元信息 + variants"]
    A --> C["flow/flow.yaml<br/>步骤声明"]
    A --> D["form.py<br/>宿主契约"]
    A --> E["env.py<br/>可选 Env 包装"]
    C --> F["flow/n_code/step.py"]
    C --> G["flow/n_agent/"]
    G --> G1["contract.py"]
    G --> G2["prompt.py"]
    G --> G3["instruction.py"]
    G --> G4["tool/tools.py"]
    A --> H["_shared/rule.py<br/>唯一口径"]
    I["devtools/new_task.py"] --> A
    J["devtools/verify_task.py"] --> A
```

**图表来源**
- [docs/15-task-abi.md:1-153](file://docs/15-task-abi.md#L1-L153)
- [devtools/new_task.py:1-60](file://devtools/new_task.py#L1-L60)
- [devtools/verify_task.py:1-25](file://devtools/verify_task.py#L1-L25)

**章节来源**
- [docs/15-task-abi.md:1-40](file://docs/15-task-abi.md#L1-L40)
- [devtools/new_task.py:1-60](file://devtools/new_task.py#L1-L60)

## 核心组件

任务层的“核心”不是某个 Python 类，而是四组契约：

### 任务 ABI 总表

| # | 接口 | 形状 | 备注 |
|---|---|---|---|
| 1 | `task.yaml` | `id/name/description/flow/workdir/form/tags`，可选 `env:` / `variants:` | `id` 必须等于目录名 |
| 2 | `flow/flow.yaml` | 顺序、`needs/sees/delivers`、`deliverables`、`console`、容错、`model:`、`refresh/stop_when/teardown` | 见 `docs/09` |
| 3 | code 步 | `def run(io, env) -> dict` | `env` 见 §3 |
| 4 | 钩子 | `refresh`、`refresh.py:note`、`stop_when`、`park`、`teardown` | 名字与时机由 flow.yaml 决定 |
| 5 | 工具工厂 | `make_tools(data, env, io) -> list[ToolSpec]` | 仅 agent 步 |
| 6 | 输出契约 | `RECORD = Record(...)` | 从 `framework.api` 导入 |
| 7 | 表单 | `collect_values` / `sync_session_files` | 与 step 共用门面 |
| 8 | 唯一 import 面 | `from framework.api import ...` | 内部模块一律视为违约 |

ABI 明确禁止任务写死 `io.ctx` / `io.step` / `io.workflow` / `io.data` / `io.artifact`、手拼 `task_console*` 事件、`ctx.emit`、以及从 `framework.llm_node` 直接拉取节点运行逻辑。

**章节来源**
- [docs/15-task-abi.md:1-40](file://docs/15-task-abi.md#L1-L40)
- [docs/15-task-abi.md:135-153](file://docs/15-task-abi.md#L135-L153)

### StepIO 门面的边界

`io` 是步骤能看到的唯一对象。它对外暴露数据、界面播报、产物登记、交互、路径、程序与表单相关方法，而 `ctx` / `step` / `workflow` / `data` 这类运行时对象在任务侧不可直接访问。

特别需要注意三条边界：

1. **产物登记只走 `io.deliver(file)`**，底层 `io.artifact` 供框架使用，任务不碰。
2. **共享口径不能抄**：步骤文件夹像 `1_read`、`2_agent` 不是合法 Python 包名，彼此只能用 `framework.api.load_sibling(__file__, "../_shared/rule.py")` 按路径加载。
3. **`progress` 文案不能用 emoji**：行首 marker 会被前端剥离并换成内联 sprite 图标，中间出现的字符原样上屏；新增 marker 必须同时改 `index.html` 与 `app.js`。

**章节来源**
- [docs/15-task-abi.md:34-70](file://docs/15-task-abi.md#L34-L70)

### 运行期对象：EnvBase 与任务 env

框架在 `load_flow` 之前准备底座，任务可以选一层包装：

- `task.yaml` 顶部写 `env: env.py:build_env`；不写时步骤拿到的是框架内置底座。
- 任务 `env.py` 导出 `build_env(base)`，返回任意对象。
- 底座提供任务 id、包目录、会话与工作目录、产物目录、上传目录、变体名、工具目录，以及 `notify(text, kind)` 与 `zwcad_bindings()`。
- `refresh.py:note` 里的 `before` / `after` 传的是**原值**，任务只能读，不能改运行态。

流程结束时的 `teardown` 在 `Workflow.run` 的 `finally` 中调用，失败与中止也算跑完，因此收尾函数不能抛异常。

**章节来源**
- [docs/15-task-abi.md:72-104](file://docs/15-task-abi.md#L72-L104)
- [tasks/demo_hello_gate/flow/_shared/lifecycle.py:1-32](file://tasks/demo_hello_gate/flow/_shared/lifecycle.py#L1-L32)

### flow.yaml 声明面

- `framework/kernel/flow_schema.py` 是唯一白名单，`prompt:`、`instruction:`、`tools:`、`skill:` 不是 yaml 键，写了立即报错。
- `needs` / `sees` / `delivers` 会归一为元组，`sees` 必须在加载期覆盖 `needs`。
- `type: collab` 可从 yaml 声明角色、闸门、停机等属性；`task.yaml.variants:` 展开后得到多个可见条目。
- 步骤类型与键的不一致也会在校验阶段报错。

**章节来源**
- [docs/15-task-abi.md:104-135](file://docs/15-task-abi.md#L104-L135)

## 架构总览

下面的图展示任务层与前端、框架之间的单向边界：前端读取声明和事件，任务通过 ABI 只接触 `framework/api`，不负责装配流程。

```mermaid
sequenceDiagram
    participant User as "用户"
    participant Frontend as "前端面板"
    participant Registry as "框架注册器"
    participant TaskYaml as "task.yaml"
    participant FlowYaml as "flow/flow.yaml"
    participant Steps as "步骤 step.py 或 agent 配置"
    participant Shared as "_shared 与 form.py/env.py"
    
    User->>Frontend: 点击任务
    Frontend->>Registry: 解析任务列表
    Registry-->>Frontend: manifest + 步骤声明
    Note over Registry,TaskYaml: 注册只认 task.yaml
    Frontend->>FlowYaml: 读取 steps / needs / delivers
    Frontend->>Steps: 启动第一步
    Steps->>Shared: load_sibling 读取口径/规则
    Steps-->>Frontend: deliver + console 事件
    Steps-->>FlowYaml: 按 refresh / stop_when / teardown 收口
```

**图表来源**
- [docs/15-task-abi.md:1-135](file://docs/15-task-abi.md#L1-L135)
- [devtools/verify_task.py:70-120](file://devtools/verify_task.py#L70-L120)

## 示例任务分工与能力覆盖

三个示例分别承担不同责任，合在一起构成任务层的完整能力地图。

### 示例一：demo_hello_gate —— code → agent → code，带生命周期闭环

这个示例演示了一条最小但完整的三步线：

1. **read**：code 步，生成上游数据。
2. **agent**：模型步，产出 `value`；工具负责提交候选，`_shared/rule.py` 给出唯一判定公式，`_shared/lifecycle.py` 演示 `teardown`。
3. **check**：code 步，用同一份口径做最终校验。

它的重点不是“模型能问”，而是三件事：

- **迭代范式开箱可用**：模板写出 `refresh`、`stop_when`、`refresh_every: round` 与 `progress`，避免 `episodes` 退化成“同一份上下文重复问 N 遍”。
- **工具与刷新钩子共用唯一口径**：`_shared/rule.py` 中的抛物线目标把峰值藏进变量，模型只能凭得分和方向猜测，因此每轮真提交才有效。
- **收尾演示 env 两副面孔**：没有写 `env:` 时收到框架底座 `EnvBase`，能直接调 `notify`；写入 `env:` 后收到任务自定义对象。收尾不能抛异常，否则会掩盖真正的失败原因。

```mermaid
flowchart TD
    Start(["流程开始"]) --> R1["1_read<br/>生成初始数据"]
    R1 --> A2["2_agent<br/>model + contract + tools + refresh"]
    A2 --> Check{"达标？"}
    Check -->|是| T3["3_check<br/>用 _shared/rule 再次校验"]
    Check -->|否| Refresh["按 refresh 回灌事实<br/>按 stop_when 决定是否继续"]
    Refresh --> A2
    T3 --> End(["teardown 收尾"])
```

**图表来源**
- [tasks/demo_hello_gate/flow/_shared/rule.py:1-52](file://tasks/demo_hello_gate/flow/_shared/rule.py#L1-L52)
- [tasks/demo_hello_gate/flow/_shared/lifecycle.py:1-32](file://tasks/demo_hello_gate/flow/_shared/lifecycle.py#L1-L32)

**章节来源**
- [tasks/demo_hello_gate/flow/_shared/rule.py:1-52](file://tasks/demo_hello_gate/flow/_shared/rule.py#L1-L52)
- [tasks/demo_hello_gate/flow/_shared/lifecycle.py:1-32](file://tasks/demo_hello_gate/flow/_shared/lifecycle.py#L1-L32)

### 示例二：demo_budget_split —— 宿主契约、多页表单、三种 checkpoint 问法与容错三件套

这是覆盖面最宽的一个示例，承担了以下独立特性验证：

#### form.py 的宿主契约

宿主通过名字查找六个函数，缺一不可：

| 函数 | 语义 |
|---|---|
| `load_base(path=None)` | 无参读到默认字典，给 path 则解析已有落盘配置 |
| `parse_input_data(text, name)` | 安全地以 AST 解析 `key = 字面量`，错误进入 notes |
| `import_report(parsed, base)` | 导入优先合并，再按范围兜底 |
| `collect_values(io, *, base, tool_dir, workdir)` | 多页表单入口，返回 `(值, 序列化文本)` |
| `serialize_input_data(values)` | 值变成可下载、下次可导入的 Python 风格文本 |
| `sync_session_files(io, wd, values)` | 同步上传件；示例没有上传件，返回空列表，但函数必须在 |

三个表单语义都在 `collect_values` 里落实：

1. 留空 = 沿用上一轮，而不是改成默认值。
2. `round_mode` 只是显隐开关，不参与计算。
3. 已导入文件的优先级高于表单。

#### multi_guide 与三种 checkpoint 问法

第 1 步用 `mode="multi_guide"` 弹出多页表单，每一页带 `title`、`prompt` 和字段描述；第 4 步则用三种交互式问法完成人在环：

- `choice`：从预设选项中选择。
- `ask_number`：要求数字答案。
- `ask_form`：带字段结构的表单。

端到端测试虽然能触发主链路，但由于 `fake_llm` 不调真实工具，这三种问法需要单独走到门面断言。

#### 容错三件套

| 特性 | 在本示例中的落点 |
|---|---|
| `optional` | 第 2 步“读换算表（可选）”和第 6 步“归档（可能失败）”即使缺资源也保持流程通过 |
| `default` | 换算表未提供时填充 `{}` |
| `retry` | “算分配”步允许重试一次 |

这三个容错方式不仅要被声明，还要保证下游步骤仍然能被正确驱动、`outputs/` 只产生该产生的产物。例如未达到下限时应只出草稿文件，达到标准时不应出现草稿。

#### io.console 与 io.program

“算分配”步既作为 agent 接收人类意见，又通过外部脚本计算结果。它演示了：

- `io.program(argv, ...)` 流式执行外部程序；
- `io.console(label)` 逐行喂入命令行面板；
- 脚本与 `_shared/rule.py` 的口径虽然是两份实现，但必须由断言保证结果一致。

```mermaid
flowchart TD
    Enter["collect_values 入口"] --> Base["load_base 取得基底"]
    Base --> ImportCheck{"有没有 pending_import？"}
    ImportCheck -->|有| MergeImport["导入优先合并，清理待导入标记"]
    ImportCheck -->|无| MultiPage["io.checkpoint multi_guide 弹出多页表单"]
    MergeImport --> MultiPage
    MultiPage --> Patch{"哪些字段非空？"}
    Patch -->|"round_mode 为空"| SkipFlag["排除显隐开关"]
    Patch -->|"其他字段"| ApplyPatch["与基底合并"]
    SkipFlag --> ParseWeight["字符串权重转字典"]
    ApplyPatch --> ParseWeight
    ParseWeight --> Return["返回 (values, serialize_text)"]
```

**图表来源**
- [tasks/demo_budget_split/form.py:1-184](file://tasks/demo_budget_split/form.py#L1-L184)

**章节来源**
- [tasks/demo_budget_split/form.py:1-184](file://tasks/demo_budget_split/form.py#L1-L184)
- [tests/test_example_budget_split.py:1-191](file://tests/test_example_budget_split.py#L1-L191)

### 示例三：demo_panel_review —— type: collab 与 variants 双口径

这个示例演示两类此前没有真实使用者的特性，因此自带“不只跑过、而且真的生效”的测试。

#### type: collab

评审团由三个角色组成：主笔、安全评审、成本评审。它的关键点包括：

- 只有 `deliverable_role` 即主笔的提交会进入 `payloads`；评审意见进 `transcript`。
- 排名由硬约束满足情况、质量分与违规条数共同决定。
- `stop` 钩子会在质量足够好时提前收手。
- `max_no_improvement` 轮没有改进时，要区分“到顶收敛”和“持续没进步”两种读数。
- instruction 钩子在每个 episode 前重新构造，确保角色看到最新事实。

```mermaid
stateDiagram-v2
    [*] --> 初稿
    初稿 --> 首轮 : 主笔提交
    首轮 --> 评审 : 安全评审与成本评审反馈
    评审 --> 下一轮 : max_no_improvement 未到
    评审 --> 提前停止 : good_enough
    评审 --> 超轮停止 : rounds_exhausted
    下一轮 --> 下一轮 : 仍有改进
    下一轮 --> 超轮停止 : 不再改进
    提前停止 --> 放行
    超轮停止 --> 放行
    放行 --> [*]
```

**图表来源**
- [tasks/demo_panel_review/task.yaml:1-36](file://tasks/demo_panel_review/task.yaml#L1-L36)
- [tasks/demo_panel_review/panel_strict/rule.py:1-13](file://tasks/demo_panel_review/panel_strict/rule.py#L1-L13)
- [tasks/demo_panel_review/panel_loose/rule.py:1-13](file://tasks/demo_panel_review/panel_loose/rule.py#L1-L13)

#### variants：一份流程、两套 rule.py

`task.yaml` 的 `variants:` 把同一个流程展开为三条可见条目：本体加两个变体。

| 变体 | `tool_dir` | 门槛 | 是否允许硬约束带 NG 放行 |
|---|---|---|---|
| 严口径 | `panel_strict` | 质量分不低于 85 | 必须全过 |
| 松口径 | `panel_loose` | 质量分不低于 55 | 允许 |

这两个变体的职责边界非常明确：**流程、角色、闸门都放在 `flow/` 下由两者共享，只有判据层放到各自的 rule.py**。如果差异蔓延到流程层面，就退化成“复制两个任务包各改各的”，这正是 ABI 反对的做法。

**章节来源**
- [tasks/demo_panel_review/task.yaml:1-36](file://tasks/demo_panel_review/task.yaml#L1-L36)
- [tasks/demo_panel_review/panel_strict/rule.py:1-13](file://tasks/demo_panel_review/panel_strict/rule.py#L1-L13)
- [tasks/demo_panel_review/panel_loose/rule.py:1-13](file://tasks/demo_panel_review/panel_loose/rule.py#L1-L13)
- [tests/test_example_panel_review.py:1-225](file://tests/test_example_panel_review.py#L1-L225)

## 新建与自检全流程

整个流程由两条 devtools 命令串起来：先生成，再自检。

```mermaid
sequenceDiagram
    participant Dev as "开发者"
    participant Scaffold as "new_task.py"
    participant Verify as "verify_task.py"
    participant Test as "生成的冒烟测试"
    participant Frontend as "前端"
    
    Dev->>Scaffold: python devtools/new_task.py my_task
    Scaffold-->>Dev: 创建 task.yaml / flow/flow.yaml / steps
    Dev->>Verify: python devtools/verify_task.py my_task --all
    Verify-->>Dev: 声明 / 实现 / 依赖 / 门面 lint 报告
    Dev->>Test: 运行 test_my_task.py
    Test-->>Dev: 假模型端到端冒烟通过
    Dev->>Frontend: 选择任务 id 并运行
```

### 第一步：用 new_task.py 生成空任务

脚手架会落在 `tasks/<id>/` 下面，产出：

- `task.yaml`：含 `id` / `name` / `flow` / `workdir`，**注册只靠这份声明，不出 Python 入口**。
- `flow/flow.yaml`：`needs` 已经串好。
- `flow/1_read/step.py` 与 `flow/3_report/step.py`：code 步模板。
- `flow/2_judge/`：agent 步配套目录，包含 `contract.py`、`prompt.py`、`instruction.py`、`refresh.py`、`skill/manual.md` 与 `tool/tools.py`。
- `flow/_shared/rule.py`：唯一口径，刷新钩子和工具共用。
- `tests/test_<id>.py`：假模型的冒烟测试。

脚手架有几个硬性保护：不强制参数时拒绝覆盖已存在目录；`--agent` 写的步骤名必须存在；生成的 agent 模板会一次性写出 `refresh`、`stop_when`、`refresh_every`、`progress` 和 `nudge_after`，避免使用者误把 `episodes` 当迭代。

**章节来源**
- [devtools/new_task.py:1-100](file://devtools/new_task.py#L1-L100)
- [tests/test_scaffold.py:1-121](file://tests/test_scaffold.py#L1-L121)

### 第二步：用 verify_task.py 自检

自检的目标是判断任务包能否被框架拉起，**不跑 CAD、不连模型**。它会依次检查：

1. `task.yaml` 是否合法，`env:` 能否解析。
2. `flow.yaml` 是否过 schema。
3. code 步的 `run` 是否可调用，agent 步是否有 prompt/system、契约是否为 `Record`、collab 步角色与工具是否已解析。
4. `needs` 在**本步之前确实有人产出**，形成依赖闭合。
5. 产物声明是否与实现能力匹配。
6. 任务代码只接触门面，未引用框架内部。

典型用法包括只查单个 id、传任务包目录、批量检查全部任务，以及用 `--json` 拿机器可读结果。

```mermaid
flowchart TD
    Entry(["verify_task 入口"]) --> LoadManifest["manifest_for_dir 装配 task.yaml"]
    LoadManifest --> LoadFlow["load_flow(flow_dir)"]
    LoadFlow --> CheckSteps["检查每一步的实现与协议"]
    CheckSteps --> CheckDeps["检查 needs 依赖闭合"]
    CheckDeps --> CheckFacade["AST 检查门面边界"]
    CheckFacade --> Collect["收集 problems"]
    Collect --> Report{"有报错？"}
    Report -->|是| Fail["退出码 1 + 列出问题"]
    Report -->|否| Pass["打印步数与每步类型"]
```

**图表来源**
- [devtools/verify_task.py:1-176](file://devtools/verify_task.py#L1-L176)

**章节来源**
- [devtools/verify_task.py:1-176](file://devtools/verify_task.py#L1-L176)

### 第三步：让任务在前端运行

前端对任务包是“被动消费者”：它不会导入业务实现，只会消费两样东西——**步骤声明**和**事件**。所以新任务在前端可用的前提是：

1. `task.yaml` 中 `id` 与目录名一致。
2. `flow.yaml` 已通过 schema。
3. `verify_task.py --all` 报绿。
4. 生成的冒烟测试通过。

完成后，框架会先把任务列入前端任务清单，然后用户点任务即可建立会话、创建工作目录、按 `flow.yaml` 顺序执行业务步骤，并通过 `deliverables` 触发产物下载与状态播发。ABI 的前端守门是 `tests/test_frontend_inventory.py`：事件与控件不对账就会亮红灯。

**章节来源**
- [docs/15-task-abi.md:88-95](file://docs/15-task-abi.md#L88-L95)
- [docs/15-task-abi.md:146-153](file://docs/15-task-abi.md#L146-L153)

## 依赖关系分析

任务层内部的依赖是**严格单向**的：任务包依赖框架公开 API，不反向依赖应用层。

```mermaid
graph LR
    FrameworkApi["framework.api"] --> CodeStep["code 步 step.py"]
    FrameworkApi --> ToolFactory["agent 步 tool/tools.py"]
    FrameworkApi --> Form["form.py"]
    FrameworkApi --> Gateway["frameowrk/api::load_sibling"]
    SharedRule["_shared/rule.py"] --> ToolFactory
    SharedRule --> AgentRefresh["agent 步 refresh.py"]
    VerifyTask["devtools/verify_task.py"] --> Manifest["framework.describe.manifest"]
    VerifyTask --> FlowSchema["framework.kernel.flow_schema"]
    VerifyTask --> FacadeLint["devtools/lint_names.py"]
    NewTask["devtools/new_task.py"] --> TaskYaml["tasks/id/task.yaml"]
    Tests["tests/test_example_*.py"] --> RunTime["framework.testing + flow_yaml"]
```

**图表来源**
- [docs/15-task-abi.md:1-153](file://docs/15-task-abi.md#L1-L153)
- [devtools/verify_task.py:1-176](file://devtools/verify_task.py#L1-L176)
- [devtools/new_task.py:1-60](file://devtools/new_task.py#L1-L60)

几个关键的耦合点值得单独说明：

| 耦合点 | 方向 | 风险 |
|---|---|---|
| `form.py` 与宿主 | 任务 → 宿主 | 少一个名字，前端按钮不可点 |
| `_shared/rule.py` 与 refresh 及工具 | 多向按路径加载 | 抄两份就会漂成两种口径 |
| `variants.tool_dir` 与 publish 步 | yaml 声明 → 运行时 | 缺少 rule.py 时必须响，不能静默回落 |
| `task.yaml.id` 与文件系统 | 注册与磁盘 | 不一致直接导致注册失败 |
| `front` 与事件契约 | 前端 ↔ 框架 | 事件与控件错位会让 UI 整体失效 |

**章节来源**
- [tasks/demo_budget_split/form.py:1-25](file://tasks/demo_budget_split/form.py#L1-L25)
- [tasks/demo_hello_gate/flow/_shared/rule.py:1-15](file://tasks/demo_hello_gate/flow/_shared/rule.py#L1-L15)
- [tasks/demo_panel_review/task.yaml:1-36](file://tasks/demo_panel_review/task.yaml#L1-L36)

## 性能考量

任务层本身不包含重型缓存或异步队列，其性能特征主要来自 ABI 的设计取舍：

- **声明先于实现**：`manifest` / `load_flow` 只做读取与校验，前端列表渲染与后端初始化成本低。
- **工具按需发现**：`tool/*.py` 和 `skill/*.md` 是自动发现的补充材料，不写就不会参与解析。
- **刷新只读运行态**：`refresh.py:note` 的 `before` / `after` 只读原值，避免工具链里因副作用引发额外刷新。
- **早停优于穷举**：`demo_panel_review` 中的 `stop_reason=good_enough` 与 `demo_hello_gate` 中基于可达阈值的 `stop_when` 都把 token 消耗控制在“够就好”的边界内。
- **外部程序由 `io.program` 管理**：命令行面板是流式的，适合长时间计算的分配脚本，但超时与编码策略由 `kernel/console.py` 负责，任务侧不要再手工拼环境变量。
- **解释器槽位复用**：多条工具链通过 `settings.json` 中的槽位命名复用，不要在步骤里写死绝对路径。

[本节属于通用建议，不分析具体源文件]

## 故障排查指南

ABI 已经把所有常见违约分类到明确的“谁咬”的位置。

| 症状 | 可能原因 | 定位方式 |
|---|---|---|
| 前端看不到任务 | `task.yaml` 缺失、`id` 与目录名不符、写了 `entry:` | `tests/test_registry.py` / `verify_task.py` 装配阶段 |
| 步骤报 unknown key | `flow.yaml` 写了 `prompt:` / `instruction:` / `tools:` / `skill:` | `tests/test_flow_schema.py` |
| model 步找不到契约 | `contract.py` 里没有 `Record` | `verify_task.py` 对 `output.prompt_schema` 的检查 |
| 人没被拦住 | `io.check_stop` 没放在长循环里，或 checkpoint 的 mode 不符合预期 | `test_step_failure_modes.py` 与三类 ask 测试 |
| optional/default/retry 不生效 | 容错键没配在正确步骤上，或下游仍要求前置值 | `test_example_budget_split.py` 对三个容错用例的断言 |
| agent 步每轮都是第一轮的话 | 只配了 `episodes` 而没有 `refresh` / `refresh_every` | 脚手架自检与 docs/09 规则 1 |
| 评审结果两个结论一样 | 变体 rule.py 差异不够，或 `tool_dir` 没对应 | `test_example_panel_review.py` 中同一结果的比较断言 |
| 收尾覆盖了真正原因 | `teardown` 抛出异常 | 生命周期注释明确要求收尾不抛 |
| 界面上出现彩色 emoji 或未知 icon | `progress` 文案格式与 sprite 符号不匹配 | `tests/test_trace_icons.py` |

调试建议的顺序是：先跑 `python devtools/verify_task.py <任务> --json` 看装配阶段；再看对应的 `test_example_*`；最后用前端实际建会话，因为部分行为只在完整会话流中才会暴露。

**章节来源**
- [docs/15-task-abi.md:135-153](file://docs/15-task-abi.md#L135-L153)
- [tests/test_example_budget_split.py:1-191](file://tests/test_example_budget_split.py#L1-L191)
- [tests/test_example_panel_review.py:1-225](file://tests/test_example_panel_review.py#L1-L225)
- [tasks/demo_hello_gate/flow/_shared/lifecycle.py:1-32](file://tasks/demo_hello_gate/flow/_shared/lifecycle.py#L1-L32)

## 结论

`tasks/` 不是一个普通业务目录，而是一套用 YAML 声明、Python 实现 ABI、并由 devtools 与测试共同钉住的轻任务系统。理解它可以按四句话推进：

1. 任务只许写 `task.yaml`、`flow/flow.yaml`、`step.py`、`form.py`、`env.py` 和 `_shared/` 下的唯一口径。
2. `docs/15-task-abi.md` 是任务与框架之间唯一的公开契约，任何越界 import 或私有 `io.*` 都属于违约。
3. 三个示例分别覆盖生命周期闭环（demo_hello_gate）、宿主契约与容错体系（demo_budget_split），以及 collab 与 variants（demo_panel_review）。
4. 开发节奏应是：`new_task.py` 生成 → `verify_task.py` 自检 → 运行冒烟测试 → 在前端选择任务执行。

只要守住这三道防线——声明合法、实现只走门面、示例测试代表真实特性——任务就可以在不改动前端的前提下自由扩展。