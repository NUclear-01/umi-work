# server.py
"""FastAPI Web 服务：为网页 GUI 提供 Agent 对话 API + SSE 事件流。

运行:
    python app_main.py   (内部调用本文件)
或独立启动:
    uvicorn server:app --host 0.0.0.0 --port 8321
"""
import io
import json
import os
import time
import base64
import asyncio
import importlib
import threading
import mimetypes
import re
import shutil
from pathlib import Path
from datetime import datetime
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse, FileResponse, JSONResponse
from pydantic import BaseModel

from langchain_core.messages import HumanMessage, AIMessage

from action_agent import AgentRunner
from llm_config import (
    get_llm_config, get_multi_llm_raw,
    effective_config_masked, effective_config_with_sources,
    save_llm_settings, test_llm_connection, list_llm_models,
    get_multi_llm_config, effective_multi_llm_masked, save_multi_llm_settings,
    test_multi_llm_connection, DEFAULTS, MULTI_LLM_ROLES,
    get_memory_config_masked, save_memory_settings,
)
from tools import (get_catalog, set_current_session, bind_session_for_thread,
                   bind_zwcad_bindings_for_thread, normalize_zwcad_bindings,
                   MAX_ZWCAD_BINDINGS)

try:  # ZWCAD 实时联动：任一依赖缺失都只是"联动不可用"，不影响 ezdxf 主链路
    import zwcad_bridge
    import mcp_tools
except Exception as _zwcad_e:
    zwcad_bridge = None
    mcp_tools = None
    _ZWCAD_IMPORT_ERROR = str(_zwcad_e)
else:
    _ZWCAD_IMPORT_ERROR = "" 

from framework import registry                       # 任务注册表（tasks/ 下按契约放好即自动发现）
from framework import settings as framework_settings  # 框架读配置的入口（宿主在这里注入）
from framework.context import TaskContext, TaskStopped
from framework.manager import (ManagerMachine, stream_answer as manager_answer,
                               relay_of, drop_relay, split_relay)
from framework.paths import PROJECT_ROOT, STATIC_DIR, USER_HISTORY_DIR

try:
    from PIL import Image
    HAS_PILLOW = True
except ImportError:
    Image = None
    HAS_PILLOW = False
    print("[server] 提示：未安装 Pillow，缩略图将直接使用原图 base64（可能超 200KB）。"
          "运行 `pip install Pillow` 可启用压缩。")

BASE_DIR = PROJECT_ROOT  # 项目根目录统一来自 framework.paths

registry.discover()      # 启动时扫一遍 tasks/：某个任务包炸了只进 registry.LOAD_ERRORS

# 框架读配置只认 framework.settings。宿主在启动时把应用层的读法注入进去
# （llm_config 的 env/默认值规则留在应用层；框架不 import 它）。
framework_settings.bind_multi_llm(get_multi_llm_raw)
framework_settings.bind_llm(get_llm_config)

USERNAME = os.environ.get("CAD_AGENT_USER", "default")
USER_DIR = USER_HISTORY_DIR / USERNAME
USER_DIR.mkdir(parents=True, exist_ok=True)

THUMB_TARGET_BYTES = 200 * 1024

app = FastAPI(title="UMI Work Web")

# 浏览器都带 Accept-Encoding: gzip。不开压缩的话每次刷新裸传 ~250KB 的 JS/CSS，
# 开了之后同样内容约 30KB。minimum_size 以下的小响应不值得压（压完可能更大）。
from starlette.middleware.gzip import GZipMiddleware
app.add_middleware(GZipMiddleware, minimum_size=512)

# Windows 的 mimetypes 默认不认识 .dxf，产物下载会退化成 octet-stream。
mimetypes.add_type("application/dxf", ".dxf")

# 上传上限：前端也会预检，这里是最后防线。超大 dxf 一次性 read() 会把内存打爆。
MAX_UPLOAD_BYTES = 50 * 1024 * 1024

NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}


# ============================================================ 访问许可
ACCESS_ID = "cad-agent-2026"
COOKIE_TTL_SEC = 7 * 24 * 3600


def _verify_access(request: Request) -> bool:
    cookie_val = request.cookies.get("cad_agent_access")
    if not cookie_val or cookie_val != ACCESS_ID:
        return False
    return True


# ============================================================ 路径工具
def _safe_name(name: str) -> bool:
    if not name:
        return False
    if ".." in name or "/" in name or "\\" in name:
        return False
    return True


def _session_dir(sid: str) -> Path:
    if not _safe_name(sid):
        raise HTTPException(400, "非法会话 ID")
    return USER_DIR / sid


# ---------------------------------------------------------------- 删会话：先让它消失，再慢慢清
# Windows 上 rmtree 不是"一次就完"：任务刚被中止时，worker 进程可能还攥着目录里的文件，
# 甚至把某个 <task>_work 当自己的 cwd，shutil.rmtree 会在第一个被占的文件上抛
# 异常。用 ignore_errors=True 吞掉则"点删除"只删掉一半：session.json 没了、目录
# 还在，list_sessions 照样把它列出来，界面上就是"点了没反应"。
# 纪律：**无论文件删没删干净，这一条会话都必须立刻从列表里消失**。
DELETED_MARK = ".deleted"        # 目录里落这个标记 = 已注销（连改名都做不了时用）
TRASH_PREFIX = ".trash-"         # 改名墓碑：列表按名字跳过，文件留给下次启动清


def _make_writable(path: Path) -> None:
    """把树里的只读位摘掉。

    Windows 上**只读文件删不掉**（WinError 5: 拒绝访问，不是"被占用"的 32），而任务工具链
    里的 check.py 在 tool/ 里就带着只读属性，copy2 原样带进会话工作目录 ——
    于是"删会话"每次都卡在这一个文件上（整个会话只剩它赖着）。
    """
    targets = [path]
    try:
        targets += list(path.rglob("*"))
    except OSError:
        pass
    for p in targets:
        try:
            os.chmod(p, 0o777 if p.is_dir() else 0o666)
        except OSError:
            pass


def _purge_tree(path: Path, attempts: int = 5, wait: float = 0.2) -> bool:
    """尽力删干净：被占的文件通常几百毫秒内就放手，退避重试几次。返回是否已不存在。"""
    for i in range(attempts):
        if not path.exists():
            return True
        try:
            shutil.rmtree(path)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            _make_writable(path)      # 只读属性：重试多少次都删不掉，先摘掉
            time.sleep(wait * (i + 1))
    shutil.rmtree(path, ignore_errors=True)
    return not path.exists()


def _is_retired(d: Path) -> bool:
    """这条会话目录是否已注销（墓碑名 / 删除标记）。注销的不进列表、不算"缺文件"。"""
    return d.name.startswith(".") or (d / DELETED_MARK).exists()


def _retire_session_dir(sid: str) -> bool:
    """注销会话目录；返回文件是否也已经清干净。

    ① 直接删（多数情况一次就成）；
    ② 删不掉就改名成 .trash-<sid>：列表按名字跳过，文件留到下次启动再清；
    ③ 连改名都不行（有进程把它当 cwd）：在目录里落 .deleted 标记，列表同样跳过。
    """
    d = _session_dir(sid)
    if not d.exists():
        return True
    if _purge_tree(d):
        return True
    grave = d.with_name(TRASH_PREFIX + sid)
    try:
        if grave.exists():
            _purge_tree(grave)
        os.replace(d, grave)
        return _purge_tree(grave)
    except OSError:
        pass
    try:
        (d / DELETED_MARK).write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass
    return False


def _purge_tombstones():
    """启动时清上次没删干净的墓碑：那时占着文件的进程已经退出，基本都能删掉。"""
    if not USER_DIR.exists():
        return
    for d in list(USER_DIR.iterdir()):
        if d.is_dir() and (d.name.startswith(TRASH_PREFIX) or _is_retired(d)):
            _purge_tree(d)


def _new_session_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _download_url(sid: str, filename: str) -> str:
    return f"/download/{quote(sid)}/{quote(filename)}"


def _unique_filename(base_name: str) -> str:
    """为文件名添加秒级时间戳，确保同名任务不会产生覆盖。"""
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    name, ext = os.path.splitext(base_name)
    return f"{name}_{ts}{ext}"


def _scan_outputs(sid: str):
    """扫描 session 的 outputs/ 目录，返回产物列表。
    
    对尚未被 ctx.artifact() 重命名的文件，这里做兜底处理：
    给文件名加上秒级时间戳，确保同名任务产物不会覆盖。
    """
    outputs_dir = _session_dir(sid) / "outputs"
    artifacts = []
    if not outputs_dir.exists():
        return artifacts
    # 时间戳模式：_20260912-183000（用于判断是否已重命名）
    _ts_re = re.compile(r"_\d{8}-\d{6}")
    for f in sorted(outputs_dir.iterdir()):
        if f.is_file():
            fname = f.name
            # 如果文件名还没有时间戳，重命名加上
            if not _ts_re.search(fname):
                unique_name = _unique_filename(fname)
                unique_path = outputs_dir / unique_name
                try:
                    f.rename(unique_path)
                    fname = unique_name
                except Exception:
                    pass  # 重命名失败则保留原名
            try:
                artifacts.append({
                    "filename": fname,
                    "url": _download_url(sid, fname),
                    "size_bytes": (outputs_dir / fname).stat().st_size,
                })
            except OSError:
                pass
    return artifacts


# ============================================================ 缩略图压缩
def _resize(img, max_side):
    w, h = img.size
    if max(w, h) <= max_side:
        return img
    scale = max_side / max(w, h)
    return img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)


def _to_data_url(data: bytes, mime: str) -> str:
    b64 = base64.b64encode(data).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _jpeg_compress_under_target(img, target_bytes: int) -> bytes:
    attempts = [
        (1600, 82), (1600, 70), (1600, 60),
        (1280, 70), (1280, 60),
        (1024, 65), (1024, 55),
        (800, 70), (800, 60),
        (640, 70), (640, 60),
        (480, 70), (480, 55),
        (360, 65),
    ]
    best = None
    for max_side, q in attempts:
        im = _resize(img, max_side)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=q, optimize=True)
        data = buf.getvalue()
        if best is None or len(data) < len(best):
            best = data
        if len(data) <= target_bytes:
            return data
    return best


def _make_thumbnail_data_url(path: Path) -> str:
    if not path.exists() or not path.is_file():
        return None
    if not HAS_PILLOW:
        try:
            data = path.read_bytes()
            mime, _ = mimetypes.guess_type(str(path))
            mime = mime or "image/png"
            return _to_data_url(data, mime)
        except Exception:
            return None
    try:
        src = Image.open(path)
        src.load()
    except Exception:
        try:
            data = path.read_bytes()
            mime, _ = mimetypes.guess_type(str(path))
            mime = mime or "image/png"
            return _to_data_url(data, mime)
        except Exception:
            return None
    has_alpha = (
        src.mode in ("RGBA", "LA")
        or (src.mode == "P" and "transparency" in src.info)
    )
    try:
        if has_alpha:
            img = src.convert("RGBA")
            for max_side in (1600, 1280, 1024, 800, 640, 480, 360):
                im = _resize(img, max_side)
                buf = io.BytesIO()
                im.save(buf, format="PNG", optimize=True)
                data = buf.getvalue()
                if len(data) <= THUMB_TARGET_BYTES:
                    return _to_data_url(data, "image/png")
            bg = Image.new("RGB", img.size, (255, 255, 255))
            bg.paste(img, mask=img.split()[-1])
            data = _jpeg_compress_under_target(bg, THUMB_TARGET_BYTES)
            return _to_data_url(data, "image/jpeg")
        else:
            img = src.convert("RGB")
            data = _jpeg_compress_under_target(img, THUMB_TARGET_BYTES)
            return _to_data_url(data, "image/jpeg")
    except Exception:
        try:
            data = path.read_bytes()
            mime, _ = mimetypes.guess_type(str(path))
            mime = mime or "image/png"
            return _to_data_url(data, mime)
        except Exception:
            return None


# ============================================================ Session Manager
def _turns_estimated(turns) -> bool:
    """会话累计值里是否掺着估算 token（后端没回传真实 usage 的那几轮）。

    前端据此决定统计栏要不要带"≈"标记，别把估算值当成精确值展示。
    """
    for t in turns or []:
        try:
            if (t.get("usage") or {}).get("estimated"):
                return True
        except Exception:
            continue
    return False


class SessionManager:
    def __init__(self):
        self.sessions: dict = {}

    def list_sessions(self):
        items = []
        if not USER_DIR.exists():
            return items
        for d in USER_DIR.iterdir():
            if not d.is_dir() or _is_retired(d):
                continue
            meta_file = d / "session.json"
            meta = {}
            if meta_file.exists():
                try:
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                except Exception:
                    meta = {}
            try:
                stat = d.stat()
            except OSError:
                continue
            run = TASK_RUNS.get(d.name)
            task_state = dict(meta.get("task_state") or {})
            if run is not None:
                # 内存里的运行才是真相（比如切走之后进度还在推进）
                task_state = run.state_dict()
            items.append({
                "id": d.name,
                "title": meta.get("title") or "新对话",
                "kind": meta.get("kind", "chat"),
                "created_at": meta.get("created_at", stat.st_ctime),
                "updated_at": meta.get("updated_at", stat.st_mtime),
                "message_count": meta.get("message_count", 0),
                "task_state": task_state or None,
            })
        items.sort(key=lambda x: x["updated_at"], reverse=True)
        return items

    def create(self, title="新对话", kind="chat"):
        sid = _new_session_id()
        n = 1
        while _session_dir(sid).exists():
            sid = _new_session_id() + f"-{n}"
            n += 1
        session_path = _session_dir(sid)
        session_path.mkdir(parents=True, exist_ok=True)
        (session_path / "uploads").mkdir(exist_ok=True)
        (session_path / "outputs").mkdir(exist_ok=True)
        now = time.time()
        meta = {
            "title": title,
            "kind": kind,
            "created_at": now,
            "updated_at": now,
            "message_count": 0,
            "messages": [],
            "turns": [],
            "total_prompt": 0,
            "total_completion": 0,
            "zwcad_bindings": [],
        }
        (session_path / "session.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        runner = AgentRunner(
            skills_folder=str(BASE_DIR / "skills"),
            nouns_folder=str(BASE_DIR / "nouns"),
            zwcad_bindings=[],
        )
        self.sessions[sid] = {
            "runner": runner,
            "created_at": now,
            "turns": [],
            "total_prompt": 0,
            "total_completion": 0,
            "current_tps": 0.0,
            "last_llm": None,
            "title": title,
            "kind": kind,
            "task_state": None,
            "zwcad_bindings": [],
        }
        return sid

    def get(self, sid):
        if sid in self.sessions:
            return self.sessions[sid]
        session_path = _session_dir(sid)
        if not session_path.exists():
            raise HTTPException(404, f"会话 {sid} 不存在")
        meta = {}
        meta_file = session_path / "session.json"
        if meta_file.exists():
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
            except Exception:
                meta = {}
        runner = AgentRunner(
            skills_folder=str(BASE_DIR / "skills"),
            nouns_folder=str(BASE_DIR / "nouns"),
            zwcad_bindings=normalize_zwcad_bindings(meta.get("zwcad_bindings") or [])[0] or [],
        )
        msgs = []
        for m in meta.get("messages", []):
            t = m.get("type")
            c = m.get("content", "")
            if t == "HumanMessage":
                msgs.append(HumanMessage(content=c))
            elif t == "AIMessage":
                msgs.append(AIMessage(content=c))
        runner.reset_messages(msgs)

        s = {
            "runner": runner,
            "created_at": meta.get("created_at", time.time()),
            "turns": meta.get("turns", []),
            "total_prompt": meta.get("total_prompt", 0),
            "total_completion": meta.get("total_completion", 0),
            "current_tps": 0.0,
            "last_llm": None,
            "title": meta.get("title") or "新对话",
            "kind": meta.get("kind", "chat"),
            "task_state": meta.get("task_state"),
            "zwcad_bindings": normalize_zwcad_bindings(meta.get("zwcad_bindings") or [])[0] or [],
        }
        self.sessions[sid] = s
        return s

    def get_zwcad_bindings(self, sid):
        """读会话当前绑定的 ZWCAD 文档清单（最多 3 个）。"""
        return self.get(sid).get("zwcad_bindings") or []

    def set_zwcad_bindings(self, sid, bindings):
        """写入绑定（带数量/结构校验）。返回 (清单, 错误信息)。

        前端勾选是"体验层限制"，这里才是"真正的闸门"：超限直接 400。
        """
        s = self.get(sid)
        cleaned, error = normalize_zwcad_bindings(bindings)
        if error:
            return None, error
        if zwcad_bridge is not None:
            # ZWCAD 正在运行时顺手校验：绑定必须是真开着的文档，防止脚本塞垃圾路径
            try:
                live = zwcad_bridge.discover()
            except Exception:
                live = {"running": False}
            if live.get("running"):
                known = {str(d.get("document", "")).replace("/", "\\").lower()
                         for d in (live.get("documents") or [])}
                known |= {str(d.get("name", "")).lower() for d in (live.get("documents") or [])}
                for item in cleaned:
                    key = str(item.get("document", "")).replace("/", "\\").lower()
                    if key not in known:
                        return None, f"文档 {item.get('document')!r} 当前没有在 ZWCAD 中打开"
        s["zwcad_bindings"] = cleaned
        runner = s.get("runner")
        if runner is not None:
            try:
                runner.set_zwcad_bindings(cleaned)
            except Exception as e:
                print(f"[server] 同步 runner 绑定失败: {e}")
        self.save_session(sid)
        return cleaned, ""

    def rename(self, sid, title):
        s = self.get(sid)
        s["title"] = title
        self.save_session(sid)
        return {"id": sid, "title": title}

    def delete(self, sid):
        run = TASK_RUNS.pop(sid, None)
        if run is not None:
            # 删会话 = 连这次运行一起废掉。只 request_stop() 不够：任务挂在检查点上时
            # 它会醒来抛 TaskStopped，随后 _set_task_state(meta) 又把 task_state 写回磁盘，
            # 而那条会话目录刚被 rmtree 掉 —— 于是留下一条"被复活"的挂起会话
            # （用户会看到「需要你的回答」卡片还挂在一个已删掉的对话上）。
            run.deleted = True
            try:
                run.context.request_stop()
            except Exception:
                pass
        self.sessions.pop(sid, None)
        MANAGERS.pop(sid, None)
        MANAGER_CHATS.pop(sid, None)
        drop_relay(sid)
        # 注销：删得干净就删，删不干净也一定从列表里消失（见 _retire_session_dir）
        cleaned = _retire_session_dir(sid)
        # 同步删除项目根目录 outputs/ 下的对应文件夹（如果 tools.py 等模块将产物落盘到了此处）
        top_outputs = BASE_DIR / "outputs"
        if top_outputs.exists():
            try:
                for item in top_outputs.iterdir():
                    if item.name == sid or item.name.startswith(sid + "_"):
                        if item.is_dir():
                            shutil.rmtree(item, ignore_errors=True)
                        else:
                            item.unlink(missing_ok=True)
                # 如果 outputs/ 下已无任何文件/子目录，也一并清理
                if any(top_outputs.iterdir()):
                    pass  # 还有其它会话的文件，保留
                else:
                    top_outputs.rmdir()
            except Exception as e:
                print(f"[server] 清理顶层outputs目录失败 {sid}: {e}")
        if not cleaned:
            print(f"[server] 会话 {sid} 已注销，但目录里还有文件被占用："
                  f"留了墓碑，下次启动会再清一次")
        return cleaned

    def save_session(self, sid):
        s = self.sessions.get(sid)
        if not s:
            return
        session_path = _session_dir(sid)
        if not session_path.exists():
            return
        runner = s["runner"]
        simple_messages = []
        for m in runner.messages:
            msg_type = type(m).__name__
            content = getattr(m, "content", "")
            if isinstance(content, list):
                text_parts = []
                for part in content:
                    if isinstance(part, dict):
                        if part.get("type") == "text":
                            text_parts.append(part.get("text", ""))
                        elif part.get("type") == "image_url":
                            text_parts.append("[图片]")
                content = "".join(text_parts)
            elif not isinstance(content, str):
                content = str(content)
            simple_messages.append({
                "type": msg_type,
                "content": content,
            })

        meta_file = session_path / "session.json"
        existing = {}
        if meta_file.exists():
            try:
                existing = json.loads(meta_file.read_text(encoding="utf-8"))
            except Exception:
                existing = {}
        run = TASK_RUNS.get(sid)
        existing.update({
            "title": s.get("title") or "新对话",
            "kind": s.get("kind", "chat"),
            "updated_at": time.time(),
            "messages": simple_messages,
            "turns": s.get("turns", []),
            "total_prompt": s.get("total_prompt", 0),
            "total_completion": s.get("total_completion", 0),
            "message_count": len(s.get("turns", [])),
            "task_state": run.state_dict() if run else s.get("task_state"),
            "zwcad_bindings": s.get("zwcad_bindings") or [],
        })
        meta_file.write_text(
            json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def stats_snapshot(self, sid):
        s = self.get(sid)
        total = s["total_prompt"] + s["total_completion"]
        return {
            "session_id": sid,
            "total_prompt_tokens": s["total_prompt"],
            "total_completion_tokens": s["total_completion"],
            "total_tokens": total,
            "usage_estimated": _turns_estimated(s.get("turns")),
            "turn_count": len(s["turns"]),
            "current_speed_tps": s.get("current_tps", 0.0),
            "last_llm": s.get("last_llm"),
            "turn_durations": [{"index": t["index"], "elapsed_sec": t["elapsed_sec"]} for t in s["turns"]],
        }


manager = SessionManager()


# ============================================================ 任务运行（可挂起）
#
# 一次任务运行（TaskRun）与"前端有没有在看"完全解耦：
#   - 任务在自己的线程里跑，事件全部留在 run 的缓冲里；
#   - 前端断开（切去别的对话）不伤任务，它继续跑或挂在检查点上；
#   - 前端回来时用 GET /api/task/{sid}/events 从缓冲 0 号位回放并续流。
# 全进程同时只允许 1 个未结束（挂起中）的任务，由 TASK_MAX_SUSPENDED 控制。
TASK_MAX_SUSPENDED = 1
TERMINAL_STATUSES = ("done", "failed", "stopped")


class TaskRun:
    def __init__(self, sid, task_def, session_dir, runner=None):
        self.sid = sid
        self.task_def = task_def
        self.session_dir = session_dir
        self.lock = threading.Lock()
        self.events: list = []
        self.progress: list = []
        # 同一批日志的第二份形态：{"step": 当时第几步, "text": 整行}。
        # 右栏要按步骤分节折叠，而"这条属于哪一步"只有在产生它的那一刻才知道；
        # 让前端回去解析「▶ 第 i/n 步」标记，实时视图和历史视图就会长成两副样子。
        self.log: list = []
        self.status = "running"       # running | waiting | done | failed | stopped
        self.checkpoint = None        # 待响应的检查点事件（重启页面时恢复用）
        self.artifacts: list = []
        self.error = ""
        self.created_at = time.time()
        self.finished_at = None
        self.turn_saved = False
        self.deleted = False          # 会话已被删除：此后一律不再落盘（见 manager.delete）
        self.lock_fh = None           # .task.lock 的文件句柄：拿着它才证明任务归本进程
        # 步骤条的当前状态（由任务的 plan()/step() 驱动），随 state_dict 落盘，
        # 这样进程被强杀后重启回收的历史也知道"它当时停在第几步"。
        self.flow = {"steps": [], "index": -1}
        self.cards = {}               # 参数一览卡：card_id -> {title, fields, note}
        # 右栏清单的结构化条目（预设任务流的骨架）：
        #   {"kind": "artifact", "step": 第几步, "filename", "url", "label", "size_bytes"}
        #   {"kind": "input",    "step": 第几步, "cp_id", "mode", "prompt",
        #                        "labels": {key: 中文名}, "resolved", "values", "content"}
        # 步骤归属只在事件到达那一刻由 flow（也就是 plan()/step() 这条预设流程）定死，
        # 不让前端去猜"现在第几步"：跑动中、断线回放、只读历史三条路径才会长成同一副样子。
        self.rail: list = []
        self._cp_seq = 0              # 检查点编号：checkpoint ↔ checkpoint_resolved 靠它配对
        self._open_input_item = None  # 当前待应答的表单类检查点（rail 里那条 input）
        # 命令行通道：硬编码程序的原始输出（stdout+stderr 合并、逐行）。
        # 刻意**不**进 progress —— 它可能几千行，过程流会被冲掉；只留尾部给
        # 状态快照/只读历史，全文在 event 缓冲里（前端自己控上限）。
        self.console: list = []
        self.console_meta: dict = {}   # {cmdline, cwd, label, step, step_label, state}
        self.console_total = 0         # 累计推过多少行（前端校准用）
        self.context = TaskContext(self.emit, session_dir, runner=runner, sid=sid)
        # 模型每调一次就把 token 推一次给前端（数字全部来自 response 顶层的 usage）
        self.context.on_usage = self._emit_usage

        # 服务器路径 → 占位文字（用户不需要看到落盘位置）
        self._masks = [
            (str(session_dir.resolve()), "〈本会话产物目录〉"),
            (str(session_dir), "〈本会话产物目录〉"),
            (str(USER_DIR.resolve()), "〈用户历史目录〉"),
            (str(USER_DIR), "〈用户历史目录〉"),
        ]

    # ---------------- 事件缓冲 ----------------
    def mask(self, text) -> str:
        s = str(text)
        for raw, repl in self._masks:
            if raw and raw in s:
                s = s.replace(raw, repl)
        return s

    def _note(self, text: str):
        """记一条过程日志：progress 进历史正文，log 给中间列与老会话还原用。"""
        self.progress.append(text)
        try:
            step = int(self.flow.get("index", -1))
        except (TypeError, ValueError):
            step = -1
        self.log.append({"step": step, "text": text})

    def _rail_step(self):
        """当前处在预设流程的第几步：(序号, 步骤名)。没预告过就是 (-1, "")。"""
        try:
            idx = int(self.flow.get("index", -1))
        except (TypeError, ValueError):
            idx = -1
        steps = self.flow.get("steps") or []
        return idx, (steps[idx] if 0 <= idx < len(steps) else "")

    @staticmethod
    def _form_labels(ev: dict) -> dict:
        """表单类检查点的 key→中文名，取法与 /respond 的字段白名单同源。"""
        guide = ev.get("guide") or {}
        specs = guide.get("fields") or ev.get("fields") or []
        if not specs and ev.get("mode") == "multi_guide":
            for pg in (ev.get("multi_guide") or {}).get("pages") or []:
                specs = list(specs) + ((pg.get("guide") or {}).get("fields") or [])
        return {str(f.get("key")): str(f.get("label") or f.get("key"))
                for f in specs if isinstance(f, dict) and f.get("key")}

    def _resolve_rail_input(self, cp_id, value, content):
        """把检查点的应答并回右栏那条 input（只读回看的入口就靠它）。

        认 cp_id；老前端/老事件不带 cp_id 时退回"最后一条未应答的 input"——
        同时只可能有一个检查点在等，所以这个回退是确定性的，不是猜。
        """
        item = None
        for entry in reversed(self.rail):
            if entry.get("kind") != "input" or entry.get("resolved"):
                continue
            if cp_id is None or entry.get("cp_id") == cp_id:
                item = entry
                break
        if item is None:
            item = self._open_input_item
        if item is None:
            return
        item["resolved"] = True
        item["content"] = str(content or "")
        if isinstance(value, dict):
            item["values"] = {str(k): ("" if v is None else str(v))
                              for k, v in value.items()}
        self._open_input_item = None

    def _emit_usage(self):
        """把当前累计 token 推给前端。由 TaskContext.add_usage 触发。"""
        self.emit({"type": "task_usage",
                   "usage": dict(getattr(self.context, "usage", None) or {})})

    def emit(self, ev: dict):
        etype = ev.get("type")
        try:
            if etype == "task_progress":
                ev = dict(ev)
                ev["content"] = self.mask(ev.get("content", ""))
                self._note(ev["content"])
            elif etype == "task_plan":
                # 步骤条与"历史文本"是两回事：这里只把流程写进 history 文本，
                # 前端另用 task_plan/task_step 渲染步骤条，不重复占一行聊天。
                ev = dict(ev)
                ev["steps"] = [self.mask(str(s)) for s in (ev.get("steps") or [])]
                # meta：每步的 kind / deliverable / console（右栏据此决定给不给展开控件、
                # 前端据此决定给不给命令行入口）。没有 meta 的会话留空数组即可。
                meta = []
                for m in (ev.get("meta") or []):
                    if not isinstance(m, dict):
                        continue
                    item = dict(m)
                    for k in ("name", "note", "skill"):
                        if item.get(k) is not None:
                            item[k] = self.mask(str(item[k]))
                    meta.append(item)
                ev["meta"] = meta
                self.flow = {"steps": ev["steps"], "meta": meta, "index": -1}
                if ev["steps"]:
                    self._note("📋 流程：" + " → ".join(ev["steps"]))
            elif etype == "task_step":
                ev = dict(ev)
                ev["label"] = self.mask(str(ev.get("label", "")))
                try:
                    idx = int(ev.get("index", -1))
                except (TypeError, ValueError):
                    idx = -1
                if not self.flow.get("steps") and ev["label"]:
                    self.flow = {"steps": [ev["label"]], "meta": [], "index": idx}
                else:
                    self.flow = {"steps": self.flow.get("steps") or [],
                                 "meta": self.flow.get("meta") or [], "index": idx}
                total = int(ev.get("total") or 0) or len(self.flow["steps"]) or (idx + 1)
                if ev["label"]:
                    self._note(f"▶ 第 {idx + 1}/{total} 步：{ev['label']}")
            elif etype == "task_abort":
                ev = dict(ev)
                note = self.mask(str(ev.get("content") or "已请求中止任务，将在下一步生效"))
                ev["content"] = note
                self._note("⏹ " + note)
            elif etype == "task_card":
                # 参数卡是"当前状态"而不是"历史消息"：只更新，不往 progress 里加行。
                # 这正是它要解决的问题——一问一答各刷一行，参数多了整条流被顶出屏幕。
                ev = dict(ev)
                cid = str(ev.get("id") or "params")
                ev["title"] = self.mask(str(ev.get("title") or "当前参数"))
                ev["note"] = self.mask(str(ev.get("note") or ""))
                fields = []
                for f in (ev.get("fields") or []):
                    f = dict(f or {})
                    for k in ("label", "value", "hint", "state"):
                        if f.get(k) is not None:
                            f[k] = self.mask(str(f[k]))
                    fields.append(f)
                ev["fields"] = fields
                ev["id"] = cid
                self.cards[cid] = {"id": cid, "title": ev["title"],
                                   "note": ev["note"], "fields": fields}
            elif etype == "task_artifact":
                ev = dict(ev)
                fname = self.mask(ev.get("filename", ""))
                fpath = self.session_dir / "outputs" / fname
                if fname and _safe_name(fname) and fpath.is_file():
                    # 重命名为带时间戳的唯一文件名，防止同名任务缓存污染
                    unique_name = _unique_filename(fname)
                    unique_path = self.session_dir / "outputs" / unique_name
                    try:
                        fpath.rename(unique_path)
                    except Exception:
                        unique_name = fname
                        unique_path = fpath
                    ev["filename"] = unique_name
                    ev["url"] = _download_url(self.sid, unique_name)
                    if not ev.get("size_bytes"):
                        try:
                            ev["size_bytes"] = unique_path.stat().st_size
                        except OSError:
                            pass
                    label = self.mask(ev.get("label") or "")
                    step_idx, step_label = self._rail_step()
                    # 产物属于哪一步，在这里、由预设流程定死：前端只渲染，不再推断
                    ev["step"] = step_idx
                    ev["step_label"] = step_label
                    self.rail.append({
                        "kind": "artifact", "step": step_idx, "step_label": step_label,
                        "filename": unique_name, "url": ev["url"], "label": label,
                        "size_bytes": ev.get("size_bytes"),
                    })
                    self._note(
                        f"📦 已生成产物：{unique_name}" + (f"（{label}）" if label else "")
                    )
                else:
                    msg = f"⚠️ 产物不可下载（需位于 outputs/ 目录）：{fname}"
                    self._note(msg)
                    ev = {"type": "task_progress", "kind": "problem", "content": msg}
            elif etype == "checkpoint":
                ev = dict(ev)
                ev["prompt"] = self.mask(ev.get("prompt", ""))
                step_idx, step_label = self._rail_step()
                self._cp_seq += 1
                ev["cp_id"] = self._cp_seq        # 与 checkpoint_resolved 配对的锚
                ev["step"] = step_idx             # 表单归到发起它的那一步
                ev["step_label"] = step_label
                self._note(f"⏸ 检查点：{ev['prompt']}")
                mode = ev.get("mode") or "text"
                if mode in ("form", "guide", "multi_guide"):
                    item = {
                        "kind": "input", "cp_id": self._cp_seq,
                        "step": step_idx, "step_label": step_label, "mode": mode,
                        "prompt": ev["prompt"], "labels": self._form_labels(ev),
                        "resolved": False, "values": {}, "content": "",
                    }
                    self.rail.append(item)
                    self._open_input_item = item
            elif etype == "checkpoint_resolved":
                ev = dict(ev)
                cp = self.checkpoint or {}
                ev["cp_id"] = cp.get("cp_id")
                ev["step"] = cp.get("step", -1)
                ev["step_label"] = cp.get("step_label", "")
                self._note(f"👤 用户：{ev.get('content', '')}")
            elif etype == "task_console_begin":
                ev = dict(ev)
                ev["cmdline"] = [self.mask(str(a)) for a in (ev.get("cmdline") or [])]
                ev["cwd"] = self.mask(str(ev.get("cwd") or ""))
                ev["label"] = self.mask(str(ev.get("label") or ""))
                self.console_meta = {
                    "cmdline": ev["cmdline"], "cwd": ev["cwd"], "label": ev["label"],
                    "step": ev.get("step", -1), "step_label": ev.get("step_label", ""),
                    "state": "running", "exit_code": None, "elapsed": 0,
                }
            elif etype == "task_console":
                ev = dict(ev)
                lines = [self.mask(str(ln)) for ln in (ev.get("lines") or [])]
                ev["lines"] = lines
                self.console_total += len(lines)
                ev["total"] = self.console_total
                # 缓冲只留尾部（8000 行）；事件里仍然是这一批的全部行
                self.console.extend(lines)
                if len(self.console) > 8000:
                    del self.console[: len(self.console) - 8000]
            elif etype == "task_console_end":
                ev = dict(ev)
                self.console_meta = dict(self.console_meta or {})
                self.console_meta.update({
                    "state": ("timed_out" if ev.get("timed_out")
                              else "stopped" if ev.get("stopped") else "exit"),
                    "exit_code": ev.get("exit_code"),
                    "elapsed": ev.get("elapsed", 0),
                    "total": ev.get("total", self.console_total),
                })
            elif etype == "task_data":
                ev = dict(ev)
        except Exception:
            pass

        prev_status = self.status
        with self.lock:
            if etype == "checkpoint" and self.status not in TERMINAL_STATUSES:
                self.status = "waiting"
                self.checkpoint = ev
            elif etype == "checkpoint_resolved":
                self.checkpoint = None
                self._resolve_rail_input(ev.get("cp_id"), ev.get("value"),
                                         ev.get("content", ""))
                if self.status not in TERMINAL_STATUSES:
                    self.status = "running"
            st = ev.get("status")
            if st in TERMINAL_STATUSES:
                # 终态与终态事件在同一把锁里落地，续流端不会漏掉最后一个事件
                self.status = st
                self.checkpoint = None
                self.finished_at = time.time()
            self.events.append(ev)
            new_status = self.status

        # 只在状态真的变化时落盘，别为每条进度消息读写一次 session.json
        if (new_status != prev_status
                or etype in ("task_start", "checkpoint", "checkpoint_resolved",
                             "task_plan", "task_step", "task_abort", "task_card",
                             "task_artifact", "task_data",
                             "task_console_begin", "task_console_end")
                or ev.get("status") in TERMINAL_STATUSES):
            _set_task_state(self.sid, self)

        # Manager 状态机：流程之外的第二套状态，只吃这条公开事件。
        # 喂失败不许反过来搞死任务（它只是咨询入口）。
        try:
            _manager_of(self.sid).feed(ev)
        except Exception as e:                  # noqa: BLE001
            print(f"[manager] 喂事件失败 {self.sid}: {type(e).__name__}: {e}")

    def next_index(self) -> int:
        with self.lock:
            return len(self.events)

    def _data_snapshot(self) -> dict:
        """步骤间数据快照。没有 kernel data 的老任务 / 空数据 → 空 dict。

        出错也不能把任务收尾带崩：拿不到就返回一句说明。
        """
        try:
            data = getattr(self.context, "data", None)
            snap = getattr(data, "snapshot", None)
            if callable(snap):
                return dict(snap() or {})
        except Exception as e:               # pragma: no cover
            return {"__error__": {"value": f"{type(e).__name__}: {e}", "by": "", "ts": 0}}
        return {}

    def snapshot(self, idx: int):
        """返回 (从 idx 起的事件, 当前状态, 事件总数)。"""
        with self.lock:
            return list(self.events[idx:]), self.status, len(self.events)

    @property
    def alive(self) -> bool:
        with self.lock:
            return self.status not in TERMINAL_STATUSES

    def state_dict(self):
        with self.lock:
            cp = self.checkpoint
            return {
                "status": self.status,
                "task_id": self.task_def["id"],
                "task_name": self.task_def["name"],
                "started_at": self.created_at,
                "finished_at": self.finished_at,
                "error": self.error,
                # 已请求中止但还没生效：workflow 的纯计算段抢不下来，前端拿这个
                # 显式态显示"将在下一个检查点生效"，而不是让用户以为卡死。
                "stop_requested": bool(getattr(self.context, "stop_requested", False)),
                # 步骤条：刷新页面/换标签页/重启回收都能还原"当时在第几步"。
                # meta 是每步的 kind/deliverable/console —— 右栏据此决定给不给
                # 展开控件、前端据此决定给不给命令行入口（老会话没有就留空）。
                "flow": {"steps": list(self.flow.get("steps") or []),
                         "meta": list(self.flow.get("meta") or []),
                         "index": int(self.flow.get("index", -1))},
                # 随每次 checkpoint 落盘：进程被强杀时，重启回收才不会把"任务已经
                # 烧掉的 token"记成 0（见 _reconcile_stale_task_states）
                "usage": dict(getattr(self.context, "usage", None) or {}),
                # 带进度的快照：万一进程被强杀，重启后还能把中断前的过程补记成历史
                "progress": list(self.progress)[-400:],
                "log": list(self.log)[-400:],
                # 右栏清单的骨架：步骤标题来自 flow，条目（产物 / 参数表单）带步骤序号。
                # 只读历史与实时视图共用这一份，不去解析 progress 里的散文。
                "rail": [dict(r) for r in self.rail][-400:],
                # 参数卡快照：任务结束后（甚至进程被强杀后回收的）会话也要能回看
                # "当时填的参数是什么"，那是历史记录的内容，不是聊天消息
                "cards": list(self.cards.values()),
                # 人类信号：上一句原话 + 任务侧判定的下一步动作。刷新/重放后前端要靠它
                # 把输入框恢复成同一句话——否则人只看到一个空框，不知道这一问在等什么。
                "signals": dict(getattr(self.context, "signals", None) or {}),
                # 步骤间数据（决策量）快照：只读历史里也能看到"每一步拿到了什么、产出了什么"。
                # 只留截断后的值，大对象不进 session.json（见 kernel/data.py 的 _clip）。
                "data": self._data_snapshot(),
                # 命令行：只留尾部 200 行（全文在事件流里，历史视图按需回放）。
                # 老会话没有这两个字段，前端按"没有输出"处理。
                "console": list(self.console)[-200:],
                "console_meta": dict(self.console_meta or {}),
                "checkpoint": {
                    "mode": cp.get("mode", "text"),
                    "prompt": cp.get("prompt", ""),
                    "options": cp.get("options", []),
                    "fields": cp.get("fields", []),
                } if cp else None,
            }


TASK_RUNS: dict = {}

# ============================================================ Manager（流程之外的状态机）
#
# 每个会话一台状态机，只吃 TaskRun.emit 推出来的公开事件，不读运行态对象、不认识任务名。
# 它存在的意义：用户随时能问"现在到哪一步了"，而答案不必去解析某条流程的日志。
# 咨询入口是只读的 —— 它不改任务、不发任务事件、不碰会话的 runner，所以任务在跑也能问。
MANAGERS: dict = {}
MANAGER_CHATS: dict = {}          # sid -> [{"role","content"}]，只留最近几轮
_MANAGER_LOCK = threading.Lock()


def _disk_task_state(sid: str) -> dict:
    """落盘的 task_state：进程重启后 / 别的进程跑的会话，Manager 靠它垫底。"""
    meta_file = _session_dir(sid) / "session.json"
    if not meta_file.is_file():
        return {}
    try:
        return (json.loads(meta_file.read_text(encoding="utf-8")) or {}).get("task_state") or {}
    except Exception:
        return {}


def _manager_of(sid: str) -> ManagerMachine:
    with _MANAGER_LOCK:
        m = MANAGERS.get(sid)
        if m is None:
            m = ManagerMachine()
            if sid not in TASK_RUNS:
                m.restore(_disk_task_state(sid))
            MANAGERS[sid] = m
        return m


def task_view_state(run: "TaskRun") -> dict:
    """给前端"对账"用的快照：实时视图断线后，靠它把界面拉回服务器的真相。

    为什么要有这个接口，而不是只靠 /events 的回放：SSE 半开时浏览器那头
    `reader.read()` 会永远挂着 —— 既不报错也不结束，于是前端既不重连也不自知，
    界面就冻在最后收到的那条消息上：卡片还写着「需要你响应」（其实是早已答掉的
    ④），输入框锁着「任务执行中，请等待…」，顶栏 token 0/0 —— 而服务器那边早就
    跑进 ⑤ 第 5 步、烧了 4 次调用 4.6 万 token、正挂在一个新的待答检查点上。

    与 `state_dict()`（落盘、只读历史用）刻意不同：这里回**完整的检查点事件**
    （含 cp_id / step / options / guide / multi_guide），前端要照它重画那张待答的卡；
    落盘那份只留 mode/prompt/options/fields，历史视图不需要再答它。
    """
    with run.lock:
        return {
            "sid": run.sid,
            "status": run.status,
            "alive": run.status not in TERMINAL_STATUSES,
            "task_id": run.task_def["id"],
            "task_name": run.task_def["name"],
            "flow": {"steps": list(run.flow.get("steps") or []),
                     "meta": list(run.flow.get("meta") or []),
                     "index": int(run.flow.get("index", -1))},
            "usage": dict(getattr(run.context, "usage", None) or {}),
            "stop_requested": bool(getattr(run.context, "stop_requested", False)),
            "error": run.error,
            # 事件缓冲的长度：前端拿它校准自己的 taskEventCount，
            # 断线期间漏掉的行数在这里看得见（大于已收数＝确实漏了）。
            "event_count": len(run.events),
            # 命令行：累计行数 + 这一次程序的元信息。前端据此判断"有没有输出可看、
            # 我漏了多少行"（漏了就 since=已收行数 续流）。
            "console_total": run.console_total,
            "console_meta": dict(run.console_meta or {}),
            "checkpoint": dict(run.checkpoint) if run.checkpoint else None,
        }


def _live_run(exclude_sid=None):
    """当前占用"挂起额度"的那次运行（未结束的）。"""
    for run in TASK_RUNS.values():
        if exclude_sid and run.sid == exclude_sid:
            continue
        if run.alive:
            return run
    return None


def _foreign_live_run(exclude_sid=None):
    """别的进程里还活着的任务：磁盘状态是 running/waiting 且锁被别的进程持有。

    只认锁，不认 pid —— pid 要猜、可能复用、跨机器还不通用；文件锁在进程退出时
    由操作系统释放，正好就是"那个进程还活着吗"的答案。
    """
    if not USER_DIR.exists():
        return None
    for d in sorted(USER_DIR.iterdir()):
        if not d.is_dir() or d.name == exclude_sid or _is_retired(d):
            continue
        meta_file = d / "session.json"
        if not meta_file.is_file():
            continue
        try:
            st = (json.loads(meta_file.read_text(encoding="utf-8")) or {}).get("task_state") or {}
        except Exception:
            continue
        if st.get("status") not in ("running", "waiting"):
            continue
        if _task_lock_held(d):
            return {"sid": d.name, "name": st.get("task_name") or d.name}
    return None


def _write_meta(sid: str, patch: dict):
    """只更新 session.json 里的少量字段（原子替换）。"""
    meta_file = _session_dir(sid) / "session.json"
    meta = {}
    if meta_file.is_file():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    meta.update(patch)
    tmp = meta_file.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, meta_file)
    except Exception as e:
        print(f"[server] 写入会话状态失败 {sid}: {e}")
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass


# ---------------------------------------------------------------- 任务归属锁
# 回收僵尸状态的前提是"这个进程是唯一能跑任务的人"。多开一个进程（换端口、
# 用 python -c "import server" 跑脚本、起第二个测试服务）就会把它当真：
# 别的进程里那个还挂在检查点上的活任务，会被就地写成"服务重启，任务已中断"。
# 所以我给每次任务运行上一把随进程退出自动释放的文件锁：还被人持有就别动它。
TASK_LOCK_NAME = ".task.lock"

try:
    import msvcrt as _msvcrt          # Windows
except ImportError:  # pragma: no cover
    _msvcrt = None
try:
    import fcntl as _fcntl            # POSIX
except ImportError:  # pragma: no cover
    _fcntl = None


def _acquire_task_lock(session_dir):
    """独占锁住 session_dir/.task.lock；已被别的进程持有则返回 None。

    返回的是**必须一直存活**的文件对象（关掉即释放锁），所以调用方持有它。
    """
    path = Path(session_dir) / TASK_LOCK_NAME
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(path, "a+b")
    except OSError:
        return None
    try:
        fh.seek(0)
        if _msvcrt is not None:
            _msvcrt.locking(fh.fileno(), _msvcrt.LK_NBLCK, 1)
        elif _fcntl is not None:
            _fcntl.flock(fh.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
        fh.seek(0)
        fh.write(("%s %s\n" % (os.getpid(), time.strftime("%Y-%m-%d %H:%M:%S"))).encode())
        fh.flush()
        return fh
    except OSError:
        fh.close()
        return None


def _task_lock_held(session_dir) -> bool:
    """探测：这把锁现在是不是被别的活进程拿着。"""
    fh = _acquire_task_lock(session_dir)
    if fh is None:
        return True
    fh.close()
    return False


def _release_task_lock(fh):
    if fh is None:
        return
    try:
        fh.seek(0)
        if _msvcrt is not None:
            _msvcrt.locking(fh.fileno(), _msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    try:
        fh.close()
    except OSError:
        pass


def _set_task_state(sid, run):
    # 会话已被删除：不许再把 task_state 写回磁盘。任务线程在 request_stop 之后还会
    # 走到这里一次（落 stopped 终态），而目录已经没了——_write_meta 读不到 meta 就
    # 用空字典重建，结果是一个只剩 task_state 的"僵尸会话"，界面上那个
    # 「需要你的回答」卡片就会跟着它复活。
    if getattr(run, "deleted", False):
        return
    _write_meta(sid, {"task_state": run.state_dict()})


def _reconcile_stale_task_states():
    """进程启动时：内存里已经没有 run、且**没有别的活进程持有它**的，才是僵尸。

    除了把状态收成 stopped，还把中断前的过程与已落盘产物补记成一轮历史，
    否则点进那条会话会是空白的、产物也找不回来。
    """
    if not USER_DIR.exists():
        return
    for d in USER_DIR.iterdir():
        if not d.is_dir() or _is_retired(d):
            continue
        meta_file = d / "session.json"
        if not meta_file.is_file():
            continue
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            continue
        st = meta.get("task_state") or {}
        if st.get("status") not in ("running", "waiting"):
            continue
        if _task_lock_held(d):
            # 另一个进程还在跑这条任务：它没重启，我们才是新来的那个
            print(f"[server] 会话 {d.name} 的任务由其他进程持有，跳过回收（不要动别人的状态）")
            continue

        now = time.time()
        st["status"] = "stopped"
        st["checkpoint"] = None
        st["error"] = "服务重启，任务已中断"
        st["finished_at"] = now
        meta["task_state"] = st

        try:
            artifacts = _scan_outputs(d.name)
            progress = [ln for ln in (st.get("progress") or []) if ln.strip()]
            blocks = [f"📋 任务：{st.get('task_name') or '任务'}（已中止）"]
            blocks.extend(progress)
            blocks.append("⚠️ 服务重启，这次任务没有跑完就中断了。")
            if not artifacts:
                blocks.append("（中断前没有产物落盘）")
            turns = meta.get("turns") or []
            # 用量取自最后一次随 checkpoint 落盘的快照。硬编码 0 会让"跑了 7 分钟、调了 5 次
            # 模型后被强杀"的任务在历史里谎报成没花 token。
            su = st.get("usage") or {}
            try:
                up = int(su.get("prompt", 0) or 0)
                uc = int(su.get("completion", 0) or 0)
                ucalls = int(su.get("calls", 0) or 0)
            except (TypeError, ValueError):
                up = uc = ucalls = 0
            if up or uc:
                blocks.append(f"📊 中断前本次任务已消耗 {up + uc} tokens"
                              f"（输入 {up} / 输出 {uc}，模型调用 {ucalls} 次）")
            turns.append({
                "index": len(turns) + 1,
                "ts": now,
                "elapsed_sec": round(now - float(st.get("started_at") or now)),
                "usage": {"prompt": up, "completion": uc, "total": up + uc,
                          "estimated": False, "calls": ucalls},
                "user_text": "",
                "user_attachments": [],
                "agent_text": "\n\n".join(blocks),
                "agent_downloads": artifacts,
            })
            meta["turns"] = turns
            meta["message_count"] = len(turns)
        except Exception as e:
            print(f"[server] 回收僵尸任务历史失败 {d.name}: {e}")

        meta_file.write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"[server] 会话 {d.name} 的僵尸任务状态已回收")


_purge_tombstones()          # 上次没删干净的墓碑：占着文件的进程已经退出，再清一次
_reconcile_stale_task_states()


class ChatRequest(BaseModel):
    message: str
    image_urls: list = []


class RenameRequest(BaseModel):
    title: str


class CreateSessionRequest(BaseModel):
    kind: str = "chat"


class TaskStartRequest(BaseModel):
    task_id: str


class TaskRespondRequest(BaseModel):
    text: str = ""
    # mode="form" 时前端提交整张表单：{字段key: 文本}。空着不等于 0，也不等于默认值
    # —— 交给任务的契约层去区分"没填"和"填了个怪东西"。
    fields: dict | None = None


class InputImportRequest(BaseModel):
    # 已经走既有上传通道进本会话 uploads/ 的文件名：浏览器拿不到本机绝对路径，
    # 所以"导入 input_data.py"= 先上传、再由本接口解析。
    filename: str


class ZwcadBindingsRequest(BaseModel):
    # 要绑定到本会话的 ZWCAD 文档：元素可以是文档标识字符串，也可以是
    # {document, name, full_name, index, active, entity_count} 结构
    documents: list = []


# ---------------------------------------------------------------- 访问许可 API
@app.post("/api/access")
def set_access(request: Request, body: dict):
    provided = (body or {}).get("id", "")
    if not isinstance(provided, str) or provided != ACCESS_ID:
        raise HTTPException(401, "ID 不正确")
    resp = JSONResponse({"ok": True, "message": "访问已授权"})
    resp.headers["Set-Cookie"] = (
        f"cad_agent_access={ACCESS_ID}; Path=/; Max-Age={COOKIE_TTL_SEC}; HttpOnly; SameSite=Lax"
    )
    return resp


@app.get("/api/access/check")
def check_access(request: Request):
    if _verify_access(request):
        return {"authorized": True}
    raise HTTPException(401, "未授权")


# ---------------------------------------------------------------- 目录 API
@app.get("/catalog/skills")
def catalog_skills():
    return get_catalog("skills")


@app.get("/catalog/nouns")
def catalog_nouns():
    return get_catalog("nouns")


# ---------------------------------------------------------------- LLM 设置 API
class LlmSettingsRequest(BaseModel):
    # 任意子集；缺项表示"这一项不动"。api_key 传空串 = 清空（回到不校验 key）
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    timeout: float | None = None
    stream_usage: bool | None = None
    thinking: bool | None = None


class MultiLlmRoleRequest(BaseModel):
    # 单个 multi_llm 槽位的子集；缺项不动，api_key 空串 = 清空
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None


class MultiLlmSettingsRequest(BaseModel):
    # 只传要改的槽位；缺槽位 = 该槽位不动。
    # llm1/llm2/llm3 是通用槽位，各自干什么由任务模块决定。
    llm1: MultiLlmRoleRequest | None = None
    llm2: MultiLlmRoleRequest | None = None
    llm3: MultiLlmRoleRequest | None = None


@app.get("/api/settings")
def get_settings(request: Request):
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    cfg = effective_config_masked()
    return {
        "llm": cfg,
        # 逐字段的来源（settings.json / 环境变量 / 内置默认）——设置界面要展示
        # 三级优先级，不然用户不知道自己改的值到底覆盖了哪一层
        "sources": effective_config_with_sources(),
        # 内置默认值原样下发：「恢复默认」按钮用它填表，前端不硬编码
        "defaults": dict(DEFAULTS),
    }


@app.put("/api/settings")
def put_settings(req: LlmSettingsRequest, request: Request):
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    patch = req.model_dump(exclude_none=True)
    if req.api_key is not None:
        # 显式空串也要写进去（清空 key），model_dump(exclude_none) 保留空串
        patch["api_key"] = req.api_key
    if req.stream_usage is not None:
        patch["stream_usage"] = req.stream_usage
    if req.thinking is not None:
        patch["thinking"] = req.thinking
    if "temperature" in patch:
        t = float(patch["temperature"])
        if not (0.0 <= t <= 2.0):
            raise HTTPException(400, "temperature 必须在 0 ~ 2 之间")
    if "timeout" in patch:
        t = float(patch["timeout"])
        if not (1.0 <= t <= 3600.0):
            raise HTTPException(400, "timeout 必须在 1 ~ 3600 秒之间")
    if "max_tokens" in patch and int(patch["max_tokens"]) < 0:
        raise HTTPException(400, "max_tokens 不能为负数")
    cfg = save_llm_settings(patch)
    return {"ok": True, "llm": effective_config_masked()}


class MemorySettingsRequest(BaseModel):
    # 长期记忆 embedding 端点；缺项不动，api_key 空串 = 清空
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None


@app.get("/api/settings/memory")
def get_memory_settings(request: Request):
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    return {"memory": get_memory_config_masked()}


@app.put("/api/settings/memory")
def put_memory_settings(req: MemorySettingsRequest, request: Request):
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    patch = {}
    if req.base_url is not None:
        if req.base_url and not req.base_url.startswith(("http://", "https://")):
            raise HTTPException(400, "base_url 需以 http:// 或 https:// 开头")
        patch["base_url"] = req.base_url
    if req.model is not None:
        patch["model"] = req.model
    if req.api_key is not None:
        patch["api_key"] = req.api_key
    if not patch:
        raise HTTPException(400, "至少要提供一个要修改的字段")
    cfg = save_memory_settings(patch)
    return {"ok": True, "memory": get_memory_config_masked()}


@app.post("/api/settings/models")
def list_models(request: Request, body: dict | None = None):
    """设置界面的「自动加载模型」：从表单值（或当前生效配置）拉 /models 清单。
    代理在服务端做，api_key 不暴露给浏览器网络层以外的地方，与 /test 同模式。"""
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    body = body or {}
    cur = get_llm_config()
    return list_llm_models({
        "base_url": body.get("base_url") or cur["base_url"],
        "api_key": body.get("api_key") or cur["api_key"],
    })


@app.post("/api/settings/test")
def test_settings(request: Request, body: dict | None = None):
    """用前端当前表单里的值做一次最小补全，验证连通性。"""
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    body = body or {}
    if not body:
        # 没带表单值就测当前生效配置
        return test_llm_connection(get_llm_config())
    return test_llm_connection({
        "base_url": body.get("base_url") or get_llm_config()["base_url"],
        "model": body.get("model") or get_llm_config()["model"],
        "api_key": body.get("api_key") or get_llm_config()["api_key"],
        "timeout": body.get("timeout") or 15,
    })


# ---------------------------------------------------------------- 多 LLM 设置 API
@app.get("/api/multi-llm")
def get_multi_llm(request: Request):
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    return {"multi_llm": effective_multi_llm_masked()}


@app.put("/api/multi-llm")
def put_multi_llm(req: MultiLlmSettingsRequest, request: Request):
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    patch = {}
    for role in MULTI_LLM_ROLES:
        r = getattr(req, role, None)
        if r is not None:
            patch[role] = r.model_dump(exclude_none=True)
    cfg = save_multi_llm_settings(patch)
    return {"ok": True, "multi_llm": effective_multi_llm_masked()}


@app.post("/api/multi-llm/test")
def test_multi_llm(request: Request, body: dict | None = None):
    """测某一个 multi_llm 槽位（用表单值或当前生效配置）。"""
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    body = body or {}
    role = body.get("role") or "worker"
    if role not in MULTI_LLM_ROLES:
        raise HTTPException(400, "role 必须是 " + " / ".join(MULTI_LLM_ROLES))
    cur = get_multi_llm_config().get(role, {})
    return test_multi_llm_connection(role, {
        "base_url": body.get("base_url") or cur.get("base_url") or get_llm_config()["base_url"],
        "model": body.get("model") or cur.get("model") or get_llm_config()["model"],
        "api_key": body.get("api_key") or cur.get("api_key") or get_llm_config()["api_key"],
        "timeout": body.get("timeout") or 15,
    })


# ---------------------------------------------------------------- 任务 API
@app.get("/api/tasks")
def list_tasks(request: Request):
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    out = []
    for t in registry.TASKS.values():
        out.append({
            "id": t["id"],
            "name": t["name"],
            "description": t.get("description", ""),
            "skill": t.get("skill", ""),
            # 变体：同一任务的不同工具链/会话目录组合（前端可据此合并成一条 + 角标）
            "variant": t.get("variant", ""),
            "variant_of": t.get("variant_of", ""),
            "workdir": t.get("workdir", ""),
        })
    return {"tasks": out}


def _finish_task(run, status, error, t_start):
    """任务收尾：落一轮会话记录 + 推终态事件（无论成功/失败/中止）。"""
    sid = run.sid
    task_def = run.task_def
    artifacts = _scan_outputs(sid)
    run.artifacts = artifacts
    run.error = error or ""

    progress_text = "\n".join(run.progress) if run.progress else "（无进度输出）"
    tail = {"done": "🎉 任务完成",
            "stopped": "⏹ 任务已中止",
            "failed": f"❌ {error}"}[status]
    head = f"📋 任务：{task_def['name']}"
    if status == "failed":
        head += "（失败）"
    elif status == "stopped":
        head += "（已中止）"

    try:
        s = manager.get(sid)
        # 任务轮的 token 来自 TaskContext.add_usage（framework/llm_node.py 在每次模型
        # 调用后累计）。这里必须如实透出：统计栏写 0 就是让后端花了钱、前端装作没花。
        task_usage = dict(getattr(run.context, "usage", None) or {})
        usage = {
            "prompt": int(task_usage.get("prompt", 0) or 0),
            "completion": int(task_usage.get("completion", 0) or 0),
            "total": int(task_usage.get("prompt", 0) or 0) + int(task_usage.get("completion", 0) or 0),
            "estimated": False,
            "calls": int(task_usage.get("calls", 0) or 0),
        }
        s["total_prompt"] += usage["prompt"]
        s["total_completion"] += usage["completion"]
        s["turns"].append({
            "index": len(s["turns"]) + 1,
            "ts": time.time(),
            "elapsed_sec": round(time.time() - t_start, 2),
            "usage": usage,
            "user_text": "",
            "user_attachments": [],
            "agent_text": f"{head}\n\n{progress_text}\n\n{tail}",
            "agent_downloads": artifacts,
        })
        manager.save_session(sid)
    except Exception as e:
        print(f"[server] 保存任务会话记录失败 {sid}: {e}")

    ev = {
        "type": "task_done" if status == "done" else "task_error",
        "status": status,
        "artifacts": artifacts,
    }
    if error:
        ev["content"] = error
    run.emit(ev)
    # 终态已经落盘，锁这时候才放：放着不放，别的进程会一直以为这条任务还活着
    _release_task_lock(run.lock_fh)
    run.lock_fh = None


def _drive_task(run):
    """任务线程。它不属于任何 HTTP 连接：前端断开也照跑、照等检查点。"""
    bind_session_for_thread(run.session_dir)
    # 变体绑定：同一任务的不同变体（工具链 / 会话目录不同）靠这四个值区分。
    # 步骤工厂与步骤代码都从这里取，**不读全局量** —— 否则两个变体一起跑就串。
    tdef = run.task_def
    run.context.task_dir = tdef.get("pkg_dir") or None
    run.context.variant = tdef.get("variant") or ""
    run.context.tool_dir = tdef.get("tool_dir") or None
    run.context.workdir = tdef.get("workdir") or ""
    if run.context.workdir:
        run.context.workdir_path = run.session_dir / run.context.workdir
    # 绑 ZWCAD 文档：任务里的实时视图（plate 的 make_live_view）找活动图纸。
    # 对话线程在 turn 里绑（见 /api/session/{sid}/message），任务线程在这里绑——
    # 两条线各自绑定，互不串。关键：用户在任务开跑之后才绑文档很常见（先看任务
    # 跑起来再去绑），所以不能只在开跑那一刻读一次——给 context 挂一个"活读取器"，
    # 每次推送都重新读会话当前的绑定，中途绑定下一次推送就生效。
    try:
        _s = manager.get(run.sid)
        bind_zwcad_bindings_for_thread(_s.get("zwcad_bindings") or [])
        run.context.get_zwcad_bindings = (
            lambda: (manager.get(run.sid) or {}).get("zwcad_bindings") or [])
    except Exception:
        pass
    t_start = time.time()
    status, error = "done", ""
    try:
        run.task_def["run"](run.context)
    except TaskStopped as e:
        status, error = "stopped", str(e) or "任务已被中止"
    except Exception as e:
        status, error = "failed", f"{type(e).__name__}: {e}"
    finally:
        _finish_task(run, status, error, t_start)


@app.post("/api/task/{sid}/start")
def start_task(sid: str, req: TaskStartRequest, request: Request):
    """启动任务：会话改名为"任务：{名}"，标记 kind=task，后台线程开跑。

    返回 JSON（不再是 SSE）。事件流请另外连 GET /api/task/{sid}/events，
    这样切去别的对话不会影响任务，回来还能续上。
    """
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")

    task_def = registry.TASKS.get(req.task_id)
    if not task_def:
        raise HTTPException(404, f"任务 {req.task_id} 不存在")

    old = TASK_RUNS.get(sid)
    if old is not None and old.alive:
        raise HTTPException(409, "本会话已有未结束的任务")

    occupier = _live_run(exclude_sid=sid)
    if occupier is not None:
        raise HTTPException(
            409,
            f"任务「{occupier.task_def['name']}」（会话 {occupier.sid}）尚未结束，"
            f"最多只允许 {TASK_MAX_SUSPENDED} 个挂起任务",
        )
    # 额度是本进程的内存计数，另一个进程看不见。再扫一遍磁盘：状态还挂在
    # running/waiting、且文件锁被别的活进程拿着的，就是在真的跑任务 —— 否则
    # "同时只允许 1 个挂起任务" 这个约定会被第二个进程直接绕过去。
    foreign = _foreign_live_run(exclude_sid=sid)
    if foreign is not None:
        raise HTTPException(
            409,
            f"任务「{foreign['name']}」（会话 {foreign['sid']}）正由另一个进程运行，"
            f"最多只允许 {TASK_MAX_SUSPENDED} 个挂起任务",
        )

    s = manager.get(sid)
    s["title"] = f"任务：{task_def['name']}"
    s["kind"] = "task"
    try:
        manager.save_session(sid)
    except Exception as e:
        print(f"[server] 更新任务会话标题失败: {e}")

    run = TaskRun(sid, task_def, _session_dir(sid), runner=s.get("runner"))
    # 选任务/开跑这一刻就把**会话工作目录**建好（空目录）：第一步只往里铺工具链，
    # 不由任务自己"顺便建目录"（见 docs/15 §4）。失败不拦：build_env 里还会 ensure 一次。
    _wd_name = str(task_def.get("workdir") or "").strip()
    if _wd_name:
        try:
            (run.session_dir / _wd_name).mkdir(parents=True, exist_ok=True)
        except Exception as e:                  # noqa: BLE001 建不出来不该挡住任务
            print(f"[server] 预建工作目录失败 {_wd_name}: {type(e).__name__}: {e}")
    # 先上锁再登记：锁拿不到说明这个会话的任务还归别的进程，此时既不能覆盖它，
    # 也不该在 TASK_RUNS 里留一个半路抢来的 run。
    lock = _acquire_task_lock(run.session_dir)
    if lock is None:
        raise HTTPException(409, "该会话的任务正由另一个进程持有，请先在那边结束或中止")
    run.lock_fh = lock
    TASK_RUNS[sid] = run
    run.emit({"type": "task_start", "task_id": task_def["id"], "name": task_def["name"]})
    threading.Thread(target=_drive_task, args=(run,), daemon=True).start()
    return {"ok": True, "session_id": sid, "status": run.status}


@app.get("/api/task/{sid}/events")
async def task_events(sid: str, request: Request, since: int = 0):
    """回放 + 续流某次任务运行的事件（断线、切走、刷新页面都能靠它接回来）。"""
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    run = TASK_RUNS.get(sid)
    if run is None:
        raise HTTPException(404, "该会话没有可连接的任务运行")

    async def stream():
        idx = max(0, int(since or 0))
        idle = 0.0
        while True:
            batch, status, total = run.snapshot(idx)
            for ev in batch:
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
            idx += len(batch)
            if batch:
                idle = 0.0
            else:
                idle += 0.35
                if idle >= 15.0:
                    idle = 0.0
                    yield ": ping\n\n"     # 保活，同时不污染 data 解析
            if status in TERMINAL_STATUSES and idx >= total:
                break
            await asyncio.sleep(0.35)
        yield f"data: {json.dumps({'type': 'task_stream_end', 'status': run.status}, ensure_ascii=False)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream")


@app.get("/api/task/{sid}/state")
def task_state_view(sid: str, request: Request):
    """这一次运行的当前真相（状态、待答检查点、token）。断线的实时视图靠它纠偏。

    只在进程里查（TASK_RUNS）：没有运行记录就 404，让前端明确知道
    "这次运行已经不在内存里了"，别拿一份旧快照当现状。
    """
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    run = TASK_RUNS.get(sid)
    if run is None:
        raise HTTPException(404, "该会话没有可查询的任务运行（可能已结束或服务已重启）")
    return task_view_state(run)


@app.get("/api/task/{sid}/console")
def task_console_view(sid: str, request: Request, since: int = 0):
    """命令行的原文快照（时间线：前端打开面板/断线重连时补一次）。

    为什么单独给一个接口，而不是全靠 `/events` 回放：
      · 终端可以在任务跑到一半才打开，这时它需要"从现在往回看最新 N 行"，
        而不是把几千条事件重放一遍；
      · 只读历史（任务已结束、进程已重启）没有内存事件缓冲，但 `task_state`
        里有尾部 200 行 —— 这条路径让历史会话也能回看输出。
    """
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    run = TASK_RUNS.get(sid)
    if run is not None:
        with run.lock:
            lines = list(run.console)
            return {
                "lines": lines,
                "total": run.console_total,
                "since": max(0, run.console_total - len(lines)),
                "meta": dict(run.console_meta or {}),
                "status": run.status,
                "live": run.status not in TERMINAL_STATUSES,
            }
    # 任务已不在内存：退回落盘快照（尾部 200 行）
    try:
        st = (manager.get(sid) or {}).get("task_state") or {}
    except Exception:
        st = {}
    lines = list(st.get("console") or [])
    return {
        "lines": lines,
        "total": len(lines),
        "since": 0,
        "meta": dict(st.get("console_meta") or {}),
        "status": st.get("status") or "",
        "live": False,
    }


@app.post("/api/task/{sid}/respond")
def respond_task(sid: str, req: TaskRespondRequest, request: Request):
    """应答检查点。任务没人在看时也能应答（这正是"挂起后回来继续"的路径）。"""
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    run = TASK_RUNS.get(sid)
    if run is None or not run.alive:
        raise HTTPException(409, "该会话没有等待中的任务（可能已结束或服务已重启）")
    if run.status != "waiting":
        raise HTTPException(409, "任务正在执行中，当前没有待应答的检查点")

    # 修复：调用正确的方法名 resolve_checkpoint，并适配参数
    # 对于 text 模式，value 和 content 都使用用户输入的文本
    # 对于 choice 模式，前端应传递选项的 value，这里做兼容处理
    user_text = req.text.strip()
    checkpoint_ev = run.checkpoint or {}
    mode = checkpoint_ev.get("mode", "text")

    if mode in ("form", "guide", "multi_guide"):
        # 一次收完整张表单（guide 是带说明文字/配图/文件选择器的同型表单，
        # multi_guide 是 8 页合一的多页指引表单，字段散在各页里）：
        # 只挂起一个检查点。键按表单里的字段白名单收，
        # 白名单之外的键不静默采纳也不静默丢，原样回给调用方（那是客户端 bug，
        # 但"悄悄丢掉用户填的某个字段"是更糟的 bug）。
        guide_ev = checkpoint_ev.get("guide") or {}
        specs = guide_ev.get("fields") or checkpoint_ev.get("fields") or []
        if not specs and mode == "multi_guide":
            for pg in (checkpoint_ev.get("multi_guide") or {}).get("pages") or []:
                specs = specs + ((pg.get("guide") or {}).get("fields") or [])
        labels = {str(f.get("key")): str(f.get("label") or f.get("key"))
                  for f in specs if f.get("key")}
        raw = req.fields if isinstance(req.fields, dict) else {}
        values = {}
        for k, v in raw.items():
            if str(k) in labels:
                values[str(k)] = "" if v is None else str(v)
        ignored = [str(k) for k in raw if str(k) not in labels]
        parts = [f"{labels[k]} {values[k].strip()}" for k in labels
                 if k in values and values[k].strip()]
        run.context.resolve_checkpoint(value=values, content=" · ".join(parts) or "全部使用默认值")
        return {"ok": True, "status": run.status, "ignored_keys": ignored}

    if mode == "choice":
        # choice 模式下，尝试将用户输入匹配到 options 的 value
        options = checkpoint_ev.get("options", [])
        matched_value = user_text
        for opt in options:
            if opt.get("label") == user_text or opt.get("value") == user_text:
                matched_value = opt.get("value", user_text)
                break
        run.context.resolve_checkpoint(value=matched_value, content=user_text)
    else:
        # text 模式下，value 和 content 相同
        run.context.resolve_checkpoint(value=user_text, content=user_text)

    return {"ok": True, "status": run.status}


def _read_text_tolerant(path: Path) -> str:
    """读用户编辑的 .py：Windows 记事本另存常常是 GBK/BOM，别因为编码报"语法错误"。"""
    data = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gbk", "cp936"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _task_workdir(sid: str):
    """本会话里任务的工作目录。

    目录名归任务自己定（框架只认 `<名字>_work` 这条约定，且要有 input_data.py），这样框架
    不必知道有哪几个任务、也不必点名任何任务：把某个任务的目录名写死进来，
    等于把它的目录结构钉进框架里。
    """
    sd = _session_dir(sid)
    if not sd.is_dir():
        return None
    cands = [d for d in sd.iterdir()
             if d.is_dir() and d.name.endswith("_work") and (d / "input_data.py").is_file()]
    return max(cands, key=lambda d: d.stat().st_mtime) if cands else None


def _task_form_module(run):
    """正在跑的那个任务自带的参数表单模块。

    表单、契约与 input_data.py 的解析端住在**任务自己的目录**里：任务在注册表条目里用
    `form_module` 声明模块名，框架按声明去取——不 import 任何具体任务的名字，也不猜模块名。
    没声明 form_module 的任务就没有「导入 input_data.py」这条路（409 会说清楚）。
    为什么不能写死 `from tasks.<某个任务> import ...`：那会让所有带表单的任务被同一套
    解析端解释。规矩见 `docs/09-new-task.md`（任务包自足）与
    `tests/test_layering.py::test_framework_does_not_import_task_packages`。
    """
    name = str((run.task_def or {}).get("form_module") or "")
    if not name:
        return None
    try:
        mod = importlib.import_module(name)
    except Exception:
        return None
    if not (hasattr(mod, "parse_input_data") and hasattr(mod, "import_report")):
        return None
    return mod


def _task_input_base(sid: str, form) -> dict:
    """这份表单当前的基底值：本会话工作目录里的 input_data.py，没有就用任务自带的。"""
    wd = _task_workdir(sid)
    if wd is not None:
        try:
            vals, _ = form.parse_input_data(_read_text_tolerant(wd / "input_data.py"),
                                            "input_data.py")
            return vals
        except Exception:
            pass
    loader = getattr(form, "load_base", None)
    if loader is None:
        return {}
    try:
        return loader()
    except Exception:
        return {}


@app.post("/api/task/{sid}/import_input_data")
def import_input_data(sid: str, req: InputImportRequest, request: Request):
    """把用户上传的一份 input_data.py 解析成「表单字段 → 可填值」，实时填进参数表单。

    为什么解析在后端：这份文件的语法（`7685 + 2100`、19 键 side_girder 字典、
    带注释的元组表）由**正在跑的那个任务自己那一套**认法解析（它 form_module 里的
    parse_input_data 与契约写法）；在前端另写一套 JS 解析器就是第二套真值，
    迟早两边认得不一样。框架不自己认，也不去 import 某个指定任务的模块。

    解析结果做两件事：① 回给前端填表（用户能看到、还能再改）；
    ② 整份值暂存在 run.context.pending_import，等表单提交后由 collect_values
    取走当这一轮的输入基底 —— 文件里那些表单上没有的键（task_names 之类）
    只有这样才留得住。
    """
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    run = TASK_RUNS.get(sid)
    if run is None or not run.alive:
        raise HTTPException(409, "该会话没有等待中的任务（可能已结束或服务已重启）")
    mode = (run.checkpoint or {}).get("mode", "")
    if mode not in ("form", "guide", "multi_guide"):
        raise HTTPException(409, "当前这一步不是参数表单，导入 input_data.py 只在填参数时可用")
    form = _task_form_module(run)
    if form is None:
        raise HTTPException(409, "这个任务没有自己的参数表单（注册表条目里没有 form_module）："
                                 "导入 input_data.py 只对自带参数表单的任务可用")

    name = Path(str(req.filename or "")).name
    if not _safe_name(name) or Path(name).suffix.lower() != ".py":
        raise HTTPException(400, "请先在表单里选择一份 .py 文件（会先上传到本会话）")
    src = _session_dir(sid) / "uploads" / name
    if not src.is_file():
        raise HTTPException(404, f"uploads/{name} 不存在：上传没成功或文件名被改过")

    try:
        parsed, notes = form.parse_input_data(_read_text_tolerant(src), name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:                       # 解析端任何意外都要变成人话
        raise HTTPException(400, f"读不出 {name}：{type(e).__name__}: {e}")

    wd = _task_workdir(sid)
    search_dirs = [_session_dir(sid) / "uploads"] + ([wd] if wd else [])
    values, extra_notes = form.import_report(parsed, _task_input_base(sid, form),
                                             search_dirs=search_dirs)
    notes = notes + extra_notes
    run.context.pending_import = parsed
    run.context.pending_import_name = name
    run.emit({"type": "task_progress", "kind": "note",
              "content": f"已解析 {name}：{len(values)} 个字段回填到表单"
                         f"（船号 {parsed.get('ship_no') or '未知'}）"})
    for n in notes[:15]:
        run.emit({"type": "task_progress", "kind": "note", "content": "   " + n})
    if len(notes) > 15:
        run.emit({"type": "task_progress", "kind": "note",
                  "content": f"   …另有 {len(notes) - 15} 条说明"})
    return {"ok": True, "filename": name, "filled": len(values), "values": values,
            "notes": notes, "ship_no": str(parsed.get("ship_no", ""))}


@app.post("/api/task/{sid}/stop")
def stop_task(sid: str, request: Request):
    """中止任务，释放那一个挂起额度。

    纯计算阶段抢不下来，中止会在下一个检查点（或任务自然结束）时生效。
    """
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    run = TASK_RUNS.get(sid)
    if run is None:
        raise HTTPException(404, "该会话没有任务运行记录")
    if not run.alive:
        return {"ok": True, "status": run.status}
    run.context.request_stop()
    # 用结构化事件而不是普通进度行：这个状态需要被还原（刷新页面、另一个标签页、
    # 事件回放都要知道"中止已经点过了，别再站在门口看"）。
    where = "下一个检查点" if run.status == "waiting" else "下一步"
    run.emit({"type": "task_abort",
              "content": f"已请求中止任务：将在{where}生效（正在计算的话会先算完）。",
              "effective_at": where})
    return {"ok": True, "status": run.status, "effective_at": where}


# ---------------------------------------------------------------- 会话管理 API
@app.post("/api/session")
def create_session(request: Request, body: CreateSessionRequest = None):
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    kind = "chat"
    if body and body.kind in ("chat", "task"):
        kind = body.kind
    sid = manager.create(kind=kind)
    return {"session_id": sid}


@app.get("/api/sessions")
def list_sessions(request: Request):
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    items = manager.list_sessions()
    occupier = _live_run()
    suspended = None
    if occupier is not None:
        title = next((i["title"] for i in items if i["id"] == occupier.sid), None)
        suspended = {
            "session_id": occupier.sid,
            "title": title or f"任务：{occupier.task_def['name']}",
            "task_name": occupier.task_def["name"],
            "status": occupier.status,
        }
    else:
        # 别的进程持有也算占额度，否则两个窗口各自都以为自己是唯一的那个
        foreign = _foreign_live_run()
        if foreign is not None:
            title = next((i["title"] for i in items if i["id"] == foreign["sid"]), None)
            suspended = {
                "session_id": foreign["sid"],
                "title": title or f"任务：{foreign['name']}",
                "task_name": foreign["name"],
                "status": "running",
                "other_process": True,
            }
    return {
        "sessions": items,
        "suspended_task": suspended,
        "max_suspended": TASK_MAX_SUSPENDED,
    }


@app.get("/api/session/{sid}")
def get_session(sid: str, request: Request):
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    s = manager.get(sid)
    run = TASK_RUNS.get(sid)
    return {
        "id": sid,
        "title": s.get("title", "新对话"),
        "kind": s.get("kind", "chat"),
        "turns": s.get("turns", []),
        "total_prompt_tokens": s.get("total_prompt", 0),
        "total_completion_tokens": s.get("total_completion", 0),
        "usage_estimated": _turns_estimated(s.get("turns")),
        "task_state": run.state_dict() if run is not None else s.get("task_state"),
        "task_live": run.alive if run is not None else False,
        "task_event_count": run.next_index() if run is not None else 0,
        "zwcad_bindings": s.get("zwcad_bindings") or [],
        "zwcad_max_bind": MAX_ZWCAD_BINDINGS,
    }


@app.patch("/api/session/{sid}")
def rename_session(sid: str, req: RenameRequest, request: Request):
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    title = (req.title or "").strip()
    if not title:
        raise HTTPException(400, "标题不能为空")
    if len(title) > 80:
        title = title[:80]
    return manager.rename(sid, title)


@app.delete("/api/session/{sid}")
def delete_session(sid: str, request: Request):
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    cleaned = manager.delete(sid)
    return {"ok": True, "cleaned": bool(cleaned)}


@app.get("/api/stats/{sid}")
def get_stats(sid: str, request: Request):
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    return manager.stats_snapshot(sid)


# ---------------------------------------------------------------- 上传 / 文件访问
ALLOWED_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".dxf", ".txt", ".csv",
                ".py", ".igs", ".iges"}


@app.post("/api/upload/{sid}")
async def upload_file(sid: str, request: Request, file: UploadFile):
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    manager.get(sid)

    filename = file.filename or "unnamed"
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXTS:
        raise HTTPException(400, f"不支持的文件类型：{ext}。允许：{', '.join(sorted(ALLOWED_EXTS))}")

    safe_name = Path(filename).name
    if not _safe_name(safe_name):
        raise HTTPException(400, "非法文件名")

    uploads = _session_dir(sid) / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    dest = uploads / safe_name
    # 分块读：超过上限立刻掐掉，不在内存里堆完整文件
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_UPLOAD_BYTES:
            raise HTTPException(
                413, f"文件超过 {MAX_UPLOAD_BYTES // (1024 * 1024)}MB 上限，请压缩后再传")
        chunks.append(chunk)
    content = b"".join(chunks)
    dest.write_bytes(content)

    preview_data_url = None
    mime, _ = mimetypes.guess_type(str(dest))
    if mime and mime.startswith("image/"):
        preview_data_url = _make_thumbnail_data_url(dest)

    return {
        "ok": True,
        "filename": safe_name,
        "path": str(dest),
        "size_bytes": len(content),
        "preview_data_url": preview_data_url,
    }


@app.get("/api/uploads/{sid}")
def list_uploads(sid: str, request: Request):
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    manager.get(sid)
    uploads = _session_dir(sid) / "uploads"
    files = []
    if uploads.exists():
        for f in sorted(uploads.iterdir()):
            if f.is_file():
                files.append({
                    "filename": f.name,
                    "path": str(f),
                    "size_bytes": f.stat().st_size,
                })
    return {"count": len(files), "files": files}


@app.get("/file/{sid}/{filename}")
def download_upload(sid: str, filename: str, request: Request):
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    if not _safe_name(sid) or not _safe_name(filename):
        raise HTTPException(400, "非法路径")
    file_path = _session_dir(sid) / "uploads" / filename
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(404, "文件不存在")
    media_type, _ = mimetypes.guess_type(str(file_path))
    # Content-Disposition 交给 FileResponse(filename=...) 生成：
    # 手动拼接头会让中文文件名在 latin-1 头编码时炸成 500。
    return FileResponse(
        file_path,
        media_type=media_type or "application/octet-stream",
        filename=filename,
    )


@app.get("/download/{sid}/{filename}")
def download_output(sid: str, filename: str, request: Request):
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    if not _safe_name(sid) or not _safe_name(filename):
        raise HTTPException(400, "非法路径")
    file_path = _session_dir(sid) / "outputs" / filename
    if not file_path.exists():
        raise HTTPException(404, "文件不存在")
    media_type, _ = mimetypes.guess_type(str(file_path))
    return FileResponse(
        file_path,
        media_type=media_type or "application/octet-stream",
        filename=filename,
    )


@app.get("/preview/{sid}/{filename}")
def preview_output(sid: str, filename: str, request: Request):
    """内联预览会话产物（不带 attachment）：HTML 在浏览器里直接渲染、图片直接显示。
    文件卡片的「打开」按钮走这里；「下载」走 /download（强制保存）。"""
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    if not _safe_name(sid) or not _safe_name(filename):
        raise HTTPException(400, "非法路径")
    file_path = _session_dir(sid) / "outputs" / filename
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(404, "文件不存在")
    media_type, _ = mimetypes.guess_type(str(file_path))
    return FileResponse(
        file_path,
        media_type=media_type or "application/octet-stream",
        # 不传 filename= → Content-Disposition 为 inline，浏览器内联呈现
    )


@app.get("/guide_img/{sid}/{name}")
def guide_image(sid: str, name: str, request: Request):
    """指引配图：任务把原图放进 outputs/guide_img/，前端用本路由引用。
    子目录不进 /download 的产物清单，避免说明图混进交付物。"""
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    if not _safe_name(sid) or not _safe_name(name):
        raise HTTPException(400, "非法路径")
    file_path = _session_dir(sid) / "outputs" / "guide_img" / name
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(404, "图片不存在")
    media_type, _ = mimetypes.guess_type(str(file_path))
    return FileResponse(file_path, media_type=media_type or "image/png")


# ---------------------------------------------------------------- ZWCAD 实时联动 API
def _zwcad_live() -> dict:
    """发现用户手动打开的 ZWCAD 文档。只读探测，不会改动任何图纸。"""
    if zwcad_bridge is None:
        return {
            "status": "error", "code": "dependency", "running": False, "documents": [],
            "count": 0, "max_bind": MAX_ZWCAD_BINDINGS,
            "error": "ZWCAD 联动模块导入失败，实时联动已停用。",
            "hint": _ZWCAD_IMPORT_ERROR or "请 pip install pywin32 与 mcp 后重启服务。",
            "link": {"mode": "none", "note": _ZWCAD_IMPORT_ERROR},
        }
    try:
        payload = dict(mcp_tools.discover_documents() if mcp_tools is not None
                       else zwcad_bridge.discover())
    except Exception as e:
        payload = {"status": "error", "code": "bridge_error", "running": False,
                   "documents": [], "count": 0,
                   "error": f"ZWCAD 探测失败：{type(e).__name__}: {e}"}
    payload.setdefault("documents", [])
    payload.setdefault("running", False)
    payload["max_bind"] = MAX_ZWCAD_BINDINGS
    payload["count"] = len(payload["documents"])
    try:
        payload["link"] = mcp_tools.zwcad_diagnostic() if mcp_tools is not None else \
            {"mode": "bridge", "note": _ZWCAD_IMPORT_ERROR}
    except Exception as e:
        payload["link"] = {"mode": "bridge", "note": str(e)}
    return payload


@app.get("/api/zwcad/documents")
def zwcad_documents(request: Request):
    """列出 ZWCAD 里打开的文档，供前端“ZWCAD 链接”面板勾选（最多绑 3 个）。"""
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    # 同步 def：Starlette 会把它丢进线程池，COM 探测不会阻塞事件循环
    return _zwcad_live()

@app.get("/api/zwcad/selection")
def zwcad_selection(request: Request):
    """读用户当前在 ZWCAD 里选中的图元（只读，供 task 引用选区用）。"""
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    if zwcad_bridge is None:
        return {"ok": False, "handles": [], "error": "ZWCAD 联动模块未加载"}
    try:
        result = zwcad_bridge.get_selection()
    except Exception as e:
        return {"ok": False, "handles": [], "error": f"{type(e).__name__}: {e}"}
    if result.get("status") == "error":
        return {"ok": False, "handles": [], "error": result.get("message", "")}
    entities = result.get("entities", [])
    handles = [e["handle"] for e in entities if e.get("handle")]
    return {"ok": True, "handles": handles, "entities": entities,
            "document": result.get("document", "")}


@app.get("/api/session/{sid}/zwcad_bindings")
def zwcad_bindings_get(sid: str, request: Request):
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    bindings = manager.get_zwcad_bindings(sid)
    return {
        "session_id": sid,
        "bindings": bindings,
        "count": len(bindings),
        "max_bind": MAX_ZWCAD_BINDINGS,
        "linked": bool(bindings),
    }


@app.post("/api/session/{sid}/zwcad_bindings")
def zwcad_bindings_set(sid: str, req: ZwcadBindingsRequest, request: Request):
    """把勾选的文档绑定到当前会话。空数组=解除全部绑定；超过 3 个直接 400。"""
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    cleaned, error = manager.set_zwcad_bindings(sid, req.documents)
    if error:
        raise HTTPException(400, error)
    return {
        "ok": True,
        "session_id": sid,
        "bindings": cleaned,
        "count": len(cleaned),
        "max_bind": MAX_ZWCAD_BINDINGS,
        "linked": bool(cleaned),
    }


# ---------------------------------------------------------------- 对话 API
class ManagerChatRequest(BaseModel):
    message: str


@app.get("/api/manager/{sid}/state")
def manager_state(sid: str, request: Request):
    """Manager 状态机快照：前端面板画阶段条用，也给"现在到哪一步了"一个权威答案。"""
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    if not _session_dir(sid).exists():
        raise HTTPException(404, f"会话 {sid} 不存在")
    snap = _manager_of(sid).snapshot()
    snap["relay"] = relay_of(sid).snapshot()
    return snap


def _post_relay(sid: str, note: str):
    """把 Manager 拆出来的转述放进信箱。返回 (收下了吗, 给用户看的那句)。"""
    note = str(note or "").strip()
    if not note:
        return False, "这次没写出要转述的内容，请再说一句。"
    inbox = relay_of(sid)
    if not inbox.active:
        return False, ("现在不在迭代循环里，这句话送不进去；"
                       "等作业 Agent 进入迭代再告诉我。")
    inbox.post(note)
    return True, (f"已转达给作业 Agent：{note}\n"
                  "它会在下一轮提示词注入前收到，收到后回你一句。")


@app.post("/api/manager/{sid}/chat")
async def manager_chat(sid: str, req: ManagerChatRequest, request: Request):
    """问 Manager 一句。流式，事件与 /api/chat/{sid} 同名（同一套读法）。

    与对话链路刻意不同的一点：**任务在跑也照答** —— Manager 不碰会话的 runner，
    它只看状态机快照。用户要的正是"任务卡着的时候我还能问一句"。
    """
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    if not _session_dir(sid).exists():
        raise HTTPException(404, f"会话 {sid} 不存在")
    question = (req.message or "").strip()
    if not question:
        raise HTTPException(400, "消息不能为空")

    snapshot = _manager_of(sid).snapshot()
    snapshot["relay"] = relay_of(sid).snapshot()
    history = list(MANAGER_CHATS.get(sid) or [])

    async def event_stream():
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue()

        def on_event(ev: dict):
            loop.call_soon_threadsafe(q.put_nowait, ev)

        def worker():
            answer = ""
            shown = ""                          # 用户真正看到的那句（转述会被换成回执）

            def push(ev: dict):
                nonlocal shown
                if ev.get("type") == "final_answer":
                    note, _plain = split_relay(ev.get("content") or "")
                    if note is not None:
                        ok, msg = _post_relay(sid, note)
                        ev = dict(ev, content=msg, relay={"ok": ok, "note": note})
                    shown = ev.get("content") or ""
                on_event(ev)

            try:
                answer = manager_answer(question, snapshot, history, push)
            except Exception as e:              # noqa: BLE001 咨询入口不许抛给前端
                on_event({"type": "error",
                          "content": f"Manager 暂时答不上来（{type(e).__name__}）"})
            finally:
                loop.call_soon_threadsafe(q.put_nowait, {"type": "__done__"})
            if shown or answer:
                with _MANAGER_LOCK:
                    turns = MANAGER_CHATS.setdefault(sid, [])
                    turns.extend([{"role": "user", "content": question},
                                  {"role": "assistant", "content": shown or answer}])
                    del turns[:-16]

        fut = loop.run_in_executor(None, worker)
        while True:
            ev = await q.get()
            if ev.get("type") == "__done__":
                break
            yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        await fut

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.post("/api/chat/{sid}/stop")
def stop_chat(sid: str, request: Request):
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")
    s = manager.get(sid)
    runner = s["runner"]
    runner.stop()
    return {"ok": True, "message": "已请求停止"}


@app.post("/api/chat/{sid}")
async def chat(sid: str, req: ChatRequest, request: Request):
    if not _verify_access(request):
        raise HTTPException(401, "请先输入准许 ID")

    s = manager.get(sid)
    runner = s["runner"]

    run = TASK_RUNS.get(sid)
    if run is not None and run.alive:
        # 同一个 runner 不能同时被任务和对话使用
        raise HTTPException(409, "该会话的任务还未结束，不能同时对话；如需聊天请先中止任务。")

    if s.get("kind") == "task":
        # 任务记录是只读的：参数与成果可查可下载，但不在这里接着聊。
        # 只在界面上禁用等于没禁用（脚本照样能打进来的 runner），所以服务端也挡。
        raise HTTPException(409, "任务记录为只读：参数与成果可查看下载，想继续改请新建任务。")

    if not req.message.strip():
        raise HTTPException(400, "消息不能为空")

    set_current_session(_session_dir(sid))
    bind_session_for_thread(_session_dir(sid))
    # 绑定按线程走：这一轮的 zwcad_* 工具只会承认本会话勾选的文档
    zwcad_bindings = s.get("zwcad_bindings") or []
    bind_zwcad_bindings_for_thread(zwcad_bindings)
    try:
        runner.set_zwcad_bindings(zwcad_bindings)
    except Exception:
        pass

    user_attachments = []
    for path_str in (req.image_urls or []):
        try:
            p = Path(path_str)
            name = p.name
            data_url = _make_thumbnail_data_url(p)
            is_image = bool(data_url)
            user_attachments.append({
                "name": name,
                "data_url": data_url,
                "download_url": f"/file/{quote(sid)}/{quote(name)}" if is_image else None,
                "is_image": is_image,
            })
        except Exception:
            pass

    async def event_stream():
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue()

        def on_event(ev: dict):
            loop.call_soon_threadsafe(q.put_nowait, ev)

        def worker():
            # 执行器线程会被复用：进线程先绑好本会话目录，避免写进别的会话
            bind_session_for_thread(_session_dir(sid))
            bind_zwcad_bindings_for_thread(s.get("zwcad_bindings") or [])
            try:
                runner.run_turn(req.message, image_urls=req.image_urls or [], on_event=on_event)
            except Exception as e:
                q.put_nowait({"type": "error", "content": str(e)})
            finally:
                loop.call_soon_threadsafe(q.put_nowait, {"type": "__done__"})

        t_start = time.time()
        turn_index = len(s["turns"]) + 1
        fut = loop.run_in_executor(None, worker)

        turn_prompt = 0
        turn_completion = 0
        turn_estimated = False
        # 逐次 LLM 调用的累计值（对话执行器附在 llm_speed 事件上），作为 final_answer 缺位时的兜底
        stream_prompt = 0
        stream_completion = 0
        stream_estimated = False
        # 缓存命中：取最后一次 LLM 调用（生成最终回答、上下文最全那次）的缓存数据。
        # cached_tokens 是"这次 prompt 里有多少从缓存复用"，命中率 = cached / prompt。
        # 不能用整轮累计 prompt 去算——那把每轮重复送的历史都算进去了，会低估命中率。
        turn_cached = 0
        turn_cache_prompt = 0
        turn_agent_text = ""
        turn_downloads = []
        turn_elapsed = 0.0
        was_stopped = False

        while True:
            ev = await q.get()
            etype = ev.get("type")

            if etype == "final_answer":
                turn_agent_text = ev.get("content", "") or ""
                turn_downloads = ev.get("downloads", []) or []
                turn_elapsed = ev.get("elapsed_sec", 0.0)
                for d in turn_downloads:
                    if d.get("filename"):
                        d["url"] = _download_url(sid, d["filename"])

            if etype == "stopped":
                was_stopped = True
                su = ev.get("usage") or {}
                stop_prompt = int(su.get("prompt", 0) or 0)
                stop_completion = int(su.get("completion", 0) or 0)
                if stop_prompt or stop_completion:
                    # 被中止的这一轮不落 turns，但模型确实已经烧掉了 token，计入会话总量
                    s["total_prompt"] += stop_prompt
                    s["total_completion"] += stop_completion
                    try:
                        manager.save_session(sid)
                    except Exception as e:
                        print(f"[server] 保存会话失败: {e}")
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                continue

            if etype == "__done__":
                if was_stopped:
                    break
                elapsed = time.time() - t_start
                if turn_prompt or turn_completion:
                    prompt, completion = turn_prompt, turn_completion
                    estimated = turn_estimated
                else:
                    prompt, completion, estimated = stream_prompt, stream_completion, stream_estimated
                usage = {
                    "prompt": prompt,
                    "completion": completion,
                    "total": prompt + completion,
                    "estimated": estimated,
                    # 缓存命中（最后一次 LLM 调用）：命中率 = cached / cache_prompt
                    "cached_tokens": turn_cached,
                    "cache_prompt_tokens": turn_cache_prompt,
                }
                s["turns"].append({
                    "index": turn_index,
                    "ts": time.time(),
                    "elapsed_sec": round(elapsed, 2),
                    "usage": usage,
                    "user_text": req.message,
                    "user_attachments": user_attachments,
                    "agent_text": turn_agent_text,
                    "agent_downloads": turn_downloads,
                })
                # 先更新总量再推 turn_stats：否则前端立刻拉的 /api/stats 可能读到落盘前的旧值
                s["total_prompt"] += prompt
                s["total_completion"] += completion
                try:
                    manager.save_session(sid)
                except Exception as e:
                    print(f"[server] 保存会话失败: {e}")
                yield f"data: {json.dumps({'type': 'turn_stats', 'elapsed_sec': round(elapsed, 2), 'usage': usage}, ensure_ascii=False)}\n\n"
                break

            if etype == "llm_speed":
                s["current_tps"] = ev.get("tps", 0.0)
                s["last_llm"] = {
                    "tps": ev.get("tps", 0.0),
                    "output_tokens": ev.get("output_tokens", 0),
                    "prompt_tokens": ev.get("prompt_tokens", 0),
                    "gen_sec": ev.get("gen_sec", 0.0),
                    "estimated": ev.get("estimated", False),
                    "prompt_estimated": ev.get("prompt_estimated", False),
                    "output_estimated": ev.get("output_estimated", False),
                    "ts": time.time(),
                }
                stream_prompt = int(ev.get("turn_prompt_tokens", 0) or 0) or stream_prompt
                stream_completion = int(ev.get("turn_output_tokens", 0) or 0) or stream_completion
                stream_estimated = bool(ev.get("turn_estimated", ev.get("estimated", False)))
                # 缓存命中按整轮累加：所有 LLM 调用的 cache_read 求和 / 整轮 prompt。
                # 不能只取最后一次——最终回答那次 cache_read 常为 0，会恒显 0%。
                turn_cached += int(ev.get("cached_tokens", 0) or 0)
                turn_cache_prompt += int(ev.get("prompt_tokens", 0) or 0)

            # final_answer 的 usage 已经是整轮累计值，这里不能再叠加 tool_result，
            # 否则同一次调用的 token 会被重复计数。
            if etype == "final_answer":
                ev_usage = ev.get("usage") or {}
                turn_prompt += int(ev_usage.get("prompt", 0) or 0)
                turn_completion += int(ev_usage.get("completion", 0) or 0)
                turn_estimated |= bool(ev_usage.get("estimated", False))

            if etype == "final_answer" and ev.get("downloads"):
                fixed = []
                for d in ev["downloads"]:
                    if d.get("filename"):
                        d["url"] = _download_url(sid, d["filename"])
                    fixed.append(d)
                ev["downloads"] = fixed

            yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"

        await fut

    return StreamingResponse(event_stream(), media_type="text/event-stream")


# ---------------------------------------------------------------- 静态页面
@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html", headers=NO_CACHE_HEADERS)


@app.get("/app.js")
def app_js():
    return FileResponse(
        STATIC_DIR / "app.js",
        media_type="application/javascript; charset=utf-8",
        headers=NO_CACHE_HEADERS,
    )


@app.get("/style.css")
def style_css():
    return FileResponse(
        STATIC_DIR / "style.css",
        media_type="text/css; charset=utf-8",
        headers=NO_CACHE_HEADERS,
    )


@app.get("/markdown.js")
def markdown_js():
    return FileResponse(
        STATIC_DIR / "markdown.js",
        media_type="application/javascript; charset=utf-8",
        headers=NO_CACHE_HEADERS,
    )


# 品牌图标：static/icons/ 里的矢量资产一条条挂出来（这个应用不整目录 mount static，
# 免得会话产物被当成静态文件读走）。前端只写文件名，换 logo 只动这几个文件。
@app.get("/umi-logo-orbit-refined.svg")
def logo_svg():
    return FileResponse(
        STATIC_DIR / "icons" / "umi-logo-orbit-refined.svg",
        media_type="image/svg+xml",
        headers=NO_CACHE_HEADERS,
    )


@app.get("/umi-logo-orbit-refined.png")
def logo_png():
    return FileResponse(
        STATIC_DIR / "icons" / "umi-logo-orbit-refined.png",
        media_type="image/png",
        headers=NO_CACHE_HEADERS,
    )


@app.get("/umi-logo-orbit-gray.svg")
def logo_gray_svg():
    return FileResponse(
        STATIC_DIR / "icons" / "umi-logo-orbit-gray.svg",
        media_type="image/svg+xml",
        headers=NO_CACHE_HEADERS,
    )


@app.get("/umi-logo-still-gray.svg")
def logo_still_gray_svg():
    return FileResponse(
        STATIC_DIR / "icons" / "umi-logo-still-gray.svg",
        media_type="image/svg+xml",
        headers=NO_CACHE_HEADERS,
    )


# ============================================================ 外部 agent 接入层
# 单独成 `agent_api.py`：/api/agent/*，两把 token（只读 / 可操作），没配 token 整层关闭。
# 挂不上不影响 GUI 照常跑 —— 这一层是加法，不是骨架（写操作还走回自己的 /api/*）。
try:
    from agent_api import mount_agent_api
    mount_agent_api(app)
except Exception as _agent_api_err:                            # noqa: BLE001
    print(f"[server] 外部 agent 接口未挂载：{type(_agent_api_err).__name__}: {_agent_api_err}")
