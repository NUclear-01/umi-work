# 日志系统 — logging_system

## 1. 使用的系统/方案

本仓库**没有引入任何第三方日志框架**。全局唯一的日志代码位于 `framework/registry.py`，仅使用 Python 标准库 `logging`：

```python
import logging
logger = logging.getLogger(__name__)
```

并通过 `logger.warning(...)`、`logger.error(..., exc_info=True)`、`logger.info(...)` 输出。没有看到任何 `logging.basicConfig(...)` 调用来配置根 logger、Formatter 或 Handler；因此所有 `getLogger(__name__).warning/info/error` 的输出遵循 Python stdlib 的默认行为（写入 stderr 的 StreamHandler，无固定格式）。除 `registry.py` 外，其余业务模块未使用 `logging`。

## 2. 关键文件

- `framework/registry.py` — 唯一使用 `logging` 的文件，包含 `logger` 定义以及任务注册阶段的 warn / error / info 三条语句。
- 其他文件（如 `server.py`）中出现的 `self.log.append(...)` 是内存数据结构，并非日志系统，故不纳入。

## 3. 架构与约定

- **单点 logger**：`logger = logging.getLogger(__name__)` 使每个调用点的 logger name 为 `framework.registry`。
- **结构化字段**：未使用 dict / JSON 等结构化字段；消息直接拼接成人类可读字符串（含 emoji 前缀如 `⚠️`、`❌`、`🚀`），属于面向终端调试的文本日志风格。
- **异常堆栈**：仅 `logger.error(f"❌ 任务包 {pkg.name} 注册失败: {e}", exc_info=True)` 通过 `exc_info=True` 附带 traceback。
- **级别策略**：只使用了 `info`、`warning`、`error` 三级；`debug` 未使用。级别语义描述性地表示「就绪信息」→「覆盖提示」→「加载失败」。由于没有对 root logger 进行 level 配置，实际输出级别取决于运行时 Python 默认的 root logger 级别。

## 4. 约定与约束

### 观察到的模式（描述性）
- 新增日志点应复用 `framework/registry.py` 中的 `logger`，而非自行 `logging.getLogger(__name__)` —— 该文件是当前 repo 内 `logging` 的唯一使用位置，新代码若直接使用 `logging.getLogger(__name__)` 则会在同一名称下产生多个同名 logger 实例（Python 层面无影响，但统一入口更利于未来集中修改 Formatter/Handler）。
- 当前实现中 `framework.logging` 模块并不存在；`framework/__init__.py`、`framework/config.py`、`framework/settings.py`、`framework/engine.py`、`framework/console.py`、`framework/timing.py` 均未做日志导出，因此上层应用服务器 (`server.py`)、Agent 层、ZWCAD bridge 层均**未接入任何日志记录器**。

### 规则（由代码强加）
- 仓库**没有**统一的 log formatter / sink / handler 注册点；日志格式与输出目标完全依赖 `logging` 的默认 root handler，无法在不改动 stdlib 配置的前提下调整输出格式——这一点在当前代码布局上是事实约束。若将来需要统一格式，需在首次 `logging` 配置处统一初始化（当前不存在该处）。
- `logging` 仅在 `framework/registry.py` 中被 import 和使用，其它模块若需日志，应按该文件的样式使用 `logging.getLogger(__name__)` + `logger.<level>` 语句。

## 5. 评估

| 维度 | 现状 |
| --- | --- |
| 是否有日志框架 | 无（仅 stdlib `logging`） |
| 结构化字段 | 无 |
| 输出源/分级控制 | 未配置（采用默认值） |
| 覆盖率 | 仅 `framework/registry.py` 一行 logger 定义及 ~4 条语句 |

结论：本仓库处于「几乎未启用日志系统」状态，仅有极少量框架级注册阶段日志。对于希望扩展日志能力的接入方，建议首先确定是否采用结构化日志与自定义 sink，再在单一入口处初始化 `basicConfig` 并导出 logger。