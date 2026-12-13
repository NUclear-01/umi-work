# -*- coding: utf-8 -*-
"""外部 agent 接入层：`/api/agent/*`，两把 token（只读 / 可操作）。

为什么要有这一层
----------------
GUI 那套 `/api/*` 是**给人用的**：靠浏览器 cookie 鉴权、闸门应答里塞着表单归一化、
事件流是为"刷新页面能接回来"设计的 SSE。别的 agent 要接进来，需要的是
「我能看见什么 + 我能做什么 + 我做完了世界变成什么样」——这一层就是那层翻译。

三条硬约束（每条都有对应的闸门）
----------------------------------
1. **写操作一律回环调用自己的 `/api/*`**，绝不复制一份闸门应答逻辑。
   闸门有 `form`／`guide`／`multi_guide`／`choice`／`text` 五种形态，还带字段白名单、
   label 反查、multi_guide 分页字段合并（见 `server.respond_checkpoint`）——
   复制一份，它和 GUI 那份迟早漂移，而漂移的表现是"agent 答了，任务却卡着"。
2. **没配 token 就整层关闭**（默认拒绝）。这层能启停任务、能替人回答人在环闸门，
   默认敞开等于把方向盘焊死在门外。
3. **代答必须留痕**：外部 agent 回答闸门时，先往事件流里播一条 `🤖 外部 agent 代答`，
   人在界面上看得见"这句不是我说的"。假装是人本人的回答，是这层最不该犯的错。

token 从哪来
-----------
`settings.json` 根上：`{"agent_tokens": {"read": "...", "act": "..."}}`；
也认环境变量 `CAD_AGENT_READ_TOKEN` / `CAD_AGENT_ACT_TOKEN`（无配置文件时用）。
按 mtime 缓存 —— 换 token 不必重启服务。`read` 只够看，`act` 才能动手。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from framework import config

# 配置模板（进版本库）与本机覆盖（不进版本库）由 framework.config 统一合并。
SETTINGS_FILE = config.TEMPLATE_FILE
# 专用凭据文件（已进 .gitignore）：token 只写这里，不写进库模板；
# 兼容读 settings.json 的 agent_tokens 段，本文件优先。
TOKENS_FILE = Path(__file__).resolve().parent / "agent_tokens.json"
_ENV_READ = "CAD_AGENT_READ_TOKEN"
_ENV_ACT = "CAD_AGENT_ACT_TOKEN"

_cache: dict = {"mtime": None, "read": "", "act": ""}


# ============================================================ 鉴权

def _stamp(path: Path):
    try:
        return path.stat().st_mtime if path.is_file() else None
    except OSError:
        return None


def _json_blob(path: Path) -> dict:
    try:
        if path == SETTINGS_FILE:
            # 模板 ⊕ 本机覆盖（framework.config 的统一口径）：token 可能配在
            # 模板里、也可能只配在本机覆盖里，两处都要看到。
            return config.read_section("agent_tokens")
        if not path.is_file():
            return {}
        # `utf-8-sig` 而不是 `utf-8`：Windows 上 PowerShell 的 `-Encoding utf8`、
        # 记事本、Excel 导出都会写 BOM，而 BOM 会让 json.loads 直接抛错。
        # 表现是"token 明明配了却整层关闭"，只有一行日志，能排查半天。
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception as e:                           # noqa: BLE001 配置坏了就退回下一级来源
        print(f"[agent_api] 读 {path.name} 失败，按未配置处理: {e}")
        return {}


# 产物清单只认**类型**，不认任务名：会话目录里的东西分三类报给接入方。
# 白名单后缀而不是"全都要"，是因为工作目录里既有 20KB 的判据 json，
# 也有 18MB 的中间 pkl —— 全列出来，对方 agent 只会挑错东西。
_ARTIFACT_SUFFIXES = {".dxf", ".dwg", ".csv", ".json", ".txt", ".md", ".png",
                      ".jpg", ".pdf", ".xlsx", ".step", ".stp", ".igs", ".iges"}


def _artifacts(S, sid: str) -> dict:
    """会话内**可取走**的产物（path 一律相对会话目录，可直接回传给 `?path=`）。"""
    try:
        root = Path(str(S._session_dir(sid))).resolve()
    except Exception:                                   # noqa: BLE001 会话不存在就是没有产物
        return {"artifacts": [], "note": "没有该会话目录"}
    if not root.is_dir():
        return {"artifacts": [], "note": "没有该会话目录"}

    out, seen = [], set()

    def _add(p: Path, kind: str):
        try:
            rel = str(p.relative_to(root)).replace("\\", "/")
            if rel in seen or p.name in META_FILES or p.suffix.lower() not in _ARTIFACT_SUFFIXES:
                return
            seen.add(rel)
            st = p.stat()
            out.append({"path": rel, "bytes": st.st_size, "kind": kind,
                        "mtime": time.strftime("%Y-%m-%d %H:%M:%S",
                                               time.localtime(st.st_mtime))})
        except Exception:                              # noqa: BLE001 单个文件坏了不拦整份清单
            return

    outs = root / "outputs"
    if outs.is_dir():
        for p in sorted(outs.rglob("*")):
            if p.is_file():
                _add(p, "deliverable")                 # 右栏登记的交付物都在这
    for p in sorted(root.iterdir()):
        if p.is_file():
            _add(p, "session")
    for wd in sorted(p for p in root.iterdir() if p.is_dir() and p.name.endswith("_work")):
        for p in sorted(wd.rglob("*")):
            if p.is_file() and "/uploads/" not in f"/{p.relative_to(wd)}".replace("\\", "/"):
                _add(p, "work")                        # 工程中间件：试算阶梯、状态文件、图
    out.sort(key=lambda x: (x["kind"] != "deliverable", x["path"]))
    return {"artifacts": out, "root": str(root.relative_to(root.parent.parent))
            if _under(root, root.parent.parent) else "",
            "how_to_fetch": "GET /api/agent/session/%s/artifact?path=<path>[&text=1]" % sid}


def _tokens() -> dict:
    """两把 token：`agent_tokens.json`（不入库，优先）→ `settings.json` → 环境变量。

    按 mtime 热读：换 token 不必重启服务（改完下一个请求就生效）。
    """
    stamp = (_stamp(SETTINGS_FILE), _stamp(config.LOCAL_FILE), _stamp(TOKENS_FILE))
    if _cache["mtime"] != stamp:
        blob = {**_json_blob(SETTINGS_FILE), **_json_blob(TOKENS_FILE)}
        _cache.update(mtime=stamp,
                      read=str(blob.get("read") or os.environ.get(_ENV_READ) or ""),
                      act=str(blob.get("act") or os.environ.get(_ENV_ACT) or ""))
    return {"read": _cache["read"], "act": _cache["act"]}


def _disk_task_state(S, sid: str) -> dict:
    """直接回读 `session.json` 里的 task_state（缓存可能是旧的）。"""
    try:
        f = S._session_dir(sid) / "session.json"
        if not f.is_file():
            return {}
        return (json.loads(f.read_text(encoding="utf-8")) or {}).get("task_state") or {}
    except Exception:                                       # noqa: BLE001 读不动就当没有
        return {}


def _upload_roots() -> list:
    """`settings.json` 的 `agent_upload_roots`：`path` 方式能搬哪些目录。

    **默认拒**：没配这个键，`upload` 的 `path` 分支一律 403。
    以前的口径是"没配就允许本机任意可读文件"（只打一行日志）—— 那等于把
    "知道 act token 就能读服务端全盘"当默认值，自部署的人不会去读那段注释。
    `b64` 分支不受影响：远程客户端本来就走它。
    """
    try:
        data = config.merged()
        return [Path(str(x)) for x in (data.get("agent_upload_roots") or []) if str(x).strip()]
    except Exception:                                   # noqa: BLE001 配置坏了就当作没配（= 拒）
        return []


def _under(target, root) -> bool:
    try:
        Path(target).relative_to(Path(root).resolve())
        return True
    except Exception:                                   # noqa: BLE001
        return False


def _presented(request: Request) -> str:
    head = request.headers.get("x-agent-token") or ""
    if not head:
        auth = request.headers.get("authorization") or ""
        if auth.lower().startswith("bearer "):
            head = auth[7:].strip()
    return head


def need(request: Request, act: bool = False) -> str:
    """校验 token 并返回它的级别。没配置 = 整层关闭；级别不够 = 明确拒绝。"""
    t = _tokens()
    if not (t["read"] or t["act"]):
        raise HTTPException(503, "外部 agent 接口未启用：settings.json 里配 "
                                 "`agent_tokens: {read, act}` 后再试")
    got = _presented(request)
    if not got:
        raise HTTPException(401, "缺少 token（请求头 X-Agent-Token 或 Authorization: Bearer）")
    if t["act"] and got == t["act"]:
        return "act"
    if got == t["read"]:
        if act:
            raise HTTPException(403, "只读 token 不能执行这个操作，需要可操作 token")
        return "read"
    raise HTTPException(401, "token 不对")


# ============================================================ 回环转发与进程内读取

def _server():
    import server as S                                          # 延迟：避免循环导入
    return S


def _loopback(request: Request, path: str, body: bytes, ctype: str) -> Any:
    """回环调自己的端点：写语义与人在界面点一次完全一致。"""
    S = _server()
    base = str(request.base_url).rstrip("/")
    req = urllib.request.Request(
        base + path, data=body, method="POST",
        headers={"Content-Type": ctype, "Cookie": f"cad_agent_access={S.ACCESS_ID}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            text = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:                          # 原样转述服务的理由
        detail = e.read().decode("utf-8", "replace")[:400]
        try:
            detail = json.loads(detail).get("detail") or detail
        except Exception:                                        # noqa: BLE001
            pass
        raise HTTPException(e.code, f"上游拒绝：{detail}")
    except Exception as e:                                       # noqa: BLE001
        raise HTTPException(502, f"回环调用 {path} 失败：{type(e).__name__}: {e}")
    try:
        return json.loads(text)
    except Exception:                                            # noqa: BLE001
        return {"raw": text[:500]}


def _loopback_post(request: Request, path: str, payload: dict) -> Any:
    return _loopback(request, path, json.dumps(payload).encode("utf-8"), "application/json")


def _loopback_file(request: Request, path: str, filename: str, content: bytes) -> Any:
    """multipart 转发：宿主的上传接口只收 `file` 字段，那就照样给它 multipart。"""
    boundary = "----agentproxy" + uuid.uuid4().hex
    head = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
            f'filename="{filename}"\r\nContent-Type: application/octet-stream\r\n\r\n').encode("utf-8")
    body = head + content + f"\r\n--{boundary}--\r\n".encode("utf-8")
    return _loopback(request, path, body, f"multipart/form-data; boundary={boundary}")


def _run_or_404(sid: str):
    S = _server()
    run = S.TASK_RUNS.get(sid)
    if run is None:
        raise HTTPException(404, f"会话 {sid} 没有任务运行记录（服务重启过就没了，"
                                 f"历史请看 /api/agent/session/{sid}/state）")
    return S, run


def _gate_from_event(cp: dict) -> dict:
    """闸门事件的机器友好视图：问题、形态、可选值、表单字段键。"""
    cp = cp or {}
    if not cp:
        return {}
    fields = cp.get("fields") or (cp.get("guide") or {}).get("fields") or []
    pages = (cp.get("multi_guide") or {}).get("pages") or []
    if not fields and pages:
        fields = [f for pg in pages for f in ((pg.get("guide") or {}).get("fields") or [])]
    return {"cp_id": cp.get("cp_id"), "mode": cp.get("mode"),
            "prompt": cp.get("prompt"), "step": cp.get("step"),
            "step_label": cp.get("step_label"), "default": cp.get("default"),
            "options": [{"value": o.get("value"), "label": o.get("label")}
                        for o in (cp.get("options") or [])],
            "field_keys": [f.get("key") for f in fields if f.get("key")],
            "field_specs": [{"key": f.get("key"), "label": f.get("label"),
                             "type": f.get("type"), "default": f.get("default"),
                             "hint": f.get("hint")} for f in fields]}


def _gate_view(run) -> dict:
    return _gate_from_event(getattr(run, "checkpoint", None) or {})


def _run_view(sid: str, run) -> dict:
    """状态直接复用 `server.task_view_state(run)` —— 那是前端"对账"用的同一份真相。

    自己再拼一份字段子集，就会出现"agent 看到的和界面看到的不一样"，
    那种 bug 最难查：两边都"有道理"，只有对照时才露馅。
    """
    S = _server()
    v = dict(S.task_view_state(run))
    v["gate"] = _gate_view(run)                     # 另加一个机器友好的闸门视图
    v["error"] = str(v.get("error") or "")[:300]
    return v


# ============================================================ 路由

router = APIRouter(prefix="/api/agent")

CAPABILITIES = [
    {"method": "GET", "path": "/api/agent/hello", "token": "无",
     "what": "能力清单、MCP 挂载情况与本说明（不含任何数据）——接入第一步读它"},
    {"method": "GET", "path": "/api/agent/catalog", "token": "read",
     "what": "可跑的任务清单（id / 名称 / 变体 / 有无表单 / 步数 / 交付物名单）+ 当前占用额度"},
    {"method": "GET", "path": "/api/agent/catalog/{task_id}", "token": "read",
     "what": "单条任务的说明书：步骤构成、哪步由模型驱动（可能问人）、哪步开命令行、跑完交付哪些文件（含可选）"},
    {"method": "GET", "path": "/api/agent/sessions", "token": "read",
     "what": "会话列表（可按 task 过滤、limit 截断）：跨会话调度的入口"},
    {"method": "GET", "path": "/api/agent/tasks", "token": "read",
     "what": "所有任务运行概览（状态、待答闸门、token 用量）"},
    {"method": "GET", "path": "/api/agent/session/{sid}/artifacts", "token": "read",
     "what": "本会话可取走的产物清单（相对会话目录的 path / 字节数 / mtime / 种类）"},
    {"method": "GET", "path": "/api/agent/session/{sid}/artifact", "token": "read",
     "what": "取一个产物：?path=相对路径&text=1 回文本，默认回 base64；越界一律 403"},
    {"method": "GET", "path": "/api/agent/session/{sid}/state", "token": "read",
     "what": "一次跑完的结构化状态：步骤、判据摘要、待答闸门、交付物清单"},
    {"method": "GET", "path": "/api/agent/session/{sid}/events", "token": "read",
     "what": "增量拉事件（含前端时间线与心跳/每轮小结）；since=游标，wait=最多等几秒"},
    {"method": "GET", "path": "/api/agent/session/{sid}/console", "token": "read",
     "what": "命令行面板缓冲（工具链的原样输出）"},
    {"method": "GET", "path": "/api/agent/session/{sid}/gate", "token": "read",
     "what": "只看当前待答闸门（问题/形态/选项/表单字段）"},
    {"method": "POST", "path": "/api/agent/session", "token": "act",
     "what": "新建会话，返回 sid"},
    {"method": "POST", "path": "/api/agent/task/{sid}/start", "token": "act",
     "what": "启动任务 {task_id}（task_id 从 catalog 取，没有默认值）"},
    {"method": "POST", "path": "/api/agent/task/{sid}/answer", "token": "act",
     "what": "回答闸门 {text} 或 {fields:{键:值}}；会在界面上标注为外部 agent 代答"},
    {"method": "POST", "path": "/api/agent/task/{sid}/upload", "token": "act",
     "what": "往本会话 uploads/ 放文件：{name, b64} 总能用；{path: 服务端本机绝对路径} "
             "默认关闭，要服务端配了 agent_upload_roots 且 path 在目录内（见 hello.upload_by_path）"},
    {"method": "POST", "path": "/api/agent/task/{sid}/input_data", "token": "act",
     "what": "解析 uploads/ 里的参数文件作为本轮输入基底（要先 upload）"},
    {"method": "POST", "path": "/api/agent/task/{sid}/stop", "token": "act",
     "what": "请求中止当前任务"},
]


# 服务自述里要广播的 MCP 状态：mount 时由 mount_agent_api 填（没挂上就原样报 false，
# 别让人以为有 —— "连接被拒"与"这层没开"是两种完全不同的排障路径）
MCP_STATE: dict = {"mounted": False, "path": "/mcp", "transport": "streamable-http",
                   "server_name": "", "groups": [], "tools": []}

# 取产物的体积上限（MB）：默认 20，客户端可在 1~100 之间调。
# 为什么要上限：会话目录里躺着 10MB 级的 DXF，一次 base64 就是 13MB 文本，
# 直接塞进对方 agent 的上下文里，代价是它这一整轮都废了。
ARTIFACT_MAX_MB_DEFAULT = 20
META_FILES = {"session.json", "timings.jsonl", ".task.lock"}


@router.get("/hello")
def hello():
    """接入方第一步就读这里：不用 token，也不含任何业务数据。"""
    t = _tokens()
    return {"ok": True, "service": "UMI Work / CAD agent",
            "enabled": bool(t["read"] or t["act"]),
            "levels": {"read": bool(t["read"]), "act": bool(t["act"])},
            # 只报"开没开"，不报目录本身（那是服务端的路径信息）
            "upload_by_path": bool(_upload_roots()),
            "how_to_authenticate": "请求头 X-Agent-Token: <token>（或 Authorization: Bearer）",
            "endpoints": CAPABILITIES,
            "mcp": dict(MCP_STATE),
            "first_moves": [
                "1) GET /api/agent/catalog 看有哪些任务可跑（task_id 只能从这里取；每条带步数与交付物名单）",
                "1.5) GET /api/agent/catalog/{task_id} 看它吃什么、哪一步会问人、跑完出哪些文件（不启动就能读）",
                "2) POST /api/agent/session 建会话 → 需要输入就先 upload（表单的 file 字段认 uploads 里的文件名）",
                "3) POST /api/agent/task/{sid}/start {task_id} → 同一时刻只允许有限个挂起任务，被占会 409 并说明谁占着",
                "4) 轮询 GET /api/agent/session/{sid}/events（自己存 next 游标）；有 gate 就读 gate、再 answer",
                "5) 跑完 GET .../artifacts 列产物 → GET .../artifact?path=… 取字节（base64 或 ?text=1）",
            ],
            "note": "写操作会原样转给服务自己的 /api/*，语义与人在界面点一次一致。"}


@router.get("/catalog")
def catalog(request: Request):
    """可跑的任务清单 + 占用额度：这是"能不能调"的**发现面**。

    为什么要单独一个端点：`tasks` 只报在跑的 run，一个全新接入的 agent 拿不到
    合法的 `task_id`，只能猜 —— 猜错的表现是 404，看着像服务坏了。
    这里只报**声明**（注册表与 flow 元信息），不报任何业务数据。
    """
    need(request)
    S = _server()
    from framework import registry

    registry.discover()
    items = []
    for tid, entry in sorted(registry.TASKS.items()):
        m = _manifest_of(tid, entry)
        items.append({"task_id": tid,
                      "name": entry.get("name") or tid,
                      "description": str(entry.get("description") or "")[:300],
                      "tags": list(entry.get("tags") or []),
                      "variant": entry.get("variant") or "",
                      "variant_of": entry.get("variant_of") or "",
                      "workdir": entry.get("workdir") or "",
                      "has_form": bool(entry.get("form_module")),
                      "steps": len(m.get("steps") or []),
                      "products": m.get("products") or [],
                      "manifest_error": m.get("manifest_error") or ""})
    return {"tasks": items,
            "read_next": "想知道某条任务吃哪些输入、哪一步会问人、跑完出哪些文件："
                         "GET /api/agent/catalog/{task_id}",
            "load_errors": [str(x) for x in (getattr(registry, "LOAD_ERRORS", {}) or {})],
            "occupancy": {"max_suspended": getattr(S, "TASK_MAX_SUSPENDED", 1),
                          "now": len(getattr(S, "TASK_RUNS", {}) or {})}}


def _manifest_of(task_id: str, entry: dict) -> dict:
    """按声明拼一份"这条任务怎么用"的说明书（**不执行任何步骤、不碰业务模块**）。

    为什么要有它：接入方挑任务时真正要回答的是"我手上这些东西够不够跑、跑完能拿到什么"。
    只有 `has_form: true/false` 的话，它只能靠**启动任务**去撞第一个闸门 —— 那要占
    全局唯一的挂起额度，还会真烧模型。这里把 `task.yaml` + `flow.yaml` 里**已经声明过的**
    东西原样摊开：步骤构成、哪步由模型驱动、哪步开命令行、每步交付什么文件（含可选）。

    两个刻意的措辞：`interactive` 只说"这步由模型驱动、**可能**问人"，不保证问 ——
    问不问只有运行时 `gate` 说了算；字段清单与默认值**也只在运行时**，因为那一份是任务
    自己的 `form.py` 现算的（框架刻意不认识表单函数名），抄进声明就有两套真值。
    """
    from framework import describe

    out = {"task_id": task_id, "name": entry.get("name") or task_id,
           "description": str(entry.get("description") or ""),
           "tags": list(entry.get("tags") or []),
           "workdir": entry.get("workdir") or "",
           "variant": entry.get("variant") or "",
           "form_module": str(entry.get("form_module") or ""),
           "steps": [], "products": []}
    pkg = entry.get("pkg_dir")
    if not pkg:
        out["manifest_error"] = "注册表条目没有 pkg_dir（框架版本不匹配？）"
        return out
    try:
        man = describe.manifest_for_dir(pkg)
    except Exception as e:                                # noqa: BLE001 一条坏了不挡整个目录
        out["manifest_error"] = f"{type(e).__name__}: {str(e)[:200]}"
        return out
    for s in man.get("steps") or []:
        kind = str(s.get("kind") or "")
        row = {"name": s.get("name"), "kind": kind,
               "needs": list(s.get("needs") or []), "delivers": list(s.get("delivers") or []),
               # `deliverable` 在框架里的意思是"这一步登记了交付物"，不是"这一步问人"。
               # 两个字段各说各的：有没有产物 / 是不是模型驱动（**可能**问人，不保证）。
               # 真正问不问人只有运行时 `gate` 说了算 —— 那是任务的 `flow.yaml` 与代码决定的。
               "has_products": bool(s.get("deliverable")),
               "interactive": kind in ("llm", "collab"),
               "console": bool(s.get("console")), "note": str(s.get("note") or "")[:200]}
        out["steps"].append(row)
        for d in (s.get("deliverables") or []):
            out["products"].append({"step": s.get("name"), "file": d.get("file"),
                                    "label": str(d.get("label") or ""),
                                    "optional": bool(d.get("optional"))})
    out["inputs_known"] = {
        "form": "有 form_module ⇒ 起步会弹参数表单；字段键与默认值读第一个闸门（task_gate）",
        "files": "需要上传件的任务会在那一步的 note / 闸门文案里点名要什么文件；"
                 "先 upload_file 放进会话 uploads/ 再按文件名引用",
        "author_note": "任务作者若还没把输入清单写进声明，这里就只能给'去哪读'，给不出具体字段",
    }
    out["how_to_run"] = ["create_session → (upload_file) → start_task(task_id) → "
                         "task_events 轮询 → task_gate/answer_gate 应答 → list_artifacts → fetch_artifact"]
    return out


@router.get("/catalog/{task_id}")
def catalog_one(task_id: str, request: Request):
    """单条任务的说明书：步骤构成、哪步问人、哪步开命令行、跑完交付哪些文件。"""
    need(request)
    S = _server()
    from framework import registry

    registry.discover()
    entry = registry.TASKS.get(task_id)
    if entry is None:
        ids = sorted(k for k in registry.TASKS if not registry.TASKS[k].get("variant_of"))
        raise HTTPException(404, f"没有这个任务：{task_id}。可跑的清单见 GET /api/agent/catalog（{ids[:8]}）")
    out = _manifest_of(task_id, entry)
    out["occupancy"] = {"max_suspended": getattr(S, "TASK_MAX_SUSPENDED", 1),
                        "now": len(getattr(S, "TASK_RUNS", {}) or {})}
    return out


@router.get("/sessions")
def sessions(request: Request, limit: int = 50, task: str = ""):
    """会话列表：跨会话调度的入口（"把上一次那版产物拿过来"必须先能列出来）。"""
    need(request)
    S = _server()
    rows = []
    for it in (S.manager.list_sessions() or []):
        if task and str(it.get("task_id") or "") != task:
            continue
        rows.append({"session_id": it.get("id"), "title": it.get("title"),
                     "task_id": it.get("task_id"), "status": it.get("status"),
                     "updated_at": it.get("updated_at") or it.get("ts"),
                     "artifact_count": len(_artifacts(S, str(it.get("id") or ""))["artifacts"])})
        if len(rows) >= max(1, min(int(limit or 50), 200)):
            break
    return {"sessions": rows, "filter_task": task or None}


@router.get("/session/{sid}/artifacts")
def artifacts(sid: str, request: Request):
    """本会话**可取走**的产物清单（路径一律相对会话目录，取的时候原样回传）。"""
    need(request)
    S = _server()
    return dict(sid=sid, **_artifacts(S, sid))


@router.get("/session/{sid}/artifact")
def artifact(sid: str, request: Request, path: str = "", text: int = 0,
             max_mb: float = 0.0):
    """取一个产物的内容。

    三条硬规矩：

    1. **只能在会话目录内**：`path` 是相对路径，解析后必须仍在该会话目录下；
       绝对路径、`..`、越过会话根的软链一律 403（不给"知道 token 就能读整块盘"的机会）。
    2. **有体积上限**：默认 20MB，`max_mb` 最多调到 100。超限回 413 并说明怎么取
       （列目录、让对方要别的文件），不要把 10MB 的 DXF 变成 13MB 的 base64 灌进对方上下文。
    3. **两种回法**：默认 `b64`（通用、二进制安全）；`?text=1` 直接回 `content` 文本，
       读报告 / CSV / json 时省一次解码。二进制文件加 `text=1` 会回 415。
    """
    need(request)
    S = _server()
    root = Path(str(S._session_dir(sid))).resolve()
    if not root.is_dir():
        raise HTTPException(404, f"没有会话目录：{sid}")
    raw = str(path or "").strip().replace("\\", "/")
    # 绝对路径必须先拒：早先这里先 lstrip("/") 再判，等于把 "/etc/passwd" 悄悄变成
    # "etc/passwd" 继续找 —— 症状是"看着拦了，其实放过去了"，比 403 更坏
    if not raw or raw.startswith("/") or (len(raw) > 1 and raw[1] == ":"):
        raise HTTPException(400, "要传相对路径，例如 outputs/report.md")
    rel = raw.lstrip("/")
    target = (root / rel).resolve()
    if not _under(target, root):
        raise HTTPException(403, "只能读该会话目录内的文件（相对路径，不许越界）")
    if not target.is_file():
        raise HTTPException(404, f"没有这个产物：{rel}（先用 .../artifacts 列一遍）")

    cap = int(round((float(max_mb or 0) or ARTIFACT_MAX_MB_DEFAULT) * 1024 * 1024))
    cap = max(1024, min(cap, 100 * 1024 * 1024))
    size = target.stat().st_size
    if size > cap:
        raise HTTPException(413, f"{rel} 有 {size // 1024}KB，超过上限 "
                                 f"{cap // (1024 * 1024)}MB：换文件取，或调大 max_mb（≤100）")
    raw = target.read_bytes()
    out = {"ok": True, "sid": sid, "path": rel, "bytes": size,
           "mtime": _stamp(target), "sha256": hashlib.sha256(raw).hexdigest()[:16]}
    if int(text or 0):
        try:
            out["content"] = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise HTTPException(415, f"{rel} 不是文本，去掉 text=1 取 base64") from None
    else:
        out["b64"] = base64.b64encode(raw).decode("ascii")
    return out


@router.get("/tasks")
def tasks(request: Request):
    need(request)
    S = _server()
    return {"runs": [_run_view(sid, run) for sid, run in sorted(S.TASK_RUNS.items())],
            "waiting": [sid for sid, run in S.TASK_RUNS.items() if run.status == "waiting"]}


@router.get("/session/{sid}/gate")
def gate(sid: str, request: Request):
    """当前待答闸门。活 run 没有就回退到**落盘的那一份**：
    历史/中断会话的"卡在哪个闸门上"同样是接入方要知道的事，不该 404 了事。"""
    need(request)
    S = _server()
    run = S.TASK_RUNS.get(sid)
    if run is not None:
        return {"sid": sid, "live": True, "status": run.status, "gate": _gate_view(run)}
    t = _disk_task_state(S, sid)                                 # 不用缓存：可能是旧的
    return {"sid": sid, "live": False, "status": t.get("status"),
            "gate": _gate_from_event(t.get("checkpoint") or {})}


@router.get("/session/{sid}/state")
def state(sid: str, request: Request):
    """前后端信息一次拿全：状态机 + 判据摘要 + 交付物 +（若有）活着的 run。"""
    need(request)
    S = _server()
    sess = S.manager.get(sid)                                    # 历史会话也能读
    # 与宿主自己的 /api/session/{sid} 同一条规则：有活 run 就以 `run.state_dict()` 为准。
    # 不这么做会撞上真机踩过的那次：agent 自己建会话 → 跑完 → 立刻读 state，
    # 拿到的却是建会话时缓存的那份空 task_state（status=None、usage=null），
    # 而磁盘上早就写着 done —— 表现是"任务明明完成了，状态却读不到"。
    run = S.TASK_RUNS.get(sid)
    t = run.state_dict() if run is not None else (sess.get("task_state") or {})
    if not t.get("status"):
        t = _disk_task_state(S, sid) or t                        # 缓存比磁盘旧时的兜底
    work = next((p for p in S._session_dir(sid).glob("*_work") if p.is_dir()), None)
    out = {"sid": sid, "title": sess.get("title"), "kind": sess.get("kind"),
           "status": t.get("status"), "error": t.get("error"),
           "usage": t.get("usage"), "finished_at": t.get("finished_at"),
           "steps": [{"name": m.get("name"), "kind": m.get("kind")}
                     for m in ((t.get("flow") or {}).get("meta") or [])],
           "verdict": (t.get("data") or {}).get("verdict") or {},
           "gate": (t.get("checkpoint") or {}),
           "log_tail": [x.get("text") for x in (t.get("log") or [])][-12:],
           "rail": (t.get("rail") or [])[-6:],
           "deliverables": [], "started_at": t.get("started_at")}
    sdir = S._session_dir(sid)
    # 产物清单只走 `_artifacts()` 这一份（这里以前硬编码过某个任务的产物名前缀，
    # 等于把某个具体任务的命名规则写进公开接入层，而且换一个任务的产物就看不见）
    out["deliverables"] = _artifacts(S, sid)["artifacts"]
    if work:
        lay = work / "layouts"
        out["layouts"] = [p.name for p in sorted(lay.glob("*.json"))] if lay.is_dir() else []
        tp = work / "work" / "trials.json"
        if tp.is_file():
            try:
                tr = json.loads(tp.read_text(encoding="utf-8"))
                out["trials"] = {"total": len(tr),
                                 "clean": [x.get("trial") for x in tr if x.get("clean")],
                                 "last": tr[-1].get("trial") if tr else None}
            except Exception:                                    # noqa: BLE001
                out["trials"] = {"error": "trials.json 读不动"}
    if sid in S.TASK_RUNS:
        out["live"] = _run_view(sid, S.TASK_RUNS[sid])
    return out


@router.get("/session/{sid}/events")
def events(sid: str, request: Request, since: int = 0, wait: float = 0.0,
           limit: int = 400):
    """增量拉事件（agent 不用处理 SSE）。`wait>0` 时最多挂这么久等新事件。"""
    need(request)
    S, run = _run_or_404(sid)
    idx, got = max(0, int(since)), []
    deadline = time.time() + max(0.0, min(float(wait), 60.0))
    while True:
        batch, status, total = run.snapshot(idx)
        if batch:
            got.extend(batch)
            idx += len(batch)
        if len(got) >= limit or time.time() >= deadline or status in S.TERMINAL_STATUSES:
            break
        time.sleep(0.3)
    return {"sid": sid, "status": run.status, "next": idx, "events": got[:limit],
            "gate": _gate_view(run)}


@router.get("/session/{sid}/console")
def console(sid: str, request: Request, since: int = -1, tail: int = 200):
    """命令行原文。`since=-1`（默认）给最后 `tail` 行；给了 `since` 就从那个下标往后拉。"""
    need(request)
    _S, run = _run_or_404(sid)
    with run.lock:                                      # 与 server 同一把锁，别读到半行
        buf = list(getattr(run, "console", []) or [])
    start = max(0, len(buf) - int(tail)) if since < 0 else max(0, int(since))
    return {"sid": sid, "total": len(buf), "next": len(buf), "lines": buf[start:]}


# ---------------------------------------------------------------- 写操作（都要 act）

class StartBody(BaseModel):
    task_id: str


class AnswerBody(BaseModel):
    text: str = ""
    fields: dict | None = None


class UploadBody(BaseModel):
    name: str = ""          # 落成什么文件名（不填就用 path 的名字）
    path: str = ""          # 服务端本机的绝对路径（本机 agent 最省事的一条路）
    b64: str = ""           # 远程客户端走这条：文件内容的 base64


class InputDataBody(BaseModel):
    filename: str           # 必须已经在本会话的 uploads/ 里


def _mark_provenance(run, text: str):
    """在时间线上留一条"这不是人说的"。假装是人本人的回答是不可接受的。"""
    try:
        run.emit({"type": "task_progress", "kind": "human", "content": f"🤖 {text}"})
    except Exception:                                            # noqa: BLE001 留痕失败不挡操作
        pass


@router.post("/session")
def new_session(request: Request):
    need(request, act=True)
    return _loopback_post(request, "/api/session", {})


@router.post("/task/{sid}/start")
def start(sid: str, body: StartBody, request: Request):
    need(request, act=True)
    S = _server()
    if sid in S.TASK_RUNS and getattr(S.TASK_RUNS[sid], "alive", False):
        raise HTTPException(409, "本会话已有未结束的任务")
    out = _loopback_post(request, f"/api/task/{sid}/start", {"task_id": body.task_id})
    run = S.TASK_RUNS.get(sid)
    if run is not None:
        _mark_provenance(run, f"外部 agent 启动任务（{body.task_id}）")
    return out


@router.post("/task/{sid}/answer")
def answer(sid: str, body: AnswerBody, request: Request):
    need(request, act=True)                       # 先鉴权再查资源：顺序反了就是拿 404 试探
    _S, run = _run_or_404(sid)
    brief = body.text.strip() or json.dumps(body.fields or {}, ensure_ascii=False)[:120]
    _mark_provenance(run, f"外部 agent 代答闸门：{brief}")
    return _loopback_post(request, f"/api/task/{sid}/respond",
                          {"text": body.text, "fields": body.fields})


@router.post("/task/{sid}/stop")
def stop(sid: str, request: Request):
    need(request, act=True)
    _, run = _run_or_404(sid)
    _mark_provenance(run, "外部 agent 请求中止任务")
    return _loopback_post(request, f"/api/task/{sid}/stop", {})


@router.post("/task/{sid}/upload")
def upload(sid: str, body: UploadBody, request: Request):
    """往本会话的 uploads/ 放一个文件（表单的 file 字段与"导入 input_data.py"都靠它）。

    两条路：`path` 给**服务端本机**的 agent（直接指绝对路径，最省事），
    `b64` 给远程客户端。`path` 能把服务端可读的文件搬进会话，所以它**默认关闭**：
    必须在 `settings.local.json` 的 `agent_upload_roots` 里列出允许的目录，
    没配或越界一律 403。`b64` 不受这条限制。
    """
    need(request, act=True)
    S = _server()
    S.manager.get(sid)                                   # 会话不存在就 404，别往黑洞里传
    content, name = b"", ""
    if body.path:
        roots = _upload_roots()
        if not roots:
            raise HTTPException(403, "按 path 搬服务端本机文件默认关闭：请先在 "
                                     "settings.local.json 的 agent_upload_roots 里列出允许的目录，"
                                     "或改用 {b64, name} 上传")
        p = Path(body.path)
        # 先判目录再判存在：白名单外的时候不许回"文件不存在"，那也是一条信息。
        # 同理，错误里不回白名单本身 —— 那是服务端的目录布局（hello 也只报开没开）。
        if not any(_under(p.resolve(), r) for r in roots):
            raise HTTPException(403, "path 不在服务端允许的目录里（agent_upload_roots）")
        if not p.is_file():
            raise HTTPException(400, f"本机文件不存在：{p}")
        content, name = p.read_bytes(), (body.name or p.name)
    elif body.b64:
        try:
            content = base64.b64decode(body.b64, validate=False)
        except Exception as e:                           # noqa: BLE001
            raise HTTPException(400, f"b64 解不开：{e}")
        name = body.name or "upload.bin"
    else:
        raise HTTPException(400, "要 path（服务端本机文件）或 b64（远程上传），二选一")
    limit = int(getattr(S, "MAX_UPLOAD_BYTES", 64 * 1024 * 1024))
    if not content:
        raise HTTPException(400, "空文件")
    if len(content) > limit:
        raise HTTPException(413, f"超过上限 {limit // (1024 * 1024)}MB")
    run = S.TASK_RUNS.get(sid)
    if run is not None:
        _mark_provenance(run, f"外部 agent 上传文件 {name}（{len(content)} 字节）")
    out = _loopback_file(request, f"/api/upload/{sid}", name, content)
    if body.path:
        print(f"[agent_api] 外部 agent 从本机路径上传：{body.path} → 会话 {sid}")
    return out


@router.post("/task/{sid}/input_data")
def input_data(sid: str, body: InputDataBody, request: Request):
    """解析 uploads/ 里那份 input_data.py 并暂存为本轮输入基底（要先 upload）。"""
    need(request, act=True)
    _, run = _run_or_404(sid)
    _mark_provenance(run, f"外部 agent 导入参数文件 {body.filename}")
    return _loopback_post(request, f"/api/task/{sid}/import_input_data",
                          {"filename": body.filename})


def mount_agent_api(app):
    """server.py 只需要这一句。挂不上不影响 GUI 照常跑。"""
    app.include_router(router)
    mcp_on = False
    try:
        from agent_mcp import describe as _mcp_describe
        from agent_mcp import mount_mcp_into
        mcp_on = mount_mcp_into(app)
        MCP_STATE.update(_mcp_describe())
    except Exception as e:                                  # noqa: BLE001 MCP 是加法
        print(f"[agent_api] MCP 层没挂上（HTTP 接入层照常可用）：{type(e).__name__}: {e}")
        MCP_STATE.update({"mounted": False, "why_not": f"{type(e).__name__}: {e}"[:200]})
    t = _tokens()
    print(f"[agent_api] 外部接入层已挂载 /api/agent/*"
          f"{' + /mcp（MCP streamable-http）' if mcp_on else ''}"
          f"（只读 token {'已配' if t['read'] else '未配'}、"
          f"可操作 token {'已配' if t['act'] else '未配'}"
          f"{'' if (t['read'] or t['act']) else ' —— 整层暂时关闭'}）")
    if mcp_on:
        # 广播：接入方要的是"地址 + 有几把工具 + 怎么鉴权"，一次启动日志说全，
        # 别让人去翻代码。hello 里同一份数据（MCP_STATE）是给机读的。
        print(f"[agent_mcp] MCP 已广播 → {MCP_STATE.get('path')}"
              f"（transport={MCP_STATE.get('transport')}，"
              f"能力组 {'/'.join(MCP_STATE.get('groups') or []) or '（空）'}，"
              f"{len(MCP_STATE.get('tools') or [])} 个工具；"
              f"客户端配置见 docs/13-agent-api.md）")
