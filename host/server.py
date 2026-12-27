"""UMI Work V3 GUI 主端口 FastAPI：认证、会话、chat SSE、task 控制与历史回放、Manager、设置与静态页。

主端口不挂载 `/mcp` 或 `/api/agent/*`（外部 agent 只走独立端口的 agent_server）。
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import mimetypes
import os
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import Body, Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from langchain_core.messages import messages_to_dict  # noqa: F401  (供外部兼容导入)
from pydantic import BaseModel, Field
from starlette.middleware.gzip import GZipMiddleware

from host import config_store, interpreters, llm_config
from host.auth import LEGACY_COOKIE, SESSION_COOKIE, AuthManager, UserContext
from host.paths import STATIC_DIR, inside_task_package, resolve_under
from host.services import (AppServices, ConflictError, NotFoundError, ServiceError,
                           chat_turns_with_presented)
from host.session_store import TaskEventLog

try:
    from PIL import Image
    HAS_PILLOW = True
except ImportError:  # pragma: no cover
    Image = None
    HAS_PILLOW = False

mimetypes.add_type("application/dxf", ".dxf")

NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}
SSE_HEADERS = {**NO_CACHE_HEADERS, "Connection": "keep-alive", "X-Accel-Buffering": "no"}
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
THUMB_TARGET_BYTES = 200 * 1024
ALLOWED_UPLOAD_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".dxf", ".txt", ".csv",
    ".py", ".igs", ".iges", ".json", ".yaml", ".yml", ".md",
}
ASSET_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp"}
ZWCAD_MAX_BIND = 3


def _safe_name(name: str) -> bool:
    s = str(name or "")
    return bool(s) and s not in (".", "..") and ".." not in s and "/" not in s and "\\" not in s


def _resize(img, max_side):
    w, h = img.size
    if max(w, h) <= max_side:
        return img
    scale = max_side / max(w, h)
    return img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)


def _to_data_url(data: bytes, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _jpeg_under_target(img, target_bytes: int) -> bytes:
    best = None
    for max_side, q in ((1600, 82), (1600, 70), (1280, 60), (1024, 60), (800, 70), (640, 65), (480, 55), (360, 65)):
        buf = io.BytesIO()
        _resize(img, max_side).save(buf, format="JPEG", quality=q, optimize=True)
        data = buf.getvalue()
        if best is None or len(data) < len(best):
            best = data
        if len(data) <= target_bytes:
            return data
    return best


def _thumbnail_data_url(path: Path) -> str | None:
    if not path.exists() or not path.is_file():
        return None
    if not HAS_PILLOW:
        try:
            mime, _ = mimetypes.guess_type(str(path))
            if mime and mime.startswith("image/"):
                return _to_data_url(path.read_bytes(), mime)
        except Exception:
            pass
        return None
    try:
        src = Image.open(path)
        src.load()
    except Exception:
        return None
    try:
        has_alpha = src.mode in ("RGBA", "LA") or (src.mode == "P" and "transparency" in src.info)
        if has_alpha:
            img = src.convert("RGBA")
            for max_side in (1600, 1280, 1024, 800, 640, 480, 360):
                buf = io.BytesIO()
                _resize(img, max_side).save(buf, format="PNG", optimize=True)
                data = buf.getvalue()
                if len(data) <= THUMB_TARGET_BYTES:
                    return _to_data_url(data, "image/png")
            bg = Image.new("RGB", img.size, (255, 255, 255))
            bg.paste(img, mask=img.split()[-1])
            return _to_data_url(_jpeg_under_target(bg, THUMB_TARGET_BYTES), "image/jpeg")
        return _to_data_url(_jpeg_under_target(src.convert("RGB"), THUMB_TARGET_BYTES), "image/jpeg")
    except Exception:
        return None


def _sse_line(ev: dict) -> str:
    return f"data: {json.dumps(ev, ensure_ascii=False, default=str)}\n\n"


# ---------------- 请求模型 ----------------
class ChatRequest(BaseModel):
    message: str = ""
    image_urls: list[str] = Field(default_factory=list)


class RenameRequest(BaseModel):
    title: str = ""


class TaskStartRequest(BaseModel):
    task_id: str = ""
    variant: str = ""


class TaskRespondRequest(BaseModel):
    text: str = ""
    fields: dict | None = None
    value: Any = None
    use_defaults: bool = False


class InputImportRequest(BaseModel):
    filename: str = ""


class HandoffRequest(BaseModel):
    source_sid: str = ""
    files: list[str] | None = None
    preset: str | None = None


class RelayCancelRequest(BaseModel):
    relay_id: str = ""


class ZwcadBindingsRequest(BaseModel):
    documents: list = Field(default_factory=list)


class ManagerChatRequest(BaseModel):
    message: str = ""


class LlmSettingsRequest(BaseModel):
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    timeout: float | None = None
    stream_usage: bool | None = None
    thinking: bool | None = None


class MemorySettingsRequest(BaseModel):
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None


class MultiLlmRoleRequest(BaseModel):
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None


class MultiLlmSettingsRequest(BaseModel):
    llm1: MultiLlmRoleRequest | None = None
    llm2: MultiLlmRoleRequest | None = None
    llm3: MultiLlmRoleRequest | None = None


def create_app(services: AppServices | None = None,
               auth_manager: AuthManager | None = None) -> FastAPI:
    services = services or AppServices()
    auth = auth_manager or getattr(services, "auth", None) or AuthManager()
    services.auth = auth

    app = FastAPI(title="UMI Work Web", version="3.0")
    app.add_middleware(GZipMiddleware, minimum_size=512)

    # ---------------- 守卫与工具 ----------------
    def require_user(request: Request) -> UserContext:
        return auth.require_user(request)

    def require_admin(request: Request) -> UserContext:
        return auth.require_admin(request)

    def check_owner(sid: str, user: UserContext) -> tuple[str, Path, dict]:
        kind, d = services.store.find_dir(str(sid or ""))
        if not kind or d is None:
            raise HTTPException(404, "会话不存在")
        meta = services.store.read_meta(kind, sid)
        owner = str(meta.get("owner") or "admin")
        if not user.is_admin and owner != user.username:
            raise HTTPException(404, "会话不存在")
        return kind, Path(d), meta

    def check_chat(sid: str, user: UserContext) -> tuple[Path, dict]:
        kind, d, meta = check_owner(sid, user)
        if kind != "chat":
            raise HTTPException(409, "该接口只适用于对话（chat）会话，任务会话请用任务接口")
        return d, meta

    def task_call(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ConflictError as e:
            raise HTTPException(409, str(e))
        except NotFoundError as e:
            raise HTTPException(404, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))

    def static_file(path: Path, media_type: str | None = None):
        if not path.is_file():
            raise HTTPException(404, "静态文件不存在")
        return FileResponse(path, media_type=media_type, headers=NO_CACHE_HEADERS)

    # ---------------- 认证 ----------------
    @app.post("/api/auth/login")
    def auth_login(request: Request, body: dict = Body(default_factory=dict)):
        username = str((body or {}).get("username") or "").strip()
        password = str((body or {}).get("password") or "")
        hit = auth.login(username, password)
        if not hit:
            raise HTTPException(401, "用户名或密码不正确")
        token, user_ctx = hit
        resp = JSONResponse({"ok": True, "user": {"username": user_ctx.username, "role": user_ctx.role}})
        resp.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax", max_age=7 * 24 * 3600)
        return resp

    @app.post("/api/auth/logout")
    def auth_logout(request: Request):
        token = request.cookies.get(SESSION_COOKIE, "")
        if not token:
            h = str(request.headers.get("Authorization") or "")
            if h.lower().startswith("bearer "):
                token = h[7:].strip()
        if token:
            auth.logout(token)
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(SESSION_COOKIE)
        resp.delete_cookie(LEGACY_COOKIE)
        return resp

    @app.get("/api/auth/me")
    def auth_me(request: Request):
        u = auth.user_from_request(request)
        return {"user": ({"username": u.username, "role": u.role} if u else None)}

    @app.post("/api/access")
    def legacy_access(request: Request, body: dict = Body(default_factory=dict)):
        hit = auth.legacy_login(str((body or {}).get("id") or ""))
        if not hit:
            raise HTTPException(401, "ID 不正确")
        token, _u = hit
        resp = JSONResponse({"ok": True, "message": "访问已授权"})
        resp.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax", max_age=7 * 24 * 3600)
        resp.set_cookie(LEGACY_COOKIE, auth.legacy_access_id(), httponly=True,
                        samesite="lax", max_age=7 * 24 * 3600)
        return resp

    @app.get("/api/access/check")
    def access_check(request: Request):
        u = auth.require_user(request)
        return {"authorized": True, "username": u.username, "role": u.role}

    # ---------------- 设置（仅 admin） ----------------
    @app.get("/api/settings")
    def get_settings(user: UserContext = Depends(require_admin)):
        return {"llm": llm_config.effective_config_masked(),
                "sources": llm_config.effective_config_with_sources(),
                "defaults": dict(llm_config.DEFAULTS)}

    @app.put("/api/settings")
    def put_settings(req: LlmSettingsRequest, user: UserContext = Depends(require_admin)):
        patch = req.model_dump(exclude_none=True)
        if "temperature" in patch and not (0.0 <= float(patch["temperature"]) <= 2.0):
            raise HTTPException(400, "temperature 必须在 0 ~ 2 之间")
        if "timeout" in patch and not (1.0 <= float(patch["timeout"]) <= 3600.0):
            raise HTTPException(400, "timeout 必须在 1 ~ 3600 秒之间")
        if "max_tokens" in patch and int(patch["max_tokens"]) < 0:
            raise HTTPException(400, "max_tokens 不能为负数")
        llm_config.save_llm_settings(patch)
        return {"ok": True, "llm": llm_config.effective_config_masked()}

    @app.get("/api/settings/memory")
    def get_memory(user: UserContext = Depends(require_admin)):
        return {"memory": llm_config.get_memory_config_masked()}

    @app.put("/api/settings/memory")
    def put_memory(req: MemorySettingsRequest, user: UserContext = Depends(require_admin)):
        patch = req.model_dump(exclude_none=True)
        if patch.get("base_url") and not str(patch["base_url"]).startswith(("http://", "https://")):
            raise HTTPException(400, "base_url 需以 http:// 或 https:// 开头")
        if not patch:
            raise HTTPException(400, "至少要提供一个要修改的字段")
        llm_config.save_memory_settings(patch)
        return {"ok": True, "memory": llm_config.get_memory_config_masked()}

    @app.post("/api/settings/models")
    def settings_models(user: UserContext = Depends(require_admin), body: dict | None = Body(default=None)):
        body = body or {}
        cur = llm_config.get_llm_config()
        return llm_config.list_llm_models({
            "base_url": body.get("base_url") or cur["base_url"],
            "api_key": body.get("api_key") or cur["api_key"],
        })

    @app.post("/api/settings/test")
    def settings_test(user: UserContext = Depends(require_admin), body: dict | None = Body(default=None)):
        body = body or {}
        cur = llm_config.get_llm_config()
        return llm_config.test_llm_connection({
            "base_url": body.get("base_url") or cur["base_url"],
            "model": body.get("model") or cur["model"],
            "api_key": body.get("api_key") or cur["api_key"],
            "timeout": body.get("timeout") or 15,
        })

    @app.get("/api/multi-llm")
    def get_multi(user: UserContext = Depends(require_admin)):
        return {"multi_llm": llm_config.effective_multi_llm_masked()}

    @app.put("/api/multi-llm")
    def put_multi(req: MultiLlmSettingsRequest, user: UserContext = Depends(require_admin)):
        patch = {role: getattr(req, role).model_dump(exclude_none=True)
                 for role in llm_config.MULTI_LLM_ROLES if getattr(req, role) is not None}
        llm_config.save_multi_llm_settings(patch)
        return {"ok": True, "multi_llm": llm_config.effective_multi_llm_masked()}

    @app.post("/api/multi-llm/test")
    def test_multi(user: UserContext = Depends(require_admin), body: dict | None = Body(default=None)):
        body = body or {}
        role = str(body.get("role") or "llm1").strip().lower()
        if role not in llm_config.MULTI_LLM_ROLES:
            raise HTTPException(400, "role 必须是 " + " / ".join(llm_config.MULTI_LLM_ROLES))
        cur = llm_config.get_multi_llm_config().get(role, {})
        main = llm_config.get_llm_config()
        return llm_config.test_multi_llm_connection(role, {
            "base_url": body.get("base_url") or cur.get("base_url") or main["base_url"],
            "model": body.get("model") or cur.get("model") or main["model"],
            "api_key": body.get("api_key") or cur.get("api_key") or main["api_key"],
        })

    def _interpreters_payload() -> dict:
        state = interpreters.state()
        return {
            "ok": True,
            "default_python_slot": interpreters.default_slot_name(),
            "pythons": interpreters.slots(),
            "state": state,
            "candidates": state.get("candidates") or [],
        }

    @app.get("/api/settings/interpreters")
    def get_interpreters(user: UserContext = Depends(require_admin)):
        return _interpreters_payload()

    @app.put("/api/settings/interpreters")
    def put_interpreters(user: UserContext = Depends(require_admin), body: dict = Body(default_factory=dict)):
        body = body or {}
        if "pythons" in body and body["pythons"] is not None:
            if not isinstance(body["pythons"], dict):
                raise HTTPException(400, "pythons 必须是 {槽位名: 路径} 字典")
            clean = {str(k).strip(): str(v or "").strip() for k, v in body["pythons"].items() if str(k).strip()}
            config_store.write_section("pythons", clean)
        if body.get("default_python_slot") is not None:
            slot = str(body["default_python_slot"]).strip()
            if not slot or "/" in slot or "\\" in slot:
                raise HTTPException(400, "default_python_slot 必须是合法槽位名")
            config_store.write_section("default_python_slot", slot)
        return _interpreters_payload()

    @app.post("/api/settings/interpreters/probe")
    def probe_interpreter(user: UserContext = Depends(require_admin), body: dict = Body(default_factory=dict)):
        path = str((body or {}).get("path") or "").strip()
        if not path:
            raise HTTPException(400, "请提供 python 可执行文件路径")
        try:
            return interpreters.probe(path, name=str((body or {}).get("name") or ""))
        except ValueError as e:
            return {"ok": False, "error": str(e), "path": path}

    # ---------------- 目录 ----------------
    @app.get("/catalog/skills")
    def catalog_skills(user: UserContext = Depends(require_user)):
        from chat.tools import get_catalog
        return [{"name": x.get("name", ""), "description": x.get("description", ""), "id": x.get("id", "")}
                for x in get_catalog("skills")]

    @app.get("/catalog/nouns")
    def catalog_nouns(user: UserContext = Depends(require_user)):
        from chat.tools import get_catalog
        return [{"name": x.get("name", ""), "description": x.get("description", ""), "id": x.get("id", "")}
                for x in get_catalog("nouns")]

    # ---------------- 会话 CRUD 与统计 ----------------
    @app.post("/api/session")
    def create_session(user: UserContext = Depends(require_user), body: dict | None = Body(default=None)):
        kind = str((body or {}).get("kind") or "chat")
        if kind == "task":
            meta = services.create_task_session(owner=user.username)
        elif kind == "chat":
            meta = services.create_chat_session(owner=user.username)
        else:
            raise HTTPException(400, "kind 只能是 chat 或 task")
        return {"session_id": meta["session_id"]}

    @app.get("/api/sessions")
    def list_sessions(user: UserContext = Depends(require_user)):
        rows = services.store.list_sessions(
            None, owner=None if user.is_admin else user.username,
            include_all=user.is_admin, limit=500)
        items = []
        for r in rows:
            sid, kind = r["sid"], r["kind"]
            meta = services.store.read_meta(kind, sid)
            turns = meta.get("turns") or []
            run = services.runs.get(sid)
            tstate = run.state_dict() if (kind == "task" and run is not None) else (meta.get("task_state") if kind == "task" else None)
            items.append({
                "id": sid, "sid": sid, "title": meta.get("title") or r.get("title") or "",
                "kind": kind, "created_at": meta.get("created_at") or 0,
                "updated_at": meta.get("updated_at") or 0,
                "message_count": len(turns) if kind == "chat" else 0,
                "owner": meta.get("owner") or "admin", "task_state": tstate,
                "task_id": meta.get("task_id") or "", "variant": meta.get("variant") or "",
                "status": (run.status if run is not None else (tstate or {}).get("status", "")) if kind == "task" else "chat",
            })
        suspended = None
        for run in list(services.runs.values()):
            if run.alive:
                suspended = {"session_id": run.sid,
                             "title": run.task_def.get("name") and f"任务：{run.task_def['name']}" or run.sid,
                             "task_name": run.task_def.get("name") or "",
                             "status": run.status}
                break
        return {"sessions": items, "suspended_task": suspended,
                "max_suspended": services.max_suspended()}

    @app.get("/api/session/{sid}")
    def get_session(sid: str, user: UserContext = Depends(require_user)):
        kind, d, meta = check_owner(sid, user)
        if kind == "chat":
            chat_events = services.chat_event_log(sid).read_all()
            meta = services.store.read_meta("chat", sid) or meta
            turns = chat_turns_with_presented(meta.get("turns") or [], chat_events)
            return {
                "id": sid, "title": meta.get("title") or "新对话", "kind": "chat",
                "turns": turns,
                "events": chat_events,
                "inflight_turn": meta.get("inflight_turn"),
                "chat_running": services.is_chat_turning(sid),
                "total_prompt_tokens": int(meta.get("total_prompt") or 0),
                "total_completion_tokens": int(meta.get("total_completion") or 0),
                "usage_estimated": bool(meta.get("usage_estimated", False)),
                "zwcad_bindings": meta.get("zwcad_bindings") or [],
                "zwcad_max_bind": ZWCAD_MAX_BIND,
                "owner": meta.get("owner") or "admin",
            }
        run = services.runs.get(sid)
        if run is not None:
            events = run.all_events()
        else:
            events = TaskEventLog(d).read_all()
        task_state = run.state_dict() if run is not None else (meta.get("task_state") or {})
        return {
            "id": sid, "title": meta.get("title") or "任务", "kind": "task",
            "task_id": meta.get("task_id") or "", "variant": meta.get("variant") or "",
            "task_state": task_state, "task_live": bool(run is not None and run.alive),
            "events": events, "task_event_count": len(events),
            "lineage": meta.get("lineage") or [], "handoff_files": meta.get("handoff_files") or [],
            "owner": meta.get("owner") or "admin",
        }

    @app.patch("/api/session/{sid}")
    def rename_session(sid: str, req: RenameRequest, user: UserContext = Depends(require_user)):
        kind, _d, _m = check_owner(sid, user)
        title = (req.title or "").strip()
        if not title:
            raise HTTPException(400, "标题不能为空")
        services.store.update_meta(kind, sid, title=title[:80])
        return {"ok": True, "id": sid, "title": title[:80]}

    @app.delete("/api/session/{sid}")
    def delete_session(sid: str, user: UserContext = Depends(require_user)):
        check_owner(sid, user)
        _ok, cleaned = services.delete_session(sid)
        return {"ok": True, "cleaned": bool(cleaned)}

    @app.get("/api/stats/{sid}")
    def get_stats(sid: str, user: UserContext = Depends(require_user)):
        kind, _d, meta = check_owner(sid, user)
        turns = meta.get("turns") or []
        tp = int(meta.get("total_prompt") or 0)
        tc = int(meta.get("total_completion") or 0)
        if kind == "task":
            st = services.get_task_state(sid).get("usage") or {}
            tp, tc = int(st.get("prompt") or 0), int(st.get("completion") or 0)
        # chat 顶栏四项是"最近一次调用"的单次口径；task 的同一口径由 state.usage.last_* 给
        last_llm = services.chat_last_llm(sid, meta) if kind == "chat" else None
        return {
            "session_id": sid, "total_prompt_tokens": tp, "total_completion_tokens": tc,
            "total_tokens": tp + tc, "usage_estimated": bool(meta.get("usage_estimated", False)),
            "turn_count": len(turns), "current_speed_tps": float((last_llm or {}).get("tps") or 0.0),
            "last_llm": last_llm,
            "turn_durations": [{"index": t.get("index"), "elapsed_sec": t.get("elapsed_sec")} for t in turns],
        }

    # ---------------- 上传与文件 ----------------
    @app.post("/api/upload/{sid}")
    async def upload_file(sid: str, file: UploadFile = File(...), user: UserContext = Depends(require_user)):
        _kind, d, _meta = check_owner(sid, user)
        raw_name = file.filename or "unnamed"
        ext = Path(raw_name).suffix.lower()
        if ext not in ALLOWED_UPLOAD_EXTS:
            raise HTTPException(400, f"不支持的文件类型：{ext}。允许：{', '.join(sorted(ALLOWED_UPLOAD_EXTS))}")
        safe_name = Path(raw_name).name
        if not _safe_name(safe_name):
            raise HTTPException(400, "非法文件名")
        uploads = d / "uploads"
        uploads.mkdir(parents=True, exist_ok=True)
        chunks, total = [], 0
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_UPLOAD_BYTES:
                raise HTTPException(413, f"文件超过 {MAX_UPLOAD_BYTES // (1024 * 1024)}MB 上限")
            chunks.append(chunk)
        content = b"".join(chunks)
        dst = uploads / safe_name
        tmp = uploads / (safe_name + ".upload.tmp")
        tmp.write_bytes(content)
        os.replace(tmp, dst)
        mime, _ = mimetypes.guess_type(str(dst))
        preview = _thumbnail_data_url(dst) if (mime and mime.startswith("image/")) else None
        return {"ok": True, "filename": safe_name, "path": str(dst),
                "size_bytes": len(content), "preview_data_url": preview}

    @app.get("/api/uploads/{sid}")
    def list_uploads(sid: str, user: UserContext = Depends(require_user)):
        _kind, d, _meta = check_owner(sid, user)
        files = []
        uploads = d / "uploads"
        if uploads.is_dir():
            for f in sorted(uploads.iterdir()):
                if f.is_file() and not f.name.endswith(".tmp"):
                    files.append({"filename": f.name, "size_bytes": f.stat().st_size,
                                  "path": f"/file/{sid}/{quote(f.name)}"})
        return {"count": len(files), "files": files}

    def _session_file(sid: str, filename: str, subdir: str, user: UserContext) -> Path:
        if not _safe_name(filename):
            raise HTTPException(400, "非法文件名")
        _kind, d, _meta = check_owner(sid, user)
        root = (d / subdir).resolve()
        target = (root / filename).resolve()
        if target.parent != root or not target.is_file():
            raise HTTPException(404, "文件不存在")
        return target

    @app.get("/file/{sid}/{filename}")
    def download_upload(sid: str, filename: str, user: UserContext = Depends(require_user)):
        p = _session_file(sid, filename, "uploads", user)
        mt, _ = mimetypes.guess_type(str(p))
        return FileResponse(p, media_type=mt or "application/octet-stream", filename=filename)

    @app.get("/download/{sid}/{filename}")
    def download_output(sid: str, filename: str, user: UserContext = Depends(require_user)):
        p = _session_file(sid, filename, "outputs", user)
        mt, _ = mimetypes.guess_type(str(p))
        return FileResponse(p, media_type=mt or "application/octet-stream", filename=filename)

    @app.get("/preview/{sid}/{filename}")
    def preview_output(sid: str, filename: str, user: UserContext = Depends(require_user)):
        p = _session_file(sid, filename, "outputs", user)
        mt, _ = mimetypes.guess_type(str(p))
        return FileResponse(p, media_type=mt or "application/octet-stream")

    @app.get("/guide_img/{sid}/{name}")
    def guide_image(sid: str, name: str, user: UserContext = Depends(require_user)):
        _kind, d, _meta = check_owner(sid, user)
        if not _safe_name(name):
            raise HTTPException(400, "非法文件名")
        p = (d / "outputs" / "guide_img" / name).resolve()
        root = (d / "outputs" / "guide_img").resolve()
        if p.parent != root or not p.is_file():
            raise HTTPException(404, "图片不存在")
        mt, _ = mimetypes.guess_type(str(p))
        return FileResponse(p, media_type=mt or "image/png")

    @app.get("/api/task-assets/{task_id}/{relpath:path}")
    def task_asset(task_id: str, relpath: str, user: UserContext = Depends(require_user)):
        if Path(relpath).suffix.lower() not in ASSET_EXTS:
            raise HTTPException(404, "只允许图片资产")
        try:
            try:
                p = inside_task_package(task_id, relpath)
            except Exception:
                from framework import api as fw
                entry = fw.get_task(task_id) or {}
                pkg = Path(entry.get("pkg_dir") or "")
                if not pkg.is_dir():
                    raise FileNotFoundError(task_id)
                p = resolve_under(pkg, relpath)
                if pkg.resolve() not in p.resolve().parents:
                    raise ValueError("越界")
            if not p.is_file():
                raise FileNotFoundError(str(p))
        except Exception:
            raise HTTPException(404, "任务图片不存在")
        mt, _ = mimetypes.guess_type(str(p))
        if mt == "image/svg+xml":
            mt = "image/svg+xml"
        return FileResponse(p, media_type=mt or "image/png", headers=NO_CACHE_HEADERS)

    # ---------------- ZWCAD（chat） ----------------
    @app.get("/api/zwcad/documents")
    def zwcad_documents(user: UserContext = Depends(require_user)):
        try:
            from chat import mcp_tools, zwcad_bridge
        except Exception as e:
            return {"status": "error", "code": "dependency", "running": False, "documents": [],
                    "count": 0, "max_bind": ZWCAD_MAX_BIND,
                    "error": f"ZWCAD 联动模块导入失败：{e}", "link": {"mode": "none", "note": str(e)}}
        try:
            payload = dict(mcp_tools.discover_documents())
        except Exception as e:
            payload = {"status": "error", "code": "bridge_error", "running": False,
                       "documents": [], "error": str(e)}
        payload.setdefault("documents", [])
        payload.setdefault("running", False)
        payload["max_bind"] = ZWCAD_MAX_BIND
        payload["count"] = len(payload["documents"])
        try:
            payload["link"] = mcp_tools.zwcad_diagnostic()
        except Exception as e:
            payload["link"] = {"mode": "bridge", "note": str(e)}
        return payload

    @app.get("/api/zwcad/selection")
    def zwcad_selection(user: UserContext = Depends(require_user)):
        try:
            from chat import zwcad_bridge
            result = zwcad_bridge.get_selection()
        except Exception as e:
            return {"ok": False, "handles": [], "error": f"{type(e).__name__}: {e}"}
        if result.get("status") == "error":
            return {"ok": False, "handles": [], "error": result.get("message", "")}
        entities = result.get("entities", [])
        return {"ok": True, "handles": [e["handle"] for e in entities if e.get("handle")],
                "entities": entities, "document": result.get("document", "")}

    @app.get("/api/session/{sid}/zwcad_bindings")
    def get_zwcad_bindings(sid: str, user: UserContext = Depends(require_user)):
        _d, meta = check_chat(sid, user)
        bindings = meta.get("zwcad_bindings") or []
        return {"session_id": sid, "bindings": bindings, "count": len(bindings),
                "max_bind": ZWCAD_MAX_BIND, "linked": bool(bindings)}

    @app.post("/api/session/{sid}/zwcad_bindings")
    def set_zwcad_bindings(sid: str, req: ZwcadBindingsRequest, user: UserContext = Depends(require_user)):
        check_chat(sid, user)
        from chat.tools import normalize_zwcad_bindings
        cleaned, error = normalize_zwcad_bindings(req.documents)
        if error:
            raise HTTPException(400, error)
        services.store.update_meta("chat", sid, zwcad_bindings=cleaned)
        runner = services.peek_chat_runner(sid)
        if runner is not None:
            runner.set_zwcad_bindings(cleaned)
        return {"ok": True, "session_id": sid, "bindings": cleaned, "count": len(cleaned),
                "max_bind": ZWCAD_MAX_BIND, "linked": bool(cleaned)}

    # ---------------- chat 对话 ----------------
    @app.post("/api/chat/{sid}/stop")
    def stop_chat(sid: str, user: UserContext = Depends(require_user)):
        check_chat(sid, user)
        runner = services.peek_chat_runner(sid)
        if runner is not None:
            runner.stop()
        return {"ok": True, "message": "已请求停止"}

    @app.post("/api/chat/{sid}")
    async def chat_turn(sid: str, req: ChatRequest, request: Request, user: UserContext = Depends(require_user)):
        check_chat(sid, user)
        if not (req.message or "").strip():
            raise HTTPException(400, "消息不能为空")

        image_urls = list(req.image_urls or [])
        user_attachments = []
        for path_str in image_urls:
            try:
                p = Path(path_str)
                is_img = bool(_thumbnail_data_url(p))
                user_attachments.append({
                    "name": p.name, "data_url": _thumbnail_data_url(p),
                    "download_url": f"/file/{quote(sid)}/{quote(p.name)}" if is_img else None,
                    "is_image": is_img,
                })
            except Exception:
                pass

        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue()

        def listener(ev):
            loop.call_soon_threadsafe(q.put_nowait, dict(ev))

        services.add_chat_listener(sid, listener)
        try:
            try:
                services.start_chat_turn(sid, req.message, image_urls, user_attachments)
            except ConflictError as e:
                raise HTTPException(409, str(e))
        except Exception:
            services.remove_chat_listener(sid, listener)
            raise

        async def event_stream():
            try:
                while True:
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=15.0)
                    except asyncio.TimeoutError:
                        if await request.is_disconnected():
                            return
                        yield ": ping\n\n"
                        continue
                    if ev.get("type") == "__chat_noop__":
                        continue
                    yield _sse_line(ev)
                    if ev.get("type") == "chat_turn_end":
                        return
            finally:
                services.remove_chat_listener(sid, listener)

        return StreamingResponse(event_stream(), media_type="text/event-stream", headers=SSE_HEADERS)

    @app.get("/api/chat/{sid}/events")
    async def chat_events(sid: str, request: Request, since: int = 0, user: UserContext = Depends(require_user)):
        check_chat(sid, user)
        log = services.chat_event_log(sid)

        async def stream():
            idx = max(0, int(since or 0))
            while True:
                all_evs = log.read_all()
                batch = all_evs[idx:]
                idx = len(all_evs)
                ended = False
                for ev in batch:
                    yield _sse_line(ev)
                    if ev.get("type") == "chat_turn_end":
                        ended = True
                if ended or not services.is_chat_turning(sid):
                    if not ended:
                        # 再读一次避免刚好在最后一次读取与状态检查之间漏掉收尾事件
                        tail = log.read_all()
                        for ev in tail[idx:]:
                            yield _sse_line(ev)
                        idx = len(tail)
                    yield _sse_line({"type": "chat_stream_end"})
                    return
                if await request.is_disconnected():
                    return
                await asyncio.sleep(0.35)

        return StreamingResponse(stream(), media_type="text/event-stream", headers=SSE_HEADERS)

    # ---------------- 任务路由 ----------------
    @app.get("/api/tasks")
    def list_tasks(user: UserContext = Depends(require_user)):
        return {"tasks": services.catalog()}

    @app.post("/api/task/{sid}/start")
    def start_task(sid: str, req: TaskStartRequest, user: UserContext = Depends(require_user)):
        if not (req.task_id or "").strip():
            raise HTTPException(400, "请指定 task_id")
        kind, d = services.store.find_dir(sid)
        if kind == "task":
            check_owner(sid, user)
            target_sid = sid
        else:
            if kind == "chat":
                check_owner(sid, user)
            created = services.create_task_session(task_id="", title="", owner=user.username)
            target_sid = created["session_id"]
        res = task_call(services.start_task, target_sid, req.task_id, req.variant)
        return res

    @app.get("/api/task/{sid}/events")
    async def task_events(sid: str, request: Request, since: int = 0, user: UserContext = Depends(require_user)):
        _kind, d, _meta = check_owner(sid, user)
        run = services.runs.get(sid)

        async def stream():
            idx = max(0, int(since or 0))
            if run is None or run.handle is None:
                events = TaskEventLog(d).read_all()
                for ev in events[idx:]:
                    yield _sse_line(ev)
                st = services.get_task_state(sid).get("status") if _kind == "task" else ""
                yield _sse_line({"type": "task_stream_end", "status": st})
                return
            idle = 0.0
            while True:
                if await request.is_disconnected():
                    break
                batch, status, total = run.snapshot_events(idx)
                for ev in batch:
                    yield _sse_line(ev)
                idx += len(batch)
                if batch:
                    idle = 0.0
                else:
                    idle += 0.2
                    if idle >= 15.0:
                        idle = 0.0
                        yield ": ping\n\n"
                if not run.alive and idx >= total:
                    break
                await asyncio.sleep(0.2)
            yield _sse_line({"type": "task_stream_end", "status": run.status})

        return StreamingResponse(stream(), media_type="text/event-stream", headers=SSE_HEADERS)

    @app.get("/api/task/{sid}/state")
    def task_state(sid: str, user: UserContext = Depends(require_user)):
        check_owner(sid, user)
        try:
            return services.get_task_state(sid)
        except ValueError as e:
            raise HTTPException(409, str(e))

    @app.get("/api/task/{sid}/console")
    def task_console(sid: str, since: int = 0, user: UserContext = Depends(require_user)):
        check_owner(sid, user)
        run = services.runs.get(sid)
        if run is not None:
            with run.lock:
                lines = list(run.console)
                return {"lines": lines, "total": run.console_total,
                        "since": max(0, run.console_total - len(lines)),
                        "meta": dict(run.console_meta), "status": run.status, "live": run.alive}
        st = services.get_task_state(sid)
        lines = list((st.get("console") or [])) if st.get("console") else []
        return {"lines": lines, "total": len(lines), "since": 0,
                "meta": st.get("console_meta") or {}, "status": st.get("status") or "", "live": False}

    @app.post("/api/task/{sid}/stop")
    def stop_task(sid: str, user: UserContext = Depends(require_user)):
        check_owner(sid, user)
        return task_call(services.stop_task, sid)

    @app.post("/api/task/{sid}/respond")
    def respond_task(sid: str, req: TaskRespondRequest, user: UserContext = Depends(require_user)):
        check_owner(sid, user)
        return task_call(services.respond_task, sid, text=req.text, fields=req.fields,
                         value=req.value, use_defaults=req.use_defaults)

    @app.post("/api/task/{sid}/import_input_data")
    def import_input_data(sid: str, req: InputImportRequest, user: UserContext = Depends(require_user)):
        check_owner(sid, user)
        return task_call(services.import_form_input, sid, req.filename)

    @app.get("/api/task/{sid}/handoff/candidates")
    def handoff_candidates(sid: str, user: UserContext = Depends(require_user)):
        check_owner(sid, user)
        owner = None if user.is_admin else user.username
        return task_call(services.handoff_candidates, sid, owner=owner)

    @app.post("/api/task/{sid}/handoff")
    def apply_handoff(sid: str, req: HandoffRequest, user: UserContext = Depends(require_user)):
        check_owner(sid, user)
        check_owner(req.source_sid, user)
        return task_call(services.apply_handoff, sid, req.source_sid, files=req.files, preset=req.preset)

    # ---------------- Manager（chat 与 task 均可） ----------------
    @app.get("/api/manager/{sid}/state")
    def manager_state(sid: str, user: UserContext = Depends(require_user)):
        check_owner(sid, user)
        return services.manager_state(sid, user=user.username)

    @app.post("/api/manager/{sid}/relay/cancel")
    def manager_cancel_relay(sid: str, req: RelayCancelRequest, user: UserContext = Depends(require_user)):
        check_owner(sid, user)
        return services.cancel_relay(sid, req.relay_id, user=user.username)

    @app.post("/api/manager/{sid}/chat")
    async def manager_chat(sid: str, req: ManagerChatRequest, user: UserContext = Depends(require_user)):
        check_owner(sid, user)
        question = (req.message or "").strip()
        if not question:
            raise HTTPException(400, "消息不能为空")

        async def event_stream():
            loop = asyncio.get_running_loop()
            q: asyncio.Queue = asyncio.Queue()

            def worker():
                try:
                    for ev in services.iter_manager_events(sid, question, user=user.username):
                        loop.call_soon_threadsafe(q.put_nowait, dict(ev))
                except Exception as e:  # noqa: BLE001
                    loop.call_soon_threadsafe(q.put_nowait, {"type": "error", "content": str(e)})
                finally:
                    loop.call_soon_threadsafe(q.put_nowait, {"type": "__done__"})

            fut = loop.run_in_executor(None, worker)
            while True:
                ev = await q.get()
                if ev.get("type") == "__done__":
                    break
                yield _sse_line(ev)
            await fut

        return StreamingResponse(event_stream(), media_type="text/event-stream", headers=SSE_HEADERS)

    # ---------------- 静态页面与 logo（公开） ----------------
    @app.get("/")
    @app.get("/login")
    def index():
        return static_file(STATIC_DIR / "index.html", "text/html; charset=utf-8")

    @app.get("/app.js")
    def app_js_redirect():
        return RedirectResponse("/js/main.js", status_code=307)

    @app.get("/style.css")
    def style_css():
        return static_file(STATIC_DIR / "style.css", "text/css; charset=utf-8")

    @app.get("/markdown.js")
    def markdown_js():
        return static_file(STATIC_DIR / "markdown.js", "application/javascript; charset=utf-8")

    def _js_response(rel_path: str):
        rel = str(rel_path or "")
        if not rel.endswith(".js") or ".." in rel or "\\" in rel:
            raise HTTPException(404, "脚本不存在")
        root = (STATIC_DIR / "js").resolve()
        try:
            target = resolve_under(root, rel)
        except ValueError:
            raise HTTPException(404, "脚本不存在")
        if target != root and root not in target.parents:
            raise HTTPException(404, "脚本不存在")
        return static_file(target, "application/javascript; charset=utf-8")

    @app.get("/js/{path:path}")
    def js_file(path: str):
        return _js_response(path)

    @app.get("/static/js/{path:path}")
    def static_js_file(path: str):
        return _js_response(path)

    @app.get("/static/{name}")
    def static_top(name: str):
        if name not in ("style.css", "markdown.js"):
            raise HTTPException(404, "静态资源不存在")
        mt = "text/css; charset=utf-8" if name.endswith(".css") else "application/javascript; charset=utf-8"
        return static_file(STATIC_DIR / name, mt)

    @app.get("/umi-logo-orbit-refined.png")
    def logo_png():
        return static_file(STATIC_DIR / "icons" / "umi-logo-orbit-refined.png", "image/png")

    @app.get("/umi-logo-orbit-refined.svg")
    def logo_svg():
        return static_file(STATIC_DIR / "icons" / "umi-logo-orbit-refined.svg", "image/svg+xml")

    @app.get("/umi-logo-orbit-gray.svg")
    def logo_gray_svg():
        return static_file(STATIC_DIR / "icons" / "umi-logo-orbit-gray.svg", "image/svg+xml")

    @app.get("/umi-logo-still-gray.svg")
    def logo_still_gray_svg():
        return static_file(STATIC_DIR / "icons" / "umi-logo-still-gray.svg", "image/svg+xml")

    return app


app = create_app()
