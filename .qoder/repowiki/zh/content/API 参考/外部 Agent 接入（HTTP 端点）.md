# 外部 Agent 接入（HTTP 端点）

<cite>
**本文档引用的文件**
- [agent_api.py](file://agent_api.py)
- [agent_mcp.py](file://agent_mcp.py)
- [server.py](file://server.py)
- [tests/test_agent_api.py](file://tests/test_agent_api.py)
- [framework/config.py](file://framework/config.py)
</cite>

## 目录

1. [简介](#简介)
2. [项目结构与挂载位置](#项目结构与挂载位置)
3. [三条硬约束](#三条硬约束)
4. [鉴权机制](#鉴权机制)
5. [端点总览](#端点总览)
6. [只读端点逐项说明](#只读端点逐项说明)
7. [写操作端点逐项说明](#写操作端点逐项说明)
8. [产物与上传的安全过滤](#产物与上传的安全过滤)
9. [依赖关系与数据流](#依赖关系与数据流)
10. [常见问题排查](#常见问题排查)
11. [结论与集成建议](#结论与集成建议)

---

## 简介

`/api/agent/*` 是面向“其他 agent、脚本与 MCP 客户端”的 HTTP 接入层，位于 `agent_api.py`；它把同一个服务的能力用「能看见什么 + 能做什麼 + 做完变成什么样」的方式翻译给外部调用方。人类使用的 `/api/*` 是带浏览器 cookie、会话刷新 SSE、闸门表单归一化那一套；agent 要的不是界面适配，而是机器可读的能力表、任务清单、事件增量流以及受控的写操作入口。

这一层不复制服务的闸门逻辑：所有写请求最终都回环转发到宿主自己的 `/api/*`，因此行为永远和「人在 GUI 上点一次」保持一致。`agent_mcp.py` 只是在这一层外面再包一层 MCP 工具注册，每个 MCP 工具直接调用 `agent_api` 里的同名处理函数——两层的实现是同一份代码，不可能漂移。

**本节为概念性介绍，不直接分析具体源码行。**

## 项目结构与挂载位置

接入层本身由两个文件组成：

| 文件 | 职责 |
|---|---|
| [agent_api.py](file://agent_api.py) | FastAPI `APIRouter(prefix="/api/agent")`，定义全部路由、token 来源优先级、产物过滤、上传白名单、回环转发与结构化错误转换 |
| [agent_mcp.py](file://agent_mcp.py) | MCP 能力组注册表、ASGI token 捕获上下文、DNS-rebinding Host 白名单保护、在 `/mcp` 挂载子应用并串接 lifespan |

宿主侧只负责“挂载”与异常保护，不在既有业务函数里渗入 `agent_api`。测试通过扫描 `server.py` 源码来保证这一点。

```mermaid
flowchart TB
    Host["宿主 FastAPI 应用"] --> Mount["mount_agent_api(app)"]
    Mount --> Router["AgentRouter: /api/agent/*"]
    Mount --> McpMount["mount_mcp_into(app)<br/>挂载 /mcp"]
    Router --> ReadOps["只读接口"]
    Router --> WriteOps["写操作<br/>统一 _loopback_post/_loopback_file"]
    WriteOps --> OwnApi["本进程 /api/* 真实 API"]
    McpMount --> CapCapture["_token_capture 取 X-Agent-Token / Bearer / ?token"]
    CapCapture --> Router
    OwnApi --> GateLogic["闸门应答与 form 逻辑（唯一真相）"]
```

**图表来源**
- [agent_api.py:436-461](file://agent_api.py#L436-L461)
- [agent_api.py:236-270](file://agent_api.py#L236-L270)
- [agent_mcp.py:326-387](file://agent_mcp.py#L326-L387)
- [tests/test_agent_api.py:52-72](file://tests/test_agent_api.py#L52-L72)

**小节来源**
- [agent_api.py:1-20](file://agent_api.py#L1-L20)
- [agent_mcp.py:1-20](file://agent_mcp.py#L1-L20)
- [tests/test_agent_api.py:44-72](file://tests/test_agent_api.py#L44-L72)

## 三条硬约束

### 1. 写操作一律回环调自己的 `/api/*`

三个写入路由 — `POST /api/agent/session`、`/task/{sid}/start`、`/task/{sid}/answer`、`/task/{sid}/stop`、`/task/{sid}/upload`、`/task/{sid}/input_data` — 都不自己实现闸门语义，而是通过 `_loopback_post` 或 `_loopback_file` 以当前会话的 `base_url` 发起 POST，并带上 `Cookie: cad_agent_access=<ACCESS_ID>`。上游拒绝时原样返回状态码与 `detail`；网络失败返回 502；解析失败退回含前 500 字符 `raw` 的结果。

这样做的意义在于：闸门有 `form`／`guide`／`multi_guide`／`choice`／`text` 五种形态，还要做字段白名单、label 反查与 `multi_guide` 分页字段合并。任何复制品都会与 GUI 版本渐行渐远，而最危险的表现就是“agent 以为答完了，任务其实还在挂起”。

此外，`_mark_provenance` 在每个写入动作前尝试向运行中 run 的事件流追加一条 `kind=human`、内容为 `🤖 …` 的 `task_progress` 事件；失败也不拦截主流程，保证留痕尽最大努力但不因日志问题中断用户操作。

### 2. 没配 token 整层关闭，默认拒绝

`need()` 先取两份 token；若 `read` 与 `act` 都为空字符串，就直接抛出 HTTP 503，消息指向需要在配置中提供 `agent_tokens: {read, act}`。这不是“暂时不可用”的错误语义，而是“这层根本没启用”，接入方应按 503 走重试与排障分支。

测试覆盖了该断言：即使传任意 token，只要未配置就应被拦下，否则等于默认敞开。

### 3. 代答必须播一条「🤖 外部 agent 代答」事件

`answer()` 会先构造 brief（最多截 120 字符的 text 或 fields JSON），再写事件、最后才转发给真实的 `/api/task/{sid}/respond`。`start()`、`stop()`、`upload()`、`import_input_data()` 也按各自操作生成一行带前缀的记录。MCP 工具的文档注释再次声明：回答闸门时会在界面上标成「🤖 外部 agent 代答」，绝不假装是操作者本人。

```mermaid
flowchart TD
    Start(["answer(sid, body)"]) --> Auth["need(request, act=True)"]
    Auth --> Lookup["查找 session → RUN"]
    Lookup --> BuildBrief["构造 brief：<120 字符的 text 或 fields JSON"]
    BuildBrief --> Emit["emit 类型 task_progress<br/>内容含 🤖 前缀"]
    Emit --> Forward["_loopback_post('/api/task/{sid}/respond', {text, fields})"]
    Forward --> Result{"上游是否拒绝？"}
    Result -->|"是"| ReturnErr["返回原 status 与 detail"]
    Result -->|"否"| ReturnOk["返回上游成功响应"]
    RunFailed["look-up 失败"] --> Err404["HTTP 404 会话无任务记录"]
```

**图表来源**
- [agent_api.py:680-703](file://agent_api.py#L680-L703)
- [agent_api.py:652-668](file://agent_api.py#L652-L668)
- [agent_api.py:236-270](file://agent_api.py#L236-L270)

**小节来源**
- [agent_api.py:236-270](file://agent_api.py#L236-L270)
- [agent_api.py:652-668](file://agent_api.py#L652-L668)
- [agent_api.py:680-703](file://agent_api.py#L680-L703)
- [tests/test_agent_api.py:74-98](file://tests/test_agent_api.py#L74-L98)

## 鉴权机制

### token 来源优先级

两把 token 通过 `_tokens()` 读取：

1. **专用凭据文件** `agent_tokens.json`（放在项目根目录、不进版本库）优先；
2. **模板 `settings.json` 下的 `agent_tokens` 区段**，实际取值路径是 `config.read_section("agent_tokens")`，支持模板 + 本机覆盖的统一口径；
3. **环境变量** `CAD_AGENT_READ_TOKEN` 与 `CAD_AGENT_ACT_TOKEN`，在未找到配置文件时的兜底值。

两级合并方式是“后者覆盖前者”：`{_json_blob(SETTINGS_FILE), **_json_blob(TOKENS_FILE)}`。所以 `agent_tokens.json` 能完全压过仓库模板中的示例值，避免把活凭证放进 git。

### mtime 热缓存

`_stamp()` 分别记录 `settings.json`、`settings.local.json`、`agent_tokens.json` 的 mtime；只要任一变化，下一次请求就会重新拼接 blob 并刷新 `_cache`。换 token 不必重启服务。注意 `agent_tokens.json` 需要 UTF-8 sig 编码解码：Windows 上记事本、PowerShell、Excel 导出的 BOM 会被正常忽略，避免出现“token 明明配了却整层关闭”的黑障。

### 请求头优先级

`_presented()` 先取 `X-Agent-Token`，找不到时才拆 `Authorization: Bearer <token>`。MCP 链路在 ASGI 包装器里也会同时检查这两个头，以及查询参数 `?token=`；其中 `x-agent-token` 键名全部转为小写后再比较。

### 等级判定

| 条件 | 结果 |
|---|---|
| `read` 与 `act` 都为空 | HTTP 503：外部 agent 接口未启用 |
| 请求不含 token | HTTP 401：缺少 token |
| token 不等于 read 且不等于 act | HTTP 401：token 不对 |
| 命中 read 且调用非写接口 | 通过，级别返回 `"read"` |
| 命中 act 或需 write 接口且命中 act | 通过，级别返回 `"act"` |
| 用 read token 触发需 act 的请求 | HTTP 403：只读 token 不能执行这个操作，需要可操作 token |

测试验证了：未配置时永远是 503；空值与错值都是 401；`read` 能观测但加 `act=True` 会收到 403。

**小节来源**
- [agent_api.py:52-123](file://agent_api.py#L52-L123)
- [agent_api.py:148-204](file://agent_api.py#L148-L204)
- [agent_mcp.py:326-368](file://agent_mcp.py#L326-L368)
- [tests/test_agent_api.py:152-200](file://tests/test_agent_api.py#L152-L200)

## 端点总览

下表列出接入层的全部路由。`CAPABILITIES` 是能力清单的唯一真相源，测试要求它与 `router.routes` 一一对应，清单多了、少了或实现缺失都会失败。

| 方法 | URL | 所需 token | 用途 |
|---|---|---|---|
| GET | `/api/agent/hello` | 无 | 能力清单、MCP 挂载情况与本说明，不含任何业务数据 |
| GET | `/api/agent/catalog` | read | 已注册任务清单与占用额度 |
| GET | `/api/agent/catalog/{task_id}` | read | 单条任务说明书（不启动） |
| GET | `/api/agent/sessions` | read | 会话列表（可过滤 task） |
| GET | `/api/agent/tasks` | read | 所有运行中/挂起的任务概览 |
| GET | `/api/agent/session/{sid}/state` | read | 结构化状态、判据摘要、交付物与 live run |
| GET | `/api/agent/session/{sid}/events` | read | 增量事件 + 当前 gate |
| GET | `/api/agent/session/{sid}/console` | read | 命令行面板原文 |
| GET | `/api/agent/session/{sid}/gate` | read | 当前待答闸门的机器视图 |
| GET | `/api/agent/session/{sid}/artifacts` | read | 本会话可取走的产物清单 |
| GET | `/api/agent/session/{sid}/artifact` | read | 取一个产物内容 |
| POST | `/api/agent/session` | act | 新建会话 |
| POST | `/api/agent/task/{sid}/start` | act | 在该会话启动指定任务 |
| POST | `/api/agent/task/{sid}/answer` | act | 回答闸门 |
| POST | `/api/agent/task/{sid}/upload` | act | 放入输入文件 |
| POST | `/api/agent/task/{sid}/input_data` | act | 解析 uploads 内的参数文件作为输入基底 |
| POST | `/api/agent/task/{sid}/stop` | act | 中止当前任务 |

**小节来源**
- [agent_api.py:462-522](file://agent_api.py#L462-L522)
- [tests/test_agent_api.py:29-37](file://tests/test_agent_api.py#L29-L37)
- [tests/test_agent_api.py:74-98](file://tests/test_agent_api.py#L74-L98)

## 只读端点逐项说明

### GET /api/agent/hello

- **所需 token**：无。它是接入第一步，不应该被鉴权挡住。
- **成功响应关键字段**：
  - `ok`：始终为 `True`。
  - `service`：标识服务名。
  - `enabled`：`read` 或 `act` 有一项即 `true`。
  - `levels.read` / `levels.act`：两项开关独立暴露。
  - `upload_by_path`：`bool(_upload_roots())`，告诉调用方 `path` 分支是否可用。
  - `how_to_authenticate`：提示使用 `X-Agent-Token` 或 `Authorization: Bearer`。
  - `endpoints`：完整能力清单，顺序稳定、不含敏感业务字段。
  - `mcp`：`mounted`、`path`、`transport`、`server_name`、`groups`、`tools`，未挂 MCP 时为 `mounted: False`。
  - `first_moves`：引导式下一步建议，包含 catalog、catalog_one、session、start、events、artifacts。
  - `note`：说明写操作会原样转给服务自己的 `/api/*`。
- **常见失败**：无鉴权失败；`mcp` 未安装时返回 `why_not` 提示安装 `mcp` 包，同时 HTTP 层仍然可用。

**curl 示例**

```bash
curl http://localhost:8321/api/agent/hello
```

**Python 示例**

```python
import requests
resp = requests.get("http://localhost:8321/api/agent/hello", headers={"X-Agent-Token": "<read-or-none>"})
info = resp.json()
assert info["enabled"] in (True, False)
print(info["levels"])
```

**小节来源**
- [agent_api.py:464-522](file://agent_api.py#L464-L522)
- [agent_mcp.py:389-407](file://agent_mcp.py#L389-L407)

### GET /api/agent/catalog

- **所需 token**：read。
- **成功响应关键字段**：
  - `tasks[]`：每项含 `task_id`、`name`、`description`、`tags`、`variant`、`variant_of`、`workdir`、`has_form`、`steps`（步数）、`products`（交付物名单）、`manifest_error`（加载失败的单条任务）。
  - `read_next`：提示如何查看某条任务的详细说明书。
  - `load_errors`：注册表装载错误集合。
  - `occupancy.max_suspended` / `now`：占满则后续 start 会 409。
- **失败**：无 token / wrong token → 401；未启用 → 503。

**curl 示例**

```bash
curl http://localhost:8321/api/agent/catalog \
     -H "X-Agent-Token: <read_token>"
```

**Python 示例**

```python
resp = requests.get(
    "http://localhost:8321/api/agent/catalog",
    headers={"X-Agent-Token": "<read_token>"})
tasks = resp.json()["tasks"]
for t in tasks:
    print(t["task_id"], t["steps"], t["products"])
```

**小节来源**
- [agent_api.py:524-561](file://agent_api.py#L524-L561)
- [agent_api.py:563-645](file://agent_api.py#L563-L645)

### GET /api/agent/catalog/{task_id}

- **所需 token**：read。
- **成功响应关键字段**：来自 `_manifest_of()` 的完整说明书，包括 `task_id`、`name`、`description`、`tags`、`workdir`、`variant`、`form_module`、`steps[]`、`products[]`、`inputs_known`，以及顶层 `occupancy`。
- `steps[].interactive` 只表示“这步由 llm 或 collab 驱动，**可能**问人”，真正问不问以运行时 gate 为准。
- `products[].optional` 区分必交与可选交付。
- **失败**：
  - 无对应任务 → HTTP 404，消息附带可跑任务 id 的前 8 项。
  - 没有 `pkg_dir` 或 `manifest_for_dir` 抛异常 → 任务条目内回填 `manifest_error`，不是整个目录崩溃。

**curl 示例**

```bash
curl "http://localhost:8321/api/agent/catalog/<task_id>" \
     -H "X-Agent-Token: <read_token>"
```

**Python 示例**

```python
resp = requests.get(
    f"http://localhost:8321/api/agent/catalog/{task_id}",
    headers={"X-Agent-Token": "<read_token>"})
if resp.status_code == 404:
    print(resp.json())
```

**小节来源**
- [agent_api.py:524-561](file://agent_api.py#L524-L561)
- [agent_api.py:563-645](file://agent_api.py#L563-L645)

### GET /api/agent/sessions

- **所需 token**：read。
- **查询参数**：
  - `limit`：默认 50，上限 200，小于等于 1 时用 1。
  - `task`：仅保留 `task_id` 匹配项。
- **成功响应关键字段**：
  - `sessions[]`：`session_id`、`title`、`task_id`、`status`、`updated_at`（回退到 `ts`）、`artifact_count`。
  - `filter_task`：原始传入值或 `None`。
- **失败**：只有鉴权失败返回 401 / 503。

**curl 示例**

```bash
curl "http://localhost:8321/api/agent/sessions?limit=20&task=demo_budget_split" \
     -H "X-Agent-Token: <read_token>"
```

**Python 示例**

```python
resp = requests.get(
    "http://localhost:8321/api/agent/sessions",
    params={"limit": 20, "task": "demo_budget_split"},
    headers={"X-Agent-Token": "<read_token>"})
print(resp.json()["sessions"])
```

**小节来源**
- [agent_api.py:563-592](file://agent_api.py#L563-L592)

### GET /api/agent/tasks

- **所需 token**：read。
- **成功响应关键字段**：
  - `runs[]`：每条用宿主的 `task_view_state(run)` 构建，因此与前端对账的是同一份真相；额外加入 `gate` 的机器视图和截短到 300 字符的 `error`。
  - `waiting[]`：处于 `waiting` 状态的 sid 列表。
- **失败**：只有鉴权失败。

**curl 示例**

```bash
curl http://localhost:8321/api/agent/tasks \
     -H "X-Agent-Token: <read_token>"
```

**Python 示例**

```python
resp = requests.get("http://localhost:8321/api/agent/tasks", headers={"X-Agent-Token": "<read_token>"})
print(resp.json()["waiting"])
```

**小节来源**
- [agent_api.py:647-650](file://agent_api.py#L647-L650)
- [agent_api.py:272-320](file://agent_api.py#L272-L320)

### GET /api/agent/session/{sid}/state

- **所需 token**：read。
- **成功响应关键字段**：
  - `sid`、`title`、`kind`、`status`、`error`、`usage`、`finished_at`、`started_at`、`log_tail`（后 12 条）、`rail`（后 6 条）。
  - `steps[]`：`name` + `kind`。
  - `verdict`：从 `data.verdict` 取出。
  - `gate`：原始 checkpoint。
  - `deliverables`：**统一走 `_artifacts()` 生成的相对产物清单**，不再硬编码某个任务的前缀。
  - `layouts`：`*_work/layouts/*.json`。
  - `trials.total`、`trials.clean`、`trials.last`：来自 `*_work/work/trials.json`。
  - `live`：仅在 `TASK_RUNS` 中命中时才回填完整的运行视图。
- **关键行为**：若缓存中 `task_state` 的 `status` 为空，会回退到磁盘上的 `session.json.task_state`；同时“存在活 run 时以 run 为准”，避免 agent 自己建完会话立刻读到空状态。

**curl 示例**

```bash
curl "http://localhost:8321/api/agent/session/{sid}/state" \
     -H "X-Agent-Token: <read_token>"
```

**Python 示例**

```python
resp = requests.get(f"http://localhost:8321/api/agent/session/{sid}/state", headers={"X-Agent-Token": "<read_token>"})
s = resp.json()
print(s["status"], s["deliverables"][:3])
```

**小节来源**
- [agent_api.py:652-703](file://agent_api.py#L652-L703)
- [agent_api.py:125-146](file://agent_api.py#L125-L146)

### GET /api/agent/session/{sid}/events

- **所需 token**：read。
- **查询参数**：
  - `since`：下次游标起始索引，默认 0；负值会被 `max(0, ...)` 归零。
  - `wait`：最长等待秒数，默认 0；超出 60 秒的上限仍会被截断为 60。
  - `limit`：批次上限，默认 400。
- **内部循环**：每次 `run.snapshot(idx)` 拉一批，累积后判断“够 limit 了”“超时了”或“任务进入终态”，每轮睡眠 0.3 秒。
- **成功响应关键字段**：
  - `sid`、`status`、`next`、`events[:limit]`、`gate`（机器友好视图）。
- **失败**：
  - 会话没有任务运行记录 → HTTP 404，提示服务重启后会话消失、历史看 state。

**curl 示例**

```bash
curl "http://localhost:8321/api/agent/session/{sid}/events?since=10&wait=5&limit=100" \
     -H "X-Agent-Token: <read_token>"
```

**Python 示例**

```python
since = 0
while True:
    resp = requests.get(
        "http://localhost:8321/api/agent/session/{sid}/events",
        params={"since": since, "wait": 3},
        headers={"X-Agent-Token": "<read_token>"})
    data = resp.json()
    since = data["next"]
    for event in data["events"]:
        print(event)
    if data["status"] in ("done", "failed", "cancelled"):
        break
```

**小节来源**
- [agent_api.py:705-726](file://agent_api.py#L705-L726)
- [agent_api.py:272-320](file://agent_api.py#L272-L320)

### GET /api/agent/session/{sid}/console

- **所需 token**：read。
- **查询参数**：
  - `since`：默认 `-1`，表示取尾部 `tail` 行；给出正数时从那一下标开始。
  - `tail`：默认 200。
- **成功响应关键字段**：`sid`、`total`、`next`、`lines[start:]`。
- **并发安全**：在 `run.lock` 下拷贝控制台缓冲区，避免读到半行。

**curl 示例**

```bash
curl "http://localhost:8321/api/agent/session/{sid}/console?tail=50" \
     -H "X-Agent-Token: <read_token>"
```

**Python 示例**

```python
resp = requests.get("http://localhost:8321/api/agent/session/{sid}/console",
                    params={"tail": 50}, headers={"X-Agent-Token": "<read_token>"})
print(resp.json()["lines"])
```

**小节来源**
- [agent_api.py:728-736](file://agent_api.py#L728-L736)

### GET /api/agent/session/{sid}/gate

- **所需 token**：read。
- **成功响应关键字段**：
  - `sid`、`live`（是否在内存 RUN）、`status`。
  - `gate`：由 `_gate_from_event()` 摊平，含 `cp_id`、`mode`、`prompt`、`step`、`step_label`、`default`、`options[{value,label}]`、`field_keys`、`field_specs[{key,label,type,default,hint}]`。
- **回退策略**：内存里没有 run 时读落盘的 `session.json.task_state.checkpoint`，而不是直接 404。这使“历史/中断会话卡在哪个闸门上”也成为可发现的事实。

**curl 示例**

```bash
curl "http://localhost:8321/api/agent/session/{sid}/gate" \
     -H "X-Agent-Token: <read_token>"
```

**Python 示例**

```python
resp = requests.get(f"http://localhost:8321/api/agent/session/{sid}/gate",
                    headers={"X-Agent-Token": "<read_token>"})
gate = resp.json()["gate"]
for opt in gate.get("options", []):
    print(opt["value"], opt["label"])
```

**小节来源**
- [agent_api.py:738-750](file://agent_api.py#L738-L750)
- [agent_api.py:272-304](file://agent_api.py#L272-L304)

### GET /api/agent/session/{sid}/artifacts

- **所需 token**：read。
- **成功响应关键字段**：
  - `sid`。
  - `artifacts[]`：`path`、`bytes`、`kind`（`deliverable`｜`work`｜`session`）、`mtime`（本地格式化时间）。
  - `root`：相对项目父目录的路径，越不出父子目录时才上报。
  - `how_to_fetch`：拼好的 `GET /api/agent/session/{sid}/artifact?path=<path>[&text=1]` 示例，供接入方直接复制。
- **过滤规则**：见下一节。
- **失败**：只返回 `note="没有该会话目录"` 而非 404；单个文件 stat 失败不会中断整份清单。

**curl 示例**

```bash
curl "http://localhost:8321/api/agent/session/{sid}/artifacts" \
     -H "X-Agent-Token: <read_token>"
```

**Python 示例**

```python
resp = requests.get(f"http://localhost:8321/api/agent/session/{sid}/artifacts",
                    headers={"X-Agent-Token": "<read_token>"})
for item in resp.json()["artifacts"]:
    print(item["kind"], item["path"], item["bytes"])
```

**小节来源**
- [agent_api.py:594-601](file://agent_api.py#L594-L601)
- [agent_api.py:95-123](file://agent_api.py#L95-L123)

### GET /api/agent/session/{sid}/artifact

- **所需 token**：read。
- **查询参数**：
  - `path`：**必须是相对路径**；绝对路径、盘符形路径、`..` 越界立即 400 或 403。
  - `text`：等于 1 时直接返回 `content` 文本字段。
  - `max_mb`：默认 20 MB；下限 1 MB，上限 100 MB。
- **成功响应关键字段**：
  - 文本模式：`ok`、`sid`、`path`、`bytes`、`mtime`、`sha256[:16]`、`content`。
  - base64 模式：同上，替换 `content` 为 `b64`。
- **状态码**：
  - 400：空 path、绝对路径、不存在文件、二进制文件加了 `text=1`。
  - 403：目标不在会话根内。
  - 404：会话目录不存在、文件不存在。
  - 413：超出 `max_mb` 上限。
- **体积保护**：统计大小后才决定 base64 编码成本，避免先把大二进制编成超大 base64 字符串。

**curl 示例**

```bash
curl "http://localhost:8321/api/agent/session/{sid}/artifact?path=outputs/report.md&text=1" \
     -H "X-Agent-Token: <read_token>"

curl "http://localhost:8321/api/agent/session/{sid}/artifact?path=outputs/drawing.dxf&max_mb=50" \
     -H "X-Agent-Token: <read_token>"
```

**Python 示例**

```python
resp = requests.get(
    f"http://localhost:8321/api/agent/session/{sid}/artifact",
    params={"path": "outputs/report.md", "text": 1},
    headers={"X-Agent-Token": "<read_token>"})
print(resp.json()["content"][:200])
```

**小节来源**
- [agent_api.py:603-645](file://agent_api.py#L603-L645)

## 写操作端点逐项说明

写端点统一经过 `need(request, act=True)`，并绝大多数最终落到 `_loopback_post` 或 `_loopback_file`。这意味着：

- 闸门五种形态的处理代码只在宿主端有一份；
- 表单字段的白名单、label 反查、`multi_guide` 分页字段合并不会被遗漏；
- 任何上游拒绝都会被还原成相同的 HTTP 状态码与结构化 `detail`。

### POST /api/agent/session

- **所需 token**：act。
- **请求体**：无主体（内部用 `{}` 转发到宿主的 `/api/session`）。
- **成功响应**：转译自宿主创建会话的真实响应，通常含 `session_id`。
- **失败**：鉴权失败 401/403/503；上游失败原样透传，例如会话已占用等。

**curl 示例**

```bash
curl -X POST http://localhost:8321/api/agent/session \
     -H "X-Agent-Token: <act_token>"
```

**Python 示例**

```python
resp = requests.post("http://localhost:8321/api/agent/session",
                     headers={"X-Agent-Token": "<act_token>"})
sid = resp.json().get("session_id") or resp.json().get("id")
```

**小节来源**
- [agent_api.py:652-656](file://agent_api.py#L652-L656)
- [agent_api.py:236-270](file://agent_api.py#L236-L270)

### POST /api/agent/task/{sid}/start

- **所需 token**：act。
- **请求体**：`StartBody`
  - `task_id`：必填字符串；必须来自 `catalog` 或 `catalog_one`，不接收空默认值。
- **重复启动保护**：若该 sid 已在 `TASK_RUNS` 且 alive → HTTP 409：“本会话已有未结束的任务”。
- **成功响应**：宿主任务的启动响应。
- **副作用**：拿到新的 `run` 时会播一条 `🤖 外部 agent 启动任务（{task_id}）`。

**curl 示例**

```bash
curl -X POST http://localhost:8321/api/agent/task/{sid}/start \
     -H "X-Agent-Token: <act_token>" \
     -H "Content-Type: application/json" \
     -d '{"task_id":"demo_budget_split"}'
```

**Python 示例**

```python
resp = requests.post(
    f"http://localhost:8321/api/agent/task/{sid}/start",
    headers={"X-Agent-Token": "<act_token>", "Content-Type": "application/json"},
    json={"task_id": "demo_budget_split"})
print(resp.status_code, resp.json())
```

**小节来源**
- [agent_api.py:658-670](file://agent_api.py#L658-L670)

### POST /api/agent/task/{sid}/answer

- **所需 token**：act。
- **请求体**：`AnswerBody`
  - `text`：单选/纯文本答复，默认空串。
  - `fields`：可选字典，用于表单型闸门；可为 `null` 或省略。
- **前置校验**：先鉴权，再 `_run_or_404` —— 顺序反了会以“没有这个会话”试探端口。
- **成功响应**：宿主 `/api/task/{sid}/respond` 的真实响应。
- **副作用**：把 brief（`text.strip()` 或 fields 的 ASCII JSON，最多 120 字符）写成 `🤖 外部 agent 代答闸门：…` 事件。
- **失败**：401/403/503；会话无任务 404；上游拒绝按 HTTPException 状态码与 detail 回原值。

**curl 示例**

```bash
curl -X POST http://localhost:8321/api/agent/task/{sid}/answer \
     -H "X-Agent-Token: <act_token>" \
     -H "Content-Type: application/json" \
     -d '{"text":"同意","fields":{"amount":"100"}}'
```

**Python 示例**

```python
resp = requests.post(
    f"http://localhost:8321/api/agent/task/{sid}/answer",
    headers={"X-Agent-Token": "<act_token>", "Content-Type": "application/json"},
    json={"fields": {"amount": "100"}})
```

**小节来源**
- [agent_api.py:672-682](file://agent_api.py#L672-L682)
- [agent_api.py:684-699](file://agent_api.py#L684-L699)

### POST /api/agent/task/{sid}/upload

- **所需 token**：act。
- **请求体**：`UploadBody`
  - `name`：落在 `uploads/` 的文件名；缺省情况下 `path` 分支回用它原名，`b64` 分支回 `upload.bin`。
  - `path`：服务端机器的绝对路径。
  - `b64`：远程客户端首选方式，文件内容的 base64。
- **安全门控**：
  - 提供了 `path` 但 `agent_upload_roots` 为空 → HTTP 403，提示在 `settings.local.json` 中登记允许的目录，或改用 `{b64, name}`。
  - 不在任何白名单目录内 → HTTP 403。
  - 只给文件名不给内容 → HTTP 400：“要 path（服务端本机文件）或 b64（远程上传），二选一”。
  - 空字节长度 → HTTP 400：“空文件”。
  - 超过 `MAX_UPLOAD_BYTES`（默认 64 MB）→ HTTP 413。
  - `b64` 解码失败 → HTTP 400，原因带解串异常消息。
- **成功响应**：宿主 `/api/upload/{sid}` 的响应。
- **副作用**：拿到的 `run` 上留下 `🤖 外部 agent 上传文件 {name}（N 字节）`；同时在标准输出打印一行 `[agent_api] 外部 agent 从本机路径上传：...`，便于运维观察 path 分支被走到的情况。

**curl 示例**

```bash
curl -X POST http://localhost:8321/api/agent/task/{sid}/upload \
     -H "X-Agent-Token: <act_token>" \
     -H "Content-Type: application/json" \
     -d '{"name":"budget.xlsx","b64":"<base64 内容>"}'
```

**Python 示例**

```python
import base64
with open("/tmp/budget.xlsx", "rb") as f:
    b64 = base64.b64encode(f.read()).decode()
resp = requests.post(
    f"http://localhost:8321/api/agent/task/{sid}/upload",
    headers={"X-Agent-Token": "<act_token>", "Content-Type": "application/json"},
    json={"name": "budget.xlsx", "b64": b64})
```

**小节来源**
- [agent_api.py:701-758](file://agent_api.py#L701-L758)
- [agent_api.py:148-174](file://agent_api.py#L148-L174)

### POST /api/agent/task/{sid}/input_data

- **所需 token**：act。
- **请求体**：`InputDataBody`
  - `filename`：必须已经在本次会话的 `uploads/` 中。
- **成功响应**：宿主导入输入参数的真实响应，解析由任务自己的 `form_module` 完成，表单上没有的键也会被保留。
- **副作用**：写入 `🤖 外部 agent 导入参数文件 {filename}`。
- **失败**：`run_or_404` 未命中 → HTTP 404。

**curl 示例**

```bash
curl -X POST http://localhost:8321/api/agent/task/{sid}/input_data \
     -H "X-Agent-Token: <act_token>" \
     -H "Content-Type: application/json" \
     -d '{"filename":"budget.xlsx"}'
```

**Python 示例**

```python
resp = requests.post(
    f"http://localhost:8321/api/agent/task/{sid}/input_data",
    headers={"X-Agent-Token": "<act_token>", "Content-Type": "application/json"},
    json={"filename": "budget.xlsx"})
```

**小节来源**
- [agent_api.py:760-785](file://agent_api.py#L760-L785)

### POST /api/agent/task/{sid}/stop

- **所需 token**：act。
- **请求体**：无主体（转发给宿主的 `/api/task/{sid}/stop`）。
- **成功响应**：宿主中止任务的响应。
- **副作用**：写入 `🤖 外部 agent 请求中止任务`。
- **失败**：会话无任务 → 404；其它错误原样透传。

**curl 示例**

```bash
curl -X POST http://localhost:8321/api/agent/task/{sid}/stop \
     -H "X-Agent-Token: <act_token>"
```

**Python 示例**

```python
resp = requests.post(
    f"http://localhost:8321/api/agent/task/{sid}/stop",
    headers={"X-Agent-Token": "<act_token>"})
print(resp.status_code)
```

**小节来源**
- [agent_api.py:750-758](file://agent_api.py#L750-L758)

## 产物与上传的安全过滤

### 产物后缀白名单

`_artifacts()` 只接受以下扩展名（忽略大小写）：`.dxf`、`.dwg`、`.csv`、`.json`、`.txt`、`.md`、`.png`、`.jpg`、`.pdf`、`.xlsx`、`.step`、`.stp`、`.igs`、`.iges`。选择白名单而不是“全部列出”，是因为工作目录下同时可能有 KB 级的判据 JSON 和数十 MB 的中间 pkl，全列会把下游 agent 拖进错误的资源选择中。

### 三类 kind

| kind | 来源 | 含义 |
|---|---|---|
| `deliverable` | `<会话>/outputs/**` | 任务右栏登记的交付物集中在这里 |
| `session` | 会话根目录下的普通文件 | 会话级附属信息 |
| `work` | `<会话>/*_work/**` | 工程中间件产物（试算阶梯、状态文件、图）；排除路径中包含 `/uploads/` 的内容 |

另外过滤掉 `META_FILES`（`session.json`、`timings.jsonl`、`.task.lock`）以及同一路径重复项。排序规则是：`deliverable` 优先，其次按 `path` 字符串排序。

### how_to_fetch 提示

`_artifacts()` 返回 `how_to_fetch`，固定格式为 `GET /api/agent/session/%s/artifact?path=<path>[&text=1]`。接入方可以用它直接拼接下载链接，不需要理解 `b64` 与 `content` 的区别：二进制场景不传 `text=1` 即可得到 base64。

### _upload_roots() 的安全默认值

- 从 `config.merged()` 读出 `agent_upload_roots`；`None` 或不合法时被 `or []` 替代，异常整体 catch 后也返回空列表。
- 空列表 → `path` 分支无条件 403。
- 这是**显式的默认拒绝**：旧口径是“没配就允许本机任意可读文件”，代价是知道 `act token` 就能读服务端全盘。改为默认 403 后，部署方必须在 `settings.local.json` 的 `agent_upload_roots` 中显式登记允许目录，越界一律 403。
- `hello.upload_by_path` 通过 `bool(_upload_roots())` 提前对外广播这一能力开关，接入方可据此决定是否走 `path` 分支。
- `b64` 分支不受该白名单影响——它本来就只读取客户端自身提供的正文，不存在“读取服务端任意文件”的路径。

```mermaid
flowchart TD
    Upload(["upload(sid, body)"]) --> CheckAct["need(act=True)"]
    CheckAct --> Exists["确认会话存在"]
    Exists --> Branch{"body.path 是否提供？"}
    Branch -->|"是"| Roots["_upload_roots()"]
    Roots --> AnyRoot{"roots 为空？"}
    AnyRoot -->|"是"| R403a["HTTP 403 默认关闭"]
    AnyRoot -->|"否"| UnderCheck["逐个 _under(p.resolve(), r) 比较"]
    UnderCheck --> InList{"在白名单内？"}
    InList -->|"否"| R403b["HTTP 403 path 不在允许目录"]
    InList -->|"是"| FileCheck{"文件存在？"}
    FileCheck -->|"否"| R400a["HTTP 400 本机文件不存在"]
    FileCheck -->|"是"| ReadBytes["读取内容并记录原名"]
    Branch -->|"否"| CheckB64{"body.b64 是否提供？"}
    CheckB64 -->|"否"| R400b["HTTP 400 二选一"]
    CheckB64 -->|"是"| Decode["base64 解码"]
    Decode --> Valid{"解码成功？"}
    Valid -->|"否"| R400c["HTTP 400 b64 解不开"]
    Valid -->|"是"| NamePick["name 优先用 name，否则 upload.bin"]
    ReadBytes --> SizeCheck["对比 MAX_UPLOAD_BYTES，默认 64MB"]
    NamePick --> SizeCheck
    SizeCheck --> Big{"超上限？"}
    Big -->|"是"| R413["HTTP 413"]
    Big -->|"否"| Loopback["_loopback_file('/api/upload/{sid}')"]
    ReadBytes --> Loopback
```

**图表来源**
- [agent_api.py:148-174](file://agent_api.py#L148-L174)
- [agent_api.py:701-758](file://agent_api.py#L701-L758)

**小节来源**
- [agent_api.py:95-123](file://agent_api.py#L95-L123)
- [agent_api.py:148-174](file://agent_api.py#L148-L174)
- [agent_api.py:594-645](file://agent_api.py#L594-L645)
- [agent_api.py:701-758](file://agent_api.py#L701-L758)

## 依赖关系与数据流

### 路由与组件耦合

```mermaid
graph TB
    A["agent_api.py<br/>APIRouter with prefix=/api/agent"] --> J["Need(): _tokens() / _presented() / need()"]
    A --> Lb["_loopback_*：POST/FILE 转发到宿主 /api/*"]
    A --> Af["_artifacts()：会话目录扫描 + 后缀白名单"]
    A --> Up["_upload_roots()：settings.local.json.agent_upload_roots"]
    A --> St["_disk_task_state()：session.json.task_state"]
    A --> Srv["延迟 import server.S"]
    Srv --> Gates["gateway/respond/checkpoint/flow_schema 等核心逻辑"]
    M["agent_mcp.py"] --> Ctx["_token_capture()<br/>contextvar 注入 token/base_url"]
    M --> Run["_run(fn_name, ...)：调用 agent_api 同名 handler"]
    Ctx --> A
    Run --> A
```

**图表来源**
- [agent_api.py:236-270](file://agent_api.py#L236-L270)
- [agent_api.py:436-461](file://agent_api.py#L436-L461)
- [agent_mcp.py:38-82](file://agent_mcp.py#L38-L82)
- [agent_mcp.py:326-387](file://agent_mcp.py#L326-L387)

### 写操作的端到端时序

```mermaid
sequenceDiagram
    participant Caller as "外部 agent 客户端"
    participant Api as "Agent 接入层 handle"
    participant Guard as "need()/run_or_404"
    participant Mark as "_mark_provenance()"
    participant Host as "宿主 /api/* 真实端点"
    participant Flow as "flow/gate/form 逻辑"

    Caller->>Api: POST /task/{sid}/answer
    Api->>Guard: 校验 act 级别
    Guard-->>Api: 返回 "act" 或 401/403/503
    Api->>Guard: _run_or_404(sid)
    Guard-->>Api: 返回 (S, run)
    Api->>Mark: emit task_progress "🤖 外部 agent 代答闸门..."
    Mark-->>Api: 成功 / 忽略异常
    Api->>Host: _loopback_post("/api/task/{sid}/respond", {text, fields})
    Host->>Flow: 校验 choice/text/fields + 白名单 + multi_guide 分页合并
    Flow-->>Host: 闸门推进 / 400 失败
    Host-->>Api: JSON 响应
    Api-->>Caller: 原样返回 host 的状态码与 detail
```

**图表来源**
- [agent_api.py:236-270](file://agent_api.py#L236-L270)
- [agent_api.py:684-699](file://agent_api.py#L684-L699)

### 产物发现与下载的交互

```mermaid
sequenceDiagram
    participant Client as "外部 agent"
    participant Art as "GET /session/{sid}/artifacts"
    participant Scan as "_artifacts()"
    participant Get as "GET /session/{sid}/artifact"
    Client->>Art: 带 read token
    Art->>Scan: 扫描 outputs / uploads / *_work
    Scan-->>Art: artifacts + how_to_fetch
    Art-->>Client: 相对 path、bytes、kind、mtime
    Client->>Get: ?path=<relative>&max_mb=20
    Get-->>Client: content 或 b64，或 400/403/413
```

**图表来源**
- [agent_api.py:95-123](file://agent_api.py#L95-L123)
- [agent_api.py:594-645](file://agent_api.py#L594-L645)

## 常见问题排查

| 现象 | 可能原因 | 定位位置与建议 |
|---|---|---|
| 所有接口都返回 503 | 未配置 `agent_tokens`，或未设 `CAD_AGENT_*_TOKEN` | 查看 `[agent_api] 读 ... 失败` 后的回退行为；先在环境或配置文件填上 `read`，再补 `act` |
| 请求返回 401 | 缺少 `X-Agent-Token`，或 `Authorization: Bearer` 前缀有空格 | 先读 `hello.how_to_authenticate`，再补头 |
| 401 带 “token 不对” | token 字符串不一致或大小写不同 | 核对 `agent_tokens.json` 与 `settings.json.agent_tokens` 的实际内容 |
| 403：只读 token 不能执行 | 用 read token 触发了需 act 的路由 | 单独维护两套凭证 |
| 403：path 不在允许目录 | `agent_upload_roots` 为空或路径不在此列表 | `hello.upload_by_path` 为 false 时应走 `b64` 分支 |
| 403：只能读该会话目录内文件 | artifact 的 `path` 是绝对路径、含 `..` 或跳出会话根 | 直接用 `artifacts` 清单返回的相对 path |
| 413：超过上限 | artifact 超出 `max_mb`（默认 20）或 upload 超过 `MAX_UPLOAD_BYTES` | 改 `max_mb`（≤100）或换更小的文件 |
| 415：不是文本 | binary 文件加了 `text=1` | 去掉参数取 base64 |
| 409：本会话已有未结束的任务 | start 了但没有 stop；或上次挂起任务仍存活 | 先用 events 确认状态，再 stop 后重新 start |
| 404：没有会话/任务记录 | 服务重启后内存记录丢失 | 历史看 `/api/agent/session/{sid}/state` |
| MCP 报 “连接被拒 / Invalid Host header” | DNS-rebinding 校验只放行 localhost/127.0.0.1/[::1] | 在 `settings.json` 加 `agent_mcp_allowed_hosts`，不要直挂公网并填 `*` |
| MCP 挂载失败但 HTTP 层可用 | 未安装 `mcp` 包或 `FastMCP` 初始化不兼容 | `hello.mcp.wrong_not` 已提示；`build_mcp()` 对每个 try 块单独降级 |
| 改完 token 不生效 | `_cache["mtime"]` 没有刷新 | `_tokens()` 按三文件的 mtime 比对，修改后下一个请求就会重载 |

**小节来源**
- [agent_api.py:148-174](file://agent_api.py#L148-L174)
- [agent_api.py:236-270](file://agent_api.py#L236-L270)
- [agent_api.py:603-645](file://agent_api.py#L603-L645)
- [agent_api.py:701-758](file://agent_api.py#L701-L758)
- [agent_mcp.py:203-240](file://agent_mcp.py#L203-L240)
- [agent_mcp.py:268-314](file://agent_mcp.py#L268-L314)

## 结论与集成建议

外部 agent 接入层是一个**只做翻译、不做决策**的薄壳：

1. **写操作必须回环**。不要把闸门形态、字段白名单、label 反查和 `multi_guide` 分页逻辑搬进来；一旦复制，最可能的故障表现就是“agent 认为自己完成了，界面却卡着”。
2. **默认关闭优于默认开放**。未配置 `agent_tokens` 时必须返回 503；`agent_upload_roots` 缺失时必须 403；artifact 访问必须限制在会话目录内。这三个默认值共同防止“拿到凭证就能动全局”。
3. **代答必须有印记**。`answer`、`start`、`stop`、`upload`、`import_input_data` 都在事件流中写入带 `🤖` 前缀的记录，用户在界面上一眼能分辨“这句不是我说的”。
4. **能力描述要唯一**。`CAPABILITIES` 与真实路由必须一致；`hello.endpoints`、`mcp.tools`、`mcp.groups` 都应来自同一份清单，避免“能说没做到的”接入方。
5. **推荐集成顺序**：
   1. 先读 `GET /api/agent/hello`，确认 `enabled` 与 `upload_by_path`。
   2. 读 `GET /api/agent/catalog`，拿到合法的 `task_id` 与 `products`。
   3. 读 `GET /api/agent/catalog/{task_id}` 判断 `has_form`、`interactive`、`steps`。
   4. `POST /api/agent/session` 创建会话。
   5. 有需要就 `POST /api/agent/task/{sid}/upload`；表单参数用 `b64+name` 更安全。
   6. `POST /api/agent/task/{sid}/start`，如 409 先检查占用。
   7. 以 `since/next` 轮询 `/api/agent/session/{sid}/events`，出现 `gate` 就读 `task_gate` 再 `answer`。
   8. 终态后用 `list_artifacts` + `fetch_artifact` 取产物，注意 `max_mb` 上限。

这套设计让 HTTP 端点和 MCP 工具共享同一份读写语义，也让安全边界集中在三层——token 来源、upload 白名单、artifact 会话根校验——它们都由 `_tokens()`、`_upload_roots()`、`_under()` 与 `need()` 一处收敛，后续调整只需改这三处。

**小节来源**
- [agent_api.py:1-20](file://agent_api.py#L1-L20)
- [agent_api.py:464-522](file://agent_api.py#L464-L522)
- [agent_api.py:701-785](file://agent_api.py#L701-L785)
- [agent_mcp.py:1-20](file://agent_mcp.py#L1-L20)
- [agent_mcp.py:268-314](file://agent_mcp.py#L268-L314)