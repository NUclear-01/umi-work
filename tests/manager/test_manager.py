"""Manager（应用层旁路助手）与双路 RelayQueue 测试：全部用假模型离线运行。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "task"))

from framework import api as fw
from host.auth import AuthManager, hash_password
from host.manager.relay import RelayQueue
from host.services import AppServices
from host.session_store import SessionStore, TaskEventLog

from tests.framework._util import write_task_pkg
from tests.support import ScriptedLLM, temp_dir


def _tc(name: str, args: dict):
    return {"tool_calls": [{"name": name, "args": args}]}


class RelayIsolationTests(unittest.TestCase):
    def test_import_target_cross_session_id_collision_does_not_overwrite(self):
        q1 = RelayQueue()
        a = q1.propose("target_a", "给 A 的话")
        b = q1.propose("target_b", "给 B 的话")
        # 人为构造两个会话各自持久化都是 r1 的情况
        exp_a = q1.export_target("target_a")
        exp_b = q1.export_target("target_b")
        exp_a["items"][0]["id"] = "r1"
        exp_b["items"][0]["id"] = "r1"

        shared = RelayQueue()
        shared.import_target("target_a", exp_a)
        shared.import_target("target_b", exp_b)
        self.assertEqual(shared.drain("target_a"), ["给 A 的话"])
        self.assertEqual(shared.drain("target_b"), ["给 B 的话"])
        # 同 target 重复 import 不产生重复投递
        shared.import_target("target_a", exp_a)
        shared.import_target("target_a", exp_a)
        self.assertEqual(len(shared.list_items("target_a")), 1)
        self.assertNotEqual(a["relay_id"], b["relay_id"])


class TaskManagerTests(unittest.TestCase):
    def setUp(self):
        self._td_cm = temp_dir()
        self.root = self._td_cm.__enter__()
        tasks_root = Path(self.root) / "tasks"
        write_task_pkg(tasks_root, "mgr_demo", [
            {"name": "s", "paradigm": "code", "folder": "1_s", "delivers": ["ok"]},
        ], files={"flow/1_s/step.py": "def run(io, env):\n    return {'ok': True}\n"})
        fw.discover_tasks(tasks_dir=tasks_root, force=True)
        self.store = SessionStore(Path(self.root) / "chat", Path(self.root) / "task")
        self.auth = AuthManager(
            config_provider=lambda: {"enabled": True, "users": {"admin": {"role": "admin", "password_hash": hash_password("p")}}},
            config_writer=lambda k, v: None,
        )

    def tearDown(self):
        fw.configure_ports(fw.Ports())
        fw.discover_tasks(force=True)
        self._td_cm.__exit__(None, None, None)

    def _make_services(self, llm: ScriptedLLM):
        return AppServices(store=self.store, auth=self.auth, manager_client=llm.factory()[0])

    def _run_mgr(self, services, sid, msg):
        return list(services.iter_manager_events(sid, msg))

    def test_vague_or_legacy_marker_text_never_creates_relay(self):
        llm = ScriptedLLM([
            "你说的‘那里’是指哪个区域？能补充一下构件编号吗？",
        ])
        services = self._make_services(llm)
        sid = self.store.create("task", task_id="mgr_demo", title="任务")["sid"]
        evs = self._run_mgr(services, sid, "那里好像不太对")
        final = [e for e in evs if e["type"] == "final_answer"][0]
        self.assertIn("哪个区域", final["content"])
        snap = services.manager_state(sid)
        self.assertEqual(snap["relay"]["items"], [], "用户表述模糊/模型未调 propose_relay 时不得生成中继条目")
        self.assertEqual(snap["relay"]["pending"], 0)

        # 旧版【转述】文本暗号不再触发投递
        llm.push("【转述】把甲改成乙")
        self._run_mgr(services, sid, "把甲改成乙吧（其实还没想好）")
        self.assertEqual(services.manager_state(sid)["relay"]["items"], [])

    def test_propose_queued_then_cancel_atomic_and_drain_empty(self):
        llm = ScriptedLLM([
            _tc("propose_relay", {"text": "顺便复核一下左侧面板厚度"}),
            "已经帮你转达了。",
        ])
        services = self._make_services(llm)
        sid = self.store.create("task", task_id="mgr_demo")["sid"]
        evs = self._run_mgr(services, sid, "请把顺便复核左侧面板厚度这件事转给作业进程")
        final = [e for e in evs if e["type"] == "final_answer"][0]
        self.assertIn("排队待投递", final["content"])
        items = services.manager_state(sid)["relay"]["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["status"], "queued")
        rid = items[0]["id"]

        res = services.cancel_relay(sid, rid)
        self.assertTrue(res["ok"])
        self.assertEqual(services.manager.relay.drain(sid), [])
        snap = services.manager_state(sid)
        self.assertEqual(snap["relay"]["items"][0]["status"], "cancelled")

    def test_cancel_after_delivered_truthful_receipt_overrides_model_lie(self):
        llm = ScriptedLLM([
            _tc("propose_relay", {"text": "修改项目号为 H999"}),
            "好",
            _tc("cancel_relay", {"relay_id": "RID_PLACEHOLDER"}),
            "已经帮你撤回了，放心。",  # 模型故意说已撤回，但确定性回执必须纠正
        ])
        services = self._make_services(llm)
        sid = self.store.create("task", task_id="mgr_demo")["sid"]
        self._run_mgr(services, sid, "帮我转达修改项目号")
        rid = services.manager_state(sid)["relay"]["items"][0]["id"]
        # 作业 agent 已取走消息
        self.assertEqual(services.manager.relay.drain(sid, info={"step": 3}), ["修改项目号为 H999"])

        res_direct = services.cancel_relay(sid, rid)
        self.assertFalse(res_direct["ok"])
        self.assertEqual(res_direct.get("reason"), "already_delivered")

        # 用真实 relay_id 替换剧本里的参数后走 LLM 工具循环
        llm2 = ScriptedLLM([
            _tc("cancel_relay", {"relay_id": rid}),
            "已经帮你撤回了，放心。",
        ])
        services.manager.client = llm2.factory()[0]
        evs = self._run_mgr(services, sid, "刚才那条帮我撤回吧")
        final = [e for e in evs if e["type"] == "final_answer"][0]
        self.assertIn("无法撤回", final["content"], f"必须如实告知已无法撤回：{final['content']}")
        self.assertIn("补充", final["content"])
        self.assertEqual(services.manager_state(sid)["relay"]["items"][-1]["status"], "delivered")

    def test_checkpoint_blocked_task_guides_user_not_relay(self):
        import threading

        class _FakeRun:
            alive = True
            handle = None
            lock = threading.RLock()
            progress = []

            def view_state(self):
                return {"status": "waiting", "task_id": "mgr_demo",
                        "flow": {"steps": ["s"], "meta": [], "index": 0}, "usage": {}}

            def public_checkpoint(self):
                return {"checkpoint_id": "cp-blocked", "cp_id": 3, "mode": "choice",
                        "prompt": "这一版已交付。想收工回「1」，想改回「2」",
                        "options": [{"value": "1", "label": "1 接受定稿"},
                                    {"value": "2", "label": "2 继续调整"}], "step": 7}

            def all_events(self):
                return []

        llm = ScriptedLLM([
            _tc("propose_relay", {"text": "检查点选择「1」：定稿收工"}),
            "任务正停在检查点等你直接选，请到主进程选「1 接受定稿」。",
        ])
        services = self._make_services(llm)
        sid = self.store.create("task", task_id="mgr_demo")["sid"]
        services.runs[sid] = _FakeRun()

        evs = self._run_mgr(services, sid, "1")
        final = [e for e in evs if e["type"] == "final_answer"][0]
        self.assertIn("未投递任何中继", final["content"])
        self.assertIn("主进程", final["content"])
        self.assertNotIn("排队待投递", final["content"])
        self.assertNotIn("下一轮模型请求前会取走", final["content"])
        self.assertTrue((final.get("action") or {}).get("result", {}).get("blocked_by_checkpoint"))

        snap = services.manager_state(sid)
        self.assertEqual(snap["relay"]["items"], [], "阻塞在检查点时绝不允许生成 relay 条目")
        self.assertEqual(snap["relay"]["pending"], 0)
        self.assertEqual(snap["phase"], "awaiting")
        opts = (snap["brief"].get("checkpoint") or {}).get("options") or []
        self.assertEqual([o["value"] for o in opts], ["1", "2"], "brief 里必须带检查点选项供 Manager 解释给用户听")

        direct = services.manager.propose_relay(sid, "顺便提醒一句话")
        self.assertFalse(direct["ok"])
        self.assertTrue(direct["blocked_by_checkpoint"])

    def test_harness_context_is_bounded_and_no_raw_huge_log_dump(self):
        llm = ScriptedLLM(["当前状态正常。"])
        services = self._make_services(llm)
        meta = self.store.create("task", task_id="mgr_demo")["sid"]
        sdir = self.store.dir_for("task", meta)
        log = TaskEventLog(sdir)
        log.append({"type": "task_start", "task_id": "mgr_demo"})
        for i in range(80):
            log.append({"type": "task_progress", "kind": "note", "content": f"第{i}行 " + ("长日志内容X" * 100)})
        log.flush()
        for k in range(12):
            services.manager.relay.propose(meta, f"排队中继第{k}条" + "补充文字" * 40)
        self._run_mgr(services, meta, "现在做到哪了？")
        msgs = llm.requests[0]["messages"]
        total_chars = sum(len(str(m.get("content") or "")) for m in msgs)
        sys_chars = len(str(msgs[0]["content"]))
        self.assertLess(sys_chars, 8000, f"Manager system 上下文过长：{sys_chars}")
        self.assertLess(total_chars, 12000, f"Manager 单次请求总上下文过长：{total_chars}")
        self.assertNotIn("X" * 500, str(msgs[0]["content"]), "原始大段日志未被裁剪直接灌入上下文")

    def test_histories_isolated_by_session_and_user(self):
        llm = ScriptedLLM(["回答A", "回答B", "回答C"])
        services = self._make_services(llm)
        s1 = self.store.create("task", task_id="mgr_demo")["sid"]
        s2 = self.store.create("task", task_id="mgr_demo")["sid"]
        list(services.manager.iter_events(s1, "问题1", user="alice"))
        list(services.manager.iter_events(s1, "问题2", user="admin"))
        list(services.manager.iter_events(s2, "问题3", user="alice"))
        h_a1 = services.manager.histories[(s1, "alice")]
        h_b1 = services.manager.histories[(s1, "admin")]
        h_a2 = services.manager.histories[(s2, "alice")]
        self.assertEqual(len(h_a1), 2)
        self.assertEqual(len(h_b1), 2)
        self.assertEqual(len(h_a2), 2)
        self.assertIn("问题1", h_a1[0]["content"])
        self.assertNotIn("问题2", str(h_a1))


class ChatManagerIntegrationTests(unittest.TestCase):
    def setUp(self):
        self._td_cm = temp_dir()
        self.root = self._td_cm.__enter__()
        self.store = SessionStore(Path(self.root) / "chat", Path(self.root) / "task")
        self.auth = AuthManager(
            config_provider=lambda: {"enabled": True, "users": {}},
            config_writer=lambda k, v: None,
        )

    def tearDown(self):
        self._td_cm.__exit__(None, None, None)

    def test_chat_busy_queues_then_inbox_hook_drains_and_idle_immediate_turn(self):
        services = AppServices(store=self.store, auth=self.auth)
        csid = self.store.create("chat", owner="admin", title="chat会话")["sid"]

        # 模拟 chat 正忙（runner.busy=True 且在 turning 集合中）
        class FakeBusyRunner:
            busy = True

        services.chat_runners[csid] = FakeBusyRunner()
        services._chat_turning.add(csid)
        busy_res = services.manager.propose_relay(csid, "忙时补充：优先检查左侧")
        self.assertTrue(busy_res.get("ok"))
        # 忙时仍在队列里排队（未被空闲即投消费掉）
        queued_items = [it for it in services.manager_state(csid)["relay"]["items"] if it["status"] == "queued"]
        self.assertTrue(queued_items)

        # 模拟模型请求边界触发 chat inbox_hook：取出并标记 delivered
        drained = services._drain_chat_inbox(csid)
        self.assertIn("忙时补充：优先检查左侧", drained)
        self.assertEqual(services.manager.relay.drain(csid), [])

        # chat 空闲时：propose_relay 触发立即起新对话轮次（用假 _run_chat_turn 验证不真跑 LLM）
        services._chat_turning.discard(csid)
        services.chat_runners.pop(csid, None)
        calls = []

        def fake_turn(sid, message, image_urls, emit_event=None, runner=None):
            calls.append((sid, message))
            return {"text": "收到"}

        orig_turn = services._run_chat_turn
        services._run_chat_turn = fake_turn
        try:
            idle_res = services.manager.propose_relay(csid, "空闲时直接执行这句")
            # 等待后台 worker 线程完成假 turn
            import time
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and not calls:
                time.sleep(0.03)
        finally:
            services._run_chat_turn = orig_turn

        self.assertTrue(idle_res.get("ok"))
        self.assertEqual(calls, [(csid, "空闲时直接执行这句")], f"空闲中继应立即作为新指令起对话：{calls}")
        self.assertTrue(all(it["status"] != "queued" for it in services.manager_state(csid)["relay"]["items"]))

    def test_agent_runner_exposes_inbox_hook_interface(self):
        from chat.action_agent import AgentRunner
        (self.root / "skills").mkdir(exist_ok=True)
        (self.root / "nouns").mkdir(exist_ok=True)
        runner = AgentRunner(skills_folder=str(self.root / "skills"), nouns_folder=str(self.root / "nouns"))
        runner.set_inbox_hook(lambda: ["外部补充"])
        self.assertTrue(callable(getattr(runner, "inbox_hook", None)))


if __name__ == "__main__":
    unittest.main()
