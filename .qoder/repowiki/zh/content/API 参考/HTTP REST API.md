# HTTP REST API

<cite>
**本文档引用的文件**
- [server.py](file://server.py)
- [llm_config.py](file://llm_config.py)
- [tools.py](file://tools.py)
- [memory_store.py](file://memory_store.py)
</cite>

## 目录
1. [简介](#简介)
2. [鉴权机制](#鉴权机制)
3. [路径安全校验与安全规则](#路径安全校验与安全规则)
4. [端点总览](#端点总览)
5. [详细接口规范](#详细接口规范)
6. [架构与数据流概览](#架构与数据流概观)
7. [错误码速查表](#错误码速查表)
8. [故障排查指南](#故障排查指南)
9. [性能与安全性注意事项](#性能与安全性注意事项)
10. [结语](#结语)

## 简介

本仓库的 `server.py` 使用 FastAPI 提供一套面向网页 GUI 的 Agent 对话 API，同时支持任务（flow-based task）运行、SSE 事件回放与长期记忆设置。所有业务路由均位于 `server.py` 中；ZWCAD 联动由可选模块提供，导入失败时仅以"联动不可用"降级，不影响主链路。

项目根目录通过 `framework.paths.PROJECT_ROOT` 统一获取，会话持久化在 `USER_HISTORY_DIR/<用户名>/` 下按会话 ID 建目录。上传与产物分别落盘到会话目录的 `uploads/` 与 `outputs/`。

## 鉴权机制

服务端维护一个常量 `ACCESS_ID = "cad-agent-2026"`，并检查 Cookie `cad_agent_access` 是否等于该值：

- `_verify_access(request)` 从请求的 cookies 读取 `cad_agent_access`，若为空或不等于 `ACCESS_ID` 则返回 `False`。
- 几乎所有 `/api/*` 路由在入口处调用 `_verify_access()`，失败则 `HTTPException(401, "...")`。
- 只有 `POST /api/access` 与两个目录接口（见下表）不要求鉴权。

获取访问许可的方式（两者等价）：

1. **Cookie 方式**：先 `POST /api/access`，服务会返回 `Set-Cookie: cad_agent_access=cad-agent-2026; Path=/; Max-Age=604800; HttpOnly; SameSite=Lax`，之后浏览器自动携带。
2. **显式校验**：`GET /api/access/check` 直接返回 `{authorized: true}` 或 `401 未授权`，适合前端做能力探测。

注意：`/catalog/skills` 与 `/catalog/nouns` 为**无鉴权**接口，用于前端加载静态清单。

```mermaid
flowchart TD
    Start(["浏览器发起 /api/* 请求"]) --> Check["检查 Cookie cad_agent_access"]
    Check --> Ok{"值等于 ACCESS_ID ?"}
    Ok -->|是| Allow["放行到具体路由"]
    Ok -->|否| Deny["HTTP 401"]
    Deny --> Reason{"原因? "}
    Reason -->|"未携带"| E1["请先输入准许 ID"]
    Reason -->|"值不对"| E2["ID 不正确"]
    Allow --> End(["继续处理"])
```

**图表来源**
- [server.py:1353-1420](file://server.py#L1353-L1420)

**章节来源**
- [server.py:93-100](file://server.py#L93-L100)
- [server.py:1385-1405](file://server.py#L1385-L1405)

## 路径安全校验与安全规则

`_safe_name(name)` 是所有文件/会话相关路径的前置白名单校验：

| 输入 | 返回值 | 说明 |
| --- | --- | --- |
| `""` 或 `None` | `False` | 空名不允许 |
| 含 `..` | `False` | 防止目录穿越 |
| 含 `/` | `False` | 禁止子目录跳转 |
| 含 `\` | `False` | 兼容 Windows 反斜杠穿越 |
| 其他纯文件名 | `True` | 例如 `drawing.dxf` |

被调用的位置包括：

- `_session_dir(sid)`：会话目录路径构造；失败抛 `400 非法会话 ID`。
- `/file/{sid}/{filename}`、`/download/{sid}/{filename}`、`/preview/{sid}/{filename}`、`/guide_img/{sid}/{name}`：二选一校验 `sid` 与文件名，失败即 `400 非法路径`。
- 上传接口中单独对 `Path(filename).name` 做一次安全检查，失败 `400 非法文件名`。

另外，会话 ID 本身也走 `_safe_name`，因此不支持含斜杠、`..` 等字符的 `sid`。

**章节来源**
- [server.py:104-120](file://server.py#L104-L120)
- [server.py:2227-2282](file://server.py#L2227-L2282)
- [server.py:2162-2209](file://server.py#L2162-L2209)

## 端点总览

### 分组一：鉴权与设置

| 方法 | URL | 鉴权 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/access` | 否 | 换取 Cookie |
| GET | `/api/access/check` | 否 | 查询授权状态 |
| GET | `/catalog/skills` | 否 | 技能清单 |
| GET | `/catalog/nouns` | 否 | 名词清单 |
| GET | `/api/settings` | 是 | 查看 LLM 设置（含来源、默认值） |
| PUT | `/api/settings` | 是 | 修改 LLM 设置 |
| GET | `/api/settings/memory` | 是 | 查看长期记忆 embedding 配置 |
| PUT | `/api/settings/memory` | 是 | 修改长期记忆配置 |
| POST | `/api/settings/models` | 是 | 从 base_url 拉模型列表 |
| POST | `/api/settings/test` | 是 | 最小连通性测试 |
| GET | `/api/multi-llm` | 是 | 查看多 LLM 槽位配置 |
| PUT | `/api/multi-llm` | 是 | 修改多 LLM 槽位 |
| POST | `/api/multi-llm/test` | 是 | 测试某一槽位 |

### 分组二：任务列表与运行

| 方法 | URL | 鉴权 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/tasks` | 是 | 列出已注册任务 |
| POST | `/api/task/{sid}/start` | 是 | 启动任务（后台线程） |
| POST | `/api/task/{sid}/respond` | 是 | 应答检查点 |
| POST | `/api/task/{sid}/import_input_data` | 是 | 导入 input_data.py |
| POST | `/api/task/{sid}/stop` | 是 | 中止任务 |

### 分组三：事件流与状态

| 方法 | URL | 鉴权 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/task/{sid}/events?since={n}` | 是 | SSE 事件流 + 回放 |
| GET | `/api/task/{sid}/state` | 是 | 本次运行的状态快照 |
| GET | `/api/task/{sid}/console?since=&tail=` | 是 | 命令行的原文快照 |

> 注：URL 模板中的 `since=&tail=` 属于可选查询参数；代码实际声明为 `since: int = 0`。其余同名接口同样以 `int` 解析。

### 分组四：会话管理

| 方法 | URL | 鉴权 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/session` | 是 | 创建会话 |
| GET | `/api/sessions` | 是 | 会话列表（含挂起任务） |
| GET | `/api/session/{sid}` | 是 | 会话详情 |
| PATCH | `/api/session/{sid}` | 是 | 重命名 |
| DELETE | `/api/session/{sid}` | 是 | 删除会话 |
| GET | `/api/stats/{sid}` | 是 | 会话统计数据 |

### 分组五：上传与文件

| 方法 | URL | 鉴权 | 说明 |
| --- | --- | --- | --- |
| POST | `/api/upload/{sid}` | 是 | 上传文件（表单 multipart） |
| GET | `/api/uploads/{sid}` | 是 | 列出上传文件 |
| GET | `/file/{sid}/{filename}` | 是 | 下载上传的文件 |
| GET | `/download/{sid}/{filename}` | 是 | 下载会话产出物 |
| GET | `/preview/{sid}/{filename}` | 是 | 内联预览产出物 |
| GET | `/guide_img/{sid}/{name}` | 是 | 指引配图 |

### 分组六：ZWCAD 与 Manager

| 方法 | URL | 鉴权 | 说明 |
| --- | --- | --- | --- |
| GET | `/api/zwcad/documents` | 是 | 列出 ZWCAD 打开文档 |
| GET | `/api/zwcad/selection` | 是 | 当前选区图元句柄 |
| GET | `/api/session/{sid}/zwcad_bindings` | 是 | 查看绑定 |
| POST | `/api/session/{sid}/zwcad_bindings` | 是 | 设置绑定 |
| GET | `/api/manager/{sid}/state` | 是 | Manager 状态机快照 |
| POST | `/api/manager/{sid}/chat` | 是 | 咨询 Manager（SSE 流） |
| POST | `/api/chat/{sid}/stop` | 是 | 停止本轮聊天 |
| POST | `/api/chat/{sid}` | 是 | 发送消息（SSE 流） |

### 分组七：SPA 静态资源

| 方法 | URL | 鉴权 | 说明 |
| --- | --- | --- | --- |
| GET | `/` | 否 | index.html |
| GET | `/app.js` | 否 | 前端脚本 |
| GET | `/style.css` | 否 | 样式表 |
| GET | `/markdown.js` | 否 | Markdown 渲染 |
| GET | `/umi-logo-orbit-refined.svg` | 否 | logo SVG |
| GET | `/umi-logo-orbit-refined.png` | 否 | logo PNG |
| GET | `/umi-logo-orbit-gray.svg` | 否 | logo 灰版 SVG |
| GET | `/umi-logo-still-gray.svg` | 否 | logo 静灰色 SVG |

## 详细接口规范

### POST /api/access

获取访问 Cookie。

- 鉴权：**不需要**。
- Content-Type：`application/json`。
- 请求体：
  - `id`（string，必填）：必须等于 `ACCESS_ID`，即 `"cad-agent-2026"`。

响应：`{ ok: true, message: "访问已授权" }`，并附带 `Set-Cookie`。

失败：
- `401`：`ID 不正确`（字段不是字符串或值不等于 `ACCESS_ID`）。

一行示例：

```bash
curl -X POST http://127.0.0.1:8321/api/access \
  -H "Content-Type: application/json" \
  -d '{"id":"cad-agent-2026"}'
```

**章节来源**
- [server.py:1385-1396](file://server.py#L1385-L1396)

### GET /api/access/check

检测是否已授权。

- 鉴权：**不需要**（但会读取 Cookie）。

响应：`{ authorized: true }`。

失败：
- `401`：`未授权`。

一行示例：

```bash
curl http://127.0.0.1:8321/api/access/check
```

**章节来源**
- [server.py:1397-1404](file://server.py#L1397-L1404)

### GET /catalog/skills & GET /catalog/nouns

读取 `skills/` 与 `nouns/` 下的清单目录（经 `get_catalog()` 归一）。

- 鉴权：**不需要**。
- 响应：同构的目录数组（元素结构由 `get_catalog()` 决定），无固定 Schema 约束。

一行示例：

```bash
curl http://127.0.0.1:8321/catalog/skills
```

**章节来源**
- [server.py:1405-1412](file://server.py#L1405-L1412)

### GET /api/settings

只读取当前生效的 LLM 配置。

- 鉴权：**需要**（缺 Cookie 则 `401`）。

响应 JSON：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `llm` | object | 当前生效的 LLM 配置（已脱敏） |
| `sources` | object | 逐字段的来源（settings.json / 环境变量 / 内置默认） |
| `defaults` | object | 内置默认值原样下发，供"恢复默认"使用 |

行为要点：
- `api_key` 传空串表示清空 key（回到不校验 key）。
- `temperature` 限制 `[0, 2]`、`timeout` 限制 `[1, 3600]`、`max_tokens` 非负——这些限制在 `PUT` 处做校验，GET 不做数值校验。

失败：
- `401`：`请先输入准许 ID`。

一行示例：

```bash
curl http://127.0.0.1:8321/api/settings
```

**章节来源**
- [server.py:1416-1450](file://server.py#L1416-L1450)

### PUT /api/settings

合并更新 LLM 配置。

- 鉴权：**需要**。
- Content-Type：`application/json`。
- 请求体 `LlmSettingsRequest`（任意子集，缺项不动；空串 `api_key` = 清空 key）：
  - `base_url`（string | null）
  - `model`（string | null）
  - `api_key`（string | null）
  - `temperature`（number | null，范围 `0 ~ 2`）
  - `max_tokens`（integer | null，须 ≥ 0）
  - `timeout`（number | null，范围 `1 ~ 3600`）
  - `stream_usage`（boolean | null）
  - `thinking`（boolean | null）

响应：`{ ok: true, llm: <effective_config_masked()> }`。

失败：
- `401`：`请先输入准许 ID`
- `400`：`temperature 必须在 0 ~ 2 之间`
- `400`：`timeout 必须在 1 ~ 3600 秒之间`
- `400`：`max_tokens 不能为负数`

一行示例：

```bash
curl -X PUT http://127.0.0.1:8321/api/settings \
  -H "Content-Type: application/json" \
  -d '{"model":"gpt-4o-mini","temperature":0.7}'
```

**章节来源**
- [server.py:1451-1485](file://server.py#L1451-L1485)

### GET /api/settings/memory

查看长期记忆 embedding 配置。

- 鉴权：**需要**。

响应：`{ memory: {...} }`（字段同 `MemorySettingsRequest` 的可见面：`base_url`、`model`、`api_key`）。

失败：
- `401`：`请先输入准许 ID`。

一行示例：

```bash
curl http://127.0.0.1:8321/api/settings/memory
```

**章节来源**
- [server.py:1491-1497](file://server.py#L1491-L1497)

### PUT /api/settings/memory

更新长期记忆 embedding 配置。

- 鉴权：**需要**。
- 请求体 `MemorySettingsRequest`（任意子集；`api_key` 空串 = 清空）：
  - `base_url`（string | null；非空时必须以 `http://` 或 `https://` 开头）
  - `model`（string | null）
  - `api_key`（string | null）

响应：`{ ok: true, memory: {...} }`。

失败：
- `401`：`请先输入准许 ID`
- `400`：`base_url 需以 http:// 或 https:// 开头`
- `400`：`至少要提供一个要修改的字段`

一行示例：

```bash
curl -X PUT http://127.0.0.1:8321/api/settings/memory \
  -H "Content-Type: application/json" \
  -d '{"base_url":"https://api.example.com/embeddings","model":"text-embedding-ada-002"}'
```

**章节来源**
- [server.py:1498-1516](file://server.py#L1498-L1516)

### POST /api/settings/models

从 base_url 拉模型列表，代理服务端请求以避免把 api_key 暴露给浏览器网络层以外。

- 鉴权：**需要**。
- 请求体（object | null）：
  - `base_url`（string | null）
  - `api_key`（string | null）
- 当未传 body 时回退到当前生效配置。

响应：`list_llm_models(...)` 的结果（典型为包含 `models` 数组的对象）。

失败：
- `401`：`请先输入准许 ID`。

一行示例：

```bash
curl -X POST http://127.0.0.1:8321/api/settings/models \
  -H "Content-Type: application/json" \
  -d '{"base_url":"https://api.openai.com","api_key":"sk-..."}'
```

**章节来源**
- [server.py:1517-1530](file://server.py#L1517-L1530)

### POST /api/settings/test

用表单值或当前生效配置做一次最小连通性测试。

- 鉴权：**需要**。
- 请求体（object | null）：可传 `base_url`、`model`、`api_key`、`timeout`（默认 15 秒）；空 body 则测当前配置。

响应：`test_llm_connection(...)` 的结果（`{ ok, ... }` 形式）。

失败：
- `401`：`请先输入准许 ID`。
- 上游连接超时 / 鉴权失败 → 透传底层结果。

一行示例：

```bash
curl -X POST http://127.0.0.1:8321/api/settings/test \
  -H "Content-Type: application/json" \
  -d '{"model":"gpt-4o","timeout":10}'
```

**章节来源**
- [server.py:1531-1548](file://server.py#L1531-L1548)

### GET /api/multi-llm

查看多 LLM 槽位（`llm1` / `llm2` / `llm3`）配置。

- 鉴权：**需要**。

响应：`{ multi_llm: { llm1: {...}, llm2: {...}, llm3: {...} } }`。

失败：
- `401`：`请先输入准许 ID`。

一行示例：

```bash
curl http://127.0.0.1:8321/api/multi-llm
```

**章节来源**
- [server.py:1549-1555](file://server.py#L1549-L1555)

### PUT /api/multi-llm

增量更新多 LLM 槽位。

- 鉴权：**需要**。
- 请求体 `MultiLlmSettingsRequest`（任意子集槽位；每个槽位内部是 `MultiLlmRoleRequest`）：
  - `llm1` / `llm2` / `llm3`：其中任一为 `MultiLlmRoleRequest`（`base_url`、`model`、`api_key`，均为 string | null）。

响应：`{ ok: true, multi_llm: effective_multi_llm_masked() }`。

失败：
- `401`：`请先输入准许 ID`。

一行示例：

```bash
curl -X PUT http://127.0.0.1:8321/api/multi-llm \
  -H "Content-Type: application/json" \
  -d '{"llm1":{"base_url":"https://api.a.com","model":"gpt-4o"}}'
```

**章节来源**
- [server.py:1556-1568](file://server.py#L1556-L1568)

### POST /api/multi-llm/test

测试某一个 multi_llm 槽位。

- 鉴权：**需要**。
- 请求体（object | null）：
  - `role`（string | null，可选）：取值限定于 `MULTI_LLM_ROLES`；缺省 `"worker"`。
  - `base_url` / `model` / `api_key` / `timeout`（默认 15）：为空时依次回退到槽位当前值、LLM 基础配置值。

响应：`test_multi_llm_connection(role, {...})`。

失败：
- `401`：`请先输入准许 ID`
- `400`：`role 必须是 ...`（不在允许集合内）。

一行示例：

```bash
curl -X POST http://127.0.0.1:8321/api/multi-llm/test \
  -H "Content-Type: application/json" \
  -d '{"role":"worker","model":"gpt-4o"}'
```

**章节来源**
- [server.py:1569-1587](file://server.py#L1569-L1587)

### GET /api/tasks

列出已注册任务（来自 `registry.TASKS`）。

- 鉴权：**需要**。

响应：`{ tasks: [ ... ] }`，每项含：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `id` | string | 任务 ID |
| `name` | string | 任务名称 |
| `description` | string | 描述 |
| `skill` | string | 所属技能 |
| `variant` | string | 变体标识 |
| `variant_of` | string | 所属基任务 |
| `workdir` | string | 工作目录名 |

失败：
- `401`：`请先输入准许 ID`。

一行示例：

```bash
curl http://127.0.0.1:8321/api/tasks
```

**章节来源**
- [server.py:1588-1605](file://server.py#L1588-L1605)

### POST /api/task/{sid}/start

启动一个任务。该接口**立即返回 JSON**，不再走 SSE；事件通过 `GET /api/task/{sid}/events` 订阅。

- 鉴权：**需要**。
- 请求体 `TaskStartRequest`：
  - `task_id`（string，必填）：已在 registry 中登记的任务 ID。

前置校验顺序：
1. `task_id` 必须在 `registry.TASKS` 中，否则 `404`。
2. 同一 `sid` 已有 alive 任务 → `409`：`本会话已有未结束的任务`。
3. 其它会话存在存活任务 → `409`（含任务名与会话号）；最多 `TASK_MAX_SUSPENDED`（=1）个挂起任务。
4. 另一进程持有任务 → `409`。
5. 无法获得任务锁 → `409`：`该会话的任务正由另一个进程持有，请先在那边结束或中止`。

成功：`{ ok: true, session_id: sid, status: run.status }`。随后向 events 推一条 `task_start`（`task_id` + `name`）。

失败：
- `401`：`请先输入准许 ID`
- `404`：`任务 <task_id> 不存在`
- `409`：`本会话已有未结束的任务` / `任务「...」（会话 ...）尚未结束` / `任务「...」正由另一个进程运行` / `该会话的任务正由另一个进程持有...`

一行示例：

```bash
curl -X POST http://127.0.0.1:8321/api/task/demo-session/start \
  -H "Content-Type: application/json" \
  -d '{"task_id":"demo_budget_split"}'
```

**章节来源**
- [server.py:1702-1766](file://server.py#L1702-L1766)

### GET /api/task/{sid}/events?since={n}

SSE 事件流 + 断线续接。

- 鉴权：**需要**。
- 查询参数：
  - `since`（int，默认 0）：从第 n 条事件开始回放，避免重放历史。
- 响应：`text/event-stream`，每条形如 `data: {json}\n\n`，终态后推送 `type: task_stream_end`。

事件终止条件：当 `status in TERMINAL_STATUSES` 且 `idx >= total`。空闲超过 15 秒会发送 `: ping\n\n` 保活心跳（不污染 data 解析）。

失败：
- `401`：`请先输入准许 ID`
- `404`：`该会话没有可连接的任务运行`

一行示例：

```bash
curl -N "http://127.0.0.1:8321/api/task/demo-session/events?since=0"
```

**章节来源**
- [server.py:1767-1798](file://server.py#L1767-L1798)

### GET /api/task/{sid}/state

本次运行的当前真相（状态、待答检查点、token 等）。只在进程内 `TASK_RUNS` 查找；无记录即 404。

- 鉴权：**需要**。

响应结构源自 `task_view_state(run)`：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `status` | string | `running` / `waiting` / `done` / `failed` / `stopped` 之一 |
| `alive` | boolean | `status not in ("done","failed","stopped")` |
| `task_state` | object | 任务状态快照（见下方说明） |
| `next_event_index` | int | 下一个事件序号 |
| ... | ... | 其余为运行时辅助信息 |

> `task_state/state_dict()` 快照的含义：它保存这次运行的当前状态机器信息，包括 `status`、`checkpoint`（检查点）、`progress`、`console`（尾部输出）、`console_meta` 等。当会话被卸载到磁盘后，前端用这个快照恢复界面进度和"待回答"卡片。

失败：
- `401`：`请先输入准许 ID`
- `404`：`该会话没有可查询的任务运行（可能已结束或服务已重启）`

一行示例：

```bash
curl http://127.0.0.1:8321/api/task/demo-session/state
```

**章节来源**
- [server.py:1799-1813](file://server.py#L1799-L1813)
- [server.py:1097-1115](file://server.py#L1097-L1115)

### GET /api/task/{sid}/console

命令行原文快照。与 `/events` 的区别：它支持"从现在往回看 N 行"，且在任务已结束、进程已重启后仍能回看落盘的尾部 200 行。

- 鉴权：**需要**。
- 查询参数（按源码签名均为 int 型）：
  - `since`（int，默认 0）
  - （`tail` 未在函数签名中声明，但仍可作为普通查询参数传入而不影响解析）

在线响应：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `lines` | array\<string\> | 控制台文本行 |
| `total` | int | 累计行数 |
| `since` | int | 首个索引（`= max(0, total - len(lines))`） |
| `meta` | object | 附加元信息 |
| `status` | string | 当前状态 |
| `live` | boolean | 仍在运行中 |

离线响应（不在内存中）：`live = False`、`since = 0`、`lines` 取自 `task_state.console`。

失败：
- `401`：`请先输入准许 ID`

一行示例：

```bash
curl -N "http://127.0.0.1:8321/api/task/demo-session/console"
```

**章节来源**
- [server.py:1814-1853](file://server.py#L1814-L1853)

### POST /api/task/{sid}/respond

应答检查点。支持五种 mode。

- 鉴权：**需要**。
- 请求体 `TaskRespondRequest`：
  - `text`（string，默认空）：用户正文
  - `fields`（object | null）：以 `{字段key: 值}` 形式的完整表单提交（mode=form/guide/multi_guide 用）

逻辑分支：

| mode | 行为 |
| --- | --- |
| `form` | 从 `guide.fields` 或顶层 `fields` 构建标签白名单，只收集白名单内的键；丢弃之外的键并在响应中通过 `ignored_keys` 告知 |
| `guide` | 同上（带说明文字/配图/文件选择器的表单） |
| `multi_guide` | 聚合各页 `multi_guide.pages[].guide.fields` 作为白名单 |
| `choice` | 在 `options` 里尝试匹配 `label == text` 或 `value == text`，命中则取 `value` 写入 checkpoint |
| 其它（`text`） | `value` 与 `content` 均为用户输入的文本 |

成功：`{ ok: true, status: run.status }`（表单模式额外返回 `ignored_keys`）。

失败：
- `401`：`请先输入准许 ID`
- `409`：`该会话没有等待中的任务（可能已结束或服务已重启）`
- `409`：`任务正在执行中，当前没有待应答的检查点`

```mermaid
flowchart TD
    Start(["POST /api/task/{sid}/respond"]) --> Auth["校验 Access ID"]
    Auth --> RunOk{"run 存在且 alive?"}
    RunOk -->|否| E409a["409 该会话没有等待中的任务"]
    RunOk -->|是| ModeCheck{"status == waiting?"}
    ModeCheck -->|否| E409b["409 任务正在执行中"]
    ModeCheck -->|是| PickMode["取 checkpoint.mode，默认 'text'"]
    PickMode --> Form{"mode 为 form/guide/multi_guide?"}
    Form -->|是| Gather["按 fields 白名单收集键→values"]
    Gather --> DoneOK["resolve_checkpoint(value=values)"]
    Form -->|否| Choice{"mode == choice?"}
    Choice -->|是| Match["匹配 options.label/value"]
    Match --> ResolveChoice["resolve_checkpoint(value=matched)"]
    Choice -->|否| TextPlain["resolve_checkpoint(value=text, content=text)"]
    DoneOK --> OKResp["返回 ok=true"]
    ResolveChoice --> OKResp
    TextPlain --> OKResp
```

**图表来源**
- [server.py:1854-1978](file://server.py#L1854-L1978)

**章节来源**
- [server.py:1854-1978](file://server.py#L1854-L1978)

### POST /api/task/{sid}/import_input_data

把已上传的文件解析为任务的 `input_data.py` 数据入口。

- 鉴权：**需要**。
- 请求体 `InputImportRequest`：
  - `filename`（string）：已经通过 `/api/upload/{sid}` 传到本会话 `uploads/` 的文件名。
- 实现依赖 `_task_form_module(run)`：若任务注册项中没有声明 `form_module`，会以 `409` 拒绝（语义为"该任务没有参数表单模块，无法解析 input_data.py"）。

失败：
- `401`：`请先输入准许 ID`
- `409`：任务无 `form_module` 声明时的拒绝提示。

一行示例：

```bash
curl -X POST http://127.0.0.1:8321/api/task/demo-session/import_input_data \
  -H "Content-Type: application/json" \
  -d '{"filename":"input_data.py"}'
```

**章节来源**
- [server.py:1979-2038](file://server.py#L1979-L2038)

### POST /api/task/{sid}/stop

中止任务，释放那一个挂起额度。中止不会立刻中断纯计算阶段，而是在下一个检查点生效。

- 鉴权：**需要**。

响应：`{ ok: true, status: run.status, effective_at: "<位置>" }`，其中 `effective_at` 取值为 `"下一步"` 或 `"下一个检查点"`，并同步一条 `task_abort` 结构化事件。

失败：
- `401`：`请先输入准许 ID`
- `404`：`该会话没有任务运行记录`

一行示例：

```bash
curl -X POST http://127.0.0.1:8321/api/task/demo-session/stop
```

**章节来源**
- [server.py:2039-2062](file://server.py#L2039-L2062)

### POST /api/session

创建新会话。

- 鉴权：**需要**。
- 请求体 `CreateSessionRequest`：
  - `kind`（string，默认 `"chat"`）：允许值 `"chat"` 或 `"task"`，其它值被回退为 `"chat"`。

成功：`{ session_id: sid }`，其中 `sid` 由 `%Y%m%d-%H%M%S` 生成，冲突时追加 `-N`。

失败：
- `401`：`请先输入准许 ID`

一行示例：

```bash
curl -X POST http://127.0.0.1:8321/api/session \
  -H "Content-Type: application/json" \
  -d '{"kind":"chat"}'
```

**章节来源**
- [server.py:2063-2073](file://server.py#L2063-L2073)

### GET /api/sessions

会话列表。

- 鉴权：**需要**。

响应：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `sessions` | array | 会话条目（已按 `updated_at` 倒序） |
| `suspended_task` | object \| null | 当前占用挂起额度的任务；跨进程时带 `other_process: true` |
| `max_suspended` | int | `TASK_MAX_SUSPENDED`（=1） |

会话条目字段：`id`、`title`、`kind`、`created_at`、`updated_at`、`message_count`、`task_state`。

失败：
- `401`：`请先输入准许 ID`。

一行示例：

```bash
curl http://127.0.0.1:8321/api/sessions
```

**章节来源**
- [server.py:2074-2107](file://server.py#L2074-L2107)

### GET /api/session/{sid}

会话详情。

- 鉴权：**需要**。

响应：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `id` | string | 会话 ID |
| `title` | string | 标题（默认"新对话"） |
| `kind` | string | `chat` 或 `task` |
| `turns` | array | 回合列表 |
| `total_prompt_tokens` | int | prompt 总量 |
| `total_completion_tokens` | int | completion 总量 |
| `usage_estimated` | boolean | 是否存在估算 token |
| `task_state` | object \| null | 运行中取 `run.state_dict()`，否则落盘快照 |
| `task_live` | boolean | 是否在内存中活跃 |
| `task_event_count` | int | `run.next_index()` |
| `zwcad_bindings` | array | 已绑定的 ZWCAD 文档 |
| `zwcad_max_bind` | int | `MAX_ZWCAD_BINDINGS` |

失败：
- `401`：`请先输入准许 ID`

一行示例：

```bash
curl http://127.0.0.1:8321/api/session/demo-session
```

**章节来源**
- [server.py:2108-2129](file://server.py#L2108-L2129)

### PATCH /api/session/{sid}

重命名会话。

- 鉴权：**需要**。
- 请求体 `RenameRequest`：
  - `title`（string，必填）：会自动 strip；空串 → `400`；超 80 字符截断至 80。

响应：`{ id: sid, title: title }`。

失败：
- `401`：`请先输入准许 ID`
- `400`：`标题不能为空`

一行示例：

```bash
curl -X PATCH http://127.0.0.1:8321/api/session/demo-session \
  -H "Content-Type: application/json" \
  -d '{"title":"我的第一次任务"}'
```

**章节来源**
- [server.py:2130-2141](file://server.py#L2130-L2141)

### DELETE /api/session/{sid}

删除会话。

- 鉴权：**需要**。
- 语义：从 `TASK_RUNS` 弹出并置 `deleted=True`，调用 `request_stop()`；从 sessions 与 MANAGERS 移除；`drop_relay`；再以墓碑策略注销目录（必要时留 `.trash-<sid>` 或 `.deleted` 标记）。

响应：`{ ok: true, cleaned: bool(cleaned) }`。

失败：
- `401`：`请先输入准许 ID`

一行示例：

```bash
curl -X DELETE http://127.0.0.1:8321/api/session/demo-session
```

**章节来源**
- [server.py:2142-2149](file://server.py#L2142-L2149)

### GET /api/stats/{sid}

会话统计数据快照。

- 鉴权：**需要**。

响应：`manager.stats_snapshot(sid)`（含累计 prompt/completion token、估算标记等）。

失败：
- `401`：`请先输入准许 ID`

一行示例：

```bash
curl http://127.0.0.1:8321/api/stats/demo-session
```

**章节来源**
- [server.py:2150-2161](file://server.py#L2150-L2161)

### POST /api/upload/{sid}

上传文件（multipart/form-data）。

- 鉴权：**需要**。
- 内容类型：**必须是 multipart/form-data**，字段名 `file`（FastAPI 的 `UploadFile` 参数）。
- 校验链：
  1. `manager.get(sid)` —— 会话不存在 → `404`。
  2. 扩展名校验 `ALLOWED_EXTS`：`.png/.jpg/.jpeg/.gif/.webp/.bmp/.dxf/.txt/.csv/.py/.igs/.iges`，否则 `400`。
  3. `_safe_name(Path(filename).name)` —— 非法文件名 → `400 非法文件名`。
  4. 分块循环读，每块累计字节数，超过 `MAX_UPLOAD_BYTES`（50MB）→ `413`。
- 图像类文件会尝试生成缩略图 data URL（受 Pillow 可用性影响）。

成功响应：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `ok` | boolean | 始终 true |
| `filename` | string | 安全后的文件名 |
| `path` | string | 绝对路径 |
| `size_bytes` | int | 上传大小 |
| `preview_data_url` | string \| null | 图片缩略图的 data URL |

失败：
- `401`：`请先输入准许 ID`
- `400`：`不支持的文件类型：...`
- `400`：`非法文件名`
- `413`：`文件超过 50MB 上限，请压缩后再传`

一行示例：

```bash
curl -F "file=@./draft.dxf" http://127.0.0.1:8321/api/upload/demo-session
```

**章节来源**
- [server.py:2162-2208](file://server.py#L2162-L2208)

### GET /api/uploads/{sid}

列出会话的上传目录文件。

- 鉴权：**需要**。
- 成功后先 `manager.get(sid)` 保证会话被加载。

响应：`{ count: int, files: [{ filename, path, size_bytes }] }`。

失败：
- `401`：`请先输入准许 ID`

一行示例：

```bash
curl http://127.0.0.1:8321/api/uploads/demo-session
```

**章节来源**
- [server.py:2209-2226](file://server.py#L2209-L2226)

### GET /file/{sid}/{filename}

下载上传的文件。

- 鉴权：**需要**。
- 校验：`_safe_name(sid)` 与 `_safe_name(filename)` 任一失败 → `400 非法路径`；文件不存在 → `404 文件不存在`。
- 响应：`FileResponse`，`media_type` 来自 `mimetypes.guess_type`，`Content-Disposition` 由 `filename=` 触发下载。

失败：
- `401`：`请先输入准许 ID`
- `400`：`非法路径`
- `404`：`文件不存在`

一行示例：

```bash
curl -O "http://127.0.0.1:8321/file/demo-session/draft.dxf"
```

**章节来源**
- [server.py:2227-2245](file://server.py#L2227-L2245)

### GET /download/{sid}/{filename}

下载会话产物（`outputs/`）。

- 鉴权：**需要**。
- 路径拼接为 `_session_dir(sid) / "outputs" / filename`，不存在则 `404`。
- 注意：此端点强制下载（传入了 `filename=`）。

失败：
- `401`：`请先输入准许 ID`
- `400`：`非法路径`
- `404`：`文件不存在`

一行示例：

```bash
curl -O "http://127.0.0.1:8321/download/demo-session/report.html"
```

**章节来源**
- [server.py:2246-2262](file://server.py#L2246-L2262)

### GET /preview/{sid}/{filename}

内联预览产出物（不带 attachment）：HTML 浏览器内渲染、图片直接显示。

- 鉴权：**需要**。
- 路径同为 `outputs/`，不存在 → `404`。
- 关键区别：**不传 `filename=`**，因此 `Content-Disposition` 为 `inline`。

失败：
- `401`：`请先输入准许 ID`
- `400`：`非法路径`
- `404`：`文件不存在`

一行示例：

```bash
curl http://127.0.0.1:8321/preview/demo-session/report.html
```

**章节来源**
- [server.py:2263-2281](file://server.py#L2263-L2281)

### GET /guide_img/{sid}/{name}

指引配图专用通道（`outputs/guide_img/<name>`）。其目的让任务原图可被前端引用但不进入 `/download` 产物清单。

- 鉴权：**需要**。
- 路径前缀为 `outputs/guide_img/`，不存在 → `404 图片不存在`。
- 默认媒体类型 `image/png`。

失败：
- `401`：`请先输入准许 ID`
- `400`：`非法路径`
- `404`：`图片不存在`

一行示例：

```bash
curl http://127.0.0.1:8321/guide_img/demo-session/figure1.png
```

**章节来源**
- [server.py:2282-2326](file://server.py#L2282-L2326)

### GET /api/zwcad/documents

列出 ZWCAD 内已打开的文档。

- 鉴权：**需要**。
- 实现：`_zwcad_live()`，优先走 `mcp_tools.discover_documents()`，否则回退 `zwcad_bridge.discover()`。
- 当依赖缺失时返回：`{ status:"error", code:"dependency", running:false, documents:[], count:0, error:"...", hint:"..." }`，并提供 `link.mode="none"`。

常见响应字段：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `status` | string | 整体状态（`ok` 或 `error`） |
| `code` | string | `ok` / `dependency` / `bridge_error` |
| `running` | boolean | ZWCAD 是否存活 |
| `documents` | array | 文档清单，每项含 `document` / `name` / `full_name` / `index` / `active` / `entity_count` |
| `count` | int | 文档数 |
| `max_bind` | int | `MAX_ZWCAD_BINDINGS` |
| `link` | object | 联动诊断（`mode` + `note`） |
| `error` | string | 错误详情 |

失败：
- `401`：`请先输入准许 ID`

一行示例：

```bash
curl http://127.0.0.1:8321/api/zwcad/documents
```

**章节来源**
- [server.py:2327-2334](file://server.py#L2327-L2334)

### GET /api/zwcad/selection

读取 ZWCAD 当前选中的图元（只读）。

- 鉴权：**需要**。

成功响应：`{ ok: true, handles: string[], entities: [...], document: string }`。

失败：
- `401`：`请先输入准许 ID`
- 依赖缺失：`{ ok: false, handles: [], error: "ZWCAD 联动模块未加载" }`
- COM 探测异常：`{ ok: false, handles: [], error: "<类型>: <信息>" }`
- 上层返回 `status == "error"`：`{ ok: false, handles: [], error: result.message }`

一行示例：

```bash
curl http://127.0.0.1:8321/api/zwcad/selection
```

**章节来源**
- [server.py:2335-2353](file://server.py#L2335-L2353)

### GET /api/session/{sid}/zwcad_bindings

查看会话已绑定的 ZWCAD 文档。

- 鉴权：**需要**。

响应：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `session_id` | string | 会话 ID |
| `bindings` | array | 绑定清单 |
| `count` | int | 数量 |
| `max_bind` | int | 上限 |
| `linked` | boolean | 是否有绑定 |

失败：
- `401`：`请先输入准许 ID`

一行示例：

```bash
curl http://127.0.0.1:8321/api/session/demo-session/zwcad_bindings
```

**章节来源**
- [server.py:2354-2367](file://server.py#L2354-L2367)

### POST /api/session/{sid}/zwcad_bindings

绑定或解绑 ZWCAD 文档（空数组 = 全部解除）。

- 鉴权：**需要**。
- 请求体 `ZwcadBindingsRequest`：
  - `documents`（array，默认 `[]`）：每项可以是文档标识字符串，也可以是对象 `{ document, name, full_name, index, active, entity_count }`。

服务端会做数量与结构校验（超限直接 `400`），ZWCAD 存活时会进一步验证每项 `document` 确实当前打开，否则拒绝。

成功响应：

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `ok` | boolean | true |
| `session_id` | string | 会话 ID |
| `bindings` | array | 清洗后的绑定 |
| `count` | int | 数量 |
| `max_bind` | int | 上限 |
| `linked` | boolean | 是否仍有绑定 |

失败：
- `401`：`请先输入准许 ID`
- `400`：由 `manager.set_zwcad_bindings` 返回的错误信息，例如 `文档 "..." 当前没有在 ZWCAD 中打开`

一行示例：

```bash
curl -X POST http://127.0.0.1:8321/api/session/demo-session/zwcad_bindings \
  -H "Content-Type: application/json" \
  -d '{"documents":["Drawing1"]}'
```

**章节来源**
- [server.py:2368-2390](file://server.py#L2368-L2390)

### GET /api/manager/{sid}/state

Manager 状态机快照，供前端面板画阶段条以及给出"现在到哪一步了"的权威答案。

- 鉴权：**需要**。
- 若会话目录不存在 → `404`：`会话 <sid> 不存在`。

响应：`_manager_of(sid).snapshot()` 合并 `relay_of(sid).snapshot()`（`relay` 字段）。

失败：
- `401`：`请先输入准许 ID`
- `404`：`会话 <sid> 不存在`

一行示例：

```bash
curl http://127.0.0.1:8321/api/manager/demo-session/state
```

**章节来源**
- [server.py:2391-2416](file://server.py#L2391-L2416)

### POST /api/manager/{sid}/chat

咨询 Manager。SSE 流，事件与 `/api/chat/{sid}` 同名（同一套读法）。重要特性：**任务在跑也照答**——它只看状态机快照，不碰会话 runner。

- 鉴权：**需要**。
- 请求体 `ManagerChatRequest`：
  - `message`（string，必填）：会被 strip；空 → `400`。

响应：`text/event-stream`，事件包括 `final_answer`（可转述）、`error`、`__done__`。当 `final_answer.content` 含转述段落时，会通过 `_post_relay` 投递到 relay inbox，并以回执替换展示内容；`relay.ok` / `relay.note` 反映投递结果。

失败：
- `401`：`请先输入准许 ID`
- `404`：`会话 <sid> 不存在`
- `400`：`消息不能为空`

一行示例：

```bash
curl -N "http://127.0.0.1:8321/api/manager/demo-session/chat" -H "Content-Type: application/json" -d '{"message":"帮我解释当前步骤"}'
```

**章节来源**
- [server.py:2417-2481](file://server.py#L2417-L2481)

### POST /api/chat/{sid}/stop

停止本轮聊天（调用 runner.stop）。

- 鉴权：**需要**。

响应：`{ ok: true, message: "已请求停止" }`。

失败：
- `401`：`请先输入准许 ID`

一行示例：

```bash
curl -X POST http://127.0.0.1:8321/api/chat/demo-session/stop
```

**章节来源**
- [server.py:2482-2491](file://server.py#L2482-L2491)

### POST /api/chat/{sid}

发送消息，SSE 流式回复。

- 鉴权：**需要**。
- 请求体 `ChatRequest`：
  - `message`（string，必填，strip 后非空）
  - `image_urls`（array\<string\>，可选）：本地图片路径，会在服务端生成 thumbnail data URL 并转为 `/file/{sid}/{filename}` 链接。

前置校验：
1. 同一 runner 已有 alive 任务 → `409`：`该会话的任务还未结束，不能同时对话；如需聊天请先中止任务。`
2. `kind == "task"` → `409`：`任务记录为只读：参数与成果可查看下载，想继续改请新建任务。`
3. `message` 空 → `400`：`消息不能为空`

事件要点：
- `llm_speed` 事件会填充 `current_tps` / `last_llm`，累计 `stream_prompt` / `stream_completion` / `estimated` 及缓存命中率。
- `final_answer` 事件携带 `usage`（prompt/completion/total/estimated/cached_tokens/cache_prompt_tokens）与 `downloads`（附件）。
- `stopped` 事件会把该轮消耗的 token 加进会话总量但不写 turns。
- 正常结束时会推入一条 `turn_stats`（含 `elapsed_sec` / `usage`）。

响应：`text/event-stream`，结束时终止。

失败：
- `401`：`请先输入准许 ID`
- `409`：`该会话的任务还未结束，不能同时对话；如需聊天请先中止任务。`
- `409`：`任务记录为只读：参数与成果可查看下载，想继续改请新建任务。`
- `400`：`消息不能为空`

一行示例：

```bash
curl -N "http://127.0.0.1:8321/api/chat/demo-session" \
  -H "Content-Type: application/json" \
  -d '{"message":"你好"}'
```

**章节来源**
- [server.py:2492-2687](file://server.py#L2492-L2687)

### 静态资源（SPA）

以下端点**不需要**鉴权。所有响应都带上 `NO_CACHE_HEADERS`（`Cache-Control: no-store, no-cache, must-revalidate, max-age=0`；`Pragma: no-cache`；`Expires: 0`）。

| URL | 目标文件 | 媒体类型 |
| --- | --- | --- |
| `GET /` | `static/index.html` | 默认 |
| `GET /app.js` | `static/app.js` | `application/javascript; charset=utf-8` |
| `GET /style.css` | `static/style.css` | `text/css; charset=utf-8` |
| `GET /markdown.js` | `static/markdown.js` | `application/javascript; charset=utf-8` |
| `GET /umi-logo-orbit-refined.svg` | `static/icons/umi-logo-orbit-refined.svg` | `image/svg+xml` |
| `GET /umi-logo-orbit-refined.png` | `static/icons/umi-logo-orbit-refined.png` | `image/png` |
| `GET /umi-logo-orbit-gray.svg` | `static/icons/umi-logo-orbit-gray.svg` | `image/svg+xml` |
| `GET /umi-logo-still-gray.svg` | `static/icons/umi-logo-still-gray.svg` | `image/svg+xml` |

一行示例：

```bash
curl http://127.0.0.1:8321/
```

**章节来源**
- [server.py:2688-2760](file://server.py#L2688-L2760)

## 架构与数据流概览

```mermaid
graph TB
    subgraph "客户端"
        Browser["浏览器 SPA<br/>index.html + app.js"]
        Curl["curl / 第三方调用方"]
    end

    subgraph "FastAPI 应用"
        Routes["路由层 server.py"]
        Auth["_verify_access<br/>Cookie: cad_agent_access"]
        SessionMgr["SessionManager"]
        Registry["任务注册表 registry"]
        TaskRun["TaskRun (内存运行态)"]
        FileManager["文件/上传处理"]
        Zwcad["ZWCAD / mcp_tools 桥"]
        Manager["ManagerMachine"]
    end

    subgraph "存储"
        Sessions[("会话目录<br/>USER_HISTORY_DIR/<user>/<sid>")]
        Uploads[("uploads/ 子目录")]
        Outputs[("outputs/ 子目录")]
        Settings[("settings.json / settings.local.json")]
    end

    Browser --> Routes
    Curl --> Routes
    Routes --> Auth
    Routes --> SessionMgr
    Routes --> Registry
    Routes --> TaskRun
    Routes --> FileManager
    Routes --> Zwcad
    Routes --> Manager

    SessionMgr --> Sessions
    FileManager --> Uploads
    TaskRun --> Outputs
    SessionMgr --> Settings
```

**图表来源**
- [server.py:93-120](file://server.py#L93-L120)
- [server.py:1063-1115](file://server.py#L1063-L1115)
- [server.py:2063-2161](file://server.py#L2063-L2161)

## 错误码速查表

| 状态码 | 触发位置 | 原因 |
| --- | --- | --- |
| 400 | 多处 | 非法会话 ID、非法文件名、`temperature`/`timeout`/`max_tokens` 越界、`base_url` 格式、至少一个字段、标题为空、`sid/filename` 路径不合法、`message` 为空、不支持的文件类型 |
| 401 | 绝大多数 `/api/*` | 未携带 Cookie `cad_agent_access` 或值不等于 `ACCESS_ID` |
| 404 | `/api/session/{sid}`、`/api/manager/{sid}/state`、多个下载/预览端点 | 会话目录不存在、文件不存在、无任务运行记录 |
| 409 | `/api/task/{sid}/start`、`/api/task/{sid}/respond`、`/api/task/{sid}/stop`、`/api/chat/{sid}` | 本会话已有未完成的任务、任务已结束或不是 waiting、另一进程持锁、`form_module` 未声明、任务与对话并发、任务记录为只读 |
| 413 | `/api/upload/{sid}` | 上传体积 > `MAX_UPLOAD_BYTES`（50 MB） |
| 500+ | 文件系统/反序列化等内部异常 | 通常不主动抛出，而是记录日志并返回部分失败的数据；如上传写入、会话持久化、缩略图生成异常 |

此外需注意：

- `/_zxcad_import_error` 与 `zwcad_bridge` 为 `None` 时，`/api/zwcad/documents` 仍返回成功响应体（`status: "error" / code: "dependency"`），而非错误码。
- 会话删除时无论文件是否真正清理干净都会立即从列表中消失；残留会留下 `.trash-<sid>` 或 `.deleted` 标记，下次启动时清除。

**章节来源**
- [server.py:1385-1587](file://server.py#L1385-L1587)
- [server.py:1702-1853](file://server.py#L1702-L1853)
- [server.py:1979-2326](file://server.py#L1979-L2326)
- [server.py:2327-2390](file://server.py#L2327-L2390)
- [server.py:2417-2687](file://server.py#L2417-L2687)

## 故障排查指南

### 问题：401 未授权

1. 确认是否已访问 `POST /api/access` 拿到 `Set-Cookie`。
2. 检查浏览器 Cookie `cad_agent_access` 的值是否恰好是 `cad-agent-2026`。
3. 用 `GET /api/access/check` 做能力探测：`401` 说明 Cookie 未到达。

### 问题：400 非法参数

- 检查 `PUT /api/settings` 的 `temperature ∈ [0,2]`、`timeout ∈ [1,3600]`、`max_tokens ≥ 0`。
- 检查 `PUT /api/settings/memory` 的 `base_url` 必须以 `http://` 或 `https://` 开头。
- 检查 `PATCH /api/session/{sid}` 的 `title` 非空。
- 检查上传文件的扩展名是否在 `ALLOWED_EXTS`。

### 问题：404 会话不存在

- 会话 ID 拼写是否正确。
- 服务重启后，只有 `/api/task/{sid}/state` 明确以 404 表达"已不在内存"；`/api/task/{sid}/console` 会退落到落盘快照。

### 问题：409 非表单/任务已结束/无 form_module

- `respond` 只在 `status == "waiting"` 时接受回答。
- `start` 同一会话只能有一个 alive 任务。
- `import_input_data` 要求任务注册项里有 `form_module`。
- 对话与任务共享 runner，二者互斥。

### 问题：413 超大上传

上传采用分块读取（1 MB/chunk），累计超限即中断。建议在上游压缩 DXF 或拆分大模型。

### 问题：ZWCAD 联动不可用

`/api/zwcad/documents` 会返回 `code: "dependency"` 与 `hint`，提示缺少 `pywin32` 与 `mcp`。这是**预期降级**，不影响主链路。

### 问题：删除会话后目录还在

这是设计行为。`_retire_session_dir` 优先 rmtree，失败则改为 `.trash-<sid>` 墓碑或 `.deleted` 标记，确保会话从列表消失；下次启动时 `_purge_tombstones` 再清理。

**章节来源**
- [server.py:93-120](file://server.py#L93-L120)
- [server.py:1451-1516](file://server.py#L1451-L1516)
- [server.py:2039-2062](file://server.py#L2039-L2062)
- [server.py:2162-2208](file://server.py#L2162-L2208)
- [server.py:2227-2326](file://server.py#L2227-L2326)
- [server.py:2327-2390](file://server.py#L2327-L2390)
- [server.py:547-607](file://server.py#L547-L607)

## 性能与安全性注意事项

- **GZip 中间件**：对 minimum_size 以上响应启用 gzip，JS/CSS 裸文件约 250KB → 压缩后约 30KB。
- **上传限流**：`MAX_UPLOAD_BYTES = 50 MB`，分块（1 MB）读取，避免一次性 read() 打爆内存；超限直接 413。
- **缩略图预算**：`THUMB_TARGET_BYTES = 200 KB`，通过多级分辨率与 JPEG 质量迭代逼近；Pillow 不可用时回退原图。
- **Pillow 缺失降级**：未安装 Pillow 时会 print 提示并以原图 data URL 直出，可能超出 200KB。
- **会话磁盘清理**：`.trash-<sid>` 与 `.deleted` 标记配合幂等重试；`_make_writable` 摘除 Windows 只读位后再删。
- **并发安全**：`TASK_RUNS` 是进程级内存字典；单进程内 `TASK_MAX_SUSPENDED = 1`，同时扫描磁盘状态与文件锁来防御跨进程绕过。
- **事件保活**：`/api/task/{sid}/events` 空闲 15 秒发 `: ping\n\n` 保持长连接。
- **无缓存头**：所有 SPA 静态资源均返回 `no-store` 头，避免浏览器缓存旧版本。

**章节来源**
- [server.py:84-92](file://server.py#L84-L92)
- [server.py:163-200](file://server.py#L163-L200)
- [server.py:283-350](file://server.py#L283-L350)
- [server.py:547-607](file://server.py#L547-L607)
- [server.py:663-665](file://server.py#L663-L665)
- [server.py:1767-1798](file://server.py#L1767-L1798)
- [server.py:2688-2760](file://server.py#L2688-L2760)

## 结语

本参考文档覆盖了 `server.py` 中全部 FastAPI 路由，并按鉴权与设置、任务、事件流与状态、会话、上传与文件、ZWCAD 与 Manager、SPA 静态资源七大组逐一给出方法、URL、鉴权方式、请求体/响应体 Schema、错误码与一行调用示例。核心设计要点可归纳为：

1. **鉴权基于 Cookie `cad_agent_access`**，仅在 `/api/access`、`/api/access/check`、`/catalog/*` 与 SPA 静态资源上豁免。
2. **路径级 `_safe_name` 是文件/会话路径的唯一防线**，任何含 `..`、`/`、`\` 的值一律拒绝。
3. **任务与对话共用 runner 且互斥**，任务结束后才可对话；同时只允许一个挂起任务。
4. **事件流与状态分离**：`/events` 负责回放与实时，`/state` 只读内存真相，`/console` 专注命令行回溯。
5. **ZWCAD 联动可降级**，缺失依赖时返回结构化错误而非报错退出。