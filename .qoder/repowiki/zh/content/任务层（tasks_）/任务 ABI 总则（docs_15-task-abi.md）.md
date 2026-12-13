# 任务 ABI 总则（docs/15-task-abi.md）

<cite>
**本文档引用的文件**
- [15-task-abi.md](file://docs/15-task-abi.md)
- [api.py](file://framework/api.py)
- [env.py](file://framework/kernel/env.py)
- [spec.py](file://framework/kernel/spec.py)
- [verify_task.py](file://devtools/verify_task.py)
- [test_layering.py](file://tests/test_layering.py)
- [test_registry.py](file://tests/test_registry.py)
- [test_flow_schema.py](file://tests/test_flow_schema.py)
- [_support.py](file://tests/_support.py)
- [test_example_budget_split.py](file://tests/test_example_budget_split.py)
- [task.yaml](file://tasks/demo_budget_split/task.yaml)
</cite>

## 目录

1. [引言](#引言)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能注意事项](#性能注意事项)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)
10. [附录：面向初学者的入口速查表](#附录面向初学者的入口速查表)

## 引言

`docs/15-task-abi.md` 定义的是“框架”与“任务包”之间的边界契约：前端可以不动，新任务作者只需要写声明、输入表单和步骤函数。文档明确划了三条线——任务不能摸 `framework/` 内部模块，框架不能认识任务的名字，两者之间只有 `framework/api.py` 这一张公开清单。任何越界行为都不是运行时问题，而是由 AST 扫描、schema 校验、注册表和加载期装配一起钉住的违约。

这份文档的目标是把它从“长说明”变成可执行的约定：先把任务作者真正需要知道的八件事放进一张速查表，再逐条解释每条约定的实现位置、被谁咬住、以及踩坑后应该看哪一行测试。

**本节不直接分析代码文件，因此不提供章节来源。**

## 项目结构

任务 ABI 的四个部分分布在仓库的不同位置：

```mermaid
graph TB
    A["docs/15-task-abi.md<br/>公开契约"] --> B["framework/api.py<br/>唯一 import 面"]
    A --> C["framework/kernel/env.py<br/>EnvBase 底座"]
    A --> D["framework/kernel/spec.py<br/>StepDecl / AgentSpec / Workflow"]
    A --> E["devtools/verify_task.py<br/>声明 + 解析 + 门面 lint"]
    A --> F["tests/test_flow_schema.py<br/>flow.yaml 白名单"]
    A --> G["tests/test_layering.py<br/>分层方向守门"]
    A --> H["tests/test_registry.py<br/>注册契约"]
    B --> I["framework/kernel/engine.py<br/>StepIO 门面"]
    B --> J["framework/contract.py<br/>Record / Field"]
    A --> K["tasks/<id>/task.yaml<br/>任务元数据"]
    A --> L["tasks/<id>/flow/flow.yaml<br/>顺序与键契约"]
    A --> M["tasks/<id>/env.py<br/>可选增强 EnvBase"]
```

**图示来源**
- [15-task-abi.md:5-146](file://docs/15-task-abi.md#L5-L146)
- [api.py:1-69](file://framework/api.py#L1-L69)
- [env.py:1-100](file://framework/kernel/env.py#L1-L100)

任务包目录本身遵循简单约定：根目录放 `task.yaml`，`form.py` 与 `env.py` 可选；流程目录固定为 `flow/`，里面按序号子目录组织每个 step，共享逻辑放在 `_shared/`。示例任务 `demo_budget_split` 的 `task.yaml` 展示了完整的声明字段家族，包括 `flow`、`form`、`env`、`workdir`、`tags`。

**节来源**
- [task.yaml:1-22](file://tasks/demo_budget_split/task.yaml#L1-L22)
- [_support.py:38-56](file://tests/_support.py#L38-L56)

## 核心组件

ABI 的八件套不是八个独立文件，而是同一份契约上的八个观察点：

| 编号 | 接口 | 形状与位置 | 关键约束 |
|---|---|---|---|
| 1 | 任务包元数据 | `tasks/<id>/task.yaml` 中的 `id/name/description/flow/workdir/form/tags`，可选 `env:` / `variants:` | `id` 必须等于目录名，注册期即校验 |
| 2 | 流程声明 | `tasks/<id>/flow/flow.yaml` | `needs/sees/delivers`、`deliverables`、容错、`console`、`model:`、钩子 |
| 3 | code 步实现 | `flow/<n>_*/step.py` 中的 `def run(io, env) -> dict` | `io` 是唯一可见对象 |
| 4 | 生命周期钩子 | `refresh` / `refresh.py:note` / `stop_when` / `park` / `teardown` | 名字与时机完全由 `flow.yaml` 决定 |
| 5 | 工具工厂 | `make_tools(data, env, io) -> list[ToolSpec]` | 仅 agent 步；`io` 不存进跨步的 `env` |
| 6 | 输出契约 | `RECORD = Record(...)` | 来自 `framework.api`，模型结果由此归一 |
| 7 | 表单宿主 | `collect_values(io, ...)` / `sync_session_files(io, ...)` | 与 step 共用 `io` 门面 |
| 8 | 唯一 import 面 | `from framework.api import ...` | 导入内部模块即被 lint 红掉 |

其中第 5 条的实现落点在 `AgentSpec.tools_for`：`tools` 既可以是 `list[ToolSpec]`，也可以是 `callable(data, env, io) -> list`，或 `"flow/.../tool/*.py:make_tools"` 的可调用引用。参数顺序很严格，且 `io` 只在**当前 agent 步**有效——如果把它挂到 `env` 上，不同 agent 步会串起同一个门面，这正是 AB i 用“不要改运行态”这个约束要挡住的问题。

`io.decl()` 返回 `StepDecl`，包含 `name/kind/deliverables/episodes/writes`；`files(optional=...)` 能按必出/可选两类筛文件名，避免步骤去拼字符串猜交付物。`io.flow()` 一次性拿到整条流程的只读声明列表，适合“本流程里还有哪个我没处理的产物”这类诊断逻辑。

**节来源**
- [api.py:1-69](file://framework/api.py#L1-L69)
- [spec.py:57-101](file://framework/kernel/spec.py#L57-L101)
- [spec.py:122-200](file://framework/kernel/spec.py#L122-L200)

## 架构总览

任务侧的代码与平台侧的数据流可以分成四段：声明装载、环境构建、步骤执行、事件回报。`verify_task.verify` 把前两段拉到一起，先拿 `manifest_for_dir` 组装清单，再用 `load_flow` 做 schema 层解析，最后跑步骤解析、依赖闭合与门面 lint。

```mermaid
sequenceDiagram
    participant Author as "任务作者"
    participant Registry as "registry.discover()"
    participant Manifest as "describe.manifest"
    participant Schema as "flow_schema.normalize_step"
    participant Loader as "load_flow"
    participant Env as "build_base + build_env"
    participant Step as "step.run(io, env)"
    participant Verify as "verify_task.verify"

    Author->>Registry: 放置 task.yaml 与 flow/
    Registry->>Manifest: 读取 task.yaml
    Manifest-->>Registry: 任务描述信息
    Verify->>Manifest: manifest_for_dir(pkg)
    Verify->>Loader: load_flow(flow_dir)
    Loader->>Schema: normalize_step(row, idx)
    Schema-->>Loader: 标准化后的 Step
    Loader->>Env: build_base(ctx) → env_fn(base)
    Env-->>Loader: 原样透传的 env
    Loader-->>Verify: Workflow(steps, teardown)
    Verify->>Verify: _check_steps + _check_dependencies + _check_facade
    Verify-->>Author: {ok, problems, manifest}
```

**图示来源**
- [verify_task.py:88-130](file://devtools/verify_task.py#L88-L130)
- [verify_task.py:132-176](file://devtools/verify_task.py#L132-L176)

关键点在于 `build_base` 与 `load_flow` 的顺序：框架在 `load_flow` **之前**就把路径、会话目录、上传目录、`tool_dir` 和两个能力函数算出来，然后才让任务的 `env.py` 拿到底座、包一层可变对象。这样框架永远不需要知道任务自己起的变量叫什么，`run(io, env)`、`refresh(io, env)`、`make_tools(data, env, io)`、`stop_when(io, env)`、`teardown(env)` 的签名就是完整契约。

## 详细组件分析

### 门面 `StepIO` 的四类方法

`io` 是步骤唯一的公共入口，`ctx`/`step`/`workflow`/`data` 等底层属性在实现里带下划线前缀对外不可见。文档把它们按职责切成四类：

| 分类 | 方法族 | 语义要点 |
|---|---|---|
| 数据 | `require` / `get` / `put` / `raw` | 读前一步产出；`require` 不存在时按策略失败，`put` 写入本步骤命名空间 |
| 界面 | `progress(text, kind)` / `deliver(file)` / `collect_products(workdir)` | `deliver` 登记产物，`collect_products` 按 `deliverables` 搬运外部程序产出 |
| 声明 | `decl()` / `flow()` | 返回 `StepDecl`，含 `name/kind/deliverables/episodes/writes/files()` |
| 交互 | `ask` / `ask_form` / `ask_number` / `checkpoint` / `check_stop` / `with io.parked()` | 人在环与中止；`parked()` 退出时必须恢复 |
| 路径 | `outputs_dir()` / `session_dir()` / `data_dir()` / `task_dir()` | 都由 `EnvBase` 提供，禁止硬拼 |
| 程序 | `program(argv, **kw)` / `console(label, cmdline=...)` | 走 `kernel/console.py` 的流式终端协议 |
| 表单 | `pending_import` / `pending_import_name` | 由宿主暂存的 input_data 导入槽位 |

`progress` 有一条容易被忽略的文本纪律：文案里不许写 emoji，因为前端图标全部来自内联 sprite，只能靠行首 marker 换图标；行首以外的符号会被原样打印出去，成为界面上唯一一个无法被规则处理的位置。事件也只有一个真实通道——`task_console_begin` / `console` / `end`，任务只能往 `Console.write` 中追加行，手拼 `task_console*` 是违约。

```mermaid
flowchart TD
    Start(["步骤开始"]) --> Classify["识别 executor：code / llm / collab"]
    Classify --> Code{"executor == code？"}
    Code -->|是| BuildIOLoop["构造 StepIO<br/>require/get/put/raw<br/>progress/collect_products/deliver<br/>decl/flow<br/>ask/checkpoint/check_stop/parked<br/>program/console"]
    Code -->|否| Agent["llm / collab 走 AgentSpec<br/>prompt/system/skill/tools/output<br/>refresh_every / stop_when"]
    BuildIOLoop --> Exec["调用 step.run(io, env)"]
    Exec --> Deliver{"是否声明 deliverables？"}
    Deliver -->|是| Register["io.deliver 点名登记"]
    Deliver -->|否| Done(["步骤结束"])
    Register --> Done
    Agent --> ToolCall{"工具是否产生事实变化？"}
    ToolCall -->|是| Refresh["refresh_every=round 插事实更新"]
    ToolCall -->|否| Continue["继续下一轮或 episode"]
    Continue --> Refresh
    Refresh --> Done
```

**图示来源**
- [spec.py:57-101](file://framework/kernel/spec.py#L57-L101)
- [spec.py:122-200](file://framework/kernel/spec.py#L122-L200)

这里没有给出 `StepIO` 的具体实现位置，因为它在当前已分析的片段里只是通过 `framework/api.py` 暴露的类型标注；真正的门面方法定义在引擎层的 `StepIO` 中，而 `api.py` 只做 re-export，不承载业务逻辑。

**节来源**
- [15-task-abi.md:40-75](file://docs/15-task-abi.md#L40-L75)
- [api.py:34-69](file://framework/api.py#L34-L69)

### 四条明确的禁止约定

AB i 最锋利的部分是“不能做什么”。它们不是建议，而是能被自动检查的违规点：

1. 任务代码不得读 `io.ctx`、`io.step`、`io.workflow`、`io.data`、`io.artifact`。这些是私有实现细节，改了字段名就会静默失效，所以文档要求只能通过公开方法与声明对象访问。
2. 不得手写 `task_console*` 事件。控制台事件的发布者只有 `framework/kernel/console.py`。
3. 不得调用 `ctx.emit`。
4. 不得 `from framework.llm_node import run_node`。

`framework/api.py` 的模块文档本身列出了这四条作为对比示例，并指出 `tests/test_task_facade.py` 会通过 AST 扫描 `tasks/**` 的 import 发现违规，例外表 `IMPORT_EXCEPTIONS` 目前为空。`devtools/lint_names.py` 被 `verify_task._check_facade` 动态载入执行，返回的 `undefined` 和 `paths` 条目都会变成失败项。

### 共享装载约定：为什么不能用 `1_read` / `2_agent`

`load_sibling(__file__, "../_shared/rule.py")` 解决的是一个很具体的工程问题：流程文件夹的命名是数字前缀加下划线，这在 Python 语法上根本不是合法包名，所以 `import tasks.<id>.flow._shared.rule` 这条路不通，只能按相对路径装载。之所以把它收敛到 `framework/api.load_sibling` 这一个入口，是因为仓库里曾经出现过三份各自的 loader 实现，每多一份就多一个容易漂移的复制源；统一之后，步骤之间、步骤与 `_shared/` 之间的导入路径都走同一份逻辑，并且传入 `__file__` 后与 `cwd` 无关，脚本可以从任意工作目录触发。

这也解释了“任务不自己 `load_flow`”这条边界的另一层含义：`load_flow` 负责把 `flow.yaml` 转换成 `Workflow` + 标准 `Step` 对象，同时挂载 `base_dir` 给 prompt/ref 解析器使用。如果任务自己去调它，就会出现两套解析口径，以及“任务代码什么时候能拿到 `base_dir`”这种顺序问题。框架在 `build_base` 之后才 `load_flow`，任务自然拿不到。

```mermaid
flowchart LR
    A["flow/1_read/step.py"] --> B["load_sibling(__file__, \"../_shared/rule.py\")"]
    B --> C["按绝对路径定位同源目录"]
    C --> D["按文件名创建临时 module_spec"]
    D --> E["exec_module 后缓存到 sys.modules"]
    E --> F["得到可反复 import 的 rule 对象"]
    A -.->|禁止| G["import 1_read<br/>import 2_agent<br/>import 4_adjust.tool.stop"]
```

**图示来源**
- [api.py:57-69](file://framework/api.py#L57-L69)
- [test_example_budget_split.py:40-46](file://tests/test_example_budget_split.py#L40-L46)

`demo_budget_split` 正是通过 `load_sibling(FLOW / "_shared" / "rule.py", "rule.py")` 取得口径函数，并用同样的方式在测试里加载工具链与环境包装器，证明这条能力确实需要被真实任务消费。

**节来源**
- [15-task-abi.md:77-87](file://docs/15-task-abi.md#L77-L87)
- [test_example_budget_split.py:126-146](file://tests/test_example_budget_split.py#L126-L146)

### `EnvBase` 只读字段与通知机制

`EnvBase` 是一个 frozen dataclass，提供 11 个只读字段与两个能力：

| 字段 | 含义 |
|---|---|
| `task_id` | 任务 id，等于目录名 |
| `pkg_dir` | `tasks/<id>/` |
| `flow_dir` | `tasks/<id>/flow/` |
| `session_dir` | 当前会话目录 |
| `sessions_root` | 历史会话的父级目录，供遍历旧会话 |
| `outputs_dir` | 会话下的输出目录 |
| `uploads_dir` | 会话下的上传目录 |
| `workdir` | 预建的会话工作目录 |
| `workdir_name` | 来自 `task.yaml.workdir` |
| `variant` | 变体 key，本体为空字符串 |
| `tool_dir` | 变体自带的工具链目录，可能为空 |
| `notify(text, kind)` | 向用户播报一行 |
| `zwcad_bindings()` | 每次现读当前 CAD 绑定 |

需要注意两条实现细节：第一，`notify` 被包在 `try/except` 里吞掉异常，因为“播报失败绝不能拖垮任务”，这与 `progress` 必须正确、但错误渠道可以宽松的态度一致；第二，`zwcad_bindings` 默认返回空列表，当宿主没有注入 `get_zwcad_bindings` 时也不会抛 `AttributeError`。

任务如果想在这之上叠加可变状态（比如 worker 引用、判定账本、已提交标记），正确的做法是在 `env.py` 里定义一个 dataclass，字段里包一份 `base: Any`，再暴露 `build_env(base) -> Env`。`demo_budget_split/task.yaml` 的 `env: env.py:build_env` 就是典型写法；如果没有写这一行，步骤直接收到 `EnvBase` 本身。

工作目录的幂等性也很关键：前端点击任务时会建会话目录，`start_task` 在建完会话目录之后再建 `<会话>/<workdir_name>/`，最后 `ensure_workdir(base)` 再幂等 `mkdir(parents=True, exist_ok=True)`。第一步只负责把工具链铺进去，所以任务可以在 `env.py` 里安全地 `ensure` 自己的子目录，不必担心重复执行改变文件布局。

**节来源**
- [env.py:48-100](file://framework/kernel/env.py#L48-L100)
- [task.yaml:1-22](file://tasks/demo_budget_split/task.yaml#L1-L22)

### `flow.yaml` 白名单与运行时校验

`framework/kernel/flow_schema.py` 是唯一真源。它的职责可以拆成五块：

1. **键白名单**：`prompt:`、`instruction:`、`tools:`、`skill:` 不在 yaml 键里生效，它们是按文件夹自动发现的；写在 yaml 里会报“不认识的键”。`pattern` 键也被明确从白名单删掉，因为解析与校验存在却无人读取，属于空转键。
2. **标量归一化**：`as_tuple` 会把 `str`、`None`、`list`、`tuple` 归一成 tuple，`set` 的去重特性也被保留；`float`/`int` 直接报错，空字符串也不允许。这意味着 `needs: workdir` 只会得到一个单元素序列，不会被拆成 `("w","o","r","k","d","i","r")`。
3. **超集约束**：`sees` 必须覆盖 `needs`，但某一步自己 `delivers` 出来的键不需要给模型提前看到，因为它还没算完。`sees: all` 被映射成一个特殊哨兵值，单独使用时才合法，一旦写成 `["all", "a"]` 或用在 `needs` 上就报错。
4. **类型一致性**：code 步不能写 `system`/`model` 这类 agent 专属键，agent 步写 `console: true` 只对 code 步合法，`type: collab` 必须有 `collab:` 块，agent 步和 collab 步不能同时声明协作块。
5. **协作与变体扩展点**：`normalize_collab` 把角色、`writes`、`submit` 映射成 `CollabSpec`，`task.yaml.variants` 的 `label`/`id`/`workdir`/`tool_dir`/`description` 通过 spec 层的 `Variant` 展开。

`test_sees_all_really_passes_everything_to_the_model` 是一条非常有价值的反向验证：它把 `K.run_node` 替换成假实现，往数据里塞三个键，断言 `base_state` 恰好是那三个键，从而确认“`sees: all` 是递全部而非空集合”。这说明 schema 层的规范化最终会影响运行期传给模型的事实字典，不能只靠单元测试里的断言覆盖。

```mermaid
flowchart TD
    Yaml["raw row from flow.yaml"] --> Tuple["as_tuple(what)：<br/>str → (x,) <br/>list/tuple → 去重tuple <br/>other → KernelError"]
    Tuple --> Type{"executor type"}
    Type -->|code| CheckCode["拒绝 system/model/tools/skill 等键"]
    Type -->|llm| CheckAgent["拒绝 console、collab；允许 model/instruction/tools/skill"]
    Type -->|collab| CheckCollab["必须有 roles；roles 非空且不重名"]
    CheckCode --> Sees["sees ⊇ needs<br/>sees: all 只能单独出现"]
    CheckAgent --> Sees
    CheckCollab --> Sees
    Sees --> Out["标准化 Step"]
```

**图示来源**
- [test_flow_schema.py:74-91](file://tests/test_flow_schema.py#L74-L91)
- [test_flow_schema.py:96-104](file://tests/test_flow_schema.py#L96-L104)
- [test_flow_schema.py:106-129](file://tests/test_flow_schema.py#L106-L129)
- [test_flow_schema.py:176-200](file://tests/test_flow_schema.py#L176-L200)

**节来源**
- [15-task-abi.md:102-114](file://docs/15-task-abi.md#L102-L114)
- [test_flow_schema.py:1-38](file://tests/test_flow_schema.py#L1-L38)

### 注册机制与配置注入点

注册表的设计原则是“零 Python 注册代码”。只要目录里放了 `task.yaml`，`registry.discover()` 就能把它加入列表；反之，以 `_` 或 `.` 开头的目录，以及名为 `kernel` 的目录都会被跳过。注册表的入口形状必须有一个可调用的 `run`，否则后续才会出问题，所以 `test_entry_points_at_a_real_runnable_task` 会在启动阶段做一次可调用性检查。

三个最容易踩的注册期错误：

| 错误 | 表现 | 错误提示要点 |
|---|---|---|
| `id` 与目录名不符 | 该目录不进注册表 | “必须等于目录名” |
| 写了过时的 `entry:` | 该目录不进注册表 | 错误消息同时提到 `entry` 与 `env` |
| `env:` 指向不存在文件 | 该目录不进注册表 | “不存在” |

配置注入有两层：

- LLM 绑定由宿主的 `server.py` 在启动时通过 `bind_multi_llm` / `bind_llm` 完成；框架代码不 import `llm_config`，这保证框架不会隐式引入应用层模块。
- 解释器通过槽位名称解析：`tool_python("槽位")` 查找 `settings.json` 的 `pythons` 表，同时也支持环境变量形式 `CADAGENT_PYTHON_<槽位>`。默认槽 `python_occ` 与通用槽 `CADAGENT_PYTHON` 由 `cad_python()` 暴露。任务不应把绝对路径硬编码进步骤代码——如果需要第二条工具链，应该注册槽名并通过 `Worker(..., slot="名字")` 传递。

`_support.fake_env` 是当前仓库里对测试替身的单一可信实现。它只填充框架底座需要的字段，任务专属的 `worker`、`last_verdict` 之类字段必须由调用方通过 `**extra` 传入。文档特意记录了这段的历史：此前测试里自己抄了一份 `fake_env`，还把某个任务包的账本字段带进共享夹具，导致同一份语义有两个真相来源。

```mermaid
graph LR
    Server["server.py"] --> Bind["bind_multi_llm / bind_llm"]
    Bind --> Settings["framework/settings.py"]
    Settings --> TaskYaml["task.yaml 的 env:<br/>env.py:build_env"]
    Settings --> Tools["tool_python(槽位)"]
    Tools --> SettingsJson["settings.json 的 pythons"]
    Tools --> EnvVar["CADAGENT_PYTHON_<槽位>"]
    EnvVar --> Worker["Worker(..., slot=\"名字\")"]
    Worker --> StepRun["run(io, env)"]
```

**图示来源**
- [15-task-abi.md:116-129](file://docs/15-task-abi.md#L116-L129)
- [env.py:48-100](file://framework/kernel/env.py#L48-L100)

**节来源**
- [test_registry.py:143-185](file://tests/test_registry.py#L143-L185)
- [_support.py:61-76](file://tests/_support.py#L61-L76)

### 测试夹具与只读投影

框架提供的测试基础设施有五个成员值得逐一说明：

| 夹具 | 用途 | 边界 |
|---|---|---|
| `FakeCtx` | 伪造 `ctx`，收 `progress`、`emit`、`asked` 等调用 | 不是 `io`，不能替代门面 |
| `fake_env` | 构造最小 `EnvBase` | 只填底座字段，任务字段靠 `**extra` |
| `fake_io` | 包装 `FakeCtx` + `Step` 形成可测门面 | 必须配合 `wf.step(...)` |
| `fake_llm` | 不联网的模型替身 | 只接收工具调用，不执行真实请求 |
| `FakeModel` | 脚本化的往返模型 | 用于“工具产出的数据能否完整回传” |
| `run_flow` | 直接驱动 `Workflow`，无需后端 | 端到端冒烟测试首选 |

`demo_budget_split` 的两条测试很好地展示了夹具的正确用法：`test_end_to_end_delivers_and_survives_the_optional_archive` 用 `run_flow` 跑完整流程，同时验证 `default`、`optional`、`deliverables` 三条路径；`test_human_in_the_loop_three_asks_reach_the_facade` 显式用 `fake_io(ctx, wf.step(...), wf)` 构造门面，测试注释明确指出“直接把 `FakeCtx` 当 `io` 传进去会让测试绿得没有意义”，因为那样测试面对的是一个比真实 `StepIO` 更宽的对象。

`framework/describe.py::manifest(task)` 是任务 YAML 与流程 YAML 的组合投影，`devtools/verify_task.py` 用它获取 `id`、`steps`、`tags`、`workdir` 等信息而不实际执行任务。注意它输出的 step `kind` 是执行器名，也就是 agent 步显示为 `llm`，所以 `verify_task.main` 在打印时需要把 `llm` 翻译回 `agent`，这是展示层对内部命名的二次修正。

**节来源**
- [test_example_budget_split.py:148-191](file://tests/test_example_budget_split.py#L148-L191)
- [verify_task.py:132-176](file://devtools/verify_task.py#L132-L176)

## 依赖关系分析

AB i 的依赖是单向且有守卫的：

```mermaid
graph TD
    Tasks["tasks/<id>/*<br/>纯声明 + run/io"] --> Api["framework/api.py<br/>re-export 清单"]
    Api --> Contract["framework/contract.py<br/>Record / Field"]
    Api --> EngineType["framework/kernel/engine.py<br/>StepIO 类型"]
    Api --> EnvApi["framework/kernel/env.py<br/>EnvBase"]
    Api --> Refs["framework/kernel/refs.py<br/>load_sibling"]
    Api --> SpecApi["framework/kernel/spec.py<br/>StepDecl / Workflow"]
    Api --> LlmApi["framework/llm_node.py<br/>ToolSpec / NodeSpec"]
    Api --> Pyenv["framework/pyenv.py<br/>tool_python"]
    Verify["devtools/verify_task.py"] --> Api
    Verify --> Registry["framework.registry"]
    Verify --> Describe["framework.describe"]
    Layer["tests/test_layering.py"] --> Tasks
    Layer --> FrameworkRoot["framework/ 所有 .py"]
    SchemaTest["tests/test_flow_schema.py"] --> FlowSchema["framework/kernel/flow_schema.py"]
    RegTest["tests/test_registry.py"] --> Registry
```

重要约束有三条：

1. **任务不能反向 import 框架内部**。AST 检查只看 `tasks/**` 的 import 头，不关心 `run` 体内部；`framework/api.py` 的 docstring 明确表示 `IMPORT_EXCEPTIONS` 现在为空，意味着未来新增内部模块也会被立即拦截。
2. **框架不能 import 任务包**。“框架文件夹存在且不空”“框架不 import 任何任务包”“框架不 import `tasks` 本身”这三条都在 `test_layering.py` 里。测试还用领域词匹配（预算、费率、分配、评审、面板、评分、峰值）反向防止“框架悄悄懂了业务”。
3. **任务也不能 import 上层应用模块**。`FRAMEWORK_FILES` 的遍历覆盖了 `framework/**/*.py`，除了精确到文件的例外，任何向上依赖都是违规。这条例外表当前为空，说明规则正在收紧。

`Layering` 还有一条专门针对流程目录的约束：step 代码不准直接 import `ezdxf`、`OCC`、`shapely`、`subprocess`，因为这些第三方库应该在工具链进程中运行，而不是随步骤 Python 进程加载。工具链脚本本身又被禁止 import `tasks` 及其子包，因为它们在工作目录下以裸模块名执行。

**节来源**
- [test_layering.py:1-244](file://tests/test_layering.py#L1-L244)
- [api.py:1-20](file://framework/api.py#L1-L20)

## 性能注意事项

从 AB i 的角度看，性能相关约定有三处：

- `refresh_every: round` 与 `episode` 的区别会影响一轮工具调用里事实更新的密度。文档明确记录：一次工具往返就是一个 `max_rounds` 循环，几十轮都要刷新代价很高，所以默认按 episode 刷新；若设为 `round`，只插入一条“事实更新”，不重算指令。这是一个明确的权衡：精度更高、token 更多。
- `heartbeat`、`episode_timeout`、`deadline` 构成模型迭代的硬预算。心跳关闭为 `0`；超时值设得太紧会导致“看起来卡死”的判断早于正常结果返回。
- `notify` 被刻意设计成无副作用、失败即吞异常的形式，保证 UI 播报不是同步热点；而 `progress` 才是主时间线上的事件通道，前者更适合辅助说明。

此外，`EnvBase` 是 frozen dataclass，这意味着任务不能在运行期直接修改 `task_id`、`pkg_dir`、`flow_dir` 等字段。虽然字段已经很少，但保持只读有助于避免跨步骤间的隐式状态污染——这也是 AB i 要求“改运行态必须是 `refresh` 的职责”的原因。

**本节为通用性能讨论，不直接分析具体代码文件。**

## 故障排查指南

以下表格按“谁咬住”把违约分为六类。排查时应先看是哪一种，再翻到对应测试文件。

| 违约内容 | 谁来咬 | 定位线索 |
|---|---|---|
| 任务 import 框架内部模块、使用被禁的 `io.*` 属性、手拼 `task_console*` | `devtools/verify_task.py` 的门面 lint | `_check_facade` 动态载入 `lint_names.check_tree`，报告 `undefined` 与 `paths` |
| 框架 import 任务包，或任务 import 上层应用模块 | `tests/test_layering.py` | `test_framework_does_not_import_tasks` 与 `test_runtime_has_no_domain_words` |
| `task.yaml` 缺 `id`、`id` 不等于目录名、写了 `entry:` | `tests/test_registry.py` | `test_id_must_equal_directory_name`、`test_task_yaml_entry_is_rejected_with_a_pointer_to_env` |
| `flow.yaml` 出现未知键、`sees` 不覆盖 `needs`、步型与键不一致 | `tests/test_flow_schema.py` | `test_dead_keys_are_rejected`、`test_sees_must_cover_needs_unless_self_delivered`、`test_step_type_owns_its_keys` |
| 步骤文件与声明不一致、agent 步误放 `step.py`、出现孤儿 `toolchain/` | `devtools/verify_task.py` 的实现解析 | `_check_steps` 对 `executor == "llm"` 判断是否有 prompt/system，对 tool 列表做 callable/序列检查 |
| 声明了 `delivers` 却没产生运行态结果、模型步骤交了空字段 | 无自动守门 | 需由端到端用例或回归测试补齐 |
| `park:` 收起与恢复不成对、异常路径不回、人回“停”后起不来 | `tests/test_park_on_wait.py` | 关注 park 上下文管理器在 raise 分支是否仍执行清理 |
| `model.refresh_every` 的解析、事实卡不重复不改运行态、超时不误报 | `tests/test_refresh_every.py` | 重点核对 `round` 路径 |
| 共享测试夹具混入任务专属字段 | 无自动守门 | `_support.fake_env` 注释明确提醒不能在此存放 `last_verdict`/`trial_log`/`issued` |
| 界面文案含 emoji、marker 缺少对应 sprite、留死 symbol | `tests/test_trace_icons.py` | 与 `15-task-abi.md` 中 `progress` 文案规范对齐 |
| 前端事件与控件清单不一致 | `tests/test_frontend_inventory.py` | 前端不变的部分同样需要守门 |
| `app.js` 顶层执行失败 | `tests/test_frontend_boots.py` | 整站控件失效的前置条件 |

`verify_task` 的命令形态比较友好：指定单个任务 id 或目录即可，加上 `--all` 会扫 `tasks/` 下未标记变体的全部任务，`--json` 输出机器可读结构，包含 `id`、`ok`、`problems` 与 `manifest`。失败时退出码为非零，可作为 CI 门禁。

另外两条经验性的排查建议：

- 如果注册表“少了一个任务”，优先确认 `id` 是否与目录同名，以及目录是否以 `_` 开头——这两者都会被静默跳过。
- 如果代理模型收到的事实不完整，先看 `sees` 有没有漏掉 `needs` 里的键；反过来，如果把本该由这一步自己产出的键也放进 `sees`，会违反超集校验。

**节来源**
- [verify_task.py:44-130](file://devtools/verify_task.py#L44-L130)
- [test_flow_schema.py:96-129](file://tests/test_flow_schema.py#L96-L129)
- [test_registry.py:143-185](file://tests/test_registry.py#L143-L185)

## 结论

`15-task-abi.md` 的价值不在列举 API，而在划定边界：`framework/api.py` 是一张可朗读的清单，`framework/kernel/env.py` 把“路径与名字”与“可变状态”拆开，`flow_schema.py` 把所有 yaml 键变成有语法的声明，`verify_task` 把清单、schema、实现和 import 面拧成一次可复跑的自检，`test_layering`、`test_registry`、`test_flow_schema` 各自守住一层方向与契约。

对任务作者而言，最容易记住的三条是：

1. **只用 `framework/api.py` 这一个 import 面。**
2. **只通过 `io` 的方法和数据键交换状态，不碰 `io.ctx/io.step/io.workflow/io.data/io.artifact`。**
3. **不要在任务代码里 `load_flow`。**

第三点的背后其实是一份责任划分：声明由任务写出，骨架由框架组装，生命周期由框架调度；任务只负责“这一步算什么、告诉模型什么、产出什么键、何时收手”。凡是超出这个范围的需求——LLM 绑定、解释器槽位、会话目录、进度事件——都应该落到 `env.py`、`task.yaml`、`flow.yaml` 或宿主的启动钩子里。

**本节为总结性内容，不直接分析具体代码文件。**

## 附录：面向初学者的入口速查表

下面这张表是给第一次写任务的读者准备的导航图。每一行都能对应到前面的技术章节，也决定了你遇到的错误应该去看哪份测试。

| 你想做什么 | 写在哪里 | 框架怎么认 | 错了看哪里 |
|---|---|---|---|
| 新增一个任务 | `tasks/<id>/task.yaml` | `registry.discover()` 读到 `id` 和 `flow` | `tests/test_registry.py::test_a_folder_with_only_yaml_becomes_a_task` |
| 自定义运行期对象 | `tasks/<id>/env.py` 的 `build_env(base)` | `task.yaml.env` 解析后在 `load_flow` 前调用 | `tests/test_registry.py::test_env_ref_must_exist` |
| 描述步骤顺序与键 | `tasks/<id>/flow/flow.yaml` | `load_flow` → `normalize_step` | `tests/test_flow_schema.py` |
| 写普通计算步骤 | `flow/<n>_*/step.py` 中的 `run(io, env) -> dict` | 由 `executor == "code"` 分支执行 | `verify_task::_check_steps` |
| 让模型帮忙 | `flow.yaml` 的 `agent:` 块 + `prompt.py` / `instruction.py` / `contract.py` | `AgentSpec` 拼装 | `tests/test_flow_schema.py::test_step_type_owns_its_keys` |
| 写工具 | `flow/<n>_*/tool/*.py` 暴露 `make_tools(data, env, io)` | `AgentSpec.tools_for` 在 agent 步调用 | `verify_task::_check_steps` |
| 收人的意见 | `io.ask` / `io.ask_form` / `io.ask_number` / `io.checkpoint` | 事件通过 `Console.write` 发向前端 | `tests/test_example_budget_split.py::test_human_in_the_loop_three_asks_reach_the_facade` |
| 交出文件或报告 | `io.deliver("name")` + `deliverables` | 声明驱动的产物右栏 | `tests/test_example_budget_split.py::test_end_to_end_delivers_and_survives_the_optional_archive` |
| 在步骤间共享函数 | `flow/_shared/rule.py` 由 `load_sibling` 装载 | 路径装载，不走包名 | `api.py` 的 `load_sibling` 导出与 `test_example_budget_split.py` 的加载方式 |
| 自问自检任务能不能跑 | `python devtools/verify_task.py <id>` 或 `--all` | 组合 manifest、schema、步骤解析与门面 lint | 命令行的 JSON 输出与 `problems` 字段 |
| 本地冒烟跑流程 | `framework.testing.run_flow(load_flow(...), ctx=ctx, values={})` | 直接驱动 `Workflow` | `_support.fake_env` 与 `tests/test_example_budget_split.py` |

最后一个提醒：如果你在调试过程中看到“这个声明我在 yaml 里写了，但 schema 报不认识”，请优先怀疑自己写成了 yaml 键。文档反复强调 `prompt:`/`instruction:`/`tools:`/`skill:` 是由文件夹自动发现的，填进去反而成死键；真正要指定 agent 的步骤类型和协作块，请用 `type` 与 `collab`。

**本节为导航性内容，不直接分析具体代码文件。**