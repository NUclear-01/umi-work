# 控制台面板与计时追踪（kernel/console.py + timing.py）

<cite>
**本文档引用的文件**
- [console.py](file://framework/kernel/console.py)
- [engine.py](file://framework/kernel/engine.py)
- [agent.py](file://framework/kernel/agent.py)
- [timing.py](file://framework/timing.py)
- [llm_node.py](file://framework/llm_node.py)
- [test_kernel_timing.py](file://tests/test_kernel_timing.py)
- [test_timing_log.py](file://tests/test_timing_log.py)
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

本仓库提供两套横切能力：一是命令行面板的数据源（`io.console()` / `io.program()`），二是步骤、工具调用、模型调用的全链路计时。两者都通过服务端事件（SSE 风格）推送到前端，并各自具备"失败也不影响主流程"的容错语义。设计目标可以归纳为三句话：

- **日志要实时**：stdout/stderr 合并后逐行读取、按批次推进到前端，避免"卡半天然后一口气刷出来"；
- **计时要集中**：任务代码里禁止手写 `time.perf_counter()`，所有时长由框架在固定位置自动埋点；
- **落盘要安全**：计时结果除事件流外还写入 `<会话目录>/timings.jsonl`，会话结束后仍可回查。

理解这三条原则，就能理解本章涉及的全部实现取舍。

## 项目结构

控制台与计时功能分属两个模块：

| 模块 | 职责 | 关键类型 |
| --- | --- | --- |
| `framework/kernel/console.py` | 把子进程输出流变成 `task_console*` 事件 | `Console`、`ProcResult`、`run_program` |
| `framework/timing.py` | 采集 step/tool/llm/note 四类耗时，聚合与落盘 | `Timing`、`Recorder`、`span`、`summary` |
| `framework/kernel/engine.py` | 暴露给步骤代码的 `io.console()` / `io.program()` 门面 | `StepIO.console`、`StepIO.program` |
| `framework/kernel/agent.py` | Agent 执行器，在模型调用处埋 `llm` 计时点 | `_time_span(ctx, "llm", ...)` |
| `framework/llm_node.py` | 工具调用循环，在每次工具调用处埋 `tool` 计时点 | `_time_span(ctx, "tool", ...)` |

```mermaid
graph TB
    subgraph "步骤侧门面"
        StepIO["StepIO (engine.py)"]
    end
    subgraph "控制台子系统"
        Console["Console (console.py)"]
        run_program["run_program (console.py)"]
    end
    subgraph "计时子系统"
        Recorder["Recorder (timing.py)"]
        span_ctx["span(ctx, ...) (timing.py)"]
    end
    subgraph "埋点位置"
        Engine["engine.py: _time_span(step)"]
        Agent["agent.py: _time_span(llm)"]
        Node["llm_node.py: _time_span(tool)"]
    end
    subgraph "输出渠道"
        Emit["ctx.emit() SSE 事件"]
        JSONL["timings.jsonl 落盘"]
    end

    StepIO --> Console
    StepIO --> run_program
    Console --> Emit
    run_program --> Emit
    Engine --> span_ctx
    Agent --> span_ctx
    Node --> span_ctx
    span_ctx --> Recorder
    Recorder --> Emit
    Recorder --> JSONL
```

**图表来源**
- [engine.py:194-205](file://framework/kernel/engine.py#L194-L205)
- [console.py:60-120](file://framework/kernel/console.py#L60-L120)
- [timing.py:66-195](file://framework/timing.py#L66-L195)

**小节引用**
- [engine.py:188-205](file://framework/kernel/engine.py#L188-L205)

## 核心组件

### 控制台子系统的三个入口

步骤代码通过 `io.console(label, cmdline, cwd)` 拿到一个可反复 `write()` 的行管道，或通过 `io.program(argv, echo, timeout, max_lines)` 直接拉起一个子进程并把输出实时推送。两者最终都落到同一组事件协议上：`task_console_begin` / `task_console` / `task_console_end`。

`Console` 类维护行号序列 `seq`、累计总数 `total`、开关标记 `_opened` / `_closed` 以及一个只保护计数的线程锁。每 `write()` 一行就立刻推一条事件；空行也照发（因为某些工具用 `\n` 分段），但"尚未开张"时的前导空行会被丢弃，避免面板里出现无意义的空块。`close()` 是幂等的，失败路径可能被调两次。

`run_program()` 负责真正的子进程生命周期：以 `subprocess.PIPE` + `text=True` + `encoding="utf-8"` 启动，强制 `PYTHONUNBUFFERED=1`（见下节"缓冲机制"），用一个后台 `daemon` 读线程逐行取数据，主循环每 0.15 秒检查一次中止与超时。终止策略顺序为 `terminate()` → `taskkill /T /F`（Windows）→ `kill()`，并且**不看 taskkill 返回码就 return**——否则会误以为已杀死。

`ProcResult` 携带 `exit_code`、`lines`（尾部切片）、`elapsed`、`timed_out`、`stopped`、`total`，并提供 `ok` 判断与 `raise_for_status()`。后者对三种失败分别抛出带尾部的错误信息：被中止、超时、非零退出码。

**小节引用**
- [console.py:60-160](file://framework/kernel/console.py#L60-L160)
- [console.py:201-290](file://framework/kernel/console.py#L201-L290)
- [console.py:300-389](file://framework/kernel/console.py#L300-L389)

### 计时子系统

`Recording` 是采集器的核心：`add(timing)` 同时做三件事——加入内存列表、往 sink 发 `{type: "task_timing", ...}`、追加一行 JSONL。JSONL 行包含 `ts`（UTC 时间戳，精确到毫秒）、`kind`、`name`、`seconds`，以及可选的 `meta`。写入采用 `"w"`（首次覆盖）→ `"a"`（之后追加）模式，并用 `_fresh` 标志控制。

`Recorder.span(kind, name, **meta)` 是一个上下文管理器，用 `time.perf_counter()` 掐表；块内可通过返回值 `sp.meta` 补充信息，异常也会记账并在 `meta` 中标记 `ok=False`。`summary()` 按 `(kind, name)` 聚合出次数、总时长、均值、最大值及最近一次 meta，最后按总时长降序排序。`wall()` 把所有 `step` 类型耗时相加。

`recorder(ctx)` 从 ctx 上以键 `_kernel_timing` 存取采集器实例（一次 run 一个，会话间不串）。落盘路径优先读 `ctx.session_dir`，而非 `workdir_path`——原因是后者在 run 过程中才赋值，按它写会导致同一次运行的日志被拆成两份。找不到会话目录时**静默不落盘**。

**小节引用**
- [timing.py:66-195](file://framework/timing.py#L66-L195)
- [timing.py:201-222](file://framework/timing.py#L201-L222)

## 架构总览

下图展示从步骤代码到前端面板、再到计时落盘的完整调用链。

```mermaid
sequenceDiagram
    participant Task as "步骤代码 step.py"
    participant IO as "StepIO (engine.py)"
    participant Con as "Console / run_program"
    participant Proc as "子进程"
    participant Reader as "reader 线程"
    participant Ctx as "ctx.emit()"
    participant Sink as "Recorder / timings.jsonl"

    Task->>IO: io.console(label, cmdline)
    IO->>Con: Console(ctx, label, cmdline, cwd)
    Task->>Con: write("某行输出")
    Con->>Con: ensure_open() 发 task_console_begin
    Con->>Ctx: emit({type: task_console, seq, lines, total})
    Task->>Con: close(exit_code=0)
    Con->>Ctx: emit(task_console_end, elapsed, total)

    Task->>IO: io.program(argv, echo, timeout)
    IO->>Con: run_program(ctx, argv, **kw)
    Con->>Proc: subprocess.Popen(PythonUNbuffered=1)
    Con->>Ctx: emit(task_console_begin)
    Note over Proc,Reader: reader 线程逐行 readline()
    Reader->>Reader: 批量 BATCH_LINES 或间隔 BATCH_SECONDS
    Reader->>Con: _flush()
    Con->>Ctx: emit(task_console, lines[])
    alt 达到上限或到达超时
        Reader->>Con: 停止读取
        Con->>Proc: terminate → taskkill → kill
    end
    Con->>Ctx: emit(task_console_end)

    Note over Task,Task: 计时埋点由框架注入
    Task->>Ctx: _time_span(ctx, "step"/"llm"/"tool")
    Ctx->>Sink: add(Timing) → sink(event) → append(jsonl)
```

**图表来源**
- [engine.py:194-205](file://framework/kernel/engine.py#L194-L205)
- [console.py:160-290](file://framework/kernel/console.py#L160-L290)
- [timing.py:66-195](file://framework/timing.py#L66-L195)

**小节引用**
- [console.py:1-40](file://framework/kernel/console.py#L1-L40)
- [timing.py:1-60](file://framework/timing.py#L1-L60)

## 详细组件分析

### Console 类：行转事件的状态机

`Console` 对外只有 `write`、`flush`、`close` 三个方法。内部状态转移如下：

```mermaid
stateDiagram-v2
    [*] --> 未打开 : __init__
    未打开 --> 已打开 : write() 触发 ensure_open()
    已打开 --> 已关闭 : close() 幂等
    已打开 --> 已关闭 : close() 再次调用
    未打开 --> 未打开 : 前导空行直接丢弃
    已打开 --> 已打开 : write() 追加 seq/total 并发 task_console
    已关闭 --> 已关闭 : 后续 write() 直接返回
```

`_emit()` 会尝试从 `ctx.emit` 取函数并调用，任何异常都被吞掉——"面板坏了不许连累任务"。`_step_info(ctx)` 从 `ctx.flow.steps[idx]` 反查步骤标签；解析失败时返回 `(-1, "")`，保证面板始终能看到一个占位序号。

**小节引用**
- [console.py:60-160](file://framework/kernel/console.py#L60-L160)

### run_program()：流式读取与批量推送

该函数的推送策略值得单独说明：虽然注释提到"100ms 批量推进事件缓冲"，但实际上**不会攒批等待**——只要缓冲区行数达到 `BATCH_LINES=40` 或距上次推送超过 `BATCH_SECONDS=0.12` 秒就立即刷新；如果两者都不满足则继续累积。这样既防止了极端刷屏，又保证了低量输出也能及时抵达前端。

缓冲区长度上限为 `max_lines * 4`（默认 `RESULT_LINES=4000`），超出则仅递增 `lost` 计数而不阻塞读取；结果列的尾部切片使用 `deque(maxlen=max_lines)`，因此即使产生几十万行也不会撑爆内存。

```mermaid
flowchart TD
    Start(["run_program 入口"]) --> BuildEnv["拼装 env_map<br/>PYTHONUTF8 / PYTHONIOENCODING / PYTHONUNBUFFERED"]
    BuildEnv --> EmitBegin["emit task_console_begin"]
    EmitBegin --> Spawn["subprocess.Popen<br/>PIPE + text + utf-8"]
    Spawn --> ReaderStart["启动 daemon reader 线程"]
    ReaderStart --> ReadLine["readline()"]
    ReadLine --> EOF{"读到空串?"}
    EOF -->|否| BufCheck{"buf 未超上限?"}
    BufCheck -->|是| Append["append 到 buf 与 tail"]
    BufCheck -->|否| CountLost["lost += 1"]
    Append --> FlushCheck{"行数 >= 40<br/>或间隔 >= 0.12s ?"}
    FlushCheck -->|是| Flush["_flush() 发 batch"]
    FlushCheck -->|否| ReadLine
    CountLost --> FlushCheck
    Flush --> ReadLine
    EOF -->|是| FinalFlush["最终 flush 并 close stdout"]
    FinalFlush --> Join["join reader / wait proc"]
    Join --> EmitEnd["emit task_console_end"]
    EmitEnd --> Tail["构造 ProcResult(lines.tail)"]
    Tail --> End(["返回结果"])
```

**图表来源**
- [console.py:300-389](file://framework/kernel/console.py#L300-L389)

**小节引用**
- [console.py:201-290](file://framework/kernel/console.py#L201-L290)
- [console.py:300-389](file://framework/kernel/console.py#L300-L389)

### 计时埋点的位置

计时点严格位于框架层，任务代码完全无感知：

| 位置 | 埋点代码位置 | 说明 |
| --- | --- | --- |
| step | `engine.py` 第 389 行，`_time_span(ctx, "step", step.name, attempt=attempt)` | 包裹整个步骤执行体，含重试累计 |
| llm | `agent.py` 第 202 行，`_time_span(ctx, "llm", spec.name or step.name, episode=ep)` | 一次模型步骤的完整耗时 |
| tool | `llm_node.py` 第 584 行，`_time_span(ctx, "tool", name, round=_round+1, args_chars=..., out_chars=...)` | 工具循环内每次调用 |
| note | `llm_node.py` 第 1214 行，`_time_span(ctx, "note", spec.name, round=round_no)` | 向对话插入事实更新 |

由于这些 `with _time_span(...):` 都在框架源码中，`tests/test_kernel_timing.py` 中的 `test_llm_and_tool_are_instrumented_in_the_framework` 会直接断言源码文本存在这些字符串，从而保证埋点不会被误删。

```mermaid
flowchart LR
    Engine["engine.py<br/>_time_span(step)"] --> Rec["Recorder.add()"]
    Agent["agent.py<br/>_time_span(llm)"] --> Rec
    Node["llm_node.py<br/>_time_span(tool)"] --> Rec
    NodeNote["llm_node.py<br/>_time_span(note)"] --> Rec
    Rec --> Sink["sink.emit(task_timing)"]
    Rec --> Disk["timings.jsonl"]
```

**图表来源**
- [engine.py:389](file://framework/kernel/engine.py#L389)
- [agent.py:202](file://framework/kernel/agent.py#L202)
- [llm_node.py:584](file://framework/llm_node.py#L584)
- [llm_node.py:1214](file://framework/llm_node.py#L1214)

**小节引用**
- [engine.py:389](file://framework/kernel/engine.py#L389)
- [agent.py:202](file://framework/kernel/agent.py#L202)

### timings.jsonl 记录格式

每一行是一条独立的 JSON 记录，字段定义如下：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `ts` | float | Unix 时间戳，保留 3 位小数（`time.time()`） |
| `kind` | string | `step` / `tool` / `llm` / `note` |
| `name` | string | 名称，如步骤名、工具名 |
| `seconds` | float | 耗时秒数，保留 4 位小数 |
| `meta` | object | 可选扩展字段，如 `round`、`args_chars`、`out_chars`、`ok`、`episode` |

写入时若写入失败（目录不存在、已是文件、只读），`_path` 会被置为 `None` 以避免后续每一步都重试。`enabled=False` 时整个 `add()` 直接返回，不落盘也不发事件。重跑同一个会话目录时，首个 span 使用 `"w"` 覆盖，之后全部 `"a"` 追加。

**小节引用**
- [timing.py:120-165](file://framework/timing.py#L120-L165)
- [timing.py:166-183](file://framework/timing.py#L166-L183)

### 测试断言要求

`tests/test_kernel_timing.py` 覆盖了三层：

1. **采集器本身**：`test_span_records_seconds` 断言 seconds 不小于实际休眠时间的 0.5 倍（容忍 Windows 时钟粒度）；`test_span_records_failure_but_reraises` 断言异常被重新抛出且 `meta.ok == False`；`test_span_meta_can_be_enriched_inside` 断言块内可补元数据；`test_sink_emits_event` 断言事件 `type` 为 `task_timing` 且含 `seconds`。
2. **引擎集成**：`test_engine_times_every_step` 校验两步流程均产出 `step` 条目且事件流中出现 `task_timing`；`test_engine_times_each_retry_attempt` 断言重试会被记成多条（`count == 2`）。
3. **结构性断言**：`test_llm_and_tool_are_instrumented_in_the_framework` 读取源码文本断言 `_time_span(ctx, "llm"` 与 `_time_span(ctx, "tool"` 存在；`test_task_package_does_not_hand_roll_timing` 扫描 `domain/runtime/flow` 下的 Python 文件，禁止出现 `perf_counter(`、`monotonic(`、`process_time(`，且除 `runtime/state.py` 外禁止 `time.time(`。

`tests/test_timing_log.py` 覆盖落盘契约：`test_tool_and_step_rows_land_in_the_session_dir` 断言 `ts` 与 `seconds` 都存在、`meta.out_chars` 与 `meta.args_chars` 原样落地；`test_only_one_place_writes_the_log` 断言只给 `workdir_path` 时**不**落盘；`test_no_context_means_no_file` 断言当前目录不会出现意外的 jsonl；`test_a_bad_path_never_breaks_the_task` 断言路径是文件时任务仍正常运行；`test_rerun_overwrites_rather_than_appends` 断言重跑只保留最后一次；`test_disabled_recorder_writes_nothing` 断言 `enabled=False` 时完全不写文件。

**小节引用**
- [test_kernel_timing.py:60-214](file://tests/test_kernel_timing.py#L60-L214)
- [test_timing_log.py:40-142](file://tests/test_timing_log.py#L40-L142)

## 依赖关系分析

```mermaid
graph LR
    console_mod["console.py"] --> timing_mod["timing.py"]
    engine_mod["engine.py"] --> console_mod
    engine_mod --> timing_mod
    agent_mod["agent.py"] --> timing_mod
    node_mod["llm_node.py"] --> timing_mod
    test_kernel["test_kernel_timing.py"] --> engine_mod
    test_kernel --> timing_mod
    test_log["test_timing_log.py"] --> timing_mod
```

**图表来源**
- [console.py:35](file://framework/kernel/console.py#L35)
- [engine.py:29](file://framework/kernel/engine.py#L29)
- [agent.py:24](file://framework/kernel/agent.py#L24)
- [llm_node.py:40](file://framework/llm_node.py#L40)

**小节引用**
- [engine.py:29](file://framework/kernel/engine.py#L29)
- [agent.py:24](file://framework/kernel/agent.py#L24)

## 性能考量

- **子进程输出缓冲**：Python 默认的 8KB 块缓冲会让几十行的脚本看起来"卡住后瞬间刷屏"。`run_program()` 通过设置环境变量 `PYTHONUNBUFFERED=1`（放在调用方 env 之后，确保不被覆盖）强制无缓冲。这是"日志未实时推送"问题最根本的解法。
- **批量推送阈值**：`BATCH_LINES=40` 与 `BATCH_SECONDS=0.12` 形成双重触发条件。高吞吐场景下靠行数阈值节流，低吞吐场景下靠时间阈值兜底，避免长时间不推送导致面板卡顿。
- **尾部截断**：`tail` 使用 `deque(maxlen=max_lines)` 限制结果内存占用；前端有自身的一万行上限，后端只推尾部 `max_lines`（默认 4000）行。
- **丢行策略**：当缓冲区达到 `max_lines * 4` 时放弃新增行并仅计数 `lost`，而不是让缓冲区无限增长耗尽内存——这是对极端刷屏的防护。
- **计时精度**：统一使用 `time.perf_counter()`，不受系统时钟调整影响；`mark()`/`elapsed()` 封装了取差值与四舍五入的统一口径。

## 故障排查指南

| 现象 | 可能原因 | 定位方式 |
| --- | --- | --- |
| 控制台面板空白 | SSE 连接断开，或未建立 `ctx.emit` | 确认 `Console._emit` 能拿到 callable `emit`；检查前端连接是否存活 |
| 日志堆积不推送 | 缓冲区未达 `BATCH_LINES` 且间隔未到 `BATCH_SECONDS` | 这是正常行为，等待阈值触发 |
| 日志不实时（整段刷出） | 子进程使用了默认块缓冲 | 确认已设置 `PYTHONUNBUFFERED=1`，且子程序没有自行 open 带缓冲的文件句柄 |
| timings.jsonl 缺失 | 未传入 `session_dir`，或 `_log_path` 判定为空 | `recorder()` 在无会话目录时返回不启用、不落盘的 Recorder |
| timings.jsonl 字段不全 | 写失败后被静默降级 | `_append` 捕获异常并将 `_path` 置为 `None`，随后不再重试 |
| 控制台被任务崩溃连带中断 | `Console._emit` 抛异常 | 已用 `try/except` 吞掉，不应发生；若观察到请检查外部 sink |
| 子进程无法终止 | 沙箱环境限制 `taskkill` | 先 `terminate()`，再 fallback `kill()`；检查 `_stop_requested(ctx)` 是否被调用 |

常见误区总结：

1. **不要在步骤里手写计时**——`test_task_package_does_not_hand_roll_timing` 会主动扫描禁止关键字并报错。应改为使用 `with span(ctx, "xxx"):`。
2. **不要用 `workdir_path` 决定计时落盘位置**——它在 run 过程中才被赋值，按它会切成两半文件。正确做法是用 `ctx.session_dir`（参见 `_log_path` 的注释）。
3. **不要期望 `close()` 之后还能 `write()`**——闭包后写入会被静默丢弃。
4. **不要把进度输出污染到进度流**——`run_program` 只在 `echo=True` 时才摘要尾部两行走 `ctx.progress()`，否则全部进 `task_console`。

**小节引用**
- [console.py:100-160](file://framework/kernel/console.py#L100-L160)
- [console.py:330-390](file://framework/kernel/console.py#L330-L390)
- [timing.py:166-195](file://framework/timing.py#L166-L195)
- [test_kernel_timing.py:160-214](file://tests/test_kernel_timing.py#L160-L214)
- [test_timing_log.py:60-142](file://tests/test_timing_log.py#L60-L142)

## 结论

控制台面板与计时追踪是一套高度内聚的横切能力：前者通过 `Console` / `run_program` 将子进程流稳定地映射为 `task_console*` 事件，后者通过 `Recorder` 在引擎、Agent、工具、note 四个固定埋点自动采集耗时，并以 `timings.jsonl` 与 SSE 事件双通道持久化。二者共同遵循三条设计纪律——**实时性**（无缓冲 + 批量推送）、**集中性**（任务侧零感知）、**安全性**（日志失败不影响主流程）。测试层从采集器、引擎集成、结构性断言、落盘契约四个维度固化了这些契约，使得后续优化可以在不改动任务代码的前提下完成。