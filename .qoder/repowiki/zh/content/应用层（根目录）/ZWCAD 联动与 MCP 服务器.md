# ZWCAD 联动与 MCP 服务器

<cite>
**本文档引用的文件**   
- [zwcad_bridge.py](file://zwcad_bridge.py)
- [mcp_tools.py](file://mcp_tools.py)
- [tools.py](file://tools.py)
- [server.py](file://server.py)
</cite>

## 目录
1. [简介](#简介)
2. [项目结构](#项目结构)
3. [核心组件](#核心组件)
4. [架构总览](#架构总览)
5. [组件详解](#组件详解)
6. [依赖关系分析](#依赖关系分析)
7. [性能注意事项](#性能注意事项)
8. [故障排查指南](#故障排查指南)
9. [结论](#结论)

## 简介

本章节说明「ZWCAD 联动」模块如何从 FastAPI Web 服务一路桥接到 Windows COM：`zwcad_bridge.py` 负责探测进程、连接 `zwcad.app`、在独立 STA 线程上操作文档；`mcp_tools.py` 把 bridge 的导出函数包装成 MCP / LangChain 可调用的工具；`tools.py` 负责当前会话的绑定数量上限与会话隔离；`server.py` 暴露给浏览器的 ZWCAD REST 接口（`zwcad_documents`、`zwcad_selection`、`zwcad_bindings_get`、`zwcad_bindings_set`、`zwcad_live`）是浏览器调用这些能力的入口。

整个链路的设计目标是：**失败永远不抛异常，只返回标准 JSON 字典**。当 pywin32/comtypes 未安装、ZWCAD 没运行或文档句柄无效时，ezdxf 主链路照常工作，只是“ZWCAD 实时联动”功能不可用。

## 项目结构

```mermaid
graph TB
    Browser["浏览器 / 前端 UI"] --> Server["FastAPI server.py<br/>REST 入口"]
    Server --> ToolsPy["tools.py<br/>会话绑定 + MAX_ZWCAD_BINDINGS"]
    Server --> MCPTools["mcp_tools.py<br/>MCP 工具注册 + 安全校验"]
    MCPTools --> Bridge["zwcad_bridge.py<br/>COM STA 线程 + 连接缓存"]
    Bridge --> COM["ZWCAD.Application<br/>COM 对象"]
    MCKernel["zwcad_mcp_server.py<br/>(子进程或远程)"] --- MCPParent["mcp_tools.py<br/>MultiServerMCPClient"]
```

**图来源**  
- [server.py:1-60](file://server.py#L1-L60)
- [mcp_tools.py:1-100](file://mcp_tools.py#L1-L100)
- [zwcad_bridge.py:1-60](file://zwcad_bridge.py#L1-L60)

`server.py` 在导入 `zwcad_bridge` 与 `mcp_tools` 时使用 try/except 包起来，任一依赖缺失只会让这两个模块变成 `None`，并记录 `_ZWCAD_IMPORT_ERROR`，不影响后续的 ezdxf、任务编排、文件上传下载等功能。

**小节来源**  
- [server.py:20-45](file://server.py#L20-L45)

## 核心组件

| 模块 | 职责 | 关键常量 / 状态 |
|---|---|---|
| `zwcad_bridge.py` | COM 后端探测、STA 工作线程、连接缓存、文档定位与几何绘制封装 | `PROG_IDS`、`MAX_BOUND_DOCUMENTS=3`、`DEFAULT_COM_TIMEOUT=25.0`、`_StaWorker`、`_connect_state` |
| `mcp_tools.py` | 构建 MCP 客户端参数、注册 `tool_group`、`register_task_tools(mcp)`、对每次写操作做 document 绑定校验 | `_State`、`TOOL_SPECS`、`FORCE_BRIDGE`、`_connections()` |
| `tools.py` | 会话级 thread-local 绑定存储、`normalize_zwcad_bindings`、`get_zwcad_bindings`、`bind_zwcad_bindings_for_thread` | `MAX_ZWCAD_BINDINGS=3`、`_zwcad_local`、`_zwcad_bindings_var` |
| `server.py` | FastAPI 路由、ZWCAD REST 接口、绑定读写、健康检查 | `bind_zwcad_bindings_for_thread`、`MAX_ZWCAD_BINDINGS` |

**小节来源**  
- [zwcad_bridge.py:20-45](file://zwcad_bridge.py#L20-L45)
- [mcp_tools.py:40-120](file://mcp_tools.py#L40-L120)
- [tools.py:1-80](file://tools.py#L1-L80)
- [server.py:25-50](file://server.py#L25-L50)

## 架构总览

从浏览器到 ZWCAD 的两条路径完全复用同一套 `document` 语义：

```mermaid
sequenceDiagram
    participant B as "浏览器"
    participant S as "server.py REST"
    participant T as "tools.py 绑定"
    participant M as "mcp_tools.py 工具层"
    participant C as "zwcad_bridge.py"
    participant L as "STA 线程"
    participant Z as "ZWCAD.COM"

    B->>S: zwcad_documents / zwcad_bindings_set
    S->>T: normalize_zwcad_bindings()
    T-->>S: 最多 MAX_ZWCAD_BINDINGS 条
    S->>M: mcp_tools._current_bindings()
    B->>S: add_line / open_document ...
    S->>M: _guard(document, needs_binding)
    M->>C: status() / discover() / open_document(...)
    C->>L: _com_call(fn, timeout)
    L->>Z: Application.GetDocument(...)
    Z-->>L: Document 对象
    L-->>C: 结果 dict
    C-->>M: {status:"ok", ...}
    M-->>B: JSON 文本
```

**图来源**  
- [server.py:50-90](file://server.py#L50-L90)
- [mcp_tools.py:380-450](file://mcp_tools.py#L380-L450)
- [zwcad_bridge.py:201-260](file://zwcad_bridge.py#L201-L260)

### STA 工作线程的生命周期

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> Running : "_ensure_started()"
    Running --> Running : "queue.put((fn,fut))"
    Running --> Recycled : "FutureTimeout -> recycle_if_wedged()"
    Recycled --> Running : "重新 CoInitializeEx 在新线程"
    Running --> Dead : "daemon 线程退出"
```

**图来源**  
- [zwcad_bridge.py:120-260](file://zwcad_bridge.py#L120-L260)

## 组件详解

### `zwcad_bridge.py`：COM 后端探测与 STA 线程

#### 整体设计

该模块是仓库中**唯一直接触碰 COM 的对象**，其注释明确划定了职责边界：只做“连接正在运行的 ZWCAD / 操作它的文档 / 读地图元”，不做几何计算和绘图策略；所有公开 API 是同步函数，内部把 COM 调用投递到一条专用的 STA 线程执行——因为 ZWCAD 的 IDispatch 是单线程套间模型，不能在 FastAPI 的事件循环线程里直接调用。

对外统一用 `_as_result` 装饰器把所有异常收敛成标准字典格式：`{"status": "error", "code": ..., "message": ..., "hint": ...}`，而正常返回值会补上 `"status": "ok"` 前缀。因此调用方永远不需要 try/except。

#### COM 后端探测

`com_backend()` 通过 `_load_backend()` 返回可用库名，按 `pywin32` → `comtypes` → `None` 的顺序尝试，结果被写入进程级缓存 `_backend_cache["tried"]`，后续调用不再重复 import，避免反复抛出 ImportError。

#### STA 工作线程 `_StaWorker`

`_StaWorker.__init__` 初始化一个 `queue.Queue`、一个 `threading.Event(_ready)`、启动计数 `_gen`、卡死代际 `_wedged_gen`、回收节流列表 `_recycle_times`。

- `_init_com` 根据后端名称调用 `pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)` 或 ctypes 版的 `ole32.CoInitializeEx(None, 0x2)`；若两个库都缺则抛出 `ZwcadError`，错误码为 `dependency`，hint 提示 `pip install pywin32`。
- `_loop` 是一个无限循环：先 `q.get()` 取出 `(fn, Future)`，用 `fut.set_running_or_notify_cancel()` 判断是否已被取消；随后置 `_busy_since = time.time()`，执行 `fn()` 并把结果写回 Future，最后置空 `_busy_since`。线程结束时统一调用 `_uninit_com()`。
- `_ensure_started` 使用双重 `if` + `_lock` 保证只起一条线程，并通过 `self._ready.wait(timeout=10.0)` 等待线程进入 COM 初始化完成，否则报 `com_thread` 错误。
- `call(fn, timeout)` 是对外唯一入口：构造 Future、放入队列、再 `fut.result(timeout)`；若超时则调用 `_recycle_if_wedged`，按代际、`_busy_since`、队列是否还有未消费任务、窗口期内已回收次数等条件决定是否抛弃旧 STA 线程，换用新的 `CoInitializeEx` 环境。

`_recycle_if_wedged` 的恢复逻辑非常克制：只有同一代调用且长时间卡在 `busy_since`、且窗口内回收次数未达到 `MAX_RECYCLES_PER_WINDOW` 时才换线，同时调用 `_reset_connect_cache()` 丢弃旧的 `Application` 代理，避免新旧 STA 共享同一个已失效的 COM 实例代理。

#### 连接缓存 `_connect_locked` 与失效机制

`_connect_state` 是一个进程内全局字典，保护字段包括锁、`app`（成功的 Application 对象）、`prog_id`、过期时间 `expires`、失败时间 `fail_at`、失败原因 `fail`、是否在连接中 `inflight`、连接建立时间 `since`。

`_reset_connect_cache()` 在加锁后把 `app`、`prog_id`、`expires` 置空。它会在以下时机被触发：

- 每次 `_reset_connect_cache()` 显式调用（如 STA 线程被回收时）；
- `_connect()` 中若命中 `inflight` 则直接快速失败，避免排队堵死。

`_connect_locked(backend, allow_launch)` 的连接顺序如下：

1. 对每个 `PROG_IDS`（`ZWCAD.Application`、`ZWCAD.Application.2024`）依次调用 `GetActiveObject` 与 `comtypes.client.GetActiveObject`；
2. 扫描运行对象表（ROT）：`_rot_app_candidates` 通过 `pythoncom.GetRunningObjectTable().EnumRunning()` 遍历 moniker，筛选出 displayName 包含 `ZWCAD` 的项，再用 `Dispatch(obj.QueryInterface(IUnknown))` 取回 Application 对象；
3. 若仍无结果，则通过 `zwcad_process_running()` 枚举 `zwcad.exe` 进程（基于 kernel32 Toolhelp 快照），若进程在运行且启动不足 `ZWCAD_STARTUP_GRACE_SEC`（默认 25 秒），直接报 `starting` 错误并给出 hint；
4. 进程存在或允许启动时，对每个 ProgID 调用 `Dispatch` / `CreateObject(dynamic=1)` 尝试附着或冷启动；
5. 都不成功时构造带详细错误信息的 `ZwcadError`（`attach_failed` 或 `not_running`）。

`_probe_timeout(process_running)` 用于决定超时粒度：`process_running == True` 时用 `ATTACH_TIMEOUT`（20 秒）；允许自动拉起时用 `LAUNCH_TIMEOUT`（150 秒）；其余情况给 8 秒。

#### 全部导出函数与返回值语义

| 导出名 | 用途 | 返回值语义 |
|---|---|---|
| `status()` | 查看 ZWCAD 联动链路状态 | `{status:"ok"|\"error\", code, message, hint, backend, version?}` |
| `discover()` | 列出用户已在 ZWCAD 打开的所有文档 | `{"status":"ok","documents":[{index,int; full_name,str; active,bool}]}`，无 ZWCAD 时返回 error |
| `pids()` | 查询本机正在运行的 ZWCAD 主进程 PID | `[pid, ...]`，为空表示未检测到 |
| `uptime_sec()` | 最早的那个 ZWCAD 进程的存活秒数 | `float` 或 `None`（取不到时） |
| `list_documents()` | 列出文档并对每个文档求 count 信息 | `{"status":"ok","documents":[document,...]}` |
| `open_document(path, activate, new_document)` | 打开已有图纸或新建空白文档 | `{"status":"ok","document":{"index/full_name/active"},"new":bool}`，找不到时 `code="not_found_document"` |
| `activate_document(document)` | 切换活动文档 | `{"status":"ok"}`，失败返回 error |
| `add_line(...)` | 画直线 | `{status:"ok", handle:str}`，新图元的 handle |
| `add_document(...)` | 批量绘制时的文档级操作 | 参见 bridge 内部实现 |
| `add_circle(...)` | 画圆 | `{status:"ok", handle:str}` |
| `add_polyline(...)` | 画多段线（可闭合） | `{status:"ok", handle:str}` |
| `add_arc(...)` | 画圆弧 | `{status:"ok", handle:str}` |
| `get_selection()` | 枚举当前选择集 | `{status:"ok", entities:[handle,...]}` |

其中 `document identity` 由 `{"index": int, "full_name": str, "active": bool}` 组成：`index` 是 ZWCAD `Documents.Item(i)` 的索引，`full_name` 是绝对路径，`active` 表示是否当前活动文档。

`add_line` / `add_document` / `add_circle` / `add_polyline` / `add_arc` 均接受 `layer`（不存在会自动创建图层）和 `focus`（绘制完成后自动重生成并把视口聚焦到新图元；批量绘制时传 `False`）两个参数。`get_selection()` 的实现采用 Lisp 枚举实体的方式（`_selection_via_lisp(doc)`），绕过 ZWCAD 原生 `SelectByRect` 不可靠的问题。

#### VARIANT 类型桥接

| 函数 | 作用 | 关键点 |
|---|---|---|
| `normalize_points(points)` | 支持 `[[x,y],...]`、`[{x,y},...]`、扁平 `[x0,y0,x1,y1,...]`、JSON 字符串 | 非数字时抛 `ZwcadError(code="bad_arg")` |
| `_variant(kind, payload)` | 显式打包 SAFEARRAY(VT_R8)，避免 pywin32 VARIANT 数组封送歧义 | 非 win32com 后端原样透传 |
| `_point_variant(x, y, z=0.0)` | 三点浮点坐标变体 | 内部调 `_variant("point", (x,y,z))` |
| `_array_variant(values)` | 一维浮点数组变体 | 内部调 `_variant("array", tuple(float(v)))` |

几何顶点提取走 `_entity_geometry(entity, dxf_type)`，按 DXF 类型分派读取 `Coordinates` / `StartPoint`+`EndPoint` 等属性，再由 `_xyz` 把 COM 返回的 tuple / SAFEARRAY / VARIANT 归一成 `(float, float, float)` 三元组；`_flat_coords(value)` 进一步把扁平坐标还原成 `[[x,y],...]`，并将精度对齐到小数点后 6 位以消除浮点抖动。

唯一标识层面，`_entity_handle(entity)` 优先取 entity 对象的 `.Handle` 属性（ZWCAD 稳定句柄），无法读取时降级到其它方式，供 `set_entity_color`、`set_entity_line_weight`、`delete_entity`、`zoom_to_entity`、`get_entity_info` 等命令识别目标实体。

**小节来源**  
- [zwcad_bridge.py:1-200](file://zwcad_bridge.py#L1-L200)
- [zwcad_bridge.py:201-360](file://zwcad_bridge.py#L201-L360)
- [zwcad_bridge.py:360-580](file://zwcad_bridge.py#L360-L580)

### `mcp_tools.py`：把 bridge 函数包装成 MCP 可调工具

#### 两级链路

`mcp_tools` 文档注释描述了 Agent 侧的唯一入口：

1. **首选 MCP**：通过 `langchain-mcp-adapters` 连接 `zwcad_mcp_server.py`（stdio 子进程，或通过 `ZWCAD_MCP_URL` 指定的远程 SSE/HTTP）。MCP 客户端会话常驻在一条专用事件循环线程上，服务端子进程只起一次。
2. **降级 bridge 直通**：`mcp` / `langchain_mcp-adapters` 未安装、子进程起不来，或者设置了 `ZWCAD_FORCE_BRIDGE=1` 时，直接在当前进程内调 `zwcad_bridge`（COM 仍然跑在 bridge 自己的 STA 线程上）。

无论走哪条路，工具都遵守同一约束：**每个写操作都必须显式带 `document`，且必须是本次会话已绑定的文档**。失败一律返回 JSON 文本，不抛异常。

#### 工具清单与 `tool_group(name)`

`TOOL_SPECS` 是一张形如 `("工具名", "bridge 函数名", args_schema, "描述", 是否需要 binding 校验, 超时)` 的清单，涵盖 `zwcad_status`、`zwcad_list_documents`、`zwcad_open_document`、`zwcad_activate_document`、`zwcad_add_line`、`zwcad_add_lwpolyline`、`zwcad_add_circle`、`zwcad_add_arc`、`zwcad_add_linear_dimension`、`zwcad_set_entity_color`、`zwcad_set_entity_line_weight`、`zwcad_delete_entity`、`zwcad_zoom_extents`、`zwcad_zoom_to_entity`、`zwcad_regen`、`zwcad_get_entity_info`、`zwcad_export_document` 等。

`tool_group(name)` 的作用是把清单规整为分组：不带 document 的参数类（如 `zwcad_status`、`zwcad_list_documents`、`zwcad_open_document`）归入一个无需二次绑定的组；带 document 参数的归入另一个需要 `_guard()` 校验的组。

#### `register_task_tools(mcp)` 与计数

`register_task_tools(mcp)` 的职责是按 `TOOL_SPECS` 逐一注册工具，并在注册过程中统计真正成功登记的数量，通过返回值告知调用方「本次会话到底有几条可用的 ZWCAD 工具」。这样即使某些工具的 schema 解析失败，也能继续注册其余工具而不中断整个任务加载流程。

#### 连接生命周期 `_owner` / `_ensure_started` / `_connections`

- `_connections()` 根据环境变量决定远程（`ZWCAD_MCP_URL` + `ZWCAD_MCP_TRANSPORT=sse|streamable-http`）还是本地（`ZWCAD_MCP_PYTHON` 解释器 + stdio）。
- `_owner()` 是常驻协程：先判断 `FORCE_BRIDGE` 并置 `_state.mode = "bridge"`，再 import `MultiServerMCPClient` 并 `client.session(SERVER_NAME)`，拿到工具表挂到 `_state.mcp_tools`；出错时同样回落到 bridge，并把错误写到 `_state.error`。
- `_ensure_started()` 用 `_state.lock` 防止重复启动，异步新建事件循环和 daemon 线程，调用 `asyncio.run_coroutine_threadsafe(_owner(), loop)`，最后 `await self.ready.wait()` 直到会话就绪或超时。
- `zwcad_mode()` 返回当前实际生效的链路值：`mcp` / `bridge` / `pending`；`zwcad_diagnostic()` 给出 mode、note、server_file、`mcp_tool_count`、`com_backend`、python 可执行文件路径等信息。

#### 绑定校验与安全守卫

`_current_bindings()` 通过 `import tools as cad_tools` 再调用 `get_zwcad_bindings()` 取得后端已经登记的绑定；`_match_binding(document, bindings)` 对 document 与绑定值做大小写无关、正反双向的匹配（`key in value or value in key`），兼容短文件名与完整路径。

`_guard_open_path(path)` 只允许打开「本会话产物目录 / 上传目录」里的文件，否则会返回 `path_not_allowed` 错误，提示先用 save_drawing 保存到会话产物目录再打开。

`_resolve_open_document(path)` 处理 `save_drawing` 只返回文件名、而 `open_document` 要求绝对路径 的不一致：在 outputs / uploads 目录里查同名文件，恰好匹配一个时返回其绝对路径，没有或多于一个时返回 None，由上层统一返回 `not_found_document`。

`_guard(document, needs_binding)` 是最终防线：缺少 parameter 时返回 `need_document`；无任何绑定返回 `not_bound`；document 不在绑定集合中也返回 `not_bound` 并给出本会话已绑定的候选清单，从而避免 Agent 越权修改用户的图纸。

**小节来源**  
- [mcp_tools.py:1-100](file://mcp_tools.py#L1-L100)
- [mcp_tools.py:200-450](file://mcp_tools.py#L200-L450)

### `tools.py`：`bind_zwcad_bindings_for_thread` 与 `MAX_ZWCAD_BINDINGS`

`tools.py` 中的 ZWCAD 绑定管理有两条隔离通道：

- `threading.local()` 变量 `_session_local.dir`：任务线程 / 对话线程各自一份目录。
- `contextvars.ContextVar("zwcad_bindings", default=None)` 即 `_zwcad_bindings_var`：因为 `zwcad_*` 工具作为协程会被投到 MCP 专用事件循环线程执行，此时 thread-local 会丢失，所以必须再走 contextvars。

`bind_zwcad_bindings_for_thread(bindings)` 接收前端勾选的绑定条目，经 `normalize_zwcad_bindings` 校验后再存入当前线程上下文；`normalize_zwcad_bindings` 会做三件事：

1. 把字符串形式的单个文档自动包裹成 `{"document": doc}`；
2. 对每条绑定只保留第一个出现的唯一项，比较键会把 `/` 归一化为 `\` 并转小写；
3. 对 `name` / `full_name` / `document` 三个字段做容错回填，得到统一的 `{document, name, full_name}` 结构。

**`MAX_ZWCAD_BINDINGS = 3`** 是前后端共享的上限：前端勾选、后端 API、Agent 工具三层共用同一个数字，防止同一会话绑定过多导致连接缓存膨胀与选择集混淆。

`get_zwcad_bindings()` 会从当前线程 + current context 里合并出最终清单；`get_last_saved_file()` / `reset_last_saved_file()` 则配合 `save_drawing` 返回最近保存的 DXF 路径，供 `open_document` 解析。

**小节来源**  
- [tools.py:60-160](file://tools.py#L60-L160)
- [tools.py:160-260](file://tools.py#L160-L260)

### `server.py`：暴露给浏览器的 ZWCAD REST 接口

`server.py` 在顶部通过 `try/except` 导入 `zwcad_bridge` 与 `mcp_tools`；失败时仅置 `zwcad_bridge = None`、`mcp_tools = None` 并记录 `_ZWCAD_IMPORT_ERROR`，其余业务逻辑不受影响。

```mermaid
flowchart TD
    Start(["浏览器请求"]) --> CheckAuth["校验 cookie cad_agent_access"]
    CheckAuth --> Route{"路由"}
    Route -->|zwcad_documents| GetDocs["调用 zwcad_bridge.status() 或 list_documents()"]
    Route -->|zwcad_selection| GetSel["获取当前活动文档的选择集"]
    Route -->|zwcad_bindings_get| ReadBind["读 tools.get_zwcad_bindings()"]
    Route -->|zwcad_bindings_set| SetBind["normalize_zwcad_bindings + 写线程上下文"]
    Route -->|zwcad_live| Health["返回 com_backend / uptime_sec / pids 等"]
    GetDocs --> ReturnJSON["统一以 JSONResponse 返回"]
    GetSel --> ReturnJSON
    ReadBind --> ReturnJSON
    SetBind --> ReturnJSON
    Health --> ReturnJSON
```

**图来源**  
- [server.py:20-60](file://server.py#L20-L60)
- [server.py:60-120](file://server.py#L60-L120)

| 路由 | 输入 | 输出语义 |
|---|---|---|
| `zwcad_documents` | 无 | 调用 `zwcad_bridge.discover()` / `status()`，返回文档清单或 error 字典 |
| `zwcad_selection` | 当前会话文档 | 调用 `get_selection()`，返回实体 handle 列表 |
| `zwcad_bindings_get` | 无 | 返回 `tools.get_zwcad_bindings()` 的当前值 |
| `zwcad_bindings_set` | `bindings` 数组或文档标识字符串 | 校验长度不超过 `MAX_ZWCAD_BINDINGS`、去重后写入当前线程上下文并返回 |
| `zwcad_live` | 无 | 健康检查，组合 `com_backend()`、`zwcad_uptime_sec()`、`zwcad_pids()` 及 MCP 诊断信息 |

所有这些接口最终都以 `JSONResponse` 响应，并统一遵循 `{"status":"ok"|\"error", ...}` 的约定。

**小节来源**  
- [server.py:20-90](file://server.py#L20-L90)

## 依赖关系分析

```mermaid
graph LR
    Server["server.py"] --> ToolsPy["tools.py"]
    Server --> MCP["mcp_tools.py"]
    ToolsPy --> Bridge["zwcad_bridge.py"]
    MCP --> Bridge
    MCP --> MCPServer["zwcad_mcp_server.py (stdio/远程)"]
    Bridge --> Win32["win32com / pythoncom"]
    Bridge --> Comtypes["comtypes"]
    Bridge --> Kernel32["kernel32 Toolhelp"]
```

- `server.py` 依赖 `tools`（绑定归一化、`MAX_ZWCAD_BINDINGS`）与 `mcp_tools`（MCP 诊断）；
- `mcp_tools` 依赖 `tools.get_zwcad_bindings()`、`tools.get_outputs_dir()`、`tools.get_uploads_dir()` 来做绑定白名单与路径放行；
- `zwcad_bridge` 是唯一下沉到 `win32com` / `comtypes` / `kernel32` 的模块。

潜在环风险：`mcp_tools` 与 `tools` 之间通过相对 `import` 访问对方，但只在运行时调用（`_current_bindings()` 放在函数体内延迟 import），因此不会形成模块加载期循环引用。

**小节来源**  
- [server.py:20-50](file://server.py#L20-L50)
- [mcp_tools.py:380-450](file://mcp_tools.py#L380-L450)

## 性能注意事项

1. **尽量批量操作而非逐条 `add_line`**：每次绘制都会经过 STA 队列、`Future`、COM 封送、ReGen 与视图聚焦（除非显式传 `focus=false`）。批量绘制时应构造一个 `polyline` 多段线，把多条边一次性提交，再在末尾单独调用一次 `zoom_extents` 让用户看到全貌。
2. **避免反复 `open_document`**：`_connect_state` 会在连接成功时缓存 Application 对象，但在 STA 线程回收、连接失败重试、以及 `allow_launch=False` 时会清空 `app`/`expires`。频繁 `open_document` 会导致连接缓存被不断刷新、甚至额外拉起新实例。建议先 `open_document` 一次，再用 `activate_document` 切换。
3. **利用 `CONNECT_CACHE_SEC` 与 `CONNECT_FAIL_CACHE_SEC`**：成功连接默认 3 秒内免重新探测，失败 5 秒内快速失败而不是每次都打 ROT 或枚举进程表。
4. **注意 `RECYCLE_WINDOW_SEC` 与 `MAX_RECYCLES_PER_WINDOW`**：同一窗口内超过 4 次自愈就停止换线，避免线程风暴。
5. **导出大图的耗时**：`export_document` 使用独立的 `EXPORT_COM_TIMEOUT`（来自 `ZWCAD_MCP_EXPORT_TIMEOUT`，默认 180 秒），不要在高频短查询里调用。
6. **MCP 链路的启动开销**：`_ensure_started()` 会等 `_state.ready.wait(timeout=ZWCAD_MCP_CONNECT_TIMEOUT)`，默认为 35 秒，首次请求会有明显延迟；后续请求走现成的 `mcp_tools` 表。

[本节为通用建议，不涉及具体代码行]

## 故障排查指南

| 现象 | 可能原因 | 排查动作 |
|---|---|---|
| `zwcad_bridge` 或 `mcp_tools` 整体为 `None` | `comtypes` / `pywin32` 未安装 | 在运行 Web 服务的环境执行 `pip install pywin32`；`_ZWCAD_IMPORT_ERROR` 里保留了导入时的异常信息 |
| 报错 `code="dependency"` | STA 工作线程初始化 COM 失败 | 查看 hint 是否提示安装 pywin32；若两个库都缺则只能退回到 `ZWCAD_FORCE_BRIDGE=1` 直连模式 |
| `code="com_thread"` | COM 工作线程启动超时或初始化失败 | 检查是否有安全软件拦截 COM 初始化；确认不是被杀毒软件阻止进程间通信 |
| `code="starting"` | 双击图标刚启动，COM 类工厂还没就绪 | 等待约 25 秒，待首屏出现后再刷新面板；`uptime_sec()` < `ZWCAD_STARTUP_GRACE_SEC` 会直接返回此错误 |
| `code="timeout"` | ZWCAD 卡在命令或模态对话框 | 切换到 ZWCAD 窗口关掉对话框、结束正在运行的命令；模块已自动换用新线程，直接重试即可 |
| `code="not_running"` / `attach_failed` | 未检测到 ZWCAD 进程或附着失败 | 手动打开 ZWCAD 并加载至少一张图纸；部分版本需以 `ZWCAD.exe /Automation` 启动才暴露自动化接口 |
| COM 跨线程崩溃 | 在 FastAPI 事件循环线程直接调了 COM | 不要绕过 `_com_call`；所有 COM 调用必须经 STA 线程执行 |
| 文档句柄泄漏 | 长期持有 Application 代理却换了 STA 线程 | 发生回收时 `_reset_connect_cache()` 已主动丢弃旧代理；若仍有残留，重启服务释放 COM 环境 |
| `get_selection()` 返回空 | 用户未在 ZWCAD 里框选，或 Lisp 枚举路径取不到当前选择集 | 先确认 ZWCAD 窗口处于活动状态且确实有高亮选择；可改用 `get_entity_info` 核对当前模型空间内容 |
| `open_document` 返回 `not_found_document` | `save_drawing` 只返回文件名而无法在当前 outputs / uploads 中找到唯一匹配 | 确认文件已由 save_drawing 写入；多个同名文件时会返回 None |
| `path_not_allowed` | 目标路径不在本会话产物或上传目录 | 先用 `save_drawing` 保存到会话产物目录，再打开那个文件 |
| `need_document` / `not_bound` | 写操作缺少 document 参数或不在绑定列表 | 点击侧边栏「ZWCAD 链接」勾选要联动的文档（最多 3 个）；确保 `document` 指向已绑定项 |

**小节来源**  
- [server.py:20-45](file://server.py#L20-L45)
- [zwcad_bridge.py:90-120](file://zwcad_bridge.py#L90-L120)
- [zwcad_bridge.py:240-330](file://zwcad_bridge.py#L240-L330)
- [mcp_tools.py:400-450](file://mcp_tools.py#L400-L450)

## 结论

`zwcad_bridge.py`、`mcp_tools.py`、`tools.py` 与 `server.py` 共同构成了一条分层清晰的 ZWCAD 联动链路：bridge 层只关心 COM 与 STA 线程安全；mcp 层把 bridge 函数抽象成一组具名工具，并用 `document` 绑定做二次校验；tools 层提供线程与 context 双隔离的会话级绑定管理，并以 `MAX_ZWCAD_BINDINGS = 3` 做全局上限；server 层把前述能力以简洁的 REST 接口暴露给浏览器。

这套设计的核心收益是**鲁棒性优先**：任何一层失败都退化为 `{status:"error", ...}`，保证 ezdxf 主链路、文件上传下载、任务编排等能力不受影响；同时用 STA 线程、连接缓存、ROT 扫描、Process32 枚举与 Vista 安全策略的容忍策略把外部不稳定因素限制在 bridge 层内部。