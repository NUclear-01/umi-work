# 13 · 外部 agent 接入层（`/api/agent/*`）

> 同一进程里有两个入口、一个能力面：HTTP（`/api/agent/*`）与 MCP（`/mcp`）。
> MCP 只是协议外壳：`agent_mcp.py` 的工具直接调用 HTTP 层的处理函数，不复制语义。

## 为什么单独一层

GUI 的 `/api/*` 是给**人**用的：浏览器 cookie 鉴权、闸门应答里塞着表单归一化、
事件流是"刷新页面能接回来"的 SSE。别的 agent 要接进来，问的是三件事：
**我能看见什么、我能做什么、我做完了世界变成什么样**。这一层就是那层翻译。

三条不妥协的约束：

1. **写操作一律回环调用服务自己的 `/api/*`。** 闸门有 `form`/`guide`/`multi_guide`/
   `choice`/`text` 五种形态，还带字段白名单、label 反查、分页字段合并——
   在接入层复制一份，它和 GUI 那份迟早漂移，症状是"agent 答了，任务却干等"。
2. **没配 token 就整层关闭**（`503`）。这层能启停任务、能替人回答人在环闸门，
   默认敞开等于把方向盘焊在门外。
3. **代答必须留痕**：外部 agent 回答闸门、上传文件、导入参数时，先往事件流播一条
   `🤖 …`，人在界面上看得见"这句不是我说的"。假装是人本人的回答，是这层最不该犯的错。

## 开起来

`settings.json` 根上加（或环境变量，改完**不用重启**，按 mtime 重读）：

```json
{ "agent_tokens": { "read": "给观测方的串", "act": "能替你做决定的串" } }
```

环境变量：`CAD_AGENT_READ_TOKEN` / `CAD_AGENT_ACT_TOKEN`。
两把**必须分开**：只读 token 泄漏了谁也只能看；能操作的那把单独管、随时可换。

请求头：`X-Agent-Token: <token>`（也认 `Authorization: Bearer <token>`）。

**要把这套接给别的 agent**：`python devtools/make_handoff.py` 生成 `HANDOFF.local.md`
（模板是版本库里的 `AGENT_HANDOFF.md`，只含占位；生成件填好地址与两把 token、且**自洽**）。
交接时**只发那一份文件** —— 别让对方自己去翻 json、拼地址。生成件已 gitignore。

## 端点

| 方法 | 路径 | 要的 token | 给什么 |
|---|---|---|---|
| GET | `/api/agent/hello` | 无 | 能力清单 + **MCP 挂载情况**（`mcp{path,groups,tools}`）+ `upload_by_path`（能不能用 `path` 搬服务端本机文件）+ 建议动线（不含数据；接入第一步读它） |
| GET | `/api/agent/catalog` | read | **可跑的任务清单**（`task_id` / 名称 / 变体 / 有无表单 / 步数 / 交付物名单）+ 占用额度；`task_id` 只能从这里取 |
| GET | `/api/agent/catalog/{task_id}` | read | **单条任务的说明书**（不启动就能读）：步骤构成、哪步由模型驱动（**可能**问人）、哪步开命令行、交付哪些文件（含可选） |
| GET | `/api/agent/sessions?limit=&task=` | read | 会话列表（含每条的产物计数）：跨会话取产物、复用上一次的输入从这里起步 |
| GET | `/api/agent/tasks` | read | 所有在跑/挂起任务：状态、待答闸门、token 用量 |
| GET | `/api/agent/session/{sid}/artifacts` | read | **可取走的产物清单**：`path`（相对会话目录）/ `bytes` / `kind`(`deliverable`\|`session`\|`work`) / `mtime` |
| GET | `/api/agent/session/{sid}/artifact?path=&text=&max_mb=` | read | **取一个产物**：默认回 `b64`；`text=1` 回 `content`；越界 403、超限 413、二进制配 `text=1` 回 415 |
| GET | `/api/agent/session/{sid}/state` | read | 一次拿全：步骤、判据摘要、待答闸门、交付物、试算统计 |
| GET | `/api/agent/session/{sid}/events?since=&wait=&limit=` | read | **增量拉事件**（agent 不用处理 SSE）；`wait` 最多挂几秒 |
| GET | `/api/agent/session/{sid}/console?since=&tail=` | read | 命令行面板原文（工具链 stdout） |
| GET | `/api/agent/session/{sid}/gate` | read | 只看当前待答闸门：问题、形态、`options[{value,label}]`、表单字段键与默认值；活 run 不在就读**落盘那份** |
| POST | `/api/agent/session` | act | 新建会话，返回 `sid` |
| POST | `/api/agent/task/{sid}/start` | act | 启动任务 `{"task_id":"<catalog 里的 id>"}`（**没有默认值**） |
| POST | `/api/agent/task/{sid}/answer` | act | `{"text":"1"}` 或 `{"fields":{"字段键":"值", …}}` |
| POST | `/api/agent/task/{sid}/upload` | act | 往会话 `uploads/` 放文件：`{"b64": …, "name": …}` 总能用；`{"path": 服务端本机绝对路径}` **默认关闭**，见下 |
| POST | `/api/agent/task/{sid}/input_data` | act | 解析 `uploads/` 里那份参数文件作为本轮输入基底：`{"filename": …}` |
| POST | `/api/agent/task/{sid}/stop` | act | 请求中止 |

**读操作直接进程内取**（`TASK_RUNS` + 会话目录），不绕 HTTP；
**状态视图复用 `server.task_view_state()`** —— 与前端"对账"用的是同一份真相，
否则会出现"agent 看到的和界面看到的不一样"那种最难查的 bug。

`upload` 的 `path` 能把服务端可读的文件搬进会话，所以**默认关闭**：服务端要在
`settings.local.json` 里配 `agent_upload_roots`（目录白名单），没配或越界一律 403。
接入方先读 `hello.upload_by_path` 就知道该走 `path` 还是 `b64` —— 远程客户端本来也只有
`b64` 这一条。判目录**先于**判文件存在：白名单外的路径不会收到"文件不存在"，
那同样是一条信息。上限是 `server.MAX_UPLOAD_BYTES`（50MB），空文件与超限直接报错。

## 典型回路

```bash
TOK=***              # 可操作 token
BASE=http://127.0.0.1:8321

# 1. 有没有任务在跑 / 在等人
curl -s -H "X-Agent-Token: $TOK" $BASE/api/agent/tasks | jq '.waiting'

# 2. 没有就开一条：先建会话，再启动
SID=$(curl -s -X POST -H "X-Agent-Token: $TOK" $BASE/api/agent/session | jq -r .session_id)
curl -s -X POST -H "X-Agent-Token: $TOK" -H 'Content-Type: application/json' \
     -d '{"task_id":"demo_hello_gate"}' $BASE/api/agent/task/$SID/start

# 3. 边跑边看（游标自己存；心跳、每轮小结、过程行都在这些事件里）
CUR=0
curl -s -H "X-Agent-Token: $TOK" "$BASE/api/agent/session/$SID/events?since=$CUR&wait=20" \
  | jq -r '.events[] | select(.type=="task_progress") | .content'

# 4. 挂了闸门：先读清楚该回什么，再回
curl -s -H "X-Agent-Token: $TOK" $BASE/api/agent/session/$SID/gate \
  | jq '{mode:.gate.mode, prompt:.gate.prompt, options:.gate.options, field_keys:.gate.field_keys}'
curl -s -X POST -H "X-Agent-Token: $TOK" -H 'Content-Type: application/json' \
     -d '{"text":"1"}' $BASE/api/agent/task/$SID/answer
```

`choice` 回 `{"text":"1"}`（回 `value` 或 `label` 都认，服务自己会归一）；
表单类闸门回 `{"fields":{…}}`，字段键以 `gate.field_keys` 为准——
白名单外的键**不静默采纳也不静默丢**，会以 `ignored_keys` 原样回给你。

## 监测到的"前后端信息"分别是什么

| 事件类型（`/events` 里） | 来源 | 内容 |
|---|---|---|
| `task_step` / `task_status` | 后端 | 第几步、状态变化 |
| `task_progress` | 后端→前端时间线 | 心跳、每轮小结、提交新事实、空转提醒、收束结论、过程行 |
| `task_timing` | 后端 | 每次工具/请求的耗时与 `out_chars`（同一份数据也落 `<会话>/timings.jsonl`） |
| `task_console*` | 工具链 stdout | 工程脚本与批处理原文 |
| `checkpoint` / `checkpoint_resolved` | 人在环 | 闸门问题原文 + 谁答的（外部代答有 `🤖` 那条相邻） |
| `task_reasoning` | 模型 | 思考增量 |
| `task_usage` | 后端 | 累计/单次 token |
| `task_artifact` / `task_data` | 后端 | 交付物与写回的数据 |

## MCP 层（同一个能力面的第二个入口，启动时广播）

同一个进程里另挂一条 **MCP streamable-http**：`http://<host>:8321/mcp`。
它**不复制任何语义**——每个 MCP 工具都是 `agent_api` 那个处理函数的直接调用
（`agent_mcp.py`），所以 HTTP 与 MCP 不可能行为不一致。测试钉住"工具数必须等于端点数"。

**广播有两份**：人读的是启动横幅（地址 / 能力组 / 工具数 / token 配了没），
机读的是 `GET /api/agent/hello` 的 `mcp` 段（不用 token）。两者数据同源
（`agent_api.MCP_STATE` ← `agent_mcp.describe()`），不会一边说挂了、另一边说没挂。

### 能力分组（chat 的位置已经留好）

`agent_mcp.GROUPS` 是"组名 → 注册函数"的表。`task` 组在 `agent_mcp.py` 里；
以后加 chat 组**只需新建** `agent_mcp_chat.py` 并导出 `register(mcp) -> int`，
挂载时自动发现（文件不在就安静跳过，坏了只响一声、不带走 task 组）。
鉴权与 token 捕获在外层 ASGI，与组无关，新组不必也不许碰鉴权代码。

| MCP 工具 | 对应端点 | token |
|---|---|---|
| `list_capabilities` | `GET /hello` | 无 |
| `list_catalog` | `GET /catalog` | read |
| `task_manifest` | `GET /catalog/{task_id}` | read |
| `list_sessions` | `GET /sessions` | read |
| `list_tasks` | `GET /tasks` | read |
| `task_state` / `task_events` / `task_console` / `task_gate` | 同名端点 | read |
| `list_artifacts` / `fetch_artifact` | `GET .../artifacts` / `.../artifact` | read |
| `create_session` / `start_task` / `answer_gate` / `stop_task` | 同名端点 | act |
| `upload_file` / `import_input_data` | `POST /task/{sid}/upload` / `/input_data` | act |

`start_task(sid, task_id)` 的 **`task_id` 没有默认值**：默认值会把某个具体任务的名字
变成服务协议的一部分（原来写死过），接入方先读 `list_catalog` 才是对的动线。

**token 走请求头，不是工具参数**（`X-Agent-Token` 或 `Authorization: Bearer`；
客户端不支持自定义头时可用 `?token=...`）。做成参数会被客户端记进对话记录，
等于把凭据抄进日志——这条有测试守着。工具失败一律回结构化 JSON
（`{"error":"http_403","detail":"只读 token 不能执行这个操作…"}`），不抛 traceback，
与 `mcp_tools.py` 里 ZWCAD 那套约定一致。

客户端配置样例：

```json
{ "mcpServers": {
    "umi-work": {
      "url": "http://127.0.0.1:8321/mcp",
      "headers": { "X-Agent-Token": "<act 或 read token>" }
    } } }
```

### 产物可调度性（外部 agent 拿走的到底是什么）

`kind` 三档，接回去的优先级也不同：`deliverable`（右栏登记过的交付物，在 `outputs/`）
＞ `session`（会话根目录的文件）＞ `work`（任务工作目录里的**中间件**：试算阶梯、
状态 json、工程图 —— 给追溯用，不是交付物）。清单**只按后缀白名单收**，
不认任何任务名：以前这里硬编码过某个具体任务的产物前缀，等于把任务侧的内部命名规则
写进公开接入层，而且换个任务的产物就看不见（现在示例任务的 `report.txt` 同样取得到）。

三条硬规矩（`artifact` 端点）：路径必须落在该会话目录内（越界 403，绝对路径 400）；
默认 20MB 上限、`max_mb` 最多 100（超限 413，避免把几十 MB 的 DXF 变成 base64 灌进
对方上下文）；`text=1` 只给文本，二进制会 415。`uploads/` 不进清单（那是输入，不是产物）。

Python 侧：

```python
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

async with streamablehttp_client("http://127.0.0.1:8321/mcp",
                                 headers={"X-Agent-Token": token}) as (r, w, _):
    async with ClientSession(r, w) as s:
        await s.initialize()
        print((await s.list_tools()).tools)
```

**先跑自检再写代码**：`python devtools/agent_probe.py` —— 只用标准库、只用只读 token、
**绝不启动任务**，一次跑完"自述 → 目录 → 会话 → 产物清单 → 真取一个字节 → MCP 握手 →
工具列表"七步，卡在哪一步一眼可见。反复跑没有副作用。

挂载的三条硬约束：

1. **内层路径必须是 `/`**。FastMCP 的子应用默认自己挂在 `/mcp`，被 mount 到 `/mcp`
   就变成 `/mcp/mcp`：`/mcp` 回 307、`/mcp/` 回 404，客户端只吐一个包成一坨的
   exception group，完全看不出是路径问题。
2. **Starlette 不把 lifespan 传给被 mount 的子应用**，而 MCP 的会话管理器必须在
   lifespan 里起任务组。忘接的后果是"连上之后所有请求永远挂着"；
   `mount_mcp_into()` 里显式把子应用 lifespan 串进父应用。
3. **`Host` 要过 DNS-rebinding 校验**。FastMCP 默认只放过 localhost / 127.0.0.1，
   于是**从另一台机器连 `http://<局域网IP>:8321/mcp` 会回 421 + `Invalid Host header`**
   —— 服务活着、token 也对，症状却像"MCP 没挂"，最容易白排查半天。
   放行办法是在 `settings.json` 配 `agent_mcp_allowed_hosts`（支持 `*` 通配）：

   ```json
   { "agent_mcp_allowed_hosts": ["192.168.x.*:8321", "<your-host>:8321"],
     "agent_mcp_allowed_origins": [] }
   ```

   别写 `*` 直挂公网：这道校验挡的是"浏览器里某个网页驱动你本机的 agent"。
   要公网就在前面加反代 + TLS + 限流。守门：`test_cross_machine_deployers_can_open_the_mcp_host_gate`。

## 状态读法

`GET /session/{sid}/state` 必须照宿主 `/api/session/{sid}` 的规则来：
**有活 run 就以 `run.state_dict()` 为准**，缓存里没有 `status` 就回读磁盘。
不这么做会出现"任务明明完成了、状态却读不到"：缓存还是**建会话时**那份空
`task_state`，跑完只写了磁盘。agent 看到"读不到"最常见的反应是**重跑一遍**。
守门：`test_state_never_reads_stale_as_missing`。

## 已知边界

- **单任务**：服务本来就限制"同时只允许 1 个挂起任务"（还有跨进程文件锁），
  接入层不绕开它，第二个 `start` 会被 `409` 挡回并说明谁占着。
- **闸门语义以 `server.respond_checkpoint` 为准**：接入层不判断"该回什么"，
  也不替你决定要不要继续迭代——那是任务策略（`flow.yaml` + 闸门）的事。
- **鉴权是"知道 token 就能用"**：够用但粗糙，没有按会话/按操作范围的细粒度。
  要暴露到公网得先加一层反代做限流与 TLS，别直挂。
- `hello` 不要 token：它只说"该怎么接"，不含任何业务数据。
