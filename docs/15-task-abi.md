# 15 · 任务 ABI

> 目标：**前端一行不改，新任务只写声明与函数**。框架（`framework/`）与任务包
> （`tasks/<id>/`）之间只留一份公开契约；任务摸框架内部、或框架认识任务的名字，
> 都算违约，由测试钉住。

---

## 1 ABI 一览（任务作者只用这些）

| # | 接口 | 形状 | 备注 |
|---|---|---|---|
| 1 | `tasks/<id>/task.yaml` | 元信息：`id/name/description/flow/workdir/form/tags` + 可选 `env:` / `variants:` | `id` 必须等于目录名 |
| 2 | `tasks/<id>/flow/flow.yaml` | 顺序、`needs/sees/delivers`、`deliverables`、`console`、容错、`model:`、`refresh/stop_when/teardown` | 见 `docs/09` |
| 3 | code 步 | `def run(io, env) -> dict` | `env` 见 §3 |
| 4 | 钩子 | `refresh(io, env) -> dict`、`refresh.py:note(io, env, before, after) -> str`、`stop_when(io, env) -> bool`、`park(io, env) -> 恢复用的 callable`、`teardown(env)` | 名字与时机由 flow.yaml 声明；`note` 不是键，跟着 `refresh:` 那个文件自动发现 |
| 5 | 工具工厂 | `def make_tools(data, env, io) -> list[ToolSpec]` | 仅 agent 步；`io` 让工具能问人/登记产物/中止 |
| 6 | 输出契约 | `RECORD = Record(...)` | 从 `framework.api` import |
| 7 | 表单 | `collect_values(io, ...)` / `sync_session_files(io, ...)` | 与 step 共用门面 |
| 8 | 唯一 import 面 | `from framework.api import ...` | 内部模块一律红 |

任务里**不许**出现：`io.ctx` / `io.step` / `io.workflow` / `io.data` / `io.artifact`、
手拼 `task_console*` 事件、`ctx.emit`、`from framework.llm_node import run_node`。

## 2 门面 `StepIO`

`io` 是步骤能看到的唯一对象，`ctx/step/workflow/data` 是私有件（`_ctx/_step/...`），
对外只有方法：

```
数据      require / get / put / raw
界面      progress(text, kind) / deliver(file)
          collect_products(工作目录)  -> [文件名]   # 按本步 deliverables 把外部程序的
                                                   # 产物搬进 outputs 并登记（缺项播 ⚠️）
声明      decl() -> StepDecl（name/kind/deliverables/episodes/writes）
          flow() -> tuple[StepDecl, ...]          # 整条流程的只读声明
交互      ask / ask_form / ask_number / checkpoint / check_stop
          with io.parked() as stay: …      # 等人前收回资源，退出时一定恢复（`park:` 声明）
路径      outputs_dir() / session_dir() / data_dir() / task_dir()
程序      program(argv, **kw)                      # 流式，走 kernel/console.py
          console(label, cmdline=…)  -> Console     # 逐行喂：write/close
表单      pending_import / pending_import_name     # 宿主暂存的"导入 input_data.py"
```

产物一律走 `io.deliver(file)`：`io.artifact` 是框架登记用的底层入口，任务侧不用。

`progress` 的文案里**不许出现 emoji**：前端的图标只有内联 sprite 那一套描边矢量图
（24 格、`fill="none"`、`stroke="currentColor"`）。分类靠 `kind`；文案行首的 marker 是
"等着被 `traceIconFor` 剥掉换成图标"的暗号，表里没登记的原样上屏 —— 那一行就成了全场
唯一带彩色 emoji 的地方。句中不放符号（只认行首）。要新增 marker，图标必须同一批加进
`index.html` + `app.js`；口径与理由见 `docs/09` 的「播报文案」一节。
事件协议只有一份：`task_console_begin/console/end` 由 `framework/kernel/console.py` 发，
任务只往 `Console.write` 里喂行。

步骤文件夹之间互载走公开的那一颗：

```python
from framework.api import load_sibling
_rule = load_sibling(__file__, "../_shared/rule.py")     # 传 __file__ ⇒ 与 cwd 无关
```

`1_read/`、`2_agent/` 这类目录名不是合法 Python 包名，步骤与 `_shared/` 之间只能按路径载。
这颗能力过去没公开，结果同一份 loader 在仓库里被抄了三份 —— 抄一份就是多一个会漂的真源。

## 3 运行期对象：`EnvBase` + 任务 `env`

框架在 `load_flow` **之前**算好底座，任务可选地包一层自己的对象：

```yaml
# task.yaml
env: env.py:build_env      # 可选；不写时步骤收到 EnvBase 本身
```

```python
# tasks/<id>/env.py —— 只放"活的"东西；路径/名字从 base 取，不要抄第二份
@dataclass
class Env:
    base: Any
    worker: Any = None
    last_verdict: dict = field(default_factory=dict)

def build_env(base) -> Env:
    return Env(base=base)
```

`EnvBase`（只读）提供的字段：`task_id / pkg_dir / flow_dir / session_dir /
sessions_root / outputs_dir / uploads_dir / workdir / workdir_name / variant / tool_dir`，
以及两个能力函数：`notify(text, kind)`（给人播报一行）、`zwcad_bindings()`（每次现读当前
CAD 绑定，任务要在它上面做"实时视图"就靠它）。

框架只负责"建一次、原样传"：`run(io, env)`、`refresh(io, env)`、
`make_tools(data, env, io)`、`stop_when(io, env)`、`teardown(env)`。
事实卡的措辞（`refresh.py:note(io, env, before, after)`）多收两份状态：按本步 `sees` 挑出来
的键、**原值**（`before` 是这次刷新之前的、`after` 是之后的；不是压成字符串喂提示词那份）。
任务只许**读**它们 —— 改运行态是 `refresh` 的事。
**框架里不出现任何任务键名**，任务也不自己 `load_flow`。

工作目录由框架**预建**：前端点任务 → `POST /api/session` 建会话目录 → `start_task` 建
`会话/<workdir>/`（空目录）→ `build_env` 里再幂等 `ensure` 一次。第一步只往里铺工具链。

## 4 `flow.yaml` 的声明面

- 白名单唯一真源：`framework/kernel/flow_schema.py`；`prompt:` / `instruction:` /
  `tools:` / `skill:` 不是 yaml 键（它们靠文件夹自动发现），写了当场报错；
- `needs/sees/delivers` 标量/列表都归一成元组（`needs: workdir` 不会被拆成逐字符）；
- `sees ⊇ needs` 加载期校验（本步自己 delivers 的键除外）；`sees: all` 单独使用；
- `type: collab` 可从 yaml 声明（角色/闸门/停机/提交工具）；`task.yaml` 的 `variants:`
  可声明（`label` / `id` / `workdir` / `tool_dir` / `description`）；
- 步型与键的一致性也在 schema 里校验（code 步写 `model:`、agent 步写 `console: true`
  都会红）。

`framework/describe.py::manifest(task)` 是 `task.yaml` + `flow.yaml` 的只读投影，
`devtools/verify_task.py` 在用它。

## 5 前端（不变的部分）

前端只吃两样：**步骤声明（manifest）** 与**事件**。新任务把 flow.yaml 声明好，
步骤条 / 产物下载 / 命令行入口 / 表单 / 人在环自动就有。
守门：`tests/test_frontend_inventory.py`（事件与控件对账）。

## 6 注册与配置的注入点

- `registry` 只认 `task.yaml`：注册没有 Python 入口，也没有 `TASKS={…}` 这类注册代码；
  `entry:` 写了会报错并指路到 `env:`；
- 配置由宿主注入：`framework/settings.py`，`server.py` 启动时
  `bind_multi_llm` / `bind_llm`，框架不 import `llm_config`；
- **解释器按槽位命名**：`framework/api.py::tool_python("槽位")` 读
  `settings.json` 的 `pythons: {槽位: 路径}`（环境变量 `CADAGENT_PYTHON_<槽位>`），
  默认槽仍是 `python_occ` / `CADAGENT_PYTHON`（`cad_python()`）。任务侧要第二条工具链
  的环境时取这个，**不要再把绝对路径写进步骤**；`Worker(..., slot="名字")` 已经接好；
- `framework/testing.py`：`FakeCtx` / `fake_env` / `fake_io` / `fake_llm` /
  `FakeModel`（脚本化的工具往返假模型）/ `run_flow`（冒烟测试不用起后端）；
  `fake_env` 只给框架底座字段，任务字段用 `**extra` 传进去（任务自己的 `worker/verdict`
  不配待在共享夹具里）；
- `devtools/verify_task.py`：一条命令查声明面 + 实现解析 + 依赖闭合 + 门面 lint；
- `framework/describe.py::manifest`：task.yaml + flow.yaml 的只读投影。

## 7 违约与守门

| 违约 | 谁咬 |
|---|---|
| 任务 import 框架内部模块、用被禁的 `io.*` 属性、手拼 `task_console*` | `devtools/verify_task.py`（门面 lint） |
| 框架 import 任务包、任务包 import 应用层 | `tests/test_layering.py` |
| `task.yaml` 缺 `id` / `id` 与目录名不符 / 写 `entry:` | `tests/test_registry.py` |
| `flow.yaml` 写了未知键、`sees` 不覆盖 `needs`、步型与键不一致 | `tests/test_flow_schema.py` |
| 步骤文件夹与声明不一致、agent 步有 `step.py`、孤儿 `toolchain/` | `devtools/verify_task.py`（实现解析） |
| 声明了 `delivers` 却没写进运行态 / 模型步骤交了空字段 | 无自动守门 |
| `park:` 的收与起不成对（异常路径、人回"停"、起不回来不响） | `tests/test_park_on_wait.py` |
| `model.refresh_every` 的解析与每轮事实卡（不重复、不改运行态、超时不误报） | `tests/test_refresh_every.py` |
| 共享测试夹具里混进任务专属字段 | 无自动守门 |
| 界面上屏的文本里出现象形符号（emoji）、marker 没有图标、sprite 风格不统一或留了死 symbol | `tests/test_trace_icons.py` |
| 前端事件与控件对不上 | `tests/test_frontend_inventory.py` |
| app.js 顶层跑不完（＝整站控件失效） | `tests/test_frontend_boots.py` |
