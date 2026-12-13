# 用 MCP / HTTP 驱动 UMI Work 的任务服务

> 写给**接进来的 agent**：怎么把一条任务跑完、怎么把产物取走、哪些错不该自己扛。
> **第一次接入先读仓库根的 `AGENT_HANDOFF.md`**（地址、凭据在哪、自检脚本、排障对照）；
> 人读的完整版本是 `docs/13-agent-api.md`；这里只写动线与坑。
> 动手前跑一次 `python devtools/agent_probe.py`：只用标准库、只用 GET、绝不启动任务。

## 什么时候用

对方是一个开着 UMI Work 的任务服务（FastAPI + 单页前端）的机器，你要：
跑一条注册在它的 `tasks/` 里的任务、回答跑到一半问人的闸门、把产出的图/表/报告取走。
两条等价入口：HTTP `/api/agent/*` 与 MCP `/mcp`（**同一批处理函数**，行为不可能不一致）。

## 第一步永远是读自述（不用 token）

```
GET http://<host>:8321/api/agent/hello
```

它给你：端点清单、token 配了哪几把（`levels.read/act`）、MCP 是否挂载
（`mcp.path` / `mcp.groups` / `mcp.tools`）、以及建议动线。
MCP 侧对应 `list_capabilities`。**别猜 task_id、别猜地址**。

鉴权：请求头 `X-Agent-Token: <token>`（或 `Authorization: Bearer`；
客户端不支持自定义头才用 `?token=`）。两把 token 分工严格：`read` 只能观测，
`act` 能替你回答闸门与启停任务。**没有配 token 时整层是关的**（503，不是 401）。

## 连不上时先对这三条

| 症状 | 真相 | 怎么办 |
|---|---|---|
| `421 Misdirected Request` / `Invalid Host header` | MCP 有 DNS-rebinding 保护，默认只放过 localhost | 服务端在 `settings.json` 配 `agent_mcp_allowed_hosts`（如 `["192.168.x.*:8321"]`），重启服务。这不是 token 问题 |
| `503` 且提示 `agent_tokens` | 整层没配 token 就是**关的**（故意的） | 让服务端配 `read`/`act`，或设环境变量 `CAD_AGENT_READ_TOKEN` / `CAD_AGENT_ACT_TOKEN`（按 mtime 热读，不用重启） |
| `/mcp` 回 307 | Starlette 的 mount 补尾斜杠 | 让客户端**跟随重定向**（307 会带着方法、请求体和未变的 Host 重发），或直接把 URL 写成 `/mcp/` |

## 固定动线

1. `list_catalog` → 拿合法 `task_id`（含变体条目，如 `xxx_strict` / `xxx_loose`）、每条的步数与
   **跑完会交付哪些文件**、`occupancy`（同时允许几个挂起任务）。
   1.5 `task_manifest(task_id)` → **启动之前**读它吃什么、哪步问人、哪步开命令行、交付物可选性。
   字段键与默认值**仍然只在第一个闸门里**（那是任务 `form.py` 现算的，不复制到声明层）——
   所以先用 manifest 缩小选择，再启动去读 `task_gate`，别拿"跑起来看看"当侦察手段。
2. `create_session` → `sid`。
3. 要输入文件就先 `upload_file`（本机 agent 给 `path`，远程给 `name`+`b64`）；
   有参数文件就 `import_input_data` 把它变成这一轮的输入基底。
4. `start_task(sid, task_id)` → **task_id 必填**，没有默认任务。
5. 轮询 `task_events(sid, since=<你上次的 next>)`。游标自己存；`wait=20` 可以挂着等，
   比死循环快轮询省得多。心跳、每轮小结、影响区域、代答留痕都在事件里。
6. 出现待答闸门 → `task_gate(sid)` 读清楚（`mode` / `prompt` / `options[{value,label}]` /
   `field_keys`）→ `answer_gate`：`choice`/`text` 回 `{"text": "<value 或 label>"}`，
   表单回 `{"fields": {...}}`。
7. 结束（`status` 到 done/failed/stopped）→ `list_artifacts(sid)` → `fetch_artifact`。

## 六条坑（每条都真实存在，不是假设）

- **409 说明有人占着额度**：服务本来就限制同时只允许有限个挂起任务（还有跨进程文件锁）。
  被挡回时**别重试**，去看 `suspended_task` 是谁、要不要先 `stop_task`。
- **"状态读不到"≠"没跑"**：`state` 会优先读活 run、其次读磁盘。若你读到 `status` 为空，
  先重读一次 `state`（缓存比磁盘旧的情况修好了），**不要重跑任务**——
  重跑是最贵的错误反应。
- **闸门回什么以 `gate` 为准**：白名单外的字段键不会静默采纳也不会静默丢，
  会以 `ignored_keys` 原样回给你。看到了就改，别当成成功。
- **代答会留痕**：你回答的闸门会在界面上标成「🤖 外部 agent 代答」。这是设计，
  不是 bug——别试图伪装成操作者本人。
- **`stop` 是中止不是暂停**：正在跑的模型请求与子进程会被掐断，已产出的产物还在。
- **别在闸门等待期间反复 `answer`**：一次闸门只解一次；重复回答会被忽略并留下噪声。

## 产物怎么调度（`kind` 决定你该拿哪个）

| kind | 是什么 | 你该怎么做 |
|---|---|---|
| `deliverable` | 右栏登记过的**交付物**（在会话 `outputs/` 下） | 默认就取这些 |
| `session` | 会话根目录的文件 | 一般是交付物的副本或历史版本，先比 `mtime` |
| `work` | 任务工作目录里的**中间件**（试算阶梯、状态 json、工程图） | 只在需要追溯过程时取，别当交付物 |

规则：`path` 是**相对会话目录**的路径，原样回传即可；绝对路径 400、越出会话目录 403；
默认上限 20MB（`max_mb` 最多 100），超限回 413 —— 先看 `list_artifacts` 的 `bytes` 再取，
**不要盲目 fetch 大 DXF**：几十 MB 的 base64 会吃掉你一整轮上下文。
文本类（`report.md` / `*.csv` / `*.json`）加 `text=1` 直接拿字符串，省一次解码；
二进制加 `text=1` 会 415。`uploads/` 不在清单里（那是输入，不是产物）。

跨会话取物：先 `list_sessions(task=<task_id>)` 找到那条会话，再用它的 `sid` 走上面两步。

## 边界（超出就别硬试）

同时只允许有限个挂起任务；闸门"该回什么"是任务的 `flow.yaml` 决定的，接入层不判断、
也不替你决定要不要继续迭代；鉴权是"知道 token 就能用"的粗粒度，**不要把服务直挂公网**
（要露出去先加反代做 TLS 与限流）。`import_input_data` 的解析由任务自己的表单模块做，
表单上没有的键也留得住——但认不认得出来，看它回的 `notes`。
