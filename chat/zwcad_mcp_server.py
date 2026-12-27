# zwcad_mcp_server.py
"""ZWCAD 实时联动的 MCP Server（stdio）。

设计要点
--------
1. **无状态**：不记"当前文档"，每次工具调用都必须显式带 `document` 参数。
2. **只做实时联动**：连 ZWCAD、增删改图元、视口聚焦、导出 DXF。
3. **COM 在专用线程**：所有桥接调用都通过 `asyncio.to_thread` 离开事件循环。
4. **降级优先**：ZWCAD 没开 / 没装 pywin32 时返回 status=error，不抛异常。

单独启动（排查用）：
    python zwcad_mcp_server.py

列出工具：
    python zwcad_mcp_server.py --list-tools
"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    from mcp.server.fastmcp import FastMCP
except Exception as e:  # pragma: no cover
    print(
        "缺少 mcp 依赖，无法启动 ZWCAD MCP Server：pip install \"mcp>=1.2\"\n"
        f"（{type(e).__name__}: {e}）",
        file=sys.stderr,
    )
    raise SystemExit(1)

try:
    from chat import zwcad_bridge as bridge  # noqa: E402
except Exception as e:
    print(
        f"[zwcad_mcp_server] zwcad_bridge 加载失败，所有 ZWCAD 工具将不可用: {e}",
        file=sys.stderr,
    )
    bridge = None

SERVER_NAME = "zwcad"
PROJECT_ROOT = Path(__file__).resolve().parent

mcp = FastMCP(
    SERVER_NAME,
    log_level="WARNING",
    instructions=(
        "通过 COM 实时操作用户已经打开的 ZWCAD 文档。"
        "所有写操作都必须显式传入 document 参数（服务端无状态）。"
    ),
)


def _dump(payload) -> str:
    """统一成紧凑 JSON 文本，方便模型直接读。"""
    try:
        return json.dumps(payload, ensure_ascii=False, default=str)
    except Exception:
        return json.dumps(
            {"status": "error", "code": "serialize", "message": str(payload)},
            ensure_ascii=False,
        )


async def _run(fn, *args, **kwargs):
    """离开 MCP 的事件循环：真正的 COM 调用由 bridge 投递到专用 STA 线程。"""
    return await asyncio.to_thread(fn, *args, **kwargs)


# ============================================================ 发现 / 状态

@mcp.tool(name="zwcad_status")
async def zwcad_status() -> str:
    """返回 ZWCAD 联动链路整体可用状态（com_backend、是否运行、版本、dxf_versions 等）。
    前端状态灯 + Agent 判断能不能干活都读这里。ZWCAD 没运行时返回 running=false 而不是崩溃。"""
    if bridge is None:
        return _dump({"status": "error", "code": "bridge_unavailable",
                       "message": "zwcad_bridge 未加载，无法连接 ZWCAD"})
    return _dump(await _run(bridge.status))


@mcp.tool(name="zwcad_list_documents")
async def zwcad_list_documents() -> str:
    """列出用户当前在 ZWCAD 里打开的所有文档。
    返回每个文档的 document（后续调用的文档标识）、name、full_name、是否活动、图元数量。
    ZWCAD 没打开时返回 status=error，请如实告知用户而不是反复重试。"""
    if bridge is None:
        return _dump({"status": "error", "code": "bridge_unavailable",
                       "message": "zwcad_bridge 未加载"})
    return _dump(await _run(bridge.discover))


@mcp.tool(name="zwcad_open_document")
async def zwcad_open_document(path: str = "", activate: bool = True,
                              new_document: bool = False) -> str:
    """在 ZWCAD 中打开一个已存在的图纸文件，或新建一个空白文档。
    path 必须是服务器本机的绝对路径（例如 ezdxf 工具刚保存出来的 DXF）。
    典型链路：用 save_drawing 生成 DXF -> 本工具把它推进 ZWCAD 实时查看。"""
    if bridge is None:
        return _dump({"status": "error", "code": "bridge_unavailable",
                       "message": "zwcad_bridge 未加载"})
    return _dump(await _run(bridge.open_document, path, bool(activate), bool(new_document)))


@mcp.tool(name="zwcad_activate_document")
async def zwcad_activate_document(document: str) -> str:
    """激活指定的 ZWCAD 文档窗口，将其切换到前台。
    document 来自 zwcad_list_documents 返回的文档标识（full_name 或 document 字段）。
    可在多文档间切换焦点，配合后续的增删改操作。"""
    if bridge is None:
        return _dump({"status": "error", "code": "bridge_unavailable",
                       "message": "zwcad_bridge 未加载"})
    return _dump(await _run(bridge.activate_document, document))


# ============================================================ 实时增删

@mcp.tool(name="zwcad_add_line")
async def zwcad_add_line(document: str, start_x: float, start_y: float,
                         end_x: float, end_y: float, layer: str = "0",
                         focus: bool = True) -> str:
    """在指定 ZWCAD 文档里实时画一条直线，返回新图元的 handle。
    document：目标文档标识（来自 zwcad_list_documents），必须是当前会话已绑定的文档。
    坐标单位为图纸单位；layer 不存在时会自动创建。
    画完会自动重生成显示，focus=true 时还会把视口聚焦到新直线（批量绘制传 false）。"""
    if bridge is None:
        return _dump({"status": "error", "code": "bridge_unavailable",
                       "message": "zwcad_bridge 未加载"})
    return _dump(await _run(bridge.add_line, document, start_x, start_y, end_x, end_y, layer,
                            bool(focus)))


@mcp.tool(name="zwcad_add_lwpolyline")
async def zwcad_add_lwpolyline(document: str, points: str, closed: bool = False,
                               layer: str = "0", focus: bool = True) -> str:
    """在指定 ZWCAD 文档里实时画一条多段线（LWPOLYLINE），返回 handle。
    points 是 JSON 数组字符串：`"[[0,0],[80,0],[80,50]]"`（也接受扁平写法）。
    closed=true 时首尾自动闭合，可用来画多边形/星形轮廓。
    画完会自动重生成显示，focus=true 时还会把视口聚焦到新多段线（批量绘制传 false）。"""
    if bridge is None:
        return _dump({"status": "error", "code": "bridge_unavailable",
                       "message": "zwcad_bridge 未加载"})
    return _dump(await _run(bridge.add_lwpolyline, document, points, bool(closed), layer,
                            bool(focus)))


@mcp.tool(name="zwcad_add_circle")
async def zwcad_add_circle(document: str, center_x: float, center_y: float,
                           radius: float, layer: str = "0", focus: bool = True) -> str:
    """在指定 ZWCAD 文档里实时画一个圆，返回新图元的 handle。
    center_x/center_y 是圆心坐标，radius 是半径（必须为正数）。
    画完会自动重生成显示，focus=true 时还会把视口聚焦到新圆（批量绘制传 false）。"""
    if bridge is None:
        return _dump({"status": "error", "code": "bridge_unavailable",
                       "message": "zwcad_bridge 未加载"})
    return _dump(await _run(bridge.add_circle, document, center_x, center_y, radius, layer,
                            bool(focus)))


@mcp.tool(name="zwcad_add_arc")
async def zwcad_add_arc(document: str, center_x: float, center_y: float, radius: float,
                        start_angle: float, end_angle: float,
                        layer: str = "0", focus: bool = True) -> str:
    """在指定 ZWCAD 文档里实时画一段圆弧，返回 handle。
    center_x/center_y 是圆心，radius 是半径（必须为正数）。
    start_angle/end_angle 单位是度（0=东向，逆时针为正），从 start 逆时针扫到 end。
    画完会自动重生成显示，focus=true 时还会把视口聚焦到新圆弧（批量绘制传 false）。"""
    if bridge is None:
        return _dump({"status": "error", "code": "bridge_unavailable",
                       "message": "zwcad_bridge 未加载"})
    return _dump(await _run(bridge.add_arc, document, center_x, center_y, radius,
                            start_angle, end_angle, layer, bool(focus)))


@mcp.tool(name="zwcad_add_linear_dimension")
async def zwcad_add_linear_dimension(document: str, start_x: float, start_y: float,
                                     end_x: float, end_y: float, dim_offset: float,
                                     mode: str = "aligned", layer: str = "0",
                                     focus: bool = True) -> str:
    """在指定 ZWCAD 文档里实时画一个线性/对齐尺寸标注，返回 handle。
    start_x/start_y 与 end_x/end_y 是被测线段的两个端点；dim_offset 是标注线到被测对象的距离（正数）。
    mode: aligned=对齐尺寸（平行于被测线段，最常用）/ horizontal=水平 / vertical=垂直。
    画完会自动重生成显示，focus=true 时还会把视口聚焦到标注（批量绘制传 false）。"""
    if bridge is None:
        return _dump({"status": "error", "code": "bridge_unavailable",
                       "message": "zwcad_bridge 未加载"})
    return _dump(await _run(bridge.add_linear_dimension, document, start_x, start_y,
                            end_x, end_y, dim_offset, mode, layer, bool(focus)))


@mcp.tool(name="zwcad_set_entity_color")
async def zwcad_set_entity_color(document: str, handle: str, color: str) -> str:
    """把指定图元的颜色改掉。
    color 传 1-255 的 ACI 色号（如 "1"=红、"3"=绿、"5"=蓝、"7"=白/黑），
    或传 6 位十六进制 TrueColor（如 "FF0000"=红）。
    handle 来自新增工具的返回值或 zwcad_get_entity_info。改完会自动重生成显示。"""
    if bridge is None:
        return _dump({"status": "error", "code": "bridge_unavailable",
                       "message": "zwcad_bridge 未加载"})
    return _dump(await _run(bridge.set_entity_color, document, handle, color))


@mcp.tool(name="zwcad_set_entity_line_weight")
async def zwcad_set_entity_line_weight(document: str, handle: str, weight: int) -> str:
    """把指定图元的线条厚度（线宽）改掉。weight 单位是 1/100 毫米。
    常用值：-1=ByLayer（跟随图层）、-2=ByBlock、13=0.13mm、25=0.25mm、35=0.35mm、
    50=0.5mm、70=0.7mm、90=0.9mm。handle 来自新增工具的返回值或 zwcad_get_entity_info。
    改完会自动重生成显示。"""
    if bridge is None:
        return _dump({"status": "error", "code": "bridge_unavailable",
                       "message": "zwcad_bridge 未加载"})
    return _dump(await _run(bridge.set_entity_line_weight, document, handle, weight))


@mcp.tool(name="zwcad_delete_entity")
async def zwcad_delete_entity(document: str, handle: str) -> str:
    """按 handle 删除指定文档里的一个图元。
    handle 来自新增工具的返回值（zwcad_add_line / zwcad_add_lwpolyline）或 zwcad_get_entity_info。
    删除后会自动重生成显示（不聚焦）。"""
    if bridge is None:
        return _dump({"status": "error", "code": "bridge_unavailable",
                       "message": "zwcad_bridge 未加载"})
    return _dump(await _run(bridge.delete_entity, document, handle))


# ============================================================ 视口 / 刷新

@mcp.tool(name="zwcad_zoom_extents")
async def zwcad_zoom_extents(document: str) -> str:
    """把指定文档的视图缩放到显示全部图元（ZWCAD 的"缩放→范围"）。画完一组图后调用一次。"""
    if bridge is None:
        return _dump({"status": "error", "code": "bridge_unavailable",
                       "message": "zwcad_bridge 未加载"})
    return _dump(await _run(bridge.zoom_extents, document))


@mcp.tool(name="zwcad_zoom_to_entity")
async def zwcad_zoom_to_entity(document: str, handle: str, margin: float = 0.15) -> str:
    """聚焦视图到某个图元：读它的包围盒，按 margin 比例留白后窗口缩放。"""
    if bridge is None:
        return _dump({"status": "error", "code": "bridge_unavailable",
                       "message": "zwcad_bridge 未加载"})
    return _dump(await _run(bridge.zoom_to_entity, document, handle, margin))


@mcp.tool(name="zwcad_regen")
async def zwcad_regen(document: str) -> str:
    """重生成指定文档，让刚增删的图元立刻刷新显示。返回当前图元数量。"""
    if bridge is None:
        return _dump({"status": "error", "code": "bridge_unavailable",
                       "message": "zwcad_bridge 未加载"})
    return _dump(await _run(bridge.regen, document))


# ============================================================ 读回 / 导出

@mcp.tool(name="zwcad_get_entity_info")
async def zwcad_get_entity_info(document: str, handle: str = "", limit: int = 60) -> str:
    """读取 ZWCAD 文档现状：给 handle 就只返回那一个图元，否则列模型空间清单（默认 60 个）。
    返回每个图元的 handle、type（LINE/CIRCLE/...）、layer 与几何数据。
    删除图元或核对图形前先调用它确认。"""
    if bridge is None:
        return _dump({"status": "error", "code": "bridge_unavailable",
                       "message": "zwcad_bridge 未加载"})
    return _dump(await _run(bridge.get_entity_info, document, handle, limit))


@mcp.tool(name="zwcad_export_document")
async def zwcad_export_document(document: str, filename: str = "", directory: str = "",
                                dxf_version: str = "R2010", mode: str = "snapshot") -> str:
    """把 ZWCAD 文档的现状导出成 DXF（返回 path / filename / 写入统计）。
    mode=snapshot（默认，无副作用）：COM 读回图元后用 ezdxf 写一份新 DXF。
    mode=native：调 ZWCAD 自己的 SaveAs 存 DXF，保真度更高但会把当前文档的
    保存路径切到导出文件上——只有在明确接受这个副作用时才用。
    directory 通常留空（调用方会自动填成本次对话的产物目录）；dxf_version 可选 R2010 等。"""
    if bridge is None:
        return _dump({"status": "error", "code": "bridge_unavailable",
                       "message": "zwcad_bridge 未加载"})
    return _dump(await _run(bridge.export_document, document, filename, directory,
                            dxf_version, mode))


TOOLS = (
    "zwcad_status",
    "zwcad_list_documents",
    "zwcad_open_document",
    "zwcad_activate_document",
    "zwcad_add_line",
    "zwcad_add_lwpolyline",
    "zwcad_delete_entity",
    "zwcad_zoom_extents",
    "zwcad_zoom_to_entity",
    "zwcad_regen",
    "zwcad_export_document",
    "zwcad_get_entity_info",
)


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description=f"{SERVER_NAME} MCP server")
    parser.add_argument("--transport", default="stdio",
                        choices=["stdio", "sse", "streamable-http"],
                        help="stdio=本地子进程；sse/streamable-http=网络端点（供远程后端连）")
    parser.add_argument("--host", default="127.0.0.1", help="网络传输的监听地址")
    parser.add_argument("--port", type=int, default=9100, help="网络传输的监听端口")
    args = parser.parse_args()

    if args.transport in ("sse", "streamable-http"):
        mcp.settings.host = args.host
        mcp.settings.port = args.port
        endpoint = "/sse" if args.transport == "sse" else "/mcp"
        print(f"[{SERVER_NAME}] MCP server ready ({args.transport}); tools={len(TOOLS)}; "
              f"监听 http://{args.host}:{args.port}{endpoint}（远程后端把这个 URL 设为 ZWCAD_MCP_URL）",
              file=sys.stderr)
    else:
        print(f"[{SERVER_NAME}] MCP server ready; tools={len(TOOLS)}", file=sys.stderr)
    mcp.run(transport=args.transport)


if __name__ == "__main__":
    if "--list-tools" in sys.argv:
        for name in TOOLS:
            print(name)
        raise SystemExit(0)
    main()
