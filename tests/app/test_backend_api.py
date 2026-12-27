"""后端 HTTP API 集成测试：认证/角色/owner 隔离、任务全生命周期、重启后完整事件回放。"""

from __future__ import annotations

import json
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "task"))

from fastapi.testclient import TestClient

from framework import api as fw
from host.auth import AuthManager, hash_password
from host.session_store import SessionStore

from tests.support import temp_dir

FIXTURE_TASK_ID = "srv_fixture_pkg"
NOTIFY_TASK_ID = "srv_notify_fixture"


def _write_notify_fixture_task(tasks_root: Path) -> None:
    pkg = tasks_root / NOTIFY_TASK_ID
    (pkg / "flow" / "1_step").mkdir(parents=True, exist_ok=True)
    (pkg / "task.yaml").write_text(
        f"id: {NOTIFY_TASK_ID}\nname: 通知接线夹具\ndescription: 验证 EnvBase.notify 接线\n"
        f"workdir: {NOTIFY_TASK_ID}_work\nenv: env.py:build_env\n",
        encoding="utf-8",
    )
    (pkg / "env.py").write_text(
        "from pathlib import Path\n"
        "from dataclasses import dataclass\n"
        "from typing import Any\n"
        "@dataclass\n"
        "class Env:\n"
        "    base: Any\n"
        "    def notify(self, text, kind=''):\n"
        "        self.base.notify(text, kind)\n"
        "    def close(self):\n"
        "        p = Path(self.base.session_dir) / 'env_close_count.txt'\n"
        "        n = int(p.read_text(encoding='utf-8')) + 1 if p.exists() else 1\n"
        "        p.write_text(str(n), encoding='utf-8')\n"
        "        self.notify('收尾播报：示例资源已释放', 'output')\n"
        "def build_env(base):\n"
        "    base.notify('预建期环境播报', 'custom_kind')\n"
        "    return Env(base=base)\n",
        encoding="utf-8",
    )
    (pkg / "flow" / "steps.yaml").write_text(
        "spec: 2\nname: 通知夹具流程\nsteps:\n"
        "  - id: s1\n    name: 纯代码步\n    paradigm: code\n    folder: 1_step\n"
        "    delivers: [done_flag]\n",
        encoding="utf-8",
    )
    (pkg / "flow" / "1_step" / "step.py").write_text(
        "def run(io, env):\n"
        "    env.notify('步骤内环境通知', 'note')\n"
        "    return {'done_flag': True}\n",
        encoding="utf-8",
    )


def _write_fixture_task(tasks_root: Path) -> dict:
    pkg = tasks_root / FIXTURE_TASK_ID
    (pkg / "flow" / "1_form").mkdir(parents=True, exist_ok=True)
    (pkg / "task.yaml").write_text(
        f"id: {FIXTURE_TASK_ID}\nname: 后端测试夹具\ndescription: 表单+导入+产物测试任务\nworkdir: {FIXTURE_TASK_ID}_work\nform: form.py\n",
        encoding="utf-8",
    )
    (pkg / "form.py").write_text(
        "def schema(base):\n"
        "    base = base or {}\n"
        "    return {'title': '夹具参数', 'layout': 'flat', 'pages': [{'title': '主参数', 'fields': [\n"
        "        {'key': 'name', 'label': '名称', 'type': 'text', 'default': base.get('name', '默认名'), 'required': True},\n"
        "    ]}]}\n",
        encoding="utf-8",
    )
    (pkg / "flow" / "steps.yaml").write_text(
        "spec: 2\nname: 夹具流程\nsteps:\n"
        "  - id: s1\n    name: 填表并出产物\n    paradigm: code\n    folder: 1_form\n"
        "    delivers: [done_flag]\n    artifacts: [out.txt]\n",
        encoding="utf-8",
    )
    (pkg / "flow" / "1_form" / "step.py").write_text(
        "from framework.api import run_form\n"
        "def run(io, env):\n"
        "    vals = run_form(io, base={'name': '基底名'})\n"
        "    p = io.outputs_dir() / 'out.txt'\n"
        "    p.write_text('name=' + str(vals.get('name')) + '|extra=' + str(vals.get('extra_from_file', '')), encoding='utf-8')\n"
        "    io.deliver('out.txt')\n"
        "    return {'done_flag': True, 'form_out': vals}\n",
        encoding="utf-8",
    )
    return {"id": FIXTURE_TASK_ID, "name": "后端测试夹具", "description": "夹具", "workdir": f"{FIXTURE_TASK_ID}_work",
            "form": "form.py", "form_path": "form.py", "pkg_dir": pkg, "flow_dir": pkg / "flow", "flow": "flow"}


class BackendApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._root_cm = temp_dir()
        cls.root = cls._root_cm.__enter__()
        tasks_root = cls.root / "tasks"
        tasks_root.mkdir()
        cls.fixture_entry = _write_fixture_task(tasks_root)
        _write_notify_fixture_task(tasks_root)
        fw.discover_tasks(tasks_dir=tasks_root, force=True)

    @classmethod
    def tearDownClass(cls):
        fw.discover_tasks(force=True)
        cls._root_cm.__exit__(None, None, None)

    def setUp(self):
        from host.services import AppServices
        from host.server import create_app

        self.mem_cfg = {
            "enabled": True,
            "access_id": "legacy-pass",
            "users": {
                "admin": {"role": "admin", "password_hash": hash_password("admin-pw")},
                "alice": {"role": "user", "password_hash": hash_password("alice-pw")},
            },
        }

        def writer(section, value):
            if value is None:
                self.mem_cfg.pop(section, None)
            else:
                self.mem_cfg[section] = value

        self.auth = AuthManager(config_provider=lambda: dict(self.mem_cfg), config_writer=writer)
        self.store = SessionStore(self.root / f"chat_{time.time_ns()}", self.root / f"task_{time.time_ns()}")
        self.services = AppServices(store=self.store, auth=self.auth)
        self.app = create_app(services=self.services)
        self.client = TestClient(self.app)

    def _login(self, username, password):
        r = self.client.post("/api/auth/login", json={"username": username, "password": password})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_auth_roles_owner_isolation_and_settings_guard(self):
        unauth = self.client.get("/api/sessions")
        self.assertEqual(unauth.status_code, 401)
        self.assertEqual(self.client.post("/api/auth/login", json={"username": "alice", "password": "bad"}).status_code, 401)

        self._login("alice", "alice-pw")
        me = self.client.get("/api/auth/me").json()
        self.assertEqual(me["user"]["username"], "alice")
        self.assertEqual(self.client.get("/api/settings").status_code, 403)
        self.assertEqual(self.client.get("/api/settings/interpreters").status_code, 403)
        # alice 建一个 chat 会话
        s_alice = self.client.post("/api/session", json={"kind": "chat"}).json()["session_id"]
        # alice 不能看 admin 的会话；退出后换 admin 看 alice 的会话
        self.client.post("/api/auth/logout")
        self._login("admin", "admin-pw")
        self.assertEqual(self.client.get("/api/settings").status_code, 200)
        s_admin = self.client.post("/api/session", json={"kind": "chat"}).json()["session_id"]
        self.client.post("/api/auth/logout")
        self._login("alice", "alice-pw")
        r_forbidden = self.client.get(f"/api/session/{s_admin}")
        self.assertIn(r_forbidden.status_code, (403, 404))
        r_own = self.client.get(f"/api/session/{s_alice}")
        self.assertEqual(r_own.status_code, 200)
        ids = [s["id"] for s in self.client.get("/api/sessions").json()["sessions"]]
        self.assertIn(s_alice, ids)
        self.assertNotIn(s_admin, ids)

        # 兼容 Access ID 登录为 admin
        self.client.post("/api/auth/logout")
        r_acc = self.client.post("/api/access", json={"id": "legacy-pass"})
        self.assertEqual(r_acc.status_code, 200)
        self.assertEqual(self.client.get("/api/settings").status_code, 200)

    def test_env_notify_becomes_task_progress_in_real_start(self):
        self._login("alice", "alice-pw")
        sid = self.client.post("/api/session", json={"kind": "task"}).json()["session_id"]
        r = self.client.post(f"/api/task/{sid}/start", json={"task_id": NOTIFY_TASK_ID})
        self.assertEqual(r.status_code, 200, r.text)
        run = self.services.runs[sid]
        run.thread.join(timeout=15)
        self.assertFalse(run.thread.is_alive(), "通知夹具任务未在限定时间内结束")
        self.assertEqual(run.status, "done", getattr(run, "error", ""))

        sdir = self.store.dir_for("task", sid)
        lines = [json.loads(l) for l in (sdir / "events.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        prog = [e for e in lines if e.get("type") == "task_progress"]
        by_text = {str(e.get("content")): e for e in prog}
        self.assertIn("预建期环境播报", by_text, "build_env 阶段的通知也不应丢失")
        self.assertEqual(by_text["预建期环境播报"]["kind"], "note", "未知 kind 应按 TRACE_KINDS 兜底为 note")
        self.assertIn("步骤内环境通知", by_text)
        self.assertIn("收尾播报：示例资源已释放", by_text)
        self.assertEqual(by_text["收尾播报：示例资源已释放"]["kind"], "output")

        close_idx = next(i for i, e in enumerate(lines)
                         if e.get("content") == "收尾播报：示例资源已释放")
        done_idx = next(i for i, e in enumerate(lines) if e.get("type") == "task_done")
        self.assertLess(close_idx, done_idx, "env.close 通知应发生在终态 task_done 之前")
        self.assertEqual((sdir / "env_close_count.txt").read_text(encoding="utf-8"), "1",
                         "env.close 只应被调用一次")

    def test_main_gui_app_has_no_mcp_or_agent_routes_and_static_files(self):
        for path in ("/mcp", "/api/agent/hello"):
            r = self.client.get(path)
            self.assertIn(r.status_code, (404, 405), f"{path} 不应存在于主 GUI 端口（状态 {r.status_code}）")
        r_home = self.client.get("/")
        self.assertEqual(r_home.status_code, 200)
        self.assertIn("umi-logo", r_home.text)
        r_logo = self.client.get("/umi-logo-orbit-refined.png")
        self.assertEqual(r_logo.status_code, 200)

    def test_handoff_http_routes_copy_and_lineage(self):
        self._login("alice", "alice-pw")
        src = self.store.create("task", owner="alice", task_id="up_demo", title="上游会话")
        src_dir = self.store.dir_for("task", src["sid"])
        (src_dir / "outputs" / "upstream.txt").write_text("hello-handoff", encoding="utf-8")
        dst_sid = self.client.post("/api/session", json={"kind": "task"}).json()["session_id"]

        r_cand = self.client.get(f"/api/task/{dst_sid}/handoff/candidates")
        self.assertEqual(r_cand.status_code, 200, r_cand.text)
        self.assertIsInstance(r_cand.json().get("candidates"), list)

        r_apply = self.client.post(f"/api/task/{dst_sid}/handoff", json={"source_sid": src["sid"], "files": ["upstream.txt"]})
        self.assertEqual(r_apply.status_code, 200, r_apply.text)
        self.assertIn("upstream.txt", r_apply.json().get("copied", []))
        dst_dir = self.store.dir_for("task", dst_sid)
        self.assertEqual((dst_dir / "uploads" / "upstream.txt").read_text(encoding="utf-8"), "hello-handoff")
        meta = self.store.read_meta("task", dst_sid)
        self.assertTrue(meta.get("lineage"))
        self.assertEqual(meta["lineage"][-1]["from_sid"], src["sid"])

    def test_handoff_into_parked_step1_auto_restarts_step1(self):
        self._login("alice", "alice-pw")
        pkg = Path(self.fixture_entry["pkg_dir"])
        yaml_path = pkg / "task.yaml"
        original = yaml_path.read_text(encoding="utf-8")
        yaml_path.write_text(
            original + 'inputs:\n  files: [base.dxf]\n  strip_timestamp: true\n  description: 上游基础产物\n',
            encoding="utf-8")
        fw.discover_tasks(tasks_dir=pkg.parent, force=True)
        try:
            src = self.client.post("/api/session", json={"kind": "task"}).json()["session_id"]
            src_meta = self.store.read_meta("task", src)
            src_out = self.store.dir_for("task", src) / "outputs"
            (src_out / "base_20261226-101010.dxf").write_text("handoff-dxf-content", encoding="utf-8")

            sid = self.client.post("/api/session", json={"kind": "task"}).json()["session_id"]
            r0 = self.client.post(f"/api/task/{sid}/start", json={"task_id": FIXTURE_TASK_ID})
            self.assertEqual(r0.status_code, 200, r0.text)
            deadline = time.monotonic() + 8
            first_cp = None
            while time.monotonic() < deadline:
                st = self.client.get(f"/api/task/{sid}/state").json()
                if st.get("status") == "waiting" and st.get("checkpoint"):
                    first_cp = st["checkpoint"].get("checkpoint_id")
                    break
                time.sleep(0.05)
            self.assertIsNotNone(first_cp, "夹具任务第一步应先停在表单检查点")

            r_h = self.client.post(f"/api/task/{sid}/handoff", json={"source_sid": src})
            self.assertEqual(r_h.status_code, 200, r_h.text)
            res = r_h.json()
            self.assertTrue(res.get("restarted"), res)
            self.assertIn("base.dxf", res["copied"])
            self.assertEqual((self.store.dir_for("task", sid) / "uploads" / "base.dxf").read_text(encoding="utf-8"),
                             "handoff-dxf-content")

            deadline = time.monotonic() + 10
            second_cp = None
            while time.monotonic() < deadline:
                st = self.client.get(f"/api/task/{sid}/state").json()
                if st.get("status") == "waiting" and st.get("checkpoint"):
                    second_cp = st["checkpoint"].get("checkpoint_id")
                    if second_cp and second_cp != first_cp:
                        break
                time.sleep(0.05)
            self.assertIsNotNone(second_cp)
            self.assertNotEqual(first_cp, second_cp, "重跑第 1 步应产生新的表单检查点而不是停在已中止的旧检查点")

            self.client.post(f"/api/task/{sid}/stop")
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                st = self.client.get(f"/api/task/{sid}/state").json()
                if st.get("status") in ("stopped", "done", "failed"):
                    break
                time.sleep(0.05)
            self.assertNotIn(st.get("status"), ("running", "waiting"))
        finally:
            yaml_path.write_text(original, encoding="utf-8")
            fw.discover_tasks(tasks_dir=pkg.parent, force=True)

    def test_task_full_cycle_form_import_respond_and_restart_replay(self):
        self._login("alice", "alice-pw")
        # 建 task 会话并启动夹具任务
        r_start = self.client.post("/api/task/placeholder/start", json={"task_id": FIXTURE_TASK_ID})
        # 若 placeholder sid 不存在，后端可能 404；优先先显式建 task 会话再 start
        if r_start.status_code != 200:
            sid = self.client.post("/api/session", json={"kind": "task"}).json()["session_id"]
            r_start = self.client.post(f"/api/task/{sid}/start", json={"task_id": FIXTURE_TASK_ID})
        self.assertEqual(r_start.status_code, 200, r_start.text)
        sid = r_start.json()["session_id"]

        # 等表单检查点打开
        deadline = time.monotonic() + 8
        st = {}
        while time.monotonic() < deadline:
            st = self.client.get(f"/api/task/{sid}/state").json()
            if st.get("status") == "waiting" and st.get("checkpoint"):
                break
            time.sleep(0.05)
        self.assertEqual(st.get("status"), "waiting", st)

        # 上传 input_data.py 并触发导入（走框架 parse_literal_assignments 默认回退）
        up = self.client.post(f"/api/upload/{sid}", files={"file": ("input_data.py", b"name = 'FileName'\nextra_from_file = 'kept_extra'\n", "text/x-python")})
        self.assertEqual(up.status_code, 200, up.text)
        imp = self.client.post(f"/api/task/{sid}/import_input_data", json={"filename": up.json()["filename"]})
        self.assertEqual(imp.status_code, 200, imp.text)
        self.assertEqual(imp.json().get("values", {}).get("name"), "FileName")

        # 提交表单（屏幕值覆盖导入的 name，extras 应保留）
        resp = self.client.post(f"/api/task/{sid}/respond", json={"text": "", "fields": {"name": "ScreenName"}})
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertTrue(resp.json().get("ok"), resp.text)

        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            st = self.client.get(f"/api/task/{sid}/state").json()
            if st.get("status") in ("done", "failed", "stopped", "not_delivered"):
                break
            time.sleep(0.05)
        self.assertEqual(st.get("status"), "done", st)

        # session.json 结构检查：task 会话不含 chat messages，state 可 JSON 序列化
        meta = self.store.read_meta("task", sid)
        self.assertNotIn("messages", meta)
        self.assertEqual(meta.get("kind"), "task")

        # 产物下载
        dl = self.client.get(f"/download/{sid}/out.txt")
        self.assertIn(dl.status_code, (200, 404))  # 旧版若带时间戳改名，下面用 rail/state 里的 url 再取
        body_now = self.client.get(f"/api/session/{sid}").json()
        self.assertTrue(body_now.get("events"), "内存会话也应返回完整 events 列表")
        artifact_events = [e for e in body_now["events"] if e.get("type") == "task_artifact"]
        self.assertTrue(artifact_events, "应有 task_artifact 事件")
        url = artifact_events[-1].get("url")
        if url:
            r_file = self.client.get(url)
            self.assertEqual(r_file.status_code, 200, f"产物 url 下载失败：{url} {r_file.text}")
            self.assertIn("ScreenName", r_file.text)
            self.assertIn("kept_extra", r_file.text)

        # **模拟后端重启**：用同一个 store 根目录新建 AppServices 与 app（内存运行字典为空）
        from host.services import AppServices
        from host.server import create_app
        fresh_services = AppServices(store=self.store, auth=self.auth)
        fresh_client = TestClient(create_app(services=fresh_services))
        lr = fresh_client.post("/api/auth/login", json={"username": "alice", "password": "alice-pw"})
        self.assertEqual(lr.status_code, 200)
        restored = fresh_client.get(f"/api/session/{sid}").json()
        self.assertFalse(restored.get("task_live", False))
        evs = restored.get("events") or []
        types = {e.get("type") for e in evs}
        for expected in ("task_start", "task_plan", "checkpoint", "form_draft", "checkpoint_resolved", "task_done"):
            self.assertIn(expected, types, f"重启恢复事件缺少 {expected}：{types}")
        # 重启后事件与重启前内存事件内容数量一致（不丢尾部事件）
        self.assertEqual(len(evs), len(body_now["events"]), "重启前后持久化事件数不一致（丢尾部事件）")

        # 非内存会话的 SSE 历史回放能收到事件并正常结束
        with fresh_client.stream("GET", f"/api/task/{sid}/events?since=0") as sr:
            self.assertEqual(sr.status_code, 200)
            chunks = []
            for line in sr.iter_lines():
                chunks.append(line)
                if "task_stream_end" in line or sum(1 for c in chunks if c.startswith("data:")) >= len(evs) + 1:
                    break
            joined = "\n".join(chunks)
            self.assertIn("task_start", joined)


if __name__ == "__main__":
    unittest.main()
