# umi-work

一个任务工作流框架 + 三个示例任务：能挂多个任务的 FastAPI 服务 + 单页前端，
任务层用 `flow.yaml` 声明流程，判据与决策做成可单测的纯函数。

## 现状

- **任务**（注册方式：`tasks/<目录>/task.yaml`）：
  - `demo_hello_gate`：三步示例，也是照抄的模板。不带 `_` 前缀 ⇒ **前端列表点得到**。
    演示 code 步、agent 步（契约 + `refresh` / `stop_when` / `episodes` / `progress`）、
    非 optional 与 optional 两种产物声明、`retry`、流程级 `teardown`；目标函数的峰藏在
    程序里，模型每轮必须复测才知道得分 —— "结论由程序算，不由模型自述"的最小样板。
  - `demo_budget_split`：六步示例。演示**另一头**：`form.py` 宿主契约与多页表单
    （`multi_guide`）、人在环三种问法（`checkpoint(mode="choice")` / `ask_number` /
    `ask_form`）、容错三件套各占一步（`retry` / `default` / `optional`）、
    `io.program` 把外部脚本的 stdout 流进命令行面板、`io.collect_products` 按声明收产物。
    纯算术、零第三方依赖，所以它能在 CI 里跑（`tests/test_example_budget_split.py`）。
  - `demo_panel_review`：三步示例。演示**此前零使用者的那两族键**：`type: collab`
    （多角色互馈 + 确定性闸门打分 + `stop` / `max_no_improvement` 的收敛语义，
    "到顶"与"哑火"可区分）与 `task.yaml` 的 `variants`（一条流程、两个口径目录、
    前端两条可点开的条目 —— 同一份评审结果在严 / 松口径下结论不同）。
- **测试**：25 个测试文件，零网络，夹具在 `tests/fixtures/`。
- **桩**：`docs/stub-inventory.json` 记录全部 `TODO(fill)` 桩，
  数字以重跑为准：`python devtools/stub_inventory.py` 重生成、`--md` 出表。
  改完代码需重跑一次刷新（`--check` 会提示过期）。
- **应用层**：`server.py`（自身 42 条路由）+ `static/` 单页前端 + 外部 agent 接入层
  （`agent_api.py` 的 `/api/agent/*` 17 个端点、`agent_mcp.py` 挂在 `/mcp` 的 17 个工具，
  按能力分组注册：`task` 组已就位，`chat` 组留了自动发现的接口）。
  启动横幅广播 MCP 地址/组/工具数，机读版在 `GET /api/agent/hello` 的 `mcp` 段（不用 token）。
  给接入方 agent 的作战手册：`skills/task_mcp.md`。

## 目录

```
app_main.py server.py              应用层入口：FastAPI、SSE、任务驱动
action_agent.py tools.py llm_config.py   对话 agent（与任务链路是两套约定）
agent_api.py agent_mcp.py          外部 agent 接入层（HTTP 17 端点 + MCP 17 工具，启动时广播）
framework/                         框架：注册 / 声明解析 / 执行 / 模型 / 计时 / 门面
tasks/                             任务包
tests/                             测试（25 个文件）
devtools/                          清单生成与自检工具（含 `agent_probe.py`：接入层只读自检）
static/                            单页前端
skills/ nouns/ settings.json       全局技能、名词表、配置
docs/                              文档（见下）
```

## 四条边界

```
flow/       顺序与交付：第几步、吃什么、产什么、问人什么      ← 任务作者改，频率最高
step + tool 动作：本步怎么做、调哪个工程脚本                  ← 脚本工程师改
domain/     判据与决策：什么算合格、候选怎么排                 ← 领域专家 + 架构师改，必须可单测
runtime/    机制：子进程、JSON、文件、日志                     ← 平台改，禁止出现领域名词
```

依赖方向单向：`flow → domain → (nothing)`，`runtime → domain.model`，
**只有 `runtime/worker_main.py` 这一个组装点**允许同时看见两边。
工程脚本（`toolchain/`）自足，不 import 项目内任何模块。

`tasks/` 与 `framework/` 物理分离，依赖只允许 `tasks → framework`：
框架不认识任何具体任务名，任务只从 `framework.api` 取公开接口。

## 文档

- `docs/11-alpha-architecture.md`：落地后的架构总览（目录、声明面、运行期机制）。
- `docs/00-architecture.md`：四条边界、依赖方向、可测指标。
- `docs/06-decisions.md`：现行设计约束与取舍。
- `docs/08-frontend-parity.md`：前端事件与控件对照。
- `docs/09-new-task.md`：新建一个任务的契约与最小骨架。
- `docs/13-agent-api.md`：外部 agent 接入（HTTP + MCP）。
- `AGENT_HANDOFF.md`（仓库根）：**模板** —— 交给对方 agent 的接入简报（地址、鉴权、读/写两条动线、
  产物调度、排障、验收顺序），只含 `{{BASE_URL}}/{{READ_TOKEN}}/{{ACT_TOKEN}}` 占位，进版本库。
  真正发出去的是生成件：`python devtools/make_handoff.py` → `HANDOFF.local.md`（含密钥，已 gitignore）。
  **交接只给那一份文件**，它自洽。配套的只读自检（可选便利，不是交接物）：`devtools/agent_probe.py`。
- `docs/14-next-work.md`：当前未完工作清单与读数。
- `docs/15-task-abi.md`：任务 ABI（task.yaml + flow.yaml + 函数签名）。
- `docs/stub-inventory.json`、`docs/static-inventory.json`：生成的清单，不要手改。

## 应用层

| 文件 | 说明 |
|---|---|
| `app_main.py`、`server.py` | 启动、路由（server 自身 42 条）、对话链路 + 任务驱动 + SSE |
| `agent_api.py`、`agent_mcp.py` | 外部 agent 接入（同一能力面，两种协议） |
| `action_agent.py`、`tools.py`、`llm_config.py` | 对话 agent |
| `static/{index.html,app.js,style.css,markdown.js}` | 单页应用，按 `task_plan`/`task_artifact`/`checkpoint` 渲染 |
| `memory_store.py`、`mcp_tools.py`、`zwcad_bridge.py`、`zwcad_mcp_server.py` | 长期记忆、MCP、CAD 桥 |
| `skills/`、`nouns/`、`settings.json` | 全局技能、名词表、配置 |

## Python 环境

服务与任务链需要两套能力，都装在同一个解释器里即可：

| 能力 | 包 | 怎么装 |
|---|---|---|
| 服务栈 | 见 `requirements.txt`（fastapi、uvicorn、langchain 系、mcp 等） | `pip install -r requirements.txt` |
| CAD 栈 | pythonocc-core（OCC）、shapely、rtree、ezdxf、numpy | `pythonocc-core` 只在 conda-forge 上有，PyPI 没有：`conda install -c conda-forge pythonocc-core`；其余 `pip install` |
| 中望 CAD 的 COM 桥 | comtypes | `pip install comtypes`（只有 `zwcad_bridge.py` 用到） |

`framework/pyenv.py` 决定"CAD 用哪个解释器"，优先级：
`settings.json` 的 `python_occ` → 环境变量 `CADAGENT_PYTHON` → 服务自身解释器。
worker 起进程、工具链命令行面板显示的，都是它解析出来的那一个。
本仓库 `settings.json` 没有配这一项，所以默认用起服务的那一个解释器。
设置界面还没有读/写这一项的路由，换解释器要手改 `settings.json`。

跑测试：每个 `tests/test_*.py` 都能单独执行（`<python> -X utf8 tests/test_xxx.py`，
末行打印 `N failed`）。装了 OCC / ezdxf / shapely / rtree / fastapi 的环境能跑通
文档与声明面那批测试（没有 langchain 系的话起不了服务，相关测试自己会跳）。

## 任务层

注册靠放文件：`framework/registry.py::discover()` 扫 `tasks/` 下每个一级目录，
看到 `task.yaml` 就注册（`__` 前缀跳过 ⇒ 模板不进列表）。这是唯一的注册契约；
一个包加载失败只进 `registry.LOAD_ERRORS`，不影响别的任务。
新任务写完跑 `python devtools/verify_task.py <id>` 自检。

几处机制：

- **计时在框架里**（`framework/timing.py`），任务侧不写一行计时；命令行面板由
  `framework/kernel/console.py` 接（任务只调 `io.console()` / `io.program()`）。
  计时另落 `<会话>/timings.jsonl`，一行一条，工具条目带 `args_chars` / `out_chars`。
- **工具链按步分目录**（`flow/_shared/toolchain` + `flow/<step>/toolchain`），运行前由
  `flow/_shared/assemble.py` 扁平铺进会话目录。
  `input_data.py` 永不参与装配：会话目录那份是本会话的输入。
- **`flow.yaml` 是流程与产物的唯一真源**：加一张图只改 yaml，复用清单 / 跳过门 /
  worker 校验 / 右栏全跟着变。键是白名单，未知键加载期报错。
- **子进程与后端共生**：worker（以及它拉起的子进程）登记进 Windows 作业对象
  （`KILL_ON_JOB_CLOSE`），后端退出就全灭；服务被强杀时
  worker 靠 stdin EOF 自退。

## 配置（第一次起）

仓库里只有模板，本机覆盖永不入库：

- `settings.json`（进库，模板）⊕ `settings.local.json`（不入库）：复制
  `settings.local.json.example` 后填模型地址、密钥与本机解释器路径。
- `agent_tokens.json`（不入库）：复制 `agent_tokens.json.example` 填外部 agent
  接入层的两把 token（read / act）。不配则整层关闭（默认拒绝），主服务照常。

## 许可与商标

- 本项目按 Apache License 2.0 授权，全文见 `LICENSE`。
- 仓库中提到的 ZWCAD / 中望 CAD 等第三方名称与商标归各自权利人所有；本项目为
  独立实现，与任何 CAD 厂商无 affiliation / sponsorship / endorsement 关系，
  `zwcad_bridge.py` / `zwcad_mcp_server.py` 供用户连接自己合法取得授权的软件使用。

## 联系

- 维护者：GitHub [@NUclear-01](https://github.com/NUclear-01) ｜ 魔搭（ModelScope）@umishipdesign

## 未完成

- 只读工具子集还没做：现在靠 `domain/routing.MUTATING` 在工具表里人工筛。
- `framework/pyenv.py` 的 `state()` / `candidates()` / `probe()` 没有对应路由，
  设置界面缺那块面板。
- 其它待办与当前读数见 `docs/14-next-work.md`。
