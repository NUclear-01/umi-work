# tools.py
import ezdxf
import os
import re
import json
import math
import contextvars
import threading
from pathlib import Path
from langchain_core.tools import tool

BASE_DIR = Path(__file__).resolve().parent
_APP_ROOT = BASE_DIR.parent
_DEFAULT_UPLOADS_DIR = _APP_ROOT / "data" / "uploads"
_DEFAULT_OUTPUTS_DIR = _APP_ROOT / "data" / "outputs"
_DEFAULT_UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
_DEFAULT_OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)

_current_session_dir = None
# 任务可以与用户的其它请求并发运行（挂起中的任务在后台线程里等检查点），
# 所以绘图工具必须按"当前线程"取目录，否则会写到别的会话里。
_session_local = threading.local()
_session_dir_var: contextvars.ContextVar = contextvars.ContextVar("session_dir", default=None)


def bind_session_for_thread(session_dir):
    """把调用线程绑定到某个会话目录（ContextVar 保证线程池执行工具时也能拿到）。"""
    if session_dir is None:
        _session_local.dir = None
        _session_dir_var.set(None)
        return
    d = Path(session_dir)
    d.mkdir(parents=True, exist_ok=True)
    (d / "uploads").mkdir(exist_ok=True)
    (d / "outputs").mkdir(exist_ok=True)
    _session_local.dir = d
    _session_dir_var.set(d)


def set_current_session(session_dir):
    global _current_session_dir
    if session_dir is None:
        _current_session_dir = None
        return
    d = Path(session_dir)
    d.mkdir(parents=True, exist_ok=True)
    (d / "uploads").mkdir(exist_ok=True)
    (d / "outputs").mkdir(exist_ok=True)
    _current_session_dir = d
    bind_session_for_thread(d)


def _active_session_dir():
    d = getattr(_session_local, "dir", None)
    if d is not None:
        return d
    d = _session_dir_var.get()
    if d is not None:
        return d
    return _current_session_dir


def get_uploads_dir() -> Path:
    d = _active_session_dir()
    if d is not None:
        return d / "uploads"
    return _DEFAULT_UPLOADS_DIR


def get_outputs_dir() -> Path:
    d = _active_session_dir()
    if d is not None:
        return d / "outputs"
    return _DEFAULT_OUTPUTS_DIR


current_doc = None
_shared_context = None
_context_lock = None
_last_saved_file = None


# ============================================================ 辅助
def _normalize_points(points):
    if isinstance(points, str):
        try:
            points = json.loads(points)
        except Exception:
            return None
    if not isinstance(points, (list, tuple)):
        return None
    out = []
    for p in points:
        if isinstance(p, (list, tuple)) and len(p) >= 2:
            try:
                out.append([float(p[0]), float(p[1])])
            except (TypeError, ValueError):
                return None
        elif isinstance(p, dict) and "x" in p and "y" in p:
            try:
                out.append([float(p["x"]), float(p["y"])])
            except (TypeError, ValueError):
                return None
        else:
            return None
    return out


def _safe_float(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v.strip())
        except ValueError:
            return None
    return None


def get_last_saved_file():
    return _last_saved_file


def reset_last_saved_file():
    global _last_saved_file
    _last_saved_file = None


def _read_frontmatter(folder: str, filename: str) -> dict:
    file_path = BASE_DIR / folder / filename
    if not file_path.exists():
        return {}
    with open(file_path, "r", encoding="utf-8") as f:
        content = f.read()
    match = re.search(r"^---\s*\n(.*?)\n---", content, re.DOTALL)
    # id = 文件名（load_skill 用它加载）；name = 展示名（frontmatter 的 name 字段）
    result = {"id": file_path.stem, "name": file_path.stem, "description": ""}
    if match:
        fm = match.group(1)
        name_m = re.search(r"name:\s*(.*)", fm)
        desc_m = re.search(r"description:\s*(.*)", fm)
        if name_m:
            result["name"] = name_m.group(1).strip()
        if desc_m:
            result["description"] = desc_m.group(1).strip()
    return result


def get_catalog(folder: str):
    folder_path = BASE_DIR / folder
    if not folder_path.exists():
        return []
    items = []
    for f in sorted(os.listdir(folder_path)):
        if f.endswith(".md"):
            items.append(_read_frontmatter(folder, f))
    return items


def set_context(context, lock):
    global _shared_context, _context_lock
    _shared_context = context
    _context_lock = lock


# ============================================================ ZWCAD 绑定（实时联动）
# 一次对话最多绑定几个 ZWCAD 文档。前端勾选、后端 API、Agent 工具三处共用这一个数字。
MAX_ZWCAD_BINDINGS = 3

# 和 _session_local 同样的道理：绑定必须"按当前线程"取，否则并发的另一个会话
# 会拿别人的绑定去改别人的图纸。
# 除线程局部变量外再挂一个 ContextVar：zwcad_* 工具是协程，被投到 MCP 专用事件循环
# 线程上执行时线程局部变量会丢，而 Task 创建时会快照调用方线程的 contextvars。
_zwcad_local = threading.local()
_current_zwcad_bindings = None
_zwcad_bindings_var = contextvars.ContextVar("zwcad_bindings", default=None)


def normalize_zwcad_bindings(bindings):
    """把绑定条目规整成统一结构，并做数量/去重校验。返回 (清单, 错误信息)。"""
    if bindings is None:
        return [], ""
    if isinstance(bindings, str):
        bindings = [bindings]
    if not isinstance(bindings, (list, tuple)):
        return None, "zwcad_bindings 必须是数组"

    out = []
    seen = set()
    for item in bindings:
        if isinstance(item, str):
            item = {"document": item}
        if not isinstance(item, dict):
            return None, "zwcad 绑定条目必须是对象或文档标识字符串"
        doc = str(item.get("document") or item.get("full_name") or item.get("name") or "").strip()
        if not doc:
            continue
        key = doc.replace("/", "\\").lower()
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "document": doc,
            "name": str(item.get("name") or doc.replace("\\", "/").rsplit("/", 1)[-1]),
            "full_name": str(item.get("full_name") or doc),
            "index": item.get("index"),
            "active": bool(item.get("active")),
            "entity_count": item.get("entity_count"),
        })
        if len(out) > MAX_ZWCAD_BINDINGS:
            return None, f"一次最多绑定 {MAX_ZWCAD_BINDINGS} 个 ZWCAD 文档（当前 {len(out)} 个）"
    return out, ""


def bind_zwcad_bindings_for_thread(bindings):
    """把调用线程绑定到某组 ZWCAD 文档（server 为对话线程/任务线程各自绑定）。"""
    cleaned, error = normalize_zwcad_bindings(bindings)
    if error:
        cleaned = []
    _zwcad_local.bindings = cleaned
    _zwcad_bindings_var.set(cleaned)


def set_current_zwcad_bindings(bindings):
    """设置全局默认绑定（供没有显式绑线程的调用方兜底）。返回错误信息或空串。"""
    global _current_zwcad_bindings
    cleaned, error = normalize_zwcad_bindings(bindings)
    if error:
        return error
    _current_zwcad_bindings = cleaned
    bind_zwcad_bindings_for_thread(cleaned)
    return ""


def get_zwcad_bindings():
    """取当前上下文生效的 ZWCAD 绑定清单（线程局部 > ContextVar > 全局默认）。"""
    d = getattr(_zwcad_local, "bindings", None)
    if d is not None:   # 空列表 = 这个线程明确不联动，必须能盖住全局默认
        return d
    d = _zwcad_bindings_var.get()
    if d is not None:
        return d
    return _current_zwcad_bindings or []


def clear_zwcad_bindings_for_thread():
    _zwcad_local.bindings = None
    _zwcad_bindings_var.set(None)


# ============================================================ 绘图工具
@tool
def init_drawing(filename: str = "output.dxf") -> str:
    """初始化一个新的 DXF 绘图文档，并指定文件名。"""
    global current_doc
    full_path = get_outputs_dir() / filename
    current_doc = ezdxf.new('R2010')
    current_doc.filename = str(full_path)
    # 【安全】仅返回文件名，不暴露服务器绝对路径
    return f"OK, document initialized, will be saved as {filename}"


def _guard_drawing_path(path: str):
    """把待加载的图纸锚定到本会话产物/上传目录，返回 (绝对路径, 错误文本)。

    与 mcp_tools._guard_open_path 同一道边界：load_drawing 是个任意文件读原语，
    不锚定就等于让模型翻用户硬盘。
    """
    raw = str(path or "").strip()
    if not raw:
        return None, "Error: 未给出文件路径"
    try:
        target = Path(raw).resolve()
    except Exception:
        return None, f"Error: 路径无法解析：{path!r}"
    for root in (get_outputs_dir(), get_uploads_dir(),
                 _DEFAULT_OUTPUTS_DIR, _DEFAULT_UPLOADS_DIR):
        r = Path(root).resolve()
        if target == r or r in target.parents:
            return target, ""
    return None, (f"Error: 只允许加载本次对话产物目录/上传目录里的图纸，拒绝加载 {target.name}。"
                  "先把图纸导出/上传到会话目录，再加载那个文件。")


@tool
def load_drawing(filepath: str) -> str:
    """从磁盘加载一个已存在的 DXF 文件到内存中（限本会话产物目录/上传目录）。"""
    global current_doc
    target, err = _guard_drawing_path(filepath)
    if err:
        return err
    if not target.exists():
        return f"Error: File '{target.name}' not found."
    try:
        current_doc = ezdxf.readfile(str(target))
        current_doc.filename = str(target)
        return "OK"
    except Exception as e:
        return f"Error: Failed to load file. {str(e)}"


@tool
def draw_line(start_x: float, start_y: float, end_x: float, end_y: float, layer: str = "0") -> str:
    """在当前 DXF 文档的指定图层上绘制一条直线段。

    【重要】本工具仅用于绘制用户明确给出了精确坐标的线段。
    不要用它来"手算顶点再逐条连线"——你的三角函数计算不准确，
    会导致图形变形。画多边形用 draw_regular_polygon，
    画星形用 draw_regular_star，画风车用 draw_pinwheel。
    """
    global current_doc
    if not current_doc:
        return "Error: Doc not initialized"
    try:
        msp = current_doc.modelspace()
        msp.add_line((start_x, start_y), (end_x, end_y), dxfattribs={'layer': layer})
        return "OK"
    except Exception as e:
        return f"Error: {str(e)}"


@tool
def create_circle(center_x: float, center_y: float, radius: float, layer: str = "0") -> str:
    """在当前 DXF 文档的指定图层上绘制一个整圆。"""
    global current_doc
    if not current_doc:
        return "Error: Doc not initialized"
    try:
        msp = current_doc.modelspace()
        msp.add_circle((center_x, center_y), radius, dxfattribs={'layer': layer})
        return "OK"
    except Exception as e:
        return f"Error: {str(e)}"


@tool
def draw_arc(center_x: float, center_y: float, radius: float,
             start_angle: float, end_angle: float, layer: str = "0") -> str:
    """绘制一段圆弧（ARC）。角度单位为度。整圆请用 create_circle。"""
    global current_doc
    if not current_doc:
        return "Error: Doc not initialized"
    try:
        msp = current_doc.modelspace()
        msp.add_arc(
            center=(float(center_x), float(center_y)),
            radius=float(radius),
            start_angle=float(start_angle),
            end_angle=float(end_angle),
            dxfattribs={"layer": layer},
        )
        return f"OK, arc drawn center=({center_x},{center_y}) r={radius} {start_angle}°→{end_angle}°"
    except Exception as e:
        return f"Error: {str(e)}"


@tool
def draw_regular_polygon(center_x: float, center_y: float, radius: float,
                         num_sides: int, start_angle_deg: float = 0, layer: str = "0") -> str:
    """直接绘制正 N 边形（正三角形、正方形、正五边形、正六边形等）。

    【首选工具】画正多边形**必须**用本工具，不要手算顶点。

    参数（全部是简单标量）：
    - num_sides：整数边数（3=正三角形，4=正方形，5=正五边形，6=正六边形）
    - radius：外接圆半径
    - start_angle_deg：起始角度（度），默认 0
    - center_x, center_y：中心坐标

    例：正五边形 → draw_regular_polygon(center_x=100, center_y=100, radius=80, num_sides=5)
    """
    global current_doc
    if not current_doc:
        return "Error: Doc not initialized"
    try:
        num_sides = int(num_sides)
        if num_sides < 3:
            return "Error: 边数必须 >= 3"
        radius = float(radius)
        cx, cy = float(center_x), float(center_y)
        angles = [i * (360.0 / num_sides) + float(start_angle_deg) for i in range(num_sides)]
        pts = []
        for a in angles:
            rad = math.radians(a)
            pts.append((cx + radius * math.cos(rad), cy + radius * math.sin(rad)))
        msp = current_doc.modelspace()
        msp.add_lwpolyline(pts, format="xy", close=True, dxfattribs={"layer": layer})
        return f"OK, 正 {num_sides} 边形已绘制（中心 ({cx},{cy})，半径 {radius}）"
    except Exception as e:
        return f"Error: {str(e)}"


@tool
def draw_regular_star(center_x: float, center_y: float, radius: float,
                      num_points: int = 5, connect_step: int = 2, layer: str = "0") -> str:
    """直接绘制正 N 角星（五角星、七角星等），无需手动计算顶点坐标。

    【首选工具】遇到"画五角星""画星星""画星形"等任务，**必须**用本工具，
    不要手算顶点后逐条 draw_line——那样坐标会算错。

    参数（全部是简单标量）：
    - num_points：星角的数量（五角星 = 5，七角星 = 7）
    - connect_step：跳点步长，默认 2（经典五角星的画法，一般不用改）
    - radius：外接圆半径（星角尖点到中心的距离）
    - center_x, center_y：中心坐标

    例：五角星 → draw_regular_star(center_x=100, center_y=100, radius=80, num_points=5)
    """
    global current_doc
    if not current_doc:
        return "Error: Doc not initialized"
    try:
        num_points = int(num_points)
        connect_step = int(connect_step)
        if num_points < 3:
            return "Error: 星角数必须 >= 3"
        if connect_step < 2:
            return "Error: connect_step 必须 >= 2"
        if math.gcd(num_points, connect_step) != 1:
            return f"Error: num_points={num_points} 与 connect_step={connect_step} 不互质，无法形成单条星形折线。"
        radius = float(radius)
        cx, cy = float(center_x), float(center_y)
        pts = []
        for i in range(num_points):
            a = i * (360.0 / num_points)
            rad = math.radians(a)
            pts.append((cx + radius * math.cos(rad), cy + radius * math.sin(rad)))
        ordered = [pts[(i * connect_step) % num_points] for i in range(num_points)]
        msp = current_doc.modelspace()
        msp.add_lwpolyline(ordered, format="xy", close=True, dxfattribs={"layer": layer})
        return f"OK, 正 {num_points} 角星已绘制（中心 ({cx},{cy})，半径 {radius}，步长 {connect_step}）"
    except Exception as e:
        return f"Error: {str(e)}"


@tool
def draw_pinwheel(center_x: float, center_y: float, radius: float,
                  num_blades: int = 4, layer: str = "0") -> str:
    """直接绘制一个纸风车（由多个三角形叶片围绕中心构成）。

    【首选工具】遇到"画风车""画纸风车""pinwheel"等任务，**必须**用本工具。

    参数（全部是简单标量）：
    - num_blades：整数叶片数（默认 4）
    - radius：外圈半径
    - center_x, center_y：中心坐标

    例：4 叶纸风车 → draw_pinwheel(center_x=150, center_y=150, radius=80, num_blades=4)
    """
    global current_doc
    if not current_doc:
        return "Error: Doc not initialized"
    try:
        num_blades = int(num_blades)
        if num_blades < 3:
            return "Error: 叶片数必须 >= 3"
        radius = float(radius)
        cx, cy = float(center_x), float(center_y)
        r_in = radius / 3.0
        msp = current_doc.modelspace()
        for i in range(num_blades):
            angle = i * (360.0 / num_blades)
            rad = math.radians(angle)
            tip = (cx + radius * math.cos(rad), cy + radius * math.sin(rad))
            rad_a = math.radians(angle - 40)
            rad_b = math.radians(angle + 40)
            base_a = (cx + r_in * math.cos(rad_a), cy + r_in * math.sin(rad_a))
            base_b = (cx + r_in * math.cos(rad_b), cy + r_in * math.sin(rad_b))
            msp.add_lwpolyline([tip, base_a, base_b], format="xy", close=True,
                               dxfattribs={"layer": layer})
        msp.add_circle((cx, cy), radius * 0.1, dxfattribs={"layer": layer})
        return f"OK, {num_blades} 叶纸风车已绘制（中心 ({cx},{cy})，半径 {radius}）"
    except Exception as e:
        return f"Error: {str(e)}"


@tool
def save_drawing() -> str:
    """将当前绘制的所有图形保存为 DXF 文件。"""
    global current_doc, _last_saved_file
    if not current_doc:
        return "Error: Doc not initialized"
    try:
        current_doc.saveas(current_doc.filename)
        _last_saved_file = Path(current_doc.filename).name
        # 【安全】仅返回文件名，不暴露服务器绝对路径
        return f"OK, saved as {_last_saved_file}"
    except Exception as e:
        return f"Error: {str(e)}"


def _outputs_relpath(path) -> str:
    """把工作区内的安全文件名取出来（与 /download、/preview 的单段路由保持一致，
    拒绝绝对路径、..、子目录），非法则返回空串。"""
    if not path:
        return ""
    s = str(path).strip().replace("\\", "/")
    if "/" in s or s.startswith("."):
        return ""
    if s in ("", ".", ".."):
        return ""
    return s


@tool
def write(path: str, content: str) -> str:
    """把内容写成一个真实文件，存到本会话的工作区（可带子目录）。

    用户让你**写/生成一个文件**（HTML 动画页、代码、脚本、文本等）时用这个工具，
    把**完整内容**写进磁盘，再调用 present 声明交付——不要把大段代码直接贴在回复里。
    path 用纯文件名（如 pelican.html），不要绝对路径、不要子目录、不要带 ..。
    """
    rel = _outputs_relpath(path)
    if not rel:
        return f"Error: 非法路径 {path!r}（要工作区内的相对路径，不要绝对路径或 ..）"
    if not (content or "").strip():
        return "Error: 内容为空，没有写入任何东西"
    try:
        out_dir = get_outputs_dir()
        target = (out_dir / rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"OK, wrote {len(content)} chars to {rel}"
    except Exception as e:
        return f"Error: {str(e)}"


@tool
def present(files: str) -> str:
    """声明本轮交付的文件，前端会为每个文件渲染一张卡片（打开/预览 + 下载）。

    files 是 JSON 数组，每项是 {"path": 相对路径, "description": 一句话说明}，
    例如 [{"path": "pelican.html", "description": "鹈鹕骑自行车的动画页"}]。
    只能声明本会话工作区内已写好的文件；不存在的会被跳过并说明。
    """
    try:
        items = json.loads(files) if isinstance(files, str) else files
        if isinstance(items, dict):
            items = [items]
        if not isinstance(items, list):
            return "Error: files 必须是 JSON 数组"
        out_dir = get_outputs_dir()
        declared = []
        skipped = []
        for it in items:
            rel = _outputs_relpath(it.get("path") if isinstance(it, dict) else it)
            if not rel:
                skipped.append(f"{it.get('path') if isinstance(it, dict) else it!r}（非法路径）")
                continue
            target = out_dir / rel
            if not target.exists() or not target.is_file():
                skipped.append(f"{rel}（不存在，先 write）")
                continue
            declared.append({
                "path": rel,
                "size": target.stat().st_size,
                "description": (it.get("description") or "") if isinstance(it, dict) else "",
            })
        payload = {"files": declared}
        if skipped:
            payload["skipped"] = skipped
        return json.dumps(payload, ensure_ascii=False)
    except Exception as e:
        return f"Error: {str(e)}"


@tool
def analyze_drawing() -> dict:
    """分析当前 DXF 文档中的所有几何图形。"""
    global current_doc
    if not current_doc:
        return {"status": "error", "message": "当前没有正在编辑的文档。"}
    try:
        msp = current_doc.modelspace()
        entities = []
        for entity in msp:
            t = entity.dxftype()
            entity_data = {"type": t, "layer": entity.dxf.layer}
            if t == "LINE":
                entity_data["start"] = [round(entity.dxf.start.x, 2), round(entity.dxf.start.y, 2)]
                entity_data["end"] = [round(entity.dxf.end.x, 2), round(entity.dxf.end.y, 2)]
            elif t == "CIRCLE":
                entity_data["center"] = [round(entity.dxf.center.x, 2), round(entity.dxf.center.y, 2)]
                entity_data["radius"] = round(entity.dxf.radius, 2)
            elif t == "ARC":
                entity_data["center"] = [round(entity.dxf.center.x, 2), round(entity.dxf.center.y, 2)]
                entity_data["radius"] = round(entity.dxf.radius, 2)
                entity_data["start_angle"] = round(entity.dxf.start_angle, 2)
                entity_data["end_angle"] = round(entity.dxf.end_angle, 2)
            elif t == "LWPOLYLINE":
                pts = [[round(p[0], 2), round(p[1], 2)] for p in entity.get_points("xy")]
                entity_data["points"] = pts
                entity_data["closed"] = bool(entity.closed)
            entities.append(entity_data)
        return {"status": "success", "total_entities": len(entities), "entities": entities}
    except Exception as e:
        return {"status": "error", "message": str(e)}


def get_current_drawing_entities():
    """返回当前 DXF 文档的所有图元（供渐进式观察器分析主体是否成形）。

    与 analyze_drawing 不同：返回裸图元列表（不是 dict 包装），失败返回空列表。
    """
    global current_doc
    if not current_doc:
        return []
    try:
        msp = current_doc.modelspace()
        entities = []
        for entity in msp:
            t = entity.dxftype()
            entity_data = {"type": t, "layer": entity.dxf.layer}
            if t == "LINE":
                entity_data["start"] = [round(entity.dxf.start.x, 2), round(entity.dxf.start.y, 2)]
                entity_data["end"] = [round(entity.dxf.end.x, 2), round(entity.dxf.end.y, 2)]
            elif t == "CIRCLE":
                entity_data["center"] = [round(entity.dxf.center.x, 2), round(entity.dxf.center.y, 2)]
                entity_data["radius"] = round(entity.dxf.radius, 2)
            elif t == "ARC":
                entity_data["center"] = [round(entity.dxf.center.x, 2), round(entity.dxf.center.y, 2)]
                entity_data["radius"] = round(entity.dxf.radius, 2)
                entity_data["start_angle"] = round(entity.dxf.start_angle, 2)
                entity_data["end_angle"] = round(entity.dxf.end_angle, 2)
            elif t == "LWPOLYLINE":
                pts = [[round(p[0], 2), round(p[1], 2)] for p in entity.get_points("xy")]
                entity_data["points"] = pts
                entity_data["closed"] = bool(entity.closed)
            entities.append(entity_data)
        return entities
    except Exception:
        return []


# ============================================================ 知识检索
@tool
def lookup_noun(domain: str, term: str) -> str:
    """查阅特定领域下的专业名词解释。"""
    file_path = BASE_DIR / "nouns" / f"{domain}.md"
    if not file_path.exists():
        return f"Warning: Domain '{domain}' not found. 请尝试根据你的通用知识执行任务。"
    with open(file_path, 'r', encoding='utf-8') as f:
        lines = f.readlines()
    for line in lines:
        line = line.strip()
        if line.startswith(f"{term}：") or line.startswith(f"{term}:"):
            return line
    return f"Warning: Term '{term}' not found in domain '{domain}'. 系统中暂无该名词的严格定义，请根据你自身的通用知识来理解并执行任务。"


@tool
def load_skill(skill_name: str) -> str:
    """当用户的任务需要特定的专业知识或规范时，调用此工具加载对应的技能文档。"""
    name = str(skill_name or "").strip()
    if name not in {item["id"] for item in get_catalog("skills")}:
        return f"Error: Skill '{skill_name}' not found"
    with open(BASE_DIR / "skills" / f"{name}.md", "r", encoding="utf-8") as f:
        return f.read()


# ============================================================ 纯计算
@tool
def calculate_distance(x1: float, y1: float, x2: float, y2: float) -> dict:
    """计算二维平面上两点之间的直线距离。"""
    dist = math.sqrt((x2 - x1) ** 2 + (y2 - y1) ** 2)
    return {"status": "success", "distance": round(dist, 4)}


@tool
def calculate_angle(x1: float, y1: float, x2: float, y2: float, x3: float, y3: float) -> dict:
    """计算由三个点构成的夹角。(x2,y2) 为顶点，返回单位为度。"""
    try:
        v1 = (x1 - x2, y1 - y2)
        v2 = (x3 - x2, y3 - y2)
        dot_product = v1[0] * v2[0] + v1[1] * v2[1]
        mag1 = math.sqrt(v1[0] ** 2 + v1[1] ** 2)
        mag2 = math.sqrt(v2[0] ** 2 + v2[1] ** 2)
        if mag1 == 0 or mag2 == 0:
            return {"status": "error", "message": "顶点与端点重合，无法计算角度。"}
        cos_angle = max(-1, min(1, dot_product / (mag1 * mag2)))
        angle_rad = math.acos(cos_angle)
        angle_deg = math.degrees(angle_rad)
        return {"status": "success", "angle_degrees": round(angle_deg, 4)}
    except Exception as e:
        return {"status": "error", "message": str(e)}


@tool
def compare_values(val1: float, val2: float, tolerance: float = 0.01) -> dict:
    """比较两个数值是否在允许的误差范围内相等。"""
    is_equal = abs(val1 - val2) <= tolerance
    return {"status": "success", "val1": val1, "val2": val2, "is_equal": is_equal}


# ============================================================ 上传文件
@tool
def list_uploads() -> dict:
    """列出用户上传的所有文件（图片、DXF 等），返回文件名和大小。"""
    uploads = get_uploads_dir()
    files = []
    if uploads.exists():
        for f in sorted(uploads.iterdir()):
            if f.is_file():
                # 【安全】仅返回文件名和大小，不暴露服务器绝对路径
                files.append({
                    "filename": f.name,
                    "size_bytes": f.stat().st_size,
                })
    return {"status": "success", "count": len(files), "files": files}


@tool
def read_uploaded_image(filename: str) -> dict:
    """读取用户上传的图片文件，返回基本信息。"""
    file_path = get_uploads_dir() / filename
    if not file_path.exists() or not file_path.is_file():
        return {"status": "error", "message": f"文件 '{filename}' 不存在于 uploads/ 目录。"}
    with open(file_path, "rb") as f:
        header = f.read(4)
    is_image = (header[:2] == b"\xff\xd8") or (header[:3] == b"PNG") or (header[:2] == b"GIF") \
               or (header[:4] == b"RIFF") or (header[:2] == b"BM")
    # 【安全】仅返回文件名和元信息，不暴露服务器绝对路径
    return {
        "status": "success",
        "filename": filename,
        "size_bytes": file_path.stat().st_size,
        "is_image": is_image,
        "hint": "图片已就绪。你可以基于用户描述和文件名理解其内容，或用 analyze_drawing 分析 DXF 文件。",
    }


# ============================================================ 长期记忆（UMI Work）
from chat import memory_store as _mem_store


@tool
def memory_store(content: str) -> str:
    """把一段信息存入长期记忆（跨会话持久保存）。仅当用户明确要求"记住/保存"时调用。content 是要记住的信息原文。返回保存结果。"""
    return _mem_store.store(content)


@tool
def memory_search(query: str) -> str:
    """在长期记忆中检索与 query 相关的信息。当用户询问个人信息、此前提过的事实或保存过的内容时调用。返回命中的记忆条目。"""
    return _mem_store.search(query)


@tool
def memory_delete(content: str) -> str:
    """从长期记忆中删除与 content 最接近的一条记忆。当用户要求"忘记/删除"某段记忆时调用。返回删除结果（含未删成的原因）。"""
    return _mem_store.delete(content)


# ============================================================ 上下文归档取回
# 上下文漏斗会把大的/早先的工具结果转存到会话目录，消息里只留预览或指针。
# 没有这两个工具，转存就等于永久丢失——模型看得见路径却打不开。
def get_archive_dir() -> Path:
    """归档根跟着会话产物目录走。

    落在仓库根会让未绑会话的调用（测试、嵌入方）往版本库里写残渣：outputs/ 已在
    .gitignore 里，且随会话注销一起清理，是现成的产物区。
    """
    return get_outputs_dir()


@tool
def read_tool_result(tool_call_id: str) -> str:
    """取回一条被转存到磁盘的工具结果全文。

    上下文里出现「工具结果已存盘」或「早先的工具结果已存盘」时，用那条结果对应的
    tool_call_id 调本工具拿全文。只认本会话归档目录里的内容。
    """
    from chat import context_compact as CC
    text = CC.read_saved_result(get_archive_dir(), tool_call_id)
    if not text:
        return f"Error: 没有这条工具结果的存档：{tool_call_id!r}"
    return text


@tool
def read_transcript(path: str) -> str:
    """读一份归档的对话记录（jsonl）。上下文里出现「已归档到 …」时用它回看原话。

    只认本会话归档目录里的文件，别的路径一律拒绝。
    """
    from chat import context_compact as CC
    text = CC.read_saved_transcript(get_archive_dir(), path)
    if not text:
        return f"Error: 读不到这份归档（只允许本会话 transcripts/ 目录里的文件）：{path!r}"
    return text


# ============================================================ 注册给 LLM 的工具
ALL_TOOLS = [
    init_drawing,
    load_drawing,
    draw_line,
    create_circle,
    draw_arc,
    draw_regular_polygon,
    draw_regular_star,
    draw_pinwheel,
    save_drawing,
    write,
    present,
    analyze_drawing,
    lookup_noun,
    load_skill,
    calculate_distance,
    calculate_angle,
    compare_values,
    list_uploads,
    read_uploaded_image,
    read_tool_result,
    read_transcript,
    memory_store,
    memory_search,
    memory_delete,
]