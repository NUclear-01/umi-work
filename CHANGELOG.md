# 更新日志

记录 UMI Work 各版本的主要变化。设计理念的完整表述见 [`docs/01-design-philosophy.md`](docs/01-design-philosophy.md)。

## [V3] — 2026-12-27

本次更新主要做的是**分级式开发理念的一个落地**：把整个工作台分成应用层、框架层、任务层三级，每一级能改什么、不能碰什么由“修改权矩阵”规定，并由守门测试强制执行。与此同时重置了绝大部分说明文件和测试脚本。

### 分级式开发：三层与修改权矩阵

- **三层目录**：应用层（`host/`、`chat/`）、框架层（`task/framework/`）、任务层（`task/tasks/`）。应用层经 `Ports` 向框架层注入能力，任务层只 `import framework.api`，框架层不反向依赖应用层，也不预执行任务代码。
- **修改权由测试守住**：三层依赖方向、任务包根目录形态、五种文件夹模板、`StepIO` 公开方法白名单等全部用 AST 静态检查，越界即测试失败。

### 框架层

- **五种封闭范式**：`code`、`agent`、`confirm`、`gated-loop`、`collab`，每种各有专属文件夹模板；流程声明改为 `flow/steps.yaml`。
- **`confirm` 确定性人在环**：通过 / 修改 / 中止不依赖模型，中止成为独立终态 `not_delivered`。
- **统一表单 `FormDraft`**：`form.py: schema(base)` + 10 种字段类型，导入用 AST 字面量安全求值。
- **历史不再丢**：完整事件流落盘 `events.jsonl`，刷新或重启后由同一套处理函数重放恢复。
- **任务侧状态机 `Tracker`**：任务用自己的业务术语向 Manager 提供精简摘要。

### 应用层

- **认证与隔离**：用户名 + 密码登录（PBKDF2），会话按 `owner` 隔离，chat / task 会话分根目录存放。
- **Manager 旁路助手**：`RelayQueue` 原子中继队列，上下文与输出经 harness 精简约束。
- **超长工作流分段接续（Handoff）**：下游任务声明 `inputs`，应用层显式交接上游产物并记录血缘，任务包之间零 import。
- **外部 Agent 专属端口**：独立端口只提供 MCP（带自包含作战手册）、`/guide`、`/hello`，`read` / `act` 两级 token。
- **前端原生 ES Modules**：单文件 `app.js` 拆分为无打包依赖的模块，保留 logo、workflow 行为与上下文监测显示。

### 说明文件与测试脚本

- **说明文件重写**：根目录 `docs/01`–`04`（设计理念、应用层架构、项目状态、测试清单）与 `task/docs/01`–`02`（框架架构、任务编写指南），替代旧版编号文档与生成清单。
- **测试脚本重写**：Python 用标准库 `unittest`，前端纯逻辑用 Node 内置 `node:test`，零额外依赖；`docs/04-testing.md` 是测试清单的唯一真值，由测试自动核对与磁盘同步。当前共 103 个 Python 测试与 13 个 Node 测试。
- **开发工具**：`tools/new_task.py`（任务脚手架）、`tools/verify_task.py`（任务包自检）、`tools/run_tests.py`（一键跑测试）。

### 其他

- 示例任务 `demo_hello_gate`、`demo_budget_split`、`demo_panel_review` 随新契约迁移。
- 许可证由 Apache License 2.0 改为 [Apache 2.0-NC](LICENSE)：对所有人保持 Apache 2.0 式条款，唯独不向 Anthropic, PBC 及其关联方授予许可。

### 致谢

感谢 **Kimi K3.2 Flash** 作为主控模型帮助完成了整个项目 V3 版本的重制；同时感谢 **DeepSeek、Qwen、GLM、MiniMax** 提出的宝贵修改意见。

## [V2] — 2026-12-13

- 首个公开版本：一个任务工作流框架 + 三个示例任务，FastAPI 服务 + 单页前端。
