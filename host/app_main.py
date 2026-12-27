"""UMI Work V3 进程入口：同一进程内启动 GUI 主端口与外部 Agent MCP 端口。

直接运行 ``python host/app_main.py`` 或 ``python -m host.app_main`` 均可。
"""

from __future__ import annotations

import socket
import sys
import threading
import time
from pathlib import Path

_R = Path(__file__).resolve().parents[1]
for _p in (str(_R), str(_R / "task")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import uvicorn  # noqa: E402

from framework import api as fw  # noqa: E402
from host import config_store, interpreters, llm_config  # noqa: E402
from host.agent_server import create_agent_app, resolve_tokens  # noqa: E402
from host.auth import AuthManager  # noqa: E402
from host.server import create_app  # noqa: E402
from host.services import AppServices  # noqa: E402
from host.session_store import SessionStore  # noqa: E402


def _lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            return str(s.getsockname()[0])
        finally:
            s.close()
    except OSError:
        return ""


def main() -> None:
    store = SessionStore()
    auth = AuthManager()
    initial_pw = auth.ensure_bootstrap()
    services = AppServices(store=store, auth=auth)

    # 框架只通过注入的 Ports 读模型配置与解释器路径，绝不自己读 settings
    fw.configure_ports(resolve_llm_config=llm_config.resolve_task_llm_config,
                       resolve_python=interpreters.resolve_path)

    cfg = config_store.merged()
    srv_cfg = cfg.get("server") or {}
    ag_cfg = cfg.get("agent_server") or {}
    gui_host = str(srv_cfg.get("host") or "127.0.0.1")
    gui_port = int(srv_cfg.get("port") or 8321)
    ag_host = str(ag_cfg.get("host") or "127.0.0.1")
    ag_port = int(ag_cfg.get("port") or 8322)
    ag_enabled = bool(ag_cfg.get("enabled", True))

    gui_app = create_app(services=services, auth_manager=auth)
    gui_server = uvicorn.Server(uvicorn.Config(gui_app, host=gui_host, port=gui_port, log_level="info"))

    threads: list[threading.Thread] = []
    ag_server = None
    if ag_enabled:
        ag_app = create_agent_app(services=services)
        ag_server = uvicorn.Server(uvicorn.Config(ag_app, host=ag_host, port=ag_port, log_level="info"))
        t_ag = threading.Thread(target=ag_server.run, name="agent-mcp-uvicorn", daemon=True)
        threads.append(t_ag)

    tokens = resolve_tokens(None, services)
    has_token = bool(tokens.get("read") or tokens.get("act"))
    lan = _lan_ip()
    print("=" * 68)
    print("UMI Work V3 启动")
    print(f"  GUI 本机地址:      http://{gui_host}:{gui_port}")
    if lan:
        print(f"  GUI 局域网地址:    http://{lan}:{gui_port}")
    if ag_enabled:
        print(f"  外部 Agent MCP:    http://{ag_host}:{ag_port}/mcp")
        print(f"  Agent 说明书:      http://{ag_host}:{ag_port}/guide  (另有 GET /hello)")
    if initial_pw:
        print(f"  初始管理员账号:    admin / 初始密码: {initial_pw}（请登录后及时修改 settings.local.json 中的口令）")
    else:
        print("  管理员登录:        使用 settings.local.json 中配置的账号密码（兼容旧 Access ID 登录）")
    if not has_token:
        print("  [提醒] 外部 agent token 尚未配置！MCP /mcp 请求将返回 503。"
              "请在 host/agent_tokens.json 或环境变量 CAD_AGENT_READ_TOKEN / CAD_AGENT_ACT_TOKEN 中配置。")
    print("=" * 68)

    t_gui = threading.Thread(target=gui_server.run, name="gui-uvicorn", daemon=True)
    t_gui.start()
    for t in threads:
        t.start()

    try:
        while t_gui.is_alive():
            t_gui.join(timeout=0.5)
    except KeyboardInterrupt:
        print("\n正在优雅停机……")
    finally:
        gui_server.should_exit = True
        if ag_server is not None:
            ag_server.should_exit = True
        services.shutdown()
        t_gui.join(timeout=5.0)
        for t in threads:
            t.join(timeout=5.0)


if __name__ == "__main__":
    main()
