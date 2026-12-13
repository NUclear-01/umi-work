# 数据与 Artifact 抽象（kernel/data.py + refs.py + env.py）

<cite>
**本文档引用的文件**
- [framework/kernel/data.py](file://framework/kernel/data.py)
- [framework/kernel/refs.py](file://framework/kernel/refs.py)
- [framework/kernel/env.py](file://framework/kernel/env.py)
- [framework/kernel/engine.py](file://framework/kernel/engine.py)
- [framework/kernel/facade.py](file://framework/kernel/facade.py)
- [framework/kernel/flow_schema.py](file://framework/kernel/flow_schema.py)
- [framework/kernel/flow_yaml.py](file://framework/kernel/flow_yaml.py)
- [framework/context.py](file://framework/context.py)
- [tasks/demo_budget_split/env.py](file://tasks/demo_budget_split/env.py)
</cite>

## 目录
1. [介绍](#介绍)
2. [项目结构总览](#项目结构总览)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [关键组件深度分析](#关键组件深度分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能与路径约定](#性能与路径约定)
8. [常见问题排查](#常见问题排查)
9. [结论](#结论)

## 介绍

本文档围绕框架的**数据与资源抽象层**展开，目标是把"步骤间共享的数据""凭依物引用解析""运行期环境路径"以及"产物登记机制"讲清楚。这套抽象层位于 `framework/kernel/` 下，由四层协作完成：

- **数据总线**：`TaskData`（`data.py`），负责取、存、缺键报错、快照截断；
- **引用解析**：`refs.py`，负责把"路径.py:函数""包.模块:函数""相对路径字符串"变成可调用的对象或文件正文，并做路径存在性校验；
- **环境底座**：`EnvBase`（`env.py`），负责在流程加载之前拼好所有路径，对外只读；
- **产物通道**：`StepIO.deliver()/collect_products()`（`engine.py`）+ `context.artifact/deliver`（`context.py`），负责把文件写进会话输出目录并登记到右栏。

理解这四层的边界之后，任务作者就能回答三个问题：**值放哪、文件写哪、路径从哪拼**。

## 项目结构总览

下图给出数据/引用/环境三者与执行引擎的关系骨架：

```mermaid
graph TB
    subgraph "声明层"
        FlowYAML["flow.yaml"]
        FlowSchema["flow_schema.py<br/>键白名单 / needs/sees/delivers 归一"]
    end

    subgraph "内核层 framework/kernel"
        DataMod["data.py<br/>TaskData 数据总线"]
        RefsMod["refs.py<br/>load_sibling / resolve_callable"]
        EnvMod["env.py<br/>EnvBase / build_base / ensure_workdir"]
        EngineMod["engine.py<br/>StepIO / collect_products / _register_deliverables"]
        ContextMod["context.py<br/>artifact / deliver / outputs_dir"]
        FacadeMod["facade.py<br/>ctx_of / workflow_of"]
    end

    subgraph "任务侧 tasks/*"
        TaskEnv["env.py<br/>build_env(base) 扩展 EnvBase"]
    end

    FlowYAML --> FlowSchema
    FlowSchema --> EnvMod
    EnvMod --> EngineMod
    RefsMod --> FlowSchema
    RefsMod --> EngineMod
    DataMod --> EngineMod
    FacadeMod --> EngineMod
    TaskEnv --> EnvMod
    EngineMod --> ContextMod
    ContextMod --> EngineMod
```

**图表来源**
- [framework/kernel/flow_schema.py:1-200](file://framework/kernel/flow_schema.py#L1-L200)
- [framework/kernel/env.py:1-100](file://framework/kernel/env.py#L1-L100)
- [framework/kernel/engine.py:1-200](file://framework/kernel/engine.py#L1-L200)
- [framework/kernel/refs.py:1-156](file://framework/kernel/refs.py#L1-L156)
- [framework/context.py:250-380](file://framework/context.py#L250-L380)

**章节来源**
- [framework/kernel/data.py:1-193](file://framework/kernel/data.py#L1-L193)
- [framework/kernel/env.py:1-100](file://framework/kernel/env.py#L1-L100)

## 核心组件

### TaskData：跨步骤共享的决策量通道

`TaskData` 是一次任务运行内的共享数据，一个任务挂一个实例（挂在 `ctx.data` 上）。它只做三件事：取（`require()` 缺键点名）、存（`put()` 记下 by/ts 写入 `task_state.data`）、控（只收可 JSON 序列化的值，单个值超限截断）。

- **取值上限**：`MAX_VALUE_CHARS = 12_000`，超过就只留一句"截断说明"，避免把 `task_state` 撑爆；内存里仍是原值，步骤之间照常取用。
- **`snapshot()`**：每个键的值 + 谁写的 + 什么时候，给 `task_state.data` 与界面回看。
- **`summary()`**：轻量形态 `[{key, by, size, preview}]`，用于 `task_data` 事件推送。
- **`_missing_message()`**：拼接"应由 X 产出""当前已有键"两条提示，指出是上游真没产出，还是本步 `needs` 写错键名。

`set_producers` 由引擎在开跑前注入 `{key: step_name}`；`set_step` 由引擎在每步开始时调用，使后续所有 `put` 归因到这一步。

**章节来源**
- [framework/kernel/data.py:1-193](file://framework/kernel/data.py#L1-L193)

### refs.load_sibling：跨步骤/跨变体引用其他文件资源

`refs.py` 解决的是"代码、提示词、工具表、技能都按'从 base_dir 起的相对路径'声明"的问题。它提供两类形态：

| 引用形态 | 判断函数 | 行为 |
|---|---|---|
| 路径形如 `a/b/c.py:fn`（含 `/` 或 `\`，或后缀 `.md/.txt/.py`） | `looks_like_path` | 相对 `base_dir` 解析成绝对路径，再按文件名加载 |
| 标识符形如 `pkg.module:fn`（符合 `_IDENT` 正则） | `looks_like_callable_ref` | 走普通 `import_module` |

`read_text(ref, base_dir)` 用于读文本引用（prompt.md 等）：不是路径形态就原样返回，允许内联提示词。找不到报 `KernelError`，非 UTF-8 也报 `KernelError`。

`load_file_module` 用 `(路径, mtime)` 缓存模块：同一文件 `mtime` 不变就复用，改代码不用重启服务。

**`load_sibling(step_file, rel)`** 是本题最关键的函数之一：它先以 `step_file.resolve().parent` 为基准，再用 `load_module(base / rel)` 加载，从而让"同一步文件夹里的实现模块（如 `step.py` 旁边的 `tool/xxx.py`）"与工作目录无关。因为步骤文件夹名（`1_input`、`2_rates` …）不是合法 Python 包名，不能 `from .tool import`，只能统一按路径加载。

此外还有：
- `load_module(path, base_dir)`：按文件路径加载模块；
- `resolve_callable(ref, base_dir, *, what="函数")`：把引用解析成可调用的对象；
- `resolve_attr(ref, base_dir, *, what="对象")`：解析任意属性（Record、常量、callable 都行）；
- `check_ref(ref, base_dir, *, what="文件")`：**声明期校验**，只查路径形态，找不到就报，适合在 `flow.yaml` 解析阶段就暴露错误而不是等到第 5 步才 `FileNotFoundError`。

**章节来源**
- [framework/kernel/refs.py:1-156](file://framework/kernel/refs.py#L1-L156)

### env.EnvBase：路径推导规则与环境扩展方式

`EnvBase` 定义在 `framework/kernel/env.py` 中，是一个 `frozen` dataclass，即**只读**。它包含以下字段：

| 字段 | 类型 | 含义 |
|---|---|---|
| `task_id` | `str` | 任务 ID |
| `pkg_dir` | `Path` | `tasks/<id>/` |
| `flow_dir` | `Path` | `tasks/<id>/flow/` |
| `session_dir` | `Path` | `user_history/default/<会话>/` |
| `sessions_root` | `Path` | `…/default/`，扫历史会话用 |
| `outputs_dir` | `Path` | 会话/`outputs/` |
| `uploads_dir` | `Path` | 会话/`uploads/` |
| `workdir` | `Path` | 会话/`<workdir_name>/`（框架预建空目录） |
| `workdir_name` | `str` | `task.yaml` 的 `workdir:` |
| `variant` | `str` | 变体 key（`""` = 本体） |
| `tool_dir` | `Path \| None` | 变体自带的工具链目录 |
| `notify` | `Callable[[str, str], None]` | 给人播报一行 |
| `zwcad_bindings` | `Callable[[], list]` | 读当前 ZWCAD 绑定（每次现读） |

**`build_base(ctx, *, task_id, pkg_dir, flow_dir, workdir_name)`** 是"框架侧唯一一处拼路径"的地方：

- `session` = `ctx.session_dir` 或 `Path.cwd()`；
- `workdir` = `ctx.workdir_path` 或 `session / name`（name 为空时回到 `session`）；
- `outputs` = `ctx.outputs_dir` 或 `session / "outputs"`；
- `notify` 包装了 `ctx.progress(text, kind)`，播报失败绝不拖垮任务；
- `zwcad_bindings` 从 `ctx.get_zwcad_bindings` 取，不可 call 则退化为空列表。

**`ensure_workdir(base: EnvBase) -> Path`** 把会话工作目录建出来（幂等），并且文档明确要求**在第一步之前就建**（见 `docs/15 §4`）。

**扩展方式**：`EnvBase` 本身冻结，任务要可变活对象（worker、判据账本、已交付版本）就要写 `env.py` 自定义一个 `dataclass` 把 `base` 包起来。仓库示例 `tasks/demo_budget_split/env.py` 演示了这一模式——定义 `@dataclass class Env`，持有 `base: Any`，再加 `submitted`、`note` 等业务字段，再用 `def build_env(base) -> Env` 装配返回。框架只保存与转手 `env`，不解释里面有什么，`run(io, env)` / `refresh(io, env)` / `make_tools(data, env)` / `stop_when(io, env)` / `teardown(env)` 一律原样传递。

**章节来源**
- [framework/kernel/env.py:1-100](file://framework/kernel/env.py#L1-L100)
- [tasks/demo_budget_split/env.py:1-30](file://tasks/demo_budget_split/env.py#L1-L30)

## 架构总览

下面的架构图展示从 `flow.yaml` 到最终产物落盘的全链路：

```mermaid
sequenceDiagram
    participant Loader as "flow_yaml.py"
    participant Schema as "flow_schema.py"
    participant Env as "env.py"
    participant Engine as "engine.py"
    participant Ctx as "context.py"
    participant FS as "文件系统"

    Loader->>Schema: normalize_step(row, index)
    Schema-->>Loader: {name, kind, needs, sees, gives}
    Loader->>Env: build_base(ctx, task_id, pkg_dir, flow_dir, workdir_name)
    Env-->>Loader: EnvBase(含 session_dir/outputs_dir/workdir)
    Loader->>Loader: load_flow(flow_dir, env=env)
    Loader->>FS: ensure_workdir(base) → mkdir(parents=True)
    Engine->>Ctx: ctx.step(name)
    Engine->>Engine: _require_declared(step, data)
    Engine->>Ctx: ctx.deliver(filename)
    Ctx->>Ctx: deliverable 白名单校验
    Ctx->>FS: Path(self.outputs_dir) / name
    Ctx-->>Engine: artifact(...) 下发前端
```

**图表来源**
- [framework/kernel/flow_yaml.py:1-200](file://framework/kernel/flow_yaml.py#L1-L200)
- [framework/kernel/flow_schema.py:1-200](file://framework/kernel/flow_schema.py#L1-L200)
- [framework/kernel/env.py:1-100](file://framework/kernel/env.py#L1-L100)
- [framework/kernel/engine.py:1-477](file://framework/kernel/engine.py#L1-L477)
- [framework/context.py:250-380](file://framework/context.py#L250-L380)

## 关键组件深度分析

### 1）`artifact` / `deliver` / `collect_products` 的读写路径约定

这三个方法共同构成"产物"的统一出口，但语义不同：

| 方法 | 所属位置 | 约束 | 返回值 |
|---|---|---|---|
| `StepIO.artifact(filename, label="")` | engine.py | 底层入口，`filename` 必须已在 `outputs/` 下 | 文件名 |
| `StepIO.deliver(filename)` | engine.py | **只认 flow.yaml 的 deliverables**，不在声明或不在 `outputs/` 当场抛 | 文件名 |
| `Context.artifact(filename, url=None, label="")` | context.py | 若 `step_artifacts` 不为 `None` 且名字不在其中，抛 `KernelError` | 无 |
| `Context.deliver(filename)` | context.py | 同上，还要求 `Path(self.outputs_dir) / name` 是文件 | 文件名 |
| `StepIO.collect_products(src_dir) -> list[str]` | engine.py | 按 `decl().deliverables` 逐个拷贝到 `outputs/` 并登记 | 成功登记的文件名列表 |

**`StepIO.outputs_dir()`** 的实现是从 `ctx.outputs_dir` 取（若无则退回 `Path(".")`），因此**真正能登记的位置就是 `ctx.outputs_dir`**；这也是为什么 `collect_products` 内部会主动 `out.mkdir(parents=True, exist_ok=True)`。

**`collect_products` 的关键设计**：它解决"外部程序生成在别处的产物"这个场景——如果每个需要把别处产物搬进 `outputs/` 的步骤都要手写"声明→检查→拷贝→登记"这段样板，就会在仓库里复制多份（仓库确实出现过四份），而且 `optional` 的处理还不一致。唯一真源是 yaml，所以 `collect_products` 从 `self.decl().deliverables` 拉名单：

- 对每个 `item["file"]`，先在 `src / name` 找文件，找到就 `shutil.copyfile` 到 `out / name` 再调 `self.deliver(name)`；
- 找不到且不是 `optional`，播一行 ⚠️ 而**不抛**；
- 返回登记成功的文件名列表。

**注意**：`collect_products` 的"非 optional 缺项不抛"只是第一步告警，真正兜底的是引擎在步骤结束后调用 `_require_declared`——那时若仍有 `gives` 未落入数据，会抛出 `StepFailed`。同时 `_register_deliverables` 会对**非 optional** 的声明再次核对：`outputs/` 里没有对应文件就直接 `raise StepFailed("…声明的交付物没有生成：{fn} …")`。**non-optional 的缺失一定导致步骤失败**。

**`Context.deliver` 与 `Context.artifact` 的差异**：前者"只认声明"，名字不在本步 `deliverables`、文件或不在 `outputs/` 都当场报错，并维护 `step_delivered` 集合避免同一步重复占一行；后者是"原始通知"，在 `step_artifacts` 存在时会白名单校验。

```mermaid
flowchart TD
    Start(["collect_products(src_dir)"]) --> Src["src = Path(src_dir)"]
    Src --> Out["out = Path(self.outputs_dir())<br/>out.mkdir(parents=True, exist_ok=True)"]
    Out --> Loop{"遍历 decl().deliverables"}
    Loop -->|有 item| Name["name = item['file'] 去空格"]
    Name --> Empty{"name 为空?"}
    Empty -->|是| Loop
    Empty -->|否| Here{"src / name 是文件?"}
    Here -->|是| Copy["shutil.copyfile(src/name, out/name)<br/>self.deliver(name)"]
    Copy --> Got["got.append(name)"]
    Here -->|否| Optional{"item['optional'] ?"}
    Optional -->|否| Warn["progress('⚠️ 没生成 name')"]
    Optional -->|是| Next["跳过"]
    Warn --> Loop
    Next --> Loop
    Loop -->|结束| Return(["return got"])
```

**图表来源**
- [framework/kernel/engine.py:116-165](file://framework/kernel/engine.py#L116-L165)
- [framework/kernel/context.py:273-330](file://framework/context.py#L273-L330)

**章节来源**
- [framework/kernel/engine.py:116-165](file://framework/kernel/engine.py#L116-L165)
- [framework/kernel/engine.py:458-477](file://framework/kernel/engine.py#L458-L477)
- [framework/context.py:273-330](file://framework/context.py#L273-L330)

### 2）`refs.load_sibling` 的跨步骤/跨变体引用

`load_sibling(step_file, rel)` 的调用形式是：

```
_tool = load_sibling(__file__, "tool/chain_flow.py")
```

其行为是：先 `Path(str(step_file)).resolve().parent` 得到 step.py 所在目录，再以该目录为基准拼接 `rel`，最后交给 `load_module`。这带来三点好处：

1. **与当前工作目录无关**：`__file__` 是模块被导入时的绝对路径，即使 CWD 变化也不会走偏；
2. **绕过包名限制**：`1_input`、`2_rates` 这类目录名不是合法包名，`from .` 会失败，统一走文件路径加载即可；
3. **支持跨步骤引用**：同一个任务的任何一步都能通过 `load_sibling` 拿到本文件夹下的 `tool/`、`contract.py`、`instruction.py` 等，而不需要通过 `flow.yaml` 里的 `base_dir` 去拼另一条路径。

`load_module` 内部使用 `_CACHE` 字典做 `(path, mtime) -> module` 缓存，避免重复 `exec_module`。异常处理方面：

- `stat().st_mtime` 失败 → `KernelError("步骤模块读不到")`；
- `spec_from_file_location` 为 None/loader 为 None → `KernelError("无法加载步骤模块")`；
- 模块不存在 → `KernelError("模块文件不存在")`。

**`check_ref` 的声明期校验**：它只接受"像路径"的引用（`looks_like_path`），走到 `_abs(ref, base_dir)` 后直接 `is_file()` 判断，找不到就抛出带"声明写的是 …，基准目录 …"的 `KernelError`。这意味着错误会在 `load_flow` 阶段就被发现，而不是跑到第 N 步才崩溃。

**章节来源**
- [framework/kernel/refs.py:1-156](file://framework/kernel/refs.py#L1-L156)

### 3）`EnvBase` 的路径推导规则与子类扩展

**`build_base` 的路径优先级**（`env.py`）：

| 环境信息 | 取值顺序 |
|---|---|
| `session_dir` | `ctx.session_dir` → `Path.cwd()` |
| `workdir` | `ctx.workdir_path` → `session / workdir_name` → `session` |
| `outputs_dir` | `ctx.outputs_dir` → `session / "outputs"` |
| `tool_dir` | `ctx.tool_dir`（可能为 `None`） |
| `notify` | `ctx.progress`（失败吞掉异常） |
| `zwcad_bindings` | `ctx.get_zwcad_bindings`（不可 call 退化为空列表） |

**`sessions_root`** 固定为 `session.parent`，用于扫描历史会话。

**`ensure_workdir`** 是唯一负责创建目录的函数，且标记为幂等（`parents=True, exist_ok=True`），必须在第一步前调用。

**扩展方式**：由于 `EnvBase.frozen = True`，任务不能在其上赋值。正确做法是在 `tasks/<id>/env.py` 里定义自己的 `@dataclass` 包一层：

- `base`：保留对 `EnvBase` 的引用（所有路径一律从这里取）；
- `submitted`、`note` 等业务字段：存储跨轮次、跨工具的状态；
- `build_env(base) -> Env`：组装函数，框架在 `load_flow` **之前**调用一次，然后把结果原样传给 `run(io, env)` / `refresh(io, env)` / `make_tools(data, env, io)` / `stop_when(io, env)` / `teardown(env)`。

**"框架不认识里面的字段"** 这一纪律非常重要：`workflow.env` 是黑盒，任务可以自由扩展，只要遵循 `build_env(base)` 签名即可。

**章节来源**
- [framework/kernel/env.py:1-100](file://framework/kernel/env.py#L1-L100)
- [tasks/demo_budget_split/env.py:1-30](file://tasks/demo_budget_split/env.py#L1-L30)

### 4）这些抽象与 `StepIO.get()` / `deliver()` 的绑定关系

`StepIO` 是步骤代码看到的**唯一门面**（`engine.py`）。它的私有属性全部以下划线开头（`_ctx/_data/_step/_workflow/_task_dir`），任务代码不许直接访问。

- **`get(key, default=None)`**：委托给 `self._data.get(...)`，即 `TaskData.get`；
- **`put(key=None, value=None, **kw)`**：关键字写法走 `self._data.update(kw)`，位置参数写法走 `self._data.put(key, value)`；二者混用抛 `KernelError`；
- **`require(*keys)`**：委托给 `TaskData.require`，缺键抛 `DataValueMissing`；
- **`raw()`**：`TaskData.raw()` 的浅拷贝，只读；
- **`decl()` / `flow()`**：分别返回本步只读声明和整条流程的只读声明元组；
- **`artifact(filename, label="")`**：兜底调用 `self._ctx.artifact(...)`，假 ctx 下把异常降级为 progress 播报；
- **`deliver(filename)`**：委托给 `self._ctx.deliver(filename)`；
- **`collect_products(src_dir)`**：自行从 `self.decl().deliverables` 枚举产物，拷贝到 `self.outputs_dir()` 并登记。

**`StepIO.outputs_dir()`** 的 `getattr(self._ctx, "outputs_dir", None)` 决定了"能写到哪里"：它来自 `env.py` 中 `build_base` 算出的 `outs`，而 `outs` 又来自 `ctx.outputs_dir` 或 `session / "outputs"`。因此：

- 若宿主 `ctx` 没有设置 `outputs_dir`，则会落到相对当前工作目录的 `./outputs`；
- 若 `session_dir` 也没有，`build_base` 会退化成 `Path.cwd()`，同样导致相对路径。

**`context.py` 中的 `Context.artifact`** 接收 `filename`（必须是**文件名本身**，不能是完整路径），并在 `step_artifacts` 存在时做强白名单校验——这保证了"右栏里有什么"永远能和 `flow.yaml` 对照。

```mermaid
classDiagram
    class TaskData {
        -dict _values
        -dict _meta
        -callable _emit
        -dict _producers
        -str _by
        +contains(key) bool
        +keys() list
        +raw() dict
        +get(key, default) any
        +require(*keys) any
        +put(key, value) void
        +update(values, by) void
        +snapshot() dict
        +summary() list
        +set_producers(producers) void
        +set_step(name) void
    }

    class StepIO {
        -ctx _ctx
        -data _data
        -step _step
        -workflow _workflow
        -str _task_dir
        +task_dir() Path
        +session_dir() Path
        +outputs_dir() Path
        +data_dir() Path
        +require(*keys) any
        +get(key, default) any
        +put(key, value, **kw) void
        +raw() dict
        +decl() StepDecl
        +flow() tuple
        +progress(text, kind) void
        +artifact(filename, label) str
        +deliver(filename) str
        +collect_products(src_dir) list
        +program(argv, **kw) ProcResult
        +console(label, cmdline, cwd) Console
    }

    class EnvBase {
        +str task_id
        +Path pkg_dir
        +Path flow_dir
        +Path session_dir
        +Path sessions_root
        +Path outputs_dir
        +Path uploads_dir
        +Path workdir
        +str workdir_name
        +str variant
        +Path tool_dir
        +notify(text, kind) void
        +zwcad_bindings() list
    }

    class Env {
        +Any base
        +bool submitted
        +str note
    }

    StepIO --> TaskData : "委托 get/require/put/raw"
    StepIO --> StepIO : "deliver 委托 ctx.deliver"
    EnvBase <|-- Env : "包一层扩展业务字段"
```

**图表来源**
- [framework/kernel/data.py:1-193](file://framework/kernel/data.py#L1-L193)
- [framework/kernel/engine.py:1-200](file://framework/kernel/engine.py#L1-L200)
- [framework/kernel/env.py:1-100](file://framework/kernel/env.py#L1-L100)

**章节来源**
- [framework/kernel/engine.py:1-200](file://framework/kernel/engine.py#L1-L200)
- [framework/kernel/facade.py:1-36](file://framework/kernel/facade.py#L1-L36)
- [framework/context.py:250-380](file://framework/context.py#L250-L380)

### 5）产物在会话目录下的文件布局与生命周期

**布局**（`env.py` + `context.py` 共同决定）：

```
<session_dir>                          # user_history/default/<会话>/
├── outputs/                           # ctx.outputs_dir
│   ├── out.dxf                        # 某个 step 的产物
│   └── draft.dxf                      # optional 产物
├── uploads/                           # ctx.uploads_dir
└── <workdir_name>/                    # ctx.workdir，ensure_workdir 创建
```

**生命周期要点**：

1. **构建期**：`build_base` 在 `load_flow` 之前计算所有路径；
2. **工作目录**：`ensure_workdir(base)` 在第一步前 `mkdir(parents=True, exist_ok=True)`；
3. **写入期**：步骤代码必须先写文件到 `outputs/`，再通过 `deliver()` 或 `collect_products()` 登记；
4. **登记期**：`Context.deliver()` 要求文件已在 `outputs/`，否则抛 `KernelError("产物 {name} 不在 outputs/ 下，登记不了（先写文件再登记）")`；
5. **核对期**：引擎在步骤结束后调用 `_register_deliverables`，对 non-optional 的 `deliverables` 逐项核对 `outputs/` 是否存在文件，缺少即 `raise StepFailed("…声明的交付物没有生成：{fn} …")`；
6. **去重**：`delivered` 集合只在步骤末尾生效（每次重试都会重置为 `set()`），同一步内重复 `deliver()` 不会重复占一行；
7. **optional 的特殊语义**：只有代码里 `io.deliver()` 点名的才会登记，这里自动跳过，避免上一版残留文件被重复登记成"这一步又产出了一版"。

```mermaid
stateDiagram-v2
    [*] --> 已声明
    已声明 --> 已写入 : "写入了 outputs/ 下同名文件"
    已写入 --> 已登记 : "deliver() 通过白名单与路径检查"
    已登记 --> 已完成 : "引擎 _require_declared 核对通过"
    已声明 --> 已跳过 : "optional 且未登记"
    已写入 --> 步骤失败 : "non-optional 未被登记，_register_deliverables 抛 StepFailed"
    步骤失败 --> 尝试兜底 : "存在 default / optional 策略"
    尝试兜底 --> 已完成 : "吸收失败"
    尝试兜底 --> 步骤失败 : "无兜底策略"
```

**图表来源**
- [framework/kernel/engine.py:458-477](file://framework/kernel/engine.py#L458-L477)
- [framework/context.py:300-330](file://framework/context.py#L300-L330)

## 依赖关系分析

`refs.py` 被多处消费：`flow_yaml.py` 用它解析 `system`、`contract`、`instruction`、`stop_when`、`tools`、`teardown`；`flow_schema.py` 在 `normalize_collab` 中解析角色的 `system_file`。

```mermaid
graph LR
    FlowYAML["flow_yaml.py"] --> Refs["refs.py"]
    FlowYAML --> Schema["flow_schema.py"]
    Schema --> Refs
    FlowYAML --> Spec["spec.py"]
    Engine["engine.py"] --> Data["data.py"]
    Engine --> Ctx["context.py"]
    Engine --> Facade["facade.py"]
    Env["env.py"] --> Engine
    Env --> Context["context.py"]
    DemoEnv["tasks/demo_budget_split/env.py"] --> Env
```

**图表来源**
- [framework/kernel/flow_yaml.py:1-200](file://framework/kernel/flow_yaml.py#L1-L200)
- [framework/kernel/flow_schema.py:1-200](file://framework/kernel/flow_schema.py#L1-L200)
- [framework/kernel/engine.py:1-200](file://framework/kernel/engine.py#L1-L200)
- [framework/kernel/env.py:1-100](file://framework/kernel/env.py#L1-L100)

**关键依赖约束**：

- `flow_schema.py` 是**唯一的真源**：每个键要么被解析代码真的读，否则在 `check_keys` 阶段就报 `KernelError("{where} 有 flow.yaml 不认识的键"…)`；
- `as_tuple` 负责把 `needs/sees/delivers` 归一：标量会变成单元素元组，避免 `tuple("workdir")` 拆成字符键这种陷阱；
- `SEES_ALL = "all"` 是排障专用特殊值，不能和别的键混写；
- `sees ⊇ needs` 在加载期强制校验（自己 `delivers` 的键除外）。

**章节来源**
- [framework/kernel/flow_schema.py:1-200](file://framework/kernel/flow_schema.py#L1-L200)
- [framework/kernel/flow_yaml.py:1-200](file://framework/kernel/flow_yaml.py#L1-L200)

## 性能与路径约定

### 路径性能

- **`refs` 模块缓存**：`_CACHE` 以路径字符串为键、`(mtime, module)` 为值，`load_module` 在 `mtime` 相同的情况下直接返回缓存模块，避免重复 `exec_module`。这对"开发期反复改代码调试"很友好。
- **`makedirs` 幂等**：`ensure_workdir` 的 `parents=True, exist_ok=True` 保证多次调用无副作用；`collect_products` 内部的 `out.mkdir(parents=True, exist_ok=True)` 同理。
- **`TaskData` 截断**：`_clip(value)` 在 `MAX_VALUE_CHARS = 12_000` 之上只保留类名前缀的提示信息，避免 snapshot 把 `task_state` 撑爆；但**内存里仍是原值**，不影响步骤间正常取用。

### 路径约定速查

| 名称 | 来源 | 典型值 |
|---|---|---|
| `session_dir` | `ctx.session_dir` 或 `cwd()` | `user_history/default/<会话>` |
| `outputs_dir` | `ctx.outputs_dir` 或 `session / "outputs"` | `<session>/outputs` |
| `uploads_dir` | 恒为 `session / "uploads"` | `<session>/uploads` |
| `workdir` | `ctx.workdir_path` 或 `session / workdir_name` | `<session>/<workdir_name>` |
| `workdir_name` | `task.yaml` 的 `workdir:` | 如 `"budget"` |
| `flow_dir` | 传入 `load_flow` 的参数 | `tasks/<id>/flow` |
| `pkg_dir` | 传入 `build_base` 的参数 | `tasks/<id>` |

### 实际路径拼接示例

- **在步骤里读取同文件夹的契约**：用 `refs.load_sibling(__file__, "contract.py")` 取得模块；
- **解析 flow.yaml 中的引用**：用 `refs.resolve_callable("2_decide/tool/llm_tools.py:make_tools", flow_dir)`，`base_dir` 为 `flow_dir`；
- **写出产物**：先用 `open(Path(self.outputs_dir()) / "out.dxf", ...)` 写文件，再调 `self.deliver("out.dxf")`；
- **收集外部产物**：在步骤末尾调 `gots = self.collect_products("/tmp/prog_out")`，它会按 `flow.yaml` 的 `deliverables` 逐个拷贝过来；
- **拼装可选文件路径**：`os.path.join(str(env.base.workdir), filename)` —— 优先用 `env.base.workdir`（明确的工作目录）而非 `env.base.session_dir`。

## 常见问题排查

### 1）`outputs` 权限不足

**现象**：`collect_products` 或步骤代码写到 `outputs/` 时报 `PermissionError` / `OSError`。

**根因**：`build_base` 计算的 `outputs_dir` 可能落在 `Path.cwd()` 之下（当 `ctx.outputs_dir` 与 `ctx.session_dir` 都未设置时），而该目录受 OS 权限控制。

**处理建议**：
- 在启动前显式设置 `ctx.outputs_dir`，确保它是任务有写入权限的目录；
- 确认 `session_dir` 指向可写位置；
- 不要把 `outputs` 硬编码为相对路径，始终从 `env.base.outputs_dir` 或 `io.outputs_dir()` 取。

### 2）session 目录未创建

**现象**：`run_workflow` 之前某些路径操作抛 `FileNotFoundError`。

**根因**：`env.py` 注释明确指出 `ensure_workdir` 要"在第一步之前就建"（见 `docs/15 §4`）。若在更早的代码里直接访问 `base.workdir` 的子目录而未先调用 `ensure_workdir`，就会抛异常。

**处理建议**：在 `load_flow` 之前调用 `ensure_workdir(base)`，并把返回值作为 `workdir_path` 回传给上下文，这样 `SessionIO` 也能拿到一致的工作目录。

### 3）相对路径在不同 CWD 下失效

**现象**：测试环境与真实运行时行为不一致，同样的流程在 CWD 变更时找不到文件。

**根因**：
- `build_base` 中 `session = Path(getattr(ctx, "session_dir", None) or Path.cwd())`，当 `ctx.session_dir` 未设置时退化为当前目录；
- `refs.read_text` 中 `_abs` 对相对路径用 `Path(base_dir) / ref` 拼接，**`base_dir` 才是唯一可靠的基准**。

**处理建议**：
- 始终把 `flow_dir` 作为 `base_dir` 传给 `refs.*` 系列函数；
- 使用 `refs.looks_like_path` 与 `looks_like_callable_ref` 做类型分支，不要假设 `ref` 一定是路径；
- 使用 `__file__` 配合 `load_sibling` 定位同文件夹资源，它对 CWD 免疫。

### 4）"声明了 deliverables 却没出现"

**现象**：步骤报错 `步骤「X」声明产出 Y，却没写进运行态（`delivers` 只是声明，值要靠 return 或 io.put()）`。

**根因**：`_require_declared` 在每一步结束后扫描 `step.gives`，不在 `data.raw()` 里就抛 `StepFailed`。

**处理建议**：
- 确认 `delivers` 中的键真的通过 `io.put()` 或 `return` 写出；
- 确认 `default` 或 `optional` 语义是否符合预期；
- 对文件型产物，确认 `io.deliver()` 或 `io.collect_products()` 确实被执行到了。

### 5）产物文件名未出现在右栏

**现象**：文件已经落到 `outputs/`，但前端右栏看不到。

**根因**：
- 用了 `io.artifact()` 但文件不在 `outputs/` 下 → 白名单校验失败抛 `KernelError`；
- `deliverables` 中 `optional: true` → 不会自动登记，必须由代码显式 `deliver()`。

**处理建议**：对确定存在的产物使用 `io.deliver()`；对可选产物用 `io.deliver()` + `optional: true` 组合。

### 6）`load_sibling` 找不到模块

**现象**：`KernelError("步骤模块读不到")` 或 `KernelError("无法加载步骤模块")`。

**根因**：`refs.load_file_module` 中 `stat()` 失败或 `spec.loader` 为 None。

**处理建议**：
- 确认 `step_file` 传的是 `__file__`（模块绝对路径），而不是相对名；
- 确认 `rel` 相对于 `step.py` 所在目录存在且可读；
- 避免在模块级导入导致循环引用。

**章节来源**
- [framework/kernel/env.py:1-100](file://framework/kernel/env.py#L1-L100)
- [framework/kernel/refs.py:1-156](file://framework/kernel/refs.py#L1-L156)
- [framework/kernel/engine.py:458-477](file://framework/kernel/engine.py#L458-L477)
- [framework/context.py:273-330](file://framework/context.py#L273-L330)

## 结论

数据与资源抽象层的核心思想可以总结为"**一份真源、一条通道、一次拼路径**"：

1. **数据总线**（`TaskData`）：`require/put/get/snapshot` 是唯一的键值通道，截断保护 + 缺键点名，业务值优先于序列化能力；
2. **引用解析**（`refs.py`）：以 `base_dir` 为基准，`looklike_path / looklike_callable_ref` 分流，`load_module` 按 mtime 缓存，`load_sibling(__file__, rel)` 解决"同文件夹但非合法包名"的历史难题；
3. **环境底座**（`EnvBase`）：`build_base` 是框架侧唯一拼路径处，对外只读，任务用 `@dataclass` 包一层扩展活对象；
4. **产物通道**：`StepIO.deliver()` 强绑定 `flow.yaml` 的 `deliverables`，`collect_products()` 让"外部产物搬移"不再抄样板，`_register_deliverables` 在步骤结束处做最后一道非可选核验。

掌握这四条边界后，任务作者在扩展环境变量时只需做到两点：**新增字段写在 `env.py` 的 `@dataclass` 上，并通过 `build_env(base)` 装配返回**，其余一切路径一律从 `env.base.xxx` 取，不走第二份真值。