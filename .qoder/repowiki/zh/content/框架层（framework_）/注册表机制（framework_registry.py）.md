# 注册表机制（framework/registry.py）

<cite>
**本文档引用的文件**
- [registry.py](file://framework/registry.py)
- [spec.py](file://framework/kernel/spec.py)
- [server.py](file://server.py)
- [agent_api.py](file://agent_api.py)
- [verify_task.py](file://devtools/verify_task.py)
- [test_registry.py](file://tests/test_registry.py)
</cite>

## 目录

1. [简介](#简介)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能考量](#性能考量)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)

## 简介

`framework/registry.py` 是 UMI Work 的任务发现与注册层。它的职责只有一件：**扫描 `tasks/` 下的任务包，把“按契约放好文件”的目录变成可供服务端、前端和引擎调用的统一字典**。

它遵循一条非常严格的约定：

- 任务包必须是 `tasks/<id>/task.yaml` 加一个 `flow/` 子目录；
- 元信息只许写在 `task.yaml` 一处；
- 流程必须由 `flow.yaml` 声明，框架负责装配 `Workflow`；
- 任何包的加载失败都**只进 `LOAD_ERRORS`**，不影响别的任务。

这条约定的好处是：任务侧几乎零侵入——只要文件夹名字、`task.yaml` 和 `flow/` 放对位置，框架就能自动认出它。代价是：一旦放错，错误会集中体现在 `LOAD_ERRORS` 里，需要开发者学会看。

## 项目结构

```mermaid
graph TB
    subgraph "调用方"
        SERVER["server.py<br/>应用启动"]
        API["agent_api.py<br/>Catalog API"]
        VERIFY["devtools/verify_task.py<br/>自检脚本"]
    end

    subgraph "注册层"
        REGISTRY["framework/registry.py<br/>discover / TASKS / LOAD_ERRORS"]
    end

    subgraph "规格层"
        SPEC["framework/kernel/spec.py<br/>Task / Variant / Workflow / Step"]
    end

    subgraph "任务包"
        T1["tasks/demo_panel_review/task.yaml"]
        T2["tasks/demo_budget_split/task.yaml"]
        OTHER["tasks/*/task.yaml + flow/"]
    end

    SERVER --> REGISTRY
    API --> REGISTRY
    VERIFY --> REGISTRY
    REGISTRY --> SPEC
    SPEC --> T1
    SPEC --> T2
    REGISTRY --> OTHER
```

**图表来源**
- [registry.py:1-200](file://framework/registry.py#L1-L200)
- [server.py:50-60](file://server.py#L50-L60)
- [agent_api.py:380-500](file://agent_api.py#L380-L500)
- [spec.py:560-703](file://framework/kernel/spec.py#L560-L703)

**本节来源**
- [registry.py:1-200](file://framework/registry.py#L1-L200)
- [server.py:50-60](file://server.py#L50-L60)

## 核心组件

`framework/registry.py` 对外暴露的公共接口集中在 `__all__` 中：

| 名称 | 类型 | 作用 |
| --- | --- | --- |
| `TASKS` | `dict[str, dict]` | 全局注册表：`{task_id: 条目}`。键是最终可用的 `task_id`（本体或变体展开后的 id）。 |
| `LOAD_ERRORS` | `list[tuple[str, str]]` | 加载失败记录：`(包名, "异常类名: 消息")`。 |
| `discover(*, root=None, force=False)` | `function` | 扫描并填充 `TASKS`，幂等。返回 `TASKS`。 |
| `reset()` | `function` | 清空 `TASKS` 与 `LOAD_ERRORS`（测试用）。 |
| `candidate_packages(root=None)` | `function` | 列出可能注册的目录路径（排序后）。 |
| `_read_spec(pkg)` | `function`（内部） | 读取并校验 `task.yaml`。 |
| `_form_module(pkg, form)` | `function`（内部） | 把 `form:` 字符串转成可 import 的模块点号路径。 |
| `_task_from_spec(pkg, spec)` | `function`（内部） | `task.yaml` → `Task` 对象。 |
| `_normalize(entry, *, pkg_dir, source)` | `function`（内部） | 补默认字段，确保每个条目都有 `run`。 |

关键点：

- **`import framework.registry` 不干活**：只有在显式调用 `discover()` 时才会扫描文件系统。
- **`TASKS` 是全局单例**：同一进程内多次 `discover()` 不会重复注册（通过检查已存在的 `pkg_dir` 去重）。
- **YAML 懒加载**：`_yaml` 变量在首次使用才 `import yaml`，避免缺少 `pyyaml` 时整个框架崩溃。

**本节来源**
- [registry.py:1-200](file://framework/registry.py#L1-L200)

## 架构总览

```mermaid
sequenceDiagram
    participant Caller as "调用方"
    participant Registry as "registry.discover()"
    participant PkgList as "candidate_packages()"
    participant Reader as "_read_spec()"
    participant Builder as "_task_from_spec()"
    participant Task as "Task.entries()"
    participant Normalizer as "_normalize()"
    participant Store as "TASKS"

    Caller->>Registry: discover()
    Registry->>PkgList: 获取所有 tasks/* 一级子目录
    loop 每个候选包
        PkgList-->>Registry: Path
        Registry->>Registry: 跳过 _ / . 前缀 且 无 task.yaml
        Registry->>Reader: read_spec(task.yaml)
        Reader-->>Registry: spec dict
        Registry->>Builder: _task_from_spec()
        Builder->>Builder: 校验 env / variants / flow
        Builder-->>Registry: Task 对象
        Registry->>Task: entries(pkg_dir=...)
        Task-->>Registry: {tid: entry}
        loop 每个条目
            Registry->>Normalizer: _normalize()
            Normalizer-->>Registry: 补完默认字段的条目
            Normalizer->>Store: TASKS[tid] = entry
        end
    end
    Registry-->>Caller: TASKS
```

**图表来源**
- [registry.py:120-200](file://framework/registry.py#L120-L200)
- [spec.py:560-703](file://framework/kernel/spec.py#L560-L703)

## 详细组件分析

### discover() 的扫描策略

`discover()` 是唯一的对外入口。它的行为分三段：

1. **枚举候选包**：调用 `candidate_packages(root)`，默认根为 `framework.paths.TASKS_DIR`（即 `tasks/`），如果传入自定义 `root`（例如测试沙箱或 `verify_task.py` 的用例），则扫描指定目录。
2. **筛选**：对每一个一级子目录，跳过以 `_` 或 `.` 开头的（模板、归档、隐藏包），跳过没有 `task.yaml` 的文件（注册契约只有这一条路径，旧式的 `main.py` / `TASKS={...}` 不支持）。
3. **注册与异常隔离**：对通过的包尝试 `read_spec` → `_task_from_spec` → `entries` → `_normalize` → 写入 `TASKS`。任何阶段抛出的异常都会被捕获，追加到 `LOAD_ERRORS` 并打印日志，**绝不中断其他包的扫描**。最后打印 `🚀 任务注册表就绪：N 个任务`，若有失败再警告 `⚠️ N 个任务包没加载起来`。

```mermaid
flowchart TD
    Start(["discover 入口"]) --> Cand["candidate_packages()"]
    Cand --> Loop{"还有候选包？"}
    Loop -->|否| Finish(["返回 TASKS"])
    Loop -->|是| Skip{"包名前缀是 _ 或 . ?"}
    Skip -->|是| Loop
    Skip -->|否| HasYaml{"存在 task.yaml ?"}
    HasYaml -->|否| Loop
    HasYaml -->|是| ReadSpec["_read_spec(task.yaml)"]
    ReadSpec --> BuildTask["_task_from_spec()"]
    BuildTask --> Entries["Task.entries()"]
    Entries --> Normalize["_normalize() 补齐默认字段"]
    Normalize --> Write["写入 TASKS[id]"]
    Write --> ExceptionCheck{"是否抛异常?"}
    ExceptionCheck -->|是| RecordError["LOAD_ERRORS.append(包名, 异常)"]
    RecordError --> Loop
    ExceptionCheck -->|否| Loop
```

**图表来源**
- [registry.py:120-200](file://framework/registry.py#L120-L200)

#### candidate_packages() 的返回值

返回的是 `list[Path]`，对 `tasks/` 的一级子目录过滤后**按名字排序**，保证注册顺序稳定（便于 diff 与断言）。若基目录不存在则返回空列表。

**本节来源**
- [registry.py:120-200](file://framework/registry.py#L120-L200)

### TaskSpec 的生命周期

`TaskSpec` 并非 `registry.py` 中的单独类型，而是由 `framework/kernel/spec.py` 中的 `Task`、`Variant`、`Workflow`、`Step` 共同表达的一套“数据形状”。`registry.py` 只做**解析与校验**，真正的对象在 `spec.py`。

生命周期分为三个阶段：

**阶段一：发现**

`discover()` 遍历文件系统，找到 `tasks/<id>/task.yaml` 即为“可能是一个任务包”。此阶段不做逻辑判断，只看文件和目录是否存在。

**阶段二：校验 task.yaml 关键字段**

`_read_spec(pkg)` 完成最基础的合法性检查：

- 使用 `yaml.safe_load` 读入 `task.yaml`（UTF-8-SIG 编码，兼容 BOM）；
- 若非 `dict`，抛出 `ValueError("task.yaml 必须是一个映射")`；
- 从 `id` 取字符串，为空则回退到包目录名；
- 若 `id.strip()` 为空，抛出 `ValueError("task.yaml 缺 id")`；
- **最关键的一条**：`tid != pkg.name` 时抛出 `ValueError`，提示用户“必须等于目录名”，否则目录改名任务就会消失而无人察觉。

随后 `_task_from_spec(pkg, spec)` 做更深层的校验：

- 拒绝旧的 `entry:` 键（提示改用 `env:`）；
- 解析 `env:` 引用（`resolve_callable`），找不到就抛异常；
- 解析 `flow:` 指向的目录（默认 `flow`）；
- 逐个校验 `variants`：每个 key 必须是映射，且其子键受 `VARIANT_KEYS` 白名单约束（`check_keys`）；
- 组装 `_workflow` 闭包（`build_base` → `ensure_workdir` → `env_fn(base)` → `load_flow`），**这个闭包只在真正运行任务时才执行 I/O**；
- 构造 `Task` 对象。

**阶段三：组装为可用注册项**

`Task.entries(pkg_dir=...)` 生成注册表条目：

- 永远生成**本体**一条，`variant=""`，`workdir` 默认 `{id}_work`；
- 对每个 `Variant` 生成**额外一条**，`variant_of` 指回本体 id，`name` 带上 `(label or key)` 后缀；
- 每条条目经 `_normalize()` 补齐默认字段：`variant`、`variant_of`、`tool_dir`、`workdir`、`skill`、`form_module`、`tags`、`pkg_dir`、`source`；
- 条目必须带可调用的 `run`，否则 `_normalize()` 抛 `TypeError`。

```mermaid
stateDiagram-v2
    [*] --> 发现 : "discover()"
    发现 --> 校验YAML : "找到 task.yaml"
    发现 --> 跳过 : "无前缀 task.yaml 但无 yaml"
    发现 --> 跳过 : "包名以 _ 或 . 开头"
    校验YAML --> 装配Task : "id 非空且等于目录名"
    校验YAML --> 记录错误 : "非法 YAML / id 缺失 / id 不匹配"
    装配Task --> 生成条目 : "Task.entries()"
    生成条目 --> 归一化 : "_normalize()"
    生成条目 --> 记录错误 : "env/ref 不可解析"
    归一化 --> 写入注册表 : "TASKS[tid] = entry"
    写入注册表 --> 结束
    记录错误 --> 结束
    跳过 --> 结束
```

**图表来源**
- [registry.py:45-118](file://framework/registry.py#L45-L118)
- [registry.py:120-200](file://framework/registry.py#L120-L200)
- [spec.py:560-703](file://framework/kernel/spec.py#L560-L703)

**本节来源**
- [registry.py:1-200](file://framework/registry.py#L1-L200)
- [spec.py:560-703](file://framework/kernel/spec.py#L560-L703)

### LOAD_ERRORS 的设计目的与排查方式

`LOAD_ERRORS` 的类型是 `list[tuple[str, str]]`，每条记录形式为 `(包名, "异常类名: 消息")`。设计意图很明确：

- **故障可见**：前端 `/api/agent/catalog` 会通过 `load_errors` 字段原样透出这些内容，让用户知道“哪些任务没起来”，而不是静默地少了一个任务。
- **故障隔离**：单个包失败不中断其余包的注册，避免“一个坏任务让全站瘫痪”。
- **诊断友好**：记录包含异常类型名和完整消息，可直接复制到搜索框定位问题根源。

排查方式：

1. **启动日志**：`discover()` 结束时打印 `🚀 任务注册表就绪：N 个任务`；若 `LOAD_ERRORS` 非空，紧接着打印 `⚠️ N 个任务包没加载起来（见 LOAD_ERRORS）`。
2. **Catalog API**：`GET /api/agent/catalog` 返回 `load_errors` 数组（对每个 tuple 调 `str()`），以及每个任务的 `manifest_error`。
3. **CI 断言**：`tests/test_registry.py::test_every_task_package_on_disk_is_registered` 会断言“磁盘上有的任务全部出现在 `TASKS` 中，且 `LOAD_ERRORS` 为空”，直接用作 CI 门禁。
4. **手动验证**：见下文“如何通过 devtools/verify_task.py 验证注册结果”。

```mermaid
flowchart LR
    A["discover() 扫描"] --> B{"加载成功?"}
    B -->|是| C["写入 TASKS"]
    B -->|否| D["LOAD_ERRORS.append((包名, 异常))"]
    D --> E["logger.error 打印堆栈"]
    E --> F["Catalog API 暴露 load_errors"]
    F --> G["开发者查看日志 / 前端红牌"]
```

**图表来源**
- [registry.py:170-200](file://framework/registry.py#L170-L200)
- [agent_api.py:380-500](file://agent_api.py#L380-L500)

**本节来源**
- [registry.py:170-200](file://framework/registry.py#L170-L200)
- [test_registry.py:1-200](file://tests/test_registry.py#L1-L200)

### 注册表与服务端路由、前端任务列表的协作关系

协作关系可以概括为：**服务端在启动时或每次请求时调用 `discover()`，然后以 `TASKS` 为依据回答前端。**

**server.py 的启动侧**

`server.py` 在构建 FastAPI 实例前调用一次 `registry.discover()`，注释明确写道“某个任务包炸了只进 registry.LOAD_ERRORS”。因此即使有任务包加载失败，服务仍能正常启动。

**agent_api.py 的 Catalog 侧**

- `GET /api/agent/catalog`：先 `registry.discover()`，再遍历 `sorted(registry.TASKS.items())`，为每条任务调用 `_manifest_of(tid, entry)` 拼装清单，同时附带 `load_errors` 与 `occupancy`。
- `GET /api/agent/catalog/{task_id}`：同样先 `discover()`，再从 `TASKS` 取该 id；找不到时列出所有非变体的 id 作为建议。

`_manifest_of(task_id, entry)` 的行为值得注意：

- 不执行任何步骤、不碰业务模块；
- 通过 `describe.manifest_for_dir(pkg)` 只读 `task.yaml` 与 `flow.yaml` 的声明面（步骤构成、产物、是否问人）；
- 若 `manifest_for_dir` 抛异常，只在该条任务的 `manifest_error` 字段记录，**不阻塞整个目录响应**。

前端据此渲染任务列表：展示 `name`、`description`、`tags`、`steps`、`products`、`has_form`、`interactive`（是否为 `llm`/`collab`）等信息。

```mermaid
sequenceDiagram
    participant FE as "前端"
    participant API as "agent_api.catalog"
    participant Reg as "registry.discover()"
    participant DS as "describe.manifest_for_dir"
    participant FL as "flow_yaml.load_flow"

    FE->>API: GET /api/agent/catalog
    API->>Reg: discover()
    Reg-->>API: TASKS 已填充
    loop 每个条目
        API->>DS: manifest_for_dir(pkg)
        DS-->>API: steps / products / kinds
        API->>FL: load_flow(flow_dir) 仅用于计数与描述
        FL-->>API: Workflow
        API-->>FE: {tasks[], load_errors[], occupancy}
    end
```

**图表来源**
- [agent_api.py:380-500](file://agent_api.py#L380-L500)
- [registry.py:170-200](file://framework/registry.py#L170-L200)

**本节来源**
- [server.py:50-60](file://server.py#L50-L60)
- [agent_api.py:380-500](file://agent_api.py#L380-L500)

### 如何通过 devtools/verify_task.py 验证注册结果

`devtools/verify_task.py` 提供一条命令来检查“任务包能不能被框架跑起来”（不跑 CAD、不连模型）：

- `python devtools/verify_task.py demo_hello_gate` —— 按任务 id 找对应目录；
- `python devtools/verify_task.py tasks/demo_hello_gate` —— 直接传目录；
- `python devtools/verify_task.py --all` —— 先 `registry.discover()`，再逐条检查所有非变体任务；
- `python devtools/verify_task.py --all --json` —— 机器可读输出。

它做的事比注册表更深一层：

1. 解析 `manifest_for_dir(pkg)`，校验 `task.yaml` 合法性；
2. `load_flow(flow_dir)` 校验 `flow.yaml` 的 schema、键白名单、标量归一、`sees`、步型；
3. 逐步校验实现能否解析（`code` 步要求 `step.py:run` 可调用；`llm` 步要求 prompt/system 至少有一个、tools 可解析、contract 是 Record；`collab` 步要求角色与 system）；
4. 校验 `needs` 依赖闭合（每一步的输入在它之前必须有人产出）；
5. 通过 AST 检查任务代码只碰门面（`devtools/lint_names.py`）。

`verify(pkg_dir)` 返回 `{"id": ..., "ok": bool, "problems": [...], "manifest": ...}`，`main()` 在非 `--json` 下以 ✅ / ❌ 格式打印并通过退出码表示是否有失败。

```mermaid
flowchart TD
    Entry(["verify_task main()"]) --> ParseArgs["解析 --all / --json / targets"]
    ParseArgs --> Targets{"targets 是否为空?"}
    Targets -->|是| Usage["打印用法并 return 2"]
    Targets -->|否| ForEach["遍历每个目标包"]
    ForEach --> Manifest["manifest_for_dir(pkg)"]
    Manifest --> Flow["load_flow(flow_dir)"]
    Flow --> Steps["_check_steps(wf)"]
    Steps --> Deps["_check_dependencies(wf)"]
    Deps --> Facade["_check_facade(pkg)"]
    Facade --> Report["汇总 problems 并返回 report"]
    Report --> JSON{"--json ?"}
    JSON -->|是| PrintJSON["print json.dumps(reports)"]
    JSON -->|否| PrintHuman["人类可读摘要"]
    PrintJSON --> Exit{"有失败?"}
    PrintHuman --> Exit
    Exit -->|否| OK["return 0"]
    Exit -->|是| FAIL["return 1"]
```

**图表来源**
- [verify_task.py:1-176](file://devtools/verify_task.py#L1-L176)

**本节来源**
- [verify_task.py:1-176](file://devtools/verify_task.py#L1-L176)

### 典型调用位置与返回数据结构

**典型调用位置**

| 位置 | 调用方式 | 说明 |
| --- | --- | --- |
| `server.py` | `registry.discover()` | 应用启动时扫一遍 |
| `agent_api.py` catalog 路由 | `registry.discover()` | 每次列出任务清单前刷新 |
| `devtools/new_task.py` | `registry.discover()` | 新任务生成向导中预检 |
| `devtools/verify_task.py` | `registry.discover()` | `--all` 模式下预检全部任务 |
| `tests/test_registry.py` | `registry.discover()` / `discover(root=TMP)` | 各用例覆盖真仓库、幂等、异常隔离等场景 |

**返回数据结构示例（语义描述）**

`discover()` 返回 `TASKS`，形如：

```
{
  "demo_panel_review": {
    "id": "demo_panel_review",
    "name": "评审任务",
    "description": "...",
    "skill": "",
    "form_module": "tasks.demo_panel_review.form",
    "run": <callable>,
    "variant": "",
    "variant_of": "",
    "tool_dir": None,
    "workdir": "demo_panel_review_work",
    "pkg_dir": "/绝对/路径/tasks/demo_panel_review",
    "source": "demo_panel_review/task.yaml",
    "tags": [],
    "version": 1
  }
}
```

若任务定义了 `variants`，则还会多出若干条目，其中：

- `variant`: 变体 key（例如 `"prod"` / `"dev"`）；
- `variant_of`: 回指本体 id；
- `id`: 由 `Variant.resolve_id(self.id)` 决定，默认 `{task.id}_{key}`；
- `name`: `{本体 name}（{label or key}）`；
- `workdir`: 由 `Variant.resolve_workdir(task_id)` 决定。

**本节来源**
- [registry.py:120-200](file://framework/registry.py#L120-L200)
- [spec.py:560-703](file://framework/kernel/spec.py#L560-L703)

### 自定义任务必须满足的命名与结构约定

| 约定 | 说明 | 违反后果 |
| --- | --- | --- |
| 包目录名 = `task.yaml` 的 `id` | 目录改名必须同步改 `id`，否则会报错 | `_read_spec` 抛 `ValueError`，进入 `LOAD_ERRORS` |
| `id` 必填且非空 | 允许省略，此时回退为目录名 | 报 `task.yaml 缺 id` |
| 包目录下必须有 `task.yaml` | 没有就跳过，不注册 | 静默不出现于列表 |
| `flow:` 指向的目录须存在 | 默认 `flow` | 路径解析失败 |
| `flow/flow.yaml` 必须合法 | schema 在白名单内 | `flow_schema` / `KernelError`，在运行时或 manifest 期失败 |
| `env:` 可选，形如 `<文件>.py:build_env` | 未解析会失败 | 报“不存在”，进入 `LOAD_ERRORS` |
| `form:` 可选，形如 `form.py` / `sub/form.py` | 会被转成 `tasks.<pkg>.sub.form` 点号路径 | 模块导入失败 |
| `variants` 的值必须是 mapping | 键参与白名单校验 | `check_keys` 抛错 |
| `entry:` 已移除 | 必须改用 `env:` | 报 `entry 已移除` |
| 包名不能以 `_` 或 `.` 开头 | 这类目录被视为模板/归档 | 被 `candidate_packages` 直接跳过 |
| 不要写 Python 注册代码 | 框架自发现 | 写了也会被忽略，除非是 `env:` / `form:` |
| 产物声明唯一性 | 同一文件可在多步重复声明（同一行重复由 schema 拦） | schema 报错 |

**本节来源**
- [registry.py:1-200](file://framework/registry.py#L1-L200)
- [spec.py:560-703](file://framework/kernel/spec.py#L560-L703)

## 依赖关系分析

```mermaid
classDiagram
    class Registry {
        +dict TASKS
        +list LOAD_ERRORS
        +discover(root, force) dict
        +reset() void
        +candidate_packages(root) list
        -_read_spec(pkg) dict
        -_task_from_spec(pkg, spec) Task
        -_normalize(entry, pkg_dir, source) dict
        -_form_module(pkg, form) str
        -_load_yaml() ModuleType
    }

    class Task {
        +string id
        +string name
        +string description
        +workflow Any
        +string skill
        +string form_module
        +string workdir
        +dict~Variant~ variants
        +tuple tags
        +int version
        +entries(pkg_dir) dict
        -_entry(pkg_dir, variant, tool_dir, workdir, name, description) dict
        -_make_run(variant, tool_dir, workdir) function
    }

    class Variant {
        +string key
        +string label
        +string id
        +string workdir
        +Any tool_dir
        +string description
        +resolve_id(task_id) string
        +resolve_workdir(task_id) string
    }

    class Workflow {
        +Sequence~Step~ steps
        +string name
        +string description
        +string base_dir
        +Any env
        +Any teardown
        +run(ctx, plan) Any
    }

    class Step {
        +string name
        +string kind
        +tuple needs
        +tuple sees
        +tuple gives
        +tuple deliverables
        +bool deliverable
        +bool console
        +boolean optional
        +int retry
        +Any default
        +validate() void
        +decl() StepDecl
        +meta() dict
        +resolve_run(base_dir) callable
    }

    Registry --> Task : "创建"
    Task --> Variant : "包含多个"
    Workflow --> Step : "包含多个"
    Task --> Workflow : "封装"
```

**图表来源**
- [registry.py:1-200](file://framework/registry.py#L1-L200)
- [spec.py:200-703](file://framework/kernel/spec.py#L200-L703)

**依赖要点**

- `registry.py` 对 `kernel/spec.py` 是**单向依赖**：它创建 `Task`/`Variant` 对象，但 `spec.py` 不知道注册表的存在。这使得 `spec.py` 可以做“纯数据层”的单元测试。
- `registry.py` 在运行时才 `import framework.kernel.env` 与 `flow_yaml`，避免循环导入。
- `server.py` 与 `agent_api.py` 是注册表的**消费者**，不反向影响注册逻辑。
- `tests/test_registry.py` 使用 `sandbox` 上下文管理器临时替换 `TASKS` 与 `LOAD_ERRORS`，并在退出后恢复原值，从而隔离测试副作用。

**本节来源**
- [registry.py:1-200](file://framework/registry.py#L1-L200)
- [spec.py:1-703](file://framework/kernel/spec.py#L1-L703)
- [server.py:50-60](file://server.py#L50-L60)
- [agent_api.py:380-500](file://agent_api.py#L380-L500)
- [test_registry.py:1-200](file://tests/test_registry.py#L1-L200)

## 性能考量

- **延迟导入**：`yaml`、`env`、`flow_yaml`、`refs` 都是在函数体内 `import` 的，首启开销最小。
- **幂等性**：`discover()` 内部对每个包检查 `any(str(pkg) == e.get("pkg_dir") for e in TASKS.values())`，已注册过的包直接跳过（除非 `force=True`）。这意味着连续多次 `discover()` 是 O(N) 的轻量操作。
- **I/O 后置**：`_task_from_spec` 构造的是**闭包**，真正的 `build_base` / `load_flow` 在真正 `run` 时才执行。所以注册阶段的耗时主要来自 YAML 读取与 schema 校验，远低于真实流程执行。
- **Catalog 走声明面**：`_manifest_of` 通过 `describe.manifest_for_dir` 只做声明读取，不调度工作流，不会因为某一步的实现有问题而拖慢整个目录列表。
- **GZip 中间件**：`server.py` 对静态资源启用 gzip（`minimum_size=512`），可减少每次首页的 JS/CSS 传输体积。

**本节来源**
- [registry.py:1-200](file://framework/registry.py#L1-L200)
- [agent_api.py:380-500](file://agent_api.py#L380-L500)
- [server.py:70-90](file://server.py#L70-L90)

## 故障排查指南

### 常见问题对照表

| 现象 | 可能原因 | 定位方式 |
| --- | --- | --- |
| 任务在磁盘上有但没有出现在列表中 | `task.yaml` 缺失、`id` 与目录名不符、包名以 `_`/`.` 开头 | 查 `LOAD_ERRORS`；断言 `test_every_task_package_on_disk_is_registered` 会直接失败 |
| `task.yaml` 的 `id` 写错 | `tid != pkg.name` 触发 ValueError | 错误消息含“必须等于目录名”，定位到具体包 |
| `task.yaml` 语法/缩进非法 | YAML 解析失败 | 进入 `LOAD_ERRORS`，日志包含完整堆栈 |
| `env:` 引用了不存在的文件 | `resolve_callable` 失败 | 错误消息含“不存在”；`test_env_ref_must_exist` 已覆盖该场景 |
| 还在用已废弃的 `entry:` | 被显式拒绝 | 错误消息含“entry 已移除”“改用 env” |
| 两个包用了同一个 `id` | 后者覆盖前者 | `logger.warning` 打印“任务 id … 被 … 覆盖” |
| 变体重名或与本体同名 | `Variant.__post_init__` 校验失败 | `VariantError` |
| 包名含非 ASCII 字符 | `task.yaml` 读写使用 UTF-8-SIG，本身没问题；但若文件名/路径被上游工具误判为非 UTF-8，可能在 `read_text` 或 `pathlib` 路径解析时报错 | 观察日志中该包的 `LOAD_ERRORS` 条目；建议在 Windows 上用 `utf-8-sig` 保存文件 |
| 流程定义非法 | `flow_yaml` schema 校验 | 出现在 `catalog/{task_id}` 的 `manifest_error` 或 `verify_task` 的 `problems` |

### 推荐排查流程

```mermaid
flowchart TD
    Start(["任务没出现 / 报错"]) --> Step1["1. 看启动日志中的 🚀 行数 与 ⚠️ 告警"]
    Step1 --> Step2["2. 打开 Catalog API 的 load_errors 字段"]
    Step2 --> Step3{"LOAD_ERRORS 非空?"}
    Step3 -->|是| Step4["按 (包名, 异常) 定位具体包"]
    Step3 -->|否| Step5["检查 manifest_error 与 verify_task 的 problems"]
    Step4 --> Step6["确认 id 与目录名一致、env 引用有效、flow.yaml 合法"]
    Step5 --> Step6
    Step6 --> Step7["修复后运行 python devtools/verify_task.py --all"]
    Step7 --> Step8{"全部 ✅ ?"}
    Step8 -->|是| Done(["通过"])
    Step8 -->|否| Step4
```

**本节来源**
- [registry.py:170-200](file://framework/registry.py#L170-L200)
- [agent_api.py:380-500](file://agent_api.py#L380-L500)
- [test_registry.py:1-200](file://tests/test_registry.py#L1-L200)

## 结论

`framework/registry.py` 用极小的代码量实现了“约定优于配置”的任务发现机制。它的核心设计取舍是：

- **只有一条注册契约**：`tasks/<id>/task.yaml` + `flow/flow.yaml`，没有任何隐式入口；
- **故障隔离**：`LOAD_ERRORS` 让任何一个坏任务都不会拖累整体可用性；
- **数据驱动**：`Task`/`Variant`/`Workflow`/`Step` 都在 `spec.py` 中只存数据，不碰 I/O，使得校验、序列化、前端展示共用同一份结构；
- **可验证**：`discover()` 的幂等性、`verify_task.py` 的声明面检查、`test_registry.py` 的全包断言，构成了从开发到 CI 的完整闭环。

对于使用者而言，记住三点即可：包名就是 `id`、`task.yaml` 是元信息的唯一出处、`flow/flow.yaml` 是流程的唯一声明。其余一切由框架自动完成。