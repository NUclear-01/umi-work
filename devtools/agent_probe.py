# -*- coding: utf-8 -*-
"""接入方自检：**只读**动线跑一遍，证明"能不能调、产物能不能取"。

    python devtools/agent_probe.py                       # 本机默认 http://127.0.0.1:8321
    python devtools/agent_probe.py --base http://10.x.x.x:8321 --token <read token>
    python devtools/agent_probe.py --no-mcp              # 只测 HTTP，不碰 MCP

为什么单独有这一个脚本：接入方最容易做的事是"照着文档写二十行才发现问题在第一行"。
这里把**读侧五步 + MCP 握手**一次跑完，每步单独报成败，卡在哪一步一眼可见。

**它绝不启动任务、绝不回答闸门**：全程只用只读 token 与 `GET`，
所以你可以随时跑、反复跑，不会动到任何状态、不会烧模型额度。
写侧动线（建会话/启动/代答）请用 `skills/task_mcp.md` 里那七步，或让 MCP 客户端去做。

只用标准库：对方环境没装 httpx / mcp 包也能跑（MCP 那段是裸 JSON-RPC over HTTP）。
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT = 20
ACCEPT_MCP = "application/json, text/event-stream"


class Step:
    """一步一报：失败不抛到顶，只记下"卡在第几步、为什么"。"""

    def __init__(self):
        self.rows, self.failed = [], 0

    def do(self, name, fn):
        try:
            ok, detail = fn()
        except Exception as e:                              # noqa: BLE001 自检工具必须容错
            ok, detail = False, f"{type(e).__name__}: {str(e)[:180]}"
        self.rows.append((name, ok, detail))
        if not ok:
            self.failed += 1
        print(f"{'PASS' if ok else 'FAIL'}  {name:<26} {detail}")
        return ok if ok else None


def _get(base, path, token="", params=None):
    url = base.rstrip("/") + path
    if params:
        from urllib.parse import urlencode
        url += ("&" if "?" in url else "?") + urlencode(params)
    req = urllib.request.Request(url, headers={"X-Agent-Token": token} if token else {})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.status, json.loads(r.read().decode("utf-8"))


def _post_json(url, payload, headers=None, redirects=2):
    """裸 POST 一个 JSON-RPC。Starlette 的 mount 会把 `/mcp` 补成 307，
    而 urllib **不会**带着请求体重发 307 —— 自己跟一次，否则看起来像"MCP 挂了"。"""
    body = json.dumps(payload).encode("utf-8")
    hd = {"Content-Type": "application/json", "Accept": ACCEPT_MCP}
    hd.update(headers or {})
    req = urllib.request.Request(url, data=body, method="POST", headers=hd)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.status, dict(r.headers), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308) and redirects:
            loc = e.headers.get("location") or ""
            if loc:
                return _post_json(urllib.parse.urljoin(url, loc), payload,
                                  headers, redirects - 1)
        return e.code, dict(e.headers), e.read().decode("utf-8", "replace")


def _sse_json(text):
    """从 `data: {...}` 形式的响应里取第一条 JSON。"""
    for line in (text or "").strip().splitlines():
        if line.startswith("data:"):
            try:
                return json.loads(line[5:].strip())
            except json.JSONDecodeError:
                continue
    try:
        return json.loads(text or "")
    except json.JSONDecodeError:
        return {}


def _token(args):
    """按 命令行 → 环境变量 → `agent_tokens.json` 三级找只读 token。都返回 (值, 来源)。"""
    env = os.environ.get("CAD_AGENT_READ_TOKEN") or ""
    if env:
        return env, "环境变量"
    f = pathlib.Path(args.tokens)
    if f.is_file():
        try:
            d = json.loads(f.read_text(encoding="utf-8-sig"))
            return str(d.get("read") or ""), f.name
        except Exception:                                   # noqa: BLE001
            return "", f.name + "（读不动）"
    return "", "没有"


def main() -> int:
    ap = argparse.ArgumentParser(description="外部 agent 接入层只读自检")
    ap.add_argument("--base", default="http://127.0.0.1:8321")
    ap.add_argument("--token", default="", help="只读 token（不给就按 环境变量 → agent_tokens.json 找）")
    ap.add_argument("--tokens", default="agent_tokens.json")
    ap.add_argument("--no-mcp", action="store_true")
    args = ap.parse_args()
    base = args.base.rstrip("/")

    tok, src = (args.token or ""), "命令行"
    if not tok:
        tok, src = _token(args)

    s = Step()
    print(f"\n探测 {base}   只读 token 来源：{src}{'（空）' if not tok else ''}\n")

    # 1) 自述：不用 token，这一步就该成
    def hello():
        code, d = _get(base, "/api/agent/hello")
        m = d.get("mcp") or {}
        if code != 200 or not d.get("ok"):
            return False, f"HTTP {code}"
        return True, (f"服务 {d.get('service')}｜token 配了 read={d['levels']['read']} "
                      f"act={d['levels']['act']}｜MCP mounted={m.get('mounted')} "
                      f"tools={len(m.get('tools') or [])}｜端点 {len(d.get('endpoints') or [])}")
    if not s.do("1 hello 自述", hello):
        print("\n第 1 步就不通：多半是地址错了或服务没起。后面不必看了。")
        return 1

    if not s.failed and not tok:
        print("（没有只读 token：后面几步会被 401/503 挡住，这是**预期行为**，不是故障）")

    # 2) 目录：合法 task_id 只能从这里取
    def catalog():
        code, d = _get(base, "/api/agent/catalog", tok)
        ids = [t["task_id"] for t in d.get("tasks", [])]
        if code != 200:
            return False, f"HTTP {code} {str(d)[:120]}"
        return True, (f"{len(ids)} 个条目 {ids[:6]}{'…' if len(ids) > 6 else ''}"
                      f"｜占用 {d.get('occupancy')}")
    s.do("2 catalog 可跑任务", catalog)

    # 2.5 说明书：启动之前就该知道它吃什么、跑完出什么
    def manifest():
        code, d = _get(base, "/api/agent/catalog/demo_hello_gate", tok)
        if code != 200:
            return False, f"HTTP {code} {str(d)[:120]}"
        asks = [x["name"] for x in d.get("steps", []) if x.get("interactive")]
        prod = [f"{p['file']}{'' if p['optional'] else '＊'}" for p in d.get("products", [])]
        return True, (f"{d['task_id']}：{len(d.get('steps') or [])} 步，模型驱动的步 {asks}，"
                      f"交付 {prod or '（无声明）'}（＊=必出，其余为可选），"
                      f"表单模块 {'有' if d.get('form_module') else '无'}")
    s.do("2.5 manifest 说明书", manifest)

    # 3) 会话列表
    sid_box = {}

    def sessions():
        code, d = _get(base, "/api/agent/sessions", tok, {"limit": 8})
        if code != 200:
            return False, f"HTTP {code} {str(d)[:120]}"
        rows = d.get("sessions") or []
        sid_box["sid"] = next((r["session_id"] for r in rows if r.get("artifact_count")),
                              (rows[0]["session_id"] if rows else ""))
        return (True, f"{len(rows)} 条，带产物的最新一条 sid={sid_box['sid'] or '（没有）'}") \
            if rows else (False, "一条会话都没有——先跑一条任务再来验产物")
    s.do("3 sessions 会话列表", sessions)

    sid = sid_box.get("sid") or ""

    # 4) 产物清单
    art_box = {}

    def artifacts():
        code, d = _get(base, f"/api/agent/session/{sid}/artifacts", tok)
        if code != 200:
            return False, f"HTTP {code} {str(d)[:120]}"
        rows = d.get("artifacts") or []
        by = {}
        for a in rows:
            by.setdefault(a["kind"], []).append(a)
        art_box["rows"] = rows
        return True, (f"{len(rows)} 个｜" + "，".join(f"{k}×{len(v)}" for k, v in sorted(by.items()))
                      + f"｜示例 {[a['path'] for a in rows[:2]]}")
    s.do("4 artifacts 产物清单", artifacts) if sid else s.do(
        "4 artifacts 产物清单", lambda: (False, "没有会话可查"))

    # 5) 真取一个文本产物（这步通了才叫"可调度"）
    def fetch():
        rows = art_box.get("rows") or []
        cand = next((a for a in rows if a["path"].endswith((".md", ".txt", ".csv", ".json"))), None)
        if not cand:
            return False, "清单里没有文本类产物可取"
        code, d = _get(base, f"/api/agent/session/{sid}/artifact", tok,
                       {"path": cand["path"], "text": 1})
        if code != 200:
            return False, f"HTTP {code} {str(d)[:120]}"
        head = (d.get("content") or "").replace("\n", " ⏎ ")[:90]
        return True, f"{cand['path']} 取到 {d.get('bytes')}B sha={d.get('sha256')}｜{head}…"
    s.do("5 artifact 取字节", fetch) if sid else s.do(
        "5 artifact 取字节", lambda: (False, "没有会话可取"))

    # 6) MCP 握手：initialize → tools/list（stateless 下不带会话头也行）
    if not args.no_mcp:
        mcp_box = {}

        def init():
            code, hdr, text = _post_json(base + "/mcp", {
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                           "clientInfo": {"name": "agent_probe", "version": "1"}}})
            got = _sse_json(text)
            si = (got.get("result") or {}).get("serverInfo") or {}
            if code != 200 or not si:
                hint = ""
                if code == 421:
                    hint = " ← Host 校验：跨机接入要在 settings.json 配 agent_mcp_allowed_hosts"
                if code in (301, 302, 303, 307, 308):
                    hint = " ← 客户端没跟 307：把 URL 写成 /mcp/"
                return False, f"HTTP {code}{hint} {text[:120]}"
            mcp_box["sid"] = hdr.get("mcp-session-id") or ""
            return True, f"server={si.get('name')} protocol={(got.get('result') or {}).get('protocolVersion')}"
        if s.do("6 MCP initialize", init):
            def tools():
                code, _h, text = _post_json(base + "/mcp", {
                    "jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                    {"X-Agent-Token": tok, "mcp-session-id": mcp_box.get("sid", "")})
                rows = (( _sse_json(text).get("result") or {}).get("tools")) or []
                if code != 200 or not rows:
                    return False, f"HTTP {code} {text[:120]}"
                missing = [t["name"] for t in rows if not (t.get("description") or "").strip()]
                return (True, f"{len(rows)} 个工具，无描述的 {len(missing)} 个"
                        + (f"（{missing}）" if missing else "（都有说明）"))
            s.do("7 MCP tools/list", tools)

    print(f"\n{'全部通过：接入方可用' if not s.failed else str(s.failed) + ' 步失败：看上面那行原因'}")
    print("下一步（写侧，会真动状态，确认后再做）：按 skills/task_mcp.md 的七步走 "
          "create_session → start_task → events → gate → answer → artifacts")
    return 1 if s.failed else 0


if __name__ == "__main__":
    sys.exit(main())
