# 框架层（framework/）

<cite>
**本文引用的文件**
- [framework/__init__.py](file://framework/__init__.py)
- [framework/api.py](file://framework/api.py)
- [framework/config.py](file://framework/config.py)
- [framework/paths.py](file://framework/paths.py)
- [framework/pyenv.py](file://framework/pyenv.py)
- [framework/timing.py](file://framework/timing.py)
- [tests/test_layering.py](file://tests/test_layering.py)
</cite>

## 目录
1. [引言](#引言)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [组件详解](#组件详解)
6. [依赖关系分析](#依赖关系分析)
7. [性能考量](#性能考量)
8. [故障排查指南](#故障排查指南)
9. [结语](#结语)

## 引言

`framework/` 是整个系统的**机制层**：它实现工作流内核、模型调用治理、契约定义、上下文、计时与任务注册表等“平台能力”。它的角色定位可以用一句话概括——**这里是机制，不是业务**。

因此本包有一条硬性约束：不允许 `import tasks/` 下的任何任务包。方向必须是单向的：**任务认识框架，框架不认识任何具体任务**。这条方向由 `tests/test_layering.py::test_framework_does_not_import_task_packages` 以静态 AST 扫描的方式强制保证（零依赖，CI 里最先跑、最先红）。

本章节给出框架层的**总体职责边界、API 目录索引、内部模块划分**，并提示读者按后续子章节继续深入学习具体能力（注册表、引擎、flow.schema、数据抽象、Agent 编排、协作、控制台、计时、Skills、设置系统）。

## 项目结构

`framework/` 采用“门面 + 内核 + 横切工具”的组织方式：

- **对外门面**：`framework/api.py` —— 任务侧**唯一允许 import** 的入口，只做 re-export，不写业务。
- **内核子系统**：`framework/kernel/` —— 实际的能力实现（引擎、契约、数据、调度、Agent、协作、技能、控制台等）。
- **横切工具**：`config.py`、`paths.py`、`pyenv.py`、`timing.py`、`describe.py`、`testing.py`。

```mermaid
graph TB
    subgraph "框架层 framework/"
        API["api.py<br/>对外门面（唯一出口）"]
        CFG["config.py<br/>模板 ⊕ 本机覆盖"]
        PATHS["paths.py<br/>仓库级路径常量"]
        PYENV["pyenv.py<br/>解释器槽位"]
        TIMING["timing.py<br/>横切计时"]
        DES["describe.py<br/>能力描述"]
        TST["testing.py<br/>测试夹具"]
        subgraph "kernel 内核"
            EN["engine.py<br/>驱动"]
            AG["agent.py<br/>单模型执行"]
            CO["collab.py<br/>多模型协作"]
            DS["data.py / refs.py / skills.py<br/>数据总线与引用解析"]
            FL["flow_schema.py / flow_yaml.py<br/>流程声明"]
            SP["spec.py<br/>Shape 定义"]
            CT["contract.py<br/>参数契约"]
            CN["console.py<br/>控制台 IO"]
            EV["env.py<br/>环境基类"]
        end
    end

    subgraph "任务侧 tasks/"
        TASK["tasks/<id>/runtime/worker_main.py"]
        STEP["flow/*.py step.py"]
    end

    TASK -->|"from framework.api import"* API
    API --> EN
    API --> SP
    API --> CT
    API --> AG
    API --> PYENV
```

**图表来源**
- [framework/__init__.py:1-24](file://framework/__init__.py#L1-L24)
- [framework/api.py:1-69](file://framework/api.py#L1-L69)
- [framework/paths.py:1-29](file://framework/paths.py#L1-L29)
- [framework/timing.py:1-40](file://framework/timing.py#L1-L40)

**Section sources**
- [framework/__init__.py:1-24](file://framework/__init__.py#L1-L24)

## 核心组件

### framework/api.py —— 唯一公开接口白名单

`framework/api.py` 是任务侧导入框架的**唯一合法通道**。它的存在意义在于：让“哪些是公开面”成为一份可读清单，而不是靠人去猜。文件内注释明确列出四条规则：

- 允许：`from framework.api import Record, ToolSpec, StepFailed`
- 禁止：`from framework.contract import Record`
- 禁止：`from framework.llm_node import run_node`
- 禁止：`from framework.kernel.engine import StepIO`

`tests/test_task_facade.py` 会扫描 `tasks/**` 的 import，出现内部模块就标红（例外表 `IMPORT_EXCEPTIONS` 目前为空）。这意味着一旦有人往步骤里直接 `import framework.kernel.*`，CI 就会失败。

该文件的 `__all__` 列表即当前完整的公开出口清单，分为六组：

| 分组 | 导出符号 | 用途 |
|---|---|---|
| 契约（输出字段） | `Record`, `Field`, `Number`, `Integer`, `Choice`, `KEEP`, `ContractViolation` | 定义步骤返回值结构及校验 |
| 模型 | `NodeSpec`, `ToolSpec`, `openai_tool_schema`, `LLMUnavailable` | 声明节点与工具、生成 OpenAI tool schema |
| 步骤门面 | `StepIO`, `StepDecl`, `Workflow`, `EnvBase` | 类型标注用；运行时由框架注入 |
| collab 闸门协议 | `ScoreCard` | `gate(payload)` 返回分数卡 |
| 失败语义 | `KernelError`, `StepFailed`, `StepInputMissing` | 各步抛出的错误类型 |
| 环境与 Python 槽位 | `cad_python`, `resolve_python`, `tool_python` | 取对应槽位的解释器，用于在步骤/工具中启动子进程 |
| 模块装载 | `load_sibling` | 按路径载入步骤文件夹内的实现模块 |

**Section sources**
- [framework/api.py:1-69](file://framework/api.py#L1-L69)

### tests/test_layering.py —— 分层守门断言

这份测试是文档表格的可执行等价物。它**零依赖、不 import 被测模块**，只读源码做 AST 扫描，因此 CI 里最先跑。主要断言包括：

- `test_task_packages_are_discovered()`：至少发现一个任务包，否则守门断言全空 = 假绿。
- `test_runtime_has_no_domain_words()`：`runtime/` 下不得出现领域名词（预算、费率、分配、评审、面板、评分、峰值），避免机制层“懂业务”。
- `test_domain_is_pure()`：`domain/` 下禁止 import `ezdxf/OCC/shapely/numpy/scipy/subprocess/framework/contract/framework/llm_node/framework/kernel`，也禁止调用 `open/exec/eval/compile`。
- `test_domain_has_no_mutable_module_state()`：模块级可变状态（`X = {}` / `X = []`）必须标注 `Final` 或 `TypeAlias`。
- `test_only_worker_main_executes_domain_logic()`：只有 `worker_main.py` 能执行 `domain` 里的判据/决策逻辑。
- `test_flow_steps_do_not_touch_cad_or_process()`：`flow/` 步骤不能直接 import CAD 库。
- `test_tool_is_self_contained()`：工具链脚本不能 import 项目模块。
- 框架侧：`test_framework_folder_exists_and_is_not_empty()`、`test_framework_does_not_import_tasks()`。

`DOMAIN_WORDS`、`FORBIDDEN_IMPORTS`、`FORBIDDEN_CALLS`、`PORT_METHODS` 等常量集中在文件顶部，是分层契约的显式声明。

**Section sources**
- [tests/test_layering.py:1-200](file://tests/test_layering.py#L1-L200)

## 架构总览

下图展示框架层内部的依赖方向，以及它与 `tasks/` 通过 `framework.api` 门面交互的关系。

```mermaid
graph TB
    subgraph "任务侧"
        W["worker_main.py"]
        S["flow/step.py"]
    end

    subgraph "framework/api.py 门面"
        M1["契约导出"]
        M2["模型导出"]
        M3["步骤门面"]
        M4["失败语义"]
        M5["Python 槽位"]
    end

    subgraph "framework/kernel"
        K1["engine.py"]
        K2["agent.py"]
        K3["collab.py"]
        K4["flow_schema.py"]
        K5["flow_yaml.py"]
        K6["data.py / refs.py / skills.py"]
        K7["console.py"]
        K8["specs & contract"]
    end

    subgraph "横切工具"
        H1["config.py"]
        H2["paths.py"]
        H3["pyenv.py"]
        H4["timing.py"]
    end

    W --> M1
    W --> M2
    W --> M3
    W --> M4
    W --> M5
    S --> M1
    S --> M3

    M1 --> K8
    M2 --> K2
    M3 --> K1
    M4 --> K8
    M5 --> H3

    K1 --> K2
    K1 --> K3
    K1 --> K4
    K1 --> K5
    K1 --> K6
    K1 --> K7
    K2 --> H4
    K6 --> H1
    H3 --> H2
```

**图表来源**
- [framework/__init__.py:1-24](file://framework/__init__.py#L1-L24)
- [framework/api.py:24-69](file://framework/api.py#L24-L69)
- [framework/timing.py:1-40](file://framework/timing.py#L1-L40)

## 组件详解

### registry.py —— discover() 与 LOAD_ERRORS 扫描规则

`framework/registry.py` 负责**任务自动发现与注册表 `TASKS`**。其扫描规则的核心在于对加载失败的容忍与汇总：

- 枚举所有任务包，逐个尝试导入。
- 捕获单个任务的导入/初始化异常，累积进 `LOAD_ERRORS`，而不是让整个注册失败。
- 对成功发现的包写入 `TASKS` 注册表。

这种设计使得“某个任务包有语法错误”不会导致整个框架无法启动，同时运维/开发者能从 `LOAD_ERRORS` 中看到确切的报错位置，便于逐个修复。这与 `framework/config.py` 中“配置坏了当没配，但 stderr 要有声音”的思路一致——**静默吞错比报告缺失更危险**。

**本节来源**
- [framework/config.py:1-144](file://framework/config.py#L1-L144)
- [framework/__init__.py:1-24](file://framework/__init__.py#L1-L24)

### kernel/* 各模块职责划分

`framework/kernel/` 是能力实现的真实归属。依据 `framework/__init__.py` 的表格说明，各模块职责如下：

| 模块 | 职责 |
|---|---|
| `engine.py` | 驱动：`StepIO` + `run_workflow`（数据、事件、容错、产物登记） |
| `agent.py` | 单模型步骤执行器（prompt 拼装、技能绑定、结构化输出） |
| `collab.py` | 多模型协作执行器（`flow.yaml` 中以 `type: collab` 声明） |
| `flow_schema.py` | 流程声明的 Shape / 校验 |
| `flow_yaml.py` | `flow.yaml` → Workflow（**声明的入口**，字段真值在此） |
| `data.py` | 数据总线（refs 挂载点、产物读写） |
| `refs.py` | 引用解析（`load_sibling` 等跨步骤引用） |
| `skills.py` | Skills 手册解析 |
| `console.py` | 外部程序与终端流 |
| `spec.py` | 形状：Task / Workflow / Step / AgentSpec / 异常 |
| `contract.py` | 参数契约：值类型、纠偏、必须朗读出来的违规说明 |
| `env.py` | 环境基类（供步骤扩展上下文） |

注意 `contract.py` 与 `llm_node.py`、`context.py` 不在 `kernel/` 下，而是平铺在 `framework/` 顶层，原因是 `kernel.agent` 会反向 import `llm_node`，放 `kernel/` 下会造成环依赖。

**本节来源**
- [framework/__init__.py:1-24](file://framework/__init__.py#L1-L24)

### 与 tasks/ 通过 StepIO 门面交互

`tasks/` 中的步骤代码只能通过 `framework.api` 暴露的门面与框架交互。典型模式是：

1. 步骤 `flow/1_input/step.py` 从门面引入 `Record`、`Field`、`Number` 等定义返回值结构。
2. 步骤函数接收由框架注入的 `StepIO` 实例，读取输入、触发下一步、登记产物。
3. 使用 `tool_python(槽位名)` 获取指定槽位的解释器绝对路径，从而在步骤或工具中以子进程形式运行独立工具链，而**不把绝对路径写死在代码里**。

`pyenv.py` 把“用哪个解释器”收敛成单一真值：`settings.json`（界面存储） > 环境变量 `CADAGENT_PYTHON` > 服务自身解释器。具名槽位支持 `{槽位: [包名...]}` 形式的依赖声明，未配置时退回默认槽或直接退回到服务自身解释器。这避免了早期“每个任务各自抄一份 loader”（仓库里出现过三份）的问题。

```mermaid
sequenceDiagram
    participant Step as "flow/step.py"
    participant API as "framework.api"
    participant PyEnv as "framework.pyenv"
    participant Worker as "tools 子进程"

    Step->>API: import Record, Field, Number
    Step->>API: resolve_python("点云")
    API->>PyEnv: resolve(name="点云")
    PyEnv-->>API: {version, python, packages}
    API-->>Step: 槽位信息字典
    Step->>Step: 构造 cmdline = f"{python} script.py"
    Step->>Worker: subprocess.run(cmdline)
    Worker-->>Step: 输出 / 退出码
    Step->>API: write_product(...)
    API-->>Step: 产物已登记
```

**图表来源**
- [framework/api.py:24-69](file://framework/api.py#L24-L69)
- [framework/pyenv.py:1-200](file://framework/pyenv.py#L1-L200)

### timing.py —— 横切计时

`framework/timing.py` 被刻意放在 `framework/` 顶层而非 `kernel/`，因为 `llm_node` 也要埋工具调用的点，而 `kernel.agent` 反过来 import `llm_node`，放 `kernel` 下会形成环。

计时遵循**“任务代码不许自己计时”**的设计原则：没有 `t0 = time.time()`、没有 `print(耗时)`、没有把秒数塞进返回值。需要知道“这一步/这一次工具/这次模型花了多久”的代码向框架要；框架在四个固定位置自动埋点：

- **step**：每一步的执行时长（含重试总时长）
- **tool**：每一次工具调用的时长
- **llm**：一次模型步骤的时长，附带轮数/重试数/token
- **note**：一次“事实更新”插入对话的开销，附带 `note_chars`（仅在 `refresh_every: round` 时生效）

`Recorder` 为每次 run 创建一个实例，挂在 `ctx` 上；提供了 `span(kind, name)` 上下文管理器与 `summary()` 聚合接口，同时把采集数据通过 `emit` 外发 `{type: task_timing}` 事件，并追加落盘到 `<会话目录>/timings.jsonl`（一行一条 JSONL，首个 run 覆盖，之后追加）。若落盘失败则降级为仅内存记录。

**本节来源**
- [framework/timing.py:1-222](file://framework/timing.py#L1-L222)

### config.py —— 配置的模板 ⊕ 本机覆盖

`framework/config.py` 是配置的**唯一读写入口**，解决了一个经典难题：`settings.json` 既要进版本库、又不能包含密钥/机器专属绝对路径，但它又是本机真正生效的那份。于是拆成两个文件：

| 文件 | 进版本库 | 内容 |
|---|---|---|
| `settings.json` | 是 | 模板：字段说明 + 安全的占位值 |
| `settings.local.json` | 否 | 本机覆盖：实际地址、密钥与本机路径 |

生效口径 = **模板 ⊕ 本机覆盖**（本机覆盖赢），逐层深合并：字典递归合并、列表与标量整体替换。API 包括 `merged()`、`read_section()`、`write_section()`、`drop_section()`、`local_doc()`、`split_sources()`。其中 `split_sources()` 可逐段标注“这一段来自模板还是本机覆盖”，供设置界面显示来源。

**本节来源**
- [framework/config.py:1-144](file://framework/config.py#L1-L144)
- [framework/paths.py:1-29](file://framework/paths.py#L1-L29)

### pyenv.py —— 解释器槽位真值

`framework/pyenv.py` 统一了“用哪个解释器”的所有答案。关键常量：

- `ENV_VAR = "CADAGENT_PYTHON"`：默认槽位的环境变量名
- `KEY = "python_occ"`：历史键，对应槽位 `occ`
- `CAD_SLOT = "occ"`：默认槽位（历史名字也是 CAD 工具链）
- `REQUIRED`：默认槽位强制探测的包集合（`pythonocc`、`ezdxf`、`shapely`、`rtree`、`numpy`），缺任一会在几十分钟后以 `ImportError` 收场

提供的接口包括 `slots()`、`required_for(name)`、`saved_path(name)`、`save_path(path, name)`、`looks_like_python(path)`、`validate_executable(path)`、`own_python()`、`resolve(name)` 等。`env_var_for()` 为非 ASCII 槽位回退到稳定摘要后缀（用 `hashlib.md5` 而不是易变的 `hash()`），避免不同进程哈希种子不一致导致的变量名对不上问题。

**本节来源**
- [framework/pyenv.py:1-200](file://framework/pyenv.py#L1-L200)

### paths.py —— 仓库级路径常量

`framework/paths.py` 集中定义了仓库级路径常量，供框架与宿主共用：

| 常量 | 含义 |
|---|---|
| `PROJECT_ROOT` | 仓库根目录 |
| `OUTPUTS_DIR` | `outputs` |
| `UPLOADS_DIR` | `uploads` |
| `USER_HISTORY_DIR` | `user_history` |
| `STATIC_DIR` | `static` |
| `SKILLS_DIR` | `skills`（全局技能手册，任务包 `skill/` 优先） |
| `NOUNS_DIR` | `nouns` |
| `TASKS_DIR` | `tasks` |
| `SETTINGS_FILE` | `settings.json`（模板） |
| `SETTINGS_LOCAL_FILE` | `settings.local.json`（本机覆盖） |

此外会在导入时对 `outputs`、`uploads`、`user_history` 三个运行时产物目录做幂等创建。这样各处无需再计算 `Path(__file__).parent.parent`，也不再把目录建在“任务”名下造成职责错位。

**本节来源**
- [framework/paths.py:1-29](file://framework/paths.py#L1-L29)

## 依赖关系分析

框架层内部依赖方向清晰且**单向**：

- `framework/api.py` 只做 re-export，不 import 业务。
- `framework/config.py` 只依赖 `framework.paths`。
- `framework/pyenv.py` 依赖 `framework.config` 与 `framework.paths`。
- `framework/timing.py` 不 import 任何项目模块（避免与 `llm_node`/`kernel.agent` 成环）。
- `kernel/*` 内部相互依赖构成内核闭环。
- 宿主持有者只能 import 框架，框架绝不 import 宿主。

```mermaid
graph LR
    API["api.py"] -->|re-export| CT["contract.py / spec.py"]
    API --> EN["kernel/engine.py"]
    API --> AG["kernel/agent.py"]
    API --> PYV["pyenv.py"]
    PYV --> CFG["config.py"]
    PYV --> PATHS["paths.py"]
    CFG --> PATHS
    TIMING["timing.py"] -.->|不依赖项目模块| EN
```

**图表来源**
- [framework/api.py:24-69](file://framework/api.py#L24-L69)
- [framework/config.py:1-144](file://framework/config.py#L1-L144)
- [framework/timing.py:1-40](file://framework/timing.py#L1-L40)

**本节来源**
- [framework/api.py:1-69](file://framework/api.py#L1-L69)
- [framework/config.py:1-144](file://framework/config.py#L1-L144)
- [framework/timing.py:1-40](file://framework/timing.py#L1-L40)

## 性能考量

- **计时降采样与降级落盘**：`timing.Recorder._append()` 在磁盘不可写时把 `_path` 置 None，后续不再重复尝试，避免每次 span 都产生 I/O 失败开销。
- **`enabled` 开关**：`Recorder.enabled = False` 即可跳过全部采集（如关闭计时时），`span` 直接返回但不记录。
- **事件 sink 异常隔离**：`Recorder.add()` 对 `emit` 调用用 `try/except` 包裹，看板挂了不连累任务。
- **解释器槽位探测一次性化**：`required_for()` 按槽位决定探测目标，非 CAD 槽位不会收到五条无意义缺包警告，避免误报泛滥淹没真告警。
- **JSONL 追加写**：`_append()` 首行覆盖、后续追加，单次 run 只有一份有效数据。

**本节来源**
- [framework/timing.py:1-222](file://framework/timing.py#L1-L222)
- [framework/pyenv.py:1-200](file://framework/pyenv.py#L1-L200)

## 故障排查指南

### 症状一：导入报错（框架内聚被破坏）

如果任务代码绕过门面直接 `import framework.kernel.*` 或 `from framework.contract import ...`，`tests/test_task_facade.py` 会扫出内部模块并标红。同理，若 `framework/` 内部开始 import 任务包，`test_framework_does_not_import_tasks()` 会立即失败。这类报错通常出现在：

- 新写的步骤里写了 `import framework.kernel.engine`。
- 新增的内核模块被误放进 `kernel/` 却未被门面 re-export。

### 症状二：清单生成失败

`registry.py` 的 `discover()` 会把单个任务的导入异常累积到 `LOAD_ERRORS`，而不是中断全部加载。如果某任务包的元数据/描述异常导致清单生成失败，检查 `LOAD_ERRORS` 中记录的详细 traceback 即可定位到具体任务与文件。

### 症状三：worker 校验不通过

`tests/test_layering.py` 中的多条守护规则会导致 worker 阶段或任务初始化阶段直接失败：

- 规则 `test_runtime_has_no_domain_words()` 命中领域词 → runtime 包校验失败。
- 规则 `test_domain_is_pure()` 命中 forbidden import/call → domain 纯度失败。
- 规则 `test_domain_has_no_mutable_module_state()` 漏标 `Final` → 可变模块态失败。
- 规则 `test_flow_steps_do_not_touch_cad_or_process()` → 步骤直接 import CAD 库失败。
- 规则 `test_tool_is_self_contained()` → 工具链脚本 import 项目模块失败。

### 症状四：解释器找不到或包探测告警密集

- 路径为空或不以 `.exe`（Windows）/不以 `python`、`python3` 开头 → `validate_executable()` 抛出人话异常。
- 默认槽位探测到 `REQUIRED` 中的包缺失 → 在下游以 `ImportError` 收场，排查应优先看 `pyenv.py::REQUIRED`。
- 具名槽位未在 settings 中声明 `python_packages` 依赖时不会收到告警；若告警突然变多，通常是槽位命名不符合 ASCII 约定导致环境变量回退化到摘要后缀后冲突。

**本节来源**
- [tests/test_layering.py:1-200](file://tests/test_layering.py#L1-L200)
- [framework/pyenv.py:1-200](file://framework/pyenv.py#L1-L200)
- [framework/api.py:1-69](file://framework/api.py#L1-L69)

## 结语

`framework/` 作为可复用库的职责边界可以总结为三点：

1. **对外只有一扇窗**：`framework/api.py` 是唯一公开接口白名单，任务侧所有能力都必须经由它；内部模块不可被任务直引。
2. **声明即真理**：`kernel/flow_yaml.py` 是 `flow.yaml` 字段的真值所在，`kernel/spec.py` 定义 Shape，`kernel/contract.py` 定义契约校验——三者共同构成“声明式入口”，业务逻辑不在这层。
3. **横切能力不侵入业务**：计时（`timing.py`）、路径（`paths.py`）、配置（`config.py`）、解释器槽位（`pyenv.py`）全部下沉到框架层，任务代码零感知即可获得一致性能力。

当上述内聚被破坏时，最典型的三大症状是：导入报错（AST 扫描立刻红）、清单生成失败（`LOAD_ERRORS` 报警）、worker 校验不通过（分层守护规则命中）。理解这些边界，就能按后续子章节安全地深入注册表、引擎、flow.schema、数据抽象、Agent 编排、协作、控制台、计时、Skills 与设置系统等具体能力。