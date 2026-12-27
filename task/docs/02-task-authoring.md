# 任务编写指南（V3）

> 面向**任务层架构师/开发者**：如何在 `task/tasks/<task_id>/` 下写一个独立自包含的任务包。
> 框架机制细节见 [`01-framework-architecture.md`](01-framework-architecture.md)；总设计理念与权限边界见 [`../../docs/01-design-philosophy.md`](../../docs/01-design-philosophy.md)；测试清单见 [`../../docs/04-testing.md`](../../docs/04-testing.md)（链接唯一清单，不另抄一份）。

---

## 1. 任务包目录契约：只有框架固定部分 + `flow/`

```
task/tasks/<task_id>/
├── task.yaml                # 必需：任务与变体、表单、inputs、Tracker 声明
├── form.py                  # 可选：声明了 form: "form.py" 时存在（导出 schema(base) 等）
├── env.py                   # 可选：声明了 env: "env.py:build_env" 时存在（构建本任务 env 活对象）
└── flow/
    ├── steps.yaml           # 必需：v2 步骤声明（spec: 2）
    ├── _shared/             # 可选保留目录：跨步骤共享工具、领域代码、常驻 worker 子进程程序、status.py
    └── <步骤folder>/         # 每个步骤一个文件夹，名字与 steps.yaml 里 folder 完全一致
```

**硬规矩**：
- **禁止**在任务包根目录再放 `domain/`、`runtime/`、`internal_lib/`、`res/` 等顶层目录。跨步共享代码统一放 `flow/_shared/`（例如 `flow/_shared/domain/...`）；只属于某一步的辅助脚本放该步骤文件夹内。
- `flow/` 下划线 `_` 开头的目录是保留共享目录，框架不把它当步骤。`steps.yaml` 未声明的其它目录属于“孤儿目录”，加载与 `tools/verify_task.py` 都会报错。
- 任务 Python 代码**只 `from framework.api import ...`**（或 `from framework import api`），禁止 import `framework` 的其它内部子模块，禁止 import `host`、`chat` 或其它任务包 `tasks.<别的id>`。
- 访问本任务共享模块有两种干净方式：
  - 在函数体内用 `load_sibling(__file__, "../_shared/xxx.py")`（来自 `framework.api`）；
  - 包导入 `from tasks.<本任务id>.flow._shared.xxx import ...`（运行时 `R/task` 在 `sys.path` 且包可导入时）。推荐 `load_sibling` 避免包路径假设。
- **主进程绝不执行上传/工作目录里的 `.py`**：`step.py`、`form.py` 禁止 `exec`、`eval`、`exec_module` 或 `spec_from_file_location` 去跑工作目录的 `input_data.py`。用 `framework.api.parse_literal_assignments(text)` 或本任务基于 AST 的解析器读参数。
- 不碰 `io._ctx`、`io._data` 等下划线私有属性，不改 `step.agent` 等声明对象。

---

## 2. `task.yaml` 声明

键白名单（多写其它键直接报错）：
`id, name, description, flow, workdir, form, tags, env, variants, inputs, status`。**不再有 `entry:`**（老写法会被拒并提示改 `env:`）。

```yaml
id: my_task                 # 必填，且必须等于目录名
name: 示例任务               # 显示名
description: 一句话说明
flow: flow                  # 默认 flow，指 flow/ 目录名
workdir: my_task_work       # 会话内工作目录名（只能是单段目录名，不能带 / \ ..，缺省 <id>_work）
form: form.py               # 可选：声明参数表单定制模块（通常配 form.py）
tags: [结构, 示例]           # 可选标签
env: env.py:build_env       # 可选：本任务 env 工厂槽位（文件须在任务包内）
status: flow/_shared/status.py:Tracker   # 可选：任务侧状态机（Tracker）类槽位
inputs:                     # 可选：超长工作流分段接续声明（应用层 Handoff 读取）
  files: [input_data.py, shared_params.py]
  patterns: ["model_*.pkl"]
  strip_timestamp: true     # 可选：上游交付物带宿主 _YYYYMMDD-HHMMSS 时间戳后缀时还原原名，同名多份取最新
  description: 上游段交付的参数与几何模型产物
  presets:                  # 可选：分段接续弹窗里让用户先选“继承到什么程度”（每个档位声明各自的 files/patterns）
    - id: rerun_views
      label: 继承几何模型，只重新生成图纸
      description: 沿用 pkl/base，真实重画 layout 与视图文件
      files: [input_data.py, base.dxf]
      patterns: ["model_*.pkl"]
variants:                   # 可选：变体（沿用 label/id/workdir/tool_dir/description）
  strict:
    label: 严格模式
    workdir: my_task_strict_work
```

- `workdir` 由框架 `prepare_environment` 预建在**当前会话目录下**（如 `session_dir/my_task_work/`），任务通过 `env.workdir` / `io.data_dir()` 等使用；持久化记录里应用层只存相对路径。
- 跨会话文件复用**不要**在任务里写“扫 `sessions_root` 找别的会话目录”：在工作台点「分段接续」（或调 Handoff 接口）把上游产物拷进本会话 `uploads/` 后，任务照常从 `uploads/` 读取并铺进工作目录。注意宿主交付到 `outputs/` 的文件名带时间戳后缀，声明 `strip_timestamp: true` 后交接拷入 `uploads/` 的就是原名文件（若未声明，任务侧铺文件时也应自行兼容时间戳名）。若声明了 `inputs.presets`，前端「分段接续」弹窗会先让用户选择继承档位，应用层按该档位自己的 `files/patterns` 拷文件（自动清理上一次 handoff 拷入但本档不再需要的旧文件，不碰用户手动上传），并在 `uploads/.handoff_choice.json` 记录 `preset` id。任务第 1 步启动/重跑时应读取该文件、直接按所选档位执行而**不再重复弹跳过档位检查点**；凡需要重跑非跳过脚本，要把 worker 的 `force` 置真（`skip` 名单优先于 `force`），并在进度与命令行面板如实播报每个脚本是“已实际执行”还是“沿用未重跑”。若交接时目标任务的第 1 步已停在待应答检查点，应用层会自动中止旧等待并重跑第 1 步使其读取交接文件。这样既支持超长工作流分段调试，又保住任务包的独立性与可追溯血缘（`lineage`）。

### 用 `framework.api` 读配置与解释器
任务需要外部 Python 解释器时：调 `tool_python(slot)` 或 `io.program([exe, script, ...], python_slot=slot)`，由应用层注入的 `resolve_python` 解析槽位路径。**任务不自己去拼路径读 `settings.json`**。

---

## 3. `steps.yaml`（v2）与五种文件夹模板

顶层结构：
```yaml
spec: 2
name: 流程名
description: 可选说明
steps:
  - id: s1                  # 可选缺省用 name，不能重复
    name: 步骤一
    paradigm: code          # 五种之一：code / agent / confirm / gated-loop / collab（缺省 code；禁写 llm）
    folder: 1_code          # 必填：flow/ 下一级目录名（字母数字下划线连字符或中文，不能是 _shared）
    needs: []               # 执行前必须在总线就位的键
    sees: []                # 模型可见的键（模型步须满足 sees ⊇ needs 类约束以 spec 校验为准）
    delivers: [out_key]     # 本步承诺交付的总线键（非 optional 引擎核对；confirm 必填非空）
    artifacts: []           # 声明产物文件名（核对 outputs 下文件；optional 产物只认 io.deliver）
    # retry / optional / default / note 等通用声明按 spec 白名单
```

通用键白名单 `V2_STEP_KEYS`：
`id, name, paradigm, folder, needs, sees, delivers, artifacts, console, ui, note, retry, optional, default, contract, sop, tools, verifier, stop, deliver, budget, with, collab`（**没有** `type`、`entry` 等 v1 键）。

各范式额外允许/禁止的键（写了不消费的键当场报错）：
| 键 | 允许范式 |
| --- | --- |
| `console`、`ui`（`ui` 仅 `console` 布尔键） | 仅 `code` |
| `sees` | `agent`、`gated-loop`、`collab` |
| `contract`、`sop`、`tools`、`budget`、`with`、`stop` | `agent`、`gated-loop` |
| `verifier`、`deliver` | 仅 `gated-loop` |
| `collab` | 仅 `collab`（内键限 `COLLAB_KEYS`：`rounds, max_no_improvement, goal, gate, stop, writes, deliverable_role, instruction, roles`） |

### 槽位 ref 与文件夹模板硬规则
- 显式槽位引用写 `"文件名.py:函数名"`（或 `contract.py:RECORD`），解析基准是**本步骤文件夹**；引用解析后的文件**必须落在本步骤文件夹内**，禁止 `../` 跳到兄弟步骤或 `_shared`（共享 Python 代码请在函数体内 `load_sibling` 调用）。
- 加载与自检**只做 AST 检查**（不 import 模块），核对要求导出的函数/常量是否存在。
- 五种文件夹模板：

| 范式 | 必需文件（AST 检查导出） | 自动发现与可选文件 | 禁止出现的文件 |
| --- | --- | --- | --- |
| `code` | `step.py`（`def run`） | 普通辅助 `.py`、`script/`、`data/`、`lib/` | `prompt.py/prompt.md, instruction.py, system.py, contract.py, tools.py, tool/, verifier.py, stop.py, deliver.py, confirm.py` |
| `agent` | `prompt.py`（`PROMPT` 或 `build_prompt`）与 `prompt.md` **二选一** | `tools.py`（`make_tools` 或 `TOOLS`，默认工具入口；yaml `tools` 列表可筛选子集）、`stop.py`（`stop(io, env)->bool`）、`contract.py`（默认导出 `RECORD`）、`system.py`（`render_system`）、`instruction.py`（`build`）、`skill/*.md`、`sop` 指向的本文件夹 `.md`、`data/`、`script/` | `step.py, tool/, verifier.py, deliver.py, confirm.py`；`prompt.py` 与 `prompt.md` 同时存在报错 |
| `confirm` | `confirm.py`（`def build_view`） | 可选 `on_approve(io, env, resp)`、`on_feedback(io, env, feedback)` 定义在 `confirm.py` 内；普通辅助 `.py`、`data/` | `step.py, prompt.py, prompt.md, instruction.py, system.py, tools.py, tool/, verifier.py, deliver.py, stop.py, contract.py`；yaml 禁 `budget/with/sees` 等模型键；**必须声明非空 `delivers`** |
| `gated-loop` | `prompt.py` 或 `prompt.md`（二选一）、`verifier.py`（`verify`）、`stop.py`（`stop`），若显式写了别的槽位文件名则检查对应文件存在 | `tools.py`、`instruction.py`、`system.py`、`contract.py`、`deliver.py`（自动发现 `deliver.py:deliver`）或 `deliver` 显式 ref、`deliverable` 相关配置、步骤内 `skill/`；`budget.episodes` **必须 ≥ 2** | `step.py, tool/, confirm.py` |
| `collab` | `steps.yaml` 的 `collab` 块且 `roles` 非空、`gate` 可定位（默认 `gate.py:gate` 或 `collab.gate` 指定本文件夹文件） | `gate.py`（`def gate(payload)`，返回 `framework.api.ScoreCard(hard_ok=..., quality=...)` 分数卡）、`stop.py`、角色 `tools`（本文件夹工具工厂 ref）、`instruction.py` 或 `collab.instruction`、`voices.py`、`skill/` | `step.py, tool/, prompt.md` |

### 五种范式最小骨架示例

`code`：
```python
# flow/1_prepare/step.py
def run(io, env):
    io.progress("准备输入数据", "step")
    return {"prepared": True}
```

`agent` 的 `tools.py`：
```python
from framework.api import ToolSpec, openai_tool_schema

def make_tools(data, env, io):
    def run_tool(args, state):
        return {"ok": True}
    return [ToolSpec(name="run_tool", description="执行一次计算",
                     parameters=openai_tool_schema({}, []), fn=run_tool)]
```

`confirm` 的 `confirm.py`（纯人环，不调 LLM；`abort` 由框架转成 `not_delivered` 终态）：
```python
def build_view(io, env):
    return {"prompt": "本版方案是否可交付？", "mode": "choice",
            "options": [{"value": "approve", "label": "交付"},
                        {"value": "revise", "label": "反馈修改"},
                        {"value": "abort", "label": "不交付"}]}

def on_feedback(io, env, feedback):
    # 把人的修改意见写进总线供本步展示或后续使用，返回 dict 即合并并重新确认
    return {"user_feedback": feedback}
```

`gated-loop` 的 `verifier.py` / `stop.py`：
```python
# verifier.py：返回要并入总线的新事实 dict（可被框架转成下一轮事实卡）
def verify(io, env):
    return {"residual": io.get("residual")}

# stop.py：返回 True 表示判别通过、可以收束
def stop(io, env):
    return float(io.get("residual") or 999) < 0.01
```
对应 yaml：`budget: {episodes: 3, max_rounds: 6}`、`with: {refresh_every: round}`。

`gated-loop`（及 `agent`）声明式人环开关 `with.human`（缺省/`false`/`enabled: false`/`skip: true` = **跳过人在环**，纯自动迭代）：
- **为什么用框架门而不是在 `tools.py` 里塞 `ask_human` 工具**：工具式问人要靠模型“想到”调工具，进交付先烧几轮模型思考、人接受后还要模型收尾；而 `confirm` 步骤拼在分区 `gated-loop` 之间会让分区一多 flow 就变得很长。框架 `human` 门直接在 **episode 边界（`verifier` 刷新之后）** 执行确定性动作，不开模型回合：
  - 满足触发条件时，先调 `deliver` 槽位（或顶层 `deliver` 槽位）确定性构造交付并合并进总线，再 `io.checkpoint` 弹窗；
  - 人回答命中 `accept`（默认 `["1"]`）：调 `on_accept`（可空）后**立即收束本步，0 次模型调用**；
  - 人回答命中 `reask`（默认 `["2"]`）：不耗模型，原地再次提问让人输入具体意见；
  - 人输入自然语言：写入 `feedback_key`（默认 `human_feedback`，处理后自动清空），并把原话拼进下一轮模型 `instruction` 开头唤醒模型；若 `when: clean` 且改后判别仍不干净，模型继续自主消解直到重新满足 `ready` 再问人。**这一轮模型纯正文回复也算应答**（框架不催它调工具；答复会随下一次检查点提问展示给人），所以要它动手改的话，把 `instruction` 写成明确要求调用工具。
- 子字段：`enabled`/`skip`、`when`（`clean` 默认：满足 `ready` 才问；`episode`：每个 episode 边界都问）、`ready`（本步骤内 `"human.py:ready"` 引用，缺省用 `stop` 判据）、`deliver`/`on_accept`/`prompt`（字符串引用或文本，`{layout}` 自动替换交付编号）、`options`、`accept`、`reask`、`feedback_key`。所有 `*.py:fn` 引用锁在本步骤文件夹内并在加载期检查导出函数；`deliver` 返回 `{"error": ...}` 表示交付前提未齐：框架把错误原话拼在该轮模型 `instruction` 开头交给模型补齐（这一轮不会被已为真的 `stop` 判据当场收束），补齐后下一轮门自动重新交付并问人，绝不空转问人，也绝不把 error dict 当成果并账。
- 分区布置用法：区域 `gated-loop` 默认不写 `human` 即跳过；某个区想要收敛后人确认，只需在该步加 `with.human: {enabled: true, when: clean}`（区域收敛判据即 `stop`），不用在 `steps.yaml` 里为每个区插 `confirm` 步骤。

---

## 4. `form.py`：声明式表单 + 安全导入

`form.py` 导出：
- `schema(base) -> dict`：必填。返回结构：
  - 顶层：`title`、`layout`（`"wizard"` 分页向导 / `"flat"` 平铺）、`pages`（**非空列表**）、可选 `import`（如 `{"accept": [".py"], "label": "导入 input_data.py"}`）、`submit_label`。
  - 每页 `page`：`title`、`intro`（Markdown 补充说明，前端收进页标题旁的蓝色 `?` 弹层）、`intro_image`（可选配图，填**任务包内相对路径**如 `"flow/_shared/res/pic.png"`，前端通过 `/api/task-assets/{task_id}/...` 安全加载）、`columns`（1~4 列）、`fields` 或 `sections`（`{title, intro, image, columns, fields}`，`image` 为该组参考配图相对路径，直接渲染成图片）。
  - 字段固定 **10 种 type**：`text`、`number`、`textarea`、`select`、`multi_select`、`checkbox`、`file`、`table`、`info`、`custom`。
    - 通用键：`key`（同一表单唯一、不含空白）、`label`、`default`、`required`、`hint`（补充说明，前端只放在字段标签旁的蓝色 `?` 弹层里，不平铺在表面）、`placeholder`、`min/max/step/unit`、`span`（网格跨列）、`options`（`select`/`multi_select` 必填）、`visible_when`（`{"key": "其它字段", "equals": 值}` 或 `{"key": ..., "in": [...]}`）。
    - 文案原则：表单表面保持极简干净，不写“第 N 页/留空沿用/默认 xxx/关闭不提交”等啰嗦提示（默认值已填在控件里，草稿恢复由标题旁 `?` 统一说明）；`hint` 面向使用者写，不要混入内部开发备注或遗留编号。
    - `custom`：必须给 `widget: "我的控件名"` 和可选 `props: {...}`。框架只透传；前端应用层在 `CUSTOM_WIDGETS` 注册表里登记同名渲染函数（架构师在前端写定制组件是应用层合法权力，前端绝不 `eval` 字符串）。
- `parse_import(text, filename="") -> (dict, list[str])` 或 `(dict, list[str])`：可选。未实现时框架回退 `parse_literal_assignments(text)`。
  - 复杂任务（如解析带 `if` 条件分支、多层嵌套参数的 `input_data.py`）可在 `parse_import` 里用纯 Python `ast` 模块做更丰富的静态字面量求值，但**禁止 `exec`/`eval`** 上传代码。
  - 导入结果由框架 `FormDraft` 合并：表单内字段更新草稿，表单外 extras 自动保留，用户屏幕值优先，前端靠 `form_draft` 事件实时刷新。你不需要也不应该碰 `pending_import`。

---

## 5. 任务侧状态机 `Tracker`（`status` 槽位）与 Manager harness

为什么任务层要维护 Tracker：任务最懂自己的阶段、区域、关键指标和业务术语。Manager 是应用层旁路 agent，只消费精简摘要，不能去读全量日志，也不能直接摸运行内部对象。

在 `task.yaml` 写 `status: "flow/_shared/status.py:Tracker"`（文件须在任务包内，加载期只 AST 检查、运行期惰性装载；未声明时用框架通用兜底 `DefaultTracker`）。

`Tracker` 协议：
- 类可无参实例化（或由 `resolve_status_tracker` 工厂构造）。
- `feed(event: dict, data_snapshot: dict) -> None`：宿主把任务事件流和当前数据总线浅拷贝喂给它（含从磁盘恢复历史时的重放事件）。它只根据这些输入更新自身内存状态，**不做 I/O、不改外部文件、不抛未处理异常**。
- `brief() -> dict`：返回精简字典供应用层 Manager harness 拼上下文：
  - `phase: str`：当前阶段标识（如 `"stage2_review"`、`"done"`）；
  - `headline: str`：一句话当前状态结论；
  - `progress_text: str`：最近关键进展/正在做的事（限短文本）；
  - `metrics: dict`：关键业务指标（如 `{issue_count: 3, project_no: "..."}`，只放小标量）；
  - `manager_hints: str`：给 Manager 的回答提示/禁区（比如“当前在等用户确认表单，请提示用户看弹窗，不要替他做决定”）。

**约定**：任务包在 `flow/_shared/` 或说明文档里写明自己的状态机阶段与 `metrics` 键含义（任务层的状态说明），方便 Manager harness 和后续维护者理解。Manager 侧的应用层 harness 会对 `brief` 与活动行数/字符数做上限约束，并为回答速度负责——所以 `brief()` 要返回**提炼后的结论**，不要把整段日志原样塞进 `progress_text`。

---

## 6. 常驻 worker 与子进程协议程序（放在 `flow/_shared/`）

如果任务需要常驻后台子进程（典型如用长驻子进程常驻加载几何内核等大对象，避免每步重新冷启动）：
- 这部分**属于任务层程序**，不是框架功能。框架不认识你的 worker 协议，也不提供 worker 基类。
- 放在 `flow/_shared/` 下（例如 `flow/_shared/worker.py` 客户端句柄、`flow/_shared/worker_main.py` 子进程入口、`flow/_shared/job.py` Windows Job Object 回收兜底）。
- 任务 `env.py` 的 `build_env(base)` 负责在需要时创建或包装 worker 客户端，并实现 `close()` 确保关闭子进程、避免孤儿进程。
- 子进程内需要加载工作目录代码时，隔离在子进程内部完成；主进程任务文件不 `exec` 工作目录代码。子进程解释器路径通过注入的端口/`tool_python(slot)` 获取，并发预算等运行参数由应用层经 `env` 注入，不在代码里硬编码读 `settings.json` 的相对路径。

---

## 7. 工具与自检命令

在仓库根目录执行（用项目完整 Python 环境）：
- **生成新任务骨架**：
  `python -X utf8 tools/new_task.py my_task --name "我的任务" --steps code,agent,confirm,gated-loop,collab --with-form --with-tracker`
- **自检任务包**（目录结构、边界 import、私有属性、模板文件与 AST 导出、孤儿目录、registry 收录）：
  `python -X utf8 tools/verify_task.py` 或 `python -X utf8 tools/verify_task.py my_task`
- **运行全部自动化测试**：见根目录 `docs/04-testing.md` 与 `tools/run_tests.py`。
