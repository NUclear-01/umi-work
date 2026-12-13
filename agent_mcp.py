# -*- coding: utf-8 -*-
"""MCP 层：把 `/api/agent/*` 的能力面原样映射成 MCP 工具，并在服务开启时对外广播。

只翻译协议，不复制语义
----------------------
每个 MCP 工具都是 `agent_api` 那个处理函数的**直接调用**（喂一个合成的 Request，
带上调用方的 token 和回环用的 base_url）。所以 HTTP 层和 MCP 层不可能行为不一致 ——
它们就是同一段代码。这一点比省那几行重要得多：两套实现早晚漂移，
漂移的表现永远是"agent 说它做了，界面说它没做"。

工具按**能力分组**注册
----------------------
`GROUPS` 是一张"组名 → 注册函数"的表：`task` 组现在就在这里，
`chat` 组将来写在 `agent_mcp_chat.py` 里、导出一个 `register(mcp)`，
挂载时自动被发现（文件不在就跳过，不报错）。加一组**不必动这一文件的其余部分**，
也不必改鉴权：token 是在外层 ASGI 里捕获的，与组无关。
`describe()` 把"有哪些组、哪些工具"报给 `/api/agent/hello`，接入方一眼看得全。

鉴权怎么进来
------------
MCP 客户端可以带请求头（多数实现支持 `headers`），也允许 `?token=...`（给不支持
自定义头的客户端用的逃生口）。外层 ASGI 包装把 token 放进 contextvar，工具再从
那里取 —— token 从来不写进工具参数，避免被客户端记进对话历史。

工具失败一律回结构化 JSON，不抛异常：与 `mcp_tools.py` 里 ZWCAD 那套约定一致
（`{"error": ..., "detail": ...}`），让调用方能读原因而不是吃掉一个 traceback。
"""

from __future__ import annotations

import contextvars
import json
from collections import OrderedDict
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import parse_qs

_TOKEN: contextvars.ContextVar[str] = contextvars.ContextVar("mcp_agent_token", default="")
_BASE: contextvars.ContextVar[str] = contextvars.ContextVar("mcp_agent_base",
                                                            default="http://127.0.0.1:8321/")

MCP_PATH = "/mcp"


class _Req:
    """给 `agent_api` 处理函数用的最小 Request：它们只读 `headers` 与 `base_url`。"""

    def __init__(self, token: str, base_url: str):
        self.headers = {"x-agent-token": token} if token else {}
        self.base_url = base_url


def _req() -> _Req:
    return _Req(_TOKEN.get(), _BASE.get())


def _run(fn_name: str, *args, **kw: Any) -> dict:
    """调 HTTP 层的同一个处理函数，异常折成结构化错误。"""
    import agent_api as A

    fn = getattr(A, fn_name)
    try:
        return fn(*args, **kw) if (args or kw) else fn()
    except Exception as e:                                   # noqa: BLE001
        # FastAPI 的 HTTPException 有 status/detail；原样带给调用方才有救
        status = getattr(e, "status_code", None)
        detail = getattr(e, "detail", None)
        if detail is not None:
            return {"error": f"http_{status}", "detail": str(detail)}
        return {"error": type(e).__name__, "detail": str(e)[:300]}


SERVER_NAME = "umi-work"

_INSTRUCTIONS = (
    "驱动 UMI Work 的任务服务（当前能力组：task）。"
    "固定顺序：list_catalog 看有什么可跑 → create_session → （要输入就 upload_file）→ "
    "start_task → 轮询 task_events → 有待答闸门就 task_gate + answer_gate → "
    "跑完 list_artifacts + fetch_artifact 取产物。"
    "token 走请求头（X-Agent-Token 或 Authorization: Bearer），不是工具参数；"
    "list_capabilities 不需要 token，先读它。")

# 组名 → 注册函数。顺序即注册顺序（hello 里也按这个顺序报）。
GROUPS: "OrderedDict[str, Any]" = OrderedDict()


def tool_group(name: str):
    def deco(fn):
        GROUPS[name] = fn
        return fn
    return deco


# ============================================================ task 能力组

@tool_group("task")
def register_task_tools(mcp) -> int:
    """把任务模块的能力注册成一个 MCP 工具组。返回注册了几个工具。"""
    before = len(_tool_names(mcp))

    @mcp.tool()
    def list_capabilities() -> dict:
        """能力自述：HTTP 端点清单 + MCP 挂载情况（哪些组、哪些工具）。第一步读它，不需要 token。"""
        return _run("hello")

    @mcp.tool()
    def list_catalog() -> dict:
        """可跑的任务清单（task_id 只能从这里取）+ 步数 + 跑完会交付哪些文件 + 占用额度。
        需要 read token。挑中一条再用 task_manifest 看它吃什么、哪步问人。"""
        return _run("catalog", request=_req())

    @mcp.tool()
    def task_manifest(task_id: str) -> dict:
        """单条任务的说明书（**不启动就能读**）：步骤构成、哪步是人在环、哪步开命令行、
        交付物名单与可选性、输入该怎么给。需要 read token。"""
        return _run("catalog_one", task_id=task_id, request=_req())

    @mcp.tool()
    def list_sessions(limit: int = 50, task: str = "") -> dict:
        """会话列表（可按 task_id 过滤）：跨会话取产物、复用上一次的输入都从这儿起步。"""
        return _run("sessions", request=_req(), limit=limit, task=task)

    @mcp.tool()
    def list_tasks() -> dict:
        """所有在跑/挂起的任务：状态、待答闸门、token 用量。需要 read token。"""
        return _run("tasks", request=_req())

    @mcp.tool()
    def task_state(sid: str) -> dict:
        """一次跑完的结构化状态：步骤、判据摘要、交付物、试算统计。需要 read token。"""
        return _run("state", sid=sid, request=_req())

    @mcp.tool()
    def task_events(sid: str, since: int = 0, wait: float = 0.0, limit: int = 400) -> dict:
        """增量拉事件（心跳、每轮小结、影响区域、代答留痕都在这里）。自己存 `next` 当下次游标。"""
        return _run("events", sid=sid, request=_req(), since=since, wait=wait, limit=limit)

    @mcp.tool()
    def task_console(sid: str, since: int = -1, tail: int = 200) -> dict:
        """命令行面板原文（生成链与 `[batch] 收到 N 个候选` 这类工具链 stdout）。"""
        return _run("console", sid=sid, request=_req(), since=since, tail=tail)

    @mcp.tool()
    def task_gate(sid: str) -> dict:
        """当前待答闸门：问题、形态、`options[{value,label}]`、表单字段键。回什么照它。"""
        return _run("gate", sid=sid, request=_req())

    @mcp.tool()
    def list_artifacts(sid: str) -> dict:
        """本会话可取走的产物清单：`path` 相对会话目录，直接回传给 fetch_artifact。"""
        return _run("artifacts", sid=sid, request=_req())

    @mcp.tool()
    def fetch_artifact(sid: str, path: str, as_text: int = 0, max_mb: float = 0) -> dict:
        """取一个产物。默认回 base64（`b64`）；`as_text=1` 回 `content` 文本。

        `path` 必须是 list_artifacts 给过的相对路径（越界 403）；默认上限 20MB——
        大图先看清 bytes 再取，别把几十 MB 的 base64 灌进自己的上下文。"""
        return _run("artifact", sid=sid, request=_req(), path=path,
                    text=int(as_text or 0), max_mb=float(max_mb or 0))

    @mcp.tool()
    def create_session() -> dict:
        """新建一条会话，返回 `session_id`。需要可操作 token。"""
        return _run("new_session", request=_req())

    @mcp.tool()
    def start_task(sid: str, task_id: str) -> dict:
        """在该会话启动任务。**task_id 必填**（先 list_catalog 取，没有默认任务：
        默认值会把某个具体任务的名字变成服务协议的一部分）。
        同时只允许有限个挂起任务，被占会被 409 挡回并说明谁占着。"""
        import agent_api as A

        return _run("start", sid=sid, body=A.StartBody(task_id=task_id), request=_req())

    @mcp.tool()
    def answer_gate(sid: str, text: str = "", fields: dict | None = None) -> dict:
        """回答人在环闸门：choice/text 传 `text`，表单传 `fields`。
        会在界面上标成「🤖 外部 agent 代答」——不假装是操作者本人。"""
        import agent_api as A

        return _run("answer", sid=sid, body=A.AnswerBody(text=text, fields=fields),
                    request=_req())

    @mcp.tool()
    def upload_file(sid: str, path: str = "", name: str = "", b64: str = "") -> dict:
        """往本会话 uploads/ 放文件。远程客户端给 `name` + `b64`（永远可用）；
        本机 agent 可给 `path`（服务端上的绝对路径），但那条路**默认关闭** ——
        服务端配了 `agent_upload_roots` 且路径在白名单内才放行，否则 403。
        先读 `list_capabilities` 的 `upload_by_path` 判断走哪条。
        表单的 file 字段与"导入参数文件"都要先过这一步。"""
        import agent_api as A

        return _run("upload", sid=sid, body=A.UploadBody(name=name, path=path, b64=b64),
                    request=_req())

    @mcp.tool()
    def import_input_data(sid: str, filename: str) -> dict:
        """把 uploads/ 里那份参数文件解析成本轮输入基底（先 `upload_file`）。
        解析由任务自己的 form_module 做，表单上没有的键也留得住。"""
        import agent_api as A

        return _run("input_data", sid=sid, body=A.InputDataBody(filename=filename),
                    request=_req())

    @mcp.tool()
    def stop_task(sid: str) -> dict:
        """请求中止该会话正在跑的任务。需要可操作 token。"""
        return _run("stop", sid=sid, request=_req())

    return len(_tool_names(mcp)) - before


def _tool_names(mcp) -> list:
    """问出这个 MCP 实例上已注册的工具名（不同版本 FastMCP 的取法不一样，逐个试）。"""
    for attr in ("list_tools", "_tool_manager"):
        try:
            if attr == "list_tools" and callable(getattr(mcp, "list_tools", None)):
                import asyncio

                async def _collect():
                    return [t.name for t in (await mcp.list_tools())]
                try:
                    return list(asyncio.run(_collect()))
                except RuntimeError:        # 已在事件循环里（挂载后调用）：退回同步途径
                    continue
            mgr = getattr(mcp, "_tool_manager", None)
            if mgr is not None:
                tools = getattr(mgr, "_tools", None) or {}
                return list(tools.keys())
        except Exception:                   # noqa: BLE001 版本差异：拿不到名字不算错
            continue
    return []


# ============================================================ 装配

def _transport_security():
    """DNS-rebinding 保护的白名单。**不配就是局域网部署的隐形墙**。

    FastMCP 的 streamable-http 默认校验请求的 `Host` 头，只放过 localhost/127.0.0.1。
    于是同事从另一台机器连 `http://10.x.x.x:8321/mcp` 会被回
    **421 Misdirected Request / "Invalid Host header"** —— 服务明明是活的、token 也带对了，
    症状却像"没挂 MCP"。（本机 TestClient 用 `Host: testserver` 也会撞上同一道墙，
    这条是探连接时真撞出来的。）

    默认放行：localhost / 127.0.0.1 / [::1] 的任意端口。
    跨机部署就在 `settings.json` 里加：

    ```json
    { "agent_mcp_allowed_hosts": ["192.168.x.*:8321", "<your-host>:8321"] }
    ```

    支持 `*` 通配（前缀或后缀）。**不要把服务直挂公网然后写 `*`** —— 这道校验存在的
    就是"别让浏览器里某个网页驱动你本机的 agent"，真要公网就加反代、TLS、限流。
    """
    try:
        from mcp.server.transport_security import TransportSecuritySettings
    except Exception:                               # noqa: BLE001 老版本没这个类：跳过设置
        return None
    hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*", "[0:0:0:0:0:0:0:1]:*"]
    origins = []
    try:
        from framework import config              # 延迟导入：挂载时才读配置
        data = config.merged()                    # 模板 ⊕ 本机覆盖
        extra = [str(x).strip() for x in (data.get("agent_mcp_allowed_hosts") or []) if str(x).strip()]
        hosts += extra
        origins = [str(x).strip() for x in (data.get("agent_mcp_allowed_origins") or []) if str(x).strip()]
    except Exception:                               # noqa: BLE001 配置坏了不挡挂载（用默认）
        pass
    try:
        return TransportSecuritySettings(enable_dns_rebinding_protection=True,
                                         allowed_hosts=hosts, allowed_origins=origins)
    except TypeError:                               # noqa: BLE001 字段名不同的版本
        try:
            return TransportSecuritySettings(allowed_hosts=hosts, allowed_origins=origins)
        except Exception:                           # noqa: BLE001
            return None
    except Exception:                               # noqa: BLE001
        return None


def build_mcp():
    """建 MCP 实例并注册所有能力组。没装 mcp 包就返回 None（HTTP 层照常可用）。"""
    try:                                        # FastMCP 的不同版本可能没有这些设置，逐个降级试
        from mcp.server.fastmcp import FastMCP as _FastMCP
    except Exception:                           # noqa: BLE001
        return None
    sec = _transport_security()
    mcp = None
    # `streamable_http_path="/"` 是必须的：子应用自己默认挂在 /mcp，
    # 被我 mount 到 /mcp 就变成 /mcp/mcp —— 症状是 /mcp 返回 307、/mcp/ 返回 404，
    # 客户端只报一个包成一坨的 exception group，看不出是路径错了。
    tries = [{"stateless_http": True, "streamable_http_path": "/"},
             {"streamable_http_path": "/"}, {}]
    if sec is not None:
        tries = [{**t, "transport_security": sec} for t in tries] + tries
    for _kw in tries:
        try:
            mcp = _FastMCP(SERVER_NAME, instructions=_INSTRUCTIONS, **_kw)
            break
        except TypeError:
            continue
    if mcp is None:
        return None
    for group, register in GROUPS.items():
        try:
            register(mcp)
        except Exception as e:                  # noqa: BLE001 一组坏了不许带走整层
            print(f"[agent_mcp] 能力组 {group} 注册失败（其余照常）：{type(e).__name__}: {e}")
    _try_register_optional_groups(mcp)
    return mcp


def _try_register_optional_groups(mcp) -> None:
    """可选能力组（chat 走这条路）：文件在就注册，不在就跳过。

    约定：`agent_mcp_chat.py` 导出 `register(mcp) -> int`。它**不许**改这一文件的
    任何东西；鉴权仍走外层 token，只是在 `agent_api` 那侧按 read/act 分级。
    """
    try:
        import importlib

        mod = importlib.import_module("agent_mcp_chat")
    except ImportError:
        return                                  # 还没做，正常
    except Exception as e:                      # noqa: BLE001 做了但坏了：响一声
        print(f"[agent_mcp] chat 组加载失败（task 组照常）：{type(e).__name__}: {e}")
        return
    fn = getattr(mod, "register", None)
    if not callable(fn):
        print("[agent_mcp] agent_mcp_chat 没有 register(mcp)，跳过")
        return
    try:
        fn(mcp)
        GROUPS.setdefault("chat", fn)
    except Exception as e:                      # noqa: BLE001
        print(f"[agent_mcp] chat 组注册失败（task 组照常）：{type(e).__name__}: {e}")


MCP = build_mcp()


def describe() -> dict:
    """给 `/api/agent/hello` 与启动横幅用：这层挂在哪、有哪些组与工具。"""
    if MCP is None:
        return {"mounted": False, "path": MCP_PATH, "transport": "streamable-http",
                "server_name": SERVER_NAME, "groups": list(GROUPS), "tools": [],
                "why_not": "没装 mcp 包（pip install mcp）；HTTP 接入层不受影响"}
    return {"mounted": True, "path": MCP_PATH, "transport": "streamable-http",
            "server_name": SERVER_NAME, "groups": list(GROUPS),
            "tools": _tool_names(MCP), "instructions": _INSTRUCTIONS}


# ============================================================ 挂进宿主 FastAPI

def _token_capture(asgi):
    """从请求头/查询串里取 token，放进 contextvar 供工具使用。"""
    async def wrapped(scope, receive, send):
        if scope.get("type") != "http":
            return await asgi(scope, receive, send)
        headers = {}
        for k, v in scope.get("headers") or []:
            try:
                headers[bytes(k).decode("latin-1").lower()] = bytes(v).decode("latin-1")
            except Exception:                              # noqa: BLE001
                continue
        tok = headers.get("x-agent-token", "")
        if not tok:
            auth = headers.get("authorization", "")
            if auth.lower().startswith("bearer "):
                tok = auth[7:].strip()
        if not tok:
            qs = parse_qs(bytes(scope.get("query_string") or b"").decode("latin-1"))
            tok = (qs.get("token") or [""])[0]
        host = headers.get("host") or "127.0.0.1:8321"
        t_tok = _TOKEN.set(tok)
        t_base = _BASE.set(f"http://{host}/")
        try:
            return await asgi(scope, receive, send)
        finally:
            _TOKEN.reset(t_tok)
            _BASE.reset(t_base)
    return wrapped


def mount_mcp_into(app) -> bool:
    """把 MCP（streamable-http）挂在 `/mcp`。

    Starlette 不会把 lifespan 传给被 mount 的子应用，而 MCP 的会话管理器**必须**
    在 lifespan 里起任务组 —— 所以这里显式把子应用的 lifespan 串进父应用。
    忘了这一步的症状是：连接建立后所有请求永远挂着，看着像服务卡死。
    """
    if MCP is None:
        return False
    sub = MCP.streamable_http_app()
    original = app.router.lifespan_context

    @asynccontextmanager
    async def combined(a):
        async with original(a):
            async with sub.router.lifespan_context(sub):
                yield

    app.router.lifespan_context = combined
    app.mount(MCP_PATH, _token_capture(sub))
    return True
