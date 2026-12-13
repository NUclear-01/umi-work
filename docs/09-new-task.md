# 09 · 新建一个任务（不改框架）

**在 `tasks/<你的任务>/` 里放两个文件就够了**：`task.yaml` + `flow/flow.yaml`。
框架侧零改动 —— `framework/registry.py::discover()` 扫到 `task.yaml` 就把任务注册进
`registry.TASKS`，前端任务列表立刻出现；`flow.yaml` 由 `framework/kernel/flow_yaml.py`
解析成可跑的 `Workflow`。**没有一行 Python 注册代码要写。**

可执行的模板：`tasks/demo_hello_gate/`（不带 `_` 前缀 ⇒ **前端任务列表里点得到**：
照着它复制一份、改掉目录名与 steps，就是你的新任务）。
要**表单 + 人在环 + 容错**那一头的样板：`tasks/demo_budget_split/`（六步：`multi_guide`
分页表单、`checkpoint/ask_number/ask_form` 三种问法、`retry`/`default`/`optional` 各占一步、
`io.program` 跑外部脚本、`io.collect_products` 按声明收产物）。
要**多模型协作 + 变体**的样板：`tasks/demo_panel_review/`（`type: collab` 三角色 + 确定性
闸门 + 停机判据；`variants` 让同一条流程跑严 / 松两套口径）。
脚手架：`python devtools/new_task.py <id> "<中文名>" --steps a,b,c --agent b`。
注册契约本身的验收：`python tests/test_registry.py`。

## 最小骨架

```
tasks/exam_task/
  task.yaml                    注册声明：id / name / flow / workdir / form / tags / env
  env.py                       可选：运行期活对象，导出 build_env(base)
  form.py                      可选：参数表单（task.yaml 的 form: 指它）
  flow/
    flow.yaml                  流程（唯一的"顺序"声明处）
    1_read/step.py             code 步：def run(io, env)
    2_decide/                  agent 步（下面这些全部靠"文件名约定"自动发现）
      contract.py              输出契约：RECORD = Record(...)        ← 用 yaml 的 contract: 指它
      prompt.py                静态任务书：PROMPT = "…"（或 PROMPT.md）
      system.py                动态 system：def render_system(data)  ← 也可用 yaml 的 system: 指别处
      instruction.py           每轮指令：def build(data)
      skill/*.md               作业手册（第一份内联，其余按需 load_skill）
      tool/*.py                给模型的工具：def make_tools(data, env, io) 或 TOOLS = [...]
    3_finish/step.py
    _shared/                   跨步共用的动作件（errors / gates / work / helpers / paths /
                               lifecycle / assemble）
      toolchain/               ≥2 步共用的工程脚本（CAD 黑盒）
      data/                    共用的模板/样例（不是代码）
    <step>/toolchain/          只服务这一步的工程脚本
    <step>/data/               只这一步用的模板
  res/                         可选：表单配图
```

`task.yaml` 的字段与规矩（解析代码：`framework/registry.py::_read_spec` / `::_task_from_spec`）：

| 键 | 意思 | 规矩 |
|---|---|---|
| `id` | 任务 id | **必须等于目录名**（写错注册表当场报错） |
| `name` / `description` / `tags` | 展示 | 元信息**只写在这里** |
| `flow` | 流程目录（相对任务包，默认 `flow`） | 目录里要有 `flow.yaml` |
| `workdir` | 会话内的工作目录名 | 默认 `<id>_work`；框架开跑前建好空目录 |
| `form` | 参数表单（`form.py` / `form` / `子目录/form.py`） | 换算成模块路径给服务端解析端 |
| `skill` | 全局技能名（`skills/` 下的目录） | 可省 |
| `env` | 运行期活对象：`env.py` | 导出 `build_env(base) -> 任意对象`；不写则步骤收到框架的 `EnvBase` |
| `variants` | 变体声明（`label` / `id` / `workdir` / `tool_dir` / `description`） | 可省 |

> `entry:` 会被拒绝并指路到 `env:`：任务不自己装配 Workflow。
> 钉住它的是 `tests/test_registry.py::test_task_yaml_entry_is_rejected_with_a_pointer_to_env`。

**`tool/` 与 `toolchain/` 只差四个字母，作用完全不同，最容易填错：**

| 目录 | 是什么 | 谁读它 |
|---|---|---|
| `flow/<step>/tool/*.py` | **给模型的工具工厂**（`make_tools` 返回 `ToolSpec`） | 框架 `flow_yaml._tools_factory`（仅 agent 步） |
| `flow/<step>/toolchain/*.py` | **工程脚本黑盒**（ezdxf/OCC，按裸模块名 + cwd 跑） | 不 import；运行前由 `flow/_shared/assemble.py` 扁平铺进会话目录 |

工具链**不参与 Python 包结构**：装配器扫"`_shared/{toolchain,data}` + 每个数字开头步骤目录的
`{toolchain,data}`"，**不看 flow.yaml**（避免两处真值），同名冲突直接报错。
所以 `toolchain/` 放在哪个步骤目录下，只影响"人找东西"，不影响运行内容。

## 什么时候才需要写 Python（`env`）

只有当步骤要**活的运行期对象**（常驻 worker、判据账本、已交付版本号）时才写。
路径/名字不用自己拼 —— 框架已经算好放在 `EnvBase` 里：`task_id` / `pkg_dir` / `flow_dir` /
`workdir` / `workdir_name` / `session_dir` / `sessions_root` / `outputs_dir` / `uploads_dir` /
`variant` / `tool_dir`，外加 `notify()` 与 `zwcad_bindings()` 两个能力。

```python
# tasks/<id>/env.py
@dataclass
class Env:
    base: Any                 # EnvBase（只读）
    worker: Any = None        # 常驻子进程
    last_verdict: dict = field(default_factory=dict)

def build_env(base) -> Env:
    return Env(base=base)
```

`task.yaml` 写 `env: env.py:build_env`。任务不自己 `load_flow`（框架按 `flow:` 装配）。
不需要活对象的任务就别写 —— `tasks/demo_hello_gate/` 只有 `task.yaml` + `flow/`，
步骤收到的是框架的 `EnvBase`，照样跑（它的 `teardown` 就是直接拿 `EnvBase.notify` 播一行）。
详见 `docs/15-task-abi.md` §3。

## 要另起进程跑工具链：解释器不许写死

绝对路径只进 `settings.json`，代码里只写**槽位名**：

```python
from framework.api import tool_python

py = tool_python()            # 默认槽（CAD 工具链）：settings 的 python_occ → CADAGENT_PYTHON
py = tool_python("cloud")     # 第二条工具链：settings 的 pythons: {"cloud": "D:/…/python.exe"}
```

解析、"存过但本机没有"的警告、缺包探测都在 `framework/pyenv.py` 一处；
`Worker(workdir, slot="cloud")` 直接接了这个名字。为什么管这么严：把
`D:/conda/envs/cad-env/python.exe` 写进步骤，换一台机器就漂掉，
而症状只是"脚本失败" —— 没人会想到是环境。槽位名的环境变量是 `CADAGENT_PYTHON_<槽位>`。

## 步骤代码只碰两样：门面 `io` 与 `framework.api`

```python
from framework.api import Record, Integer, ToolSpec, StepFailed   # 唯一公开入口
```

`io` 上能用的：`require/get/put/raw`、`progress/deliver`、
`ask/ask_form/ask_number/checkpoint/check_stop`、
`outputs_dir()/session_dir()/data_dir()/task_dir()`、
`decl()/flow()`（只读声明）、`program()/console()`（命令行面板）、
`pending_import` / `pending_import_name`（宿主暂存的表单导入）。

**已经关掉**（写了就红）：

- `io.ctx` / `io.step` / `io.workflow` / `io.data` / `io.artifact`
  —— 产物一律走 `io.deliver()`，要别的就在门面上加方法；
- 手拼 `task_console*` 事件、`ctx.emit` —— 命令行只有框架一个出口；
- `from framework.llm_node import run_node` —— code 步里**不许**调模型：要模型就把
  那一步写成 `type: agent`（判断归模型，动作做成 tool）。

## 播报文案：界面上一个 emoji 也不许出现

前端只有一套美术语言：**内联 sprite 里的描边矢量图标**（24 格网格、`fill="none"`、
`stroke="currentColor"`，颜色跟着类别色走）。系统 emoji 不属于这套语言 —— 它随操作系统
换字形、换颜色、换字宽，混进去的那一行就成了整个界面里唯一会变样的东西。这种不一致
不报错、不崩溃，只是"看着哪里怪"，所以只能靠规矩挡在写的时候。

任务作者要知道三条：

1. **分类靠 `kind`，不靠文案**。`io.progress("分配算完了", "tool")` —— 上色、折叠、
   右栏归属看的都是 `kind`。前端从不拿正则嗅文案里的字（嗅一个没人发的字就是永不命中的
   死分支，`tests/test_frontend_inventory.py` 咬这个）。要紧的行必须带 `kind="problem"`，
   否则会被折叠组埋掉（同一个文件里的 `test_task_warnings_are_not_buried_in_chatter`）。
2. **行首 marker 是前后端之间的暗号，不是给人看的图标**。`static/app.js` 的 `traceIconFor`
   只在**行首**认 marker，认到就把这个字符从显示文本里**剥掉**，换成 sprite 里的矢量图标。
   所以后端文案里那些符号是"等着被换掉的键"。**表里没登记的原样上屏** —— 于是你那一行
   成了全场唯一带彩色 emoji 的行，而这恰恰没有任何测试会替你发现（人眼在浅色主题下也看不出）。
3. **句中不放符号**。只认行首，句中不会剥，只会把一句话变成贴纸。要强调就写人话
   （"注意：""没通过："），或者把它升级成 `kind="problem"` 让前端去加重。

新任务的默认写法是**不写 marker**：`kind` 已经足够分类，图标位由框架填。
只有当新任务带来了真正的新类别、需要一个新的视觉锚点时，才动 marker —— 而且图标与
marker 必须同一批到位：

| 改哪儿 | 改什么 |
|---|---|
| `static/index.html` | sprite 里加一个 `<symbol id="i-…" viewBox="0 0 24 24" fill="none" stroke="currentColor" …>` |
| `static/app.js` | `TRACE_ICON_IDS` 里加一行 `"marker": "i-…"` |

两边的一致性由 `tests/test_trace_icons.py` 钉：真出现过的 marker 都有图标、图标都指得到
存在的 symbol、sprite 里没有没人引用的 symbol、每个 symbol 都是 24 格描边 `currentColor`、
sprite 里不许混进位图或外链（离线也要画得出来）。

**控件图标不走 marker 表**：按钮、标签、文件类型上的图标由 sprite 直接引用 ——
HTML 里写 `<use href="#i-…">`，JS 里写 `iconHtml("i-…", 尺寸)` / `iconLabel("i-…", "文字")`
（后者会转义文字）。这条线也被同一个文件钉着：界面上屏的文本里出现象形符号就红，
唯一放行的是过程行（那里的行首符号会被剥掉换成图标）。

同一个道理也管着**任务自己画的界面**：任务不许往事件里塞带 emoji 的 HTML 让前端渲染；
要一个图标，就按上面那张表加进 sprite，让描边风格和颜色跟着类别走。

## flow.yaml 能声明什么（以 `flow_yaml.py` 的解析代码为准）

顶层键：`name` / `description` / `steps` / `teardown`。

| 键 | 作用 | 备注 |
|---|---|---|
| `name` | 流程名 | **是 `name`，不是 `title`**；写 `title` 会被白名单拒绝 |
| `description` | 说明 | |
| `steps` | 步骤列表 | 顺序即执行顺序 |
| `teardown` | 流程级收尾钩子 `文件:函数`（签名 `cleanup(env)`） | 整条流程跑完必调一次，**失败与中止也算跑完** |

步骤级（**每个键要么真接线、要么当场报错**；白名单在 `framework/kernel/flow_schema.py`）：

| 键 | 作用 | 备注 |
|---|---|---|
| `name` | 步骤名 | 右栏、事件归属、数据归因的键；**不许重复、定了别改** |
| `type` | `code` / `agent`（`llm` 同义）/ `collab` | 只有 code 步能 `console: true`；collab 必须有 `collab:` 块 |
| `folder` | 凭依文件夹 | 必须存在；里面按上表的文件名约定放东西 |
| `needs` | 数据依赖：读哪些键 | 标量或列表都行（`needs: workdir` 合法）；缺键当场点名"该由哪一步产出" |
| `sees` | 模型可见性：模型看哪些键 | 缺省 = `needs`；**必须覆盖 needs**（本步自己 delivers 的键除外）；`sees: all` = 递全部（逐值截断，排障用）；只影响 agent 步 |
| `delivers` | 往总线写哪些**数据键** | 不是文件；标量或列表都行 |
| `deliverables` | `[{file,label,optional}]` | **文件产物的唯一声明处**；代码里只 `io.deliver(名)` 点名；非 optional 缺文件 ⇒ 整步失败 |
| `console` | 这一步会跑硬编码程序 | 与 `note` 配套（前端是否消费见 `docs/08`） |
| `note` | 一句话锚点 | 只对 console 步播报 |
| `retry` / `optional` / `default` | 失败重试次数 / 允许跳过 / 失败时写进运行态的兜底值（dict） | |
| `contract` | agent 步的输出契约 | 写引用：`2_decide/contract.py:RECORD`（相对 `flow/`） |
| `system` | 动态 system 的引用 | 省略时自动发现 `<folder>/system.py:render_system` |
| `stop_when` | 确定性停止判据 | 引用，如 `2_decide/tool/stop.py:verdict_clean`；**只对 agent 步生效** |
| `refresh` | **轮次刷新钩子**：重算"该给模型看的事实"，多久算一次由 `model.refresh_every` 定 | 引用 `文件:函数`，签名 `refresh(io, env) -> dict`，返回值并进运行态；**只对 agent 步合法**。这是 `episodes` 有意义的前提。同一个文件里再写 `note(io, env, before, after) -> str` 就被自动发现：它决定"事实卡"怎么说人话（不写就用框架的通用差异比对） |
| `park` | **等人期间的资源收放**：`park(io, env)` 收回本步占着的资源（常驻子进程等）并返回"怎么起回来" | 引用 `文件:函数`；代码里写 `with io.parked() as stay: …`，**成对由框架保证**（异常、中止都起回来），块内 `stay(False)` 明说这次不必起。收不收是任务的判断：连问几轮时每轮都重启会把等待变成几十秒 |
| `model` | agent 步的模型参数 | 子键：`name` `scope` `temperature` `max_tokens` `max_rounds` `max_attempts` `episodes` `refresh_every` `timeout` `stream` `writes` `heartbeat` `episode_timeout` `deadline` `progress` `nudge_after`；**拼错会报错** |
| `collab` | **多模型协作步**的声明 | `rounds` `max_no_improvement` `goal` `gate` `stop` `instruction` `writes` `deliverable_role` `roles[]`；每个角色：`name` `system`/`system_file` `skills` `tools` `submit` `submit_name` `scope/temperature/max_tokens/max_rounds`。可执行样板：`tasks/demo_panel_review/`。**循环形状只有一种**：每轮每个角色依次发言一次，后一个角色看得到本轮前面所有发言（互馈）；只有 `deliverable_role`（缺省 `roles[0]`）的提交进 payload 并被闸门判，其余进 transcript、下一轮念给产出者听。想要"每个角色只发言一次"的流水线就写 `rounds: 1` —— 那是同一个循环的退化情形，不是第二种模式。`gate(payload)` 回一张**分数卡**，形状由框架定义：`from framework.api import ScoreCard`（`hard_ok` / `quality` / `violations` / `hard_violations` / `metrics` / `render()`；框架读它走 getattr，所以回一个更富的对象也行，名字对上就认）。`system_file` 与 agent 步的 `prompt.py:PROMPT` 同口径：**指向的东西是字符串就当正文，是可调用就每轮调一次** |

**flow.yaml 的键是白名单**：顶层、每一步、`model:` 的子键都只认上面列出的那些，
写了不认识的键**当场报错**。钉住它的测试：`tests/test_flow_schema.py`。

**不需要写进 yaml 的**（放在 `folder` 里就自动生效）：`prompt.py` / `prompt.md`、
`instruction.py`、`skill/*.md`、`tool/*.py`、以及 `refresh.py` 里的 `note`（措辞跟着
`refresh:` 那个文件走，再加一个键只会多一个写错的地方）。

## 迭代步照这个配（框架负责循环，任务代码里没有 for）

一个 agent 步的节拍是固定的，四件事各有各的落点：

```
每个 episode 前  refresh:  把"刚测出来的新事实"算回运行态，重算指令（顺便跑你要问人的闸门）
              stop_when: 判据通过 / 人说停 → 收束，连这一次模型都不问
episode 里面    模型看 sees 挑出来的键 + instruction，自己调工具干活（最多 max_rounds 次往返）
每次往返之后    refresh_every: round 时，往对话里插一条"这之间变了什么"（一个字没变就不插）
一轮结束后      框架统计：调了哪些工具、有没有"提交新事实"、超时没有
```

```yaml
  - name: 模型找数
    type: agent
    folder: 2_agent
    needs: [target]
    sees: [target, verdict, checks]
    delivers: [decision, verdict]
    contract: 2_agent/contract.py:RECORD        # 模型必须交出哪些字段
    refresh: 2_agent/refresh.py:refresh         # 轮次之间刷新事实
    stop_when: 2_agent/refresh.py:stop          # 确定性判据，不信模型自述
    model:
      episodes: 3             # 最多几轮（轮次预算的唯一真源）
      refresh_every: round    # 事实刷新的口径：episode（默认）/ round（每次工具往返之后）
      max_rounds: 5           # 每轮内允许几次"请求→工具"往返（主刹车是时间不是次数）
      progress: [try_x]       # 什么才算"这轮有进展"
      nudge_after: 1          # 连着几轮只读不交卷就提醒（-1=框架默认，0=关掉）
```

四条规则：

1. **`episodes` 没有 `refresh` 就是"拿同一份上下文白问一遍"** —— 要轮次就得能刷新事实。
2. **`progress` 不声明，框架就分不清"在读资料"和"在交卷"**。声明之后框架会在空转时硬提醒
   "先交卷"，并把空转轮数播到界面上。
3. **`max_tokens` 别乱砍**：端点强制思考时，砍小只会让思考没吐完就截断、触发
   "重问 + 翻倍预算"，更慢。要控时长用 `episode_timeout` / `deadline` / 少 `max_rounds`。
4. **一个 episode 里有十几次往返时，`refresh_every: round` 才是有用的迭代**。只按 episode
   刷的话，模型在第 5 次往返时看不见它第 3 次自己测出来的结论（那些 tool 消息早已掉出注意
   范围），"重新看一眼事实再规划"就退化成"凭草稿重新想一遍"。round 口径不重发 system
   （那是几万字），只往对话里插一条"变了什么"；`refresh` 同文件的 `note` 决定它怎么说人话。

## 工具写了参数就要声明（不然等于叫模型别调它）

`ToolDecl` 的 `description` 只说"能干什么"，**`properties` 才是模型唯一能看见的用法说明**。
参数表是空的 `{}` 等于明确写着"这个工具不收参数"，模型不碰它才是对的。

所以：**参数表从字段/契约生成**（本项目是 `domain/fields.py:tool_schema()`），
`domain/tools.py` 只引用。双向对照的规矩：实现读的键必须声明、声明的键必须真被读、
无参工具不许挂参数表、每个参数要有 description。

## 现在**不支持**的（要么改框架，要么写在步骤代码里）

| 需求 | 现状 | 备注 |
|---|---|---|
| 步骤级（而非流程级）teardown | 没有 | 只能挂在流程上；要"某步之后必做"就在 code 步里自己 try/finally |
| code 步挂 skill / model 参数 | 不支持自动注入：要在 `step.py` 里手工拼 system、手工填 `NodeSpec` 参数 | 想要轮次钩子与自动注入，就把那一步写成 `type: agent` + `refresh:` |
| 条件分支 / 并行 / 子流程 / 步骤级错误策略 / 运行时重规划 | 都没有 | 刻意不做：工业生产里"流程可审计"比"流程会自己变"更值钱 |

## 自检清单（新任务写完跑一遍）

```powershell
python tests/test_scaffold.py             # 脚手架生成的任务开箱能跑
python -c "from framework import registry as r; r.discover(); print(sorted(r.TASKS))"   # 出现在列表里
python tests/test_registry.py              # 放好 task.yaml 就真的被注册了
python tests/test_layering.py              # 四层边界 + 框架不许认识任务（遍历每个任务包）
python tests/test_flow_schema.py           # 声明面：白名单/标量归一/sees 校验/collab/variants
python devtools/verify_task.py <任务id>     # 一条命令：声明面 + 实现解析 + 依赖闭合 + 门面 lint
python tests/test_trace_icons.py           # 话术里的行首 marker 都有对应描边图标（否则会以 emoji 上屏）
python tests/test_frontend_boots.py          # app.js 顶层真跑一遍（顶层一抛，整站控件失效）
python tests/test_static_lint.py           # 未定义名字 + 路径字面量真的存在
```
