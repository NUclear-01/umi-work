# flow.yaml 解析与 Schema 校验（kernel/flow_yaml.py + flow_schema.py）

<cite>
**本文档引用的文件**
- [framework/kernel/flow_yaml.py](file://framework/kernel/flow_yaml.py)
- [framework/kernel/flow_schema.py](file://framework/kernel/flow_schema.py)
- [framework/kernel/spec.py](file://framework/kernel/spec.py)
- [framework/kernel/refs.py](file://framework/kernel/refs.py)
- [framework/contract.py](file://framework/contract.py)
- [tests/test_flow_schema.py](file://tests/test_flow_schema.py)
- [tests/test_flow_yaml_lint.py](file://tests/test_flow_yaml_lint.py)
- [tests/fixtures/flow_yaml_features/flow.yaml](file://tests/fixtures/flow_yaml_features/flow.yaml)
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
10. [附录：完整示例与常见 YAML 报错修复](#附录完整示例与常见-yaml-报错修复)

## 简介

`flow.yaml` 是一套声明式流程描述：任务作者只需要在 `flow/flow.yaml` 里写出「步骤顺序、类型、凭依文件夹、数据契约、产物」，框架据此组装出可执行的 `Workflow`，再交给引擎运行。

设计上的关键取舍有三点：
- 把流程写成**数据**而非 Python 闭包——改流程只动 YAML 与对应文件夹。
- 把「哪些键合法、如何归一、如何校验」收束到 `flow_schema.py`，作为**唯一真源**：加载期失败，不留到运行时。
- 用白名单校验 + 错误文案中的“人能写出的键名”来保证 schema 演进可控，避免拼错键静默失效。

本文件聚焦两个模块的职责边界：
- `flow_yaml.py`：**逐阶段装配**——读 `flow.yaml`、解析每个 step 的 `folder`、自动发现 `step.py/tool/script/provide/instruction/system/skill/prompt.md` 等子组件，产出 `Step` / `AgentSpec` / `CollabSpec`。
- `flow_schema.py`：**语义校验与归一化**——定义 TOP/STEP/MODEL/COLLAB/ROLE/VARIANT 键白名单、`check_keys` 白名单规则、`as_tuple` / `normalize_step` / `normalize_collab`。

> 说明：文中所述“Pydantic 模型”实际实现为 `@dataclass`（见 `framework/kernel/spec.py`），包括 `Task` / `Variant` / `Workflow` / `StepDecl` / `ScoreCard` / `Field` / `Record` 等，其字段定义、默认值与必填性以源码为准。

## 项目结构

```mermaid
graph TB
    subgraph "声明层"
        FLOW_YAML["flow.yaml<br/>步骤声明"]
        SCHEMA["flow_schema.py<br/>键白名单/归一/校验"]
    end

    subgraph "装配层"
        LOADER["flow_yaml.py<br/>load_flow / _build_step"]
        REFS["refs.py<br/>resolve_attr / resolve_callable"]
    end

    subgraph "领域模型层"
        SPEC["spec.py<br/>Workflow/Step/AgentSpec/<br/>CollabSpec/Variant/Task"]
        CONTRACT["contract.py<br/>Record/Field/Number"]
    end

    FLOW_YAML --> LOADER
    LOADER --> SCHEMA
    LOADER --> REFS
    LOADER --> SPEC
    SPEC --> CONTRACT
    SCHEMA --> REFS
```

**图表来源**
- [framework/kernel/flow_yaml.py:1-60](file://framework/kernel/flow_yaml.py#L1-L60)
- [framework/kernel/flow_schema.py:1-60](file://framework/kernel/flow_schema.py#L1-L60)
- [framework/kernel/spec.py:297-400](file://framework/kernel/spec.py#L297-L400)

**Section sources**
- [framework/kernel/flow_yaml.py:1-120](file://framework/kernel/flow_yaml.py#L1-L120)
- [framework/kernel/flow_schema.py:1-80](file://framework/kernel/flow_schema.py#L1-L80)

## 核心组件

| 组件 | 职责 | 关键输出 |
| --- | --- | --- |
| `load_flow(flow_dir, *, env=None)` | 读取 `<flow_dir>/flow.yaml`，顶层校验，逐个 `_build_step`，返回 `Workflow` | `Workflow`（含 steps/name/description/base_dir/env/teardown） |
| `_build_step(row, flow_dir, index, env)` | 把一行 YAML 变为 `Step`；按 `kind` 分派 code/agent/collab | `Step` 对象 |
| `_agent_spec(...)` | 解析 `model:` 块、`contract`、`system`、`prompt`、`instruction`、`skills`、`tools`、`stop_when` | `AgentSpec` |
| `normalize_step(row, index)` | 白名单校验、步型一致性、`needs`/`sees`/`gives` 归一化 | `{name, kind, needs, sees, gives}` |
| `normalize_collab(row, flow_dir, name)` | 解析 `collab:` 块与 `roles:` 数组 | `CollabSpec` |
| `check_keys(row, allowed, where)` | 未知键当场抛 `KernelError` | 无（异常或 None） |
| `as_tuple(value, *, what)` | 字符串/列表/None → 去重后的元组，防标量被 `tuple()` 逐字符拆分 | tuple |

**Section sources**
- [framework/kernel/flow_yaml.py:60-180](file://framework/kernel/flow_yaml.py#L60-L180)
- [framework/kernel/flow_schema.py:60-225](file://framework/kernel/flow_schema.py#L60-L225)

## 架构总览

```mermaid
sequenceDiagram
    participant Caller as "调用方"
    participant Loader as "flow_yaml.load_flow"
    participant Schema as "flow_schema.normalize_step"
    participant Refs as "refs.resolve_attr"
    participant Model as "spec.Step / AgentSpec"

    Caller->>Loader: load_flow(flow_dir, env)
    Loader->>Loader: yaml.safe_load(flow.yaml)
    Loader->>Schema: check_keys(doc, TOP_KEYS)
    loop 每行 step
        Loader->>Schema: normalize_step(row, i)
        Schema-->>Loader: {name, kind, needs, sees, gives}
        alt kind == code
            Loader->>Loader: 校验 folder/step.py
            Loader->>Model: Step(code=f"{folder}/step.py:run")
        else kind in (agent, llm)
            Loader->>Loader: _agent_spec(row, folder, flow_dir)
            Loader->>Refs: resolve_attr(contract/system/instruction...)
            Loader-->>Model: AgentSpec(...)
            Loader->>Model: Step(agent=AgentSpec)
        else kind == collab
            Loader->>Schema: normalize_collab(row, flow_dir, name)
            Loader->>Model: Step(collab=CollabSpec)
        end
    end
    Loader->>Model: Workflow(steps, name, description, base_dir, env, teardown)
    Loader-->>Caller: Workflow
```

**图表来源**
- [framework/kernel/flow_yaml.py:60-180](file://framework/kernel/flow_yaml.py#L60-L180)
- [framework/kernel/flow_schema.py:120-225](file://framework/kernel/flow_schema.py#L120-L225)

## 详细组件分析

### `load_flow` 的解析流程

入口函数 `load_flow(flow_dir, *, env=None)` 的每一步都有明确的失败点：

1. 构造 `Path(flow_dir)/flow.yaml`，不存在则抛 `KernelError`。
2. `yaml.safe_load` 读取并解码 `utf-8-sig`；解析失败抛 `KernelError`。
3. 取出 `doc.get("steps") or []`；若不是 list 或为空抛 `KernelError(f"xxx 里没有 steps")`。
4. `check_keys(doc, TOP_KEYS, f"{yaml_path.name} 顶层")` —— 顶层**只允许** `name` / `description` / `steps` / `teardown`。
5. 对每一行调用 `_build_step(row, flow_dir, i, env)`。
6. 读取可选的 `teardown`，通过 `refs.resolve_attr(teardown, flow_dir, what="teardown")` 解析成 callable。
7. 返回 `Workflow(steps, name, description, base_dir=str(flow_dir), env, teardown)`。

**Section sources**
- [framework/kernel/flow_yaml.py:60-120](file://framework/kernel/flow_yaml.py#L60-L120)

### 逐阶段装配：`_build_step`

`_build_step` 是“YAML 行 → `Step`”的桥梁：

- 先 `normalize_step(row, index)` 做白名单与步型一致性校验。
- 从 row 取 `folder`（空则抛错）、`console`、`optional`、`retry`、`note`。
- 构造 `common` 字典：`needs` / `sees` / `gives` / `deliverables` / `default` / `refresh` / `park`。
- 分派：
  - `code`：要求 `folder/step.py` 存在，`Step(code=f"{folder_name}/step.py:run", **common)`。
  - `agent` / `llm`：`Step(agent=_agent_spec(row, folder, flow_dir, name, env), **common)`。
  - `collab`：`Step(collab=normalize_collab(row, flow_dir, name), **common)`。
  - 其他 type 直接抛 `KernelError`。

**Section sources**
- [framework/kernel/flow_yaml.py:120-180](file://framework/kernel/flow_yaml.py#L120-L180)

### 子组件自动发现机制

`flow.yaml` 本身**不列举** prompt / instruction / tool / skill / system 路径，这些由文件夹约定自动发现：

| 子组件 | 约定位置 | 加载方式 | 说明 |
| --- | --- | --- | --- |
| `step.py` | `folder/step.py` | `_build_step` 判定 must-exist（code 步） | 提供 `def run(io, env)` |
| `prompt.py` | `folder/prompt.py` | `_prompt_ref` 优先 | 模块级 `PROMPT`；若是 callable 则调用取值 |
| `prompt.md` | `folder/prompt.md` | `_prompt_ref` 回退 | 纯文本提示词文件引用 |
| `system.py` | `folder/system.py` | `_agent_spec` 自动发现 | `render_system(data)` → 动态 system |
| `instruction.py` | `folder/instruction.py` | `_agent_spec` 自动发现 | `build(data)` → 每轮指令 |
| `tool/*.py` | `folder/tool/` | `_tools_factory` | `make_tools(data, env, io)` 或 `TOOLS` 列表 |
| `skill/*.md` | `folder/skill/` | `_agent_spec` 排序收集 | 技能手册，多页时挂 `load_skill` |

**Section sources**
- [framework/kernel/flow_yaml.py:180-310](file://framework/kernel/flow_yaml.py#L180-L310)

### `flow_schema.py` 中的核心数据模型与字段

`flow_schema.py` 本身只定义**白名单常量 + 校验函数**，具体数据模型集中在 `framework/kernel/spec.py`。下表汇总其字段定义、默认值与“是否必填”。

#### `STEP_KEYS` / `TOP_KEYS` / `MODEL_KEYS` / `COLLAB_KEYS` / `ROLE_KEYS` / `VARIANT_KEYS`

| 常量 | 内容 | 作用 |
| --- | --- | --- |
| `TOP_KEYS` | `name`, `description`, `steps`, `teardown` | 顶层白名单 |
| `STEP_KEYS` | `name`, `type`, `folder`, `needs`, `sees`, `delivers`, `deliverables`, `console`, `note`, `optional`, `retry`, `default`, `contract`, `system`, `stop_when`, `refresh`, `park`, `model`, `collab` | 步骤级白名单 |
| `MODEL_KEYS` | `name`, `temperature`, `max_tokens`, `max_rounds`, `max_attempts`, `stream`, `writes`, `scope`, `timeout`, `episodes`, `refresh_every`, `heartbeat`, `episode_timeout`, `deadline`, `progress`, `nudge_after` | agent 步的 `model:` 块白名单 |
| `COLLAB_KEYS` | `rounds`, `max_no_improvement`, `goal`, `gate`, `stop`, `writes`, `deliverable_role`, `instruction`, `roles` | collab 块白名单 |
| `ROLE_KEYS` | `name`, `system`, `system_file`, `skills`, `tools`, `submit`, `scope`, `temperature`, `max_tokens`, `max_rounds`, `submit_name` | 角色对象白名单 |
| `VARIANT_KEYS` | `label`, `id`, `workdir`, `tool_dir`, `description` | task.yaml 变体白名单 |

> 注意：`prompt` / `instruction` / `tools` / `skill` **不是** yaml 键——它们靠文件夹自动发现，因此不会出现在 `STEP_KEYS` 中；若在 YAML 中手写会触发“不认识的键”。

**Section sources**
- [framework/kernel/flow_schema.py:20-80](file://framework/kernel/flow_schema.py#L20-L80)

#### `StepDecl`

| 字段 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `name` | `str` | — | 必须 |
| `kind` | `str` | — | 必须 |
| `deliverables` | `tuple` | `()` | 产物声明的只读视图 |
| `episodes` | `int` | `1` | 本轮 episode 数 |
| `writes` | `str` | `""` | 结果写进数据的键 |

方法 `files(*, optional=None)` 按 `optional` 过滤产物文件名；未给参数时返回全部。

**Section sources**
- [framework/kernel/spec.py:79-115](file://framework/kernel/spec.py#L79-L115)

#### `AgentSpec`

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `system` | — | 字符串或 callable(data) → str，**必填语义** |
| `prompt` | `""` | 任务书 .md 引用 |
| `skills` | `()` | 技能列表 |
| `tools` | `None` | ToolSpec 列表 / callable / 文件引用 |
| `output` | `None` | contract.Record 或 None（工具提交语义） |
| `instruction` | `""` | 每轮指令 |
| `scope` | `"LLM1"` | 模型作用域 |
| `temperature` | `0.1` | |
| `max_tokens` | `1024` | |
| `max_rounds` | `6` | |
| `max_attempts` | `2` | |
| `stream` | `False` | |
| `timeout` | `600.0` | 单次请求超时 |
| `episodes` | `1` | agent 步跑几轮 |
| `refresh_every` | `"episode"` | `episode` / `round` 二选一 |
| `heartbeat` | `15.0` | 生成心跳间隔（秒） |
| `episode_timeout` | `0.0` | 单 episode 时间预算 |
| `deadline` | `0.0` | 整个 agent 步时间预算 |
| `progress` | `()` | 哪些工具算“提交新事实” |
| `nudge_after` | `-1` | 连续只读不交卷时的提醒 |
| `stop_when` | `None` | 确定性停止判据 callable(io, h) → bool |
| `writes` | `""` | 结果写入数据的键 |

**Section sources**
- [framework/kernel/spec.py:116-175](file://framework/kernel/spec.py#L116-L175)

#### `ScoreCard`

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `hard_ok` | — | **必填**。硬约束过没过关（优先级最高） |
| `quality` | `0.0` | 质量分（越大越好） |
| `violations` | `[]` | 违规明细列表 |
| `hard_violations` | `[]` | 硬性违规明细列表 |
| `metrics` | `{}` | 读数 dict（播报用，最多 4 项） |

方法 `render()` 把卡渲染成下一轮角色可读的文本。

**Section sources**
- [framework/kernel/spec.py:258-296](file://framework/kernel/spec.py#L258-L296)

#### `Step`

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `name` | — | 必须，且全流唯一 |
| `kind` | `""` | 显式指定执行器类型 |
| `needs` | `()` | 数据依赖 |
| `sees` | `()` | 模型可见键（空 = 同 needs） |
| `gives` | `()` | 数据产出 |
| `run` | `None` | 内联可调用实现 |
| `code` | `""` | 代码引用 `"folder/step.py:run"` |
| `agent` | `None` | `AgentSpec` |
| `collab` | `None` | `CollabSpec` |
| `deliverable` | `False` | 是否有必产出的产物（由非 optional 推导） |
| `deliverables` | `()` | 产物声明的唯一一处 |
| `console` | `False` | 前端命令行入口 |
| `optional` | `False` | 失败不阻断后续 |
| `retry` | `0` | 失败重试次数 |
| `default` | `None` | 失败兜底值（dict） |
| `note` | `""` | 一句话锚点 |
| `skill` | `""` | 界面提示手册 |
| `refresh` | `""` | 生命周期钩子 |
| `park` | `""` | 等人期间资源收起 |

`__post_init__` 会立即调用 `validate()`，因此写错的声明在 import 期就爆炸，而不是运行中途才暴露。

**Section sources**
- [framework/kernel/spec.py:297-400](file://framework/kernel/spec.py#L297-L400)

#### `Workflow`

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `steps` | — | **必填**，至少一个 |
| `name` | `""` | |
| `description` | `""` | |
| `base_dir` | `""` | 凭依物根路径 |
| `env` | `None` | 运行期环境，原样传递 |
| `teardown` | `None` | callable(env) 收尾钩子 |

`__post_init__` 会重复检查步骤名、校验 teardown 可调用，并通过 `_check_refs` 做声明期路径存在性校验。

**Section sources**
- [framework/kernel/spec.py:463-600](file://framework/kernel/spec.py#L463-L600)

#### `Variant`

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `key` | — | **必填**，变体标识 |
| `label` | `""` | 展示标签 |
| `id` | `""` | 默认 `f"{task.id}_{key}"` |
| `workdir` | `""` | 默认 `f"{resolve_id(task_id)}_work"` |
| `tool_dir` | `None` | 相对任务包或绝对路径 |
| `description` | `""` | |

方法 `resolve_id(task_id)` / `resolve_workdir(task_id)` 用于展开注册表条目。

**Section sources**
- [framework/kernel/spec.py:578-600](file://framework/kernel/spec.py#L578-L600)

#### `Task`

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| `id` | — | **必填**，不能为空 |
| `name` | — | **必填** |
| `description` | `""` | |
| `workflow` | `None` | **必填**，必须是 `Workflow` 或 `callable(ctx)` |
| `skill` | `""` | |
| `form_module` | `""` | |
| `workdir` | `""` | |
| `variants` | `{}` | 各 key 对应 `Variant` |
| `tags` | `()` | |
| `version` | `1` | |

`entries(pkg_dir)` 展开本体 + 每个变体的注册表条目，额外携带 `variant_of`、`tool_dir`、`workdir` 等。

**Section sources**
- [framework/kernel/spec.py:602-680](file://framework/kernel/spec.py#L602-L680)

#### `Field` / `Record` / `Number`

定义于 `framework/contract.py`，构成输入参数的契约层。核心语义：
- `coerce(patch, base=...)` 采用**补丁语义**：patch 中不出现的字段保留 base 值。
- 解析失败的**回退目标是 base（上一轮值）**，不是字段默认值。
- 通过 `ContractViolation(kind=unparseable/out_of_range/clamped/unknown_key/coerced)` 对外暴露每一次丢弃/夹紧/归一。
- `Field` / `Number` 等字段类配合 `Record` 声明字段级校验规则；`Record.coerce` 负责整体合并与报告。

**Section sources**
- [framework/contract.py:1-80](file://framework/contract.py#L1-L80)

### `check_keys` 的白名单校验语义

`check_keys(row, allowed, where)` 的核心逻辑是：

- 计算 `unknown = sorted(set(row) - set(allowed))`；
- 只要存在未知键，立即抛 `KernelError`，错误文案中同时给出“哪里”和“认识的键都有哪些”。

这种设计的收益：
- **拼错键立刻报**——例如把 `default` 打成 `defualt`，原本以为有兜底的步骤会静默走失败分支，现在直接失败；
- **禁止“静默误读”**——如果某个键被加进白名单但解析代码从不读它，它会成为一个空转键；因此白名单的维护必须与解析代码严格同步；
- **错误文案面向人**——测试 `test_the_missing_key_hint_only_names_keys_a_human_can_write` 强制断言：缺键报错文案里**不允许出现内部字段名**（如 `gives`），只能出现用户能写的真实键（如 `delivers`、`needs`）。

相关约束还延伸到 `normalize_step`：当 `kind == "code"` 时，若写了 `contract` / `system` / `stop_when` / `refresh` / `model` / `collab` 任一，立即报错“code 步不该写 X”；当 `kind == "collab"` 时，要求必须有 `collab:` 块，且不能写 `contract` / `model` / `system` / `stop_when` / `refresh`。

**Section sources**
- [framework/kernel/flow_schema.py:60-140](file://framework/kernel/flow_schema.py#L60-L140)
- [tests/test_flow_schema.py:85-120](file://tests/test_flow_schema.py#L85-L120)

### 产物声明：`optional` vs `non_optional`

产物声明**只在 `deliverables` 中出现**（`flow_yaml._deliverables` 解析为 `[{"file","label","optional"}]`），其语义差异如下：

| 维度 | non_optional（默认 `optional: false`） | optional (`optional: true`) |
| --- | --- | --- |
| 是否必须有 | 必须有 | 可有可无 |
| 步骤成功后行为 | 框架按原名核对并登记；**缺失 → 步骤失败** | 只有代码点名时才登记；缺失**不算失败** |
| 典型场景 | 本次必然产出的结果图、结论文本 | 重导/重出时才有的草稿、备份文件 |
| 右栏呈现 | 必定有展开控件 | 仅当存在时显示 |

此外，同一步内**文件名不允许重复**（否则抛 `deliverables 里 xxx 重复声明了`）；每项支持简写字符串形式 `{file:"x.txt"}`，也会被归一为完整字典。

`default` 字段仅在 `row["default"]` 是 dict 时保留，作为该步骤失败时写进运行态的兜底值。

**Section sources**
- [framework/kernel/flow_yaml.py:270-310](file://framework/kernel/flow_yaml.py#L270-L310)
- [framework/kernel/spec.py:318-340](file://framework/kernel/spec.py#L318-L340)

### variants 如何生成多条流程入口

variants 定义在 `task.yaml` 的顶层（不在 `flow.yaml` 中），其 schema 白名单为 `VARIANT_KEYS`：

- `key`：变体主键，同时也是 `id` 的后缀（`{task.id}_{key}`）。
- `label`：展示名称。
- `id`：覆盖最终 id，默认拼接。
- `workdir`：会话目录，默认 `f"{resolve_id(task_id)}_work"`。
- `tool_dir`：工具链目录，覆盖运行期的 `ctx.tool_dir`。

`Task.entries(pkg_dir)` 的输出规律：
- 总是包含本体一条（`variant=""`，`variant_of=""`）。
- 每个变体追加一条（`variant_of=self.id`，`name` 后缀追加 `(label)`）。

`_task_from_spec` 在解析时会做两处校验：
1. 变体对象的每个键必须在 `VARIANT_KEYS` 之内，否则抛“不认识的键”（见 `test_task_variants_expand_from_yaml_spec`）。
2. 变体展开后不得与本体同名（`variant.key` 展开的 id 不可等于 `task.id`）。

**Section sources**
- [framework/kernel/flow_schema.py:60-75](file://framework/kernel/flow_schema.py#L60-L75)
- [framework/kernel/spec.py:602-680](file://framework/kernel/spec.py#L602-L680)
- [tests/test_flow_schema.py:200-225](file://tests/test_flow_schema.py#L200-L225)

### tests/test_flow_schema.py 覆盖的校验规则

该测试文件覆盖了四类规则，值得逐一列出：

1. **标量归一不会被拆成逐字符**  
   `test_scalar_needs_delivers_are_not_char_split`：`needs="workdir", delivers="decision"` → `("workdir",) / ("decision",)`。

2. **`as_tuple` 的规则**  
   `test_as_tuple_rules`：None→()、str→单元素 tuple、list/tuple→list、去重、非法类型抛错、空串键抛“空键”。

3. **空转键必须被拒绝**  
   `test_dead_keys_are_rejected`：`prompt` / `instruction` / `tools` / `skill` 四者均会被拒绝（因为它们通过文件夹自动发现而非 YAML 键）。

4. **`sees` 必须覆盖 `needs`（自己产出的键除外）**  
   `test_sees_must_cover_needs_unless_self_delivered`：`needs=[a,b], sees=[a], delivers=[b]` 合法；缺少 b 时报“超集 缺 b”。

5. **`sees: all` 是单一特殊值**  
   `test_sees_all_is_a_single_special_value`：不能在 `needs` / `gives` 中使用；与别的键混写时报“不能和别的键混写”。  
   `test_sees_all_really_passes_everything_to_the_model`：端到端验证 `sees: all` 会把全部键传给模型（并被逐值截断），而非什么都不传。

6. **步型与其键的一致性**  
   `test_step_type_owns_its_keys`：`code` 步不能写 `system`；`agent` 步不能写 `console:true`；`collab` 步缺少 `collab:` 块、`agent` 步误写 `collab`、`collab` 步误写 `model` 都会报错。

7. **collab 块解析**  
   `test_collab_block_parses_into_spec`：`CollabSpec` 的结构、producer 取第一个 role、`rounds` / `writes` / `submit` 对齐；同时确认 `pattern` 已从白名单删除（空转键）。  
   并覆盖 `roles` 非列表、角色缺 `system`、角色重名三类错误。

8. **varients 展开**  
   `test_task_variants_expand_from_yaml_spec`：`_task_from_spec` 展开出本体 + 变体，`entry["variant_of"]` 指向本体；变体未知键报错。

9. **缺键文案只使用人类可写的键名**  
   `test_the_missing_key_hint_only_names_keys_a_human_can_write`：断言错误消息不含内部 `gives`，而含 `delivers` / `needs`，并且这两个键确实存在于 `STEP_KEYS`。

**Section sources**
- [tests/test_flow_schema.py:1-252](file://tests/test_flow_schema.py#L1-L252)

### tests/test_flow_yaml_lint.py 覆盖的静态 lint 规则

该测试在**不建任务、不跑步骤**的前提下扫描 `tasks/**/flow.yaml`：

| 用例 | 规则 | 报错格式 |
| --- | --- | --- |
| `test_no_tabs_in_any_flow_yaml` | 任意行不允许 tab 缩进 | `相对路径:行号: 用 tab 缩进（YAML 不允许，必须用空格）` |
| `test_no_bom_and_utf8_decodable` | 不能有 BOM 头；内容必须可 decode(`utf-8`) | `...: 有 BOM（yaml.safe_load 会把它当正文）` / `...: 不是 UTF-8` |
| `test_every_flow_parses_and_has_steps` | YAML 可安全解析；存在 list 且非空的 `steps`；每项是 dict 且有 `name` 与 `folder`；`deliverables[i].file` 必填；`deliverables[i].optional` 必须是布尔值 | `...: ScannerError: ...` / `...: 没有 steps` / `... 第 N 步缺 name/folder` / `... 的 deliverables 每项都要有 file` / `... 的 optional 必须是 true/false` |

之所以需要这份纯静态检查，是因为带 tab 缩进的 YAML 会在“任务启动那一刻”才抛出 `ScannerError`，前端只看到“任务失败”，非常难定位；而且 `workflow` 是 callable 的任务时，`load_flow` 发生在运行时，错误也不会出现在 `tasks.LOAD_ERRORS`。

**Section sources**
- [tests/test_flow_yaml_lint.py:1-91](file://tests/test_flow_yaml_lint.py#L1-L91)

## 依赖关系分析

```mermaid
graph LR
    A["flow_yaml.py"] --> B["flow_schema.py"]
    A --> C["spec.py"]
    A --> D["refs.py"]
    B --> C
    B --> D
    C --> E["contract.py"]
```

**图表来源**
- [framework/kernel/flow_yaml.py:60-120](file://framework/kernel/flow_yaml.py#L60-L120)
- [framework/kernel/flow_schema.py:60-120](file://framework/kernel/flow_schema.py#L60-L120)
- [framework/kernel/spec.py:79-115](file://framework/kernel/spec.py#L79-L115)

耦合要点：
- `flow_schema.py` 不依赖 `flow_yaml.py`，是纯粹的数据校验层，可被 loader、脚手架、前端 manifest 共同消费。
- `flow_yaml.py` 是装配层，把 schema 校验结果与 refs 引用解析结合成 spec 对象。
- `spec.py` 与 `contract.py` 之间是单向依赖（spec 使用 Record）。

**Section sources**
- [framework/kernel/flow_schema.py:1-60](file://framework/kernel/flow_schema.py#L1-L60)
- [framework/kernel/flow_yaml.py:60-120](file://framework/kernel/flow_yaml.py#L60-L120)

## 性能考量

- `flow.yaml` 的解析发生在任务构建/加载期，**不走网络、不实例化 LLM**，开销主要来自 `yaml.safe_load` 与少量磁盘访问。
- `refs.load_module` 对同一文件的 mtime 做缓存复用，避免重复导入。
- `_tools_factory` 只做一次 `tool/*.py` 的 glob 与 import，之后合成一个闭包 `_make(data, env, io)`，运行期不再落盘。
- `ref.resolve_attr` 在加载期把 `contract` / `system` / `instruction` 解析成 callable 或文本，运行时只保留结果引用。
- `deliverables` 与 `producers_map` 只在创建 `Workflow` 时做一次遍历。

建议：
- 不要在 `deliverables` / `needs` / `sees` / `gives` 中放过大字符串，它们是进入任务元数据的通道。
- 谨慎使用 `refresh_every: round`——每次工具往返后刷新会插入一条用户消息，高频工具调用会产生大量对话帧。

[本节不提供代码片段引用，属于通用指导]

## 故障排查指南

| 症状 | 可能原因 | 修复方向 |
| --- | --- | --- |
| `找不到 flow.yaml：<path>` | `flow_dir` 下没有 `flow.yaml` | 确保任务包 `flow/flow.yaml` 存在 |
| `flow.yaml 解析失败：...` | YAML 语法错误 / BOM 头 | 用 UTF-8 编码保存，去掉 BOM；可用 `test_no_bom_and_utf8_decodable` 定位 |
| `xxx 里没有 steps` | `steps` 不是 list 或为空 | 补齐 `steps:` 列表 |
| `xxx 顶层 有 flow.yaml 不认识的键` | 顶层写了非 `name/description/steps/teardown` | 删除多余键 |
| `第 N 步「X」 有 flow.yaml 不认识的键` | 写入了 `prompt:/instruction:/tools:/skill:` 等非 yaml 键 | 改用 `prompt.py` / `instruction.py` / `tool/` / `skill/` 自动发现 |
| `只收字符串或列表（收到 int：...）` | `needs/sees/delivers` 给了数字 | 改为字符串或列表 |
| `X 里有空键（...）` | `needs: ["a", " "]` 有空串 | 删掉空串 |
| `sees 必须是 needs 的超集` | 模型可见范围小于数据依赖 | 补进 `sees` 或改 `sees: all`（自己 delivers 的键除外） |
| `` `all` 只能用在 sees`` | `needs: all` 或 `gives: all` | 把 `all` 移到 `sees` |
| `` `sees: all` 不能和别的键混写`` | `sees: [all, a]` | 单独 `sees: all` |
| `是 code 步，不该写 X` | code 步写了 agent-only 键 | 改成 `type: agent` |
| `是 agent 步，不该写 collab:` | agent 步误写 collab | 移除 `collab:` |
| `是 collab 步，缺少 collab: 块` | collab 步缺必要块 | 补齐 `collab: {...}` |
| `步骤「X」的 type=Y 不支持` | 拼错了 `type` | 使用 `code / agent / llm / collab` |
| `步骤「X」缺 folder` | 缺少凭依文件夹 | 补齐 `folder:` 并创建对应目录 |
| `是 code 类型，但 xxx 不存在` | `type: code` 却无 `step.py` | 补齐 |
| `deliverables 里有一项缺 file` | 产物项没有 `file` | 补齐 `file` |
| `deliverables 里 xxx 重复声明了` | 同一步内同名文件 | 改名 |
| `collab.roles 至少要有一个角色` | roles 为空 | 至少列出一个角色 |
| `角色缺 system（或用 system_file 引用）` | 角色既没 `system` 也没 `system_file` | 补充其一 |
| `角色重名` | 两个 role 用了同一个 `name` | 改名 |
| `workflow 至少要有一个 Step` | `steps` 为空 | 至少声明一步 |
| `步骤名重复` | 两步同名 | 改名 |
| `teardown 必须是 callable(env)` | teardown 不是可调用对象 | 用 `文件:名字` 引用 |

关于多语言：YAML 文件自身应为 **UTF-8 编码**；`load_flow` 使用 `utf-8-sig` 解码以兼容带 BOM 的文件，但若 BOM 位被显式检测到（lint 用例会拦截），会被视为问题。Python 侧字符串统一使用原生 Unicode。

**Section sources**
- [framework/kernel/flow_yaml.py:60-180](file://framework/kernel/flow_yaml.py#L60-L180)
- [framework/kernel/flow_schema.py:60-225](file://framework/kernel/flow_schema.py#L60-L225)
- [tests/test_flow_yaml_lint.py:30-91](file://tests/test_flow_yaml_lint.py#L30-L91)

## 结论

`flow.yaml` 的设计目标可以概括为三句话：**流程是数据、schema 是唯一真源、错误在加载期爆发**。

- `flow_yaml.py` 负责“怎么装”，即逐阶段读 YAML、校验 `folder`、按步型自动发现 `step.py/tool/script/provide/contract/instruction/system/skill/prompt.md`，并产出 `Step` / `AgentSpec` / `CollabSpec`。
- `flow_schema.py` 负责“为什么合法”，即维护 TOP/STEP/MODEL/COLLAB/ROLE/VARIANT 键白名单，用 `check_keys` 杜绝空转键，用 `as_tuple` 防止标量误读，用 `sees ⊇ needs` 与步型—键一致性保证声明面自洽。
- `spec.py` 中的 `Task` / `Variant` / `Workflow` / `StepDecl` / `ScoreCard` / `Step` 以及 `contract.py` 的 `Record` / `Field` 提供了完整的数据模型与契约层，其默认值与必填性决定了“写不出来的键会被拒绝、写得不对的会当场报错”。
- `tests/test_flow_schema.py` 与 `tests/test_flow_yaml_lint.py` 分别从**语义层面**与**纯静态层面**覆盖了所有关键分支，使 schema 演进始终处于受控状态。

未来如果要新增一个 YAML 键，正确做法是：先在对应白名单元组中加入键名，随后在解析代码中真正消费它，最后补上对应的测试断言——三者缺一不可，否则下一次 schema 审查就会暴露出空转键。

[本节为总结性陈述，不直接分析具体源码文件]

## 附录：完整示例与常见 YAML 报错修复

下面给出一个完整的 `flow.yaml` 示例（来自夹具），它演示了 code 步、agent 步与产物声明的用法：

| 部分 | 含义 |
| --- | --- |
| `name` / `description` / `teardown` | 顶层信息 + 全流程收尾钩子 |
| 步骤 1「读入」「出结论」 | `type: code`，`folder` 内写 `step.py`，`delivers` 给总线，`deliverables` 声明产物 |
| 步骤 2「判一判」 | `type: agent`，`needs:[seed]`、`sees:[seed, note_text]`、`delivers:[verdict]`；`contract` / `system` / `stop_when` / `refresh` 均为 `folder` 内文件引用；`model:` 中写明 `scope`、`temperature`、`max_tokens`、`max_rounds`、`episodes`、`refresh_every: round`、`timeout`、`stream`、`writes` |
| `optional: true` | “出结论”设为 optional，缺失不算失败 |
| `default` | 兜底值 `{report: {score: null, file: ""}}` |

参考夹具路径：[tests/fixtures/flow_yaml_features/flow.yaml:1-62](file://tests/fixtures/flow_yaml_features/flow.yaml#L1-L62)

常见 YAML lint 错误及修复方式一览：

| 错误现象 | 根因 | 修复 |
| --- | --- | --- |
| `用 tab 缩进（YAML 不允许，必须用空格）` | 使用了 Tab 缩进 | 全部换成空格缩进 |
| `有 BOM（yaml.safe_load 会把它当正文）` | 文件以 UTF-8-BOM 开头 | 用 UTF-8 无 BOM 重新保存 |
| `不是 UTF-8` | 文件编码非 UTF-8 | 转换为 UTF-8 |
| `没有 steps` | `steps` 缺失或不是非空列表 | 补齐 `steps:` |
| `第 N 步缺 name/folder` | 某 step 是映射但缺 `name` 或 `folder` | 补齐两个必填键 |
| `「xxx」的 deliverables 每项都要有 file` | 产物项少了 `file` | 补充 `file` 字段 |
| `xxx 的 optional 必须是 true/false` | `optional` 不是布尔 | 改成 `true` / `false` |
| `top-level 有 flow.yaml 不认识的键` | 顶层写了 `name/description/steps/teardown` 之外的键 | 删除该键 |
| `第 N 步「A」 有 flow.yaml 不认识的键` | 步骤级写了 `prompt:` / `instruction:` / `tools:` / `skill:` | 改用 `prompt.py` / `instruction.py` / `tool/` / `skill/` 自动发现 |
| `X 只收字符串或列表（收到 int：...）` | `needs` / `sees` / `delivers` 写了数字 | 改为字符串或列表 |
| `sees 必须是 needs 的超集（模型可见范围不能小于数据依赖）。缺：[b]。要么补进 sees，要么写成 \`sees: all\`（自己 delivers 的键不受这条约束）` | 模型看不到的键太多 | 在 `sees` 中补上，或在 self-delivers 的情形下保持现状 |
| `` `all` 只能用在 sees`` | `needs: all` 或 `gives: all` | 把 `all` 放到 `sees` |
| `` `sees: all` 不能和别的键混写（收到 [...]）`` | `sees: [all, a]` | 单独写 `sees: all` |
| `是 code 步，不该写 contract/system/stop_when/refresh/model/collab` | code 步误写 agent-only 键 | 改用 `type: agent` 或移除这些键 |
| `是 agent 步，不该写 collab:` | agent 步误写 collab | 移除 `collab:` |
| `是 collab 步，缺少 collab: 块` | collab 步没写 `collab:` | 补齐 `collab:` |
| `collab 步不应该写 XXX` | collab 步写了 `contract/model/system/stop_when/refresh` | 把这些内容放进 `collab:` |
| `步骤「X」的 type=Y 不支持（code / agent / llm / collab）` | `type` 拼写错误 | 修正为四种之一 |
| `deliverables 里有一项缺 file` | 产物项无 `file` | 补齐 |
| `deliverables 里 xxx 重复声明了` | 同名产物 | 改名 |
| `collab.roles 至少要有一个角色` | `roles` 为空或非列表 | 至少声明一个角色 |
| `角色「r」缺 system（或用 system_file 引用）` | 角色既无 `system` 也无 `system_file` | 补充其中一个 |
| `角色重名：r` | 两个角色 `name` 相同 | 改名 |
| `变体未知键` / `有 flow.yaml 不认识的键` | 变体对象出现了 `VARIANT_KEYS` 之外的键 | 删除多余键 |
| `步骤名重复：'xxx'（步骤名是右栏与数据归因的键）` | 两步同名 | 改名 |
| `Workflow 至少要有一个 Step` | `steps` 为空 | 至少声明一步 |

**Section sources**
- [tests/fixtures/flow_yaml_features/flow.yaml:1-62](file://tests/fixtures/flow_yaml_features/flow.yaml#L1-L62)
- [tests/test_flow_yaml_lint.py:30-91](file://tests/test_flow_yaml_lint.py#L30-L91)
- [tests/test_flow_schema.py:85-120](file://tests/test_flow_schema.py#L85-L120)