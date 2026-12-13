# 框架内核门面 StepIO 与 console.py

<cite>
**本文引用的文件**
- [framework/api.py](file://framework/api.py)
- [tests/test_layering.py](file://tests/test_layering.py)
- [tests/test_framework_settings.py](file://tests/test_framework_settings.py)
- [framework/kernel/engine.py](file://framework/kernel/engine.py)
- [framework/kernel/console.py](file://framework/kernel/console.py)
- [framework/kernel/env.py](file://framework/kernel/env.py)
- [framework/kernel/spec.py](file://framework/kernel/spec.py)
</cite>

## 目录

1. [引言](#引言)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [详细组件分析](#详细组件分析)
6. [依赖关系分析](#依赖关系分析)
7. [性能考量](#性能考量)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)

## 引言

本文件系统整理任务作者可用的**框架公开门面**。它的核心结论是：

- `framework/api.py` 是任务侧**唯一允许导入的框架模块**。
- 任务代码应写 `from framework.api import ...`，不应直接导入 `framework.kernel.*`、`framework.contract.*`、`framework.llm_node.*`。
- `framework/api.py` 只做符号重导（re-export），真正实现分散在引擎、控制台、环境、规范等模块中。
- 面向任务作者的最重要对象是 `StepIO`：它把路径、数据、声明、界面、交付物、交互、程序执行和挂起资源全部收敛到一份方法列表里，而任务代码只依赖这一份稳定契约。

## 项目结构

```mermaid
graph TB
    subgraph "任务层"
        TaskCode["step.py<br/>flow/步骤"]
        FlowYaml["flow.yaml<br/>needs / delivers / deliverables / optional / default"]
    end

    subgraph "公开门面"
        Api["framework/api.py"]
    end

    subgraph "内核实现"
        Engine["framework/kernel/engine.py<br/>StepIO、run_workflow"]
        Console["framework/kernel/console.py<br/>Console、ProcResult、run_program"]
        Env["framework/kernel/env.py<br/>EnvBase"]
        Spec["framework/kernel/spec.py<br/>StepDecl、Workflow、异常"]
    end

    subgraph "外部系统"
        Llm["外部模型服务"]
        Proc["外部可执行程序"]
        Disk["outputs 与工作目录"]
    end

    TaskCode --> Api
    Api --> Engine
    Api --> Console
    Api --> Env
    Api --> Spec
    Engine --> Spec
    Engine --> Console
    Engine --> Disk
    Console --> Llm
    Console --> Proc
```

**图源**
- [framework/api.py:1-69](file://framework/api.py#L1-L69)
- [framework/kernel/engine.py:1-200](file://framework/kernel/engine.py#L1-L200)
- [framework/kernel/console.py:1-80](file://framework/kernel/console.py#L1-L80)
- [framework/kernel/env.py:1-60](file://framework/kernel/env.py#L1-L60)
- [framework/kernel/spec.py:1-60](file://framework/kernel/spec.py#L1-L60)

### 分层入口与验证

`framework/api.py` 明确声明自己不是业务模块，而是公开的接口清单。它把契约类、模型类、失败语义、环境和 Python 槽位工具从内部模块导出，并在 `__all__` 集中列出。这样“哪些属于公开面”就是一份可读文档，而不需要靠阅读所有导入语句推断。

测试层有两道强制约束：

| 检查位置 | 检查内容 | 目的 |
|---|---|---|
| `tests/test_layering.py` | `tasks/` 下步骤脚本不能出现被禁止的内部导入 | 阻止任务直接绕开门面 |
| `framework/api.py` 注释 | 显式写出允许与禁止的写法 | 让接口边界变成可维护的说明 |

`tests/test_framework_settings.py` 则确认框架配置入口由 `framework.settings.py` 承担，宿主通过注入替代默认读法；该测试同时验证插槽缺失时返回空字典而非主模型配置。它不属于门面 API，但解释了 `cad_python()` / `resolve_python()` / `tool_python()` 这类 Python 槽位读取为什么不直接依赖应用层启动代码。

**本节来源**
- [framework/api.py:1-69](file://framework/api.py#L1-L69)
- [tests/test_layering.py:20-45](file://tests/test_layering.py#L20-L45)
- [tests/test_framework_settings.py:1-30](file://tests/test_framework_settings.py#L1-L30)

## 核心组件

### 重新导出的符号分组

`framework/api.py` 把公开能力分成五组。

| 分组 | 名称 | 用途 |
|---|---|---|
| 契约类 | `Record`、`Field`、`Number`、`Integer`、`Choice`、`KEEP`、`ContractViolation` | 描述输出字段、类型、可选语义和未提供值 |
| LLM 侧 | `NodeSpec`、`ToolSpec`、`openai_tool_schema`、`LLMUnavailable` | 步骤如何向模型声明结构与工具 |
| 步骤模型 | `StepIO`、`StepDecl`、`Workflow`、`ScoreCard` | 步骤运行时的门面以及只读声明形状 |
| 失败语义 | `KernelError`、`StepFailed`、`StepInputMissing` | 内核层可预期错误的统一基类与具体错误 |
| 环境与 Python | `EnvBase`、`cad_python`、`resolve_python`、`tool_python`、`load_sibling` | 运行时路径、命名槽位与跨目录模块加载 |

需要强调：**`EnvBase` 出现在门户中，但它本身是可冻结数据类；可变状态应通过 `task.env.py` 包装后挂载到 `env`。**

### 门面限制

以下行为不在 `framework/api.py` 内实现，而是由内部实现负责或受规则保护：

- `require()` 的归因来自数据层的键与生产者映射。
- `deliver()` 的文件白名单来自 `ctx.step_artifacts`。
- `_register_deliverables()` 只在真正执行成功之后登记。
- `check_stop()` 透传的是底层中止检查。
- `console(label, cmdline, cwd)` 返回 `Console`，事件协议仍由 `framework/kernel/console.py` 定义。
- `program(argv, **kw)` 通过运行时延迟导入调用 `framework/kernel/console.run_program`。

**本节来源**
- [framework/api.py:30-69](file://framework/api.py#L30-L69)
- [framework/kernel/engine.py:60-90](file://framework/kernel/engine.py#L60-L90)
- [framework/kernel/console.py:80-120](file://framework/kernel/console.py#L80-L120)

## 架构总览

```mermaid
sequenceDiagram
    participant Task as "step.py"
    participant Api as "framework/api.py"
    participant Engine as "framework/kernel/engine.py"
    participant Data as "TaskData"
    participant Ctx as "运行时上下文"
    participant Out as "outputs 目录"

    Task->>Api: from framework.api import StepIO
    Api-->>Task: 类型标注与符号表
    Note over Task,Api: 运行期由框架创建 StepIO，不再由任务构造
    Task->>Engine: io.require / io.put / io.decl
    Engine->>Data: 读取输入并写回数据
    Task->>Ctx: io.progress / io.artifact / io.deliver
    Task->>Out: 写入 outputs 中的产物文件
    Engine->>Out: _register_deliverables 校验声明
    Engine-->>Task: 成功、兜底、跳过或 StepFailed
```

**图源**
- [framework/api.py:30-69](file://framework/api.py#L30-L69)
- [framework/kernel/engine.py:200-477](file://framework/kernel/engine.py#L200-L477)
- [framework/kernel/console.py:200-389](file://framework/kernel/console.py#L200-L389)

### 一次流程的关键阶段

| 阶段 | 控制点 | 任务可见行为 |
|---|---|---|
| 输入校验 | `io.require(*step.needs)` | 缺项抛 `StepInputMissing`；optional 步骤继续往下走 |
| 分派执行 | `_dispatch` | code、llm、collab 三种执行器分别处理返回值 |
| 结果合并 | `data.update(result)` | 模型步骤可以按 `writes` 写指定键 |
| 产出承诺 | `_require_declared` | `delivers` 未兑现即抛 `StepFailed` |
| 交付物登记 | `_register_deliverables` | 非 optional 缺文件即失败；optional 缺文件不自动登记 |
| 收尾广播 | `produced` 记录 | 结束后可用于汇报每步写入了哪些键 |

**本节来源**
- [framework/kernel/engine.py:290-477](file://framework/kernel/engine.py#L290-L477)

## 详细组件分析

### StepIO：步骤代码的唯一运行门面

`StepIO` 通过属性访问私有上下文、工作流、数据、步骤和工作目录；对外只暴露方法。这样做的好处是：

- 数据写入必须经过 `put()`，因此框架知道是谁写的。
- 产物文件必须进入 `outputs/`。
- `decl()` 与 `flow()` 只给声明元数据，不暴露内部 `Step` 对象。
- 控制台和程序执行统一发出 `task_console*` 事件。
- 要新增行为只需加方法，测试仍可断言“任务代码不许碰 `io.ctx`”。

```mermaid
classDiagram
    class StepIO {
        - _ctx
        - _data
        - _step
        - _workflow
        - _task_dir
        + task_dir()
        + session_dir()
        + outputs_dir()
        + data_dir()
        + require(keys)
        + get(key, default)
        + put(key_or_kw)
        + raw()
        + decl()
        + flow()
        + progress(text, kind)
        + artifact(filename, label)
        + deliver(filename)
        + collect_products(src_dir) list
        + parked() ContextManager
        + program(argv, kw)
        + console(label, cmdline, cwd)
        + ask(prompt, default, kw)
        + ask_form(prompt, fields, kw)
        + ask_number(prompt, default, is_int, kw)
        + checkpoint(prompt, kw)
        + check_stop()
        + pending_import
        + pending_import_name
    }

    class EnvBase {
        + task_id
        + pkg_dir
        + flow_dir
        + session_dir
        + sessions_root
        + outputs_dir
        + uploads_dir
        + workdir
        + workdir_name
        + variant
        + tool_dir
        + notify
        + zwcad_bindings
    }

    class Console {
        + write(line)
        + close(exit_code, timed_out, stopped)
        + ctx
        + label
        + cmdline
        + cwd
    }

    StepIO --> EnvBase : "运行期环境只读"
    StepIO --> Console : "创建命令行面板"
```

**图源**
- [framework/kernel/engine.py:60-230](file://framework/kernel/engine.py#L60-L230)
- [framework/kernel/env.py:40-100](file://framework/kernel/env.py#L40-L100)
- [framework/kernel/console.py:100-190](file://framework/kernel/console.py#L100-L190)

#### 路径类方法

| 方法 | 返回值语义 | 典型用途 |
|---|---|---|
| `task_dir()` | 本任务包目录，如 `tasks/<id>/` | 解析任务包内技能 |
| `session_dir()` | 本次会话根目录 | 上层会话级归档 |
| `outputs_dir()` | 产物目录；没有时为当前目录 | 必须写到这里的文件才可能被登记 |
| `data_dir()` | 变体专属工作目录；回退到会话目录 | 步骤临时文件 |

其中 `outputs_dir()` 和 `session_dir()` 是从上下文读取的属性，不存在时会退回安全默认值。这一点很重要：如果 `collect_products()` 拿到的目录为空，它会回到当前目录生成产物，而不是静默崩溃。

**本节来源**
- [framework/kernel/engine.py:70-90](file://framework/kernel/engine.py#L70-L90)

#### 数据类方法

`require`、`get`、`put` 都委托给数据对象。

- `require(*keys)`：一次性取回这一步声明需要的输入；任何缺项都会抛出。
- `get(key, default=None)`：缺项返回默认值，不调用失败路径。
- `put()` 支持两种互斥写法：
  - 位置参数形式：键作为第一个参数，第二个为值。
  - 关键字参数形式：以字段名为键批量写。
  - 混用会立即抛出 `KernelError`。
- `raw()`：返回运行数据的浅拷贝快照，只读。

`put()` 的位置参数/关键字参数冲突检查发生在 `StepIO` 上，因此错误消息能够直接指出任务代码的实际调用方式。

**本节来源**
- [framework/kernel/engine.py:90-120](file://framework/kernel/engine.py#L90-L120)

#### 声明类方法

| 方法 | 返回形状 | 说明 |
|---|---|---|
| `decl()` | `StepDecl` | 本步的名称、执行器、产物、轮次预算 |
| `flow()` | `StepDecl` 元组 | 整条流程的只读声明，顺序即执行顺序 |

`StepDecl.files()` 可过滤出文件名，且支持按 `optional=True` / `False` 筛选。注意它不会返回 `file` 为空或空白字符串的条目，所以 `collect_products()` 也要做一次同名裁剪。

**本节来源**
- [framework/kernel/spec.py:80-120](file://framework/kernel/spec.py#L80-L120)
- [framework/kernel/engine.py:120-130](file://framework/kernel/engine.py#L120-L130)

#### 界面类方法

- `progress(text, kind="")`：向运行时播报进度。异常会被捕获，因此**进度播报失败不能拖垮任务**。
- `artifact(filename, label="")`：底层自由登记产物。返回文件名，适合老任务或外部生成产物直接落盘的场景。
- `deliver(filename)`：只能登记 `flow.yaml` 已声明的文件名。名字未在 YAML 中声明、或未落进 `outputs/`，会立即抛出。
- `collect_products(src_dir) -> list`：从外部目录按声明拷入 `outputs/`，成功登记后返回文件名列表。

三者区别非常重要：

| 入口 | 是否查 YAML | 是否要求文件已在 outputs/ | 缺项处理 |
|---|---|---|---|
| `io.deliver()` | 是 | 是 | 直接抛错 |
| `io.artifact()` | 否 | 是，但仍按约定尝试登记 | 登记失败播 ⚠️ |
| `io.collect_products()` | 是 | 否，它会先拷进来 | 非 optional 缺项播 ⚠️，后续收尾再判死 |

`collect_products()` 的实现要点：

1. 把传入源目录和 `outputs_dir()` 都转成路径对象。
2. 保证 `outputs/` 存在。
3. 遍历 `self.decl().deliverables`。
4. 清理每个产物的 `file` 字段。
5. 若文件存在就拷贝、登记并把名字加入结果列表。
6. 若文件不存在且**不是** `optional`，只发一条 `problem` 级提示，不抛异常。
7. 返回实际收集到的文件名。

因为非 optional 缺项只是提示，任务应在收到返回值后自行决定是否需要进一步失败；真正的硬校验在流程收尾阶段的 `_register_deliverables()` 完成。

```mermaid
flowchart TD
    Start(["collect_products 开始"]) --> Dir["取出 src_dir 与 outputs_dir"]
    Dir --> Ensure["确保 outputs 目录存在"]
    Ensure --> Loop{"还有 deliverables 未处理?"}
    Loop -->|是| Clean["裁剪 file 字段并跳过空名"]
    Clean --> Exists{"目标文件是否存在?"}
    Exists -->|是| Copy["拷贝到 outputs"]
    Copy --> Deliver["按声明 label 登记"]
    Deliver --> Append["加入已收集列表"]
    Append --> Loop
    Exists -->|否| Optional{"是否 optional?"}
    Optional -->|是| Loop
    Optional -->|否| Warn["播报 ⚠️ 右栏不会有此项"]
    Warn --> Loop
    Loop -->|否| Return(["返回收集文件列表"])
```

**图源**
- [framework/kernel/engine.py:155-190](file://framework/kernel/engine.py#L155-L190)

**本节来源**
- [framework/kernel/engine.py:130-190](file://framework/kernel/engine.py#L130-L190)

#### 交互类方法

| 方法 | 作用 |
|---|---|
| `ask(prompt, default=None, **kw)` | 获取单行输入 |
| `ask_form(prompt, fields, **kw)` | 弹出表单 |
| `ask_number(prompt, default=0.0, is_int=False, **kw)` | 输入数值 |
| `checkpoint(prompt, **kw)` | 挂起等人，模式由上下文解释 |
| `check_stop()` | 长循环每圈检查，触发时抛出中止信号 |

此外还暴露两个仅由表单交互机制使用的状态：

- `pending_import`：上游在挂起期间提交的新导入模块解析结果。
- `pending_import_name`：对应的导入模块名。

这两个属性的 getter/setter 都带异常保护：如果运行上下文不支持缓存，属性会退化回无状态行为。

**本节来源**
- [framework/kernel/engine.py:200-240](file://framework/kernel/engine.py#L200-L240)

#### `parked()` 上下文管理器与 `_Stay`

`io.parked()` 解决的是“人走开后长时间占用步骤资源”的问题。退出时必须恢复，否则下一步的工具可能拿到已被释放的对象或无法删除的目录句柄。

其语义可以概括为三个要点：

1. 只有 `flow.yaml` 中声明了 `park:` 的步骤才有实际动作；没有声明的 `parked()` 是空操作。
2. `with io.parked() as stay:` 结束后默认会调用恢复函数。
3. 任务可以在块末尾调用 `stay(keep)` 表达这次**不必**恢复。`_Stay.__call__(keep_running=True)` 设置 `keep`，而 `_Stay.close(io)` 只有在 `keep` 为真且 `resume` 可调时才恢复。
4. 恢复失败不会吞掉异常，而是改为一条醒目的 `problem` 级提示，避免“表面上看起来正常、下一步却调不动资源”的情况。

```mermaid
stateDiagram-v2
    [*] --> 已获取
    已获取 --> 已进入 with : "yield 出 _Stay"
    已进入 with --> 已完成 : "未调用 keep"
    已进入 with --> 保留 : "调用 stay(True)"
    已完成 --> [*]
    保留 --> [*]
    已获取 --> 已释放 : "未声明 park"
    已释放 --> [*]
```

**图源**
- [framework/kernel/engine.py:190-200](file://framework/kernel/engine.py#L190-L200)
- [framework/kernel/engine.py:340-370](file://framework/kernel/engine.py#L340-L370)

**本节来源**
- [framework/kernel/engine.py:190-200](file://framework/kernel/engine.py#L190-L200)
- [framework/kernel/engine.py:340-370](file://framework/kernel/engine.py#L340-L370)

#### 程序类：`program()` 与 `console()`

##### `program(argv, **kw)`

这是面向“短命令”的便捷入口。它在方法体内延迟导入 `framework.kernel.console`，然后交给 `run_program()` 执行：

- `argv` 可以是列表或单个字符串；shell 模式下会按 shell 语法拆分。
- `cwd` 默认使用会话目录。
- 子进程强制 UTF-8、取消缓冲，使前端能在运行过程中看到输出。
- 输出通过 `task_console_begin`、`task_console`、`task_console_end` 事件推送。
- 支持 `max_lines`、`timeout`、`echo`、`shell`、`env` 等选项。
- 用户中止或超时后会终止进程树。
- 返回 `ProcResult`，不自动抛异常；调用方应根据 `ok`、`exit_code`、`timed_out`、`stopped` 判断。
- `run_program` 本身在缺少可执行命令时抛出 `ValueError`。

##### `console(label="", cmdline=(), cwd="〈本会话目录〉")`

`console()` 返回一个 `Console` 对象，任务手动逐行喂出输出：

- `write(line)`：立刻产生一行 `task_console` 事件；前导空行不会触发 begin。
- `close(exit_code=0, timed_out=False, stopped=False)`：幂等收尾；即使没有写过任何一行也会补一个 begin 和 end，以便界面上能看到这次执行。
- 内部有线程锁保护序列号与总数。
- 事件发送失败不会连累任务。
- `cwd` 在前端显示为“本会话目录”或相对路径，不泄露服务器绝对路径。

```mermaid
flowchart LR
    Write["con.write(line)"] --> Ensure["必要时补 emit begin"]
    Ensure --> Emit["发送 task_console"]
    Emit --> Close["con.close(exit_code)"]
    Close --> End["发送 task_console_end"]
    Write -.->|"控制台回调"| RunProgram["io.program(argv)"]
    RunProgram --> Reader["后台 reader 线程"]
    Reader --> Batch["100ms 左右批量推进"]
    Batch --> Event["task_console 事件"]
```

**图源**
- [framework/kernel/console.py:100-190](file://framework/kernel/console.py#L100-L190)
- [framework/kernel/console.py:240-389](file://framework/kernel/console.py#L240-L389)

**本节来源**
- [framework/kernel/engine.py:200-225](file://framework/kernel/engine.py#L200-L225)
- [framework/kernel/console.py:100-190](file://framework/kernel/console.py#L100-L190)
- [framework/kernel/console.py:240-389](file://framework/kernel/console.py#L240-L389)

### 失败语义：`KernelError`、`StepFailed`、`StepInputMissing`

三者都在 `framework/kernel/spec.py` 中定义，形成清晰的继承层次：

```mermaid
classDiagram
    class KernelError {
        <<异常基类>>
        +可预期错误
        +人类可读消息
    }
    class StepInputMissing {
        +需要点名缺少哪个键
        +需要点名应由哪一步产出
    }
    class StepFailed {
        +携带原始异常类型
        +用于失败策略向上冒泡
    }
    class SkillNotFound {
        <<异常>>
    }
    class VariantError {
        <<异常>>
    }

    KernelError <|-- StepInputMissing
    KernelError <|-- StepFailed
    KernelError <|-- SkillNotFound
    KernelError <|-- VariantError
```

**图源**
- [framework/kernel/spec.py:60-100](file://framework/kernel/spec.py#L60-L100)

各错误的具体触发条件如下：

| 异常 | 触发位置 | 语义 |
|---|---|---|
| `StepInputMissing` | 输入校验阶段 | 某一步声明的输入还没准备好；optional 时改播提示并 continue |
| `StepFailed` | 分派结果判定、`delivers` 核验、交付物登记 | 执行失败且没有 default 兜底，或非 optional 交付物未生成 |
| `KernelError` | `StepIO.put()` 参数冲突、未知执行器等 | 内核层通用异常基类 |

其中 `default` 兜底与 `optional` 跳过有明确优先级：

1. 执行失败。
2. 如果设置了 `default`，先把警告消息发到 `problem`，再用 `step.default` 更新数据。
3. 否则如果声明了 `optional`，只播提示，继续跑下一条。
4. 否则抛出 `StepFailed`。

这个顺序对排查非常关键：如果既有 `default` 又有 `optional`，最终生效的是 `default`，而不是跳过。

**本节来源**
- [framework/kernel/spec.py:60-100](file://framework/kernel/spec.py#L60-L100)
- [framework/kernel/engine.py:380-460](file://framework/kernel/engine.py#L380-L460)

### 环境：`EnvBase`、Python 槽位、`load_sibling`

`EnvBase` 是一个冻结 dataclass，表示一次运行的只读环境底座，包含：

| 字段 | 含义 |
|---|---|
| `task_id` | 任务标识 |
| `pkg_dir` | 任务包目录 |
| `flow_dir` | flow 目录 |
| `session_dir` | 当前会话目录 |
| `sessions_root` | 历史会话扫描根 |
| `outputs_dir` | 产物目录 |
| `uploads_dir` | 上传目录 |
| `workdir` | 预建的工作目录 |
| `workdir_name` | `task.yaml` 中的工作目录名 |
| `variant` | 变体键 |
| `tool_dir` | 变体自带工具链目录 |
| `notify` | 给人播报通知 |
| `zwcad_bindings` | 当前 CAD 绑定读取能力 |

`build_base(ctx, ...)` 是唯一拼路径的地方。`ensure_workdir(base)` 在第一步执行前创建会话工作目录。

Python 槽位从 `framework/pyenv` 重导：

| 符号 | 说明 |
|---|---|
| `cad_python()` | 默认槽位的 Python 槽位解析 |
| `resolve_python()` | 按槽位名取 Python 执行路径 |
| `tool_python()` | 指定槽位的解释器解析 |

`load_sibling()` 从 `framework/kernel/refs` 重导，用于装载同一步骤目录或 `_shared` 下的实现模块。这是因为 `1_input`、`2_rates` 这样的步骤目录名不是合法 Python 包名，必须按路径动态加载。

**本节来源**
- [framework/kernel/env.py:1-100](file://framework/kernel/env.py#L1-L100)
- [framework/api.py:30-69](file://framework/api.py#L30-L69)

### 常用写法速查

以下内容给出**写法结构**，不含实现细节；具体参数签名请查看对应来源行。

1. 声明并检查输入

```python
io.require("verdict")
```

`require` 的返回值通常是供后续读取的数据映射；失败时由框架给出“缺键 + 应该由谁产出”的信息。

2. 写入结果

```python
io.put(verdict="ok")
```

也可使用 `io.put("key", value)` 的位置参数形式，但不能两种方式混用。

3. 登记 YAML 声明过的交付物

```python
io.deliver("out.csv")
```

文件名必须在 `flow.yaml` 的 `deliverables` 中声明。

4. 播报进度

```python
io.progress("正在准备产出", kind="step")
```

播报异常不会影响后续逻辑。

5. 在等待人工介入时释放资源

```python
with io.parked() as stay:
    # 长时间等人，例如交互式问答或暂停队列
    pass
```

如果不需要恢复，可在退出前调用 `stay(True)`。

6. 运行外部程序并实时推屏

```python
result = io.program([python, "toolchain.py"], cwd=io.data_dir())
```

7. 手工维护命令行面板

```python
con = io.console(label="生成链路", cmdline=(...), cwd=io.session_dir())
con.write("开始")
con.close(exit_code=result.exit_code)
```

### 交付物语义总结

| 场景 | 行为 |
|---|---|
| `io.deliver(name)` | 只认 YAML 已声明项；未声明或文件不在 `outputs/` 立即报错 |
| `io.artifact(name)` | 底层自由登记，不强制走 YAML |
| `io.collect_products(src)` | 按 YAML 逐个拷入 `outputs/` 并登记 |
| 非 optional 缺项 | `collect_products` 播 ⚠️，收尾阶段报 `StepFailed` |
| optional 缺项 | 不自动登记，也不在本次收尾直接判死 |
| 已登记过的文件名 | 重复登记会跳过，不会产生两行相同产物 |
| `default` 兜底的步骤 | 不进入 `_register_deliverables` 的产物登记分支 |

**本节来源**
- [framework/kernel/engine.py:130-190](file://framework/kernel/engine.py#L130-L190)
- [framework/kernel/engine.py:440-477](file://framework/kernel/engine.py#L440-L477)

## 依赖关系分析

门面层保持单向依赖：任务 → 门面 → 内核。

```mermaid
graph LR
    Task["step.py"] --> Api["framework/api.py"]
    Api --> Contract["contract"]
    Api --> Engine["kernel.engine.StepIO"]
    Api --> Env["kernel.env.EnvBase"]
    Api --> Spec["kernel.spec"]
    Api --> Refs["kernel.refs.load_sibling"]
    Api --> Llm["llm_node"]
    Api --> Pyenv["pyenv"]

    Engine --> Data["kernel.data.TaskData"]
    Engine --> Console["kernel.console.Console"]
    Console --> Sub["subprocess"]
```

**图源**
- [framework/api.py:30-69](file://framework/api.py#L30-L69)
- [framework/kernel/engine.py:1-40](file://framework/kernel/engine.py#L1-L40)
- [framework/kernel/console.py:1-30](file://framework/kernel/console.py#L1-L30)

### 双向依赖约束

`tests/test_layering.py` 至少覆盖三条硬规则：

1. 框架文件夹不得静态 import 任何 `tasks.*`。
2. 任务与框架都不许 import 宿主应用层，例如后端服务器、代理主进程、工具注册中心等。
3. 工具链脚本不能 import `tasks` 及其子模块，因为它们是在工作目录下按裸模块名执行的。

这些约束共同保护了 `framework/api.py` 的单一入口价值：如果内部模块被普遍直接导入，门面就会退化成可有可无的别名层。

**本节来源**
- [tests/test_layering.py:150-244](file://tests/test_layering.py#L150-L244)

## 性能考量

`console.py` 的设计目标是避免“阻塞等待 + 最后大量刷屏”的组合：

| 设计点 | 影响 |
|---|---|
| `bufsize=1` | 降低子进程输出缓冲导致的延迟 |
| `PYTHONUNBUFFERED=1` | 强制 Python 子进程也逐行输出 |
| reader 后台线程 | 不让 stdout 读取阻塞主循环 |
| `BATCH_LINES` 与 `BATCH_SECONDS` | 避免极高频小事件压满前端事件缓冲 |
| `RESULT_LINES` | 控制结果快照的尾部行数 |
| 丢失计数 | 极端刷屏时丢弃额外行，而不是无限增长内存 |
| 事件发送一律 try/except | 事件通道损坏不中断任务 |

`run_program` 还做了三件事来保护前端：

1. 启动失败也会补发 begin 和 end。
2. 超过 `max_lines * 4` 的行会被计入 `lost`，只保留尾部 `max_lines`。
3. 超时、中止和进程树销毁尽量快速执行，不把 `wait` 卡死在主线程。

`engine.py` 的 `_short()` 把完整异常信息截断到 400 字符，避免把超长堆栈灌进问题提示。

**本节来源**
- [framework/kernel/console.py:20-40](file://framework/kernel/console.py#L20-L40)
- [framework/kernel/console.py:240-389](file://framework/kernel/console.py#L240-L389)
- [framework/kernel/engine.py:370-380](file://framework/kernel/engine.py#L370-L380)

## 故障排查指南

### `KernelError`：`io.put()` 参数写法冲突

**症状**

`io.put("key", value)` 与 `io.put(key=value)` 同时出现时报错。

**原因**

`put()` 的文档写明一次只接受一种写法。当 `kw` 非空且位置参数也有值时，不会静默选择某一个键，而是抛出内核错误。

**排查方向**

- 不要混合使用位置参数与关键字参数。
- 如果需要写多个键，改用纯关键字形式 `io.put(a=1, b=2)`。
- 不要为了兼容旧代码在同一个调用里塞两种风格。

**本节来源**
- [framework/kernel/engine.py:100-115](file://framework/kernel/engine.py#L100-L115)

### `StepInputMissing`：上游未产出或缺少必要输入

**症状**

某一步尚未开始就停止，提示输入缺失，并指向期望由哪一步产出。

**原因**

`run_workflow` 在执行分派前先调用 `io.require(*step.needs)`。若数据中没有所需键，底层数据缺失异常会被转换为 `StepInputMissing`。

**排查方向**

| 情况 | 正确处理方式 |
|---|---|
| 上游确实应该产出 | 检查 upstream 数据键是否与 `needs` 严格一致 |
| 上游是可选步骤 | 在对应步骤的 `flow.yaml` 中把必要性下沉到 `optional` |
| 上游已经失败 | 先看上游的错误，而不是只看当前步的 `StepInputMissing` |
| 需要降级 | 用 `default` 或 `optional` 表达，不要静默写一个假值 |

**本节来源**
- [framework/kernel/engine.py:400-430](file://framework/kernel/engine.py#L400-L430)

### `StepFailed`：兜底与 optional 的区别

| 维度 | `default` | `optional` |
|---|---|---|
| 执行失败时的行为 | 先播报警告，再把 `step.default` 作为 dict 写入数据 | 只播报跳过提示，不进失败分支 |
| `delivers` 未兑现 | 播报后改用兜底值 | 先认下 |
| 产物登记 | 用了兜底的步骤不再登记产物 | 非 optional 产物仍会在正常路径登记 |
| 推荐用途 | 失败时有可接受的替代结果 | 可跳过且不阻断后续 |
| 两者同时存在 | `default` 优先 | — |

还需要特别注意 `delivers` 的检查发生在结果成功合并之后：如果 step 抛出失败并最终走了 `default`，`_register_deliverables` 不会被执行。相反，如果步骤正常返回但不写全声明字段，会立刻抛出 `StepFailed`。

**本节来源**
- [framework/kernel/engine.py:410-477](file://framework/kernel/engine.py#L410-L477)

### `collect_products()` 与 `deliver()` 的差异

**症状**

日志出现“没生成 X（右栏不会有这一项）”，但流程没有立刻崩溃；或者 YAML 中写了产物却收不到对应条目。

**原因**

`io.deliver()` 只认可已在 `flow.yaml` 的 `deliverables` 中登记的名称。`io.collect_products()` 虽然会从 YAML 逐项处理，但对非 optional 缺项**只报警不抛**；真正强制的核对在收尾阶段。

**排查方向**

1. 确认 `deliverables.file` 没有多余空格或换行。
2. 确认外部程序确实写入了 `src_dir` 下的同名文件。
3. 确认 `src_dir` 不是符号链接或权限不可读目录。
4. 检查返回值是否为空：为空说明没有文件被收集。
5. 如果希望缺项立即失败，应直接基于返回值 raise。
6. 如果只是图像或图表之一可选，请把该项标记为 `optional`。

**本节来源**
- [framework/kernel/engine.py:155-190](file://framework/kernel/engine.py#L155-L190)
- [framework/kernel/engine.py:440-477](file://framework/kernel/engine.py#L440-L477)

### 控制台输出不显示或卡顿

| 现象 | 可能原因 | 建议 |
|---|---|---|
| 长时间静默然后刷一大段 | 使用了标准阻塞输出或缓冲过大 | 使用 `io.program()` 或 `io.console()` |
| 前端看不到中间过程 | 使用了 `capture_output=True` 或 `subprocess.run(...).stdout` | 改为 `run_program` 的事件驱动 |
| 输出乱码 | 子进程编码或终端设置不一致 | `run_program` 已设置 UTF-8 相关环境变量 |
| 超时长进程无法停止 | 进程树没有被杀死 | `run_program` 会检测中止请求并尝试终止 |
| 面板显示“启动失败” | `argv` 为空或被误拆 | 检查 `run_program` 对空输入的检查 |

`Console` 的 `close()` 是幂等的，即使失败路径多次调用也不会重复关闭；`write()` 的前导空行不会触发 begin，只有第一行有效文本才会打开面板。

**本节来源**
- [framework/kernel/console.py:100-190](file://framework/kernel/console.py#L100-L190)
- [framework/kernel/console.py:240-389](file://framework/kernel/console.py#L240-L389)

### `io.progress()` 或 `io.emit()` 失败

这两处都有异常保护。进度消息失败、产物登记失败、事件广播失败、进程树销毁失败都不会直接让任务崩溃，但会留下更响亮的 `problem` 级提示。排障时应优先看这些提示，再回查下游实际效果。

**本节来源**
- [framework/kernel/engine.py:130-190](file://framework/kernel/engine.py#L130-L190)
- [framework/kernel/console.py:150-190](file://framework/kernel/console.py#L150-L190)

## 结论

`framework/api.py` 的价值不仅在于减少导入语句数量，而在于它把六类能力收敛成任务作者可以理解、测试可以断言、未来也能替换的一组方法：

1. 契约类用于告诉框架和前端：“这步打算交出什么”。
2. `StepIO` 是唯一的数据、路径、交付物和命令通道。
3. `Delivers` 是承诺，不是装饰性注释；未兑现会由框架当场说清楚。
4. `collect_products()` 把 YAML 声明当成唯一真源，减少 Python 复制声明带来的漂移。
5. `parked()` 保证人在环外时资源能退回已知状态。
6. `program()` 和 `console()` 让外部程序的输出实时进入统一事件协议。

对于任务作者，最实用的记忆方式是：

- 只从 `framework.api` 拿东西。
- 输入用 `require`，写数据用 `put`，声明产物用 `deliver` 或 `collect_products`。
- 长时间运行用 `program()`，逐行输出用 `console()`。
- 让人填数用 `ask*` 系列，长循环每圈问一次 `check_stop()`。
- 失败时优先考虑 `default` 或 `optional`，不要把框架错误当作黑盒。