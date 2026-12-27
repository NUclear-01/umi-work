# 应用层架构（V3）

> 应用层包含：**前端（`host/static/`）+ 后端宿主（`host/`）+ 对话链路（`chat/`）+ 配置存储 + 外部接入端口 + Manager**。
> 设计理念与权限边界见 [`01-design-philosophy.md`](01-design-philosophy.md)；框架契约见 [`../task/docs/01-framework-architecture.md`](../task/docs/01-framework-architecture.md)；项目状态与路线见 [`03-project-status.md`](03-project-status.md)。

---

## 1. 应用层的职责与内部隔离

应用层是架构师的“定制区”与“状态接口提供方”：
- 针对特定任务改前端控件、加专属路由、写专属展示文案都是**合法权力**；但 chat 与 task 两条链路在会话存储、运行状态、后端入口上要清晰分开。
- 应用层通过框架公开接口 `from framework import api as fw` 与框架协作：
  - 启动时 `fw.configure_ports(resolve_llm_config=..., resolve_python=...)` 注入外部能力；
  - 用 `fw.discover_tasks()` / `fw.catalog()` / `fw.task_manifest()` 获取纯声明信息；
  - 用 `fw.prepare_environment()` + `fw.build_workflow()` + `fw.RunHandle(...)` 驱动一次任务运行；
  - 用 `fw.load_form_schema()` / `fw.parse_task_form_import()` 与 `RunHandle` 交互表单草稿。
  - **宿主从不直接 `import tasks.<id>` 加载任务代码**（守门测试强制）。

应用层模块地图：

```
host/
├── app_main.py          # 进程入口：双端口 uvicorn 启动、Ports 注入、bootstrap 认证、优雅停机
├── server.py            # GUI 主端口 FastAPI（create_app(services=None)）：登录/session/chat/task/Manager/设置/静态与 logo 路由
├── services.py          # AppServices：共享应用服务门面（供 GUI 路由与外部 MCP 工具进程内直接调用）
├── task_runtime.py      # 单次任务运行封装（后台线程驱动 RunHandle、事件汇、rail/参数卡/命令行缓冲、落盘与恢复）
├── paths.py             # 目录常量、ensure_session_roots、相对路径与防穿越 resolve_under / inside_task_package
├── config_store.py      # settings.json ⊕ settings.local.json 读写（线程锁 + tmp 原子替换），仅应用层使用
├── llm_config.py        # 读写 LLM / 多 LLM / memory 配置段（走 config_store），解析生效配置供 Ports 注入
├── interpreters.py      # Python 解释器槽位解析、环境变量覆盖、候选与探测（probe），供 Ports.resolve_python
├── auth.py              # PBKDF2 密码哈希、AuthManager（session cookie + Bearer + 兼容 Access ID）、角色守卫
├── session_store.py     # SessionStore（chat/task 分根、owner、session.json）与 TaskEventLog（events.jsonl）
├── handoff.py           # HandoffService：分段接续候选匹配与原子交接拷贝、lineage 血缘记录
├── manager/
│   ├── relay.py         # RelayQueue：queued → delivered / cancelled 原子队列状态机与持久化导入导出
│   ├── harness.py       # Manager 上下文精简器：任务 Tracker brief + 受限活动行 + 长度上限约束
│   └── service.py       # ManagerService：双路接入口对话循环（结构化工具 propose_relay/cancel_relay）、chat 信箱注入
├── agent_mcp.py         # FastMCP 实例与工具注册（自包含 instructions 作战手册 + 工具描述，调 AppServices）
└── agent_server.py      # 独立外部 Agent 端口 ASGI：/mcp + GET /guide + GET /hello、token 鉴权中间件（read/act）
```

---

## 2. 配置与密钥存储

- **唯一读写者**：只有应用层（`config_store.py`、`llm_config.py`、`interpreters.py`、`auth.py` 等）碰配置文件。框架与任务层一律通过注入端口读取结果。
- **两层合并**：`host/settings.json`（入库模板，不含真实密钥）与 `host/settings.local.json`（本机覆盖，gitignore 忽略）深合并。
- **写操作安全**：更新某段（如 `write_section("llm", ...)` 或 `update_section("pythons", ...)`）在锁内完成，写 `settings.local.json.tmp` 再原子替换，杜绝半截 JSON。设置接口返回前端时把 `api_key` 脱敏成 `api_key_masked`，同时给出来源标记（模板/本机覆盖/环境变量/默认）。
- **管理员专属**：`PUT /api/settings*`、`PUT /api/multi-llm*`、解释器保存接口都经过 `auth.require_admin` 守卫，普通用户调用返回 403。
- **解释器配置键**：`default_python_slot`（默认槽位名）+ `pythons: {槽位: 路径}`。`interpreters.resolve_path(slot)` 返回可执行路径字符串，直接作为 `Ports.resolve_python` 注入框架。

---

## 3. 认证、用户与权限

### 3.1 凭证与 Cookie
- 登录方式 1：`POST /api/auth/login`（`{username, password}`）→ 校验 `auth.users` 里的 `pbkdf2_sha256$...` 哈希 → 发放内存 session token，写 `HttpOnly; SameSite=Lax` cookie `umi_session`（7 天有效期）。
- 登录方式 2（过渡期管理员兼容）：`POST /api/access`（`{id: 访问口令}`）→ 匹配 `auth.access_id`（默认兼容 `cad-agent-2026`）→ 发放 admin 身份 session token，并保留旧 `cad_agent_access` cookie 读取兼容。Access ID 也可继续放在旧 cookie 里直接访问（识别为 admin）。
- 请求鉴权顺序：session cookie → `Authorization: Bearer <session_token>` → 旧 `cad_agent_access` cookie。`auth.enabled` 为 false 时视为本机开放 admin（默认 true）。
- `POST /api/auth/logout` 清除 session 与 cookie；`GET /api/auth/me` 返回当前 `{username, role}`；`GET /api/access/check` 兼容前端启动探测。
- `AuthManager` 支持注入 `config_provider` / `config_writer`，测试用内存字典跑，**绝不污染真实 `settings.local.json`**。

### 3.2 会话归属隔离
- `SessionStore` 把会话分两类落在不同根目录：`data/chat_sessions/<sid>` 与 `data/task_sessions/<sid>`。
  - chat `session.json`：`kind="chat", sid, owner, title, created_at, updated_at, messages, turns, inflight_turn, total_prompt, total_completion, zwcad_bindings, usage` 等；`messages` 落盘前把 base64 图片块替换为占位文本避免 JSON 膨胀。`save_meta`/`update_meta` 使用**按文件路径共享的跨实例锁**、每次写入独立随机命名的 `.tmp` 再 `os.replace`（Windows 下重试 PermissionError 并清理临时文件），并发写不留 `.tmp`、不丢更新。
- **chat 历史持久化与刷新恢复（Q5 同一原则：后端维护历史，不交给浏览器缓存）**：
  - 一轮 chat 的生命周期与落盘由 `AppServices.start_chat_turn` 启动的**后台 worker 线程**负责，**绝不挂在 SSE 响应循环里**——用户按 Ctrl+F5 断开流后 agent 线程继续跑完并在 `finally` 把 `turns`、`messages` 写进 `session.json`。
  - 开跑即写 `inflight_turn`（用户提问、附件、显示文本、标题）并把流式事件持续写入会话目录 `events.jsonl`（`TaskEventLog` 对 chat `reasoning`/`thinking` 相邻 delta 合并落盘）；流式期间每 2 秒节流回填 `inflight_turn.agent_text`；收尾写入 `turns`、清空 `inflight_turn`、追加 `chat_turn_end` 事件。
  - `GET /api/session/{sid}` 对 chat 额外返回 `events`、`inflight_turn`、`chat_running`。前端 `loadChatSession` 先按 `turns` 渲染已完成轮次，再回放当前未收尾轮的 `events`（已含 `chat_turn_end` 的轮次必已在 `turns` 中，跳过避免重复）；若 `chat_running` 为真，自动打开 `GET /api/chat/{sid}/events?since=<已回放条数>` 续流，流结束后再拉一次 `turns` 对齐成最终持久化视图。
  - `POST /api/chat/{sid}` 只是订阅 worker 广播的监听器队列转发 SSE；`GET /api/chat/{sid}/events?since=N` 供刷新后从历史位置续流直到 `chat_turn_end` / `chat_stream_end`。
  - task `session.json`：`kind="task", sid, owner, task_id, variant, title, task_state, lineage, handoff_files, workdir` 等，**绝不存 chat `messages`**；路径字段相对会话目录或仓库根存储。
- 普通用户 `GET /api/sessions` 只列 `owner == 当前用户名` 的会话（管理员可看全部）；打开、改名、删除、对话、上传、任务控制、读产物前都校验归属，跨用户访问返回 404 或 403（不泄露他人会话存在性时可统一 404）。
- `kind` 强隔离：chat 对话路由拒绝 task 会话（409）；task 会话也只读 chat 消息不适用——任务详情走 `events` 与 `task_state`。在 chat 会话里点“启动任务”时，应用层自动新建一个 `kind="task"` 的新会话并在响应里返回新的 `session_id`，前端切换到新会话。

---

## 4. 任务运行、持久化与刷新回放（`task_runtime.py` + `services.py`）

### 4.1 运行生命周期
1. `AppServices.start_task(sid, task_id, owner)`：确认 `sid` 为 task 会话（或新建 task 会话），通过 `fw.get_task(task_id)` 取注册表项。准备会话目录 `.task.lock` 文件锁，检查挂起/并发上限（旧版挂起上限语义保留，配置驱动）。
2. `env, base = fw.prepare_environment(entry, session_dir, notify)`，`wf = fw.build_workflow(entry, env=env)`。
3. 构造 `RunHandle(wf, session_dir=..., workdir_path=..., task_id=..., pkg_dir=..., flow_dir=..., ports=单次Ports, event_sink=..., env=env, form_path=...)`，在后台 daemon 线程里执行 `handle.run()`。
4. 单次运行的 `Ports` 在继承进程默认端口基础上挂接 `inbox`（从该会话的 `RelayQueue` 非阻塞 `drain` 取文本）与 `on_inbox_delivered`（回调里记录/广播确定性回执：向过程流写一条 kind=`note`/`human` 的已送达提示，并更新 relay 状态缓存）。
5. 结束：`RunHandle.run()` 返回 `{status: done|stopped|not_delivered|failed, error}`。宿主补齐产物信息（保留原有产物重命名加时间戳、`url`、大小、`rail` 归档等行为）后发出 `task_done`（前三种状态）或 `task_error`（`failed`），然后 `event_log.flush()`、最后一次写 `session.json` 的 `task_state`、释放锁。`env.close()` 由 `RunHandle.run()` 在 finally 内负责调用一次。

### 4.2 事件汇（`TaskRun.emit`）做什么
框架 `RunContext.emit` 调用宿主注入的事件汇。`TaskRun.emit(ev)` 负责：
- 维护实时内存缓冲与游标：`events` 列表（带自增序号供 `?since=N` SSE 游标续传）、`flow`（steps/meta/index）、`usage`、`signals`、`checkpoint`（当前待答检查点，含 `cp_id` 自增整数）、`console`/`console_meta`。
- 保留原有右侧 workflow 数据源：
  - `checkpoint`：分配 `cp_id`，补 `step/step_label`；表单类（`mode=="form"`）把表单字段生成 `rail` 的 `kind:"input"` 条目（`labels` 从 `form_schema` 提取），`text/choice` 只挂检查点不进右栏。
  - `form_draft`：透传并补 `cp_id`。
  - `checkpoint_resolved`：把对应 rail input 标记 `resolved=True` 并保存 `values/content`。
  - `task_artifact`：定位产物文件（重名加时间戳，写入 `outputs/`），补 `url=/download/{sid}/{filename}`、`size_bytes`、`step`、`step_label`，追加 `rail` 的 `kind:"artifact"` 条目；过程流打一条 `📦` 进度。
  - `task_progress`：追加到 `progress`/`log` 尾窗（保留尾部若干条用于 state 快速摘要）。
  - `task_usage`：更新 `usage`。
  - `task_console_begin/task_console/task_console_end`：更新 `console_meta` 与尾部 `console` 文本快照。
- **持久化**：把事件写进 `TaskEventLog`（`events.jsonl`）；在关键节点（检查点打开/解决、步骤切换、产物交付、状态变化）与节流派写 `session.json` 的 `task_state`（`status, task_id, task_name, flow, usage, cards, rail, signals, console_meta, console 尾部, checkpoint, data` 等，路径用相对值）。
- 终态前 `event_log.flush()` 并保存最终 `task_state`，确保“任务刚结束立刻刷新”也不会丢最后几条事件。

### 4.3 查询、SSE 与重启恢复
- `GET /api/task/{sid}/state`：内存活运行直接返回实时视图；无内存运行（后端重启过或历史会话）从 `session.json` 的 `task_state` 恢复返回，另带 `alive`（是否活内存运行）与 `events_count`。
- `GET /api/session/{sid}`（task 会话）：返回 `{..., task_state, task_live, events: [...], task_event_count, lineage, handoff_files}`。若该任务正在内存中跑，`events` 从内存游标序列返回并尽量包含 `events.jsonl` 已落盘内容；若后端重启导致内存无运行，则从磁盘 `events.jsonl` 完整读出返回（**这就是刷新不丢详细历史的关键**）。前端收到后清空并用统一 reducer 顺序重放 `events`。
- `GET /api/task/{sid}/events?since=N`：SSE 推送内存或磁盘游标 `>= since` 的事件，空闲每 15 秒发 `: ping\n\n`；运行已进入终态且游标追到末尾后发送 `{"type": "task_stream_end", "status": ...}` 并关闭流。重启后对已落盘会话同样支持一次性回放流并关闭。
- 应答与导入：
  - `POST /api/task/{sid}/respond` `{text, fields}`：`text/choice` 用 `handle.answer_checkpoint`；`form` 模式传 `fields` 字典（白名单过滤/由框架 `validate_form_values` 统一校验合并；返回 `{ok, ignored_keys}`）。任务未处于等待应答状态时返回 409。
  - `POST /api/task/{sid}/import_input_data` `{filename}`：从会话 `uploads/filename` 读文本（拒绝路径分隔符与 `..`），调 `fw.parse_task_form_import(entry, filename, text)` 与 `handle.apply_form_import(...)`，返回 `{ok, values, notes, ...}`，同时框架发出的 `form_draft` 事件自动推给前端。

---

## 5. Manager（应用层特色功能，双路接入口）

### 5.1 会话与目标标识
Manager 挂在任意会话（chat 或 task）的 `sid` 上，由 `AppServices` 统一管理：中继队列 `RelayQueue`、每个 target 独立的 Manager 对话历史、并发锁，均持久化到对应会话目录下（如 `manager_state.json` 存 relay 队列导出与对话摘要记录），后端重启后排队消息不丢、还能继续撤销。

### 5.2 harness（`host/manager/harness.py`）
- 对 task 目标：上下文里只放 Tracker `brief`（`phase/headline/progress_text/metrics/manager_hints`，经 `fw.resolve_status_tracker(entry)` 实例化并持续 `feed` 事件与 `data_snapshot`；重启恢复时把 `events.jsonl` 重放给 Tracker 重建状态）+ 受限的最近活动行（例如最近 8~12 条非空 progress 摘要，每条截断到约 120 字）+ 检查点/步骤状态。总字符数设硬上限（例如 6000~8000 字符，超出裁剪），**不灌原始 `events.jsonl` 或完整大日志**。
- 对 chat 目标：上下文只放当前是否在生成（`busy`）、最近一轮简短摘要（用户问题截断 + 最近几条工具名/结果摘要），不塞整个 `messages` 列表。
- 系统提示词明确四件事：① 答进度只看给定 brief 与按需查询工具，简明扼要、不知道就说不知道；② 用户指示/提案明确时才调 `propose_relay`；③ 用户表述模糊或指代不清时**直接向用户追问澄清，绝不调 `propose_relay`**；④ 用户反悔想撤回时调 `cancel_relay`，严格按工具返回结果如实回复（已投递就说无法撤回、建议补充纠正）。

### 5.3 工具与执行流（`host/manager/service.py`）
Manager 自身用一次受限的 OpenAI 工具循环（工具列表固定 4 个）：
1. `get_status()` → 返回 harness 精简快照（phase、headline、step 进度、metrics 等）。
2. `get_activity_lines(limit)` → 返回最近若干条活动行（上限保护）。
3. `propose_relay(text)` → `relay.propose(target, text)`，返回 `{ok, relay_id, status: "queued", duplicate}`。只有明确指示才会调用。
4. `cancel_relay(relay_id)` → `relay.cancel(target, relay_id)`，返回结构原样透传给模型做如实回答。

Manager SSE（`POST /api/manager/{sid}/chat`）向前端发：`turn_start` → 可选 `thinking` 片段 → `final_answer`（`content` 最终文本；若本轮成功 propose/cancel，附带 `action` 结构 `{type: "propose_relay"/"cancel_relay", ...}` 方便前端即时刷新 relay 卡片）/ `error`。
chat 侧接入口：chat 运行时 `AgentRunner` 的轮间钩子调用对应 `RelayQueue.drain("chat:<sid>" 或 sid)` 把文本注入下一轮模型输入并产生确定性送达提示；chat 空闲时若 Manager 或用户直接发了要立即执行的中继指令，应用层可立即起新一轮 `run_turn`。target 键统一约定：会话本身的 `sid` 就是 `RelayQueue` 的 target 字符串（chat 与 task 的 sid 各自唯一），后端内部映射到对应链路注入。

### 5.4 Manager 路由
- `GET /api/manager/{sid}/state` → `{phase, phase_label, relay: {active, pending, items: [{id, text, status, created_at, delivered_at, cancelled_at, delivery_info}]}, history: [{role, content}]}`（`history` 为当前用户最近 20 条问答记录，来自持久化 `manager_state.json`；前端切会话/刷新或历史变化且不在流式回答中时据此重绘 Manager 面板）。
- `POST /api/manager/{sid}/chat` `{message}` → SSE 流。
- `POST /api/manager/{sid}/relay/cancel` `{relay_id}` → 直接调 `RelayQueue.cancel`（前端按钮即时撤回，不必绕一次 LLM），返回原子撤销结果。

---

## 6. 外部 Agent 专属端口（`agent_server.py` + `agent_mcp.py`）

### 6.1 服务构成与隔离
`create_agent_app(services, token_validator)` 构造**独立 FastAPI 实例**（与 GUI `app` 完全分开），在 `app_main.py` 里用第二个 uvicorn `Server` 跑在独立端口（默认 8322，配置段 `agent_server: {enabled, host, port}`）。
只开放：
- `GET /guide`：返回 Markdown（`text/markdown; charset=utf-8`），动态列出当前注册的工具名、参数说明、read/act 权限要求、典型工作流（建 task 会话 → 上传或 handoff → start → 轮询/流式看进度 → 必要时 respond → 取产物下载链接）与安全规则。**说明书中提到的工具名集合必须与 MCP `list_tools` 完全一致**（从同一工具注册表生成或测试对账）。
- `GET /hello`：返回 JSON 自述（`{"name": ..., "version": "3.0", "mcp_url": "/mcp", "guide_url": "/guide", "auth": "Bearer token (read|act)", "tools_count": ...}`）。
- `/mcp`：FastMCP `streamable_http_app()` 挂载（支持 POST/GET streamable-http 与 session header）。

### 6.2 token 分级鉴权
- 配置来源（优先级从高到低）：环境变量 `CAD_AGENT_ACT_TOKEN` / `CAD_AGENT_READ_TOKEN`；本机 `host/agent_tokens.json`（gitignore，模板见 `host/agent_tokens.json.example`）；配置段 `agent_tokens`（`settings.local.json` 覆盖 `settings.json`）。格式统一为 `{"read": "<read token>", "act": "<act token>"}`。构造 `agent_server` app 时也支持直接传 `tokens={"read": ..., "act": ...}` 参数便于测试注入。
- 中间件对**所有 `/mcp` 请求**检查 `Authorization: Bearer <token>`：无 token/未知 token 返回 401；当完全没配置任何 token 时返回 503（拒绝裸奔服务）。`/guide` 与 `/hello` 不强制 token（方便外部 agent 先读说明）。Host 头白名单从 `agent_mcp_allowed_hosts` 读取（默认放行本机回环；跨机访问时按模板注释配置）。
- token scope 通过 `contextvars.ContextVar` 写入当前请求上下文。MCP 写工具（建会话、上传文本输入、启动任务、应答、停止、handoff 等）执行前检查当前上下文 scope == `"act"`，否则抛出明确权限错误（read token 调写工具被拒）。读工具（`catalog`、列 task 会话、读状态、读最近活动/事件摘要、列产物清单）`read` 与 `act` 都可用。

### 6.3 MCP 工具集（全部进程内直调 `AppServices`）
工具名建议固定清晰（`agent_mcp.py` 注册，`/guide` 同源生成）：
- 读工具：`get_catalog()`（任务清单与各自 `inputs` 说明）、`list_sessions()`（**只列 task 会话**）、`get_task_status(session_id)`、`get_task_activity(session_id, limit=30)`（精简活动行）、`list_artifacts(session_id)`。
- 写工具（需 `act`）：`create_task_session(task_id="", title="")`、`upload_input_text(session_id, filename, content)`（写参数/文本文件进 uploads，扩展名白名单且纯文件名）、`handoff_from_session(target_session_id, source_session_id, files=None)`、`start_task(session_id, task_id)`、`respond_task(session_id, text="", fields=None)`、`stop_task(session_id)`。
- 工具 `description` 写清前置条件与常见错误（例如“会话必须先是 task 会话、必须处于 waiting 才能 respond、起任务前确保必要输入文件已上传或 handoff”）。MCP `instructions` 写一份自包含作战手册：五步上手流程、read/act 权限差异、分段工作流建议、不要尝试读内部文件。
- 安全：`artifact` 下载/读取类工具（或 `/guide` 指引下载走带鉴权的接口或返回产物文本/清单由会话权限控制——注意独立 agent 端口**不额外开任意文件下载 HTTP 路由**，以保持“只做 MCP + 两个 HTTP 页面”的约定；外部 agent 需要产物内容时通过只读 MCP 工具读取白名单产物文本/摘要，禁止读 `session.json`、`events.jsonl`、`.task.lock` 与越界路径）。主 GUI 端口上已删除 `/api/agent/*` 与 `/mcp`，并删除 host/agent_api.py（旧文件已删） 与 `chat/skills/task_mcp.md`。

---

## 7. `chat/` 对话链路（应用层内的独立子系统）

- `chat/` 只服务对话路（chat）：`action_agent.py`（`AgentRunner` LangGraph 循环、工具调用、权限策略、`stop()`、`set_zwcad_bindings`）、`tools.py`、`mcp_tools.py`、`zwcad_bridge.py`、上下文压缩器等。
- **包导入规范化**：chat 内部互相引用一律 `from chat.xxx import ...`（或相对 import），禁止裸 `import tools`；独立子进程脚本 `chat/zwcad_mcp_server.py` 顶部把仓库根 `R` 插入 `sys.path` 后使用 `from chat.xxx import ...`。
- **与框架零依赖**：`chat/` 不 import `framework` 或 `tasks`（`SKILLS_DIR`、`NOUNS_DIR` 在 `chat/` 内自己定义为 `chat/skills`、`chat/nouns`）。技能/名词目录查询接口 `/catalog/skills`、`/catalog/nouns` 由应用层从 `chat` 目录读取。
- **Manager 轮间信箱钩子**：`AgentRunner.run_turn` 在每次准备向模型发请求的循环边界调用一个可选的 `inbox_hook`（由宿主为 chat 会话注入），返回的补充文本作为新的 user 消息加入本轮消息列表并发出事件/回调做确定性回执，使 Manager 中继在 chat 忙时也能自然进入下一轮而不打断当前工具调用。
- ZWCAD 绑定仍属 chat 会话自身状态，落盘在 chat `session.json` 的 `zwcad_bindings` 中。

---

## 8. 前端（`host/static/`）：原生 ESM 与红线保持

### 8.1 文件组织（无打包工具、无 npm 运行时依赖）
- `index.html`：保留内联 50 个 `<symbol>` SVG sprite、4 处 logo 图片引用、主要 DOM 骨架（顶栏统计、`#managerFab`/`#managerPanel`、侧栏、`#chatInner`、`#taskConsole`、`#taskRail`、`#taskInputModal`、任务选择弹窗、设置弹窗、ZWCAD 弹窗、灯箱、`#accessOverlay` 登录遮罩）。登录遮罩扩展为用户名密码输入（并保留 Access ID 兼容输入方式）。新增「分段接续」按钮/弹窗与解释器设置标签页（admin 可见）。
- 脚本加载：`<script src="/markdown.js"></script>` 先加载（设置 `window.renderMarkdown`；ES 模块里通过 `window.renderMarkdown(...)` 调用，**绝不声明同名顶层函数导致自递归**），随后 `<script type="module" src="/js/main.js"></script>`。`server.py` 提供 `/js/{path}` 静态路由（只允许 `host/static/js/` 下的 `.js` 文件，`resolve` 前缀防穿越）。
- 模块划分（纯逻辑与 DOM 分离，纯逻辑模块顶层不直接访问 DOM，便于 Node `node --test` 直接 import）：
  - `js/core/icons.js`：`TRACE_ICON_IDS`、`TRACE_KINDS`、`traceIconFor`/`stripTraceMarker`、`iconHtml`、`iconLabel`、`LOGO_LIVE_HTML`、`LOGO_STILL_HTML` 等。
  - `js/core/forms.js`（纯逻辑）：表单 schema 归一、`visible_when` 求值、导入草稿合并（屏幕值优先）、客户端基础校验（required/min/max/select 选项）。
  - `js/core/workflow.js`（纯逻辑）：`groupRailItems`、`normalizeRailItem`、步骤状态与 outcome 归类（含 `not_delivered`）。
  - `js/core/trace.js`（纯逻辑）：七类 `task_progress` 归类、marker 剥离正则、控制台行缓冲上限与 `console_meta` 归约、顶栏 token/上下文/速度计算纯函数。
  - `js/core/reducer.js`（纯逻辑）：任务状态 store 与 `reduceTaskEvent(state, ev)` —— **实时 SSE 和刷新后 `events` 全量重放共用这一个 reducer**，输出需要渲染的增量或供渲染器订阅。
  - `js/api.js`：`fetch` 封装（JSON/上传/401 处理）、SSE 读取器。
  - `js/util.js`：DOM/展示辅助（`$`、`el`、`escapeHtml`、`renderMarkdown`、`toast`、模态框/灯箱、滚动与输入框自适应、顶栏 token/速度统计绘制等），被各 DOM 模块共用。
  - `js/trace.js`、`js/workflow.js`、`js/forms.js`：DOM 渲染层，分别渲染中间列过程流/思考流、右侧 rail/参数卡/命令行面板、表单弹窗（wizard 分页/flat 平铺、10 种字段控件、`custom` 控件渲染、导入与 `form_draft` 回填）；`CUSTOM_WIDGETS` 注册表与 `registerCustomWidget` 在 `js/forms.js`。
  - `js/chat.js`：chat 消息气泡、工具行、附件上传与图片预览、ZWCAD 绑定交互、SSE 消费。
  - `js/manager.js`：Manager 悬浮面板（快捷问句、阶段 chip、relay 卡片列表带撤回按钮与 delivered/cancelled 状态、SSE 对话流）。
  - `js/settings.js`：LLM、多 LLM、长期记忆、技能/名词目录、解释器槽位管理（非 admin 隐藏管理员标签页）。
  - `js/handoff.js`：分段接续弹窗（拉候选上游会话、展示匹配/缺失文件、选择后调 handoff 接口、显示血缘 lineage 提示）。
  - `js/auth.js`：登录遮罩（用户名+密码登录 / Access ID 兼容）、`me` 角色信息与按钮显隐。
  - `js/main.js`：应用启动装配（检查登录 → 拉会话列表 → 绑定按钮事件 → 打开会话时 chat 走 `turns` 渲染、task 走 `events` 重放或接实时 SSE）。

### 8.2 三条红线的具体落实
1. **logo 与 sprite**：`index.html` 中 `<symbol>` id 全集与 4 个 logo URL 一字不动；sprite 内无 `<image>`/外部图片；每个 symbol 仍被 `TRACE_ICON_IDS` 或页面/JS 引用；图标查表映射 `TRACE_ICON_IDS` 保持原表。
2. **右侧 workflow**：步骤分节 `groupRailItems` 的展开规则（`deliverable` 或有产物可展开、当前步默认展开、手动 toggle 优先、无交付物无产物静态表头）、`kind:"input"` 项的“填写参数 / 全部用默认值 / 输入数据（只读）”交互、参数卡 `#railCards` 原地更新、`#railUsage` 统计行、命令行面板切换与按钮行为全部保持。终态新增 `not_delivered` 显示为“未交付收束”（友好提示，不算红色崩溃报错）。
3. **详细上下文显示与监测**：
   - 顶栏 `statPrompt/statCompletion/statCtx/statSpeed` 四个值统一为「最近一次模型调用」的单次口径：task 取 `state.usage.last_*`，chat 取 `llm_speed` 事件并随轮次落盘 `last_llm`、刷新后由 `GET /api/stats/{sid}` 恢复（估算前缀 `≈`、`.live` 高亮、相邻 `task_usage` 差值算任务速度保持）；chat 的本轮累计留在回答下方的 meta 行；
   - 思考块（thinking channel `<details>` 折叠摘要字数 + 双帧 logo 徽章）与答复正文流式块、`task_progress` 七类分类与结论直显/业务详情折叠、心跳行原地更新与“生成中 Ns”计时合并、工具行与参数/结果展开、`usage` 与右栏合计、错误/停止状态、路径遮罩 `maskServerPaths` 全部保留；
   - 此外 `GET /api/task/{sid}/state` 附带 `context_stats`（`peak_prompt/peak_context` 等），在 `#railUsage` 或顶栏上下文卡片的悬停提示里展示峰值上下文，让原本只落盘的峰值数据对用户可见。

---

## 9. 路由总表（GUI 主端口 `server.py`）

| 分类 | 路由 |
| --- | --- |
| 认证 | `POST /api/auth/login`、`POST /api/auth/logout`、`GET /api/auth/me`、`POST /api/access`、`GET /api/access/check` |
| 会话与统计 | `POST /api/session`、`GET /api/sessions`、`GET /api/session/{sid}`、`PATCH /api/session/{sid}`、`DELETE /api/session/{sid}`、`GET /api/stats/{sid}` |
| 上传与文件 | `POST /api/upload/{sid}`、`GET /api/uploads/{sid}`、`GET /file/{sid}/{filename}`（uploads 下载）、`GET /download/{sid}/{filename}`（outputs 附件下载）、`GET /preview/{sid}/{filename}`（outputs 内联预览）、`GET /api/task-assets/{task_id}/{relpath}`（任务包图片，限图片扩展名） |
| ZWCAD | `GET /api/zwcad/documents`、`GET /api/zwcad/selection`、`GET/POST /api/session/{sid}/zwcad_bindings` |
| 聊天 | `POST /api/chat/{sid}`（SSE，断开不杀 worker）、`GET /api/chat/{sid}/events`（刷新后 SSE 续流）、`POST /api/chat/{sid}/stop` |
| 任务 | `GET /api/tasks`、`POST /api/task/{sid}/start`、`GET /api/task/{sid}/events`、`GET /api/task/{sid}/state`、`POST /api/task/{sid}/stop`、`POST /api/task/{sid}/respond`、`POST /api/task/{sid}/import_input_data`、`GET /api/task/{sid}/handoff/candidates`、`POST /api/task/{sid}/handoff` |
| Manager | `GET /api/manager/{sid}/state`、`POST /api/manager/{sid}/chat`（SSE）、`POST /api/manager/{sid}/relay/cancel` |
| 设置（均 admin） | `GET/PUT /api/settings`、`POST /api/settings/models`、`POST /api/settings/test`、`GET/PUT /api/settings/memory`、`GET/PUT /api/multi-llm`、`POST /api/multi-llm/test`、`GET/PUT /api/settings/interpreters`（及解释器探测接口 `POST /api/settings/interpreters/probe`） |
| 目录 | `GET /catalog/skills`、`GET /catalog/nouns` |
| 页面与静态 | `GET /`、`GET /login`（或直接前端遮罩复用 `/`）、`GET /style.css`、`GET /markdown.js`、`GET /app.js`（可 410 或重定向到 main.js，推荐不再提供单文件 app.js 而提供 `/js/...`）、`GET /js/{path:path}`、4 个 logo 路由 `/umi-logo-orbit-refined.png`、`/umi-logo-orbit-refined.svg`、`/umi-logo-orbit-gray.svg`、`/umi-logo-still-gray.svg` |

**明确不在 GUI 端口出现的路由**：`/mcp`、`/api/agent/hello`、`/api/agent/catalog`、`/api/agent/*`（外部接入只在独立 agent 端口）。文件下载/预览/任务图片路由同样校验会话 `owner` 归属与路径防穿越（`..`、`/`、`\` 一律拒绝文件名参数）。
