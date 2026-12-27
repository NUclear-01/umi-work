# mcp_tools.py
"""把 ZWCAD MCP Server 的工具加载成 LangChain 工具（Agent 侧唯一入口）。

两级链路（都对外暴露同一批 `zwcad_*` 工具，Agent 无感）
----------------------------------------------------
1. 首选 **MCP**：通过 langchain-mcp-adapters 连 `zwcad_mcp_server.py`（stdio 子进程）。
   MCP 客户端会话常驻在一条专用事件循环线程上，服务端子进程只起一次。
2. 降级 **bridge 直通**：`mcp` / `langchain_mcp-adapters` 没装、或子进程起不来时，
   直接在本进程里调 `zwcad_bridge`（COM 仍然跑在 bridge 自己的 STA 线程上）。

无论走哪级，工具都遵守同一套约束：
* 每个写操作都必须显式带 `document`；
* `document` 必须是**本次会话已绑定**的文档（后端二次校验，防越权改用户的图）；
* 失败一律返回 JSON 文本，不抛异常 —— ZWCAD 没开时 ezdxf 链路照常工作。
"""
import asyncio
import json
import os
import threading
import time
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

from chat import zwcad_bridge as bridge

BASE_DIR = Path(__file__).resolve().parent
_APP_ROOT = BASE_DIR.parent
_DEFAULT_OUTPUTS_DIR = _APP_ROOT / "data" / "outputs"
_DEFAULT_UPLOADS_DIR = _APP_ROOT / "data" / "uploads"
SERVER_FILE = BASE_DIR / "zwcad_mcp_server.py"
SERVER_NAME = "zwcad"

DEFAULT_TIMEOUT = float(os.environ.get("ZWCAD_MCP_TIMEOUT", "90"))
EXPORT_TIMEOUT = float(os.environ.get("ZWCAD_MCP_EXPORT_TIMEOUT", "180"))

# 是否跳过 MCP、强制走进程内 bridge。默认 False（启用 MCP）；
# 设 ZWCAD_FORCE_BRIDGE=1 才强制 bridge。之前被写死成 True，导致 MCP 永远被跳过。
FORCE_BRIDGE = os.environ.get("ZWCAD_FORCE_BRIDGE", "").strip().lower() in ("1", "true", "yes", "on")


# ============================================================ 工具清单
class DocArg(BaseModel):
    document: str = Field(..., description="目标 ZWCAD 文档标识（必须是本会话已绑定的文档）")


class LineArgs(DocArg):
    start_x: float = Field(..., description="起点 X 坐标")
    start_y: float = Field(..., description="起点 Y 坐标")
    end_x: float = Field(..., description="终点 X 坐标")
    end_y: float = Field(..., description="终点 Y 坐标")
    layer: str = Field("0", description="图层名，不存在会自动创建")
    focus: bool = Field(True, description="是否自动把视口聚焦到新画出的图元；批量绘制时传 False")


class PolylineArgs(DocArg):
    # 声明成 str 而不是 Any：Any 生成的 schema 没有任何类型约束，模型只能靠读描述猜，
    # 语法约束解码也无从下手。bridge 的 normalize_points 本来就收数组/字典/JSON 串，
    # 这里把非字符串统一序列化成 JSON 串，既保住全部既有入参形态，又让 schema 有真类型。
    points: str = Field(..., description='顶点 JSON 数组字符串，如 "[[0,0],[80,0],[80,50]]"')
    closed: bool = Field(False, description="是否首尾闭合（画多边形/星形时置 true）")
    layer: str = Field("0", description="图层名")
    focus: bool = Field(True, description="是否自动把视口聚焦到新画出的图元；批量绘制时传 False")

    @field_validator("points", mode="before")
    @classmethod
    def _points_as_json(cls, v):
        if isinstance(v, str):
            return v
        if isinstance(v, (list, tuple, dict)):
            return json.dumps(v, ensure_ascii=False)
        raise ValueError("points 要顶点数组（[[x,y],…] / [{x,y},…] / 扁平 [x0,y0,…]）"
                         "或它的 JSON 字符串")


class HandleArgs(DocArg):
    handle: str = Field(..., description="图元 handle（新增工具返回值或 get_entity_info 里的 handle）")


class ZoomEntityArgs(HandleArgs):
    margin: float = Field(0.15, description="包围盒四周留白比例")


class EntityInfoArgs(DocArg):
    handle: str = Field("", description="留空=列出模型空间；填 handle=只看这一个图元")
    limit: int = Field(60, description="最多返回多少个图元")


class ExportArgs(DocArg):
    filename: str = Field("", description="导出的 DXF 文件名，留空则用文档名")
    dxf_version: str = Field("R2010", description="DXF 版本：R12/R2000/R2004/R2007/R2010/R2013/R2018")
    mode: str = Field("snapshot", description="snapshot=无副作用快照；native=用 ZWCAD SaveAs（会改文档保存路径）")


class CircleArgs(DocArg):
    center_x: float = Field(..., description="圆心 X 坐标")
    center_y: float = Field(..., description="圆心 Y 坐标")
    radius: float = Field(..., description="半径（必须为正数）")
    layer: str = Field("0", description="图层名，不存在会自动创建")
    focus: bool = Field(True, description="是否自动把视口聚焦到新画出的图元；批量绘制时传 False")


class ArcArgs(DocArg):
    center_x: float = Field(..., description="圆心 X 坐标")
    center_y: float = Field(..., description="圆心 Y 坐标")
    radius: float = Field(..., description="半径（必须为正数）")
    start_angle: float = Field(..., description="起始角（度，0=东向，逆时针为正）")
    end_angle: float = Field(..., description="终止角（度，从起始角逆时针扫到此处）")
    layer: str = Field("0", description="图层名")
    focus: bool = Field(True, description="是否自动把视口聚焦到新画出的图元；批量绘制时传 False")


class LinearDimArgs(DocArg):
    start_x: float = Field(..., description="被测线段起点 X")
    start_y: float = Field(..., description="被测线段起点 Y")
    end_x: float = Field(..., description="被测线段终点 X")
    end_y: float = Field(..., description="被测线段终点 Y")
    dim_offset: float = Field(..., description="标注线到被测对象的距离（正数）")
    mode: str = Field("aligned", description="aligned=对齐尺寸（平行被测线段）/ horizontal=水平 / vertical=垂直")
    layer: str = Field("0", description="图层名")
    focus: bool = Field(True, description="是否自动把视口聚焦到新画出的标注；批量绘制时传 False")


class ColorArgs(HandleArgs):
    color: str = Field(..., description="ACI 色号（1-255，如 1=红/3=绿/5=蓝/7=白黑）或 6 位十六进制 TrueColor（如 FF0000）")


class LineWeightArgs(HandleArgs):
    weight: int = Field(..., description="线宽，单位 1/100 毫米：-1=ByLayer、13=0.13mm、25=0.25mm、35=0.35mm、50=0.5mm、70=0.7mm、90=0.9mm")


class OpenArgs(BaseModel):
    path: str = Field("", description="要打开的图纸绝对路径（服务器本机）；新建空文档时留空")
    activate: bool = Field(True, description="打开后是否切为活动文档")
    new_document: bool = Field(False, description="path 留空时是否新建空白文档")


class PlainDocArgs(DocArg):
    pass


# name -> (bridge 函数名, args_schema, 描述, 是否需要 document 绑定校验, 超时)
TOOL_SPECS = [
    ("zwcad_status", "status", None,
     "查看 ZWCAD 联动链路整体状态（是否运行、版本、COM 后端、dxf_versions）。"
     "ZWCAD 操作失败时先用它判断到底是没开还是别的原因。", False, DEFAULT_TIMEOUT),
    ("zwcad_list_documents", "discover", None,
     "列出用户当前在 ZWCAD 里打开的所有文档（含 document 标识、是否活动、图元数量）。"
     "ZWCAD 没运行时返回 status=error，请如实告诉用户先去打开 ZWCAD，不要反复重试。", False, DEFAULT_TIMEOUT),
    ("zwcad_open_document", "open_document", OpenArgs,
     "在 ZWCAD 里打开一个已存在的图纸（通常是 ezdxf 工具刚 save_drawing 出来的 DXF），"
     "或新建空白文档。这样用户就能在 ZWCAD 里实时看到生成的图形。", False, DEFAULT_TIMEOUT),
    ("zwcad_activate_document", "activate_document", PlainDocArgs,
     "把某个已绑定的 ZWCAD 文档切换成活动文档（多文档联动时先切目标再动手）。", True, DEFAULT_TIMEOUT),
    ("zwcad_add_line", "add_line", LineArgs,
     "在绑定的 ZWCAD 文档里实时画一条直线，返回新图元的 handle（后续可聚焦/删除）。"
     "画完自动重生成显示并把视口聚焦到新直线，不需要再单独调 zwcad_regen / zwcad_zoom_*；"
     "批量绘制时传 focus=false。", True, DEFAULT_TIMEOUT),
    ("zwcad_add_lwpolyline", "add_lwpolyline", PolylineArgs,
     "在绑定的 ZWCAD 文档里实时画一条多段线（可闭合），适合把已经算好的顶点序列一次性画出来。"
     "画完自动重生成显示并把视口聚焦到新多段线；批量绘制时传 focus=false。", True, DEFAULT_TIMEOUT),
    ("zwcad_add_circle", "add_circle", CircleArgs,
     "在绑定的 ZWCAD 文档里实时画一个圆，返回新图元的 handle（后续可聚焦/删除/改色/改线宽）。"
     "画完自动重生成显示并把视口聚焦到新圆；批量绘制时传 focus=false。", True, DEFAULT_TIMEOUT),
    ("zwcad_add_arc", "add_arc", ArcArgs,
     "在绑定的 ZWCAD 文档里实时画一段圆弧（角度单位：度），返回 handle。"
     "画完自动重生成显示并把视口聚焦到新圆弧；批量绘制时传 focus=false。", True, DEFAULT_TIMEOUT),
    ("zwcad_add_linear_dimension", "add_linear_dimension", LinearDimArgs,
     "在绑定的 ZWCAD 文档里实时画一个线性/对齐尺寸标注，返回 handle。"
     "start/end 是被测线段两端点，dim_offset 是标注线偏移距离，mode=aligned 画对齐尺寸（平行被测线段）。"
     "画完自动重生成显示并把视口聚焦到标注；批量绘制时传 focus=false。", True, DEFAULT_TIMEOUT),
    ("zwcad_set_entity_color", "set_entity_color", ColorArgs,
     "把绑定文档里某个图元的颜色改掉（ACI 色号 1-255 或 6 位十六进制 TrueColor）。"
     "handle 来自新增工具的返回值或 zwcad_get_entity_info。改完自动重生成显示。", True, DEFAULT_TIMEOUT),
    ("zwcad_set_entity_line_weight", "set_entity_line_weight", LineWeightArgs,
     "把绑定文档里某个图元的线条厚度（线宽）改掉，单位 1/100 毫米（50=0.5mm、90=0.9mm）。"
     "handle 来自新增工具的返回值或 zwcad_get_entity_info。改完自动重生成显示。", True, DEFAULT_TIMEOUT),
    ("zwcad_delete_entity", "delete_entity", HandleArgs,
     "按 handle 删除绑定文档里的一个图元（删完自动刷新显示，不聚焦）。", True, DEFAULT_TIMEOUT),
    ("zwcad_zoom_extents", "zoom_extents", PlainDocArgs,
     "把绑定文档的视图缩放到显示全部图元。一组图画完后调用一次，用户就能看全。", True, DEFAULT_TIMEOUT),
    ("zwcad_zoom_to_entity", "zoom_to_entity", ZoomEntityArgs,
     "聚焦视图到某个图元（按包围盒留白缩放）。", True, DEFAULT_TIMEOUT),
    ("zwcad_regen", "regen", PlainDocArgs,
     "重生成绑定文档，让刚增删的图元立刻刷新显示。增删工具已经自动重生成，"
     "通常不需要单独调它。", True, DEFAULT_TIMEOUT),
    ("zwcad_get_entity_info", "get_entity_info", EntityInfoArgs,
     "读取 ZWCAD 文档现状：图元清单（handle/type/layer/几何）。删除或核对图形之前先调它。", True, DEFAULT_TIMEOUT),
    ("zwcad_export_document", "export_document", ExportArgs,
     "把 ZWCAD 文档的现状导出成 DXF（默认快照模式，无副作用），随后可用 analyze_drawing 分析。", True, EXPORT_TIMEOUT),
]

_EMPTY_SCHEMA = type("EmptyArgs", (BaseModel,), {"__doc__": "无参数"})


# ============================================================ 专用事件循环
class _State:
    def __init__(self):
        self.lock = threading.Lock()
        self.started = False
        self.ready = threading.Event()
        self.loop = None
        self.thread = None
        self.mode = "pending"          # pending -> mcp | bridge
        self.error = ""
        self.mcp_tools = {}
        self.stop_event = None
        self.spawned_at = 0.0


_state = _State()


def _connections():
    """MCP 连接参数，两种模式：

    1. 远程（设了 ZWCAD_MCP_URL）：连到跑在用户电脑上的 ZWCAD MCP server
       （走 SSE/HTTP）。COM 操作用户电脑本机发生——适用于"后端在服务器、
       ZWCAD 在用户电脑"的部署。ZWCAD_MCP_TRANSPORT 选 sse(默认) 或
       streamable-http。
    2. 本地（默认）：用当前解释器拉起 zwcad_mcp_server.py 子进程（stdio）。
       COM 在后端本机发生——只适用于 ZWCAD 和后端同一台机器。
       可用 ZWCAD_MCP_PYTHON 指定另一个装了 pywin32 的解释器。
    """
    remote_url = os.environ.get("ZWCAD_MCP_URL", "").strip()
    if remote_url:
        transport = os.environ.get("ZWCAD_MCP_TRANSPORT", "sse").strip().lower()
        return {
            SERVER_NAME: {
                "transport": transport,
                "url": remote_url,
            }
        }
    exe = os.environ.get("ZWCAD_MCP_PYTHON", "").strip() or __import__("sys").executable
    return {
        SERVER_NAME: {
            "transport": "stdio",
            "command": exe,
            "args": [str(SERVER_FILE)],
            "cwd": str(BASE_DIR),
        }
    }


async def _owner():
    """常驻任务：建立 MCP 会话 -> 取工具 -> 一直挂到进程退出。

    进入/退出 anyio 的 cancel scope 必须发生在同一个 Task 里，所以整个会话生命周期
    都写在这一个协程内，外部只通过 _state 读结果。
    """
    try:
        if FORCE_BRIDGE:
            _state.mode = "bridge"
            _state.error = "已按环境变量 ZWCAD_FORCE_BRIDGE=1 跳过 MCP，直接使用进程内 bridge。"
            return
        from langchain_mcp_adapters.client import MultiServerMCPClient
        from langchain_mcp_adapters.tools import load_mcp_tools
    except Exception as e:
        _state.mode = "bridge"
        _state.error = f"未安装 langchain-mcp-adapters，降级为进程内 bridge（{type(e).__name__}）。"
        return

    try:
        client = MultiServerMCPClient(_connections())
        async with client.session(SERVER_NAME) as session:
            tools = await load_mcp_tools(session)
            _state.mcp_tools = {getattr(t, "name", ""): t for t in tools}
            _state.mode = "mcp"
            _state.error = ""
            if _state.stop_event is None:
                _state.stop_event = asyncio.Event()
            _state.ready.set()
            await _state.stop_event.wait()
    except Exception as e:
        _state.mode = "bridge"
        _state.error = f"MCP Server 启动失败，降级为进程内 bridge：{type(e).__name__}: {e}"
    finally:
        _state.ready.set()


def _ensure_started():
    with _state.lock:
        if _state.started:
            return
        _state.started = True
        _state.spawned_at = time.time()
        loop = asyncio.new_event_loop()
        _state.loop = loop

        def _runner():
            asyncio.set_event_loop(loop)
            loop.run_forever()

        thread = threading.Thread(target=_runner, name="zwcad-mcp-loop", daemon=True)
        _state.thread = thread
        thread.start()
        asyncio.run_coroutine_threadsafe(_owner(), loop)
    # 等会话建好（bridge 降级路径会立刻置 ready）
    _state.ready.wait(timeout=float(os.environ.get("ZWCAD_MCP_CONNECT_TIMEOUT", "35")))


def zwcad_mode() -> str:
    """当前实际生效的链路：mcp / bridge / pending。"""
    _ensure_started()
    return _state.mode


def zwcad_diagnostic() -> dict:
    """给前端/日志看的链路诊断。"""
    _ensure_started()
    return {
        "mode": _state.mode,
        "note": _state.error,
        "server_file": str(SERVER_FILE),
        "mcp_tool_count": len(_state.mcp_tools),
        "com_backend": bridge.com_backend(),
        "python": __import__("sys").executable,
        "mcp_python": os.environ.get("ZWCAD_MCP_PYTHON", "").strip() or __import__("sys").executable,
    }


# ============================================================ 绑定校验（后端二次保险）
def _current_bindings() -> list:
    try:
        from chat import tools as cad_tools
        return cad_tools.get_zwcad_bindings() or []
    except Exception:
        return []


def _norm(value) -> str:
    return str(value or "").replace("/", "\\").strip().lower()


def _binding_values(binding) -> list:
    if isinstance(binding, str):
        return [binding]
    if isinstance(binding, dict):
        return [binding.get(k) for k in ("document", "full_name", "name") if binding.get(k)]
    return []


def _match_binding(document: str, bindings: list):
    """全名相等或文件名相等才算命中。

    原来是子串互含（`key in value or value in key`），"支架.dwg" 会命中
    "支架-加强版.dwg"，模型据此改错文档。简名绑定仍然可用，靠 basename 相等。
    """
    key = _norm(document)
    if not key:
        return None
    key_base = key.rsplit("\\", 1)[-1]
    for binding in bindings:
        for raw in _binding_values(binding):
            value = _norm(raw)
            if not value:
                continue
            if value == key or value.rsplit("\\", 1)[-1] == key_base:
                return binding
    return None


def _allowed_open_dirs() -> list:
    """只允许把"本会话产物/上传目录"里的图纸推进 ZWCAD，避免模型翻用户硬盘。"""
    dirs = []
    try:
        from chat import tools as cad_tools
        dirs += [Path(cad_tools.get_outputs_dir()), Path(cad_tools.get_uploads_dir())]
    except Exception:
        pass
    dirs += [_DEFAULT_OUTPUTS_DIR, _DEFAULT_UPLOADS_DIR]
    out = []
    for d in dirs:
        try:
            out.append(str(Path(d).resolve()).lower())
        except Exception:
            continue
    return out


def _guard_open_path(path: str):
    raw = str(path or "").strip()
    if not raw:
        return None  # 新建空白文档
    try:
        target = str(Path(raw).resolve()).lower()
    except Exception:
        return _error(f"path 无法解析：{path!r}", "bad_arg")
    roots = _allowed_open_dirs()
    if not any(target == r or target.startswith(r + os.sep) or target.startswith(r + "/")
               for r in roots):
        return _error(
            f"只允许打开本次对话产物目录/上传目录里的文件，拒绝打开 {Path(raw).name}。",
            "path_not_allowed",
            hint="先用 save_drawing 把图保存到会话产物目录，再打开那个文件。")
    return None


def _resolve_open_document(path: str):
    """把 open_document 收到的文件名解析成唯一匹配的绝对路径。

    save_drawing 只返回文件名（如 "star.dxf"），而 open_document 要求绝对路径。
    这里在会话产物目录 / 上传目录里依次查找同名文件：
    - 恰好一个匹配 -> 返回它的绝对路径；
    - 没有匹配或多个匹配 -> 返回 None（调用方回 "not_found_document"）。
    """
    raw = str(path or "").strip()
    name = Path(raw).name
    if not name:
        return None
    dirs = []
    try:
        from chat import tools as cad_tools
        dirs += [Path(cad_tools.get_outputs_dir()), Path(cad_tools.get_uploads_dir())]
    except Exception:
        pass
    dirs += [_DEFAULT_OUTPUTS_DIR, _DEFAULT_UPLOADS_DIR]
    matches = []
    seen = set()
    for d in dirs:
        try:
            candidate = Path(d) / name
            if not candidate.is_file():
                continue
            key = str(candidate.resolve()).lower()
            if key in seen:
                continue
            seen.add(key)
            matches.append(candidate)
        except Exception:
            continue
    if len(matches) == 1:
        return str(matches[0].resolve())
    return None


def _error(message: str, code: str, hint: str = "") -> str:
    payload = {"status": "error", "code": code, "message": message}
    if hint:
        payload["hint"] = hint
    return json.dumps(payload, ensure_ascii=False)


def _guard(document: str, needs_binding: bool):
    """校验 document 是否属于本会话已绑定的文档；返回错误 JSON 或 None。"""
    if not needs_binding:
        return None
    if not (document or "").strip():
        return _error("缺少 document 参数。", "need_document",
                      "先调 zwcad_list_documents 取得可用文档标识。")
    bindings = _current_bindings()
    if not bindings:
        return _error(
            "本次对话没有绑定任何 ZWCAD 文档，实时联动已停用。",
            "not_bound",
            hint="请让用户点击侧边栏的“ZWCAD 链接”，勾选要联动的文档（最多 3 个）。",
        )
    if _match_binding(document, bindings) is None:
        bound = "; ".join(str(v) for v in [_binding_values(b)[0] if _binding_values(b) else b
                                           for b in bindings])
        return _error(
            f"文档 {document!r} 没有绑定到本次对话，拒绝改动用户的图纸。",
            "not_bound",
            hint=f"本会话只能操作已绑定的文档：{bound}",
        )
    return None


# ============================================================ 调用分发
def _text_from_result(result) -> str:
    if isinstance(result, str):
        return result
    if isinstance(result, list):
        chunks = []
        for part in result:
            if isinstance(part, dict) and part.get("type") == "text":
                chunks.append(str(part.get("text", "")))
            elif isinstance(part, str):
                chunks.append(part)
            else:
                chunks.append(json.dumps(_plain(part), ensure_ascii=False, default=str))
        return "\n".join(c for c in chunks if c)
    if isinstance(result, dict):
        return json.dumps(result, ensure_ascii=False, default=str)
    return str(result)


def _plain(value):
    try:
        json.dumps(value, default=str)
        return value
    except Exception:
        return str(value)


def _bridge_call(op_name: str, args: dict) -> dict:
    fn = getattr(bridge, op_name, None)
    if fn is None:
        return {"status": "error", "code": "bad_op", "message": f"bridge 没有操作 {op_name}"}
    try:
        return fn(**args)
    except TypeError as e:
        return {"status": "error", "code": "bad_arg", "message": f"参数不匹配：{e}"}


def _finalize_text(op_name: str, text: str) -> str:
    """返回给前端 / Agent 前的收尾。

    1. 失败载荷统一字段名：bridge 用 error、MCP 与守卫层用 message。
       前端面板读 error、Agent 读 message，不能因为取名不同就留白。
    2. export_document 剥掉服务器绝对路径字段。
    """
    try:
        payload = json.loads(text)
    except Exception:
        return text
    if not isinstance(payload, dict):
        return text
    if payload.get("status") == "error":
        detail = payload.get("message") or payload.get("error") or "ZWCAD 操作失败。"
        payload["message"] = detail
        payload["error"] = detail
    if op_name == "export_document":
        payload.pop("path", None)
    return json.dumps(payload, ensure_ascii=False, default=str)


async def _dispatch(op_name: str, args: dict, needs_binding: bool, timeout: float,
                    document: str) -> str:
    guarded = _guard(document, needs_binding)
    if guarded:
        return _finalize_text(op_name, guarded)

    args = dict(args)
    if op_name == "open_document":
        raw_path = str(args.get("path", "") or "").strip()
        if raw_path and not Path(raw_path).is_absolute():
            resolved = _resolve_open_document(raw_path)
            if resolved is None:
                return _finalize_text(op_name, _error(
                    f"找不到唯一匹配的文件 {raw_path}，请确认已经 save_drawing 成功",
                    "not_found_document",
                ))
            args["path"] = resolved
        blocked = _guard_open_path(args.get("path", ""))
        if blocked:
            return _finalize_text(op_name, blocked)
    if op_name == "export_document" and not str(args.get("directory", "")).strip():
        # 默认落到本次会话的产物目录，Agent 之后可以直接 analyze_drawing / 提供下载
        try:
            from chat import tools as cad_tools
            args["directory"] = str(cad_tools.get_outputs_dir() / "zwcad")
        except Exception:
            args.pop("directory", None)

    if _state.mode == "mcp" and _state.loop is not None:
        tool = _state.mcp_tools.get("zwcad_" + op_name.replace("discover", "list_documents"))
        if tool is not None:
            try:
                # 关键：MCP 会话绑定在专用线程的事件循环上。从 uvicorn 主循环直接
                # tool.ainvoke 会跨循环挂起、永远等不到结果而超时——这正是 MCP 从未成功的根因。
                # 必须把 ainvoke 调度回 MCP 循环（run_coroutine_threadsafe），再在当前循环 await 结果。
                fut = asyncio.run_coroutine_threadsafe(tool.ainvoke(args), _state.loop)
                result = await asyncio.wait_for(asyncio.wrap_future(fut), timeout=timeout)
                return _finalize_text(op_name, _text_from_result(result))
            except asyncio.TimeoutError:
                return _finalize_text(op_name, _error(
                    f"ZWCAD MCP 调用超时（{timeout:.0f}s）。", "timeout",
                    "请确认 ZWCAD 没有卡在某个命令或对话框上，然后重试。"))
            except Exception as e:
                # 子进程/会话挂了：这一次退回进程内 bridge，整体链路不中断
                _state.mode = "bridge"
                _state.error = f"MCP 调用失败，本起已回落 bridge：{type(e).__name__}: {e}"

    payload = await asyncio.to_thread(_bridge_call, op_name, args)
    text = json.dumps(payload, ensure_ascii=False, default=str)
    return _finalize_text(op_name, text)


# ============================================================ 工具工厂
def _make_tool(spec_name: str, op_name: str, schema, description: str,
               needs_binding: bool, timeout: float):
    from langchain_core.tools import StructuredTool

    async def _acall(**kwargs):
        document = str(kwargs.get("document", "") or "")
        args = {k: v for k, v in kwargs.items()}
        return await _dispatch(op_name, args, needs_binding, timeout, document)

    return StructuredTool.from_function(
        coroutine=_acall,
        name=spec_name,
        description=description,
        args_schema=schema if schema is not None else _EMPTY_SCHEMA,
    )


_tools_cache = None


def get_zwcad_tools(force_new: bool = False) -> list:
    """返回给 Agent 用的 zwcad_* 工具列表（异步工具，ToolNode 需走 ainvoke）。"""
    global _tools_cache
    if _tools_cache is not None and not force_new:
        return _tools_cache
    _ensure_started()
    _tools_cache = [
        _make_tool(name, op, schema, desc, needs_binding, timeout)
        for (name, op, schema, desc, needs_binding, timeout) in TOOL_SPECS
    ]
    return _tools_cache


# ============================================================ 给上层的便捷封装
def get_loop():
    """返回（必要时拉起）MCP 专用事件循环线程。

    异步 zwcad_* 工具必须在这条循环上跑：MCP 会话是 anyio 任务组，
    跨线程/跨循环使用会直接炸掉，所以 action_agent 的异步 ToolNode 也借用它。
    """
    _ensure_started()
    loop = _state.loop
    if loop is None or not loop.is_running():
        raise RuntimeError("ZWCAD MCP 事件循环不可用")
    return loop


def run_on_loop(coro, timeout: float = 30.0):
    return asyncio.run_coroutine_threadsafe(coro, get_loop()).result(timeout=timeout)


def discover_documents(timeout: float = 26.0) -> dict:
    """前端“ZWCAD 链接”面板用：列出正在运行的 ZWCAD 里打开的文档。

    这是只读探测（不改图纸、不要求绑定）。优先走 MCP 会话；MCP 不可用时
    直接在进程内问 bridge —— 两条路返回的结构完全一致。
    timeout 默认比 bridge 内部的附着超时（20s）长一截，这样内层那句更有用的
    提示（带 process_running）会先回来，而不是笼统的 MCP 超时。
    """
    _ensure_started()
    if _state.mode == "mcp":
        try:
            text = run_on_loop(
                _dispatch("discover", {}, False, timeout, ""), timeout=timeout + 5)
            return json.loads(text)
        except Exception as e:
            payload = bridge.discover()
            payload["mcp_note"] = f"MCP 探测失败，已用进程内 bridge：{type(e).__name__}: {e}"
            return payload
    return bridge.discover()



