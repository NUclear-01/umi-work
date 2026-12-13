# 11 · alpha 架构

> 本文写落地之后的真实状态：目录长什么样、每个声明谁在读、运行期机制怎么咬合。
> 规则与守则看 `docs/00`，声明面写法看 `docs/09`，任务 ABI 看 `docs/15`。

---

## 0 一句话架构

```
flow.yaml 声明"几步、每步吃什么 / 产什么 / 问人什么"
      ↓ 框架按声明驱动，只认契约不认业务
step.py 实现"这一步怎么做"（code 步） / prompt+skill+tool 实现"模型怎么做"（agent 步）
      ↓ 判据与决策是纯函数，能脱离 CAD 单测
domain/ 判"什么算合格"      runtime/ 管"进程、文件、事件"
      ↓ 工具链是黑盒，运行期扁平铺进会话目录
toolchain/ 几何与图纸（冻结，不参与重构）
```

四条边界、单向依赖、唯一组装点，合起来就是"改一处能静态圈出影响面"。

---

## 1 目录

```
umi-work/
├── app_main.py server.py action_agent.py tools.py llm_config.py   # 应用层
├── agent_api.py agent_mcp.py        # 外部 agent 接入层（HTTP + MCP）
├── memory_store.py mcp_tools.py zwcad_bridge.py zwcad_mcp_server.py
├── static/                          # 单页前端（按 plan/artifact/checkpoint 渲染）
├── devtools/
│   ├── new_task.py                  # 脚手架：生成一个能跑的新任务
│   ├── lint_names.py                # AST 自查：未定义名 / 断掉的相对引用 / 错的属性
│   ├── verify_task.py               # 一条命令查声明面 + 依赖闭合 + 门面 lint
│   ├── stub_inventory.py            # 桩清单（docs/stub-inventory.json）
│   ├── frontend_inventory.py        # 前端清单（docs/static-inventory.json）
│   ├── frontend_slice.py            # 抽 [X-BEGIN] 段 + 假 DOM + node 跑断言
│   └── agent_probe.py               # 外部 agent 接入层只读自检
├── framework/                       # 框架（机制）：不认识任何具体任务
│   ├── kernel/                      # spec engine data agent flow_yaml flow_schema console
│   │                                # refs skills collab env facade
│   ├── contract.py llm_node.py context.py timing.py
│   ├── registry.py                  # 任务自动发现：tasks/<包>/task.yaml → registry.TASKS
│   ├── settings.py pyenv.py describe.py testing.py paths.py api.py
├── tasks/                           # 只放任务包
│   ├── demo_hello_gate/             # 示例①：迭代范式（也是照抄的模板，前端点得到）
│   ├── demo_budget_split/           # 示例②：表单 / 人在环三种问法 / 容错三件套 / 外部脚本
│   └── demo_panel_review/           # 示例③：collab 评审团 + variants（两族零使用者特性）
├── tests/                           # 63 个测试文件，零网络；夹具在 tests/fixtures/
└── docs/                            # 文档 + 两份生成的清单
```

**依赖单向**：`tasks/*` → `framework/*`，反向一律不许（`framework/registry.py` 里的
动态 import 是发现机制，不是依赖）。钉住它们的是
`tests/test_layering.py::test_framework_does_not_import_tasks` 与
`::test_tasks_does_not_import_the_app_layer`。

## 2 任务包

| 任务 | 步数 | 迭代在哪 | 用途 |
|---|---|---|---|
| `demo_hello_gate` | 3 | 第 2 步 `type: agent`（`episodes`+`refresh`+`stop_when`+`progress`） | 示例/模板：前端点得到，照抄这一份就是新任务 |
| `demo_budget_split` | 6 | 第 4 步 `type: agent`（人在环三种问法，`episodes: 1`） | 示例：表单、`retry`/`default`/`optional`、`io.program`、`io.collect_products` |
| `demo_panel_review` | 3 | 第 2 步 `type: collab`（3 角色 × ≤3 轮 + 闸门 + 停机判据） | 示例：`collab` 全家 + `variants`（严 / 松两个口径条目） |

多任务共存由 `framework/registry.py::discover()` 扫 `tasks/<包>/task.yaml` 完成；
一个包加载失败只进 `registry.LOAD_ERRORS`，不影响别的任务启动。

守门：`flow/<数字>_*/` 必须与 `flow.yaml` 声明的 folder **一一对应**
（agent 步不许有 `step.py`），`toolchain/`、`data/`
也只许挂在声明过的步骤下面。
装配器按目录扫、不看 yaml，所以多出来的目录会被静默装进工作目录。

**两个 `tool` 不要搞混**：

| 目录 | 归谁 | 干什么 | 参与装配吗 |
|---|---|---|---|
| `flow/<step>/tool/` | **F 层本步代码** | agent 步的工具工厂 `make_tools(data, env, io)`、`stop_when` 判据 | ❌ |
| `flow/{_shared,<step>}/toolchain/` | 工程脚本 | 几何 / 出图 / 读 DXF，**黑盒** | ✅ |

---

## 4 四层与单向依赖

| 层 | 目录 | 只写什么 | 谁能改 | 频率 |
|---|---|---|---|---|
| **F** 流程 | `flow/flow.yaml` + `flow/N_x/step.py` | 顺序、依赖、问人时机、产物 | 任务作者 | 高 |
| **A** 动作 | `flow/N_x/tool/` | 本步怎么做：解析、校验、调脚本、出图 | 脚本工程师 | 中高 |
| **D** 领域 | `domain/` | 什么算合格、候选怎么排、口径数值 | 领域专家 + 架构师 | 中 |
| **R** 机制 | `runtime/` | 子进程、管道、JSON、落盘、事件 | 平台 | 低 |
| — 工程脚本 | `toolchain/` | 几何与图纸，**自足**，只在 worker 里按 cwd 跑 | CAD 工程师 | 冻结 |

```
flow/step.py ──► domain/（纯函数）
      │
      ├───────► runtime/（跑脚本、落盘、播报）
      │
      └───────► kernel/（Step / Workflow / ask / progress）

runtime/ ──► domain.model（只许数据类型，不许调判据）
runtime/worker_main.py ──► domain + toolchain（**唯一跨层组装点**）
domain/ ──► 标准库          toolchain/ ──► 不 import 项目内任何模块
```

### 框架提供的四条机制

| 机制 | 内容 | 位置 |
|---|---|---|
| `Step.sees` | 模型上下文与数据依赖解耦 | `kernel/agent.py`、`kernel/spec.py` |
| `AgentSpec.episodes` | 一步跑 N 轮，每轮重算指令与 `base_state` | `kernel/agent.py` |
| `AgentSpec.timeout` / `episode_timeout` / `deadline` | 请求与整步的时间预算 | `kernel/spec.py`、`llm_node` |
| `stop_when` / `refresh` / `teardown` | 确定性停止、轮次刷新、流程收尾 | `kernel/agent.py`、`kernel/spec.py` |

只读工具子集还没做：现在靠 `domain/routing.MUTATING` 在工具表里人工筛。

### 五个"每次提交都要能回答"的问题

| # | 问题 | 合格线 | 守门测试 |
|---|---|---|---|
| 1 | 改一个判据阈值，动几个文件？ | 1（`domain/tables.py`） | `test_layering` + 代码审查 |
| 2 | 改步骤顺序或产物名，动几个文件？ | 1（`flow.yaml`） | `test_flow_yaml_lint`、`devtools/verify_task.py` |
| 3 | 换模型 / 改提示词，要不要碰工具链？ | 不要 | 代码审查 |
| 4 | 新人 10 分钟能否说出"几步、谁做、产什么"？ | 能 | 直接读 `flow.yaml`（它就是那张表） |
| 5 | 一次 LLM 步的完整输入能否不跑 CAD 被断言？ | 能 | 部分：`tests/test_flow_schema.py`（`sees ⊇ needs` 的校验） |

第 5 条是这套骨架存在的理由：**核心资产是"专家知识 → 模型稳定执行"，它唯一可回归的界面就是那次请求。**

---

## 5 `flow.yaml` 的声明面

### 5.1 全字段（含"谁在读它"）

| 键 | 含义 | 谁读 | 备注 |
|---|---|---|---|
| `name` | 步骤名 | 框架（事件归属）、前端（步骤条）、`TaskData`（键归因） | **定了不许改** |
| `type` | `code` / `agent`（`llm` 同义）/ `collab` | 引擎分派 | 只有 `code` 步能写 `console: true` |
| `folder` | 凭依文件夹 | `flow_yaml` | 里面找 `step.py` / `prompt.py` / `system.py` / `instruction.py` / `skill/` / `tool/` |
| `needs` | 数据依赖：读哪些键 | 引擎（缺键点名"该由谁产出"） | 只是**数据**契约 |
| `sees` | 模型上下文：模型看哪些键 | `kernel/agent.py` | 缺省 = `needs`；必须是 `needs` 的超集（自己 delivers 的除外） |
| `delivers` | 往总线上写哪些键 | `TaskData`、下游 `needs` | **数据键**，不是文件 |
| `deliverables` | `[{file,label,optional}]` | 引擎登记 + 核对；前端右栏 | **文件**，唯一声明处 |
| `console` | 这一步会跑硬编码程序 | 前端给"命令行"入口 | 配合 `note` |
| `note` | 一句话锚点 | 引擎 | **只对 `console` 步播** |
| `retry` / `optional` / `default` | 失败策略 | 引擎 | 写在声明里，不藏在代码里 |
| `contract` | agent 步的输出契约 | `refs.resolve_attr` | 写在 YAML 里就是路径字符串 |
| `system` | 动态 system 的引用 | `flow_yaml` | 省略时自动发现 `<folder>/system.py:render_system`；`skill/*.md` 第一份内联、其余按需 `load_skill` |
| `stop_when` | 确定性停止判据 | `kernel/agent.py` | 形如 `5_iterate/tool/stop.py:verdict_clean` |
| `refresh` | 轮次刷新钩子 | `kernel/agent.py` | `refresh(io, env) -> dict`，返回值并进运行态；只对 agent 步合法。**没有它，`episodes` 就是拿同一份上下文重问一遍**。同文件可再写 `note(io, env, before, after) -> str`（自动发现、不是键）：`refresh_every: round` 时它决定插进对话的那张"事实卡"怎么说人话 |
| `teardown`（**顶层**） | 流程级收尾钩子 | `spec.Workflow.run` 的 `finally` | `cleanup(env)`；失败与中止也必调 |
| `model` | 模型参数 | `flow_yaml._agent_spec` | 子键：`name` `scope` `temperature` `max_tokens` `max_rounds` `max_attempts` `episodes` `refresh_every` `timeout` `stream` `writes` `heartbeat` `episode_timeout` `deadline` `progress` `nudge_after`；**未知键直接报错** |
| `collab` | 多模型协作步 | `flow_yaml` | `rounds` / `max_no_improvement` / `gate` / `stop` / `instruction` / `roles[]` / `submit` 等。循环形状只有一种（每轮每角色各发言一次），`rounds: 1` 就是"每人只说一次"的流水线 |

`prompt.py` / `prompt.md` / `instruction.py` / `skill/*.md` / `tool/*.py` **不是 yaml 键**：
放在 `folder` 里就自动生效。

### 5.2 五个最容易搞混的点

**① `needs` 与 `sees` 不是一回事。**
`needs` 回答"这一步要读什么数据"，`sees` 回答"模型要看见什么"。写 `needs: [verdict]` +
`sees: [verdict, state, judge, names]` —— 模型既知道数据依赖只有一个键，又能看见当前参数与口径。
不要靠把 `needs` 写胖来绕过（那会污染数据契约）。

**② `delivers` 与 `deliverables` 不是一回事。**

| | 进哪 | 谁用 | 例 |
|---|---|---|---|
| `delivers: [target]` | `TaskData`（内存 / 事件） | 下游步骤的 `needs` | 第 2 步 `needs: [target]` |
| `deliverables: [{file: report.txt}]` | `outputs/` 目录 + 前端右栏 | 引擎核对 + 用户下载 | `io.deliver("report.txt")` |

只写了 `delivers`、代码里却 `io.deliver("report.txt")` ⇒ 当场抛"本步没有在
`flow.yaml` 里声明任何产物"。

**③ 非 `optional` 的产物是承诺。**

```python
# kernel/engine.py:_register_deliverables
if fn in delivered or d.get("optional"): continue
path = Path(out_dir) / fn
if path.is_file(): io.artifact(fn, label=...)
else: raise StepFailed(f"「{step.name}」声明的交付物没有生成：{fn}")
```

- **非 optional** ＝ "这一步必然产出它"，框架会核对，缺了整步失败；
- **optional** ＝ "有时才有"（重导 / 重出一版），只认代码里的 `io.deliver()`，框架不自动登记
  ——否则上一版还躺在 `outputs/` 里时，会被记成"这一步又产出了一版"。

**④ 代码里不许有第二份清单。**
产物名单只有一个来源。步骤代码要拿本步产物，统一这样写：

```python
def declared_products(io) -> list[dict]:
    """本步 flow.yaml 声明的产物（顺序即声明顺序）。这是唯一清单来源。"""
    return [dict(d) for d in (getattr(io.decl(), "deliverables", ()) or ())]
```

于是"给某一步多声明一个产物"= **改 yaml 一行**：跳过门的判据、复用的拷贝清单、worker 的
`require`、右栏、自检全部跟着变。

**⑤ tab 缩进 = 任务启动即失败。**
YAML 不接受 tab。失败形态很阴：`flow.yaml` 解析不出来时 `LOAD_ERRORS` 仍可能是空的
（workflow 是 callable，加载期不解析），前端只是"这个任务跑不起来"。
`test_flow_yaml_lint` 扫 tab 与必填键，就是为这个。

---

## 6 运行期机制（`runtime/`）

### 6.1 运行期环境 `env`

框架在 `load_flow` 之前算好 `EnvBase`（路径/名字 + `notify` / `zwcad_bindings`）并建好工作目录，
再调任务可选的 `env: env.py:build_env`：

```python
base = build_base(ctx, task_id=..., pkg_dir=..., flow_dir=..., workdir_name=...)
ensure_workdir(base)
env  = build_env(base) if env_fn else base
wf   = load_flow(FLOW_DIR, env=env)
```

`env` 上只有"这一次运行"的东西：`worker`、`console`、`last_verdict` / `last_state` /
`trial_log`、`issued`。**没有模块级可变状态**（并发两个会话会互相踩）。

### 6.2 worker：为什么必须独立进程

工具链会 `from input_data import *`、`chdir`、起 `multiprocessing.Pool`。跑在宿主进程里会：

- 污染 `sys.path`（`input_data.py` 遮蔽同名模块）；
- 把 `chdir` 带到宿主，后续所有相对路径错位；
- 崩一次带走整个后端。

所以：**line-JSON 协议**，一行请求一行回复，脚本的 `stdout` 走 `op=line` 流式回传。

```
{"id": 7, "op": "call", "tool": "某个工具名", "args": {...}, "state": {...}}   ← 一行请求
{"op": "line", "script": "某个脚本.py", "lines": ["…"]}                       ← 脚本输出（流式，不进对话）
{"id": 7, "ok": true, "result": {...}}                                           ← 一行回复
{"id": 8, "ok": false, "error": "…"}                                             ← 异常也是回复，子进程不许死
```

三条硬约束：

1. worker 的 `sys.path` 里**绝不能有会话工作目录**；
2. worker 自己的日志（`[worker]` 开头的行）只进 `on_log`，不进行命令行面板；
   脚本 `print` 的每一行进面板，**空行也照发**（工具拿 `print("\n")` 分段）；
3. 取消要 **`taskkill /F /T` → 校验 → `p.kill()`** 三级，因为 `p.kill()` 只杀直接子进程。

### 6.3 Job Object：子进程与后端共生

`p.kill()` 杀父不杀子；`taskkill /T` 依赖权限（受限账户会 `Access denied`）；后端被强杀时
根本来不及调用。所以每建一个 worker 就登记进**作业对象**（`KILL_ON_JOB_CLOSE`）：
后端一退（正常 / 崩溃 / `taskkill /F`），worker 与它拉起的子进程全灭。

**收益不只是整洁**：Windows 上"删不掉会话目录"的根因就是 worker 的 cwd 还开在里面。
另有 EOF 路径：worker 主循环读 stdin，父进程一死管道 EOF，worker 自己退并带走孙进程。

### 6.4 命令行面板

- 一条事件一行，**不缓冲**（攒 40 行再发，前端看着像卡死）；
- **空行保留**：判据是"面板里看到的行 = 程序打的行"，只丢"开张之前"的前导空行。
  三条通道都要放行：`runtime/worker.py::_pump_stderr`、`runtime/worker_main.py` 的
  逐行转发、`framework/kernel/console.py::Console.write`；
- **工具抛异常时，面板里要有 traceback**：`worker_main._handle` 除了把 error 回给
  主进程/模型，还 `notify` 一条 `[error] 工具(入参摘要) → 异常` ＋ traceback 末 6 行。
  两份都要有：`Worker.call` 只回 error 字符串，traceback 烂在子进程里；
- 同一个 callable 同时挂 `on_console` 与 `on_log` 时按**值**去重（不是按 `id`——
  绑定方法每次都是新对象）；
- 归属由框架的 `ctx.flow` 决定，脚本自己不知道自己在第几步。

### 6.5 长跑的三个配套

| 配套 | 在哪 | 为什么 |
|---|---|---|
| `console: true` + `note` | `flow.yaml` | 前端有实时面板，人不会以为卡死 |
| `timeout: 600.0` | `model:` | 全断面校核几十秒是正常值，默认 120s 会误杀 |
| `work.pause(env)` | 每次问人之前 | 人可能停很久；worker 的 cwd 开着，会话目录就删不掉 |

### 6.6 工具输出的数值归一

工具链会写出 `x=31555.0` 这种**整数却带小数点**的标注，`int("31555.0")` 直接崩。
处理原则：**工具链冻结，事后归一**——在 worker 回传前改写整数值的 `x=` 标注。
不改工具，也不改判据。

---

## 7 工具链

### 7.1 为什么必须扁平

工具链脚本全靠**裸模块名 + cwd 相对文件**：

```python
from some_module import ...          # 没有包前缀
some_lib.readfile('TEMPLATE.dxf')    # 相对 cwd
```

它们必须在**同一个目录**里、`cwd` 指向那里。所以"按步骤分目录"只能服务**人找东西**，
运行时必须铺平。

### 7.2 目录约定

```
flow/_shared/toolchain/    被 ≥2 个入口用到的库
flow/_shared/data/         样例（模板图跟用到它的那一步走）
flow/<step>/toolchain/     只服务这一步的脚本
flow/<step>/data/          只这一步用的模板
flow/<step>/tool/          ❌ 不参与装配：那是 agent 步的工具工厂
```

### 7.3 装配规则（`flow/_shared/assemble.py`）

| 规则 | 内容 |
|---|---|
| 源 | `_shared/{toolchain,data}` + **每个步骤**的 `toolchain/`、`data/`（不看 yaml，避免两处真值） |
| 重名 | **直接报错**（分层不许悄悄改变运行内容）；报错信息列出两边路径 |
| 覆盖 | `.py` 每次都拷（工具改动要生效）；大文件（dxf/pkl）已存在就跳过 |
| 永远跳过 | `input_data.py`（会话目录那份是**本会话的输入**，不能被样例顶掉）、`__pycache__` |
| 触发 | 第 1 步建工作目录时装配一次；重跑时只重拷 `.py`，大模板不重复拷 |

### 7.4 指纹测试：工具链是黑盒

把"装配出来的清单"与上游源目录逐个比字节，另要断言"装配后解析得动、键够"
与"磁盘上有不算数，必须进版本库"。
它的存在价值：**"是工具的问题还是我们的问题"永远说得清**。

配套纪律：工具链**不许改**；需要改行为的，改我们自己的层
（装配时跳过、注入并行预算）。
确实要改上游脚本，就登记 `file / our_sha256 / why / evidence`。

---

## 8 前端联动（不用改前端，靠事件对齐）

| 事件 / 数据 | 来源 | 前端表现 |
|---|---|---|
| `task_plan` / `task_step` | `Workflow.plan`（由 `flow.yaml` 生成） | 步骤条：几段、每段叫什么（**流程几步就几段**） |
| `task_artifact` | 引擎按 `deliverables` 登记 | 右栏下载项：文件名 + `label` |
| `task_console`（begin/line/end） | `framework/kernel/console.py`（任务调 `io.console()`） | 命令行面板（一条一行、可折叠、按步归属） |
| `checkpoint` | `io.checkpoint` / `io.ask` | 人在环提问与选项 |
| `task_progress` | `io.progress(text, kind)` | 过程流里的进度行，按 `kind` 归类 |
| `task_timing` | `framework/timing.py`（框架采集，`kind` 区分 step/llm/…） | 每步耗时；任务侧一行不写。同一份数据**另落 `<会话>/timings.jsonl`**（工具条目带 `args_chars`/`out_chars`） |

表单侧：

- `form.py` 用 `multi_guide` 发多页（示例见 `tasks/demo_budget_split/form.py`）；
- 字段口径写在任务自己的 `form.py` 里，它只做"页 → 字段 key"的编排；
- 导入走 `ast.parse`：**只解析不 `exec`**；

细节见 `docs/08`。

---

## 9 迭代契约（agent 步）

| 声明 | 语义 | 到点怎么办 |
|---|---|---|
| `episodes` | 一步最多跑几轮 | 用尽且未收敛：最后一个 episode 才带已有结论收束、交人 |
| `refresh` | 每轮开始前重算"该给模型看的事实" | 返回值并进运行态 |
| `refresh_every: round` | 每次工具往返之后再刷一次，并把"变了什么"插成一条用户消息 | 一个字都没变就不插；钩子坏了播一行 ⚠️，这一轮当没事实 |
| `stop_when` | 确定性停止判据 | 开轮之前也判；成立就收束，不再问模型 |
| `heartbeat: 15` | 生成期间每 N 秒播一条 `✍️ …生成中 42s｜思考 8123 字` | 只播，不影响执行 |
| `episode_timeout` / `deadline` | 单轮 / 整步的时间预算（绝对时刻取更早者） | **掐断这次生成**；单轮超时＝结束这一轮，刷新事实后继续；整步到点才收束。超时**不是任务失败** |
| `progress: [工具名…]` | 声明"哪些工具算提交新事实" | 空转轮次被统计并播出来，提醒直接塞进对话 |
| `nudge_after` | 连着几轮只读不交卷就提醒 | `-1`=框架默认（`llm_node.NUDGE_AFTER`），`0`=关掉；空转提醒发生在**它所在的那个 episode 内** |
| `max_rounds` | 一轮内允许几次"请求→工具"往返 | 用尽单独出口：`NodeResult(exhausted=True)`，刷新事实后进下一个 episode，不判死整步 |

外加**每轮小结**（`📊 「步骤名」第 N 轮｜用时｜思考字数｜工具清单｜提交新事实几次`）：
没有它，"模型在干活"和"模型在空转"在界面上长得一模一样。

三条判断：

1. **别拿 `max_tokens` 当刹车**。思考型模型砍输出预算 = 思考没吐完就截断 = 触发
   "重问 + 预算翻倍"，反而更慢。刹车要用时间预算和轮次上限。
2. **"读过资料"不算进展**。进展必须由任务声明（`progress:`），框架不猜。
3. **超时与预算用尽不该判死整步**。迭代型任务的常识是"能改多少算多少"。

守门：`tests/test_iteration_budget.py`、`tests/test_episode_timeout.py`。

---

## 10 工具参数面

`ToolDecl` 的 `description` 只说"能干什么"，`properties` 才是模型能看见的用法说明。
参数表是空的 `{}` 等于明说"这个工具不收参数"——模型继续读资料是正确行为。

规矩（静态扫 worker 源码做**双向**对照）：

1. **工具有参数就必须声明**，且参数表由契约生成（`domain/fields.py:tool_schema()`），
   `domain/tools.py` 只引用——手写的那一份在字段一改之后就是假说明书。
2. **反向也要守**：声明了而实现不读的是"幻影参数"，模型照着写却被无声丢掉。
3. **名不副实的工具比没有工具更坏**：`_TOOLS` 里不许出现"A 动词转发到 B 实现"；
   声明表与协议表必须互相闭合；空壳工具的名字不许出现在手册与指令里。
4. 遇到"模型只读不交卷"，**先查工具表，再查提示词**。

---

## 12 数据资产与指纹

工具链里的**数据文件与 `.py` 同等重要**：模板这类文件是运行期按路径读的，
没有脚本 import 它。所以：

- 上游目录里的所有文件都参与字节级对照，豁免必须写得出"确实不需要"的依据；
- 工具链里每个文件都必须在版本库里（`git ls-files` 逐个点名）；
- 数据资产缺失**必须响**：往 stderr 打一行警告，而不是只在交付文件里留证词；
- `.gitignore` 不许吞掉源资产。判断一条 ignore 是否越界，问一句：
  **新克隆之后，这一步还跑得起来吗？**

---

## 13 桩清单

任务的 `domain/`、`runtime/` 与框架的抽象接口里可能出现
`raise NotImplementedError("TODO(fill)…")` 的桩，**形与签名都是真的**——照着调，
要到那一行才炸。

清单是生成的：`docs/stub-inventory.json`（`python devtools/stub_inventory.py` 重跑，
`--check` 查过期，`--md` 出表）。当前读数：`todo_fill=0`、`abstract=2`、
**被活代码调用=0**、文字提及=0。

`tests/test_stub_inventory.py` 四条闸：清单不许过期、空壳不许被真路径调到、
每条桩必须写清真身在哪（裸 `TODO(fill)` 不许多）、文档引用的数字必须等于清单。

调用点必须用 AST 判："是 `ast.Call` **且**那个文件与本桩模块有 import 关系（或同包）"。
纯文本搜会把同名不同物、Protocol 的同名定义、注释里的提及全算成"有人在调空壳"。

---

## 14 注意事项（按"会咬人"排序）

1. **先用 `sees` 修可见性，不要把 `needs` 写胖。**
2. **`delivers` 与 `deliverables` 各写各的。** 只写一个，另一边会静默缺失或当场报错。
3. **非 `optional` 的产物是承诺**，别为了"先跑通"把它标成 optional。
4. **`optional: true` 的文件，代码必须自己 `io.deliver()`**，框架不自动登记。
5. **别在代码里写第二份清单**，用 `declared_products(io)`。
6. **YAML 不许 tab**。失败形态是"任务启动不了但 `LOAD_ERRORS` 为空"。
7. **`flow.yaml` 的键是白名单**（顶层、每一步、`model:` 子键）。拼错的 `defualt:`
   不会静默失效，而是当场报错。
8. **工具链必须扁平运行**：分层只服务人的阅读。
9. **`input_data.py` 永不装配**：被样例顶掉就等于换了本会话的输入。
10. **worker 的 `sys.path` 不许有工作目录。**
11. **长跑要有 `console: true` + 显式 `timeout`。**
12. **问人之前先收回常驻资源**（声明 `park:`，代码里 `with io.parked() as stay:`）：
    worker 的 cwd 开在会话目录里。
13. **杀进程要三级**：`taskkill /F /T` → 校验 → `p.kill()`。
14. **失败要抛，不要 `return False`**：框架会把"返回假"记成"任务完成"。
15. **判进程活着，Windows 上禁用 `os.kill(pid, 0)`**（它会直接把目标杀掉）。
    用 ctypes 走 `OpenProcess` + `GetExitCodeProcess` 时必须写全签名和权限：
    不写 `restype` 会把 64 位句柄截断、只给 `SYNCHRONIZE` 会让 `GetExitCodeProcess` 失败，
    两种翻车都表现为**探测恒假**。判活函数自己要有守卫。
16. **worker 随服务退出靠 stdin EOF**。改 worker 主循环时别把 EOF 当"暂时没输入"吞掉。
17. **数值一律当"整数带小数点"处理**：`x=31555.0` 会在 `int()` 处崩。
18. **复用旧会话要按声明判齐**：老会话少一张图是常态，"全部跳过"必须要求声明产物全在。
19. **不要跨越任务包 import**：每个任务包自足；要共用就提到框架或复制。
20. **临时脚本还原文件要用 `write_bytes` / `git checkout`**：Windows 上 `write_text`
    默认把 `\n` 翻成 `\r\n`，内容一样但整文件显示已改。自查口径：
    `git diff -w --ignore-cr-at-eol` 为空 ＝ 只有行尾变了。
21. **别急着加机制**：没有真实长迭代驱动，不要加 `episodes` 之外的轮次控制。

---

## 15 文档索引

| 文档 | 内容 |
|---|---|
| `00-architecture.md` | 四条边界、依赖方向、可测指标 |
| `06-decisions.md` | 设计约束与取舍 |
| `08-frontend-parity.md` | 前端事件与控件对照 |
| `09-new-task.md` | 新建任务的最短路径 |
| `13-agent-api.md` | 外部 agent 接入（HTTP + MCP） |
| `14-next-work.md` | 未完工作与读数 |
| `15-task-abi.md` | 任务 ABI |
| `stub-inventory.json` / `static-inventory.json` | 生成的清单，不要手改 |

## 16 还没做完的

1. 把 `domain/`、`runtime/` 里那批 `TODO(fill)` 桩逐条填实：一次一条、可证等价
   （同输入逐字段比对，等价才换调用点；不等价就停下来要领域口径）。比对脚本与结果留在 `tests/`。
2. 只读工具子集：按步过滤工具表，现在靠 `domain/routing.MUTATING` 人工筛。
3. 设置界面缺解释器路由：`framework/pyenv.py` 的 `state(槽位) / candidates() / probe(路径, 槽位)`
   是给设置界面用的（候选列表、"测试"按钮），`server.py` 里没有对应路由，
   前端也没有那块面板 ⇒ 现在换 CAD 解释器只能手改 `settings.json` 的 `python_occ`。
   槽位已经做成可命名的（`pythons: {槽位: 路径}` + `tool_python("槽位")`，`state()` 会回
   `slots` / `env_var`），所以那块面板要做的是**一张槽位表**，不是当年那一个输入框。
4. 工具链脚本在缺文件的目录里可能永挂：工程脚本在缺文件的
   目录里会停在半路不动，怀疑脚本在等 stdin。正常会话里能跑完，所以只记账不改动。
   要修就先给 worker 的等待加超时 + `stdin=DEVNULL`，再用一个故意缺文件的目录复现。
