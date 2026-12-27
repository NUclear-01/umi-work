"""外部 Agent 端口连通性探针：读取 /hello、/guide 并用官方 MCP 客户端连 /mcp 列出工具。

用法：
    python -X utf8 tools/agent_probe.py --url http://127.0.0.1:8322 --token <你的token>
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import urllib.request


def fetch_text(url: str) -> str:
    with urllib.request.urlopen(url, timeout=10) as resp:
        return resp.read().decode("utf-8")


async def list_mcp_tools(base_url: str, token: str) -> list[str]:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client

    mcp_url = base_url.rstrip("/") + "/mcp"
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with streamablehttp_client(mcp_url, headers=headers) as (read_stream, write_stream, _):
        async with ClientSession(read_stream, write_stream) as session:
            init = await session.initialize()
            tools = await session.list_tools()
            print(f"MCP 连接成功：server={getattr(init.serverInfo, 'name', '?')}, "
                  f"instructions 长度={len(getattr(init, 'instructions', None) or '')} 字符")
            names = sorted(t.name for t in tools.tools)
            print("工具列表：" + "、".join(names))
            return names


def main() -> int:
    ap = argparse.ArgumentParser(description="外部 agent 端口探针")
    ap.add_argument("--url", default="http://127.0.0.1:8322", help="独立 agent 端口根地址")
    ap.add_argument("--token", default="", help="read 或 act scope 的 Bearer token")
    args = ap.parse_args()

    base = args.url.rstrip("/")
    hello = json.loads(fetch_text(base + "/hello"))
    print("/hello 正常：", json.dumps(hello, ensure_ascii=False)[:300])
    guide = fetch_text(base + "/guide")
    print(f"/guide 正常：{len(guide)} 字符")
    names = asyncio.run(list_mcp_tools(base, args.token))
    missing_in_guide = [n for n in names if n not in guide]
    if missing_in_guide:
        print("/guide 未提及以下 MCP 工具：", missing_in_guide, file=sys.stderr)
        return 1
    print("说明书与 MCP 工具名一致。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
