# task 框架层架构（V3）

> 适用范围：`task/framework/`。本文只讲框架层自身的职责、模块结构与契约。
> 设计理念与修改权总纲见仓库根目录 [`../../docs/01-design-philosophy.md`](../../docs/01-design-philosophy.md)；如何编写任务见 [`02-task-authoring.md`](02-task-authoring.md)；测试清单见 [`../../docs/04-testing.md`](../../docs/04-testing.md)。

---

## 1. 定位与三条边界

框架层只负责三件事：**单节点功能的定义、信息交换范式、流程调度**。

- **不碰应用层**：框架代码里没有任何 `import host` / `import chat` / 静态 `import tasks.<id>`，不读写 `settings.json` / `settings.local.json`，不认识 `zwcad`、`cad_python`、任何业务字段名、具体任务名或会话表结构。框架需要外部能力（LLM 配置、解释器路径、客户端构造、轮间外部补充消息、额外公共手册目录）时，一律通过应用层注入的 `Ports` 调用。
- **不预执行任务代码**：`discover_tasks`、`catalog`、`task_manifest`、`load_flow`/`build_workflow` 和 manifest 投影阶段**绝不 `exec`/`exec_module` 任务 Python 文件**。函数是否存在由 AST 静态检查；模块 import 推迟到运行到该步骤或槽位时惰性发生。
- **不改共享声明对象**：运行期拼默认工具、提示或回调时只构造本次运行的局部 `NodeSpec`/局部列表，绝不给 `step.agent.xxx = ...` 赋值（防止并发或二次运行被污染）。

应用层（宿主）启动时调用一次 `fw.configure_ports(...)` 注入进程默认端口，也可以在构造 `RunHandle` 时为单次运行传独立 `ports`（单次运行端口优先）。

---

## 2. 目录与模块地图

`task/framework/` 只保留以下结构（旧 `config.py`、`settings.py`、`pyenv.py`、`paths.py`、`testing.py`、`ports/` 包、`authoring/`、`store/`、`runtime/relay.py` 均已删除）：

```
task/framework/
├── __init__.py          # 轻量包说明，不 import 子模块（零副作用）
├── api.py               # 唯一公开导出大门：re-export 契约类、门面与宿主接口
├── ports.py             # Ports dataclass、configure_ports/get_ports、tool_python
├── paradigms/           # 五种封闭范式的单节点/复合步执行器
│   ├── base.py          #   Paradigm 基类与公共逻辑
│   ├── code.py          #   code：纯函数步
│   ├── agent.py         #   agent：模型 + 工具迭代步
│   ├── confirm.py       #   confirm：确定性人在环确认（无 LLM 必需）
│   ├── gated_loop.py    #   gated-loop：verifier + stop 门控迭代（code+agent 复合范式）
│   └── collab.py        #   collab：多角色互馈与闸门评分
├── runtime/
│   ├── bus.py           #   TaskData 数据总线与 needs/require 缺项检查
│   ├── context.py       #   内部私有 RunContext、EnvBase、事件发出与 context_stats/峰值归因
│   ├── console.py       #   外部子进程执行与 task_console* 事件流
│   ├── timing.py        #   timings.jsonl 计时记录
│   ├── forms.py         #   10 种表单字段类型、schema 校验、FormDraft、字面量 AST 解析、run_form
│   └── engine.py        #   StepIO 白名单门面、run_workflow 调度器、RunHandle 宿主句柄
├── llm/
│   ├── node.py          #   模型采样循环（流式思考、工具调用、预算、轮间刷新、Ports 接入）
│   ├── tool.py          #   ToolSpec、工具执行与结果回填
│   └── client.py        #   build_client/resolve_llm_config 薄转发（面向 ports）
├── contract/
│   └── record.py        #   Record / Field / Number / Integer / Choice / KEEP / ScoreCard 输出契约
└── spec/
    ├── model.py         #   Step / Workflow / AgentSpec / CollabSpec / Role 声明数据类与异常
    ├── load.py          #   steps.yaml v2 加载、五范式文件夹模板 AST 检查、槽位惰性 ref 构造
    ├── schema.py        #   键白名单（V2_STEP_KEYS / MODEL_KEYS / _KEY_SCOPE / COLLAB_KEYS）与 collab 归一
    ├── validate.py      #   工作流静态校验（needs/sees/delivers 等）
    ├── refs.py          #   槽位引用解析、本步骤文件夹边界检查、AST 导出检查、惰性 load_module
    ├── registry.py      #   纯 YAML 发现任务包（discover），失败记入 LOAD_ERRORS
    ├── describe.py      #   纯 YAML 只读清单投影（manifest / catalog），不 import 任务代码
    ├── skills.py        #   步骤内 skill/*.md 与显式 skill 名解析（不默认指向 chat 目录）
    └── forms.py         #   form.py 惰性装载与 parse_task_form_import 桥接
```

导入规则：框架内部子模块之间用**相对 import**（如 `from ..spec.model import ...`）。任务与宿主只允许通过 `framework.api` 访问公开接口。

---

## 3. 依赖注入：`Ports` 与 `EnvBase`

### 3.1 `Ports`（`framework/ports.py`）
```python
@dataclass
class Ports:
    resolve_llm_config: Callable[[str], dict] | None = None   # (scope) -> {base_url, model, api_key, ...}
    resolve_python: Callable[[str], str] | None = None        # (slot) -> python.exe 绝对路径
    client_factory: Callable[[str, float], tuple[Any, dict]] | None = None  # 测试注入假模型客户端
    inbox: Callable[[], list[str]] | None = None              # 每次模型请求前取走外部补充文本
    on_inbox_delivered: Callable[[list[str], dict], None] | None = None    # 投递确定性回执回调
    extra_skill_dirs: tuple = ()                              # 额外公共手册目录（默认空）
```
- `Ports` 只是回调容器，本身**绝不打开任何文件**。
- `io.program(argv, python_slot="槽位")` 与 `framework.api.tool_python(slot)` 都走 `resolve_python_slot`：优先 `ports.resolve_python(slot)`，空槽位/`"default"` 回退 `sys.executable`。
- `client_factory` 用于测试：返回 `(client, cfg)`，其中 `client.chat.completions.create(**kwargs)` 兼容 OpenAI 接口（测试用 `tests/support.py:ScriptedLLM`）。

### 3.2 `EnvBase` 与任务 `env`
`EnvBase` 是冻结 dataclass，仅含只读路径与通知回调：
`task_id, pkg_dir, flow_dir, session_dir, outputs_dir, uploads_dir, workdir, workdir_name, variant="", tool_dir=None, notify`。
**不含** `zwcad_bindings`、`sessions_root`。任务若声明 `env: "env.py:build_env"`，框架惰性调用 `build_env(base)` 得到任务自己的 `env` 活对象；任务可选实现 `close()`（每次运行结束 finally 调一次）以及 `park()`/`resume()`（人环检查点挂起/恢复时自动配对调用，仅当 park 成功过才 resume，异常路径也执行）。

### 3.3 三种上下文/句柄的分工（为什么废除公开 `ctx`）
- **`RunContext`**（`runtime/context.py` 内部类，不从 `api.py` 导出）：框架引擎、范式与 `llm/node.py` 内部使用，管事件 `emit/progress/plan/step`、流式思考合并、`context_stats`（`peak_prompt/peak_context/episode_*`）与 `prompt_components`（同时在新峰值落盘 `prompt_peak.jsonl` 供上下文监测归因）、`usage` 与 `signals`、检查点阻塞等待与停止旗标。禁止出现 `runner`/`zwcad`/`pending_import`/`card()`/`load_skill()`/`sessions_root`。
- **`StepIO`**（任务看到的交互门面，签名里叫 `io`）：严格公开方法白名单（多一个少一个都有测试拦截）：
  `task_dir, session_dir, outputs_dir, data_dir, require, get, put, raw, complete, decl, flow, progress, deliver, collect_products, program, console, ask, ask_form, ask_number, checkpoint, check_stop`。
  明确**移除**公开 `artifact()`（产物登记走引擎/`io.deliver`）、`pending_import` 属性；任务访问 `io._*` 私有属性会被 AST 守门测试判违规。`StepIO` 负责把 `ask/ask_form/ask_number/checkpoint` 自动包上 `env.park()`/`env.resume()`。
- **`RunHandle`**（宿主看到的运行句柄）：宿主后台线程调 `handle.run() -> {"status", "error", "data"}`，另提供 `request_stop()`、`answer_checkpoint(value, content="") -> bool`、`pending_checkpoint`（property）、`apply_form_import(parsed_values, notes=None, source_name="") -> dict`、`data_snapshot() -> dict`、`state_snapshot() -> dict`（含 `usage/context_stats/flow/signals`）。宿主绝不摸 `handle._ctx`。

---

## 4. 五种范式与调度语义

`paradigms/` 注册五种且只有五种范式：`code`、`agent`、`confirm`、`gated-loop`、`collab`（写 `llm` 直接报未注册范式）。

- **`code`**：执行本步骤 `step.py` 的 `run(io, env)`，返回 dict 并入数据总线（同时核对声明的 `delivers`）。
- **`agent`**：模型 + 工具循环。支持 `tools.py` 工具工厂、`contract.py:RECORD` 输出契约、`system.py:render_system`、`instruction.py:build`、步骤内 `skill/`、`stop.py:stop` 停机判据、`budget`/`with` 预算参数。每轮采样前检查 `Ports.inbox()`，取出外部补充文本拼成 user 消息注入对话，并回调 `Ports.on_inbox_delivered(texts, {"step": ...})` 触发应用层确定性回执。带输出契约的节点并账时**只把契约字段**写回数据总线（`sees` 的展示用副本——容器已字符串化、长串已截断——绝不回流改写原值）。`stop` / `human.ready` 判据抛异常时按未满足处理，但必须播一条 `problem` 行，不得静默。
- **`confirm`**：**确定性人在环确认，不调用 LLM**。与 `gated-loop` 内部的 `io.ask` 人环严格区分：
  - 循环（上限 50 轮防死循环）调用 `confirm.py` 的 `build_view(io, env)` 取 `prompt/options/mode/items`，先播报摘要行，再调 `io.checkpoint(prompt, mode=..., options=...)`。
  - 返回 `approve`（或 `"1"`）：结果含 `{delivers[0]: True}`，若定义 `on_approve(io, env, resp)` 则合并其返回 dict；补齐其余 `delivers` 键后返回，进入下一步。
  - 返回 `abort`：直接抛 `NotDelivered`，不写脏数据、不调用 `on_feedback`。
  - 选项 label 以编号开头（默认「1 通过」「2 不通过」「3 中止」）时，用户只回编号即选中该项：回「3」= abort，不会被当成一条修改意见再问一轮。
  - 其它值（视为 `revise` 及反馈文本）：有 `on_feedback(io, env, feedback)` 则调用它并用 `io.put` 合并返回的非空 dict 后**重新提问**；没有 `on_feedback` 则返回 `{delivers[0]: False}`（若声明第二个 `delivers` 键则把反馈写进去）收束本步。
- **`gated-loop`**：判别门控迭代（本质是 `code`+`agent` 复合范式）。`budget.episodes >= 2` 强制（加载模板检查与范式校验双重把关），配 `verifier.py`（`verify(io, env) -> dict` 刷新事实）与 `stop.py`（`stop(io, env) -> bool`）。`with.refresh_every: round` 表示每轮工具往返之间也调 `verify` 刷新事实并差分播报，缺省 `episode` 表示每个 episode 前刷新。判别干净通过后可调用 `deliver` 槽位交付产物。可选声明 `with.human` 人环门（默认关/跳过）：开启后由 `run_agent_step` 在 episode 边界（`refresh` 后）直接执行 `deliver` → `io.checkpoint` → 接受时 `on_accept` 收束（0 模型调用、不重复交付），自然语言回复写入 `feedback_key` 并注入下一轮 `instruction` 唤醒模型；任务无需把问人做成模型工具，也无需在 flow 中拼接额外 `confirm` 步骤。门把话交给模型的两种轮（人的自然语言意见、`deliver` 返回 `{"error": ...}`）都不被当轮 `stop` 判据收束、也允许模型不交字段：意见轮里模型纯正文作答即为应答（不催工具，答复随下次提问展示给人）；报错轮把错误原话拼在该轮 `instruction` 开头，补齐后下一轮门重新交付并问人。没有门的干净收束路径下 `deliver` 报错则步骤 `failed`，error dict 绝不并账。
- **`collab`**：多角色互馈复合步。`collab.roles` 声明各角色 `name/system`（或本文件夹内 `system_file`）、`submit` 提交字段映射、`tools` 等；每轮各角色运行并提交结果，`gate(payload)` 闸门卡片打分（比较硬约束与分数指标），`max_no_improvement` 或 `stop(state)` 触发停机，选出最佳方案。

### 异常与终态优先级
- `TaskStopped`（人点停止）：抛到 `RunHandle.run()`，返回 `status="stopped"`，不重试、不被 `default`/`optional` 吞。
- `NotDelivered`（`confirm` 里人决定不交付）：抛到 `RunHandle.run()`，返回 `status="not_delivered"`，同样**不被 retry/default/optional 吸收**，不覆盖已有好产物，`env.close()` 照常执行。
- 其它未捕获异常：`RunHandle.run()` 返回 `status="failed"`（`LLMUnavailable` 在无 `default` 且非 `optional` 时冒泡；`StepInputMissing` 冒泡）。
- 终态事件（`task_done` / `task_error`）**由应用层宿主发出**，`RunHandle` 不重复发，避免前端收到两条终态。宿主发终态前先 `TaskEventLog.flush()` 落盘，保证刷新后历史完整。

---

## 5. 表单与 `FormDraft` 信息交换机制

1. `run_form(io, form=None, base=None, prompt="")`：装载任务 `form.py`（或显式 form 模块），调用 `schema(base)` 并经 `validate_form_schema` 校验，然后发起 `io.checkpoint(..., mode="form", form_schema=schema, base_values=base)`。
2. 检查点发出时带框架唯一字符串 `checkpoint_id`（宿主会另加自增数值 `cp_id` 供前端用）。框架为每个打开的 form 检查点创建独立 **`FormDraft`**：
   - 初始 `values` = 各字段 `default` 与 `base_values` 合并（字段值优先）；`base_values` 中**不在 schema 字段 key 集合里的键**放入 `extras` 保留。
   - 宿主收到导入文件后调用 `fw.parse_task_form_import(task_entry, filename, text)`（任务 `form.py` 的 `parse_import(text, filename)` 或回退框架 `parse_literal_assignments`）→ 再调 `RunHandle.apply_form_import(...)`。
   - `apply_form_import` 只作用于当前打开的草稿：非空导入值覆盖草稿 `values` 同名字段、表单外键进 `extras`，返回 `{ok, patch, values, notes}` 并广播事件 `form_draft`（字段 `checkpoint_id, values, notes`），让挂着的前端表单实时回填。
3. 用户提交表单应答（`answer_checkpoint(value)`，`value` 为 dict）时：框架合并 `最终值 = (草稿 extras 键) ⊕ (用户提交的表单字段键)`（**屏幕上的表单值优先于草稿，extras 不丢**），经 `validate_form_values` 校验（必填、数值范围、选项合法性、隐藏字段跳过等）。校验不通过则返回错误信息且**检查点保持打开**，不会把任务 worker 搞崩。返回给任务的 `checkpoint` 结果形状为 `{"value": ..., "content": ...}`。

---

## 6. 事件协议与历史回放

框架与宿主产出的任务事件类型封闭集合（共 19 个）：
`task_start`（宿主发）、`task_plan`、`task_step`、`task_progress`（`kind` 严格七类 `step/round/tool/problem/human/output/note`，非法归 `note`）、`task_artifact`（宿主补 `url/step/step_label/size_bytes` 并处理重名时间戳）、`task_card`、`task_reasoning`（`content/round/done/channel`）、`task_usage`（`usage` 含 `prompt/completion/calls/last_prompt/last_completion`）、`task_data`、`task_timing`、`checkpoint`（含 `checkpoint_id/mode/prompt/options/form_schema/values` 等，宿主补 `cp_id/step`）、`form_draft`、`checkpoint_resolved`、`task_console_begin`、`task_console`（注意不是 `task_console_line`）、`task_console_end`、`task_abort`（宿主发）、`task_done`（`status ∈ done/stopped/not_delivered`）、`task_error`（`status="failed"`）。

这些事件由应用层 `TaskEventLog` 原样追加写入会话目录 `events.jsonl`（连续未 `done` 的同 `channel`/`round` `task_reasoning` 先合并再落盘，减少文件碎片）。前端刷新或重启后拉取完整 `events` 重放到同一事件处理函数即可恢复全部详细过程。
