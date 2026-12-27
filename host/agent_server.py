"""独立外部 Agent 端口 ASGI：FastMCP /mcp + GET /guide + GET /hello + read/act token 鉴权。"""

from __future__ import annotations

import hmac
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response
from mcp.server.transport_security import TransportSecuritySettings

from host import config_store
from host.agent_mcp import TOOL_NAMES, build_mcp, current_scope
from host.paths import AGENT_TOKENS_FILE

__all__ = ["create_agent_app", "resolve_tokens", "AgentTokenMiddleware", "current_scope"]


def _read_tokens_file(path: Path | None = None) -> dict:
    p = Path(path) if path else AGENT_TOKENS_FILE
    try:
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {k: str(data.get(k) or "").strip() for k in ("read", "act")}
    except Exception:
        pass
    return {}


def resolve_tokens(tokens: dict | None = None, services=None,
                   tokens_file: Path | None = None) -> dict:
    """按优先级解析 token：显式参数/services.tokens > 环境变量 > agent_tokens.json > config agent_tokens。"""
    explicit = tokens
    if explicit is None and services is not None:
        explicit = getattr(services, "tokens", None)
    explicit = explicit if isinstance(explicit, dict) else {}
    file_tok = _read_tokens_file(tokens_file)
    cfg_tok = {}
    try:
        cfg = services.get_config().get("agent_tokens") if services is not None else config_store.read_section("agent_tokens")
        if isinstance(cfg, dict):
            cfg_tok = cfg
    except Exception:
        cfg_tok = {}
    env_map = {"read": os.environ.get("CAD_AGENT_READ_TOKEN", "").strip(),
               "act": os.environ.get("CAD_AGENT_ACT_TOKEN", "").strip()}
    out = {}
    for k in ("read", "act"):
        for cand in (explicit.get(k), env_map.get(k), file_tok.get(k), cfg_tok.get(k)):
            s = str(cand or "").strip()
            if s:
                out[k] = s
                break
        else:
            out[k] = ""
    return out


async def _send_json(send, status: int, payload: dict, extra_headers: list | None = None) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = [(b"content-type", b"application/json; charset=utf-8"),
               (b"content-length", str(len(body)).encode("ascii")),
               (b"cache-control", b"no-store")]
    for k, v in (extra_headers or []):
        headers.append((k.lower().encode("latin-1"), str(v).encode("latin-1")))
    await send({"type": "http.response.start", "status": int(status), "headers": headers})
    await send({"type": "http.response.body", "body": body})


class AgentTokenMiddleware:
    """纯 ASGI 鉴权中间件：拦截 /mcp，设置 ContextVar scope；lifespan 原样透传。"""

    def __init__(self, app, services=None, tokens: dict | None = None,
                 tokens_file: Path | None = None):
        self.app = app
        self.services = services
        self.static_tokens = tokens is not None or (
            services is not None and getattr(services, "tokens", None) is not None)
        self.tokens = tokens
        self.tokens_file = tokens_file

    def _tokens(self) -> dict:
        if self.static_tokens:
            return resolve_tokens(self.tokens or {}, self.services, self.tokens_file)
        return resolve_tokens(None, self.services, self.tokens_file)

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path") or "")
        if not (path == "/mcp" or path.startswith("/mcp/")):
            await self.app(scope, receive, send)
            return

        tok_cfg = self._tokens()
        if not (tok_cfg.get("read") or tok_cfg.get("act")):
            await _send_json(send, 503, {
                "ok": False,
                "error": "外部 Agent 端口未配置 token：请配置 host/agent_tokens.json 或环境变量 CAD_AGENT_READ_TOKEN / CAD_AGENT_ACT_TOKEN",
            })
            return

        authz = ""
        for k, v in (scope.get("headers") or []):
            if k.lower() == b"authorization":
                authz = v.decode("latin-1").strip()
                break
        supplied = ""
        if authz.lower().startswith("bearer "):
            supplied = authz[7:].strip()

        granted = None
        act_tok, read_tok = tok_cfg.get("act") or "", tok_cfg.get("read") or ""
        if supplied:
            if act_tok and hmac.compare_digest(supplied, act_tok):
                granted = "act"
            elif read_tok and hmac.compare_digest(supplied, read_tok):
                granted = "read"
        if granted is None:
            await _send_json(send, 401, {
                "ok": False,
                "error": "缺少或无效的 Bearer token（需要 Authorization: Bearer <read|act token>）",
            }, extra_headers=[("www-authenticate", 'Bearer realm="umi-work-agent"')])
            return

        cvar_token = current_scope.set(granted)
        try:
            await self.app(scope, receive, send)
        finally:
            current_scope.reset(cvar_token)


_GUIDE_DETAIL_ZH = {
    "get_catalog": "选任务第一步。重点看每项 `inputs`（files/patterns/description）与 `variant`；只含纯声明元数据，不会执行任何任务代码。",
    "list_sessions": "只列 task 会话（不会暴露私人 chat 会话）。可用于查找可交接的上游会话 id。",
    "get_task_status": "轮询主接口。`status=='waiting'` 时读 `checkpoint.mode`（`form`/`choice`/`text`）与 `checkpoint.cp_id` 决定如何 respond；终态为 `done/stopped/not_delivered/failed`。",
    "get_task_activity": "拉取最近短过程行（人类可读进展摘要），适合放在你自己的循环里判断卡在哪一步。",
    "list_artifacts": "任务结束后列 outputs 产物清单（filename/size_bytes/url）；url 是 GUI 端口路径，本端口不提供任意文件 HTTP 下载。",
    "read_artifact_text": "直接经 MCP 读取文本产物内容（如报告、csv、json、参数文件）；内部文件和二进制文件会被拒绝。",
    "create_task_session": "建下游/独立 task 会话并拿 `session_id`。外部 agent 创建的会话 owner 为 external_agent。",
    "upload_input_text": "上传文本参数或 AST 解析用的 `input_data.py` 等到会话 `uploads/`；绝不 exec 文件内容。",
    "handoff_from_session": "跨会话显式交接上游产物到下游 `uploads/`（先 tmp 后原子替换，记 lineage）。适合长链工程分段开发。",
    "start_task": "后台线程启动 RunHandle；立即返回，不阻塞等任务跑完。同一会话已有活任务或超出 max_suspended 会失败。",
    "respond_task": "检查点应答：form 传 `fields` 字典（或 `use_defaults=True`），choice 传选项 value/label 到 `text`，text 直接传回答。表单校验失败返回 `kept_open=true`。",
    "stop_task": "请求停止后台任务；停止旗标在检查点或步骤边界生效。",
}


def build_guide_markdown(tool_infos: list, allowed_hosts: list | None = None) -> str:
    names = [t.name for t in tool_infos]
    lines = [
        "# UMI Work 外部 Agent 使用说明书（Agent Guide）",
        "",
        "本页是专供外部 agent 阅读的动态说明书，与 MCP `list_tools` 同源生成，工具名与线上注册完全一致。",
        "",
        "## 1. 服务与端点",
        "",
        "- **MCP 端点**：本服务根地址 + `/mcp`（MCP streamable-http 协议，支持 POST 调用与 session 头；例如 `http://127.0.0.1:8322/mcp`）。",
        "- **本说明书**：`GET /guide`（免 token，`text/markdown`）。",
        "- **机读自述**：`GET /hello`（免 token，JSON，含服务名、版本、端点与 12 个工具名）。",
        "- 除 `/mcp`、`/guide`、`/hello` 外本端口不开其它 HTTP 业务接口（文件内容请用 `read_artifact_text` 工具读取）。",
        "",
        "## 2. 鉴权：read 与 act token",
        "",
        "所有 `/mcp` 请求必须带 HTTP 头：`Authorization: Bearer <TOKEN>`。",
        "",
        "- **read token（只读）**：可调用 " + "、".join(f"`{n}`" for n in TOOL_NAMES if n.startswith("get_") or n in ("list_sessions", "list_artifacts", "read_artifact_text")) + "。",
        "- **act token（可写/可执行）**：拥有 read 全部能力，并可调用 " + "、".join(f"`{n}`" for n in TOOL_NAMES if n not in ("get_catalog", "list_sessions", "get_task_status", "get_task_activity", "list_artifacts", "read_artifact_text")) + "。",
        "- 未配置任何 token 时服务拒绝裸奔，返回 **503**；没带 token 或 token 不匹配返回 **401**；read token 调写工具会收到 `ok=False` 的权限拒绝说明。",
        "",
        "## 3. Python 连接示例（streamable-http）",
        "",
        "```python",
        "import asyncio",
        "from mcp import ClientSession",
        "from mcp.client.streamable_http import streamablehttp_client",
        "",
        "MCP_URL = 'http://127.0.0.1:8322/mcp'  # 把 host:port 换成本服务根地址",
        "TOKEN = '<填入 read 或 act TOKEN>'",
        "",
        "async def main():",
        "    async with streamablehttp_client(MCP_URL, headers={'Authorization': f'Bearer {TOKEN}'}) as (read, write, _):",
        "        async with ClientSession(read, write) as session:",
        "            init = await session.initialize()",
        "            print(init.instructions[:200])  # 自带作战手册",
        "            tools = await session.list_tools()",
        "            print([t.name for t in tools.tools])",
        "            res = await session.call_tool('get_catalog', {})",
        "            print(res.content[0].text if res.content else res.structuredContent)",
        "",
        "asyncio.run(main())",
        "```",
        "",
        "## 4. 五步标准工作流与分段接续建议",
        "",
        "1. **选任务**：调 `get_catalog`，确认任务 `id` 与 `inputs` 输入契约（或变体 `id`）。",
        "2. **建会话**：用 act token 调 `create_task_session(task_id=..., title=...)` 得到 `session_id`。",
        "3. **备输入**：本地文本参数用 `upload_input_text`；若上游 task 会话已产出输入文件，用 `handoff_from_session` 显式交接（推荐超长工作流分段开发：每个任务段独立建会话、独立运行，靠 handoff 串接，绝不跨会话乱扫目录）。",
        "4. **启动**：`start_task(session_id, task_id)`，立即返回后台运行状态。",
        "5. **观察与收尾**：每 3~10 秒轮询 `get_task_status` 与 `get_task_activity`；`status=='waiting'` 时按 `checkpoint.mode` 用 `respond_task` 应答（`form` 用 `fields` 字典，校验失败 `kept_open=true` 时修正重交）；终态后用 `list_artifacts` 与 `read_artifact_text` 取产物。",
        "",
        "## 5. 工具清单（与 MCP list_tools 同源，共 " + str(len(tool_infos)) + " 个）",
        "",
    ]
    for t in tool_infos:
        scope_tag = "只读（read / act）" if t.name in _READ_SET else "写（仅 act）"
        lines += [
            f"### `{t.name}` — {scope_tag}",
            "",
            f"原始描述：{t.description or ''}",
            "",
            f"用法与约束：{_GUIDE_DETAIL_ZH.get(t.name, '详见工具 description 与参数 schema。')}",
            "",
            f"参数 schema（JSON）：`{json.dumps(t.inputSchema or {}, ensure_ascii=False)}`",
            "",
        ]
    lines += [
        "## 6. 安全与排错提醒",
        "",
        "- 所有文件名参数都必须是纯文件名，禁止 `/`、反斜杠和 `..`；不要尝试读取 `session.json`、`events.jsonl`、`.task.lock`、`manager_state.json`。",
        "- `not_delivered` 是确认节点中人决定不交付的正常收束状态（不是程序崩溃）；`failed` 才需要看错误内容排错。",
        "- 遇到 401 检查 Bearer 头拼写；遇到 503 说明管理员尚未配置 token；遇到权限拒绝检查是否拿 read token 调了写工具。",
    ]
    return "\n".join(lines) + "\n"


_READ_SET = {
    "get_catalog", "list_sessions", "get_task_status", "get_task_activity",
    "list_artifacts", "read_artifact_text",
}


def create_agent_app(services, tokens: dict | None = None,
                     allowed_hosts: list | None = None) -> FastAPI:
    """构造独立 FastAPI 实例（含 MCP lifespan 与最外层纯 ASGI token 鉴权）。"""
    mcp = build_mcp(services)
    cfg = services.get_config() if services is not None else {}
    hosts = allowed_hosts if allowed_hosts is not None else (cfg.get("agent_mcp_allowed_hosts") or [])
    hosts = [str(h) for h in hosts if str(h).strip()]
    if hosts:
        mcp.settings.transport_security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=hosts,
            allowed_origins=[f"http://{h}" for h in hosts])
    else:
        mcp.settings.transport_security = TransportSecuritySettings(
            enable_dns_rebinding_protection=False)

    mcp_http_app = mcp.streamable_http_app()  # 初始化 session_manager 与 /mcp 路由

    @asynccontextmanager
    async def lifespan(app):
        # 子 Starlette app 被 mount 时其 lifespan 不会自动跑，必须由父 app 启动/关闭
        async with mcp.session_manager.run():
            yield

    app = FastAPI(title="UMI Work Agent MCP", version="3.0", lifespan=lifespan)

    @app.get("/guide")
    async def guide():
        tools = await mcp.list_tools()
        md = build_guide_markdown(list(tools), allowed_hosts=hosts)
        return Response(content=md, media_type="text/markdown; charset=utf-8",
                        headers={"Cache-Control": "no-store"})

    @app.get("/hello")
    async def hello():
        tools = await mcp.list_tools()
        names = [t.name for t in tools]
        return {
            "name": "UMI Work Agent MCP", "version": "3.0", "ok": True,
            "mcp_path": "/mcp", "guide_path": "/guide",
            "mcp_url": "/mcp", "guide_url": "/guide",
            "auth": "Authorization: Bearer <read|act token>",
            "tools": names, "tools_count": len(names),
        }

    # 中间件注册在 mount 之前即可包住整个 app（含 mounted sub-app 与 lifespan 透传）
    app.add_middleware(AgentTokenMiddleware, services=services, tokens=tokens)
    app.mount("/", mcp_http_app)
    return app
