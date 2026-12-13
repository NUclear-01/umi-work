# 交给外部 agent 的接入简报（UMI Work 任务服务）

<!-- TEMPLATE-ONLY-BEGIN：这一段只给仓库读者看，生成器会整段剥掉 -->
> **这一份是模板**（进版本库，不含凭据）。交给对方的是生成件 **`HANDOFF.local.md`**：
> `python devtools/make_handoff.py` 把下面的 `{{BASE_URL}}` 等占位换成真实地址与两把 token。
> 为什么生成而不是手抄：手抄的第二份必然漂，而最容易漂的恰恰是凭据和地址这两行。
<!-- TEMPLATE-ONLY-END -->

> 读者：**你要驱动这台机器上的 UMI Work 任务服务**。**这份自洽**：不读仓库里任何别的文件，
> 也能把全部动线跑完。想深挖再读同机仓库里的 `docs/13-agent-api.md`（人读全参考）
> 与 `skills/task_mcp.md`（同一套动线的手册版）。

## 1. 服务在哪

```
Base URL   {{BASE_URL}}
HTTP 面    /api/agent/*      17 个端点
MCP 面     /mcp              streamable-http，17 个工具，能力组 task
```

对方与你**在同一台机器**，所以直接用上面的回环地址即可，不必配 Host 白名单。
数字只是此刻的快照，**以 `GET /api/agent/hello` 的实时返回为准**（它列全部端点与 MCP 工具名）。

两个入口是**同一批处理函数**（MCP 层直接调用 HTTP 层的实现），所以行为不会不一致。
用哪个都行；能挂 MCP 客户端就挂 MCP，不能就用 HTTP。

MCP 客户端配置：

```json
{ "mcpServers": { "umi-work": {
    "url": "{{BASE_URL}}/mcp",
    "headers": { "X-Agent-Token": "{{READ_TOKEN}}" } } } }
```

要启停任务、回答闸门，把上面那把换成第 2 节里的 `act` 串。

## 2. 凭据与鉴权（先做这一步）

```
只读 read   {{READ_TOKEN}}
可操作 act  {{ACT_TOKEN}}
```

- 传法只有请求头：`X-Agent-Token: <token>`（也认 `Authorization: Bearer <token>`）。
  **绝不要把 token 做成工具参数** —— 会被客户端记进会话记录。
- `read`：只能观测（目录、会话、状态、事件、产物）。
- `act`：能建会话、启动任务、回答闸门、上传文件、中止任务。
- 服务方没配 token 时整层是**关的**：回 `503` 并提示 `agent_tokens`，这不是你的错。
- `GET /api/agent/hello` 不需要 token，它只说"该怎么接"，不含业务数据。
- token 是机密凭据：别贴进公共日志、别提交进任何仓库、别转给第三方。

## 3. 动手之前先确认接得上（两条命令，零副作用）

```bash
# ① 自述：不用 token，这一步就该 200
curl -s {{BASE_URL}}/api/agent/hello | head -c 400

# ② 目录：带只读 token，拿到合法 task_id 与每条任务的交付物名单
curl -s -H "X-Agent-Token: {{READ_TOKEN}}" {{BASE_URL}}/api/agent/catalog | head -c 600
```

服务端本机还备了一个自检脚本（**只是便利，不需要拥有它**）：
`python devtools/agent_probe.py` —— 只用标准库、只用 GET、绝不启动任务，
九步逐行报成败（`hello → catalog → manifest → sessions → artifacts → 真取一个字节 → MCP 握手 → 工具列表`），
可以反复跑。**没有这个脚本也完全不影响你接入**：第 4、5 节每一步都能用 `curl` 单跑。

不通就把 `HTTP code` + `detail` 原文贴回来（见第 11 节），别自己猜。

## 4. 读侧动线（安全，随时可查）

| 步 | HTTP | MCP 工具 | 拿什么 |
|---|---|---|---|
| 自述 | `GET /api/agent/hello` | `list_capabilities` | 端点清单、MCP 是否挂载与工具名、`path` 上传开没开、建议动线 |
| 目录 | `GET /api/agent/catalog` | `list_catalog` | **合法 `task_id` 只能从这里取**（含变体条目）、每条的步数与**跑完会交付哪些文件**、占用额度 |
| 说明书 | `GET /api/agent/catalog/{task_id}` | `task_manifest` | 单条任务：**步骤构成、哪步由模型驱动（可能问人）、哪步开命令行、交付物与可选性、输入该怎么给**（不启动就能读） |
| 会话 | `GET /api/agent/sessions?limit=&task=` | `list_sessions` | 历史会话 + 每条产物数（跨会话取物从这起步） |
| 状态 | `GET /api/agent/session/{sid}/state` | `task_state` | 步骤、判据摘要、交付物、token 用量 |
| 事件 | `GET /api/agent/session/{sid}/events?since=&wait=&limit=` | `task_events` | 增量事件（心跳、每轮小结、代答留痕）。**自己存 `next` 当下次游标**；`wait=20` 挂着等比死轮询省 |
| 命令行 | `GET /api/agent/session/{sid}/console?since=&tail=` | `task_console` | 工具链的原样 stdout |
| 闸门 | `GET /api/agent/session/{sid}/gate` | `task_gate` | 问题、`mode`、`options[{value,label}]`、`field_keys` |
| 产物 | `GET .../artifacts` → `GET .../artifact?path=` | `list_artifacts` → `fetch_artifact` | 见第 6 节 |

### 4.1 启动之前能读到什么、读不到什么（重要）

**读得到**（都在 `catalog` / `task_manifest`，只用 `read` token、不占额度）：
有哪些任务与变体、每条几步、每步类型（`code` / `llm` / `collab`）、**哪步由模型驱动**
（`interactive: true` ⇒ 可能问人、可能多轮，但**不保证**问）、**哪步开命令行面板**、
**跑完会交付哪些文件以及哪些是可选**、有没有参数表单、描述与标签、占用额度。

**读不到**（只在运行时）：**哪一步真的会问你**（只有 `task_gate` 出现才算）、表单的**字段键与默认值**、
闸门的问题原文与 `options`、
需要哪个上传件的**确切文件名**（有些任务会写在步骤 `note` 里，但不保证）、
实际耗时与 token 用量。

为什么切在这条线上：字段清单是任务自己的 `form.py` **现算**的（框架刻意不认识表单函数名）。
把它抄一份进声明就有了两套真值，迟早漂。所以正确动线是：

```
task_manifest 缩小选择  →  create_session + start_task  →  task_gate 读字段键与默认值（唯一权威）
```

**别用"跑起来看看"来了解任务**：全局同时只允许 1 个挂起任务，试错要排队、还真烧模型额度。
先在 manifest 上比一比，再决定跑哪条。

## 5. 写侧动线（会真动状态，确认后再做）

```
create_session → （upload_file / import_input_data）→ start_task(sid, task_id)
   → 轮询 task_events → 有 gate 就 task_gate + answer_gate → 结束后取产物
```

三个要点：

- **`task_id` 没有默认值**，必须从 `catalog` 取。看到 `404` 先怀疑 id，不是服务坏了。
- 会话刚建时 `state` 可能还没内容；以 `events` 为准，别以"读不到"为准。
- 需要表单的任务（`catalog` 里 `has_form: true`）第一个闸门就是表单，回 `{"fields":{...}}`。
  要输入文件的任务：先 `upload_file` 放进会话 `uploads/`，之后要么在表单字段里**按文件名引用**、
  要么由任务自己去 `uploads/` 找——具体哪一种，以该任务 `gate` 的问题文案和字段说明为准。

## 6. 产物可调度性（你最终要拿走的东西）

```
GET  /api/agent/session/{sid}/artifacts                 # 清单
GET  /api/agent/session/{sid}/artifact?path=<相对路径>[&text=1][&max_mb=N]
```

清单里每个条目：`{path, bytes, kind, mtime}`。`path` **相对会话目录**，取的时候原样回传。

| `kind` | 是什么 | 你该怎么做 |
|---|---|---|
| `deliverable` | 登记过的**交付物**（会话 `outputs/` 下） | 默认只取这些 |
| `session` | 会话根目录的文件 | 一般是副本或历史版本，先比 `mtime` |
| `work` | 任务工作目录里的**中间件**（状态 json、工程图、试算阶梯） | 只在要追溯过程时取，别当交付物 |

四条硬规矩（都是服务端强制的，别绕）：

1. 只能读该会话目录内：绝对路径 `400`，越出目录 `403`。
2. 默认上限 20MB，`max_mb` 最多 100；超限 `413` —— **先看 `bytes` 再 fetch**，
   一个 10MB 的 DXF 会变成 13MB 的 base64，吃掉你整轮上下文。
3. 默认回 `b64`；文本类（`.md/.txt/.csv/.json`）加 `text=1` 直接拿 `content`；
   二进制配 `text=1` 回 `415`。
4. `uploads/` 不在清单里（那是输入，不是产物）。

跨会话取物：`list_sessions(task=<task_id>)` 找到那条会话，再用它的 `sid` 走上面两步。

## 7. 闸门怎么答

```
choice / text   →  {"text": "<value 或 label 都行，服务自己归一>"}
表单 / 分页表单  →  {"fields": {"字段键": "值", ...}}
```

- 字段键、选项值**以 `task_gate` 的返回为准**，不要照抄本文档或历史会话。
- 白名单外的键**不静默采纳也不静默丢**，会以 `ignored_keys` 原样退回 —— 看到了就改，别当成功。
- 一次闸门只解一次；重复回答会被忽略并留下噪声。
- 你的回答在界面上会标成 **「🤖 外部 agent 代答」**。这是设计，不是 bug：**不要试图伪装成操作者本人**。

## 8. 六条禁令

1. **别在 `409` 后重试**：服务同时只允许有限个挂起任务（还有跨进程文件锁）。
   `409` 会告诉你谁占着 —— 该做的是协调或先 `stop_task`，不是循环重试。
2. **"状态读不到"≠"没跑"**：绝不要因此重跑任务，重跑是最贵的错误反应。先重读 `state`/`events`。
3. **别把 token 写进工具参数**或任何会被记录的地方。
4. **别盲取大文件**：先 `artifacts` 看 `bytes`。
5. **别写死 `task_id` / 字段键 / 选项值**：全部以 `catalog` 与 `gate` 的实时返回为准。
6. **别在闸门等待期间反复 `answer`**、别在任务运行时反复 `start`。

## 9. 排障对照

| 症状 | 真相 | 动作 |
|---|---|---|
| `503` + 提到 `agent_tokens` | 服务方没配 token，整层关闭（故意的） | 找服务端配，别重试 |
| `401` | 缺 token 或 token 不对 | 检查请求头名是 `X-Agent-Token` |
| `403` | 只读 token 去操作了 / 产物路径越界 | 换 `act`；或改用清单给过的相对 `path` |
| `405` | 方法错了（写侧是 `POST`） | 看第 5 节 |
| `409` | 挂起任务额度被占 | 协调占用方，或 `stop_task` |
| `404` | `sid` 或 `task_id` 不存在 | 回 `catalog` / `sessions` 重取 |
| `413` / `415` | 产物超限 / 二进制配了 `text=1` | 换文件或去掉 `text=1` |
| `POST /mcp` 回 `307` | Starlette 的 mount 补尾斜杠 | 客户端**跟随重定向**（会带方法、请求体与未变的 Host），或直接把 URL 写成 `/mcp/` |
| `421 Invalid Host header` | MCP 的 DNS-rebinding 保护只放过 localhost | **同机接入不该遇到**；若你用 `http://<局域网IP>:8321` 连，服务端需在 `settings.json` 配 `agent_mcp_allowed_hosts` |
| MCP 连上后所有请求永远挂着 | 服务方 lifespan 没串接（服务端问题） | 报回来，这不是你能修的 |

## 10. 建议的验收顺序

| 任务 | 验什么 | 成本 |
|---|---|---|
| `demo_hello_gate` | 最小闭环：启动 → 迭代型 agent 步 → 交付 `report.txt` → 取文本产物 | 几次模型调用，秒级 |
| `demo_budget_split` | 表单闸门（`multi_guide`）、人在环三种问法、可选输入缺失、外部脚本 stdout | 中等 |
| `demo_panel_review` | 多角色协作步、确定性闸门打分、变体条目（`demo_panel_review_strict` / `_loose` 同一条流程两个结论） | 中等 |

业务任务的名字请以 `catalog` 的实时返回为准，本文档不列。
**注意额度：同时只允许 1 个挂起任务**，多个 agent 并行测试会互相撞 `409`，请排队。

## 11. 失败时请这样贴回来

一行足够定位：

```
步骤：<自检第几步 / 哪个端点或工具>
HTTP：<code>
detail：<响应里的 detail/message 原文，别转述>
sid / task_id：<有就带上>
```

## 12. 边界（超出就别硬试）

- 同时只允许有限个挂起任务；接入层不绕开这个限制。
- "闸门该回什么"由任务的 `flow.yaml` 决定，服务端不替你判断，也不会替你决定要不要继续迭代。
- 鉴权是"知道 token 就能用"的粗粒度，没有按会话/按操作的细粒度；**不要把服务直挂公网**。
- `upload_file` 的 `path`（搬服务端本机文件）**默认是关的**：服务端配了 `agent_upload_roots`
  才放行，且只放行白名单目录内的路径，越界 403。先读 `hello.upload_by_path`；
  是 `false` 就走 `{name, b64}` 那条路，它永远可用。
- 中止（`stop_task`）是**终止不是暂停**：正在跑的模型请求与子进程会被掐断，已产出的产物还在。
