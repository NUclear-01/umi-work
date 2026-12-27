# 当前项目状态与演进路线（V3）

> 更新基准：V3 重构版本。顶层原则见 [`01-design-philosophy.md`](01-design-philosophy.md)，应用层接口细节见 [`02-application-architecture.md`](02-application-architecture.md)，测试清单见 [`04-testing.md`](04-testing.md)。

---

## 1. 版本定位：V3 做了什么

V3 是一次按设计者理念对齐的结构性重构，不是简单修补：

- **三层修改权落地**：前端归入应用层；框架层不再读写配置/探测解释器/管中继队列，全部改由应用层经 `Ports` 注入；任务层只依赖 `framework.api` 门面，目录收敛为 `task.yaml`（+ 声明的 `form.py`/`env.py`）+ `flow/`。
- **五种范式与模板封闭**：只认 `code`、`agent`、`confirm`、`gated-loop`、`collab`；`confirm` 改为纯确定性人在环（`build_view` / `on_feedback` / `abort → NotDelivered`），与 Loop 内部人环明确分开；`not_delivered` 成为独立终态。
- **表单统一 `mode: "form"`**：`form.py: schema(base)` + 10 种字段类型（含 `custom` 前端注册表控件）+ `FormDraft`（绑定 `checkpoint_id`）+ AST 字面量安全导入，替代旧 `guide/multi_guide` 与 `pending_import` 时序赌博。
- **双路彻底隔离与认证**：chat/task 会话分根目录 `data/chat_sessions/`、`data/task_sessions/`；任务 `session.json` 不含 chat `messages` 且只记相对路径；用户名+密码（PBKDF2）登录 + `owner` 会话隔离 + 管理员专属配置接口（保留 Access ID 管理员兼容通道）。
- **历史不再丢**：任务后端把完整事件持久化到 `events.jsonl` 并维护 `session.json` 的 `task_state`；前端打开已结束任务或刷新页面时用同一套事件处理函数重放完整过程流、思考块、步骤 rail、命令行与产物。
- **Manager 双路接入口**：chat 与 task 都可接入；中继队列用原子 `RelayQueue`（`queued → delivered/cancelled`，可撤回未投递项，已投递如实提示）；task 侧由任务层 `Tracker` 状态机产出 `brief`，Manager 上下文与输出经应用层 harness 精简约束。
- **超长工作流分段开发**：任务 `inputs` 声明 + 应用层 `HandoffService` 候选匹配、显式拷入目标 `uploads/` 与 `lineage` 血缘记录；任务包之间保持零 import、零跨会话目录扫描。
- **外部 Agent 专属端口**：独立端口只挂 MCP（`/mcp`，带自包含作战手册 `instructions`）+ 两个 HTTP 页面（`GET /guide` Markdown 说明书、`GET /hello` JSON 自述）；`read`/`act` token 分级鉴权在中间件执行；工具进程内直调应用服务，不回环 HTTP；主 GUI 端口不再暴露 `/mcp` 或 `/api/agent/*`。
- **前端原生 ESM**：7000+ 行单文件 `app.js` 拆分为 `host/static/js/` 下无打包依赖的 ES 模块；保留 logo 与 50 个 SVG symbol、右侧 workflow 行为与全部上下文/监测显示。

---

## 2. 示例任务包与分段链关系

| 任务 id | 定位 | 迁移要点与说明 |
| --- | --- | --- |
| `demo_hello_gate` | 最小演示：`code → gated-loop → code` 迭代三件套（无表单） | 演示契约、`verifier`/`stop`、`optional` 产物与 `retry`、`env.close` 收尾播报（无 `form.py`）；表单样板见 `demo_budget_split` |
| `demo_budget_split` | 演示预算/参数拆分与 `form.py` 表单 | `form.py` 表单 + `code`/`agent` 混合步骤，验证模板、导入与键白名单 |
| `demo_panel_review` | 演示 `gated-loop` / 评审迭代 | 按新 `gated-loop` 模板（`verifier.py`/`stop.py`/`prompt.*`）组织 |

**长链分段开发实践**：先单独跑通长链上游任务并产出中间结果；之后新建下游任务会话，在界面「分段接续」入口选择刚才的上游会话，工作台把匹配文件拷入新会话 `uploads/` 并在血缘里记录来源。这样调试后半段无需重跑前半段，也无需让两个任务包互相 import。

---

## 3. 运行与部署入口（V3 本地形态）

- **启动方式**：`python -X utf8 host/app_main.py`（用含完整依赖的环境，例如本机 `qwen` conda 环境）。启动时把仓库根 `R` 与 `R/task` 加入 `sys.path`，向框架 `configure_ports` 注入 LLM 配置解析与解释器解析。
- **两个端口（同一进程、两个独立 uvicorn 服务）**：
  - GUI 主端口（默认 `8321`，配置 `server.port`）：前端网页、`/api/*` 路由、SSE。只服务浏览器登录用户。
  - 外部 Agent 专属端口（默认 `8322`，配置 `agent_server.port`）：仅 `/mcp`、`GET /guide`、`GET /hello`。
- **认证与初始账号**：首次启动若 `auth.users` 为空，自动创建 `admin` 账户并在终端打印一次初始密码（默认初始口令逻辑见 `host/auth.py`，生产部署请立即在 `settings.local.json` 修改或配置自己的用户表）。密码哈希与 token 存于本地配置/内存，不写进 git。
- **外部 agent 接入**：先 `GET http://<host>:8322/guide` 阅读说明书（免 token），再按说明书配置 `Authorization: Bearer <token>` 连接 `/mcp`；token 在 `agent_tokens.json`（仅本地、不入库）配置并分 `read`/`act` scope。外部 agent 不需要安装任何 skill。

---

## 4. 第二期路线：本地 runner（Executor Port 远端实现）

### 4.1 为什么本期不做完、但要留接口缝
设计者 Q3 指出：“服务器端让架构师写配置规定默认解释器和自定义解释器就行；但如果有云端 agent 驱动用户本地程序的需求……本期只留接口缝、第二期做本地 runner。”
原因：本地程序（ZWCAD、OCC 几何内核、行业专用软件、本地大模型等）往往绑定特定机器的许可证、GPU 与文件盘符，无法直接搬上云服务器执行。第二期要让云端工作台调度用户本机程序。

### 4.2 推荐方案（本地 runner 主动出站连接云端）
1. **本地守护进程（runner daemon）**：用户在本地电脑运行一个小型常驻程序（复用同一 Python 代码库中的 runner 入口，仅带标准库+websocket/HTTP 客户端即可，不强依赖服务端全套框架）。启动时持有：
   - 云端地址、个人 runner token（与用户账号绑定）；
   - 本地声明的执行能力标签与解释器槽位（如 `{"occ": "D:/envs/occ/python.exe"}`、允许执行的工作目录白名单根目录）。
2. **出站长连接**：runner **主动**通过 `wss://` WebSocket（受限网络退回 HTTP 长轮询）连接云端 `agent_server` 或专用内部接入服务——不需要在用户电脑上开端口、不怕家庭/办公 NAT 防火墙。心跳保活 + 断线指数退避重连。
3. **云端 Executor Port 路由（以下为第二期设计，所列类型均未在 V3 代码实现）**：框架层保持不变（任务继续调 `io.program`；V3 本机实际路径为 `io.program` → `console.run_program` → `subprocess.Popen`，解释器经 `Ports.resolve_python` 注入）。规划在应用层提供 `ExecutorPort` 两种实现：
   - `LocalSubprocessExecutor`（第二期拟补齐的本机子进程包装，非 V3 已有类型）；
   - `RemoteRunnerExecutor`（第二期实现）：根据目标 `runner_id`（或当前用户默认绑定的 runner）把执行任务（argv、解释器槽位映射、工作目录相对路径、超时、环境变量白名单）封装成 `exec_request` 消息发给对应 WebSocket 连接。
4. **流式回传与取消**：runner 在本地拉起子进程后，把 stdout/stderr 行实时作为 `exec_output` 消息推回云端，云端转成与本地一致的 `task_console` 事件与产物同步（产物文件经分块上传回传或放入约定同步目录），结束后回传 `exit_code/elapsed`。用户点停止时云端发 `exec_cancel`，runner 用 Windows Job Object / 进程树终止子进程并回执。
5. **安全红线**：
   - runner token 按用户绑定，用户只能调度自己的 runner；`read` 级外部 token 无权触发远程执行。
   - runner 本地校验命令模板/工作目录白名单，拒绝任意越界路径；云端下发的相对路径在 runner 端再次做 `resolve()` 前缀校验。
   - 解释器槽位映射在 runner 本地配置中查表，云端只发槽位名（如 `"occ"`），不直接下发任意未审查的本地绝对路径（除非该 runner 所有者显式开启高级模式）。

---

## 5. 已知边界与待用户手动真机验收项

**自动化测试已覆盖的范围**（见 `04-testing.md` 与 `tools/run_tests.py`）：
- 三层依赖 AST 边界、任务根目录与五种文件夹模板、纯 YAML discover/manifest 不执行代码；
- 五种范式语义（假模型 `ScriptedLLM`）、`NotDelivered → not_delivered`、FormDraft 导入与合并校验、`Ports` 解释器与轮间信箱投递回执；
- 认证与 admin 权限拦截、会话分根与 `owner` 隔离、事件日志合并与重启恢复；
- Handoff 匹配/拷贝/血缘/防穿越；Manager 的澄清不建条目、提议建 queued、撤销互斥与已投递诚实告知、harness 上下文长度约束；
- **真实 MCP 客户端连接独立 uvicorn 端口**：官方 `streamablehttp_client` + `ClientSession` 完成 initialize、`list_tools`、调用只读工具、read token 写调用被拒、`/guide` 与 `/hello` 可读且工具名一致；
- 前端纯函数（reducer 重放恢复、表单草稿/显隐/校验、图标映射、workflow 分组）Node `node --test`，以及静态 logo/symbol 资产核对。

**必须留给用户本人手动验收的真实环境项**（助手不替代实机测试）：
1. 用本机真实配置启动 `app_main.py`，浏览器访问 GUI 端口，用真实用户名密码登录、配置真实 LLM API（多 LLM 槽位 `llm1/llm2/llm3`）与解释器槽位。
2. 在浏览器跑通 `demo_hello_gate` 等演示任务后**刷新页面/重启后端**，确认详细过程流、思考块、步骤条与产物完整恢复；确认右侧 workflow、logo 图标、顶栏 token/上下文/速度监测均正常。
3. 真实模型下体验示例任务（及其表单）的各阶段执行、表单页与配图显示、`input_data.py` 导入回填与 FormDraft 提交；在自建任务里测试 `confirm` 的通过/修改反馈/不交付（`not_delivered`）三种路径。
4. 自建上下游两个任务（下游声明 `inputs`）后，用「分段接续」把上游产物交接给新建的下游会话并手动运行（验证带常驻子进程 worker 的任务在 `flow/_shared/` 下工作正常、ZWCAD 本机连接与绑定文档正常）。
5. 用真实外部 agent 客户端（Claude Code、自研助手等）按 `/guide` 连接 `8322` 端口的 `/mcp`，实测说明书可理解性与工具调用顺畅度。
6. Manager 在真实任务进行中提问进度、提模糊指示看是否追问、提明确指示再撤回/错过撤回时序，感受回答效率与准确性。

若手动验收发现问题，按第 1 节设计理念先判断属于哪一层，再回到对应文件夹修改。
