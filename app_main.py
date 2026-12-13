# app_main.py
"""统一入口：启动 Web 对话台（浏览器访问）。

运行方式:
    conda activate qwen
    python app_main.py

本机访问:   http://127.0.0.1:8321
局域网访问: http://<你的IP>:8321   （启动时会打印，同事直接浏览器打开即可）

启动横幅同时**广播外部接入层**：HTTP `/api/agent/*` 与 MCP `/mcp` 的地址、
能力组、工具数、token 配了没有。别的 agent 要接进来，这三样是它最先要读的；
同一份数据机读版在 `GET /api/agent/hello` 的 `mcp` 段里（那份不用 token）。
"""
import socket
import threading
import webbrowser

import uvicorn
from server import app                          # 导入即完成挂载（含 /api/agent/* 与 /mcp）

PORT = 8321


def _get_lan_ip() -> str:
    """探测本机局域网 IPv4（UDP connect 技巧，不实际发包）。

    探测目标用一个**公网保留地址**只为让内核选出默认路由的网卡；不通就返回空串。
    失败时**不许回退到某个写死的内网 IP** —— 那台机器不在别的网段时，
    横幅会印出一个看似能连、其实谁都不通的地址，排查半天的是同事。
    """
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            return str(s.getsockname()[0])
        finally:
            s.close()
    except OSError:
        return ""


def _mcp_banner() -> str:
    """外部接入层的启动横幅（数据来自 agent_api.MCP_STATE，与 hello 同一份）。"""
    try:
        from agent_api import MCP_STATE, _tokens
    except Exception as e:                       # noqa: BLE001 接入层没装上也别拦启动
        return f"  外部接入层: 未挂载（{type(e).__name__}: {e}）"
    t = _tokens()
    lines = [f"  外部接入层: HTTP /api/agent/*"
             f"（只读 token {'已配' if t['read'] else '未配'}、"
             f"可操作 token {'已配' if t['act'] else '未配'}"
             f"{'' if (t['read'] or t['act']) else ' —— 整层暂时关闭'}）"]
    if MCP_STATE.get("mounted"):
        lines.append(f"  MCP 已广播: {{base}}{MCP_STATE.get('path')}"
                     f"（{MCP_STATE.get('transport')}，组 {'/'.join(MCP_STATE.get('groups') or [])}，"
                     f"{len(MCP_STATE.get('tools') or [])} 个工具）")
        lines.append("  机读自述:   {base}/api/agent/hello   ← 别的 agent 第一步读这个（不用 token）")
    else:
        lines.append(f"  MCP: 未挂载（{MCP_STATE.get('why_not') or '未初始化'}）")
    return "\n".join(lines)


def _open_browser_later(url: str, delay_sec: float = 1.2):
    def opener():
        import time
        time.sleep(delay_sec)
        webbrowser.open(url)

    threading.Thread(target=opener, daemon=True).start()


if __name__ == "__main__":
    lan_ip = _get_lan_ip()
    local_url = f"http://127.0.0.1:{PORT}"
    lan_url = f"http://{lan_ip}:{PORT}" if lan_ip else ""

    print("=" * 66)
    print("UMI Work · Web 对话台 启动中")
    print(f"  本机访问:   {local_url}")
    print(f"  局域网访问: {lan_url or '（没探到局域网地址：本机可用，跨机请自行确认网卡/防火墙）'}"
          + ("   ← 同事浏览器直接打开这个地址即可" if lan_ip else ""))
    banner = _mcp_banner()
    print(banner.replace("{base}", local_url))
    if lan_url:
        print("  外部 agent 从别的机器接入：把上面两行的 127.0.0.1 换成 " + lan_url +
              "\n                并在 settings.json 配 agent_mcp_allowed_hosts"
              f'（例如 ["{lan_ip}:*"]），否则 MCP 会以 421 Invalid Host header 拒掉')
    print("=" * 66)

    _open_browser_later(local_url)
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="info")
