# 工作流引擎与 StepIO 门面（framework/kernel/engine.py）

<cite>
**本文档引用的文件**
- [engine.py](file://framework/kernel/engine.py)
- [flow_yaml.py](file://framework/kernel/flow_yaml.py)
- [spec.py](file://framework/kernel/spec.py)
- [data.py](file://framework/kernel/data.py)
- [console.py](file://framework/kernel/console.py)
- [kernel __init__.py](file://framework/kernel/__init__.py)
- [1_input step.py](file://tasks/demo_budget_split/flow/1_input/step.py)
- [2_rates step.py](file://tasks/demo_budget_split/flow/2_rates/step.py)
- [test_step_failure_modes.py](file://tests/test_step_failure_modes.py)
</cite>

## 目录

1. [引言](#引言)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [关键组件详解](#关键组件详解)
6. [依赖关系分析](#依赖关系分析)
7. [性能注意事项](#性能注意事项)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)

## 引言

这份文档聚焦工作流引擎的核心契约，目标是让读者能回答六个问题：

1. `run_workflow(ctx)` 如何按 `flow.yaml` 顺序推进步骤、收集返回值并处理异常。
2. `StepIO` 门面的全部方法语义，包括 `require`、`get`、`put`、`artifact`、`deliver`、`parked`、`collect_products`、`console`、`program`、`checkpoint`、`multi_guide`、`ask_form` 等。
3. 容错三件套的分工：`retry` 重试默认策略、`default` 缺省值注入、`optional` 可选产物在下游的缺失处理。
4. `deliver` 与 `artifact` 的关系——产出如何落到会话 `outputs/`，并被下一步通过 `io.get()` 或 `io.require()` 读取。
5. `step.py` 的纯函数约定，以及 checkpoint 中断恢复机制。
6. `Engine StateMachine` 的状态流转与失败分支，并用最小示例说明典型错误。

本仓库采用“声明式优先”的设计：流程顺序、输入键、产物声明和容错策略都写在 `flow.yaml`，任务代码只负责实现一步的业务逻辑。这样前端、框架和测试都能直接消费同一份数据形状，而不需要解析 Python 闭包。

## 项目结构

与本次文档直接相关的内核代码集中在 `framework/kernel`：

| 文件 | 职责 |
|---|---|
| `kernel/spec.py` | 仅定义形状对象：`Task`、`Workflow`、`Step`、`StepDecl`、`AgentSpec`、`CollabSpec` 和异常类型 |
| `kernel/flow_yaml.py` | 把 `flow.yaml` 解析为 `Workflow` 与 `Step`，同时归一化校验字段 |
| `kernel/engine.py` | 引擎驱动：`run_workflow`、`StepIO`、分派、交付物登记与容错收口 |
| `kernel/data.py` | 步骤间数据总线 `TaskData`，提供 `require` / `get` / `put` / `update` |
| `kernel/console.py` | 外部程序执行器与命令行面板事件 |
| `kernel/__init__.py` | 对外暴露 `StepIO`、`TaskData`、`KernelError` 等标准入口 |

```mermaid
graph TB
    subgraph "任务层"
        TaskPython["任务入口<br/>tasks/*/task_main.py"]
        StepPy["steps/*.py"]
    end

    subgraph "声明层"
        FlowYaml["flow.yaml"]
        Schema["flow_schema.py"]
    end

    subgraph "内核层"
        Loader["flow_yaml.load_flow"]
        Engine["engine.run_workflow"]
        Dispatcher["_dispatch"]
        DataBus["data.TaskData"]
        Console["console.Console"]
    end

    subgraph "宿主层"
        Ctx["ctx：<任务运行时上下文>"]
    end

    TaskPython --> Loader
    FlowYaml --> Loader
    Loader --> Engine
    Engine --> DataBus
    Engine --> Dispatcher
    Dispatcher --> StepPy
    Engine --> Console
    Engine --> Ctx
    StepPy --> Ctx
    StepPy --> Engine
```

**图表来源**
- [flow_yaml.py:80-130](file://framework/kernel/flow_yaml.py#L80-L130)
- [engine.py:360-477](file://framework/kernel/engine.py#L360-L477)
- [spec.py:100-180](file://framework/kernel/spec.py#L100-L180)

**章节来源**
- [kernel __init__.py:1-74](file://framework/kernel/__init__.py#L1-L74)
- [flow_yaml.py:1-130](file://framework/kernel/flow_yaml.py#L1-L130)
- [engine.py:1-30](file://framework/kernel/engine.py#L1-L30)

## 核心组件

### run_workflow 的执行模型

`run_workflow(workflow, ctx, *, plan=True)` 是工作流的调度中枢。它不做业务判断，只做四件事：保证数据总线可用、按 `workflow.steps` 的 YAML 顺序执行、收集每个步骤的返回值、用容错策略统一收口。

每步的核心阶段如下：

1. **停止检查与步骤归属**。进入循环前先调用 `ctx.check_stopped()`；然后调用 `ctx.step(step.name)`，并把该名称注册到数据总线，使后续所有 `put()` 都能归因到当前步骤。
2. **注入本步产物声明**。把 `step.deliverables` 转换成 `{文件名: label}` 字典写入 `ctx.step_artifacts`，并把已登记的 `ctx.step_delivered` 重置为空集合。
3. **组装门面**。创建 `StepIO`，设置 `_task_dir`；若步骤有 `note` 且类型为 console，则提前播报锚点信息。
4. **输入必到**。若有 `needs`，调用 `io.require(*step.needs)`；缺键时根据 `step.optional` 选择跳过或直接抛 `StepInputMissing`。
5. **记录产物基线**。调用 `_artifact_count(ctx)` 记录本轮开始前已有产物数。
6. **带重试的分派**。构造 `attempts = max(0, int(step.retry)) + 1` 次尝试，每次调用 `_dispatch(step, io)`；遇到 `TaskStopped` 立即上抛，遇到 `LLMUnavailable` 且没有 `default` / `optional` 时也上抛。
7. **失败收口**。若无结果且最后一次抛出异常：`default` 写入兜底值并继续；`optional` 只播警告；否则抛 `StepFailed`。
8. **合并返回值**。成功分支才把 `result` 写入数据总线。
9. **声明承诺校验**。对成功分支调用 `_require_declared(step, data)`，把 `delivers` 中没写进运行态的键变成明确的 `StepFailed`。
10. **产物登记**。只有真正成功的步骤才调用 `_register_deliverables(io, step)`；可选声明不会在这里自动登记，只能由 `io.deliver()` 点名。
11. **老写法自检**。若历史标志 `deliverable=True` 而 `deliverables` 为空且产物数未增加，则播一条提示，提醒任务应该调用 `io.deliver()`。

最终返回 `data.raw()`，即本次运行数据的浅拷贝。

```mermaid
flowchart TD
    Start(["进入 run_workflow"]) --> EnsureData["_ensure_data()"]
    EnsureData --> LoopStart{"还有步骤？"}
    LoopStart -->|"是"| StopCheck["ctx.check_stopped()"]
    StopCheck --> StepCtx["ctx.step(name)<br/>data.set_step(name)"]
    StepCtx --> InjectArt["注入 step_artifacts<br/>清空 step_delivered"]
    InjectArt --> NeedCheck{"有 needs？"}
    NeedCheck -->|"否"| ArtBefore["_artifact_count()"]
    NeedCheck -->|"是"| Require["io.require(*needs)"]
    Require --> NeedOK{"是否 optional？"}
    NeedOK -->|"是"| SkipStep["播告警并 continue"]
    NeedOK -->|"否"| ThrowInput["raise StepInputMissing"]
    ArtBefore --> RetryLoop["for attempt in range(1..attempt)"]
    RetryLoop --> Dispatch["_dispatch(step, io)"]
    Dispatch --> DispatchOK{"是否异常？"}
    DispatchOK -->|"否"| MergeData["data.update(result)"]
    DispatchOK -->|"是"| CatchKind{"异常类型"}
    CatchKind -->|"TaskStopped"| TopStop["向顶层上抛"]
    CatchKind -->|"LLMUnavailable<br/>且无 default/optional"| TopFail["向顶层上抛"]
    CatchKind -->|"其他失败"| NextAttempt{"还能重试？"}
    NextAttempt -->|"是"| RetryLoop
    NextAttempt -->|"否"| FailBranch{"有 default？"}
    MergeData --> DeclareOk["_require_declared()"]
    DeclareOk --> DeclOK{"声明兑现？"}
    DeclOK -->|"否"| DeclFail{"有 default 或 optional？"}
    DeclFail -->|"default"| UseDefault["data.update(default)"]
    DeclFail -->|"optional"| KeepOptional["播告警并接受"]
    DeclFail -->|"都不是"| ThrowDecl["raise StepFailed"]
    DeclOK --> RegisterDel[_register_deliverables()]
    UseDefault --> RegisterDel
    KeepOptional --> RegisterDel
    RegisterDel --> OldSelfCheck["旧 deliverable 自检"]
    OldSelfCheck --> LoopStart
    SkipStep --> LoopStart
    TopStop --> End(["结束"])
    TopFail --> End
    ThrowInput --> End
    ThrowDecl --> End
```

**图表来源**
- [engine.py:360-477](file://framework/kernel/engine.py#L360-L477)

**章节来源**
- [engine.py:360-477](file://framework/kernel/engine.py#L360-L477)
- [data.py:60-170](file://framework/kernel/data.py#L60-L170)

### StepIO 门面

`StepIO` 是步骤代码接触框架的唯一通道。设计动机很明确：任务代码如果可以直接访问 `ctx`、`step`、`workflow` 或 `data`，就会绕过输入契约、产物白名单和数据归因，导致“谁写的这个值”“这个产出到底有没有真正产生”无法核对。

`StepIO` 内部持有五个成员：`_ctx`、`_data`、`_step`、`_workflow` 和 `_task_dir`。对外所有能力都通过公开方法暴露，并且属性名加了下划线前缀表示私有。

下表按用途分组说明主要方法的参数、返回值和副作用。

| 方法 | 参数 | 返回值 | 副作用 |
|---|---|---|---|
| `task_dir()` | 无 | `Path` 或 `None` | 无 |
| `session_dir()` | 无 | 会话根目录路径或 `None` | 从 `ctx.session_dir` 读取 |
| `outputs_dir()` | 无 | 产物目录路径，不存在时回退到 `.` | 不创建目录 |
| `data_dir()` | 无 | 任务工作目录或会话目录 | 读 `ctx.workdir_path` / `ctx.session_dir` |
| `require(*keys)` | 一个或多个键 | 单键返回原值，多键返回元组 | 缺键抛 `DataValueMissing` |
| `get(key, default=None)` | 键与默认值 | `data.get(key, default)` | 无失败副作用 |
| `put(key=None, value=None, **kw)` | 位置或关键字写法 | 无 | 写 `TaskData` 并记录 `by` 与时间戳 |
| `raw()` | 无 | 数据浅拷贝 | 无 |
| `decl()` | 无 | 只读 `StepDecl` | 无 |
| `flow()` | 无 | 每步 `StepDecl` 元组 | 无 |
| `progress(text, kind="")` | 提示文本和类别 | 无 | 尽量发 `ctx.progress`，失败不抛 |
| `artifact(filename, label="")` | 产物名和标签 | 原始文件名 | 调用 `ctx.artifact()` 并计入产物计数 |
| `deliver(filename)` | flow.yaml 中已声明的文件名 | 底层登记结果 | 只在白名单内登记，否则抛 `KernelError` |
| `collect_products(src_dir)` | 外部程序产物目录 | 成功登记的文件名列表 | 复制到 `outputs/`、登记非 `optional` 项 |
| `program(argv, **kw)` | 命令参数 | 子进程结果 | 实时推送输出到命令行面板 |
| `console(label="", cmdline=(), cwd=".")` | 面板标识、命令行、工作目录 | `Console` | 创建控制台通道 |
| `ask(prompt, default, **kw)` | 人工提问 | 用户提交值 | 触发宿主交互界面 |
| `ask_form(prompt, fields, **kw)` | 表单定义 | 表单结果 | 触发表单面板 |
| `checkpoint(prompt, **kw)` | 中断提示 | 由 ctx 解释的结果 | 可能长时间挂起并落盘状态 |
| `check_stop()` | 无 | 可能抛 `TaskStopped` | 长循环应每圈调用 |
| `parked()` | 上下文管理器 | `_Stay` | 必要时收起/恢复常驻资源 |
| `pending_import` | 可读写属性 | 上传件解析结果 | 供表单协议取走 |

`deliver` 与 `artifact` 的差别很关键：

- `deliver(filename)` 面向“声明式产物”。文件名必须出现在本步 `deliverables` 中；文件必须真实存在于 `outputs/`；框架用它生成右栏下载入口。这是 YAML 驱动流程下的首选接口。
- `artifact(filename, label="")` 是底层接口。它会直接调用 `ctx.artifact()` 并把文件名加入产物计数；YAML 声明中的 `label` 由框架登记，不需要在这里重复。老代码可以继续使用，但新任务应尽量走 `deliver()`，让“右栏有什么”永远能和 YAML 逐项对照。

`checkpoint` 的中断语义是“人还在外面”。当 `mode=text/choice/form/guide/multi_guide` 由 `ctx` 解释时，它会把当前运行态、当前步骤、进度消息和必要快照写下来；用户操作后由宿主重新拉起任务。因此，checkpoint 前后不应留下孤儿文件、未关闭的子进程或未成对的常驻资源；这些要交给 `io.parked()` 管理。

`multi_guide` 不是独立方法，而是传给 `checkpoint(..., mode="multi_guide")` 的模式。它在表单或多轮引导场景里把用户交互打包为一条结构化提示；具体模式语义由 `ctx.checkpoint` 解释，`StepIO` 只透传。

```mermaid
classDiagram
    class StepIO {
        - "_ctx"
        - "_data"
        - "_step"
        - "_workflow"
        - "_task_dir"
        + task_dir()
        + session_dir()
        + outputs_dir()
        + data_dir()
        + require(keys)
        + get(key, default)
        + put(key, value, kw)
        + raw()
        + decl()
        + flow()
        + progress(text, kind)
        + artifact(filename, label)
        + deliver(filename)
        + collect_products(src_dir)
        + program(argv, kw)
        + console(label, cmdline, cwd)
        + ask(prompt, default, kw)
        + ask_form(prompt, fields, kw)
        + checkpoint(prompt, kw)
        + check_stop()
        + parked()
        + pending_import
    }

    class TaskData {
        - "_values"
        - "_meta"
        - "_emit"
        - "_producers"
        - "_by"
        + require(*keys)
        + get(key, default)
        + put(key, value)
        + update(values, by)
        + raw()
        + snapshot()
        + set_producers(producers)
        + set_step(name)
    }

    class Step {
        + name
        + gives
        + needs
        + deliverables
        + optional
        + retry
        + default
        + executor
    }

    StepIO --> TaskData : "读写数据"
    StepIO --> Step : "只读声明"
```

**图表来源**
- [engine.py:31-240](file://framework/kernel/engine.py#L31-L240)
- [data.py:60-193](file://framework/kernel/data.py#L60-L193)
- [spec.py:100-180](file://framework/kernel/spec.py#L100-L180)

**章节来源**
- [engine.py:31-240](file://framework/kernel/engine.py#L31-L240)
- [data.py:1-193](file://framework/kernel/data.py#L1-L193)

### 容错三件套

容错策略定义在每一步上，不在任务代码里散落条件分支。三者分工如下表。

| 策略 | 生效时机 | 行为 | 典型用法 |
|---|---|---|---|
| `retry` | 步骤抛出异常时 | 最多再试 `int(retry)` 次；`attempts = max(0, retry) + 1`；每次重试重置 `ctx.step_delivered` | 网络请求、临时 I/O、偶发的 LLM 响应抖动 |
| `default` | 步骤执行失败或缺少声明产物时 | 先播 `⚠️ ...改用兜底值`，再把 `default` 作为 dict 以 `by=step.name` 写入运行态，之后继续往下跑 | 可选换算表、可跳过的外部分析 |
| `optional` | 输入缺失或步骤整体失败时 | 失败不阻断后续；输入缺失只播 `⚠️ 跳过「X」`；产物缺失也只接受当前步骤失败 | 中间版本图、辅助校验结果 |

需要注意三个细节：

1. `retry` 只对“抛出异常”的那类失败生效。步骤正常返回 `None` 不视为失败，也不会触发 `default`。
2. `LLMUnavailable` 在无 `default` 且无 `optional` 时会直接上抛；有了 `default` 或 `optional` 时，任务可以选择用兜底值或跳过。
3. `default` 的 dict 会用 `data.update(step.default, by=step.name)` 写入；这一步本身会播 `⚠️ 「X」失败，改用兜底值：...`。

`optional` 会在两个位置被检查：

- 输入阶段：`io.require(*step.needs)` 抛 `DataValueMissing` 后，`optional` 分支只播告警并 `continue`。
- 失败收口阶段：既没有结果也没有 `default` 时，改为播告警并通过。

`collect_products` 对缺失非 `optional` 产物的处理是“报警但不抛”：它遍历 `self.decl().deliverables`，把存在的文件复制到 `outputs/` 并登记；对于不在目录里的文件，若非 `optional`，只播一行“没生成 X”，最后仍由框架在非 `optional` 声明核验时判失败。这样一次缺图不会立刻杀掉整条流程，但右栏会清楚显示少了哪个产物。

```mermaid
flowchart TD
    Fail(["步骤失败或缺少声明产物"]) --> HasRetry{"attempts < attempts+1？"}
    HasRetry -->|"是"| LogRetry["log 失败并重试"]
    LogRetry --> RunAgain["_dispatch() 再次尝试"]
    HasRetry -->|"否"| Kind{"异常类型"}
    Kind -->|"TaskStopped"| Top["向上冒泡"]
    Kind -->|"LLMUnavailable<br/>且无 default/optional"| Top
    Kind -->|"数据缺键"| InputFail["StepInputMissing/DataValueMissing"]
    Kind -->|"其它失败"| HasDefault{"有 default？"}
    HasDefault -->|"是"| UseDefault["data.update(default,<br/>by=step.name)"]
    HasDefault -->|"否"| IsOptional{"是 optional？"}
    IsOptional -->|"是"| MarkSkip["播告警<br/>标记失败但不阻断"]
    IsOptional -->|"否"| Raise["raise StepFailed"]
    UseDefault --> DeclareCheck["继续 _require_declared"]
    MarkSkip --> DeclareCheck
    DeclareCheck --> End(["进入下一步"])
```

**图表来源**
- [engine.py:400-477](file://framework/kernel/engine.py#L400-L477)
- [flow_yaml.py:120-160](file://framework/kernel/flow_yaml.py#L120-L160)

**章节来源**
- [engine.py:400-477](file://framework/kernel/engine.py#L400-L477)
- [2_rates step.py:1-43](file://tasks/demo_budget_split/flow/2_rates/step.py#L1-L43)

### deliver 与 artifact 的关系

产物是“给人看、让人下载的文件”，数据键是“步骤之间传递的结构化值”，两者职责不能混。

```mermaid
sequenceDiagram
    participant Step as "step.py"
    participant IO as "StepIO"
    participant CTX as "ctx"
    participant ENGINE as "engine.run_workflow"

    Step->>IO: "write 结果到 outputs/"
    Step->>IO: "deliver(name)"
    IO->>CTX: "ctx.deliver(name)"
    Note over IO,CTX: "name 必须在 ctx.step_artifacts 白名单中"
    CTX-->>IO: "登记并递增产物计数"
    ENGINE->>ENGINE: "_artifact_count()"
    ENGINE->>ENGINE: "_dispatch() 成功后 _require_declared()"
    ENGINE->>ENGINE: "_register_deliverables()"
    Note over ENGINE: "非 optional 项未找到文件或未登记则 StepFailed"
```

**图表来源**
- [engine.py:110-200](file://framework/kernel/engine.py#L110-L200)
- [engine.py:430-477](file://framework/kernel/engine.py#L430-L477)

步骤产出的完整链路如下：

1. `step.py` 把文件写到 `io.outputs_dir()`，通常是 `<会话>/outputs/xxx`。
2. 步骤调用 `io.deliver("filename")`。`deliver` 会把 `filename` 交给 `ctx.deliver`；此时 `ctx.step_artifacts` 必须是本步 `deliverables` 的名称白名单。
3. 步骤结束后，若该步骤执行成功，引擎调用 `_register_deliverables(io, step)`。
4. 非 `optional` 且未在 `ctx.step_delivered` 中登记过的声明项会被强制核查：如果 `outputs_dir/filename` 不存在，抛 `StepFailed("声明的交付物没有生成")`。
5. 已存在时，调用 `io.artifact(fn, label)` 登记到右侧面板；已经由代码显式登记的项会跳过，避免同一文件在右栏占两行。
6. 后续步骤读取的是数据总线，而不是磁盘。若希望下一步拿到文件名，应在数据总线里写入键，例如 `return {"layout": "out.dxf"}`，再用 `io.require("layout")` 取得。

注意：**`deliver` 不写数据总线**。它只登记文件。下一步想拿产物名或路径，应当走 `io.get()` / `io.require()`。

**章节来源**
- [engine.py:110-200](file://framework/kernel/engine.py#L110-L200)
- [engine.py:430-477](file://framework/kernel/engine.py#L430-L477)

### step.py 纯函数约定与 checkpoint 中断恢复

`code` 类型步骤的入口约定为：

```python
def run(io, env) -> dict:
    ...
    return {"键": 值}
```

要点如下：

- 入口函数固定为 `run(io, env)`；文件名固定为 `step.py`，文件夹名必须与 `flow.yaml` 的 `folder:` 一致。
- 第一个参数是 `StepIO`，第二个是任务装配的 `env`。框架不解释 `env` 的内容，只是按 `task.yaml` 的 `env:` 原样传入。
- 返回值可以是 `dict`、`None` 或任意对象。`None` 和 `dict` 保持原样返回给引擎；其它类型会被包装成 `{step.name: 值}`。
- 纯函数语义体现在：输入来自 `io.require` / `io.get` 和 `env`，输出通过 `return` 或 `io.put` 进入数据总线。跨步骤共享状态不走模块级全局变量。
- 失败应该抛异常。异常由引擎捕获并按 `retry/default/optional` 决定策略。
- 如果只做了副作用而没有 `return`，`_dispatch` 会返回 `None`；真正的裁决发生在 `_require_declared`——它比较 `step.gives` 和 `data.raw()`，差多少就报多少。

`checkpoint` 用于“人在环”的中断恢复。流程是先播提示、把状态落盘，再由宿主重新拉起任务。最佳实践是：

- 长循环每一圈都要调用 `io.check_stop()`，避免用户点击中止后循环停不下来。
- 常驻资源用 `io.parked()` 包裹：退出时默认恢复，除非任务显式调用 `stay(False)` 表示不再需要恢复。
- 不要手动配对 `pause()` / 恢复逻辑，因为异常分支最容易漏掉后半段。
- `checkpoint` 后不要假设宿主一定会原路重跑相同路径；如果某段业务确实不该重复执行，需要用数据总线中的状态键做幂等控制。

**章节来源**
- [engine.py:210-240](file://framework/kernel/engine.py#L210-L240)
- [engine.py:290-360](file://framework/kernel/engine.py#L290-L360)
- [1_input step.py:1-41](file://tasks/demo_budget_split/flow/1_input/step.py#L1-L41)

### Engine StateMachine 的状态流转与失败分支

严格地说，引擎并不使用显式的有限状态机类，而是用“步骤序列 + 数据状态 + 异常分支”的组合表达状态机：

- 每个步骤开始时，`data.set_step(step.name)` 建立当前数据归属。
- 每步结束时，`data.update(result or default)` 得到下一轮的 `TaskData._values`。
- 失败分支有三种形态：继续、跳过、终止。

```mermaid
stateDiagram-v2
    [*] --> 就绪
    就绪 --> 步骤N : "run_workflow(steps[N])"
    步骤N --> 校验输入 : "set_step + io.require"
    校验输入 --> 步骤N : "输入齐全"
    校验输入 --> 跳过 : "optional + DataValueMissing"
    校验输入 --> 终止 : "non-optional + DataValueMissing"
    步骤N --> 执行业务 : "_dispatch"
    执行业务 --> 重试 : "异常且可重试"
    重试 --> 执行业务
    执行业务 --> 声明校验 : "返回 dict 或 None"
    声明校验 --> 步骤N : "delivers 已兑现"
    声明校验 --> 兜底 : "default"
    声明校验 --> 跳过 : "optional"
    声明校验 --> 终止 : "no default and no optional"
    步骤N --> 产物登记 : "成功"
    产物登记 --> 步骤N : "_register_deliverables"
    产物登记 --> 终止 : "非 optional 文件缺失"
    跳过 --> 步骤Nplus1 : "continue 下一条"
    兜底 --> 产物登记
    终止 --> [*]
    步骤Nplus1 --> [*] : "全部完成并返回 data.raw()"
```

**图表来源**
- [engine.py:400-477](file://framework/kernel/engine.py#L400-L477)
- [spec.py:100-180](file://framework/kernel/spec.py#L100-L180)

## 详细组件分析

### engine.py 的执行流水线

`engine.py` 承担三层责任：

| 区域 | 函数 | 责任 |
|---|---|---|
| 门面 | `StepIO` | 封装 `ctx` / `data` / `step` / `workflow` |
| 数据准备 | `_ensure_data` | 构造或复用 `TaskData`，绑定生产者映射 |
| 分派 | `_dispatch` | 把 code / llm / collab 三种执行器接入同一返回值约定 |
| 契约 | `_require_declared` | 保证 `delivers` 不只是注释 |
| 工具 | `_Stay`、`_short` | parked 资源开关、异常消息截断 |
| 调度 | `run_workflow` | 顺序推进、重试、兜底、产物核验 |
| 产物 | `_register_deliverables`、`_artifact_count` | 声明式产物登记与基线对比 |

`_dispatch` 的返回约定值得单独强调：

- code：返回 `None` 或 `dict`；其它类型自动包一层 `{step.name: out}`。
- llm：`run_agent_step` 返回空值时抛 `StepFailed`，避免把“模型白跑一轮”误当成“这步什么都没并”；若指定了 `writes`，结果包装为 `{writes: values}`。
- collab：`run_collab_step` 返回结果后，用 `collab.writes or step.name` 作为键。
- 未知执行器：抛 `KernelError`。

`_require_declared` 是防止静默失败的关键：`missing = [k for k in (step.gives or ()) if k not in data.raw()]`，只要差一个就报 `StepFailed`，并且消息里列出全部缺失键和步骤名。

**章节来源**
- [engine.py:241-360](file://framework/kernel/engine.py#L241-L360)
- [engine.py:430-477](file://framework/kernel/engine.py#L430-L477)

### data.py 的数据总线契约

`TaskData` 是一个任务内的共享字典扩展，但它有三层额外纪律：

1. **写归因**。每次 `put` 会把 `_by` 写入 `_meta[key]`。`_by` 由 `data.set_step(name)` 更新，因此回溯时能看到是哪个步骤写了哪条键。
2. **事件通知**。若初始化时传入了 `emit`，写入后会推 `{"type": "task_data", "keys": ..., "items": [...]}`。
3. **值大小控制**。`snapshot()` 和 `_preview()` 会把超过 `MAX_VALUE_CHARS` 的值截断，避免 `task_state.data` 被几何体或 DataFrame 撑爆。

`require` 的报错信息由 `_missing_message` 拼装：缺少键、应产出的步骤、当前已有键，最后给出两条排障建议。它返回单个值或元组，便于多键批量验证。

**章节来源**
- [data.py:1-193](file://framework/kernel/data.py#L1-L193)

### flow_yaml.py 的声明契约

`load_flow(flow_dir, *, env=None)` 会：

- 读取 `<flow_dir>/flow.yaml`；找不到或解析失败抛 `KernelError`。
- 要求 `doc.get("steps")` 是非空列表，否则抛 `KernelError`。
- 逐个调用 `_build_step(row, flow_dir, i, env)`。
- 构造 `Workflow`，其中包含 `steps`、`name`、`description`、`base_dir`、`env` 和可选 `teardown`。

`_build_step` 负责把 YAML 行转成 `Step`：

- 通过 `normalize_step` 归一化 `name`、`kind`、`needs`、`sees`、`gives` 等。
- 强制存在 `folder:`，不存在抛 `KernelError`。
- code 类型检查 `folder/step.py`，然后把 `code` 写成 `<folder_name>/step.py:run`。
- agent / llm 类型构造 `AgentSpec`。
- collab 类型走 `normalize_collab`。
- 通用字段包括 `deliverables`、`default`、`retry`、`optional`、`console`、`note`、`refresh` 和 `park`。

`deliverables` 的语义由 `flow_yaml.py` 顶部的文档和 `engine.py` 的登记逻辑共同保证：非 `optional` 表示“一定有”，文件缺失就是失败；`optional` 表示“可能有”，只认代码显式登记，缺了就放过。

**章节来源**
- [flow_yaml.py:80-190](file://framework/kernel/flow_yaml.py#L80-L190)

### spec.py 的形状与异常

`spec.py` 是唯一不含 I/O 的内核文件，它定义了所有数据结构和异常类型：

| 类型 | 用途 |
|---|---|
| `KernelError` | 内核层可预期异常的根 |
| `StepInputMissing` | 步骤开始前输入缺失 |
| `StepFailed` | 步骤执行失败且策略允许上抛 |
| `SkillNotFound` | 技能文件找不到 |
| `VariantError` | 变体声明非法 |
| `Step` | 步骤形状 |
| `StepDecl` | 供步骤代码使用的只读声明视图 |
| `AgentSpec` | 单模型步骤配置 |
| `CollabSpec` / `Role` | 多模型协作配置 |
| `Workflow` / `Task` | 工作流与任务壳 |

`StepDecl.files(optional=None)` 是步骤读取产物清单的稳定方式，支持只取 `optional=True` 或 `optional=False` 的文件列表。

**章节来源**
- [spec.py:1-200](file://framework/kernel/spec.py#L1-L200)

### 端到端最小示例

下面用一个最小步骤演示 `step.py` + `io.deliver()` 的端到端用法。示例只描述结构，具体实现请参考 `1_input step.py` 的写入与登记路径。

```mermaid
flowchart LR
    Inputs["上游数据键"] --> Run["step.py 的 run(io, env)"]
    Run --> Write["写入 io.outputs_dir()/x.txt"]
    Run --> Deliver["io.deliver('x.txt')"]
    Run --> PutKey["io.put('output', 'x.txt')"]
    Deliver --> Next["engine._register_deliverables()"]
    PutKey --> NextStep["下游 step.py<br/>io.require('output')"]
```

一个最小可运行的 `flow/1_sample/step.py` 应该做到：

1. 保证 `io.outputs_dir()` 对应的目录存在。
2. 把产物文件写入该目录。
3. 调用 `io.deliver("x.txt")`。
4. 把产物名或路径通过 `return {"output": "x.txt"}` 或 `io.put(output="x.txt")` 放进数据总线。
5. 在 `flow.yaml` 的对应步骤中声明 `deliverables`，文件名与 `io.deliver()` 一致。

参考路径：

- 产物写入：[1_input step.py:27-35](file://tasks/demo_budget_split/flow/1_input/step.py#L27-L35)
- 产物登记：[1_input step.py:36](file://tasks/demo_budget_split/flow/1_input/step.py#L36)
- 数据产出：[1_input step.py:37-41](file://tasks/demo_budget_split/flow/1_input/step.py#L37-L41)

**章节来源**
- [1_input step.py:1-41](file://tasks/demo_budget_split/flow/1_input/step.py#L1-L41)
- [engine.py:430-477](file://framework/kernel/engine.py#L430-L477)

## 依赖关系分析

内核模块之间的依赖方向是单向的：任务 → 内核，内核不反向 import 任务。

```mermaid
graph LR
    Spec["spec.py"] --> Loader["flow_yaml.py"]
    Spec --> Console["console.py"]
    Data["data.py"] --> Engine["engine.py"]
    Spec --> Engine
    FlowYaml["flow_yaml.py"] --> Engine
    KernelInit["kernel/__init__.py"] --> Engine
    KernelInit --> Data
    KernelInit --> Console
```

**图表来源**
- [kernel __init__.py:1-74](file://framework/kernel/__init__.py#L1-L74)
- [engine.py:1-30](file://framework/kernel/engine.py#L1-L30)

关键耦合点：

- `engine.py` 依赖 `data.TaskData` 作为唯一数据源，依赖 `spec.Step` / `Workflow` 作为执行计划，依赖 `facade.ctx_of` 和 `workflow_of` 反查上下文与工作流。
- `flow_yaml.py` 依赖 `refs` 解析 `system.py`、`contract.py`、`tool`、`teardown` 等可调用引用。
- `agent.py` 和 `collab.py` 由 `_dispatch` 动态导入，避免冷启动成本和无需要的模块引入。
- `console.py` 的 `Console` 和 `ProcResult` 只在 `io.console()` / `io.program()` 时被引入。

**章节来源**
- [kernel __init__.py:1-74](file://framework/kernel/__init__.py#L1-L74)
- [engine.py:241-360](file://framework/kernel/engine.py#L241-L360)
- [flow_yaml.py:1-130](file://framework/kernel/flow_yaml.py#L1-L130)

## 性能注意事项

1. **数据键体积**。`TaskData.snapshot()` 对超过 `MAX_VALUE_CHARS` 的值会截断，内存里仍是原值。不要把几何模型、二进制数据或大 DataFrame 放进数据键；应该写文件，再把文件名放进数据键。
2. **事件开销**。`TaskData` 每次写入都会构造 `summary()` 列表并通过 `emit` 推送。`task_data` 广播失败被 `try/except` 保护，不会影响业务流程，但高频小键仍可能带来一定 UI 更新压力。
3. **动态导入**。`agent` 和 `collab` 在执行时才导入，减少非 llm/collab 流程的加载时间。
4. **重试次数**。`attempts = max(0, int(step.retry)) + 1` 意味着 `retry=0` 也至少执行一次。`retry` 越大，`_time_span` 和 `_dispatch` 调用的次数越多。
5. **产物复制**。`collect_products` 会对每个声明文件执行一次磁盘判断与可能的 `shutil.copyfile`；`deliverables` 列表过大时应拆分步骤。

## 故障排查指南

### KeyError 取不到产物

**症状**：下游步骤调用 `io.require("key")` 时报 `DataValueMissing`，或上层收到 `StepInputMissing`。

**原因**：上游没有把 key 写进数据总线。常见情况是：

- 上游只调了 `io.deliver("file.txt")`，但没有 `return {"file.txt": ...}` 或 `io.put(file_txt="file.txt")`。
- 上游 `return` 的键名拼写不同。
- 上游 `delivers: ["verdict"]` 但代码只写了 `io.put(wanted="...")`。
- 上游正常返回了 `None`，因此 `_dispatch` 认为“什么都没并”，最终由 `_require_declared` 报 `delivers` 未兑现。

**定位方法**：

1. 看报错消息里的期望键和当前已有键。
2. 查看 `data.py` 的 `_missing_message` 生成的文案，它会列出应该由谁产出。
3. 检查上游 `flow.yaml` 的 `delivers` 是否与 `return` / `io.put` 的键完全一致。

参考故障测试：

- [test_step_failure_modes.py:22-40](file://tests/test_step_failure_modes.py#L22-L40)

### deliver 写错目录

**症状**：`StepFailed("声明的交付物没有生成：xxx")`。

**原因**：

- 文件写到了 `io.data_dir()` 或当前工作目录，而不是 `io.outputs_dir()`。
- 用了相对路径却依赖错误的 cwd。
- 文件在 `outputs/`，但名字与 `deliver()` 的字符串不一致。
- `optional=True` 的文件根本没生成；框架不会在这里自动补报，除非代码自己 `io.deliver()`。

**修复原则**：

- 文件必须落在 `io.outputs_dir()`。
- 非 `optional` 产物要么由 `_register_deliverables` 自动登记，要么已由 `io.deliver()` 登记。
- `deliver()` 的名字要和 `flow.yaml` 中 `deliverables[*].file` 一致。

### checkpoint 后状态丢失

**症状**：人操作完成后恢复执行，但某个中间结果不见了。

**可能原因**：

1. 只调用了 `io.checkpoint()`，没有把关键值写进数据总线。checkpoint 落盘依赖的是 `TaskData._values`。
2. 恢复后代码又创建了新的局部变量覆盖上一次的结果。
3. 常驻资源未被 `io.parked()` 成对恢复，导致下次步骤拿到的环境或句柄已被销毁。
4. 长循环里没有 `io.check_stop()`，中止后看起来“卡住”。
5. `resume_park` 抛异常时只会播告警，不会自动让步骤失败；恢复失败时下一步的工具可能不可用。

**推荐做法**：

- 中间结果用 `io.put()` 写进数据总线。
- 常驻资源使用 `with io.parked():`；失败恢复失败时要播 `problem` 级提示，不要静吞。
- 在循环里定期调用 `io.check_stop()`。
- 若恢复可能走到不同分支，用数据键做幂等判断。

**章节来源**
- [data.py:90-170](file://framework/kernel/data.py#L90-L170)
- [engine.py:150-240](file://framework/kernel/engine.py#L150-L240)
- [engine.py:400-477](file://framework/kernel/engine.py#L400-L477)
- [test_step_failure_modes.py:22-107](file://tests/test_step_failure_modes.py#L22-L107)

## 结论

工作流引擎的核心契约可以总结为一张表格。

| 关注点 | 约定 | 违反后果 |
|---|---|---|
| 入口 | `def run(io, env)` | `_dispatch` 无法解析 code 步骤 |
| 输入 | `io.require(...)` 或 `io.get(...)` | `DataValueMissing`，再由 `optional` 决定是否跳过 |
| 输出 | `return dict` 或 `io.put(key, value)` | `_require_declared` 报 `StepFailed` |
| 文件产物 | 写到 `io.outputs_dir()`，并用 `io.deliver(name)` 登记 | 非 `optional` 时直接失败 |
| 容错 | `retry` / `default` / `optional` 写在 `flow.yaml` | 任务里写死分支会变成维护陷阱 |
| 人还在环 | `io.checkpoint(...)` + `io.check_stop()` | 用户无法取消、日志丢失 |
| 常驻资源 | `io.parked()` | 会话目录清理失败、下一步工具不可用 |
| 调试 | 用 `_require_declared` 的告警 + `data.snapshot()` | 避免把“缺少键”推到下一步才报 |

推荐的维护顺序是：先改 `flow.yaml` 的 `needs`、`delivers` 和 `deliverables`，再改对应 `step.py` 的 `io.require` / `io.put` / `io.deliver`。这样“谁产出什么”“下游缺什么”“右栏有哪些文件”都可以用同一份 YAML 交叉核对。