"""外部 Agent 专属 FastMCP 服务：12 个工具进程内直调 AppServices（绝不 HTTP 回环）。"""

from __future__ import annotations

import contextvars

from mcp.server.fastmcp import FastMCP

# 当前请求的 token 权限档：由 agent_server 外层纯 ASGI 中间件写入并 finally reset
current_scope: contextvars.ContextVar[str] = contextvars.ContextVar("umi_agent_scope", default="none")

READ_TOOLS = (
    "get_catalog", "list_sessions", "get_task_status", "get_task_activity",
    "list_artifacts", "read_artifact_text",
)
ACT_TOOLS = (
    "create_task_session", "upload_input_text", "handoff_from_session",
    "start_task", "respond_task", "stop_task",
)
TOOL_NAMES = list(READ_TOOLS + ACT_TOOLS)

INSTRUCTIONS = """# UMI Work 外部 Agent 作战手册

## 本服务是什么
本服务是 UMI Work 的**独立外部 Agent 接入端口**（MCP streamable-http，端点路径 `/mcp`）。
外部 agent 通过 MCP 工具在 UMI Work 里创建**任务（task）会话**、准备输入、启动任务、应答人在环检查点并读取产物。
本端口只暴露任务会话，不暴露用户的私人 chat 对话；连接方式也可先读 HTTP `GET /hello`（JSON 自述）与 `GET /guide`（完整 Markdown 说明书）。

## Token 与权限（read / act）
- 所有 `/mcp` 请求必须在 HTTP 头携带 `Authorization: Bearer <TOKEN>`（token 不是工具参数）。
- **read token**：只读权限，可调用 `get_catalog`、`list_sessions`、`get_task_status`、`get_task_activity`、`list_artifacts`、`read_artifact_text`；调用写工具会返回权限拒绝（`ok=False`）。
- **act token**：可操作权限，拥有全部读能力，并可调用 6 个写工具：`create_task_session`、`upload_input_text`、`handoff_from_session`、`start_task`、`respond_task`、`stop_task`。
- 若服务未配置任何 token，MCP 请求返回 503；token 错误返回 401。遇到权限拒绝不要反复重试，应换 act token 或请人类授权。

## 五步标准工作流
1. **选任务**：调用 `get_catalog()`，看每个任务的 `name`、`description`、`variant` 与 `inputs`（`inputs` 声明了分段接续所需的文件 `files` / 通配 `patterns` / 说明 `description`）。
2. **建任务会话**：用 act token 调用 `create_task_session(task_id=任务id, title="...")`，记下返回的 `session_id`（后续所有操作都用它）。
3. **准备输入（按任务 inputs 决定是否需要）**：
   - 上游任务产物接续：若已有上游 task 会话跑完并产出了所需文件，调用 `handoff_from_session(target_session_id=新会话, source_session_id=上游会话, files=None或文件名列表)`，文件会被复制进新会话的 `uploads/` 并记录血缘 lineage。
   - 本地参数/文本输入：调用 `upload_input_text(session_id, filename, content)`（纯文件名，后缀 `.py/.txt/.csv/.json/.md/.yaml`，≤5MB）。
4. **启动任务**：调用 `start_task(session_id, task_id)`。同一会话不能重复启动未结束的任务；若服务限制挂起并发上限，超限会返回错误，请等待或先停止其它任务。
5. **观察、应答检查点、取产物**：
   - 轮询 `get_task_status(session_id)` 与 `get_task_activity(session_id, limit=30)`（间隔建议 3~10 秒，不要毫秒级狂刷）。状态 `status` 为 `running/waiting/done/stopped/not_delivered/failed/created`。
   - 当 `status == "waiting"` 且返回的 `checkpoint` 非空时，任务正挂起等待人工/外部应答：
     - `checkpoint.mode == "form"`：参数表单。用 `respond_task(session_id, fields={字段key: 值}, text="...")` 提交表单字典；或 `use_defaults=True` 采用当前表单草稿值提交。若返回 `{"ok": false, "kept_open": true}` 说明表单校验未过（检查点保持打开），稍后从状态/过程流查看校验原因并修正字段后重交。
     - `checkpoint.mode == "choice"`：选择题。把选项的 `value` 或 `label` 放进 `text` 调用 `respond_task(session_id, text=选项值)`。
     - `checkpoint.mode == "text"`：文本问答。调用 `respond_task(session_id, text=你的回答)`。
     - 非 `waiting` 状态调用 `respond_task` 会返回冲突/未挂起错误——先 `get_task_status` 确认状态再操作。
   - 需要放弃时调用 `stop_task(session_id)`；终态为 `done`（完成）、`stopped`（已中止）、`not_delivered`（人决定不交付收束，非崩溃）或 `failed`（失败）。
   - 完成后调用 `list_artifacts(session_id)` 查看产物清单；文本类产物（`.txt/.csv/.json/.py/.md/.yaml/.log` 等）可用 `read_artifact_text(session_id, filename)` 直接读取内容（内部状态文件与二进制文件会被拒绝，不能越界读路径）。

## 错误与边界原则
- 工具失败一般返回 `{"ok": False, "error": "原因"}`，请阅读原因自我修正，不要盲目重试同一参数。
- 文件名参数一律是纯文件名（禁止 `/`、`\\`、`..`）。不要尝试读取 `session.json`、`events.jsonl`、`.task.lock`、`manager_state.json` 等内部文件。
- 分段超长工作流：长链工程拆成多个独立 task 会话分段运行，用 `handoff_from_session` 把上游交付物显式交接给下游会话，不要假设不同会话共享文件目录。
"""


def _deny_read() -> dict:
    return {"ok": False, "error": "当前 token 为 read 只读权限（或未识别权限），该操作需要 act 权限 token",
            "required_scope": "act", "current_scope": current_scope.get()}


def build_mcp(services, scope_var: contextvars.ContextVar | None = None) -> FastMCP:
    """创建 FastMCP 实例并注册固定 12 个工具（直接调用注入的 AppServices）。"""
    scope = scope_var or current_scope

    def _need_act() -> dict | None:
        if scope.get() != "act":
            return {"ok": False,
                    "error": f"权限不足：当前为 {scope.get() or 'none'} 权限，该操作需要 act token（read token 只读）",
                    "required_scope": "act"}
        return None

    mcp = FastMCP(
        name="UMI Work Agent MCP",
        instructions=INSTRUCTIONS,
        streamable_http_path="/mcp",
        stateless_http=True,
        log_level="WARNING",
    )

    # ---------------- 读工具（read / act 均可） ----------------
    @mcp.tool(name="get_catalog", description=(
        "【只读】获取 UMI Work 任务目录清单。返回每项 id/name/description/variant/variant_of/workdir/has_inputs/inputs。"
        "inputs 是分段接续输入声明（files/patterns/description），用于决定 start 前是否需要上传或 handoff。"
        "典型错误：无；任务包配置损坏的项会被跳过并记日志。"))
    def get_catalog() -> dict:
        try:
            items = services.catalog()
            return {"ok": True, "tasks": items, "count": len(items)}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    @mcp.tool(name="list_sessions", description=(
        "【只读】列出所有任务（task）会话摘要（只含 task，不含用户私人 chat 会话）。"
        "每项含 sid/session id、title、task_id、variant、status、task_name、created_at、updated_at。"))
    def list_sessions() -> dict:
        try:
            items = services.list_task_sessions()
            return {"ok": True, "sessions": items, "count": len(items)}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    @mcp.tool(name="get_task_status", description=(
        "【只读】查询指定任务会话的实时/恢复状态。参数 session_id：task 会话 id。"
        "返回 status（created/running/waiting/done/stopped/not_delivered/failed）、checkpoint（待答检查点含 cp_id/mode/prompt/form_schema/values）、"
        "usage、flow、context_stats、alive 等。典型错误：session_id 不存在或指向 chat 会话时返回 ok=False。"))
    def get_task_status(session_id: str) -> dict:
        try:
            st = services.get_task_state(session_id)
            return {"ok": True, **st}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    @mcp.tool(name="get_task_activity", description=(
        "【只读】获取指定任务会话最近 N 条短过程摘要行（不含超长思考正文）。"
        "参数 session_id：task 会话 id；limit：条数默认 30，范围 1~100。适合在轮询任务进展时调用。"))
    def get_task_activity(session_id: str, limit: int = 30) -> dict:
        try:
            lines = services.get_task_activity(session_id, limit=limit)
            return {"ok": True, "lines": lines, "count": len(lines)}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    @mcp.tool(name="list_artifacts", description=(
        "【只读】列出指定任务会话 outputs/ 下的用户产物文件清单（filename/size_bytes/url）。"
        "参数 session_id：task 或会话 id。内部文件与 .tmp 临时文件不会出现。"))
    def list_artifacts(session_id: str) -> dict:
        try:
            items = services.list_artifacts(session_id)
            return {"ok": True, "artifacts": items, "count": len(items)}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    @mcp.tool(name="read_artifact_text", description=(
        "【只读】读取会话 outputs/ 下某个文本产物的内容（UTF-8，超过约 200KB 截断并标 truncated=True）。"
        "参数 session_id、filename（纯文件名）。典型错误：含路径分隔符/..、内部状态文件（session.json/events.jsonl 等）"
        "或二进制扩展名（.pkl/.png/.zip 等）会被拒绝并返回 error；请改用产物清单中的下载链接。"))
    def read_artifact_text(session_id: str, filename: str) -> dict:
        try:
            return services.read_artifact_text(session_id, filename)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    # ---------------- 写工具（必须 act） ----------------
    @mcp.tool(name="create_task_session", description=(
        "【写，需 act token】新建一个任务（task）会话。参数 task_id 可选（非空时必须是 get_catalog 中存在的任务 id，"
        "留空也可稍后 start_task 指定）；title 可选会话标题。返回 session_id（后续启动/应答/查询都用它）。"
        "典型错误：task_id 不存在返回 ok=False 且不创建会话。"))
    def create_task_session(task_id: str = "", title: str = "") -> dict:
        denied = _need_act()
        if denied:
            return denied
        try:
            return services.create_task_session(task_id=task_id, title=title, owner="external_agent")
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    @mcp.tool(name="upload_input_text", description=(
        "【写，需 act token】把一段文本参数/代码写入指定 task 会话的 uploads/ 目录。"
        "参数 session_id（task 会话 id）、filename（纯文件名，后缀限 .py/.txt/.csv/.json/.md/.yaml）、content（UTF-8 文本，≤5MB）。"
        "典型错误：带路径/..、非白名单后缀、超 5MB 或会话非 task 返回 ok=False。"))
    def upload_input_text(session_id: str, filename: str, content: str) -> dict:
        denied = _need_act()
        if denied:
            return denied
        try:
            return services.upload_text_input(session_id, filename, content)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    @mcp.tool(name="handoff_from_session", description=(
        "【写，需 act token】分段接续：把上游 task 会话中符合目标 inputs 声明（或指定子集）的文件原子复制进目标会话 uploads/。"
        "参数 target_session_id（下游 task 会话）、source_session_id（上游 task 会话，不能与目标相同）、"
        "files（可选纯文件名列表；None 时按 inputs 自动匹配）。返回 copied/missing/lineage。"
        "典型错误：两端任一为 chat 会话、目标与来源相同或文件名为非法路径返回 ok=False。"))
    def handoff_from_session(target_session_id: str, source_session_id: str,
                             files: list[str] | None = None) -> dict:
        denied = _need_act()
        if denied:
            return denied
        try:
            return services.apply_handoff(target_session_id, source_session_id, files=files)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    @mcp.tool(name="start_task", description=(
        "【写，需 act token】在指定 task 会话后台启动任务。参数 session_id（必须是 task 会话）、task_id（get_catalog 中的任务 id 或变体 id）。"
        "启动前请确认 inputs 所需文件已通过 upload_input_text 或 handoff_from_session 放入 uploads/。"
        "返回 {ok, session_id, status}，随后用 get_task_status 轮询。典型错误：该会话任务已在运行、超出挂起并发上限或任务不存在返回 ok=False。"))
    def start_task(session_id: str, task_id: str) -> dict:
        denied = _need_act()
        if denied:
            return denied
        try:
            return services.start_task(session_id, task_id)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    @mcp.tool(name="respond_task", description=(
        "【写，需 act token】应答任务当前挂起的人在环检查点。前置条件：任务 status 必须为 waiting 且 checkpoint 非空（否则返回错误，请先 get_task_status 确认）。"
        "参数 session_id、text（文本回答或 choice 选项 label/value）、fields（mode=form 时提交的表单字段字典）、"
        "use_defaults（mode=form 为 True 时用当前草稿默认值提交）。"
        "注意：表单校验失败返回 {ok: false, kept_open: true}，检查点保持打开，请修正 fields 后重新提交。"))
    def respond_task(session_id: str, text: str = "", fields: dict | None = None,
                     use_defaults: bool = False) -> dict:
        denied = _need_act()
        if denied:
            return denied
        try:
            return services.respond_task(session_id, text=text, fields=fields, use_defaults=use_defaults)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    @mcp.tool(name="stop_task", description=(
        "【写，需 act token】请求中止指定会话正在运行的任务。参数 session_id。"
        "停止会在当前检查点或下一个检查点/计算边界生效，终态变为 stopped。幂等：已结束或无活运行时返回 ok=True 与当前状态。"))
    def stop_task(session_id: str) -> dict:
        denied = _need_act()
        if denied:
            return denied
        try:
            return services.stop_task(session_id)
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    # transport security 默认关闭 DNS rebinding（独立端口另有 Bearer token 中间件鉴权）；
    # agent_server 会按 allowed_hosts 配置覆写 settings.transport_security。
    from mcp.server.transport_security import TransportSecuritySettings
    mcp.settings.transport_security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    mcp._tool_names = list(TOOL_NAMES)
    return mcp
