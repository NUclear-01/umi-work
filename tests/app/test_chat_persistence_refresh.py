"""chat 中途刷新/断连不丢历史、续流接口、Manager 历史恢复与并发原子写测试。"""

from __future__ import annotations

import http.client
import json
import socket
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "task"))

from langchain_core.messages import AIMessage, HumanMessage

from host.auth import AuthManager, hash_password
from host.session_store import SessionStore

from tests.support import ScriptedLLM, temp_dir


class BlockingFakeRunner:
    """模拟流式 chat runner：先吐部分推理与正文后阻塞，直到放行才发 final_answer。"""

    def __init__(self):
        self.messages = []
        self.busy = False
        self.gate = threading.Event()
        self.first_chunk_sent = threading.Event()

    def set_zwcad_bindings(self, _b):
        pass

    def set_inbox_hook(self, _fn):
        pass

    def reset_messages(self, msgs):
        self.messages = list(msgs or [])

    def stop(self):
        self.gate.set()

    def run_turn(self, user_input, image_urls=None, on_event=None):
        self.busy = True
        self.messages.append(HumanMessage(content=user_input))

        def emit(t, payload):
            if on_event:
                on_event({"type": t, **payload})

        try:
            emit("turn_start", {})
            emit("reasoning", {"content": "先想一下方案…"})
            emit("thinking", {"content": "这是写到一半的正文"})
            self.first_chunk_sent.set()
            self.gate.wait(timeout=20)
            final = "这是最终完整回答"
            emit("thinking", {"content": "（后半段）"})
            emit("final_answer", {"content": final, "elapsed_sec": 1.25,
                                  "usage": {"prompt": 120, "completion": 40, "estimated": False},
                                  "downloads": []})
            self.messages.append(AIMessage(content=final))
            return final
        finally:
            self.busy = False


def _sse_iter(conn):
    resp = conn.getresponse()
    buf = b""
    while True:
        chunk = resp.read1(4096) if hasattr(resp, "read1") else resp.read(4096)
        if not chunk:
            break
        buf += chunk.replace(b"\r\n", b"\n")
        while b"\n\n" in buf:
            block, buf = buf.split(b"\n\n", 1)
            for line in block.decode("utf-8", errors="replace").split("\n"):
                if line.startswith("data:"):
                    yield json.loads(line[5:].strip()), resp.status
    yield None, resp.status


class ChatPersistenceRefreshTests(unittest.TestCase):
    def setUp(self):
        import uvicorn
        from host.server import create_app
        from host.services import AppServices

        self._cm = temp_dir()
        self.root = self._cm.__enter__()
        self.store = SessionStore(self.root / "chat", self.root / "task")
        self.mem_cfg = {
            "enabled": True,
            "users": {"admin": {"role": "admin", "password_hash": hash_password("pw")}},
        }
        self.auth = AuthManager(config_provider=lambda: dict(self.mem_cfg),
                                config_writer=lambda k, v: self.mem_cfg.__setitem__(k, v))
        self.llm = ScriptedLLM(["你问的是进度，目前在忙。"])
        self.services = AppServices(store=self.store, auth=self.auth,
                                    manager_client=self.llm.factory()[0])
        self.app = create_app(services=self.services)

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.port = port
        cfg = uvicorn.Config(self.app, host="127.0.0.1", port=port, log_level="critical")
        self.uvicorn_server = uvicorn.Server(cfg)
        self._uv_thread = threading.Thread(target=self.uvicorn_server.run, daemon=True)
        self._uv_thread.start()
        deadline = time.monotonic() + 10
        while not self.uvicorn_server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(self.uvicorn_server.started, "测试用 uvicorn 未启动")

        status, headers, body = self._http("POST", "/api/auth/login",
                                           {"username": "admin", "password": "pw"})
        self.assertEqual(status, 200, body)
        self.cookie = headers.get("set-cookie", "").split(";")[0]

    def tearDown(self):
        self.uvicorn_server.should_exit = True
        self._uv_thread.join(timeout=5)
        for r in list(self.services.chat_runners.values()):
            try:
                r.stop()
            except Exception:
                pass
        self._cm.__exit__(None, None, None)

    def _conn(self):
        return http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)

    def _http(self, method, path, payload=None):
        conn = self._conn()
        headers = {"Cookie": getattr(self, "cookie", "")}
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        status = resp.status
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        conn.close()
        return status, hdrs, raw

    def _get_json(self, path):
        status, _h, raw = self._http("GET", path)
        self.assertEqual(status, 200, raw)
        return json.loads(raw.decode("utf-8"))

    def test_mid_turn_refresh_and_sse_disconnect_still_persist_full_turn(self):
        sid = json.loads(self._http("POST", "/api/session", {"kind": "chat"})[2])["session_id"]
        runner = BlockingFakeRunner()
        self.services.chat_runners[sid] = runner

        # 1. 真实 TCP 连上 POST SSE，读到流式正文前几条后立刻硬断 socket（等价于 Ctrl+F5）
        conn1 = self._conn()
        body = json.dumps({"message": "写一个会跳的球"}, ensure_ascii=False).encode("utf-8")
        conn1.request("POST", f"/api/chat/{sid}", body=body, headers={
            "Cookie": self.cookie, "Content-Type": "application/json",
            "Accept": "text/event-stream",
        })
        sse1 = _sse_iter(conn1)
        got_types = []
        for ev, status in sse1:
            self.assertEqual(status, 200)
            if ev:
                got_types.append(ev.get("type"))
                if ev.get("type") == "thinking":
                    break
        conn1.close()  # 立即断开连接，不调用 stop
        self.assertTrue(runner.first_chunk_sent.wait(timeout=2))
        time.sleep(0.2)

        # 2. 断流后立即拉会话详情（模拟刷新后的 GET /session）：用户消息与已吐正文都在
        s_mid = self._get_json(f"/api/session/{sid}")
        self.assertTrue(s_mid["chat_running"], "TCP 断开后 worker 必须继续在后台运行")
        self.assertIsNotNone(s_mid["inflight_turn"])
        self.assertEqual(s_mid["inflight_turn"]["display_text"], "写一个会跳的球")
        self.assertTrue(any(e.get("type") == "thinking" for e in s_mid["events"]))
        self.assertNotEqual(self.store.read_meta("chat", sid).get("title"), "新对话")

        # 3. 刷新后的前端改走 GET /api/chat/{sid}/events 续流，期间放行 worker 跑完
        since = len(s_mid["events"])
        resume_types = []
        done_evt = threading.Event()

        def consume_resume():
            c2 = self._conn()
            try:
                c2.request("GET", f"/api/chat/{sid}/events?since={since}",
                           headers={"Cookie": self.cookie, "Accept": "text/event-stream"})
                for ev, _st in _sse_iter(c2):
                    if ev is None or ev.get("type") == "chat_stream_end":
                        break
                    resume_types.append(ev.get("type"))
            finally:
                c2.close()
                done_evt.set()

        t = threading.Thread(target=consume_resume, daemon=True)
        t.start()
        time.sleep(0.5)
        runner.gate.set()
        self.assertTrue(done_evt.wait(timeout=10), "续流必须在 turn 结束后收到 chat_stream_end 并关闭")
        self.assertIn("final_answer", resume_types)
        self.assertIn("chat_turn_end", resume_types)

        deadline = time.monotonic() + 5
        s_after = {}
        while time.monotonic() < deadline:
            s_after = self._get_json(f"/api/session/{sid}")
            if not s_after["chat_running"] and s_after["turns"]:
                break
            time.sleep(0.05)
        self.assertIsNone(s_after["inflight_turn"])
        self.assertEqual(len(s_after["turns"]), 1)
        self.assertEqual(s_after["turns"][0]["user_text"], "写一个会跳的球")
        self.assertEqual(s_after["turns"][0]["agent_text"], "这是最终完整回答")

        # 4. 全新 AppServices 实例（模拟后端重启后重新打开会话）仍能读到完整轮次与 messages
        from host.services import AppServices
        s2 = AppServices(store=self.store, auth=self.auth, manager_client=self.llm.factory()[0])
        self.assertEqual(len(s2.store.read_meta("chat", sid)["turns"]), 1)
        self.assertGreaterEqual(len(self.store.read_meta("chat", sid).get("messages") or []), 2)

    def test_present_files_persist_and_backfill_history(self):
        from host.services import chat_turns_with_presented

        class PresentRunner(BlockingFakeRunner):
            def run_turn(self, user_input, image_urls=None, on_event=None):
                self.busy = True
                self.messages.append(HumanMessage(content=user_input))
                try:
                    on_event({"type": "turn_start"})
                    on_event({"type": "tool_result", "name": "present", "error": False,
                              "content": json.dumps({"files": [
                                  {"path": "a.html", "size": 10, "description": "旧说明"},
                                  {"path": "a.html", "size": 20, "description": "新说明"},
                                  {"path": "b.html", "size": 5}]}, ensure_ascii=False)})
                    on_event({"type": "final_answer", "content": "已交付", "elapsed_sec": 1.0,
                              "usage": {"prompt": 10, "completion": 5}, "downloads": []})
                    self.messages.append(AIMessage(content="已交付"))
                    return "已交付"
                finally:
                    self.busy = False

        sid = json.loads(self._http("POST", "/api/session", {"kind": "chat"})[2])["session_id"]
        self.services.chat_runners[sid] = PresentRunner()
        conn = self._conn()
        body = json.dumps({"message": "给我文件"}, ensure_ascii=False).encode("utf-8")
        conn.request("POST", f"/api/chat/{sid}", body=body, headers={
            "Cookie": self.cookie, "Content-Type": "application/json", "Accept": "text/event-stream",
        })
        for ev, _st in _sse_iter(conn):
            if ev is None or ev.get("type") == "chat_turn_end":
                break
        conn.close()

        deadline = time.monotonic() + 5
        detail = {}
        while time.monotonic() < deadline:
            detail = self._get_json(f"/api/session/{sid}")
            if detail["turns"] and not detail["chat_running"]:
                break
            time.sleep(0.05)
        pf = detail["turns"][0]["presented_files"]
        self.assertEqual([f["path"] for f in pf], ["a.html", "b.html"])
        self.assertEqual(pf[0]["description"], "新说明", "同一文件重复 present 应更新而非重复出卡")
        saved = self.store.read_meta("chat", sid)["turns"][0]
        self.assertEqual(saved["presented_files"], pf, "presented_files 必须落盘到 session.json")

        saved.pop("presented_files")
        meta = self.store.read_meta("chat", sid)
        meta["turns"][0] = saved
        self.store.save_meta("chat", sid, meta)
        healed = self._get_json(f"/api/session/{sid}")["turns"][0]["presented_files"]
        self.assertEqual([f["path"] for f in healed], ["a.html", "b.html"], "旧轮次应从 events.jsonl 回填")

        self.assertEqual(chat_turns_with_presented([{"user_text": "x"}], []), [{"user_text": "x"}])

    def test_manager_history_survives_reload_and_in_state(self):
        sid = json.loads(self._http("POST", "/api/session", {"kind": "chat"})[2])["session_id"]
        status, _h, raw = self._http("POST", f"/api/manager/{sid}/chat", {"message": "现在在干什么？"})
        self.assertEqual(status, 200, raw)
        st = self._get_json(f"/api/manager/{sid}/state")
        roles = [m["role"] for m in st["history"]]
        self.assertEqual(roles, ["user", "assistant"])
        self.assertEqual(st["history"][0]["content"], "现在在干什么？")

        from host.services import AppServices
        s2 = AppServices(store=self.store, auth=self.auth, manager_client=self.llm.factory()[0])
        st2 = s2.manager_state(sid, user="admin")
        self.assertEqual(len(st2["history"]), 2)

    def test_live_final_answer_download_url_carries_sid_and_last_llm_persists(self):
        """agent 拼的下载地址不带会话 id（/download/output.dxf）；推给 SSE 的那份必须已补成
        /download/{sid}/output.dxf，否则前端实时按钮 404（落盘的那份是对的，刷新后才正常）。"""
        dxf_bytes = b"0\nSECTION\n  2\nHEADER\n  0\nENDSEC\n  0\nEOF\n"

        class PinwheelRunner(BlockingFakeRunner):
            def run_turn(self, user_input, image_urls=None, on_event=None):
                self.busy = True
                self.messages.append(HumanMessage(content=user_input))
                try:
                    on_event({"type": "turn_start"})
                    on_event({"type": "llm_speed", "output_tokens": 36, "prompt_tokens": 5809, "cached_tokens": 5720,
                              "gen_sec": 1.157, "tps": 31.11, "estimated": False,
                              "turn_prompt_tokens": 27004, "turn_output_tokens": 454})
                    (self.session_dir / "outputs" / "output.dxf").write_bytes(dxf_bytes)
                    on_event({"type": "llm_speed", "output_tokens": 135, "prompt_tokens": 5849, "cached_tokens": 5804,
                              "gen_sec": 2.5, "tps": 54.0, "estimated": False,
                              "turn_prompt_tokens": 32853, "turn_output_tokens": 589})
                    on_event({"type": "final_answer", "content": "已保存", "elapsed_sec": 3.0,
                              "usage": {"prompt": 32853, "completion": 589},
                              "downloads": [{"filename": "output.dxf", "url": "/download/output.dxf"}]})
                    self.messages.append(AIMessage(content="已保存"))
                    return "已保存"
                finally:
                    self.busy = False

        sid = json.loads(self._http("POST", "/api/session", {"kind": "chat"})[2])["session_id"]
        runner = PinwheelRunner()
        runner.session_dir = self.store.dir_for("chat", sid)
        self.services.chat_runners[sid] = runner
        conn = self._conn()
        body = json.dumps({"message": "画一个纸风车，保存到output.dxf"}, ensure_ascii=False).encode("utf-8")
        conn.request("POST", f"/api/chat/{sid}", body=body, headers={
            "Cookie": self.cookie, "Content-Type": "application/json", "Accept": "text/event-stream",
        })
        finals = []
        for ev, _st in _sse_iter(conn):
            if ev is None or ev.get("type") == "chat_turn_end":
                break
            if ev.get("type") == "final_answer":
                finals.append(ev)
        conn.close()

        self.assertEqual(len(finals), 1)
        dl = finals[0]["downloads"][0]
        self.assertEqual(dl["filename"], "output.dxf")
        self.assertEqual(dl["url"], f"/download/{sid}/output.dxf", "实时流里的下载地址必须带会话 id")
        status, headers, raw = self._http("GET", dl["url"])
        self.assertEqual(status, 200, raw)
        self.assertIn("attachment", headers.get("content-disposition", ""))
        self.assertEqual(raw, dxf_bytes)
        # 落盘的那份与推流一致
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not self._get_json(f"/api/session/{sid}")["turns"]:
            time.sleep(0.05)
        saved = self._get_json(f"/api/session/{sid}")["turns"][0]["agent_downloads"]
        self.assertEqual(saved, finals[0]["downloads"])

        # 顶栏口径是最近一次调用：随轮次落盘，/api/stats 原样给出
        st = self._get_json(f"/api/stats/{sid}")
        self.assertEqual(st["total_prompt_tokens"], 32853, "会话累计仍按轮次累加")
        self.assertEqual(st["last_llm"]["prompt_tokens"], 5849)
        self.assertEqual(st["last_llm"]["output_tokens"], 135)
        self.assertEqual(st["current_speed_tps"], 54.0)
        # 旧会话没落过 last_llm：从事件日志回捞同一条
        meta = self.store.read_meta("chat", sid)
        meta.pop("last_llm")
        self.store.save_meta("chat", sid, meta)
        st2 = self._get_json(f"/api/stats/{sid}")
        self.assertEqual(st2["last_llm"], st["last_llm"])
        # 没有任何模型调用的会话：不臆造
        empty = json.loads(self._http("POST", "/api/session", {"kind": "chat"})[2])["session_id"]
        self.assertIsNone(self._get_json(f"/api/stats/{empty}")["last_llm"])


class SessionStoreConcurrencyTests(unittest.TestCase):
    def test_multi_instance_atomic_update_no_lost_update_no_orphan_tmp(self):
        with temp_dir() as root:
            store1 = SessionStore(root / "chat", root / "task")
            meta = store1.create("chat", owner="admin")
            sid = meta["sid"]
            store2 = SessionStore(root / "chat", root / "task")
            errs = []

            def worker(st, tag):
                try:
                    for i in range(20):
                        # update_meta 内部锁内读改写 + 唯一 tmp + os.replace
                        st.update_meta("chat", sid, last_tag=f"{tag}-{i}")
                        st.save_meta("chat", sid, {**st.read_meta("chat", sid), "seen": i})
                except Exception as e:  # noqa: BLE001
                    errs.append(e)

            threads = [threading.Thread(target=worker, args=(store1 if i % 2 else store2, f"t{i}"))
                       for i in range(8)]
            for t in threads: t.start()
            for t in threads: t.join(timeout=10)
            self.assertEqual(errs, [])
            sdir = store1.dir_for("chat", sid)
            leftovers = list(sdir.glob("*.tmp"))
            self.assertEqual(leftovers, [], f"不应残留 .tmp 文件：{leftovers}")
            self.assertEqual(store1.read_meta("chat", sid).get("last_tag") is not None, True)


if __name__ == "__main__":
    unittest.main()


class ToolArgsStreamTests(unittest.TestCase):
    def test_write_and_present_in_toolnode_pool_use_session_outputs_dir(self):
        from langchain_core.messages import AIMessage
        from langgraph.graph import START, END, StateGraph, MessagesState
        from langgraph.prebuilt import ToolNode
        from chat.tools import bind_session_for_thread, write as write_tool, present as present_tool

        tn = ToolNode([write_tool, present_tool])
        g = StateGraph(MessagesState).add_node("tools", tn).add_edge(START, "tools").add_edge("tools", END).compile()

        with temp_dir() as d:
            sdir = Path(d) / "sess"
            bind_session_for_thread(sdir)
            try:
                r1 = g.invoke({"messages": [AIMessage(content="", tool_calls=[{
                    "name": "write", "id": "c1", "type": "tool_call",
                    "args": {"path": "ball.html", "content": "<h1>ball</h1>"}}])]})
                self.assertIn("OK, wrote", str(r1["messages"][-1].content))
                self.assertTrue((sdir / "outputs" / "ball.html").is_file(),
                                "线程池里 write 必须写进绑定会话的 outputs，而不是全局 data/outputs")

                r2 = g.invoke({"messages": [AIMessage(content="", tool_calls=[{
                    "name": "present", "id": "c2", "type": "tool_call",
                    "args": {"files": '[{"path": "ball.html", "description": "测试球"}]'}}])]})
                payload = json.loads(str(r2["messages"][-1].content))
                self.assertEqual(payload["files"][0]["path"], "ball.html")
                self.assertEqual(payload["files"][0]["size"], len("<h1>ball</h1>"))
            finally:
                bind_session_for_thread(None)

    @staticmethod
    def _callback_cls():
        import inspect
        from chat.action_agent import create_action_agent
        g = create_action_agent(skill_catalog="", noun_catalog="", emit=lambda ev: None)
        node = g.nodes["agent"]
        fn = None
        for c in (getattr(node, "node", None), getattr(node, "bound", None)):
            if callable(c) and hasattr(c, "__closure__"):
                fn = c
                break
            f = getattr(c, "func", None)
            if f is not None and hasattr(f, "__closure__"):
                fn = f
                break
        return inspect.getclosurevars(fn).nonlocals["ThinkingCallbackHandler"]

    def test_callback_emits_tool_args_stream_immediately_and_throttled(self):
        from types import SimpleNamespace
        from langchain_core.messages import AIMessageChunk
        cls = self._callback_cls()
        out = []
        h = cls(lambda t, payload: out.append({'type': t, **payload}), stop_event=None)
        h._begin()
        h.on_llm_new_token("", chunk=SimpleNamespace(message=AIMessageChunk(
            content="", tool_call_chunks=[{"name": "write", "args": '{"path":', "index": 0, "id": "c1"}])))
        h.on_llm_new_token("", chunk=SimpleNamespace(message=AIMessageChunk(
            content="", tool_call_chunks=[{"name": None, "args": "abcdef", "index": 0}])))

        tcs = [e for e in out if e["type"] == "tool_args_stream"]
        self.assertEqual(len(tcs), 1, "首个工具参数 chunk 应立即播报一次，紧接着的小 chunk 节流")
        self.assertEqual(tcs[0]["name"], "write")
        self.assertEqual(tcs[0]["chars"], 8)

        h._tc_last_emit -= 1.0  # 模拟 0.6s 节流窗口已过
        h.on_llm_new_token("", chunk=SimpleNamespace(message=AIMessageChunk(
            content="", tool_call_chunks=[{"name": None, "args": "ghi", "index": 0}])))
        tcs = [e for e in out if e["type"] == "tool_args_stream"]
        self.assertEqual(len(tcs), 2)
        self.assertEqual(tcs[-1]["chars"], 17)
        self.assertEqual(tcs[-1]["name"], "write", "后续不带 name 的 chunk 要沿用已知工具名")

    def test_event_log_merges_tool_args_stream_by_index(self):
        from host.session_store import TaskEventLog
        with temp_dir() as d:
            log = TaskEventLog(d)
            for c in (100, 300, 600, 1000):
                log.append({"type": "tool_args_stream", "index": 0, "name": "write", "chars": c})
            log.append({"type": "tool_call_start", "name": "write", "args": {"path": "a.html"}})
            log.flush()
            evs = log.read_all()
            tas = [e for e in evs if e["type"] == "tool_args_stream"]
            self.assertEqual(len(tas), 1, "同 index 连续参数进度只落最新一条")
            self.assertEqual(tas[0]["chars"], 1000)
            self.assertEqual(evs[-1]["type"], "tool_call_start", "完整工具调用开始事件仍原样保留在最后")
