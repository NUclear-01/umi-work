"""ManagerService：双路（chat/task）旁路助手对话循环、RelayQueue 与持久化。"""

from __future__ import annotations

import json
import threading
from pathlib import Path

from host import llm_config
from host.manager.harness import SYSTEM_PROMPT, build_chat_brief, build_task_brief, phase_label
from host.manager.relay import RelayQueue

TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "get_status",
            "description": "查询当前会话目标的精简状态摘要（任务 Tracker brief / chat 忙闲状态）。",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_activity_lines",
            "description": "查询最近若干条非空任务过程摘要行（短文本，不含大日志或完整思考正文）。",
            "parameters": {
                "type": "object",
                "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 10}},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_relay",
            "description": "把用户明确具体的补充说明/指示/提案放入中继队列转达给运行中的作业进程（表述模糊时先追问；任务停在检查点等用户选择时禁用，须引导用户去主进程直接作答）。",
            "parameters": {
                "type": "object",
                "properties": {"text": {"type": "string", "description": "要转达的明确补充内容"}},
                "required": ["text"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_relay",
            "description": "按 relay_id 原子撤销一条仍处于 queued 状态的中继；已 delivered 的不可撤回，须如实告知用户。",
            "parameters": {
                "type": "object",
                "properties": {"relay_id": {"type": "string"}},
                "required": ["relay_id"],
                "additionalProperties": False,
            },
        },
    },
]

__all__ = ["ManagerService", "TOOL_SCHEMAS"]


class ManagerService:
    """管理每个会话的 RelayQueue、按 (target_sid, username) 隔离的对话历史与 4 工具循环。

    可注入 ``client``（带 ``chat.completions.create`` 的假/真客户端）便于离线脚本化测试。
    """

    def __init__(self, services=None, store=None, relay: RelayQueue | None = None,
                 client=None, model: str | None = None, client_factory=None,
                 on_chat_idle_relay=None):
        self.services = services
        self.store = store or getattr(services, "store", None)
        self.relay = relay or RelayQueue()
        self.client = client
        self.model = model
        self.client_factory = client_factory
        self.on_chat_idle_relay = on_chat_idle_relay
        self.histories: dict[tuple[str, str], list[dict]] = {}
        self._locks: dict[tuple[str, str], threading.Lock] = {}
        self._guard = threading.RLock()
        self._loaded: set[str] = set()
        self._owned_ids: dict[str, str] = {}  # 防止不同会话持久化的 r1 在共享 _by_id 互相覆盖
        self._id_counter = 10_000_000

    # ---------------- 持久化 ----------------
    def _manager_file(self, sid: str) -> Path | None:
        if self.store is None:
            return None
        kind, d = self.store.find_dir(sid)
        return (Path(d) / "manager_state.json") if kind and d else None

    def _ensure_loaded(self, sid: str) -> None:
        with self._guard:
            if sid in self._loaded:
                return
            self._loaded.add(sid)
            p = self._manager_file(sid)
            if not p or not p.is_file():
                return
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                return
            rdata = data.get("relay") or {}
            items = []
            for it in rdata.get("items") or []:
                if not isinstance(it, dict) or not it.get("id"):
                    continue
                cp = dict(it)
                iid = str(cp["id"])
                if iid in self._owned_ids and self._owned_ids[iid] != sid:
                    self._id_counter += 1
                    iid = f"r{self._id_counter}"
                    cp["id"] = iid
                self._owned_ids[iid] = sid
                items.append(cp)
            self.relay.import_target(sid, {"items": items, "seq": rdata.get("seq", 0)})
            for uid, msgs in (data.get("history") or {}).items():
                if isinstance(msgs, list):
                    self.histories[(sid, str(uid))] = [dict(m) for m in msgs if isinstance(m, dict)][-12:]

    def persist(self, sid: str) -> None:
        try:
            self._ensure_loaded(sid)
            p = self._manager_file(sid)
            if not p:
                return
            with self._guard:
                hist = {u: list(v)[-12:] for (t, u), v in self.histories.items() if t == sid}
                for it in self.relay.list_items(sid, 100):
                    self._owned_ids[str(it["id"])] = sid
                payload = {"relay": self.relay.export_target(sid), "history": hist}
            tmp = p.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(p)
        except Exception:
            pass  # 尽力持久化，绝不阻塞业务

    # ---------------- 状态与工具 ----------------
    def state(self, sid: str, user: str = "admin") -> dict:
        self._ensure_loaded(sid)
        phase, brief = "idle", {}
        runner = None
        if self.services is not None:
            kind, _d = self.store.find_dir(sid) if self.store else (None, None)
            if kind == "task":
                st = self.services.get_task_state(sid)
                brief = self._task_brief_dict(sid, st)
                phase = str(brief.get("phase") or st.get("status") or "idle")
                if phase not in ("idle", "chain", "awaiting", "done", "stopped", "failed"):
                    phase = {"running": "chain", "waiting": "awaiting", "created": "idle"}.get(phase, phase)
            else:
                runner = self.services.peek_chat_runner(sid)
                busy = bool(runner is not None and getattr(runner, "busy", False))
                phase = "busy" if busy else "chat"
                brief = self.chat_brief(sid)
        active = False
        if self.services is not None:
            run = self.services.runs.get(sid)
            active = bool(run is not None and run.alive)
        snap = self.relay.snapshot(sid, active=active or phase == "busy")
        snap.pop("seq", None)
        with self._guard:
            hist = [dict(h) for h in list(self.histories.get((sid, str(user or "admin"))) or [])[-20:]]
        return {"phase": phase, "phase_label": phase_label(phase), "relay": snap, "brief": brief, "history": hist}

    def chat_brief(self, sid: str) -> dict:
        meta = self.store.read_meta("chat", sid) if self.store else {}
        runner = self.services.peek_chat_runner(sid) if self.services else None
        busy = bool(runner is not None and getattr(runner, "busy", False))
        return build_chat_brief(busy, meta)

    def _task_brief_dict(self, sid: str, st: dict | None = None) -> dict:
        st = st or self.services.get_task_state(sid)
        tracker = self._tracker_for(sid, st)
        return build_task_brief(tracker, st, self.services.get_task_activity(sid, 10))

    def _tracker_for(self, sid: str, st: dict):
        run = self.services.runs.get(sid) if self.services else None
        if run is not None:
            # 用持久化/内存事件流重放到 Tracker（纯计算，保证与状态一致）
            events = run.all_events()
        else:
            kind, d = self.store.find_dir(sid) if self.store else (None, None)
            from host.session_store import TaskEventLog
            events = TaskEventLog(d).read_all() if kind and d else []
        entry = {}
        task_id = st.get("task_id") or ""
        if task_id:
            try:
                from framework import api as fw
                entry = fw.get_task(task_id) or {}
            except Exception:
                entry = {}
        from framework import api as fw
        try:
            tracker = fw.resolve_status_tracker(entry)()
        except Exception:
            tracker = fw.resolve_status_tracker({})()
        data_snap = st.get("data") or None
        for ev in events:
            try:
                tracker.feed(ev, data_snap if ev.get("type") == "task_data" else None)
            except Exception:
                pass
        return tracker

    def get_activity(self, sid: str, limit: int = 10) -> list[str]:
        limit = max(1, min(int(limit or 10), 50))
        if self.services is not None:
            kind, _ = self.store.find_dir(sid) if self.store else (None, None)
            if kind == "task":
                return self.services.get_task_activity(sid, limit)
        meta = self.store.read_meta("chat", sid) if self.store else {}
        lines = []
        for t in (meta.get("turns") or [])[-limit:]:
            txt = str(t.get("user_text") or "").strip()
            if txt:
                lines.append("用户：" + txt[:120])
        return lines

    def propose_relay(self, sid: str, text: str, user: str = "admin") -> dict:
        self._ensure_loaded(sid)
        kind, _ = self.store.find_dir(sid) if self.store else (None, None)
        if kind == "task" and self.services is not None:
            st = self.services.get_task_state(sid)
            cp = st.get("checkpoint") if isinstance(st.get("checkpoint"), dict) else None
            if cp and str(st.get("status") or "") == "waiting":
                return {
                    "ok": False,
                    "blocked_by_checkpoint": True,
                    "error": "任务正阻塞在检查点等待用户本人直接在主进程作答，Manager 中继无法送达也不能代收代交选项。",
                    "checkpoint": {"mode": cp.get("mode", "text"),
                                   "prompt": str(cp.get("prompt") or "")[:200],
                                   "options": cp.get("options") or []},
                    "guidance": "请引导用户到主进程的检查点选项卡片或下方任务输入框直接选择/填写；不要把选项先收给 Manager 再转交。",
                }
        res = self.relay.propose(sid, text)
        self._note_owned(sid)
        delivered_info = None
        # chat 空闲时立即可起新一轮对话（ drained 后标记 delivered 并附投递方式 ）
        kind, _ = self.store.find_dir(sid) if self.store else (None, None)
        if res.get("ok") and kind == "chat" and self.on_chat_idle_relay is not None:
            try:
                # 回调内部负责把该会话 queued 项原子 drain 并启动后台 run_turn
                started = self.on_chat_idle_relay(sid, text)
                if started:
                    item = self._item_by_id(sid, res.get("relay_id"))
                    st_now = (item or {}).get("status")
                    res["status"] = st_now or res.get("status")
                    delivered_info = {"immediate_turn": True}
            except Exception as e:
                delivered_info = {"immediate_turn": False, "error": str(e)[:120]}
        res["delivery"] = delivered_info
        self.persist(sid)
        return res

    def cancel_relay(self, sid: str, relay_id: str, user: str = "admin") -> dict:
        self._ensure_loaded(sid)
        res = self.relay.cancel(sid, relay_id)
        self.persist(sid)
        return res

    def _item_by_id(self, sid: str, relay_id: str) -> dict | None:
        for it in self.relay.list_items(sid, 100):
            if it.get("id") == relay_id:
                return it
        return None

    def _note_owned(self, sid: str) -> None:
        for it in self.relay.list_items(sid, 100):
            self._owned_ids[str(it["id"])] = sid

    def _execute_tool(self, sid: str, user: str, name: str, args: dict) -> tuple[dict, dict | None]:
        args = args if isinstance(args, dict) else {}
        if name == "get_status":
            if self.store and self.store.kind_of(sid) == "chat":
                return {"ok": True, "brief": self.chat_brief(sid)}, None
            st = self.services.get_task_state(sid) if self.services else {}
            return {"ok": True, "brief": self._task_brief_dict(sid, st)}, None
        if name == "get_activity_lines":
            try:
                lim = int(args.get("limit") or 10)
            except (TypeError, ValueError):
                lim = 10
            return {"ok": True, "lines": self.get_activity(sid, lim)}, None
        if name == "propose_relay":
            res = self.propose_relay(sid, str(args.get("text") or ""), user=user)
            action = {"type": "propose_relay", "ok": bool(res.get("ok")), "result": res,
                      "relay_id": res.get("relay_id"), "status": res.get("status")}
            return res, action
        if name == "cancel_relay":
            res = self.cancel_relay(sid, str(args.get("relay_id") or ""), user=user)
            action = {"type": "cancel_relay", "ok": bool(res.get("ok")), "result": res,
                      "relay_id": args.get("relay_id"), "status": res.get("status") or res.get("reason")}
            return res, action
        return {"ok": False, "error": f"未知工具 {name}"}, None

    # ---------------- 模型循环 ----------------
    def _resolve_client(self):
        if self.client is not None:
            return self.client, (self.model or "manager-model")
        cfg = {}
        raw_multi = llm_config.config_store.read_section("multi_llm") if hasattr(llm_config, "config_store") else {}
        # 优先 llm3（显式配了 model），其次 llm1，再回退主 llm
        for role in ("llm3", "llm1"):
            r = llm_config.get_multi_llm_raw(role)
            if r.get("model"):
                full = llm_config.get_multi_llm_config().get(role, {})
                cfg = {**full, **{k: r[k] for k in ("base_url", "model", "api_key") if r.get(k)}}
                break
        if not cfg:
            cfg = llm_config.get_llm_config()
        if self.client_factory is not None:
            made = self.client_factory(cfg)
            if isinstance(made, tuple):
                return made[0], made[1].get("model") or cfg.get("model")
            return made, cfg.get("model")
        from openai import OpenAI
        import httpx
        client = OpenAI(api_key=cfg.get("api_key") or "not-needed",
                        base_url=cfg.get("base_url") or "http://127.0.0.1:8000/v1",
                        timeout=float(cfg.get("timeout") or 120.0), max_retries=0,
                        http_client=httpx.Client(trust_env=False))
        return client, cfg.get("model")

    def _context_message(self, sid: str) -> str:
        st = self.state(sid)
        return (SYSTEM_PROMPT + "\n\n【当前目标精简上下文】\n"
                + json.dumps(st.get("brief") or {}, ensure_ascii=False)
                + f"\n当前会话中继队列 pending={st['relay'].get('pending')}；"
                  "最近的 relay items（id/status/摘要）：\n"
                + "\n".join(f"- {it.get('id')} [{it.get('status')}] {str(it.get('text', ''))[:60]}"
                            for it in st["relay"].get("items", [])[-8:]))

    def _run_loop(self, sid: str, user: str, message: str) -> tuple[str, dict | None]:
        self._ensure_loaded(sid)
        key = (sid, user)
        client, model = self._resolve_client()
        with self._guard:
            hist = list(self.histories.get(key) or [])
        messages = [{"role": "system", "content": self._context_message(sid)}]
        for m in hist[-12:]:
            if m.get("role") in ("user", "assistant") and m.get("content"):
                messages.append({"role": m["role"], "content": str(m["content"])})
        messages.append({"role": "user", "content": str(message)})

        last_action = None
        final_text = ""
        for _round in range(5):
            resp = client.chat.completions.create(
                model=model, messages=messages, tools=TOOL_SCHEMAS,
                tool_choice="auto", stream=False,
            )
            choice = (resp.choices or [None])[0]
            msg = getattr(choice, "message", None)
            if msg is None:
                break
            tool_calls = list(getattr(msg, "tool_calls", None) or [])
            if not tool_calls:
                final_text = str(getattr(msg, "content", "") or "").strip()
                break
            tc_dicts = []
            for tc in tool_calls:
                tc_dicts.append({
                    "id": tc.id, "type": "function",
                    "function": {"name": tc.function.name,
                                 "arguments": tc.function.arguments or "{}"},
                })
            messages.append({"role": "assistant", "content": msg.content or "",
                             "tool_calls": tc_dicts})
            for tc in tool_calls:
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except Exception:
                    args = {}
                out, action = self._execute_tool(sid, user, tc.function.name, args)
                if action is not None:
                    last_action = action
                messages.append({"role": "tool", "tool_call_id": tc.id,
                                 "content": json.dumps(out, ensure_ascii=False, default=str)})

        # 确定性回执：模型若没说清或说反，补上不可争辩的真实队列状态
        if last_action is not None:
            truth = self._receipt_text(last_action)
            if truth and truth not in final_text:
                final_text = (final_text + "\n" if final_text else "") + truth
        if not final_text:
            final_text = "已处理，但模型暂未给出文字说明；可再问我一次当前进度。"

        with self._guard:
            turns = self.histories.setdefault(key, [])
            turns.extend([{"role": "user", "content": str(message)},
                          {"role": "assistant", "content": final_text}])
            del turns[:-12]
        self.persist(sid)
        return final_text, last_action

    @staticmethod
    def _receipt_text(action: dict) -> str:
        res = action.get("result") or {}
        if action.get("type") == "propose_relay":
            if not action.get("ok"):
                if res.get("blocked_by_checkpoint"):
                    return ("回执：未投递任何中继。当前任务阻塞在检查点等待你本人直接在主进程作答，"
                            "Manager 不代收代交检查点选项——请到主进程检查点卡片或下方任务输入框直接选择。")
                return f"这条补充没能放入中继队列：{res.get('error') or '内容为空'}"
            if res.get("status") == "delivered":
                return "回执：这条补充已立即投递给对话助手，作为新一轮指令开始执行。"
            return f"回执：补充已进入中继队列（编号 {action.get('relay_id')}，状态：排队待投递），对方下一轮模型请求前会取走。"
        if action.get("type") == "cancel_relay":
            if action.get("ok"):
                return f"回执：编号 {action.get('relay_id')} 的中继已成功撤回。"
            reason = res.get("reason")
            if reason == "already_delivered":
                return "回执：对方已经取走这条消息，无法撤回；如需纠正可以再发一条补充说明。"
            return f"回执：撤回未成功——{res.get('error') or '未找到对应中继'}"
        return ""

    def iter_events(self, sid: str, message: str, user: str = "admin"):
        """生成器：turn_start →（可选 thinking）→ final_answer / error。"""
        try:
            yield {"type": "turn_start"}
            text, action = self._run_loop(sid, user, message)
            ev = {"type": "final_answer", "content": text}
            if action is not None:
                ev["action"] = action
            yield ev
        except Exception as e:  # noqa: BLE001
            yield {"type": "error", "content": f"Manager 暂时答不上来（{type(e).__name__}: {e}）"}
