"""会话元数据存储（chat 与 task 分根目录、owner 归属）与任务事件持久化日志。"""

from __future__ import annotations

import json
import re
import shutil
import threading
import time
from pathlib import Path

from host.paths import CHAT_SESSIONS_DIR, TASK_SESSIONS_DIR

_SID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def check_sid(sid: str) -> str:
    s = str(sid or "").strip()
    if not _SID_RE.match(s):
        raise ValueError(f"非法会话 id：{sid!r}")
    return s


class SessionStore:
    _PATH_LOCKS: dict[str, threading.RLock] = {}
    _PATH_LOCKS_GUARD = threading.RLock()

    def __init__(self, chat_root: Path | None = None, task_root: Path | None = None):
        self.chat_root = Path(chat_root) if chat_root else CHAT_SESSIONS_DIR
        self.task_root = Path(task_root) if task_root else TASK_SESSIONS_DIR
        self.chat_root.mkdir(parents=True, exist_ok=True)
        self.task_root.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, threading.RLock] = {}
        self._guard = threading.RLock()

    def _lock_for(self, key: str) -> threading.RLock:
        with SessionStore._PATH_LOCKS_GUARD:
            return SessionStore._PATH_LOCKS.setdefault(key, threading.RLock())

    def root_for(self, kind: str) -> Path:
        if kind == "chat":
            return self.chat_root
        if kind == "task":
            return self.task_root
        raise ValueError(f"未知会话类型：{kind!r}")

    def dir_for(self, kind: str, sid: str) -> Path:
        root = self.root_for(kind).resolve()
        d = (root / check_sid(sid)).resolve()
        if root not in d.parents:
            raise ValueError(f"会话目录越界：{sid}")
        return d

    def kind_of(self, sid: str) -> str | None:
        for kind in ("task", "chat"):
            meta = self.read_meta(kind, sid)
            if meta.get("kind") == kind:
                return kind
        return None

    def find_dir(self, sid: str) -> tuple[str, Path] | tuple[None, None]:
        kind = self.kind_of(sid)
        return (kind, self.dir_for(kind, sid)) if kind else (None, None)

    def create(self, kind: str, *, owner: str = "admin", title: str = "",
               task_id: str = "", variant: str = "", sid: str | None = None) -> dict:
        import secrets
        root = self.root_for(kind)
        for _ in range(10):
            sid = sid or secrets.token_hex(6)
            d = self.dir_for(kind, sid)
            if not d.exists():
                break
            sid = None
        sid = check_sid(sid)
        d = self.dir_for(kind, sid)
        d.mkdir(parents=True, exist_ok=False)
        (d / "uploads").mkdir(exist_ok=True)
        (d / "outputs").mkdir(exist_ok=True)
        now = time.time()
        meta = {"sid": sid, "kind": kind, "owner": str(owner or "admin"),
                "title": str(title or ("新对话" if kind == "chat" else task_id or "任务")),
                "created_at": now, "updated_at": now}
        if kind == "task":
            meta.update({"task_id": str(task_id or ""), "variant": str(variant or ""),
                         "lineage": [], "task_state": {}, "handoff_files": []})
        else:
            meta.update({"zwcad_bindings": [], "turns": [], "usage": {}})
        self.save_meta(kind, sid, meta)
        return meta

    def _path_lock(self, kind: str, sid: str):
        return self._lock_for(str((self.dir_for(kind, sid) / "session.json").resolve()))

    def read_meta(self, kind: str, sid: str) -> dict:
        try:
            p = self.dir_for(kind, sid) / "session.json"
        except ValueError:
            return {}
        if not p.is_file():
            return {}
        with self._path_lock(kind, sid):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}

    def save_meta(self, kind: str, sid: str, meta: dict) -> None:
        import os
        import uuid
        with self._path_lock(kind, sid):
            p = self.dir_for(kind, sid) / "session.json"
            out = dict(meta)
            out["updated_at"] = time.time()
            tmp = p.with_name(f"{p.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
            try:
                tmp.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                last_err = None
                for attempt in range(5):
                    try:
                        os.replace(tmp, p)
                        last_err = None
                        break
                    except PermissionError as e:
                        last_err = e
                        time.sleep(0.015 * (attempt + 1))
                if last_err is not None:
                    raise last_err
            finally:
                try:
                    if tmp.exists():
                        tmp.unlink()
                except OSError:
                    pass

    def update_meta(self, kind: str, sid: str, **fields) -> dict:
        with self._path_lock(kind, sid):
            meta = self.read_meta(kind, sid)
            meta.update(fields)
            self.save_meta(kind, sid, meta)
            return meta

    def list_sessions(self, kind: str | None = None, *, owner: str | None = None,
                      include_all: bool = False, limit: int = 100) -> list[dict]:
        kinds = [kind] if kind in ("chat", "task") else ["task", "chat"]
        out = []
        for k in kinds:
            root = self.root_for(k)
            if not root.is_dir():
                continue
            for d in root.iterdir():
                if not d.is_dir():
                    continue
                meta = self.read_meta(k, d.name)
                if meta.get("kind") != k:
                    continue
                mo = str(meta.get("owner") or "admin")
                if owner is not None and not include_all and mo != owner:
                    continue
                item = {"sid": d.name, "kind": k, "owner": mo,
                        "title": meta.get("title") or "",
                        "created_at": meta.get("created_at") or 0,
                        "updated_at": meta.get("updated_at") or meta.get("created_at") or 0,
                        "task_id": meta.get("task_id") or "",
                        "variant": meta.get("variant") or "",
                        "status": (meta.get("task_state") or {}).get("status") or ("chat" if k == "chat" else "created")}
                out.append(item)
        out.sort(key=lambda x: float(x.get("updated_at") or 0), reverse=True)
        return out[:int(limit)]

    def remove(self, kind: str, sid: str) -> bool:
        with self._lock_for(f"{kind}:{sid}"):
            d = self.dir_for(kind, sid)
            if not d.exists():
                return False
            shutil.rmtree(d)
            return True


class TaskEventLog:
    """追加写持久化任务事件；流式思考块先合并再落盘，flush 后文件内即完整事件。"""

    def __init__(self, session_dir: Path):
        self.session_dir = Path(session_dir)
        self.path = self.session_dir / "events.jsonl"
        self._lock = threading.RLock()
        self._pending_reasoning: dict | None = None
        self._count = self._count_existing()

    def _count_existing(self) -> int:
        if not self.path.is_file():
            return 0
        n = 0
        try:
            with self.path.open("r", encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        n += 1
        except OSError:
            return 0
        return n

    def append(self, ev: dict) -> None:
        if not isinstance(ev, dict):
            return
        with self._lock:
            etype = ev.get("type")
            if etype == "tool_args_stream":
                pend = self._pending_reasoning
                if (pend is not None and pend.get("type") == "tool_args_stream"
                        and pend.get("index") == ev.get("index")):
                    pend.update(dict(ev))
                    return
                self._flush_pending_locked()
                self._pending_reasoning = dict(ev)
                return
            is_task_delta = etype == "task_reasoning" and not ev.get("done")
            is_chat_delta = etype in ("reasoning", "thinking")
            if is_task_delta or is_chat_delta:
                pend = self._pending_reasoning
                same = pend is not None and pend.get("type") == etype
                if same and is_task_delta:
                    same = (pend.get("channel") == ev.get("channel")
                            and pend.get("round") == ev.get("round"))
                if same and len(str(pend.get("content", ""))) < 16_000:
                    pend["content"] = str(pend.get("content", "")) + str(ev.get("content", ""))
                    return
                self._flush_pending_locked()
                cp = dict(ev)
                cp["content"] = str(cp.get("content", ""))
                self._pending_reasoning = cp
                return
            self._flush_pending_locked()
            self._write_one_locked(dict(ev))

    def _flush_pending_locked(self) -> None:
        if self._pending_reasoning is not None:
            if self._pending_reasoning.get("content") or self._pending_reasoning.get("type") == "tool_args_stream":
                self._write_one_locked(self._pending_reasoning)
            self._pending_reasoning = None

    def _write_one_locked(self, ev: dict) -> None:
        self.session_dir.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False, default=str) + "\n")
        self._count += 1

    def flush(self) -> None:
        with self._lock:
            self._flush_pending_locked()

    def read_all(self) -> list[dict]:
        self.flush()
        with self._lock:
            out = []
            if not self.path.is_file():
                return out
            try:
                with self.path.open("r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            v = json.loads(line)
                            if isinstance(v, dict):
                                out.append(v)
                        except ValueError:
                            continue
            except OSError:
                pass
            return out

    @property
    def count(self) -> int:
        with self._lock:
            n = self._count + (1 if self._pending_reasoning and self._pending_reasoning.get("content") else 0)
            return n


ChatEventLog = TaskEventLog
