"""AppServices：GUI 路由与外部 Agent MCP 工具共用的应用服务门面（进程内直调，不走 HTTP 回环）。"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from urllib.parse import quote

from framework import api as fw
from langchain_core.messages import messages_from_dict, messages_to_dict

from host import config_store, interpreters, llm_config
from host.auth import AuthManager
from host.handoff import HandoffService
from host.manager.service import ManagerService
from host.paths import CHAT_DIR
from host.session_store import SessionStore, TaskEventLog
from host.task_runtime import (TERMINAL_STATUSES, TaskRun, acquire_task_lock,
                               release_task_lock, task_lock_held)

MAX_UPLOAD_TEXT_BYTES = 5 * 1024 * 1024
UPLOAD_TEXT_EXTS = {".py", ".txt", ".csv", ".json", ".md", ".yaml"}
_BINARY_READ_EXTS = {
    ".pkl", ".pickle", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico",
    ".zip", ".7z", ".rar", ".gz", ".pdf", ".exe", ".dll", ".so", ".pyc", ".npy", ".npz",
}
_INTERNAL_NAMES = {
    "session.json", "events.jsonl", ".task.lock", "manager_state.json",
    "prompt_peak.jsonl",
}

__all__ = ["AppServices", "ServiceError", "ConflictError", "NotFoundError"]


class ServiceError(Exception):
    pass


class ConflictError(ServiceError, ValueError):
    """409 冲突语义；同时继承 ValueError 方便直接调用方按参数/状态错误捕获。"""


class NotFoundError(ServiceError):
    pass


def _pure_name(name: str) -> str:
    s = str(name or "").strip()
    if not s or s in (".", "..") or ".." in s or "/" in s or "\\" in s or "\x00" in s:
        raise ValueError(f"文件名必须是纯文件名（不能含路径或 ..）：{name!r}")
    return s


def _read_text_tolerant(path: Path) -> str:
    data = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gbk", "cp936"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _dump_messages(messages) -> list:
    out = []
    for m in messages:
        content = getattr(m, "content", "")
        if isinstance(content, list):
            parts = [{"type": "text", "text": "[图片]"}
                     if isinstance(p, dict) and p.get("type") == "image_url" else p
                     for p in content]
            try:
                m = m.model_copy(update={"content": parts})
            except Exception:
                pass
        out.append(m)
    return messages_to_dict(out)


def _load_messages(raw) -> list:
    lifted = []
    for m in raw or []:
        if not isinstance(m, dict):
            continue
        if "data" in m:
            lifted.append(m)
            continue
        kind = {"HumanMessage": "human", "AIMessage": "ai",
                "SystemMessage": "system", "ToolMessage": "tool"}.get(m.get("type"))
        if kind:
            lifted.append({"type": kind, "data": dict(m, type=kind)})
    try:
        return messages_from_dict(lifted)
    except Exception:
        return []


def _turns_estimated(turns) -> bool:
    return any(bool((t or {}).get("usage", {}).get("estimated")) for t in (turns or []))


def _normalize_chat_downloads(sid: str, downloads) -> list[dict]:
    """agent 只知道文件名、不知道会话 id：下载链接统一补成 /download/{sid}/{filename}。

    落盘与实时推流必须走同一份，否则前端拿到不带 sid 的地址会 404。
    """
    out = []
    for item in (downloads or []):
        d_item = dict(item)
        if d_item.get("filename"):
            d_item["url"] = f"/download/{sid}/{quote(str(d_item['filename']))}"
        out.append(d_item)
    return out


def _last_llm_payload(ev: dict) -> dict:
    """从 llm_speed 事件取"最近一次模型调用"的单次口径用量。"""
    return {
        "prompt_tokens": int(ev.get("prompt_tokens") or 0),
        "output_tokens": int(ev.get("output_tokens") or 0),
        "cached_tokens": int(ev.get("cached_tokens") or 0),
        "gen_sec": float(ev.get("gen_sec") or 0.0),
        "tps": float(ev.get("tps") or 0.0),
        "estimated": bool(ev.get("estimated")),
    }


def _parse_present_files(content) -> list[dict]:
    try:
        payload = json.loads(content) if isinstance(content, str) else content
    except (ValueError, TypeError):
        return []
    if not isinstance(payload, dict):
        return []
    out = []
    for f in payload.get("files") or []:
        if isinstance(f, dict) and f.get("path"):
            item = {"path": str(f["path"])}
            if f.get("size") is not None:
                item["size"] = f.get("size")
            if f.get("description"):
                item["description"] = str(f["description"])
            out.append(item)
    return out


def _upsert_present_file(bucket: list[dict], item: dict) -> None:
    for old in bucket:
        if old.get("path") == item["path"]:
            old.update(item)
            return
    bucket.append(dict(item))


def chat_turns_with_presented(turns: list[dict], events: list[dict]) -> list[dict]:
    """返回附带交付文件卡片的 turns 副本；旧轮次缺 presented_files 时从事件流回填。"""
    segs: list[list[dict]] = []
    cur: list[dict] | None = None
    for ev in events or []:
        t = ev.get("type")
        if t == "turn_start":
            cur = []
            segs.append(cur)
        elif t == "chat_turn_end":
            cur = None
        elif t == "tool_result" and ev.get("name") == "present" and not ev.get("error") and cur is not None:
            for f in _parse_present_files(ev.get("content")):
                _upsert_present_file(cur, f)
    out = [dict(t) for t in (turns or [])]
    if out and segs:
        offset = len(out) - len(segs)
        for i, tr in enumerate(out):
            j = i - offset
            if 0 <= j < len(segs) and not tr.get("presented_files") and segs[j]:
                tr["presented_files"] = [dict(x) for x in segs[j]]
    return out


class AppServices:
    """任务会话/运行、分段交接、Manager 与查询的共享门面。

    参数均可注入临时实现，测试不会触碰真实 data 根目录或本机配置文件。
    """

    def __init__(self, store: SessionStore | None = None,
                 auth: AuthManager | None = None,
                 ports: fw.Ports | None = None,
                 tokens: dict | None = None,
                 config: dict | None = None,
                 manager_client=None,
                 tasks_dir=None):
        self.store = store or SessionStore()
        self.auth = auth or AuthManager()
        self.base_ports = ports or fw.get_ports()
        if ports is not None:
            try:
                fw.configure_ports(ports)
            except Exception:
                pass
        self.tokens = dict(tokens) if isinstance(tokens, dict) else None
        self.config_override = dict(config) if isinstance(config, dict) else None
        self.tasks_dir = tasks_dir
        self.runs: dict[str, TaskRun] = {}
        self._runs_lock = threading.RLock()

        self.chat_runners: dict = {}
        self._chat_lock = threading.RLock()
        self._chat_turning: set[str] = set()
        self.chat_listeners: dict[str, set] = {}
        self._chat_logs: dict[str, TaskEventLog] = {}
        self._chat_threads: dict[str, threading.Thread] = {}

        self.handoff = HandoffService(self.store, self._manifest_for_handoff)
        self.manager = ManagerService(
            services=self, store=self.store, client=manager_client,
            on_chat_idle_relay=self._start_chat_relay_turn,
        )
        self.manager_service = self.manager

    # ---------------- 配置与元数据 ----------------
    def get_config(self) -> dict:
        if self.config_override is not None:
            merged = config_store.merged()
            merged.update(self.config_override)
            return merged
        return config_store.merged()

    def max_suspended(self) -> int:
        try:
            return max(1, int((self.get_config().get("task") or {}).get("max_suspended") or 1))
        except (TypeError, ValueError):
            return 1

    def meta_of(self, sid: str) -> tuple[str, Path, dict]:
        kind, d = self.store.find_dir(str(sid or ""))
        if not kind or d is None:
            raise NotFoundError(f"会话 {sid} 不存在")
        return kind, Path(d), self.store.read_meta(kind, sid)

    def _task_checked(self, sid: str) -> tuple[Path, dict]:
        kind, d, meta = self.meta_of(sid)
        if kind != "task":
            raise ValueError("该会话不是任务会话（chat 与 task 会话已分开）")
        return d, meta

    def _manifest_for_handoff(self, task_id: str, variant: str = "") -> dict:
        if not task_id:
            return {"inputs": None}
        try:
            m = fw.task_manifest(task_id, variant=variant or "")
            if isinstance(m, dict):
                if "inputs" not in m:
                    e = fw.get_task(task_id, variant or "") or {}
                    m = dict(m, inputs=e.get("inputs"))
                return m
        except Exception:
            pass
        e = fw.get_task(task_id, variant or "") or {}
        return {"inputs": e.get("inputs")}

    # ---------------- 目录与任务会话 ----------------
    def catalog(self) -> list[dict]:
        try:
            tasks, errors = fw.discover_tasks(tasks_dir=self.tasks_dir, force=False) \
                if self.tasks_dir else fw.discover_tasks(force=False)
        except TypeError:
            tasks, errors = fw.discover_tasks(force=False)
        if errors:
            for tid, err in errors.items():
                print(f"[catalog] 任务包 {tid} 装载失败（已跳过）：{err}")
        entries = list((tasks or {}).values())
        entries.sort(key=lambda e: (str(e.get("variant_of") or e.get("id") or ""),
                                    str(e.get("variant") or "")))
        out = []
        for e in entries:
            inputs = e.get("inputs")
            out.append({
                "id": e.get("id"),
                "name": e.get("name") or e.get("id"),
                "description": e.get("description") or "",
                "variant": e.get("variant") or "",
                "variant_of": e.get("variant_of") or "",
                "workdir": e.get("workdir") or "",
                "has_inputs": bool(inputs),
                "inputs": inputs,
                "tags": list(e.get("tags") or []),
            })
        return out

    def list_task_sessions(self) -> list[dict]:
        rows = self.store.list_sessions("task", limit=500)
        out = []
        for s in rows:
            sid = s["sid"]
            meta = self.store.read_meta("task", sid)
            ts = meta.get("task_state") or {}
            run = self.runs.get(sid)
            status = run.status if run is not None else (ts.get("status") or s.get("status") or "created")
            tname = (run.task_def.get("name") if run is not None else ts.get("task_name")) or ""
            out.append({
                "id": sid, "sid": sid, "title": meta.get("title") or s.get("title") or "",
                "task_id": meta.get("task_id") or s.get("task_id") or "",
                "variant": meta.get("variant") or s.get("variant") or "",
                "owner": meta.get("owner") or s.get("owner") or "admin",
                "status": status, "task_name": tname,
                "created_at": meta.get("created_at") or 0,
                "updated_at": meta.get("updated_at") or 0,
            })
        return out

    def create_task_session(self, task_id: str = "", title: str = "", owner: str = "admin") -> dict:
        entry = None
        if str(task_id or "").strip():
            if self.tasks_dir:
                try:
                    fw.discover_tasks(tasks_dir=self.tasks_dir, force=False)
                except Exception:
                    pass
            entry = fw.get_task(str(task_id).strip())
            if entry is None:
                raise ValueError(f"任务 {task_id!r} 不存在")
            task_id = entry["id"]
        meta = self.store.create("task", owner=str(owner or "admin"),
                                 title=str(title or (f"任务：{entry['name']}" if entry else "任务")),
                                 task_id=task_id or "", variant=(entry or {}).get("variant") or "")
        sid = meta["sid"]
        patch = {"task_state": {"status": "created", "task_id": task_id or "",
                                "task_name": (entry or {}).get("name") or "", "flow": {"steps": [], "meta": [], "index": -1}}}
        if entry and entry.get("workdir"):
            patch["workdir"] = str(entry["workdir"])
        self.store.update_meta("task", sid, **patch)
        return {"ok": True, "session_id": sid, "sid": sid, "task_id": task_id or "",
                "title": self.store.read_meta("task", sid).get("title"), "status": "created"}

    # ---------------- 状态 / 活动 / 产物查询 ----------------
    def get_task_state(self, sid: str) -> dict:
        d, meta = self._task_checked(sid)
        run = self.runs.get(sid)
        if run is not None:
            st = run.view_state()
            cp = run.public_checkpoint()
            st["checkpoint"] = cp
            if run.handle is not None:
                try:
                    hs = run.handle.state_snapshot() or {}
                    if hs.get("context_stats"):
                        st["context_stats"] = hs["context_stats"]
                    if hs.get("signals"):
                        st["signals"] = hs["signals"]
                except Exception:
                    pass
            st["alive"] = bool(run.alive)
            return st

        ts = dict(meta.get("task_state") or {})
        status = str(ts.get("status") or "created")
        interrupted = False
        # 磁盘写着 running/waiting 但本进程无内存运行且锁已释放：进程已重启，标记中断停止。
        if status in ("running", "waiting") and not task_lock_held(d):
            status = "stopped"
            interrupted = True
        cp = ts.get("checkpoint") if status == "waiting" and isinstance(ts.get("checkpoint"), dict) else None
        out = {
            "status": status,
            "task_id": ts.get("task_id") or meta.get("task_id") or "",
            "task_name": ts.get("task_name") or "",
            "usage": dict(ts.get("usage") or {}),
            "flow": ts.get("flow") or {"steps": [], "meta": [], "index": -1},
            "checkpoint": cp,
            "signals": ts.get("signals") or {"last_response": "", "next_action": ""},
            "context_stats": ts.get("context_stats") or {},
            "console_total": ts.get("console_total") or len(ts.get("console") or []),
            "console_meta": ts.get("console_meta") or {},
            "stop_requested": bool(ts.get("stop_requested", False)),
            "alive": False,
            "event_count": TaskEventLog(d).count,
            "error": ts.get("error") or "",
            "cards": ts.get("cards") or [],
            "rail": ts.get("rail") or [],
        }
        if interrupted:
            out["interrupted"] = True
            out["error"] = out["error"] or "服务重启，任务已中断"
        return out

    def get_task_activity(self, sid: str, limit: int = 30) -> list[str]:
        self._task_checked(sid)
        try:
            lim = max(1, min(int(limit or 30), 100))
        except (TypeError, ValueError):
            lim = 30
        run = self.runs.get(sid)
        if run is not None:
            with run.lock:
                return [ln for ln in run.progress if str(ln).strip()][-lim:]
        p = self.store.dir_for("task", sid) / "events.jsonl"
        if not p.is_file():
            return []
        lines = []
        try:
            with p.open("rb") as f:
                size = p.stat().st_size
                start = max(0, size - 512 * 1024)
                f.seek(start)
                raw = f.read().decode("utf-8", errors="replace")
            for ln in raw.splitlines():
                try:
                    ev = json.loads(ln)
                except Exception:
                    continue
                if ev.get("type") == "task_progress" and str(ev.get("content") or "").strip():
                    lines.append(str(ev["content"])[:240])
        except OSError:
            pass
        return lines[-lim:]

    def list_artifacts(self, sid: str) -> list[dict]:
        _kind, d, _meta = self.meta_of(sid)
        out_dir = Path(d) / "outputs"
        out = []
        if out_dir.is_dir():
            for f in sorted(out_dir.iterdir()):
                if not f.is_file() or f.name.startswith(".") or f.name.endswith(".tmp") or f.name in _INTERNAL_NAMES:
                    continue
                try:
                    sz = f.stat().st_size
                except OSError:
                    continue
                out.append({"filename": f.name, "size_bytes": sz,
                            "url": f"/download/{sid}/{quote(f.name)}"})
        return out

    def read_artifact_text(self, sid: str, filename: str, max_bytes: int = 200000) -> dict:
        _kind, d, _meta = self.meta_of(sid)
        try:
            name = _pure_name(filename)
            if name in _INTERNAL_NAMES or name.startswith("."):
                return {"ok": False, "error": f"禁止读取内部状态文件：{name}", "filename": name}
            if Path(name).suffix.lower() in _BINARY_READ_EXTS:
                return {"ok": False, "error": f"二进制文件不支持按文本读取：{name}（请下载查看）", "filename": name}
            out_root = (Path(d) / "outputs").resolve()
            target = (out_root / name).resolve()
            if target.parent != out_root or not target.is_file():
                return {"ok": False, "error": f"outputs/ 下不存在产物文件：{name}", "filename": name}
            max_bytes = max(1024, min(int(max_bytes or 200000), 2_000_000))
            raw = target.read_bytes()
            truncated = len(raw) > max_bytes
            content = raw[:max_bytes].decode("utf-8", errors="replace")
            return {"ok": True, "filename": name, "content": content, "truncated": truncated}
        except ValueError as e:
            return {"ok": False, "error": str(e)}

    def upload_text_input(self, sid: str, filename: str, content: str) -> dict:
        d, _meta = self._task_checked(sid)
        name = _pure_name(filename)
        ext = Path(name).suffix.lower()
        if ext not in UPLOAD_TEXT_EXTS:
            raise ValueError(f"不支持的文本输入后缀 {ext}（允许：{', '.join(sorted(UPLOAD_TEXT_EXTS))}）")
        raw = str(content or "").encode("utf-8")
        if len(raw) > MAX_UPLOAD_TEXT_BYTES:
            raise ValueError("文本内容超过 5MB 上限")
        uploads = Path(d) / "uploads"
        uploads.mkdir(parents=True, exist_ok=True)
        dst = uploads / name
        tmp = uploads / (name + ".upload.tmp")
        tmp.write_bytes(raw)
        os.replace(tmp, dst)
        return {"ok": True, "filename": name, "size_bytes": len(raw)}

    # ---------------- 分段接续 ----------------
    def handoff_candidates(self, sid: str, owner: str | None = None) -> dict:
        _d, meta = self._task_checked(sid)
        task_id = str(meta.get("task_id") or "")
        variant = str(meta.get("variant") or "")
        desc = ""
        presets: list[dict] = []
        try:
            from host.handoff import input_presets
            m = self._manifest_for_handoff(task_id, variant)
            desc = str(((m or {}).get("inputs") or {}).get("description") or "")
            presets = [{k: p[k] for k in ("id", "label", "description")} for p in input_presets(m)]
        except Exception:
            pass
        cands = [c for c in self.handoff.candidates(task_id, variant=variant, owner=owner, include_all=owner is None)
                 if c.get("sid") != sid]
        for c in cands:
            c.setdefault("requirements", desc or "上游任务交付物")
        return {"ok": True, "inputs_desc": desc, "candidates": cands,
                "presets": presets, "default_preset": presets[0]["id"] if presets else ""}

    def apply_handoff(self, sid: str, source_sid: str, files: list[str] | None = None,
                      preset: str | None = None) -> dict:
        self._task_checked(sid)
        self._task_checked(source_sid)
        res = self.handoff.apply_handoff(sid, source_sid, files=files, preset=preset)
        res["restarted"] = False
        run = self.runs.get(sid)
        if run is not None and run.alive and run.handle is not None:
            st = run.view_state() or {}
            raw_idx = (st.get("flow") or {}).get("index", -1)
            idx = int(raw_idx) if raw_idx is not None else -1
            if str(st.get("status") or "") == "waiting" and idx <= 0:
                restarted, note = self._restart_waiting_step1(sid, run)
                res["restarted"] = restarted
                if note:
                    res["restart_note"] = note
        return res

    def _restart_waiting_step1(self, sid: str, run) -> tuple[bool, str]:
        """第 1 步还停在待应答检查点时，中止旧等待并原地重跑第 1 步以消费交接文件。"""
        meta = self.store.read_meta("task", sid)
        task_id = str(meta.get("task_id") or "")
        variant = str(meta.get("variant") or "")
        if not task_id:
            return False, "会话缺少 task_id，文件已放入 uploads，请手动重跑"
        try:
            run.stop_requested = True
            run.handle.request_stop()
            t = getattr(run, "thread", None)
            if t is not None:
                t.join(timeout=15)
            deadline = time.monotonic() + 10
            while (run.alive or run.lock_fh is not None) and time.monotonic() < deadline:
                time.sleep(0.05)
            if run.alive or run.lock_fh is not None:
                return False, "旧任务未及时停止，文件已放入 uploads，请稍后手动重跑"
            self.start_task(sid, task_id, variant)
            return True, ""
        except Exception as e:  # noqa: BLE001
            return False, f"自动重跑第 1 步失败（{e}），文件已放入 uploads"

    # ---------------- 任务运行控制 ----------------
    def _count_foreign_suspended(self, exclude_sid: str = "") -> int:
        count = 0
        root = self.store.task_root
        if not root.is_dir():
            return 0
        for sub in root.iterdir():
            if not sub.is_dir() or sub.name == exclude_sid or sub.name.startswith("."):
                continue
            if sub.name in self.runs and self.runs[sub.name].alive:
                continue
            meta = self.store.read_meta("task", sub.name)
            if (meta.get("task_state") or {}).get("status") in ("running", "waiting") and task_lock_held(sub):
                count += 1
        return count

    def _make_run_ports(self, sid: str, run: TaskRun) -> fw.Ports:
        base = self.base_ports
        relay = self.manager.relay

        def _inbox():
            texts = relay.drain(sid, info={"via": "task_inbox"})
            self.manager.persist(sid)
            return texts

        def _ack(texts, info):
            try:
                brief = "；".join(str(t).strip()[:60] for t in texts if str(t or "").strip())
                run.emit({"type": "task_progress", "kind": "note",
                          "content": f"已收到 Manager 转达的用户补充并注入下一轮：{brief}"})
            except Exception:
                pass
            self.manager.persist(sid)

        return fw.Ports(
            resolve_llm_config=base.resolve_llm_config or llm_config.resolve_task_llm_config,
            resolve_python=base.resolve_python or interpreters.resolve_path,
            client_factory=base.client_factory,
            inbox=_inbox,
            on_inbox_delivered=_ack,
            extra_skill_dirs=tuple(base.extra_skill_dirs or ()),
        )

    def start_task(self, sid: str, task_id: str, variant: str = "") -> dict:
        _d, meta = self._task_checked(sid)
        if self.tasks_dir:
            try:
                fw.discover_tasks(tasks_dir=self.tasks_dir, force=False)
            except Exception:
                pass
        else:
            try:
                fw.discover_tasks(force=False)
            except Exception:
                pass
        entry = fw.get_task(str(task_id or "").strip(), variant or "")
        if entry is None:
            raise NotFoundError(f"任务 {task_id!r} 不存在")

        with self._runs_lock:
            old = self.runs.get(sid)
            if old is not None and old.alive:
                raise ConflictError("本会话已有未结束的任务")

            max_s = self.max_suspended()
            live_others = sum(1 for k, r in self.runs.items() if k != sid and r.alive)
            foreign = self._count_foreign_suspended(exclude_sid=sid)
            if live_others + foreign >= max_s:
                raise ConflictError(f"最多只允许 {max_s} 个未结束（含挂起）的任务，请先完成或中止其它任务")

            lock_fh = acquire_task_lock(_d)
            if lock_fh is None:
                raise ConflictError("该会话的任务正由另一个进程持有，请先在那边结束或中止")

            session_dir = Path(_d)
            env = None
            notify_box: dict = {"run": None, "pending": []}

            def _on_env_notify(text, kind=""):
                k = str(kind or "")
                ev = {"type": "task_progress", "content": str(text),
                      "kind": k if k in fw.TRACE_KINDS else "note"}
                target = notify_box["run"]
                if target is None:
                    notify_box["pending"].append(ev)
                else:
                    target.emit(dict(ev))

            try:
                env, base = fw.prepare_environment(entry, session_dir, _on_env_notify)
                wf = fw.build_workflow(entry, env=env)
                run = TaskRun(sid, entry, session_dir, store=self.store)
                notify_box["run"] = run
                run.lock_fh = lock_fh
                run_ports = self._make_run_ports(sid, run)
                wd_path = getattr(base, "workdir", None) or (session_dir / str(entry.get("workdir") or ""))
                handle = fw.RunHandle(
                    wf, session_dir=session_dir, workdir_path=Path(wd_path),
                    task_id=entry["id"], pkg_dir=Path(entry["pkg_dir"]),
                    flow_dir=Path(entry.get("flow_dir") or (Path(entry["pkg_dir"]) / "flow")),
                    ports=run_ports, event_sink=run.emit, env=env,
                    variant=str(entry.get("variant") or ""), tool_dir=entry.get("tool_dir"),
                    form_path=entry.get("form_path"),
                )
                run.handle = handle
                self.runs[sid] = run

                cur_title = str(meta.get("title") or "")
                patch = {
                    "task_id": entry["id"], "variant": str(entry.get("variant") or ""),
                    "workdir": str(entry.get("workdir") or ""),
                    "title": (f"任务：{entry['name']}" if (not cur_title or cur_title == "任务" or cur_title.startswith("任务：") or cur_title == task_id) else cur_title),
                }
                self.store.update_meta("task", sid, **patch)
                run.emit({"type": "task_start", "task_id": entry["id"], "name": entry["name"],
                          "variant": str(entry.get("variant") or "")})
                for ev in notify_box["pending"]:
                    run.emit(ev)
                notify_box["pending"].clear()
                t = threading.Thread(target=self._task_worker, args=(run, handle), daemon=True,
                                     name=f"task-{sid}")
                run.thread = t
                t.start()
            except Exception:
                if env is not None:
                    try:
                        close_fn = getattr(env, "close", None)
                        if callable(close_fn):
                            close_fn()
                    except Exception:
                        pass
                self.runs.pop(sid, None)
                release_task_lock(lock_fh)
                raise
        return {"ok": True, "session_id": sid, "status": run.status}

    def _task_worker(self, run: TaskRun, handle) -> None:
        t0 = time.time()
        result = {}
        try:
            result = handle.run() or {}
        except Exception as e:  # noqa: BLE001
            result = {"status": "failed", "error": f"{type(e).__name__}: {e}"}
        status = str(result.get("status") or "done")
        if status not in TERMINAL_STATUSES:
            status = "failed"
        error = str(result.get("error") or "")
        elapsed = round(time.time() - t0, 2)
        try:
            if status == "failed":
                run.emit({"type": "task_error", "status": "failed",
                          "content": error or "任务执行失败", "error": error or "任务执行失败",
                          "elapsed": elapsed})
            else:
                run.emit({"type": "task_done", "status": status, "error": error, "elapsed": elapsed})
            run.flush_final()
        finally:
            release_task_lock(run.lock_fh)
            run.lock_fh = None

    def stop_task(self, sid: str) -> dict:
        run = self.runs.get(sid)
        if run is None or not run.alive or run.handle is None:
            st = self.get_task_state(sid).get("status", "")
            return {"ok": True, "status": st}
        already = run.stop_requested
        run.stop_requested = True
        try:
            run.handle.request_stop()
        except Exception:
            pass
        where = "当前检查点" if run.status == "waiting" else "下一步"
        if not already:
            run.emit({"type": "task_abort",
                      "content": f"已请求中止任务：将在{where}生效（正在计算的话会先算完）。",
                      "effective_at": where})
        return {"ok": True, "status": run.status, "effective_at": where}

    def respond_task(self, sid: str, text: str = "", fields: dict | None = None,
                     value=None, use_defaults: bool = False) -> dict:
        run = self.runs.get(sid)
        if run is None or run.handle is None or not run.alive:
            raise ConflictError("该会话没有等待中的任务（可能已结束或服务已重启）")
        try:
            pending = run.handle.pending_checkpoint
        except Exception:
            pending = None
        if not pending:
            raise ConflictError("任务正在执行中，当前没有待应答的检查点")
        mode = str(pending.get("mode") or "text")
        user_text = str(text or "")
        if mode == "form":
            raw_fields = (pending.get("values") or {}) if use_defaults else (
                fields if isinstance(fields, dict) else (value if isinstance(value, dict) else {}))
            schema_keys = set()
            for f_key in (pending.get("fields") or []):
                if isinstance(f_key, dict) and f_key.get("key"):
                    schema_keys.add(str(f_key["key"]))
            from host.task_runtime import form_field_labels
            schema_keys |= set(form_field_labels(pending.get("form_schema") or {}).keys())
            ignored = [str(k) for k in (raw_fields or {}).keys() if schema_keys and str(k) not in schema_keys]
            ok = bool(run.handle.answer_checkpoint(dict(raw_fields or {}), user_text))
            return {"ok": ok, "status": run.status if ok else "waiting",
                    "kept_open": not ok, "ignored_keys": ignored}
        if mode == "choice":
            matched = value if value is not None else user_text
            for opt in pending.get("options") or []:
                if isinstance(opt, dict):
                    if user_text and user_text in (str(opt.get("label") or ""), str(opt.get("value") or "")):
                        matched = opt.get("value", user_text)
                        break
                    if value is not None and str(opt.get("value") or "") == str(value):
                        matched = opt.get("value", value)
                        break
                elif user_text and str(opt) == user_text:
                    matched = opt
                    break
            ok = bool(run.handle.answer_checkpoint(matched, user_text or str(matched or "")))
            return {"ok": ok, "status": run.status}
        v = value if value is not None else user_text
        ok = bool(run.handle.answer_checkpoint(v, user_text))
        return {"ok": ok, "status": run.status}

    def import_form_input(self, sid: str, filename: str) -> dict:
        d, _meta = self._task_checked(sid)
        name = _pure_name(filename)
        if Path(name).suffix.lower() != ".py":
            raise ValueError("请上传并导入 .py 参数文件")
        run = self.runs.get(sid)
        if run is None or run.handle is None or not run.alive:
            raise ConflictError("该会话没有等待中的任务（可能已结束或服务已重启）")
        pending = run.handle.pending_checkpoint
        if not pending or pending.get("mode") != "form":
            raise ConflictError("当前检查点不是参数表单，无法导入 input_data.py")
        src = Path(d) / "uploads" / name
        if not src.is_file():
            raise NotFoundError(f"uploads/{name} 不存在：请先上传文件")
        entry = run.task_def if run.task_def.get("pkg_dir") else (fw.get_task(run.task_id) or {})
        try:
            values, notes = fw.parse_task_form_import(entry, name, _read_text_tolerant(src))
        except Exception as e:
            raise ValueError(f"解析 {name} 失败：{type(e).__name__}: {e}")
        result = run.handle.apply_form_import(values, notes, source_name=name)
        out = dict(result or {})
        out.setdefault("ok", True)
        out["filename"] = name
        out["values"] = out.get("values") or {}
        out.setdefault("notes", list(notes or []))
        return out

    # ---------------- Manager 门面 ----------------
    def manager_state(self, sid: str, user: str = "admin") -> dict:
        return self.manager.state(sid, user=user)

    def iter_manager_events(self, sid: str, message: str, user: str = "admin"):
        return self.manager.iter_events(sid, message, user=user)

    def cancel_relay(self, sid: str, relay_id: str, user: str = "admin") -> dict:
        return self.manager.cancel_relay(sid, relay_id, user=user)

    # ---------------- chat 会话与 AgentRunner 管理 ----------------
    def create_chat_session(self, owner: str = "admin", title: str = "") -> dict:
        meta = self.store.create("chat", owner=str(owner or "admin"), title=str(title or "新对话"))
        sid = meta["sid"]
        self.store.update_meta("chat", sid, messages=[], total_prompt=0, total_completion=0,
                               usage_estimated=False)
        return {"ok": True, "session_id": sid, "sid": sid}

    def peek_chat_runner(self, sid: str):
        with self._chat_lock:
            return self.chat_runners.get(sid)

    def get_chat_runner(self, sid: str):
        kind, sdir, meta = self.meta_of(sid)
        if kind != "chat":
            raise ValueError("chat 对话接口只支持 kind=chat 会话")
        with self._chat_lock:
            runner = self.chat_runners.get(sid)
            if runner is None:
                from chat.action_agent import AgentRunner
                runner = AgentRunner(skills_folder=str(CHAT_DIR / "skills"),
                                     nouns_folder=str(CHAT_DIR / "nouns"),
                                     zwcad_bindings=meta.get("zwcad_bindings") or [])
                runner.reset_messages(_load_messages(meta.get("messages")))
                self.chat_runners[sid] = runner
            runner.set_zwcad_bindings(meta.get("zwcad_bindings") or [])
            runner.set_inbox_hook(lambda: self._drain_chat_inbox(sid))
            return runner

    def _drain_chat_inbox(self, sid: str) -> list[str]:
        texts = self.manager.relay.drain(sid, info={"via": "chat_inbox_hook"})
        if texts:
            self.manager.persist(sid)
        return texts

    def _notify_chat_listeners(self, sid: str, ev: dict) -> None:
        with self._chat_lock:
            listeners = list(self.chat_listeners.get(sid) or ())
        for cb in listeners:
            try:
                cb(ev)
            except Exception:
                pass

    def _run_chat_turn(self, sid: str, message: str, image_urls: list,
                       emit_event=None, runner=None) -> dict:
        """在后台工作线程里执行一轮对话并落盘 session.json。"""
        kind, sdir, meta = self.meta_of(sid)
        if kind != "chat":
            raise ValueError("chat 对话接口只支持 kind=chat 会话")
        from chat.tools import bind_session_for_thread, bind_zwcad_bindings_for_thread
        bind_session_for_thread(sdir)
        bind_zwcad_bindings_for_thread(meta.get("zwcad_bindings") or [])

        def on_ev(ev):
            # emit_event 会把事件规范化（补下载链接 sid）后返回；推给 SSE 监听器的必须是这一份，
            # 否则前端拿到 agent 拼的 /download/{filename}（缺 sid）会 404。
            out = ev
            if emit_event:
                out = emit_event(ev) or ev
            self._notify_chat_listeners(sid, out)

        result_info = {}
        try:
            ret = runner.run_turn(message, image_urls=list(image_urls or []), on_event=on_ev)
            result_info["text"] = ret
        except Exception as e:  # noqa: BLE001
            result_info["error"] = str(e)
            on_ev({"type": "error", "content": str(e)})
        finally:
            # 持久化完整 messages（图片 base64 降级占位）、turns 与累计 token
            with self._chat_lock:
                fresh = self.store.read_meta("chat", sid) or meta
                turns = list(fresh.get("turns") or [])
                total_prompt = int(fresh.get("total_prompt") or 0)
                total_completion = int(fresh.get("total_completion") or 0)
            # 从本轮 final_answer 汇总 usage（AgentRunner 已发在事件里）
            # 若调用方未传统计，这里用 runner 最近一轮估算兜底由 server 汇总精确值后补写。
            result_info["messages"] = _dump_messages(getattr(runner, "messages", []) or [])
            result_info["runner"] = runner
            result_info["session_dir"] = sdir
        return result_info

    def save_chat_result(self, sid: str, runner, turn_record: dict | None,
                         prompt_tokens: int, completion_tokens: int,
                         stopped_usage: dict | None = None,
                         last_llm: dict | None = None) -> dict:
        with self._chat_lock:
            meta = self.store.read_meta("chat", sid)
            turns = list(meta.get("turns") or [])
            tp = int(meta.get("total_prompt") or 0) + int(prompt_tokens or 0)
            tc = int(meta.get("total_completion") or 0) + int(completion_tokens or 0)
            if turn_record is not None:
                rec = dict(turn_record)
                rec["index"] = len(turns) + 1
                turns.append(rec)
            meta.update({
                "messages": _dump_messages(getattr(runner, "messages", []) or []),
                "turns": turns,
                "total_prompt": tp,
                "total_completion": tc,
                "usage_estimated": _turns_estimated(turns),
                "inflight_turn": None,
            })
            # 顶栏口径是"最近一次调用"：随轮次落盘，刷新后才能恢复同一组数字
            if last_llm:
                meta["last_llm"] = dict(last_llm)
            if meta.get("title") in ("", "新对话") and turn_record and turn_record.get("user_text"):
                meta["title"] = str(turn_record["user_text"]).strip()[:24] or "新对话"
            self.store.save_meta("chat", sid, meta)
            return meta

    def chat_event_log(self, sid: str) -> TaskEventLog:
        with self._chat_lock:
            log = self._chat_logs.get(sid)
            if log is None:
                kind, d = self.store.find_dir(sid)
                if kind != "chat":
                    raise ValueError("chat 事件日志只支持 kind=chat 会话")
                log = TaskEventLog(d)
                self._chat_logs[sid] = log
            return log

    def chat_last_llm(self, sid: str, meta: dict | None = None) -> dict | None:
        """最近一次模型调用的用量（顶栏口径）。旧会话没落过 last_llm 时从事件日志回捞一条。"""
        meta = meta if meta is not None else self.store.read_meta("chat", sid)
        hit = meta.get("last_llm")
        if isinstance(hit, dict) and (hit.get("prompt_tokens") or hit.get("output_tokens")):
            return hit
        try:
            for ev in reversed(self.chat_event_log(sid).read_all()):
                if ev.get("type") == "llm_speed":
                    return _last_llm_payload(ev)
        except Exception:
            pass
        return None

    def add_chat_listener(self, sid: str, cb) -> None:
        with self._chat_lock:
            self.chat_listeners.setdefault(sid, set()).add(cb)

    def remove_chat_listener(self, sid: str, cb) -> None:
        with self._chat_lock:
            listeners = self.chat_listeners.get(sid)
            if listeners is not None:
                listeners.discard(cb)
                if not listeners:
                    self.chat_listeners.pop(sid, None)

    def is_chat_turning(self, sid: str) -> bool:
        with self._chat_lock:
            if sid in self._chat_turning:
                return True
            runner = self.chat_runners.get(sid)
            return bool(runner is not None and getattr(runner, "busy", False))

    @staticmethod
    def _chat_display_text(message: str) -> str:
        t = str(message or "")
        idx = t.find("\n\n[系统提示")
        if idx != -1:
            t = t[:idx]
        if t.startswith("[selected:") and "] " in t[:240]:
            t = t.split("] ", 1)[1]
        return t.strip()

    def start_chat_turn(self, sid: str, message: str, image_urls: list,
                        user_attachments: list | None = None) -> dict:
        """启动一轮 chat 对话：生命周期与落盘归后台 worker 所有，SSE 断开不影响保存。"""
        if not self.try_acquire_chat_turn(sid):
            raise ConflictError("Agent 正在处理上一轮请求，请稍候。")
        try:
            meta = self.store.read_meta("chat", sid)
            disp = self._chat_display_text(message)
            inflight = {
                "user_text": message, "display_text": disp,
                "user_attachments": list(user_attachments or []),
                "started_at": time.time(), "agent_text": "", "active": True,
            }
            fields = {"inflight_turn": inflight}
            if meta.get("title") in ("", "新对话"):
                fields["title"] = (disp.replace("\n", " ").strip()[:24] or "新对话")
            self.store.update_meta("chat", sid, **fields)
            t = threading.Thread(target=self._chat_turn_worker,
                                 args=(sid, message, list(image_urls or []), inflight),
                                 daemon=True, name=f"chat-turn-{sid}")
            with self._chat_lock:
                self._chat_threads[sid] = t
            t.start()
        except Exception:
            self.release_chat_turn(sid)
            raise
        return {"ok": True, "session_id": sid}

    def _chat_turn_worker(self, sid: str, message: str, image_urls: list, inflight: dict) -> None:
        from urllib.parse import quote
        from chat.tools import bind_session_for_thread, bind_zwcad_bindings_for_thread
        kind, sdir, meta = self.meta_of(sid)
        log = self.chat_event_log(sid)
        runner = None
        parts: list[str] = []
        final_text = ""
        downloads: list = []
        presented: list[dict] = []
        usage_final: dict = {}
        turn_elapsed = 0.0
        saw_final = False
        stream_prompt = stream_completion = 0
        stopped_usage = None
        last_snap = 0.0
        last_llm: dict = {}
        t_start = time.time()

        def on_ev(ev):
            """落盘前的事件规范化：补 turn_start 的用户原文、给下载链接补会话 id、记最近一次调用用量。

            返回规范化后的副本，调用方要把这一份推给 SSE 监听器。
            """
            nonlocal downloads, usage_final, turn_elapsed, saw_final, final_text
            nonlocal stream_prompt, stream_completion, stopped_usage, last_snap, last_llm
            ev = dict(ev)
            etype = ev.get("type")
            if etype == "turn_start":
                ev.update({"user_text": message,
                           "display_text": inflight.get("display_text") or message,
                           "user_attachments": inflight.get("user_attachments") or []})
            elif etype == "thinking":
                parts.append(str(ev.get("content") or ""))
            elif etype == "final_answer":
                saw_final = True
                final_text = str(ev.get("content") or "")
                turn_elapsed = float(ev.get("elapsed_sec") or 0.0)
                usage_final = dict(ev.get("usage") or {})
                downloads = _normalize_chat_downloads(sid, ev.get("downloads"))
                ev["downloads"] = downloads
            elif etype == "tool_result" and ev.get("name") == "present" and not ev.get("error"):
                for f in _parse_present_files(ev.get("content")):
                    _upsert_present_file(presented, f)
            elif etype == "llm_speed":
                stream_prompt = int(ev.get("turn_prompt_tokens") or 0) or stream_prompt
                stream_completion = int(ev.get("turn_output_tokens") or 0) or stream_completion
                last_llm = _last_llm_payload(ev)
            elif etype == "stopped":
                su = ev.get("usage") or {}
                stopped_usage = {"prompt": int(su.get("prompt") or 0),
                                 "completion": int(su.get("completion") or 0)}
            try:
                log.append(ev)
                if etype not in ("thinking", "reasoning"):
                    log.flush()
            except Exception:
                pass
            now = time.time()
            if now - last_snap >= 2.0 and (parts or etype in ("tool_result", "error")):
                last_snap = now
                try:
                    snap = dict(inflight)
                    snap["agent_text"] = "".join(parts)
                    self.store.update_meta("chat", sid, inflight_turn=snap)
                except Exception:
                    pass
            return ev

        try:
            bind_session_for_thread(sdir)
            bind_zwcad_bindings_for_thread(meta.get("zwcad_bindings") or [])
            runner = self.get_chat_runner(sid)
            self._run_chat_turn(sid, message, image_urls, emit_event=on_ev, runner=runner)
        except Exception as e:  # noqa: BLE001
            self._notify_chat_listeners(sid, on_ev({"type": "error", "content": str(e)}))
        finally:
            try:
                log.flush()
                p = int(usage_final.get("prompt") or stream_prompt)
                c = int(usage_final.get("completion") or stream_completion)
                if stopped_usage is not None and not usage_final and not parts:
                    self.save_chat_result(sid, runner, None,
                                          stopped_usage["prompt"], stopped_usage["completion"],
                                          last_llm=last_llm)
                else:
                    p = int(usage_final.get("prompt") or (stopped_usage or {}).get("prompt") or p)
                    c = int(usage_final.get("completion") or (stopped_usage or {}).get("completion") or c)
                    est = bool(usage_final.get("estimated"))
                    usage = {"prompt": p, "completion": c, "total": p + c, "estimated": est}
                    turn_record = {
                        "ts": time.time(),
                        "elapsed_sec": round(turn_elapsed or (time.time() - t_start), 2),
                        "usage": usage, "user_text": message,
                        "user_attachments": inflight.get("user_attachments") or [],
                        "agent_text": (final_text if saw_final else "".join(parts)),
                        "agent_downloads": downloads,
                        "presented_files": [dict(f) for f in presented],
                    }
                    self.save_chat_result(sid, runner, turn_record, p, c, last_llm=last_llm)
            except Exception:
                try:
                    self.store.update_meta("chat", sid, inflight_turn=None)
                except Exception:
                    pass
            end_ev = {"type": "chat_turn_end"}
            try:
                log.append(end_ev)
                log.flush()
            except Exception:
                pass
            self._notify_chat_listeners(sid, end_ev)
            self.release_chat_turn(sid)
            with self._chat_lock:
                self._chat_threads.pop(sid, None)

    def _start_chat_relay_turn(self, sid: str, text: str) -> bool:
        """chat 空闲时把排队的 Manager 中继立即作为新指令起一轮对话。"""
        kind, _d = self.store.find_dir(sid)
        if kind != "chat" or self.is_chat_turning(sid):
            return False
        with self._chat_lock:
            runner = self.chat_runners.get(sid)
            if runner is not None and getattr(runner, "busy", False):
                return False
        texts = self.manager.relay.drain(sid, info={"via": "chat_immediate_turn"})
        self.manager.persist(sid)
        combined = "\n".join(str(t) for t in (texts or [text]) if str(t or "").strip())
        try:
            self.start_chat_turn(sid, combined, [], [])
            return True
        except Exception:
            return False

    def try_acquire_chat_turn(self, sid: str) -> bool:
        with self._chat_lock:
            if sid in self._chat_turning:
                return False
            runner = self.chat_runners.get(sid)
            if runner is not None and getattr(runner, "busy", False):
                return False
            self._chat_turning.add(sid)
            return True

    def release_chat_turn(self, sid: str) -> None:
        with self._chat_lock:
            self._chat_turning.discard(sid)

    def delete_session(self, sid: str) -> tuple[bool, bool]:
        kind, d, _meta = self.meta_of(sid)
        run = self.runs.get(sid)
        if run is not None:
            run.deleted = True
            if run.alive and run.handle is not None:
                try:
                    run.handle.request_stop()
                except Exception:
                    pass
            with self._runs_lock:
                self.runs.pop(sid, None)
        with self._chat_lock:
            r = self.chat_runners.pop(sid, None)
            self.chat_listeners.pop(sid, None)
        if r is not None:
            try:
                r.stop()
            except Exception:
                pass
        ok = self.store.remove(kind, sid)
        cleaned = ok and not Path(d).exists()
        return True, cleaned

    def shutdown(self) -> None:
        for run in list(self.runs.values()):
            if run.alive and run.handle is not None:
                try:
                    run.handle.request_stop()
                except Exception:
                    pass
        with self._chat_lock:
            runners = list(self.chat_runners.values())
        for r in runners:
            try:
                r.stop()
            except Exception:
                pass
