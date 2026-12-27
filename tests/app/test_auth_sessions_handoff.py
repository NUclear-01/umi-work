"""应用层基础模块测试：认证与权限、配置存储隔离、会话分根与事件日志、RelayQueue、Handoff。"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fastapi import HTTPException

from host import config_store
from host.auth import AuthManager, hash_password, verify_password
from host.handoff import HandoffService
from host.manager.relay import RelayQueue
from host.session_store import SessionStore, TaskEventLog, check_sid


def fake_req(cookies=None, headers=None):
    return SimpleNamespace(cookies=dict(cookies or {}), headers=dict(headers or {}))


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.mem = {}
        self.cfg = {
            "enabled": True,
            "access_id": "legacy-secret",
            "initial_admin_password": "boot-pass",
            "users": {
                "alice": {"role": "user", "password_hash": hash_password("alice-pw")},
            },
        }

        def write_section(section, value):
            self.assertEqual(section, "auth")
            self.mem[section] = value
            self.cfg = value

        self.am = AuthManager(config_provider=lambda: self.cfg, config_writer=write_section)

    def test_hash_format_and_verify(self):
        h = hash_password("secret")
        self.assertTrue(h.startswith("pbkdf2_sha256$"))
        self.assertNotIn("secret", h)
        self.assertTrue(verify_password("secret", h))
        self.assertFalse(verify_password("Secret", h))
        self.assertFalse(verify_password("secret", "garbage"))
        self.assertNotEqual(h, hash_password("secret"))

    def test_bootstrap_creates_admin_once_via_writer(self):
        self.cfg["users"] = {}
        pw1 = self.am.ensure_bootstrap()
        self.assertEqual(pw1, "boot-pass")
        self.assertIn("password_hash", self.mem["auth"]["users"]["admin"])
        self.assertEqual(self.am.ensure_bootstrap(), "")
        tok, u = self.am.login("admin", "boot-pass")
        self.assertTrue(u.is_admin and tok)

    def test_login_logout_and_admin_guard(self):
        hit = self.am.login("alice", "alice-pw")
        self.assertIsNotNone(hit)
        tok, user = hit
        self.assertFalse(user.is_admin)
        req = fake_req(cookies={"umi_session": tok})
        self.assertEqual(self.am.require_user(req).username, "alice")
        with self.assertRaises(HTTPException) as ctx:
            self.am.require_admin(req)
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(HTTPException) as ctx2:
            self.am.require_user(fake_req())
        self.assertEqual(ctx2.exception.status_code, 401)
        self.am.logout(tok)
        self.assertIsNone(self.am.user_from_token(tok))
        self.assertIsNone(self.am.login("alice", "wrong"))

    def test_bearer_token_and_legacy_access_id(self):
        tok, _ = self.am.login("alice", "alice-pw")
        self.assertEqual(self.am.require_user(fake_req(headers={"Authorization": f"Bearer {tok}"})).username, "alice")
        req_legacy = fake_req(cookies={"cad_agent_access": "legacy-secret"})
        self.assertTrue(self.am.require_admin(req_legacy).is_admin)
        self.assertIsNone(self.am.legacy_login("bad-id"))
        legacy_tok, legacy_user = self.am.legacy_login("legacy-secret")
        self.assertTrue(legacy_user.is_admin and self.am.user_from_token(legacy_tok).is_admin)


class ConfigStoreIsolationTests(unittest.TestCase):
    def test_local_override_atomic_and_no_real_file_touch(self):
        orig_t, orig_l = config_store.TEMPLATE_FILE, config_store.LOCAL_FILE
        real_local_bytes = Path(orig_l).read_bytes() if Path(orig_l).is_file() else None
        with tempfile.TemporaryDirectory() as td:
            try:
                config_store.TEMPLATE_FILE = Path(td) / "settings.json"
                config_store.LOCAL_FILE = Path(td) / "settings.local.json"
                config_store.TEMPLATE_FILE.write_text(json.dumps({"llm": {"model": "m0", "temperature": 0.2}, "auth": {"enabled": True}}), encoding="utf-8")
                self.assertEqual(config_store.merged()["llm"]["model"], "m0")
                config_store.write_section("llm", {"model": "m1", "api_key": "sk-local"})
                merged = config_store.merged()
                self.assertEqual(merged["llm"]["model"], "m1")
                self.assertEqual(merged["llm"]["temperature"], 0.2)
                self.assertEqual(config_store.local_doc()["llm"]["api_key"], "sk-local")
                config_store.update_section("pythons", lambda cur: {**cur, "occ": "C:/py.exe"})
                self.assertEqual(config_store.local_doc()["pythons"]["occ"], "C:/py.exe")
                config_store.drop_section("llm")
                self.assertNotIn("llm", config_store.local_doc())
                self.assertFalse((Path(td) / "settings.local.json.tmp").exists())
            finally:
                config_store.TEMPLATE_FILE, config_store.LOCAL_FILE = orig_t, orig_l
        if real_local_bytes is not None:
            self.assertEqual(Path(orig_l).read_bytes(), real_local_bytes)


class SessionStoreAndEventLogTests(unittest.TestCase):
    def test_kind_separation_and_owner_filter_and_relative_paths(self):
        with tempfile.TemporaryDirectory() as td:
            s = SessionStore(Path(td) / "chat", Path(td) / "task")
            c = s.create("chat", owner="alice", title="闲聊")
            t = s.create("task", owner="bob", task_id="demo_any")
            self.assertNotEqual(s.dir_for("chat", c["sid"]).parent, s.dir_for("task", t["sid"]).parent)
            cdir, tdir = s.dir_for("chat", c["sid"]), s.dir_for("task", t["sid"])
            self.assertEqual(cdir.parent, Path(td) / "chat")
            self.assertEqual(tdir.parent, Path(td) / "task")
            cm, tm = s.read_meta("chat", c["sid"]), s.read_meta("task", t["sid"])
            self.assertIn("zwcad_bindings", cm)
            self.assertNotIn("zwcad_bindings", tm)
            self.assertIn("lineage", tm)
            self.assertNotIn("messages", tm)
            self.assertEqual(s.list_sessions("chat", owner="bob"), [])
            self.assertEqual(len(s.list_sessions("chat", owner="alice")), 1)
            self.assertEqual(len(s.list_sessions(owner="alice", include_all=True)), 2)
            with self.assertRaises(ValueError):
                check_sid("../evil")
            with self.assertRaises(ValueError):
                s.dir_for("task", "..")

    def test_event_log_merges_streaming_reasoning_and_persists(self):
        with tempfile.TemporaryDirectory() as td:
            log = TaskEventLog(Path(td))
            log.append({"type": "task_progress", "content": "开始", "kind": "step"})
            for piece in ("abc", "def", "ghi"):
                log.append({"type": "task_reasoning", "content": piece, "round": 1, "channel": "thinking", "done": False})
            log.append({"type": "task_reasoning", "content": "正文", "round": 1, "channel": "content", "done": False})
            log.append({"type": "task_reasoning", "content": "", "round": 1, "channel": "thinking", "done": True})
            log.flush()
            lines = (Path(td) / "events.jsonl").read_text(encoding="utf-8").strip().splitlines()
            self.assertGreaterEqual(len(lines), 3)
            all_ev = TaskEventLog(Path(td)).read_all()
            think_text = "".join(e["content"] for e in all_ev if e.get("type") == "task_reasoning" and e.get("channel") == "thinking")
            self.assertEqual(think_text, "abcdefghi")
            self.assertEqual(all_ev[0]["content"], "开始")


class RelayQueueTests(unittest.TestCase):
    def test_propose_dedupe_cancel_drain_state_machine(self):
        q = RelayQueue()
        r1 = q.propose("s1", "  请多检查左侧  ")
        r2 = q.propose("s1", "请多检查左侧")
        self.assertTrue(r2["duplicate"] and r2["relay_id"] == r1["relay_id"])
        c_bad = q.cancel("other", r1["relay_id"])
        self.assertFalse(c_bad["ok"])
        self.assertTrue(q.cancel("s1", r1["relay_id"])["ok"])
        self.assertEqual(q.drain("s1"), [])

        r3 = q.propose("s1", "改成校核 5 号构件")
        delivered = q.drain("s1", {"step": 2, "round": 3})
        self.assertEqual(delivered, ["改成校核 5 号构件"])
        again_cancel = q.cancel("s1", r3["relay_id"])
        self.assertFalse(again_cancel["ok"])
        self.assertEqual(again_cancel["reason"], "already_delivered")
        self.assertEqual(q.drain("s1"), [])

        data = q.export_target("s1")
        q2 = RelayQueue()
        q2.import_target("s1", data)
        self.assertEqual(len(q2.list_items("s1")), 2)

    def test_empty_relay_rejected(self):
        q = RelayQueue()
        self.assertFalse(q.propose("s1", "   ")["ok"])
        self.assertFalse(q.propose("", "hi")["ok"])


class HandoffTests(unittest.TestCase):
    def test_match_copy_lineage_and_security(self):
        with tempfile.TemporaryDirectory() as td:
            store = SessionStore(Path(td) / "chat", Path(td) / "task")
            src = store.create("task", task_id="up_task", title="上游段")
            sdir = store.dir_for("task", src["sid"])
            work = sdir / "up_work"
            work.mkdir()
            (sdir / "outputs" / "model_100.pkl").write_bytes(b"pkl-bytes")
            (work / "input_data.py").write_text("PROJECT_NO = 'A1'\n", encoding="utf-8")
            (work / "notes.txt").write_text("keep me", encoding="utf-8")

            chat_s = store.create("chat", title="chat会话")
            dst = store.create("task", task_id="down_task", title="下游段")
            manifests = {"down_task": {"id": "down_task", "inputs": {
                "files": ["input_data.py", "missing.py"],
                "patterns": ["model_*.pkl"],
                "description": "上游模型与参数",
            }}}
            svc = HandoffService(store, lambda tid, var="": manifests.get(tid))
            cands = svc.candidates("down_task")
            self.assertTrue(cands[0]["match_ok"] is False)
            self.assertIn("missing.py", cands[0]["missing_files"])
            self.assertIn("model_100.pkl", cands[0]["matched_files"])

            with self.assertRaises(ValueError):
                svc.apply_handoff(dst["sid"], src["sid"], files=["../secret.txt"])
            with self.assertRaises(ValueError):
                svc.apply_handoff(dst["sid"], chat_s["sid"])
            with self.assertRaises(ValueError):
                svc.apply_handoff(dst["sid"], dst["sid"])

            ok_res = svc.apply_handoff(dst["sid"], src["sid"])
            self.assertIn("input_data.py", ok_res["copied"])
            self.assertIn("model_100.pkl", ok_res["copied"])
            self.assertIn("missing.py", ok_res["missing"])
            ddir = store.dir_for("task", dst["sid"])
            self.assertEqual((ddir / "uploads" / "input_data.py").read_text(encoding="utf-8"), "PROJECT_NO = 'A1'\n")
            meta = store.read_meta("task", dst["sid"])
            self.assertEqual(meta["lineage"][-1]["from_sid"], src["sid"])
            self.assertIn("model_100.pkl", meta["handoff_files"])
            self.assertFalse((ddir / "up_work").exists())

    def test_strip_timestamp_canonicalizes_and_picks_latest(self):
        import os
        with tempfile.TemporaryDirectory() as td:
            store = SessionStore(Path(td) / "chat", Path(td) / "task")
            src = store.create("task", task_id="up_task", title="上游段")
            sdir = store.dir_for("task", src["sid"])
            out = sdir / "outputs"
            for fname, content, ts in (
                ("layout_20261226-200851.dxf", "old-shell", 1000),
                ("layout_20261226-201851.dxf", "new-shell", 2000),
                ("input_data_20261226-200407.py", "project='A1'", 1500),
            ):
                p = out / fname
                p.write_text(content, encoding="utf-8")
                os.utime(p, (ts, ts))
            work = sdir / "up_work"
            work.mkdir()
            (work / "model_D23A82.pkl").write_bytes(b"pkl-latest")
            (out / "extra_views_20261226-201822.dxf").write_text("downstream-extra", encoding="utf-8")

            dst = store.create("task", task_id="down_task", title="下游段")
            manifests = {"down_task": {"id": "down_task", "inputs": {
                "files": ["layout.dxf", "input_data.py"],
                "patterns": ["model_*.pkl"],
                "strip_timestamp": True,
                "description": "上游布局与输入",
            }}}
            svc = HandoffService(store, lambda tid, var="": manifests.get(tid))
            cands = svc.candidates("down_task")
            self.assertTrue(cands[0]["match_ok"], cands[0])
            self.assertEqual(cands[0]["missing_files"], [])
            self.assertIn("layout.dxf", cands[0]["matched_files"])

            res = svc.apply_handoff(dst["sid"], src["sid"])
            self.assertEqual(res["missing"], [])
            self.assertIn("layout.dxf", res["copied"])
            self.assertIn("input_data.py", res["copied"])
            self.assertIn("model_D23A82.pkl", res["copied"])
            self.assertNotIn("extra_views_20261226-201822.dxf", res["copied"])
            up = store.dir_for("task", dst["sid"]) / "uploads"
            self.assertEqual((up / "layout.dxf").read_text(encoding="utf-8"), "new-shell")
            self.assertFalse((up / "layout_20261226-200851.dxf").exists())

    def test_presets_select_files_cleanup_stale_and_record_choice(self):
        with tempfile.TemporaryDirectory() as td:
            store = SessionStore(Path(td) / "chat", Path(td) / "task")
            src = store.create("task", task_id="up_task")["sid"]
            out = store.dir_for("task", src) / "outputs"
            (out / "a.py").write_text("A", encoding="utf-8")
            (out / "b.dxf").write_text("B", encoding="utf-8")
            (out / "extra.txt").write_text("X", encoding="utf-8")
            dst = store.create("task", task_id="down_task")["sid"]
            manifests = {"down_task": {"id": "down_task", "inputs": {
                "strip_timestamp": True,
                "presets": [
                    {"id": "p_all", "label": "全继承", "files": ["a.py", "b.dxf"], "patterns": []},
                    {"id": "p_only_a", "label": "只继承 a", "files": ["a.py"], "patterns": []},
                ],
            }}}
            svc = HandoffService(store, lambda tid, var="": manifests.get(tid))
            up = store.dir_for("task", dst) / "uploads"
            (up / "manual_upload.txt").write_text("user", encoding="utf-8")

            r1 = svc.apply_handoff(dst, src, preset="p_all")
            self.assertEqual(sorted(r1["copied"]), ["a.py", "b.dxf"])
            self.assertTrue((up / "b.dxf").is_file())

            r2 = svc.apply_handoff(dst, src, preset="p_only_a")
            self.assertEqual(r2["copied"], ["a.py"])
            self.assertFalse((up / "b.dxf").exists(), "切换到更小继承档位时须清掉上次 handoff 拷入但不再需要的 b.dxf")
            self.assertTrue((up / "manual_upload.txt").is_file(), "用户手动上传的文件绝不能被清理")
            import json as _json
            choice = _json.loads((up / ".handoff_choice.json").read_text(encoding="utf-8"))
            self.assertEqual(choice["preset"], "p_only_a")
            self.assertEqual(store.read_meta("task", dst)["handoff_files"], ["a.py"])

            with self.assertRaises(ValueError):
                svc.apply_handoff(dst, src, preset="nonexistent")

            src2 = store.create("task", task_id="up_task")["sid"]
            (store.dir_for("task", src2) / "outputs" / "a.py").write_text("A2", encoding="utf-8")
            cands = svc.candidates("down_task")
            by_sid = {c["sid"]: c for c in cands}
            self.assertTrue(by_sid[src]["preset_match"]["p_all"]["ok"])
            self.assertFalse(by_sid[src2]["preset_match"]["p_all"]["ok"])
            self.assertTrue(by_sid[src2]["preset_match"]["p_only_a"]["ok"])
            self.assertEqual(by_sid[src2]["preset_match"]["p_all"]["missing"], ["b.dxf"])
            self.assertTrue(by_sid[src2]["match_ok"], "支持部分继承档位即应排在可用候选里")


class PathsSecurityTests(unittest.TestCase):
    def test_safe_rel_path_and_inside_task_package(self):
        from host.paths import TASKS_DIR, inside_task_package, resolve_under, safe_rel_path
        self.assertEqual(safe_rel_path("uploads\\a.txt"), "uploads/a.txt")
        for bad in ("../x", "a/../../b", "/abs/path", "C:/evil.py"):
            with self.assertRaises(ValueError):
                safe_rel_path(bad)
        base = Path(tempfile.gettempdir()).resolve()
        with self.assertRaises(ValueError):
            resolve_under(base, "sub/../../escape.txt")
        with self.assertRaises(ValueError):
            inside_task_package("../framework", "x.png")
        self.assertTrue(str(inside_task_package("demo_hello_gate", "task.yaml")).startswith(str(TASKS_DIR.resolve())))

    def test_task_run_mask_keeps_urls_and_hides_drive_paths(self):
        from host.task_runtime import TaskRun
        with tempfile.TemporaryDirectory(prefix="umi_test_") as td:
            run = TaskRun("m1", {"pkg_dir": str(Path(td) / "pkg")}, Path(td) / "sess")
            url_text = "见 https://example.com/api/v1 与 http://127.0.0.1:8321/guide 以及 s3://bucket/key"
            self.assertEqual(run.mask(url_text), url_text,
                             "URL 里的 `p:/`、`s:/` 不是盘符，不能被当成路径撕成 `httpv1`")
            masked = run.mask("产物在 C:\\Users\\someone\\Desktop\\out.dxf 里；另有 D:/data/x.pkl")
            self.assertNotIn("C:\\Users", masked)
            self.assertNotIn("D:/data", masked)
            self.assertIn("out.dxf", masked)
            self.assertIn("x.pkl", masked)


if __name__ == "__main__":
    unittest.main()
