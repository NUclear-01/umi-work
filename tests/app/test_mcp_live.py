"""真实 MCP 客户端连接独立 Agent 端口测试（用户硬性验收点：官方 MCP 客户端实测能连上）。"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import threading
import time
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "task"))

import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from host.auth import AuthManager, hash_password
from host.session_store import SessionStore
from host.services import AppServices

from tests.support import temp_dir


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _get(url: str) -> tuple[int, str]:
    with urllib.request.urlopen(url, timeout=10) as r:
        return int(r.status), r.read().decode("utf-8")


async def _mcp_read_smoke(url: str, token: str):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with streamablehttp_client(url, headers=headers) as (read_s, write_s, _):
        async with ClientSession(read_s, write_s) as session:
            init = await session.initialize()
            tools = await session.list_tools()
            names = sorted(t.name for t in tools.tools)
            cat = await session.call_tool("get_catalog", {})
            return getattr(init, "instructions", "") or "", names, cat


async def _mcp_write_attempt(url: str, token: str):
    headers = {"Authorization": f"Bearer {token}"}
    async with streamablehttp_client(url, headers=headers) as (read_s, write_s, _):
        async with ClientSession(read_s, write_s) as session:
            await session.initialize()
            return await session.call_tool("create_task_session", {"task_id": "", "title": "越权尝试"})


class McpLiveConnectionTests(unittest.TestCase):
    def test_real_mcp_client_connects_and_enforces_scopes(self):
        from host.agent_server import create_agent_app

        with temp_dir() as td:
            store = SessionStore(Path(td) / "chat", Path(td) / "task")
            auth_cfg = {"enabled": True, "users": {"admin": {"role": "admin", "password_hash": hash_password("pw")}}}
            auth = AuthManager(config_provider=lambda: auth_cfg, config_writer=lambda k, v: None)
            services = AppServices(store=store, auth=auth, tokens={"read": "tok-read-1", "act": "tok-act-1"})
            # 造一个 chat 会话与 task 会话，验证 MCP 只看 task 会话
            chat_meta = store.create("chat", owner="admin", title="私人对话")
            task_meta = store.create("task", owner="admin", task_id="", title="任务A")

            app = create_agent_app(services, tokens={"read": "tok-read-1", "act": "tok-act-1"})
            port = _free_port()
            config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="on")
            server = uvicorn.Server(config)
            t = threading.Thread(target=server.run, daemon=True)
            t.start()
            base = f"http://127.0.0.1:{port}"
            try:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    if getattr(server, "started", False):
                        try:
                            _get(base + "/hello")
                            break
                        except Exception:
                            pass
                    time.sleep(0.05)
                else:
                    self.fail("uvicorn 服务未在 10s 内启动")

                code_h, body_h = _get(base + "/hello")
                self.assertEqual(code_h, 200)
                hello = json.loads(body_h)
                self.assertTrue(hello.get("ok", True))
                code_g, guide = _get(base + "/guide")
                self.assertEqual(code_g, 200)
                self.assertIn("get_catalog", guide)

                # 1) read token 连接成功
                instructions, names, cat = asyncio.run(_mcp_read_smoke(base + "/mcp", "tok-read-1"))
                self.assertGreater(len(names), 0)
                self.assertIn("get_catalog", names)
                self.assertIn("start_task", names)
                self.assertGreater(len(instructions), 100, "MCP instructions 应包含自包含作战手册")
                for n in names:
                    self.assertIn(n, guide, f"/guide 未包含 MCP 工具 {n}")

                # get_catalog 调用不报错
                text_parts = [getattr(c, "text", "") for c in (cat.content or [])]
                joined = "\n".join(text_parts)
                self.assertTrue(joined)

                # list_sessions 只列 task 会话，不泄露 chat 会话
                async def _list_sessions():
                    async with streamablehttp_client(base + "/mcp", headers={"Authorization": "Bearer tok-read-1"}) as (rs, ws, _):
                        async with ClientSession(rs, ws) as s:
                            await s.initialize()
                            return await s.call_tool("list_sessions", {})
                ls = asyncio.run(_list_sessions())
                ls_text = "\n".join(getattr(c, "text", "") for c in (ls.content or []))
                self.assertIn(task_meta["sid"], ls_text)
                self.assertNotIn(chat_meta["sid"], ls_text)

                # 2) read token 调写工具被拒且不落副作用
                before_count = len(services.list_task_sessions())
                w_res = asyncio.run(_mcp_write_attempt(base + "/mcp", "tok-read-1"))
                after_count = len(services.list_task_sessions())
                self.assertEqual(before_count, after_count, "read token 成功创建了任务会话！")
                w_text = "\n".join(getattr(c, "text", "") for c in (w_res.content or []))
                self.assertTrue(bool(getattr(w_res, "isError", False)) or "act" in w_text.lower() or "权限" in w_text or "false" in w_text.lower(),
                                f"read 写调用应明确拒绝：isError={getattr(w_res, 'isError', None)} {w_text[:200]}")

                # 3) 无 token 拒连
                with self.assertRaises(BaseException):
                    asyncio.run(_mcp_read_smoke(base + "/mcp", ""))

                # 4) act token 可正常连接和调用读工具
                _, act_names, _ = asyncio.run(_mcp_read_smoke(base + "/mcp", "tok-act-1"))
                self.assertEqual(act_names, names)
            finally:
                server.should_exit = True
                t.join(timeout=8)


if __name__ == "__main__":
    unittest.main()
