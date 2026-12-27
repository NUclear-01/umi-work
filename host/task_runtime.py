"""单次任务运行封装：后台线程驱动 RunHandle、事件增强与持久化、rail/卡片/控制台缓冲。"""

from __future__ import annotations

import copy
import json
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from host.session_store import SessionStore, TaskEventLog

TERMINAL_STATUSES = ("done", "failed", "stopped", "not_delivered")
TASK_LOCK_NAME = ".task.lock"
_TS_RE = re.compile(r"_\d{8}-\d{6}")

try:
    import msvcrt as _msvcrt
except ImportError:  # pragma: no cover
    _msvcrt = None
try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover
    _fcntl = None

__all__ = ["TERMINAL_STATUSES", "TASK_LOCK_NAME", "TaskRun", "acquire_task_lock",
           "release_task_lock", "task_lock_held"]


def acquire_task_lock(session_dir: Path):
    """独占锁定会话 `.task.lock`，返回必须持有到运行结束的文件句柄。"""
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
        fh.truncate()
        fh.write(("%s %s\n" % (os.getpid(), time.strftime("%Y-%m-%d %H:%M:%S"))).encode())
        fh.flush()
        return fh
    except OSError:
        fh.close()
        return None


def release_task_lock(fh) -> None:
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


def task_lock_held(session_dir: Path) -> bool:
    fh = acquire_task_lock(session_dir)
    if fh is None:
        return True
    release_task_lock(fh)
    return False


def _safe_filename(name: str) -> bool:
    s = str(name or "")
    return bool(s) and s not in (".", "..") and ".." not in s and "/" not in s and "\\" not in s


def form_field_labels(schema: dict) -> dict:
    labels = {}
    if not isinstance(schema, dict):
        return labels
    for page in schema.get("pages") or []:
        if not isinstance(page, dict):
            continue
        for f in page.get("fields") or []:
            if isinstance(f, dict) and f.get("key"):
                labels[str(f["key"])] = str(f.get("label") or f["key"])
        for sec in page.get("sections") or []:
            for f in (sec or {}).get("fields") or []:
                if isinstance(f, dict) and f.get("key"):
                    labels[str(f["key"])] = str(f.get("label") or f["key"])
    for f in schema.get("fields") or []:
        if isinstance(f, dict) and f.get("key"):
            labels[str(f["key"])] = str(f.get("label") or f["key"])
    return labels


def _jsonable(value):
    try:
        json.dumps(value, ensure_ascii=False)
        return copy.deepcopy(value)
    except Exception:
        return json.loads(json.dumps(value, ensure_ascii=False, default=str))


class TaskRun:
    """一次任务运行的内存态与磁盘快照。落盘 events.jsonl 的是增强后的完整事件（含 cp_id/url）。"""

    def __init__(self, sid: str, task_def: dict, session_dir: Path,
                 store: SessionStore | None = None):
        self.sid = str(sid)
        self.task_def = dict(task_def or {})
        self.session_dir = Path(session_dir)
        self.store = store
        # 新一次运行使用干净的游标与 cp_id 序列，避免同会话重跑把上一轮事件混在一起
        self.session_dir.mkdir(parents=True, exist_ok=True)
        old_log = self.session_dir / "events.jsonl"
        if old_log.exists():
            try:
                old_log.unlink()
            except OSError:
                pass
        self.event_log = TaskEventLog(self.session_dir)
        self.lock = threading.RLock()
        self.events: list[dict] = []
        self.progress: list[str] = []
        self.log: list[dict] = []
        self.status = "running"
        self.checkpoint: dict | None = None
        self.artifacts: list[dict] = []
        self.error = ""
        self.created_at = time.time()
        self.finished_at = None
        self.deleted = False
        self.lock_fh = None
        self.handle = None
        self.thread: threading.Thread | None = None
        self.stop_requested = False
        self.flow = {"steps": [], "meta": [], "index": -1}
        self.cards: dict[str, dict] = {}
        self.rail: list[dict] = []
        self.usage = {"prompt": 0, "completion": 0, "calls": 0, "last_prompt": 0,
                      "last_completion": 0, "total": 0}
        self.context_stats = {"peak_prompt": 0, "peak_context": 0,
                              "episode_peak_prompt": 0, "episode_peak_context": 0}
        self.signals = {"last_response": "", "next_action": ""}
        self.console: list[str] = []
        self.console_meta: dict = {}
        self.console_total = 0
        self._cp_seq = 0
        self._cp_by_cid: dict[str, int] = {}
        self._cp_info: dict[int, dict] = {}
        self._last_save = 0.0

    # ---------------- 工具 ----------------
    def mask(self, text) -> str:
        s = str(text if text is not None else "")
        for base in (str(self.session_dir.resolve()), str(self.session_dir)):
            if base:
                s = s.replace(base + "\\", "./").replace(base + "/", "./").replace(base, ".")
        pkg = str(self.task_def.get("pkg_dir") or "")
        if pkg:
            s = s.replace(pkg, "〈任务包目录〉")
        # 兜底脱敏残留 Windows/UNC 绝对路径为纯文件名，避免 session.json 写入 C:\\ 绝对路径。
        # 盘符前不能是字母：否则 `http://` 里的 `p:/` 会被当成路径，整条 URL 被撕成 `htt…`
        # （前端 maskServerPaths 用的是 `\b` 词边界，本来就躲得开；这里对齐它的语义）。
        s = re.sub(r"(?<![A-Za-z])[A-Za-z]:[\\/](?:[^\s\"'<>|:*?，。；\\]|\\(?![\"'\s]))+", lambda m: os.path.basename(m.group(0)) or "文件", s)
        return s

    def _mask_obj(self, obj):
        if isinstance(obj, str):
            return self.mask(obj)
        if isinstance(obj, Path):
            return self.mask(str(obj))
        if isinstance(obj, dict):
            return {k: self._mask_obj(v) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return [self._mask_obj(v) for v in obj]
        return obj

    def _rail_step(self) -> tuple[int, str]:
        try:
            idx = int(self.flow.get("index", -1))
        except (TypeError, ValueError):
            idx = -1
        steps = self.flow.get("steps") or []
        return idx, (str(steps[idx]) if 0 <= idx < len(steps) else "")

    def _note(self, text: str) -> None:
        text = self.mask(text).strip()
        if not text:
            return
        self.progress.append(text)
        self.progress = self.progress[-500:]
        self.log.append({"step": self._rail_step()[0], "text": text})
        self.log = self.log[-500:]

    def _resolve_rail_input(self, cp_id, value, content) -> None:
        for item in reversed(self.rail):
            if item.get("kind") == "input" and not item.get("resolved") \
                    and (cp_id is None or item.get("cp_id") == cp_id or item.get("cp") == cp_id):
                item["resolved"] = True
                item["content"] = str(content or "")
                if isinstance(value, dict):
                    item["values"] = _jsonable(value)
                return

    # ---------------- 事件汇（框架 RunContext 直接调用） ----------------
    def emit(self, raw_ev: dict) -> None:
        if not isinstance(raw_ev, dict):
            return
        ev = self._mask_obj(raw_ev)
        etype = str(ev.get("type") or "")
        critical = False
        with self.lock:
            if etype == "task_progress":
                ev["content"] = self.mask(ev.get("content", ""))
                self._note(ev["content"])
            elif etype == "task_plan":
                steps = [str(s) for s in (ev.get("steps") or [])]
                meta = [dict(m) for m in (ev.get("meta") or []) if isinstance(m, dict)]
                ev["steps"], ev["meta"] = steps, meta
                self.flow = {"steps": steps, "meta": meta, "index": -1}
                if steps:
                    self._note("📋 流程：" + " → ".join(steps))
                critical = True
            elif etype == "task_step":
                label = str(ev.get("label") or "")
                try:
                    idx = int(ev.get("index", -1))
                except (TypeError, ValueError):
                    idx = -1
                steps = self.flow.get("steps") or []
                if not steps and label:
                    steps = [label]
                self.flow = {"steps": steps, "meta": self.flow.get("meta") or [], "index": idx}
                total = int(ev.get("total") or 0) or len(steps) or (idx + 1)
                if label:
                    self._note(f"▶ 第 {idx + 1}/{total} 步：{label}")
                critical = True
            elif etype == "task_abort":
                note = str(ev.get("content") or "已请求中止任务")
                ev["content"] = note
                self._note("⏹ " + note)
                critical = True
            elif etype == "task_card":
                cid = str(ev.get("id") or "params")
                card = {"id": cid, "title": ev.get("title") or "当前参数",
                        "note": ev.get("note") or "", "fields": ev.get("fields") or []}
                ev["id"] = cid
                self.cards[cid] = card
                critical = True
            elif etype == "task_artifact":
                fname = str(ev.get("filename") or "")
                out_dir = self.session_dir / "outputs"
                step_idx, step_label = self._rail_step()
                if _safe_filename(fname) and (out_dir / fname).is_file():
                    # 保持旧行为：交付时立即加时间戳改名（避免多次运行覆盖），
                    # 同一秒同名冲突时再追加序号。
                    base_name = fname if _TS_RE.search(fname) else (
                        Path(fname).stem + "_" + datetime.now().strftime("%Y%m%d-%H%M%S") + Path(fname).suffix
                    )
                    unique_name = base_name
                    n = 1
                    while (out_dir / unique_name).exists() and (out_dir / unique_name) != (out_dir / fname):
                        stem, ext = os.path.splitext(base_name)
                        n += 1
                        unique_name = f"{stem}_{n}{ext}"
                    src = out_dir / fname
                    dst = out_dir / unique_name
                    if src != dst:
                        try:
                            src.rename(dst)
                        except OSError:
                            unique_name = fname
                            dst = src
                    size_bytes = dst.stat().st_size if dst.exists() else int(ev.get("size_bytes") or 0)
                    label = str(ev.get("label") or "")
                    ev.update({
                        "filename": unique_name,
                        "url": f"/download/{self.sid}/{quote(unique_name)}",
                        "size_bytes": size_bytes,
                        "size": size_bytes,
                        "step": step_idx,
                        "step_label": step_label,
                    })
                    self.rail.append({
                        "kind": "artifact", "step": step_idx, "step_label": step_label,
                        "filename": unique_name, "url": ev["url"], "size": size_bytes,
                        "size_bytes": size_bytes, "label": label,
                    })
                    self.artifacts.append({"filename": unique_name, "url": ev["url"],
                                          "size_bytes": size_bytes, "label": label})
                    self._note(f"📦 已生成产物：{unique_name}" + (f"（{label}）" if label else ""))
                    critical = True
                else:
                    msg = f"⚠️ 产物不可下载（需位于 outputs/ 目录）：{fname}"
                    self._note(msg)
                    ev = {"type": "task_progress", "kind": "problem", "content": msg}
                    self.event_log.append(ev)
                    self.events.append(ev)
                    self._persist_locked(force=True)
                    return
            elif etype == "checkpoint":
                cid = str(ev.get("checkpoint_id") or "")
                cp_id = self._cp_by_cid.get(cid)
                if cp_id is None:
                    self._cp_seq += 1
                    cp_id = self._cp_seq
                    if cid:
                        self._cp_by_cid[cid] = cp_id
                step_idx, step_label = self._rail_step()
                ev["cp_id"] = cp_id
                ev.setdefault("step", step_idx)
                ev.setdefault("step_label", step_label)
                mode = ev.get("mode") or "text"
                ev["mode"] = mode
                self.checkpoint = copy.deepcopy(ev)
                self._cp_info[cp_id] = dict(ev)
                if self.status not in TERMINAL_STATUSES:
                    self.status = "waiting"
                self._note(f"⏸ 检查点：{ev.get('prompt', '')}")
                if mode == "form":
                    schema = ev.get("form_schema") or {}
                    fields = []
                    for page in schema.get("pages") or []:
                        fields.extend(page.get("fields") or [])
                        for sec in page.get("sections") or []:
                            fields.extend((sec or {}).get("fields") or [])
                    item = {
                        "kind": "input", "cp": cp_id, "cp_id": cp_id,
                        "step": ev.get("step", step_idx), "step_label": ev.get("step_label", step_label),
                        "mode": mode, "prompt": ev.get("prompt", ""), "form_schema": schema,
                        "fields": ev.get("fields") or fields, "labels": form_field_labels(schema) or {
                            str(f.get("key")): str(f.get("label") or f.get("key"))
                            for f in (ev.get("fields") or []) if isinstance(f, dict) and f.get("key")},
                        "values": copy.deepcopy(ev.get("values") or {}),
                        "resolved": False, "content": "", "dead": False,
                    }
                    self.rail.append(item)
                critical = True
            elif etype == "form_draft":
                cid = str(ev.get("checkpoint_id") or "")
                cp_id = self._cp_by_cid.get(cid)
                if cp_id is None and self.checkpoint is not None:
                    cp_id = self.checkpoint.get("cp_id")
                ev["cp_id"] = cp_id if cp_id is not None else self._cp_seq
                values = copy.deepcopy(ev.get("values") or {})
                if self.checkpoint is not None and self.checkpoint.get("cp_id") == ev["cp_id"]:
                    self.checkpoint["values"] = copy.deepcopy(values)
                for item in reversed(self.rail):
                    if item.get("kind") == "input" and item.get("cp_id") == ev["cp_id"] and not item.get("resolved"):
                        item["values"] = copy.deepcopy(values)
                        break
                critical = True
            elif etype == "checkpoint_resolved":
                cid = str(ev.get("checkpoint_id") or "")
                cp_id = self._cp_by_cid.get(cid)
                if cp_id is None and self.checkpoint is not None:
                    cp_id = self.checkpoint.get("cp_id")
                ev["cp_id"] = cp_id
                info = self._cp_info.get(cp_id) or self.checkpoint or {}
                ev.setdefault("step", info.get("step", self._rail_step()[0]))
                ev.setdefault("step_label", info.get("step_label", self._rail_step()[1]))
                self._resolve_rail_input(cp_id, ev.get("value"), ev.get("content"))
                self.checkpoint = None
                if self.status not in TERMINAL_STATUSES:
                    self.status = "running"
                summary = str(ev.get("content") or (json.dumps(ev.get("value"), ensure_ascii=False)
                                                    if ev.get("value") is not None else ""))
                self._note(f"👤 用户：{summary}")
                critical = True
            elif etype == "task_usage":
                u = ev.get("usage") or {}
                self.usage.update(u)
                lp = int(self.usage.get("last_prompt", 0) or 0)
                if lp:
                    self.context_stats["peak_prompt"] = max(int(self.context_stats.get("peak_prompt", 0) or 0), lp)
            elif etype == "task_data":
                critical = True
            elif etype == "task_console_begin":
                ev["cmdline"] = [self.mask(str(a)) for a in (ev.get("cmdline") or [])]
                ev["cwd"] = self.mask(str(ev.get("cwd") or ""))
                self.console_meta = {
                    "cmdline": ev["cmdline"], "cwd": ev["cwd"], "label": ev.get("label", ""),
                    "step": ev.get("step", self._rail_step()[0]),
                    "step_label": ev.get("step_label", self._rail_step()[1]),
                    "state": "running", "exit_code": None, "elapsed": 0,
                }
                critical = True
            elif etype == "task_console":
                lines = [self.mask(str(ln)) for ln in (ev.get("lines") or [])]
                ev["lines"] = lines
                self.console_total += len(lines)
                ev["total"] = self.console_total
                self.console.extend(lines)
                if len(self.console) > 8000:
                    del self.console[: len(self.console) - 8000]
            elif etype == "task_console_end":
                self.console_meta = dict(self.console_meta or {})
                self.console_meta.update({
                    "state": ("timed_out" if ev.get("timed_out")
                              else "stopped" if ev.get("stopped") else "exit"),
                    "exit_code": ev.get("exit_code"), "elapsed": ev.get("elapsed", 0),
                    "total": ev.get("total", self.console_total),
                })
                critical = True
            elif etype in ("task_done", "task_error"):
                st = str(ev.get("status") or ("failed" if etype == "task_error" else "done"))
                self.status = st
                self.error = str(ev.get("error") or ev.get("content") or "")
                self.checkpoint = None
                self.finished_at = time.time()
                if etype == "task_done" and "elapsed" not in ev:
                    ev["elapsed"] = round(self.finished_at - self.created_at, 2)
                ev.setdefault("artifacts", [dict(a) for a in self.artifacts])
                critical = True

            self.event_log.append(ev)
            self.events.append(ev)
            self._persist_locked(force=critical or self.status in TERMINAL_STATUSES)

    # ---------------- 状态与持久化 ----------------
    def snapshot_events(self, since: int = 0) -> tuple[list[dict], str, int]:
        with self.lock:
            idx = max(0, int(since or 0))
            return list(self.events[idx:]), self.status, len(self.events)

    def all_events(self) -> list[dict]:
        with self.lock:
            return copy.deepcopy(self.events)

    @property
    def alive(self) -> bool:
        return self.status not in TERMINAL_STATUSES

    def public_checkpoint(self) -> dict | None:
        if self.handle is not None and self.status not in TERMINAL_STATUSES:
            try:
                pending = self.handle.pending_checkpoint
            except Exception:
                pending = None
            if pending is None:
                return None
            out = _jsonable(pending)
            with self.lock:
                cid = str(out.get("checkpoint_id") or "")
                cp_id = self._cp_by_cid.get(cid)
                if cp_id is None and self.checkpoint is not None:
                    cp_id = self.checkpoint.get("cp_id")
                out["cp_id"] = cp_id
                if self.checkpoint:
                    out.setdefault("step", self.checkpoint.get("step", -1))
                    out.setdefault("step_label", self.checkpoint.get("step_label", ""))
            return self._mask_obj(out)
        with self.lock:
            return copy.deepcopy(self.checkpoint)

    def state_dict(self) -> dict:
        with self.lock:
            flow = {"steps": list(self.flow.get("steps") or []),
                    "meta": copy.deepcopy(self.flow.get("meta") or []),
                    "index": int(self.flow.get("index", -1) or -1)}
            data = {}
            if self.handle is not None and not self.deleted:
                try:
                    data = _jsonable(self.handle.data_snapshot())
                except Exception:
                    data = {}
            return {
                "status": self.status,
                "task_id": self.task_def.get("id") or self.task_def.get("task_id") or "",
                "task_name": self.task_def.get("name") or "",
                "started_at": self.created_at,
                "finished_at": self.finished_at,
                "error": self.error,
                "stop_requested": bool(self.stop_requested),
                "flow": flow,
                "usage": dict(self.usage),
                "context_stats": dict(self.context_stats),
                "progress": list(self.progress[-400:]),
                "log": copy.deepcopy(self.log[-400:]),
                "rail": _jsonable(self.rail[-400:]),
                "cards": _jsonable(list(self.cards.values())),
                "signals": dict(self.signals),
                "data": data,
                "console": list(self.console[-200:]),
                "console_meta": dict(self.console_meta or {}),
                "console_total": self.console_total,
                "checkpoint": copy.deepcopy(self.checkpoint) if self.checkpoint else None,
            }

    def view_state(self) -> dict:
        st = self.state_dict()
        st.update({
            "alive": self.alive,
            "event_count": len(self.events),
        })
        return st

    def _persist_locked(self, force: bool = False) -> None:
        if self.deleted:
            return
        now = time.time()
        if not force and (now - self._last_save) < 0.75:
            return
        self._last_save = now
        snap = self._mask_obj(self.state_dict())
        wd_name = str(self.task_def.get("workdir") or "")
        if "/" in wd_name or "\\" in wd_name or ".." in wd_name:
            wd_name = ""
        if self.store is not None:
            try:
                patch = {"task_state": snap}
                if wd_name:
                    patch["workdir"] = wd_name
                if not self.store.read_meta("task", self.sid):
                    return
                self.store.update_meta("task", self.sid, **patch)
            except Exception:
                pass
        else:
            p = self.session_dir / "session.json"
            meta = {}
            if p.is_file():
                try:
                    meta = json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    meta = {}
            meta["task_state"] = snap
            if wd_name:
                meta["workdir"] = wd_name
            tmp = p.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(p)

    def flush_final(self) -> None:
        self.event_log.flush()
        self._persist_locked(force=True)
