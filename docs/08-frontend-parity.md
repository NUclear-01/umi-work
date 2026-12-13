# 08 · 前端契约对照

前端是磁盘上的静态文件（`static/`），按后端发的事件渲染。后端只通过事件与
声明（`task_plan`）说话，不认具体任务名，所以"前端表现"只取决于任务层发了什么。

## 事件面

| 事件 | 谁发 | 前端表现 |
|---|---|---|
| `task_plan` | `Workflow.plan`（由 `flow.yaml` 生成） | 步骤条：几段、每段叫什么；每步带 `kind` / `deliverable` / `console` 元信息 |
| `task_step` | 引擎 | 每步一次，切步骤、重置当步的过程流 |
| `task_progress` | `io.progress(text, kind)` | 过程流一行；`kind` 决定归类（见下） |
| `task_artifact` | 引擎按 `deliverables` 登记 | 右栏下载项：文件名 + `label`，按 `task_artifact.step` 归到步骤 |
| `checkpoint` / `checkpoint_resolved` | `io.checkpoint` / `io.ask` | 人在环提问、选项、表单；答复后收起 |
| `task_console_begin/line/end` | `framework/kernel/console.py` | 命令行面板：一条一行、可折叠、按步归属 |
| `task_timing` | `framework/timing.py` | 后端只发不落界面（另落 `<会话>/timings.jsonl`，一行一条） |
| `task_data` | 引擎 | 后端只发，前端没有界面使用者 |
| `task_reasoning` | `llm_node` | 流式思考，折叠展示 |
| `task_usage` | `llm_node` | 累计 / 单次 token |
| `task_error` / `task_done` | server 依据 run 结果 | 结束态与原因 |

`task_progress` 的 `kind` 有七类，真值在 `framework/context.py` 的 `TRACE_KINDS`，
前端 `TRACE_KINDS` 与后端必须一致（`test_frontend_inventory.py` 钉住）：
`step`（步骤生命周期）、`round`（轮次与用时/字数）、`tool`（工具调用）、
`problem`（失败、异常、超时、跳过）、`human`（人在环）、`output`（程序输出与产物）、
`note`（其余自由文本，默认收进"业务详情"折叠组）。
缺省 `kind` 落 `note`。分类必须由事件自己带，不靠文案前缀猜。

## 表单（`multi_guide`）

| 项 | 现状 |
|---|---|
| 页数 / 字段数 | 2 / 4（`tasks/demo_budget_split/form.py` 的 `_PAGES`） |
| 每页 `intro` | 有，来自每页的 `prompt` |
| 字段类型 | `number` / `text` / `select` |
| 默认值 | 任务自带的 `DEFAULTS`（留空＝沿用 base） |
| 字段 `hint` | 有 |
| 提交语义 | 空＝沿用 base；只切显隐的开关（如 `round_mode`）不进 patch |

## 右栏 / 步骤条

| 项 | 规则 |
|---|---|
| 步骤条段数 | 等于 `flow.yaml` 的 `steps` 数，前端不写死 |
| 展开控件 | 该步声明了 `deliverable`，或 `artifacts > 0` |
| 命令行入口 | 常驻（只看是否任务模式），`console` 元数据不改变入口显隐 |
| 产物归属 | server 按 `task_artifact.step` 钉死，任务侧不用管 |
| 步骤 `note` | 只对 `console: true` 的步骤播报，避免每步多一行噪音 |

## 尚未接上的

1. 交付后重出一版时，`outputs/` 里同名文件由 server 加时间戳改名，右栏会出现两行——
   这是当前行为。
