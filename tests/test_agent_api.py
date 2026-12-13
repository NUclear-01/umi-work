# -*- coding: utf-8 -*-
"""外部 agent 接入层 `/api/agent/*`（两把 token、代答留痕、闸门读得懂）。

为什么专门守这几条（都是会被"看起来能用"骗过去的地方）：

| 守什么 | 不守会怎样 |
|---|---|
| 没配 token 就整层关闭 | 默认敞开 = 局域网里谁都能替你回答人在环闸门 |
| 只读 token 不能动手 | 观测用的凭证泄漏成操作凭证，分级等于没分 |
| **代答先留痕再转发** | 界面上分不清是人是机器，用户被自己的系统骗 |
| 闸门视图把选项/字段键摊平 | 接入方只能猜 `value` 是什么，答错了任务干等 |
| 状态复用 `server.task_view_state` | agent 看到的和界面看到的不一样，最难查的那类 bug |
"""

from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

AGENT_PATHS = ("/api/agent/hello", "/api/agent/catalog", "/api/agent/catalog/{task_id}",
               "/api/agent/sessions",
               "/api/agent/tasks", "/api/agent/session/{sid}/artifacts",
               "/api/agent/session/{sid}/artifact",
               "/api/agent/session/{sid}/state",
               "/api/agent/session/{sid}/events", "/api/agent/session/{sid}/console",
               "/api/agent/session/{sid}/gate", "/api/agent/session",
               "/api/agent/task/{sid}/start", "/api/agent/task/{sid}/answer",
               "/api/agent/task/{sid}/upload", "/api/agent/task/{sid}/input_data",
               "/api/agent/task/{sid}/stop")


def _have(mod: str) -> bool:
    return importlib.util.find_spec(mod) is not None


# ---------------------------------------------------------------- 静态（任何环境都跑）

def test_server_mounts_the_agent_layer_without_touching_its_guts():
    """这一层是**加法**：server.py 只允许出现"挂载"那几句，不改它任何既有函数。"""
    src = (ROOT / "server.py").read_text(encoding="utf-8")
    head, sep, tail = src.partition("外部 agent 接入层")
    assert sep, "server.py 里找不到外部接入层的挂载块"
    assert "agent_api" not in head, \
        "挂载块之外不许出现 agent_api —— 这一层必须是加法，不许渗进既有业务函数"
    assert "from agent_api import mount_agent_api" in tail and "mount_agent_api(app)" in tail
    assert "except Exception" in tail.split("from agent_api import mount_agent_api")[1][:400], \
        "挂载必须包在 try 里：装不上不该把 GUI 一起带走"


def test_agent_layer_declares_all_endpoints_in_one_place():
    """**能力清单必须与真实路由一一对应**：说了没做、做了没说，都算清单骗人。"""
    src = (ROOT / "agent_api.py").read_text(encoding="utf-8")
    # 写操作必须走回环，不许在接入层里自己实现一遍闸门逻辑
    assert "_loopback_post" in src, "写操作应该转给服务自己的 /api/*"
    assert "resolve_checkpoint" not in src, \
        "接入层自己调 resolve_checkpoint 就是复制第二份闸门语义，必然与 GUI 漂移"
    if not _have("fastapi"):
        for path in AGENT_PATHS:
            assert path in src, f"agent_api.py 里没有 {path}"
        return
    import agent_api

    real = {r.path for r in agent_api.router.routes}
    missing = [p for p in AGENT_PATHS if p not in real]
    assert not missing, f"清单上有但路由没挂：{missing}"
    listed = {e["path"] for e in agent_api.CAPABILITIES}
    assert listed == real, f"能力清单与路由不一致：清单多={listed - real}｜路由多={real - listed}"


# ---------------------------------------------------------------- 鉴权（需要 fastapi）

class _Req:
    """够用的假 Request：`need()` 只看请求头。"""

    def __init__(self, token: str | None = None):
        self.headers = {} if token is None else {"x-agent-token": token}
        self.base_url = "http://127.0.0.1:8321/"


def _tokens_env(read: str = "", act: str = ""):
    """把 token 配到内存里，并把两个配置文件都指到不存在的路径。

    绝不能让测试去读/写用户真实的 `settings.json` 或 `agent_tokens.json`。

    缓存戳必须**按 `_tokens()` 自己的算法现算**，不能写死一个元组：那个戳是
    `(SETTINGS_FILE, config.LOCAL_FILE, TOKENS_FILE)` 三个文件的 mtime，写死成
    两元组会让 `_cache["mtime"] != stamp` 永远成立 —— 每次调用都重载，把这里配的
    token 冲成空，症状是满屏 `503 外部 agent 接口未启用`（真栽过一次）。
    改了配置文件之后要再调一次本函数重新上膛。
    """
    import agent_api
    from framework import config

    agent_api.SETTINGS_FILE = pathlib.Path("<不存在的配置文件>")
    agent_api.TOKENS_FILE = pathlib.Path("<不存在的凭据文件>")
    agent_api._cache.update(
        mtime=(agent_api._stamp(agent_api.SETTINGS_FILE),
               agent_api._stamp(config.LOCAL_FILE),
               agent_api._stamp(agent_api.TOKENS_FILE)),
        read=read, act=act)
    return agent_api


def test_credentials_file_beats_the_tracked_settings_file():
    """`agent_tokens.json` 必须压过 `settings.json`：后者是 git 跟踪的，别把真实凭据放那儿。"""
    if not _have("fastapi"):
        return
    import tempfile

    import agent_api
    from framework import config
    with tempfile.TemporaryDirectory() as td:
        sfile = pathlib.Path(td) / "settings.json"
        tfile = pathlib.Path(td) / "agent_tokens.json"
        sfile.write_text(json.dumps({"agent_tokens": {"read": "from-settings",
                                                      "act": "from-settings"}}),
                         encoding="utf-8")
        real = (agent_api.SETTINGS_FILE, agent_api.TOKENS_FILE,
                config.TEMPLATE_FILE, config.LOCAL_FILE)
        # 两个名字必须一起指：`_json_blob` 拿 `agent_api.SETTINGS_FILE` 当"这是模板"的
        # 记号，取到的值却来自 `config.read_section`（读 `config.TEMPLATE_FILE`）。
        # 只改前者 ⇒ 记号对上了、内容还是仓库里那份真模板，断言必然红。
        agent_api.SETTINGS_FILE = config.TEMPLATE_FILE = sfile
        config.LOCAL_FILE = pathlib.Path(td) / "缺失的覆盖.json"
        agent_api.TOKENS_FILE = pathlib.Path(td) / "缺失.json"
        agent_api._cache.update(mtime=None, read="", act="")
        try:
            assert agent_api._tokens()["read"] == "from-settings", "settings.json 那一节要读得到"
            tfile.write_text(json.dumps({"read": "from-cred-file", "act": "act-cred"}),
                             encoding="utf-8")
            agent_api.TOKENS_FILE = tfile
            assert agent_api._tokens()["read"] == "from-cred-file", "凭据文件必须优先"
            assert agent_api._tokens()["act"] == "act-cred"
        finally:
            (agent_api.SETTINGS_FILE, agent_api.TOKENS_FILE,
             config.TEMPLATE_FILE, config.LOCAL_FILE) = real


def test_layer_is_closed_when_no_token_configured():
    if not _have("fastapi"):
        return
    from fastapi import HTTPException

    A = _tokens_env("", "")
    try:
        A.need(_Req("anything"))
    except HTTPException as e:
        assert e.status_code == 503, e.status_code
        assert "agent_tokens" in e.detail
        return
    raise AssertionError("没配 token 却放行了 —— 默认敞开等于把方向盘焊死在门外")


def test_missing_or_wrong_token_is_rejected():
    if not _have("fastapi"):
        return
    from fastapi import HTTPException

    A = _tokens_env("R-only", "A-act")
    for bad, code in ((None, 401), ("totally-wrong-ascii", 401)):
        try:
            A.need(_Req(bad))
            raise AssertionError(f"token={bad!r} 不该通过")
        except HTTPException as e:
            assert e.status_code == code, (bad, e.status_code)


def test_read_token_can_observe_but_never_act():
    """分级必须是**真**分级：只读凭证动不了任务。"""
    if not _have("fastapi"):
        return
    from fastapi import HTTPException

    A = _tokens_env("R-only", "A-act")
    assert A.need(_Req("R-only")) == "read"
    assert A.need(_Req("A-act")) == "act"
    try:
        A.need(_Req("R-only"), act=True)
    except HTTPException as e:
        assert e.status_code == 403, e.status_code
        assert "只读" in e.detail
        return
    raise AssertionError("只读 token 拿到了操作权限")


def test_hello_works_without_a_token():
    """接入方第一步得能读到"该怎么做"，这一步不该被鉴权挡住（也不含任何数据）。"""
    if not _have("fastapi"):
        return
    A = _tokens_env("R-only", "A-act")
    info = A.hello()
    assert info["enabled"] is True and info["levels"] == {"read": True, "act": True}
    assert len(info["endpoints"]) >= len(AGENT_PATHS)
    paths = [e["path"] for e in info["endpoints"]]
    for p in AGENT_PATHS:
        assert p in paths, f"能力清单漏了 {p}（接入方照清单办事，清单不全就是骗它）"
    acts = [e["path"] for e in info["endpoints"] if e["token"] == "act"]
    assert all("/task/" in p or p.endswith("/session") for p in acts), acts


# ---------------------------------------------------------------- 闸门与留痕

def test_gate_view_turns_a_pending_gate_into_options():
    """接入方要能直接看懂"回什么"：选项 value/label、表单字段键都在。"""
    if not _have("fastapi"):
        return
    A = _tokens_env("R", "A")

    class Run:
        checkpoint = {"cp_id": 3, "mode": "choice", "prompt": "仍有不合格项，下一步你定",
                      "step": 5, "step_label": "定稿交付", "default": "1",
                      "options": [{"value": "1", "label": "1  继续迭代"},
                                  {"value": "2", "label": "2  停下"}]}

    g = A._gate_view(Run())
    assert g["mode"] == "choice" and g["default"] == "1"
    assert [o["value"] for o in g["options"]] == ["1", "2"], g["options"]
    assert "下一步你定" in g["prompt"] and g["step_label"] == "定稿交付"

    class RunForm:
        checkpoint = {"cp_id": 1, "mode": "multi_guide", "prompt": "填参数",
                      "multi_guide": {"pages": [{"guide": {"fields": [
                          {"key": "code", "label": "编号", "type": "text", "default": "SYN001"},
                          {"key": "thick", "label": "板厚", "type": "number"}]}}]}}

    g2 = A._gate_view(RunForm())
    assert g2["field_keys"] == ["code", "thick"], g2       # 分页表单也得摊平
    assert g2["field_specs"][0]["default"] == "SYN001"


def test_answer_marks_provenance_before_forwarding_the_answer():
    """**先留痕再转发**：界面上必须看得见"这句是外部 agent 说的"。

    顺序反了会怎样：转发一成功任务就往下跑，留痕那条被插到后面的事件里，
    人回看时第一眼看到的是任务已经在动，那句"代答"反而像事后找补。
    """
    if not _have("fastapi"):
        return
    A = _tokens_env("R", "A-act")
    order: list = []

    class Run:
        status = "waiting"
        checkpoint = {"cp_id": 3, "mode": "choice", "prompt": "继续还是停",
                      "options": [{"value": "1", "label": "1 继续"}]}

        def emit(self, ev):
            order.append(("emit", ev["content"]))

    def _fake_loopback(request, path, payload):
        order.append(("post", path))
        return {"ok": True, "status": "running"}

    import server as S
    # 存**字典本身**，不是 `S.TASK_RUNS.get`：以前这里存的是那个方法对象，收尾就等于
    # 把 server.TASK_RUNS 换成了一个方法 —— 本文件后面谁再 `len(TASK_RUNS)` 谁炸，
    # 而且症状出现在**另一条测试**里，看着像新代码的错。
    real_runs, real_post = S.TASK_RUNS, A._loopback_post
    S.TASK_RUNS = {"sid-1": Run()}
    A._loopback_post = _fake_loopback
    try:
        A.answer("sid-1", A.AnswerBody(text="1"), _Req("A-act"))
    finally:
        A._loopback_post = real_post
        S.TASK_RUNS = real_runs

    assert [o[0] for o in order] == ["emit", "post"], f"留痕必须先于转发：{order}"
    assert "外部 agent 代答" in order[0][1] and order[0][1].startswith("🤖"), order[0]
    assert order[1][1].endswith("/api/task/sid-1/respond"), order[1]


def test_run_view_reuses_the_servers_own_truth():
    """不许在接入层再拼一份状态字段子集 —— 那是第二套真相。"""
    if not _have("fastapi"):
        return
    src = (ROOT / "agent_api.py").read_text(encoding="utf-8")
    assert "task_view_state" in src, "状态必须复用 server.task_view_state"
    A = _tokens_env("R", "A")
    import server as S

    class Run:
        sid = "sid-9"
        status = "waiting"
        checkpoint = {}

    real = S.task_view_state
    S.task_view_state = lambda run: {"sid": run.sid, "status": run.status,
                                     "usage": {"calls": 4}, "error": ""}
    try:
        v = A._run_view("sid-9", Run())
    finally:
        S.task_view_state = real
    assert v["usage"] == {"calls": 4}, "没复用就说明自己拼了一份"
    assert v["gate"] == {} and v["status"] == "waiting"


def test_state_never_reads_stale_as_missing():
    """状态读取必须区分"缓存旧"与"真的没有数据"。

    缓存里那份 task_state 是**建会话时**写下的空值，跑完只写了磁盘。所以：有活 run
    以 `run.state_dict()` 为准；缓存里没有 status 就回读磁盘，不能报 `status=None`、
    `usage=null`（agent 会误判成没跑过）。
    """
    if not _have("fastapi"):
        return
    import tempfile

    A = _tokens_env("R", "A")
    real_server = A._server
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)

        class Run:
            sid = "sid-7"
            status = "done"
            checkpoint = {}

            def state_dict(self):
                return {"status": "done", "usage": {"calls": 3},
                        "data": {"verdict": {"clean": True}}, "error": ""}

        class Mgr:
            def get(self, sid):
                return {"title": "新对话", "kind": "chat"}      # 缓存里没有 task_state

        class FakeS:
            manager = Mgr()
            TERMINAL_STATUSES = ("done", "failed", "stopped")
            ACCESS_ID = "x"

            def __init__(self, runs):
                self.TASK_RUNS = runs

            def _session_dir(self, sid):
                return root / sid

            @staticmethod
            def task_view_state(run):
                return {"sid": run.sid, "status": run.status, "usage": {}, "error": ""}

        sdir = root / "sid-7"
        sdir.mkdir(parents=True)
        run = Run()
        try:
            # ① 有活 run：以 run 为准（宿主 /api/session/{sid} 也是这条规则）
            A._server = lambda: FakeS({"sid-7": run})
            v = A.state("sid-7", _Req("R"))
            assert v["status"] == "done", f"有活 run 还读旧缓存：{v['status']!r}"
            assert v["usage"] == {"calls": 3} and v["verdict"].get("clean") is True

            # ② run 已被回收：缓存依旧空，必须回读磁盘而不是报 None
            (sdir / "session.json").write_text(json.dumps(
                {"task_state": {"status": "done", "usage": {"calls": 5},
                                "data": {"verdict": {"clean": True}}}}), encoding="utf-8")
            A._server = lambda: FakeS({})
            v2 = A.state("sid-7", _Req("R"))
            assert v2["status"] == "done", "缓存旧就把完成说成读不到，agent 会误重跑"
            assert v2["usage"] == {"calls": 5}
            # ③ 闸门同理：不许从旧缓存读
            g = A.gate("sid-7", _Req("R"))
            assert g["status"] == "done" and g["live"] is False
        finally:
            A._server = real_server


def test_mcp_tools_mirror_the_http_surface():
    """MCP 工具表必须与 HTTP 能力面**一一对应**：两套入口，一份能力面。

    还要守两件事：token 不许做成工具参数（会被客户端记进对话历史 = 泄漏凭据）、
    每个工具必须有说明（没有描述的 MCP 工具，客户端等于瞎选）。
    """
    if not _have("mcp"):
        return
    import asyncio

    import agent_api
    import agent_mcp

    if agent_mcp.MCP is None:
        return                                   # 没装 mcp：跳过，不是失败
    tools = asyncio.run(agent_mcp.MCP.list_tools())
    names = {t.name for t in tools}
    assert len(names) == len(agent_api.CAPABILITIES), \
        f"MCP 工具 {len(names)} 个、HTTP 端点 {len(agent_api.CAPABILITIES)} 个，两边漂了"
    for t in tools:
        props = ((t.inputSchema or {}).get("properties")) or {}
        assert not any("token" in str(k).lower() for k in props), \
            f"{t.name} 把 token 做成了参数（应走请求头）"
        assert (t.description or "").strip(), f"{t.name} 没有说明"


def test_mcp_mount_is_opt_in_and_cannot_kill_the_gui():
    """MCP 是加法：装不上（没 mcp 包）时 HTTP 层与 GUI 都必须照常。"""
    src = (ROOT / "agent_api.py").read_text(encoding="utf-8")
    assert "from agent_mcp import mount_mcp_into" in src
    i = src.index("from agent_mcp import mount_mcp_into")
    assert "except Exception" in src[max(0, i - 300):i + 400] or \
        "except Exception" in src[i:i + 400], "MCP 挂载必须包在 try 里"


# ---------------------------------------------------------------- 产物可调度性

def _fake_S(session: pathlib.Path):
    """只给接入层用到的那两样：会话目录解析 + 空运行表。"""
    import types

    return types.SimpleNamespace(_session_dir=lambda sid: session, TASK_RUNS={})


def test_the_artifact_surface_never_names_a_concrete_task_again():
    """产物清单**不许认识任何任务名**：以前这里硬编码过某个具体任务的产物前缀。

    两重坏处：① 把任务侧的内部命名规则写进公开接入层；② 换个任务（比如示例的
    `report.txt`）就"产了但看不见"。所以清单只按**类型与位置**收。
    """
    src = (ROOT / "agent_api.py").read_text(encoding="utf-8")
    for leaked in ("SECRET_TASK", "secret_task", "params_SECRET"):
        assert leaked not in src, f"接入层里又出现具体任务名：{leaked}"


def test_artifacts_listing_groups_by_kind_and_skips_meta():
    """outputs/ 是交付物、`*_work/` 是中间件、uploads 与 session.json 不进清单。"""
    if not _have("fastapi"):
        return
    sys.path.insert(0, str(ROOT / "tests"))
    from _support import sandbox

    A = _tokens_env("R", "A-act")
    sdir = sandbox("art-list")
    (sdir / "outputs").mkdir(parents=True)
    (sdir / "outputs" / "report.txt").write_text("ok\n", encoding="utf-8")
    (sdir / "outputs" / "draft.csv").write_text("a,1\n", encoding="utf-8")
    wd = sdir / "demo_hello_gate_work"
    (wd / "work").mkdir(parents=True)
    (wd / "work" / "trials.json").write_text("[]", encoding="utf-8")
    (wd / "huge.pkl").write_bytes(b"x" * 10)                 # 后缀不在白名单
    up = sdir / "uploads"
    up.mkdir()
    (up / "input.igs").write_text("x", encoding="utf-8")     # 输入，不是产物
    (sdir / "session.json").write_text("{}", encoding="utf-8")
    (sdir / "notes.md").write_text("hi\n", encoding="utf-8")

    got = A._artifacts(_fake_S(sdir), "sid")["artifacts"]
    by_path = {a["path"]: a["kind"] for a in got}
    assert by_path.get("outputs/report.txt") == "deliverable", got
    assert by_path.get("outputs/draft.csv") == "deliverable", got
    assert by_path.get("notes.md") == "session", got
    assert by_path.get("demo_hello_gate_work/work/trials.json") == "work", got
    assert not any(p.startswith("uploads/") for p in by_path), got
    assert "session.json" not in by_path and not any(p.endswith(".pkl") for p in by_path), got
    # 交付物排在最前：接入方默认只该取这些
    kinds = [a["kind"] for a in got]
    assert kinds[0] == "deliverable" and set(kinds[-2:]) == {"work", "session"}, kinds


def test_fetching_an_artifact_stays_inside_the_session():
    """越界、绝对路径、不存在、超限、二进制配 text=1 —— 五种回法都要有明确形状。"""
    if not _have("fastapi"):
        return
    from fastapi import HTTPException
    sys.path.insert(0, str(ROOT / "tests"))
    from _support import sandbox

    A = _tokens_env("R", "A-act")
    sdir = sandbox("art-get")
    (sdir / "outputs").mkdir(parents=True)
    (sdir / "outputs" / "report.md").write_text("# 结论\n可以\n", encoding="utf-8")
    (sdir / "outputs" / "big.csv").write_text("a," * 4000 + "\n", encoding="utf-8")
    (sdir / "outputs" / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01")
    outside = sdir.parent / "别人的会话.md"
    outside.write_text("不该读到\n", encoding="utf-8")

    S = _fake_S(sdir)
    req = _Req("R")
    real = A._server
    A._server = lambda: S
    try:
        got = A.artifact("sid", req, path="outputs/report.md", text=1)
        assert got["content"].startswith("# 结论") and got["bytes"] > 0, got
        got2 = A.artifact("sid", req, path="outputs/pic.png")
        assert got2["b64"].startswith("iVBO"), got2["b64"][:8]

        def code_of(**kw):
            try:
                A.artifact("sid", req, **kw)
            except HTTPException as e:
                return e.status_code
            return None

        assert code_of(path="../别人的会话.md") == 403, "越出会话目录必须 403"
        assert code_of(path="/etc/passwd") == 400, "绝对路径必须 400"
        assert code_of(path="C:/Windows/win.ini") == 400, "盘符式绝对路径也必须 400"
        assert code_of(path="outputs/nope.txt") == 404, "不存在必须 404"
        assert code_of(path="outputs/pic.png", text=1) == 415, "二进制配 text=1 必须 415"
        assert code_of(path="outputs/big.csv", max_mb=0.0001) == 413, "超限必须 413"
    finally:
        A._server = real
        outside.unlink(missing_ok=True)


def test_hello_broadcasts_what_is_actually_mounted():
    """启动横幅与 hello 的 `mcp` 段必须同源：别一边说挂了、另一边说没挂。"""
    if not _have("fastapi"):
        return
    A = _tokens_env("R", "A-act")
    info = A.hello()
    mcp = info.get("mcp") or {}
    assert "mounted" in mcp and mcp.get("path") == "/mcp", mcp
    assert "first_moves" in info and any("catalog" in x for x in info["first_moves"]), \
        "hello 要把动线写在脸上：接入方读一遍就该知道第一步做什么"
    src = (ROOT / "app_main.py").read_text(encoding="utf-8")
    assert "MCP_STATE" in src, "启动横幅必须读同一份 MCP_STATE，不许再拼一份数据"


def test_cross_machine_deployers_can_open_the_mcp_host_gate():
    """MCP 的 Host 校验默认只放过 localhost —— 跨机接入必须能在 settings.json 里放行。

    真机探连接时撞到的：FastMCP 的 streamable-http 自带 DNS-rebinding 保护，
    `Host` 不在白名单直接 **421 / Invalid Host header**。服务明明是活的、token 也带对了，
    症状却像"MCP 没挂"。同事从另一台机器连 `http://<局域网IP>:8321/mcp` 一定撞上它。
    """
    if not (_have("fastapi") and _have("mcp")):
        return
    import tempfile

    import agent_api
    import agent_mcp
    from framework import config

    with tempfile.TemporaryDirectory() as td:
        sf = pathlib.Path(td) / "settings.json"
        sf.write_text(json.dumps({"agent_mcp_allowed_hosts": ["10.20.*:*", "test-host.local:8321"]}),
                      encoding="utf-8")
        real = (agent_api.SETTINGS_FILE, config.TEMPLATE_FILE, config.LOCAL_FILE)
        # `_transport_security()` 读的是 `config.merged()`（模板 ⊕ 本机覆盖），
        # 不是 `agent_api.SETTINGS_FILE` —— 只改后者等于没改，拿到的永远是默认白名单。
        agent_api.SETTINGS_FILE = config.TEMPLATE_FILE = sf
        config.LOCAL_FILE = pathlib.Path(td) / "缺失的覆盖.json"
        try:
            sec = agent_mcp._transport_security()
        finally:
            (agent_api.SETTINGS_FILE, config.TEMPLATE_FILE, config.LOCAL_FILE) = real
    assert sec is not None, "这一版 mcp 没给出 TransportSecuritySettings：改动方案要重新想"
    joined = " ".join(getattr(sec, "allowed_hosts", None) or [])
    assert "127.0.0.1" in joined, f"本机默认放行不能丢：{joined}"
    assert "10.20.*" in joined and "test-host.local:8321" in joined, f"配置里的没生效：{joined}"


def test_upload_by_path_is_denied_until_roots_are_configured():
    """`upload` 的 `path` 分支**默认拒**：没配 `agent_upload_roots` 就不许搬服务端本机文件。

    以前的出厂设置是"没配就允许本机任意可读文件，只打一行日志"。自部署的人不会去读
    那段注释，不能让"拿到 act token 就能读服务端全盘"成为默认值。
    `b64` 分支不受影响：远程客户端本来就走它。
    """
    if not _have("fastapi"):
        return
    import tempfile

    from fastapi import HTTPException

    from framework import config

    A = _tokens_env("R", "A-act")

    class _FakeServer:
        manager = type("M", (), {"get": staticmethod(lambda sid: {"sid": sid})})()
        TASK_RUNS = {}
        MAX_UPLOAD_BYTES = 1 << 20

    moved: list = []

    def _fake_loopback_file(request, path, filename, content):
        moved.append((filename, len(content)))
        return {"ok": True}

    real = (A._server, A._loopback_file, config.TEMPLATE_FILE, config.LOCAL_FILE)
    A._server = lambda: _FakeServer()
    A._loopback_file = _fake_loopback_file
    with tempfile.TemporaryDirectory() as td:
        root = pathlib.Path(td)
        config.TEMPLATE_FILE = root / "不存在的模板.json"
        config.LOCAL_FILE = root / "settings.local.json"
        allowed = root / "allowed"
        allowed.mkdir()
        inside = allowed / "ok.txt"
        inside.write_text("y", encoding="utf-8")
        outside = root / "secret.txt"
        outside.write_text("x", encoding="utf-8")
        try:
            # ① 没配 roots：拒。而且必须**先判白名单再判存在性** —— 对目录外的路径
            #    回"文件不存在"同样泄漏信息。
            try:
                A.upload("sid-1", A.UploadBody(path=str(outside)), _Req("A-act"))
                raise AssertionError("没配 agent_upload_roots 却放行了 path 上传")
            except HTTPException as e:
                assert e.status_code == 403 and "agent_upload_roots" in e.detail, e.detail
            assert A.hello()["upload_by_path"] is False, "hello 得如实说这条路是关的"

            # ② 配了 roots：目录外仍然拒，目录内放行
            config.LOCAL_FILE.write_text(
                json.dumps({"agent_upload_roots": [str(allowed)]}), encoding="utf-8")
            _tokens_env("R", "A-act")          # 配置文件变了 ⇒ 缓存戳变了，重新上膛
            try:
                A.upload("sid-1", A.UploadBody(path=str(outside)), _Req("A-act"))
                raise AssertionError("白名单外的 path 却放行了")
            except HTTPException as e:
                assert e.status_code == 403 and "不在服务端允许的目录里" in e.detail, e.detail
                assert str(allowed) not in e.detail, f"白名单本身不该回给调用方：{e.detail}"
            assert A.hello()["upload_by_path"] is True, "配了 roots 就该报开"
            A.upload("sid-1", A.UploadBody(path=str(inside)), _Req("A-act"))
            assert moved == [("ok.txt", 1)], moved

            # ③ b64 那条路始终可用（远程客户端只有这一条）
            import base64
            moved.clear()
            A.upload("sid-1", A.UploadBody(name="r.bin",
                                           b64=base64.b64encode(b"abc").decode()), _Req("A-act"))
            assert moved == [("r.bin", 3)], moved
        finally:
            (A._server, A._loopback_file,
             config.TEMPLATE_FILE, config.LOCAL_FILE) = real


def test_manifest_lets_an_agent_choose_a_task_without_running_it():
    """挑任务要能在**启动之前**完成：读说明书不许占挂起额度、不许碰业务模块。

    守的是三件事：
      · `catalog` 每条都带"跑完会交付哪些文件"，且可选性如实标出
      · `catalog/{id}` 能说出哪一步是人在环、哪一步开命令行
      · 不存在的 task_id 回 404 并附可跑的清单（而不是空 dict 让人以为它没产物）
    """
    if not _have("fastapi"):
        return
    from fastapi import HTTPException

    A = _tokens_env("R", "A-act")
    import server as S
    real = A._server
    A._server = lambda: S
    try:
        cat = A.catalog(_Req("R"))
        ids = [t["task_id"] for t in cat["tasks"]]
        assert "demo_budget_split" in ids and "demo_hello_gate" in ids, ids
        budget = next(t for t in cat["tasks"] if t["task_id"] == "demo_budget_split")
        names = {p["file"] for p in budget["products"]}
        assert {"alloc.csv", "report.md", "draft.csv"} <= names, budget["products"]
        assert any(p["optional"] for p in budget["products"]), "可选产物被抹平成必出了"
        hello = next(t for t in cat["tasks"] if t["task_id"] == "demo_hello_gate")
        assert {"report.txt"} <= {p["file"] for p in hello["products"]}, hello["products"]
        assert all(t["steps"] > 0 for t in cat["tasks"]), "有条任务读不出步骤构成"
        assert not any(t["manifest_error"] for t in cat["tasks"]), \
            [t["manifest_error"] for t in cat["tasks"] if t["manifest_error"]]

        man = A.catalog_one("demo_budget_split", _Req("R"))
        kinds = {s["name"]: s for s in man["steps"]}
        assert "听人的意见" in kinds and kinds["听人的意见"]["kind"] == "llm", kinds.keys()
        assert kinds["听人的意见"]["interactive"] is True, kinds["听人的意见"]
        assert kinds["收输入"]["interactive"] is False, "code 步不该被说成模型驱动"
        assert kinds["收输入"]["has_products"] is True, "登记了交付物的步要如实标"
        assert kinds["算分配"]["console"] is True, kinds["算分配"]
        assert man["form_module"], "有表单的任务要如实报 form_module（接入方据此知道起步会弹表单）"
        assert any("task_gate" in v for v in man["inputs_known"].values()), man["inputs_known"]
        assert not any(k in man for k in ("pkg_dir",)), "别把服务端绝对路径交给接入方"

        try:
            A.catalog_one("不存在的任务", _Req("R"))
            raise AssertionError("不存在的 task_id 居然放行了")
        except HTTPException as e:
            assert e.status_code == 404, e.status_code
            assert "demo_hello_gate" in str(e.detail), "404 该顺手给出可跑清单"
    finally:
        A._server = real


# ---------------------------------------------------------------- 交接件生成

def test_generated_handoff_carries_no_template_leftovers():
    """交接件必须由生成器产出：模板专属段与占位都不许留在发出去的那一份里。

    守的是"专业不专业"这条：让对方读一份写着"这只是模板，去跑我的脚本"的文档，
    等于把半成品当交付物发出去。
    """
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        toks = pathlib.Path(td) / "agent_tokens.json"
        toks.write_text(json.dumps({"read": "RD-TEST", "act": "ACT-TEST"}), encoding="utf-8")
        out = pathlib.Path(td) / "HANDOFF.local.md"
        r = subprocess.run([sys.executable, str(ROOT / "devtools" / "make_handoff.py"),
                            "--tokens", str(toks), "--out", str(out),
                            "--base", "http://127.0.0.1:9"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        assert r.returncode == 0, (r.stdout or "") + (r.stderr or "")
        body = out.read_text(encoding="utf-8")
    assert "RD-TEST" in body and "ACT-TEST" in body, "凭据没填进去"
    assert "{{" not in body, "还有没替换的占位"
    assert "TEMPLATE-ONLY" not in body and "这一份是模板" not in body, "模板专属段漏进了交付物"
    assert "由 `AGENT_HANDOFF.md`" in body, "缺出生信息（哪份模板、何时、对着哪个地址）"


def test_template_keeps_placeholders_and_keeps_secrets_out():
    """模板这边：三个占位必须在，真凭据必须在外面。"""
    src = (ROOT / "AGENT_HANDOFF.md").read_text(encoding="utf-8")
    for p in ("{{BASE_URL}}", "{{READ_TOKEN}}", "{{ACT_TOKEN}}"):
        assert p in src, f"模板少了占位 {p}（生成器会拒写）"
    live = pathlib.Path(ROOT / "agent_tokens.json")
    if live.is_file():
        t = json.loads(live.read_text(encoding="utf-8-sig"))
        for v in t.values():
            assert v and v not in src, "真凭据出现在模板里 —— 模板是进版本库的"


if __name__ == "__main__":
    failed = 0
    for _name, _fn in sorted(globals().items()):
        if _name.startswith("test_") and callable(_fn):
            try:
                _fn()
                print(f"PASS {_name}")
            except AssertionError as _e:
                failed += 1
                print(f"FAIL {_name}\n  {_e}")
            except Exception as _e:                      # noqa: BLE001
                failed += 1
                print(f"ERROR {_name}\n  {type(_e).__name__}: {_e}")
    print(f"\n{failed} failed")
    sys.exit(1 if failed else 0)
