# -*- coding: utf-8 -*-
"""生成**前端清单**（`docs/static-inventory.json`）——前端瘦身先要有读数。

为什么先量不动手
----------------
`static/app.js` 六千多行、零测试覆盖（后端全绿不代表界面还活着），所以删除的依据
必须是**逐个点名**的证据，不能是"我看着像死的"。这个工具只干一件事：把三个数
变成可核对的清单——

    ① 死函数（从任何入口都到不了）
    ② 超过 80 行的函数（拆结构的下刀处）
    ③ 与后端事件类型对不上的分支（前端在等一个永远不会来的事件 / 后端发了没人接）

    python devtools/frontend_inventory.py            # 重新生成 JSON
    python devtools/frontend_inventory.py --check    # 只检查是否过期（守门测试用）
    python devtools/frontend_inventory.py --md       # 打 markdown 表（贴 docs 用）

不引 Node 工具链：JS 用"剥字符串/注释 + 大括号配对"这种朴素解析，够用且可核对。

口径与它的偏心（读结果前必读）
------------------------------
- **可达性**而不是"零引用"：入口 = `index.html` 里内联处理器出现的标识符、
  JS 顶层语句（不在任何函数体内）引用的名字、挂到 `window` 上的名字。
  从入口做闭包，到不了的才算死——只看"零引用"会漏掉"只被死函数调"的那一串。
- 局部变量会**冒充**引用：`const el = $("railCards")` 里的 `el` 和顶层函数 `el()`
  同名，图上一条边就把它算成活的。所以这套口径**只会把死的说成活，不会把活的说成死**
  ——正因如此，它报出来的"死"才敢拿去当删除依据，报出来的"活"不能当保留证据。
  这个偏心成立有两个前提，都被测试钉住：① 剥皮时**模板插值 `${…}` 里的代码要保留**
  （第一版没保留，5 个活函数被误报成死的）；② 报出来的每个死函数，在**原始文本**里
  除声明行外不能有第二次出现（守门测试独立复核这条，不依赖同一套启发式）。
- 事件类型的后端真值 = 活代码 py 里的字面量（`"type": "x"` / `emit("x", …)`），
  排除 `_archive/`、`tests/`、`devtools/`（那是本地查看器自己的事件，不是这个前端的）。
- DOM id：JS 查了但 `index.html` 没有、JS 自己也不创建的，是**候选**证据
  （模板字符串里造的 id 也算 JS 自己造的），只报不设闸。
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "static-inventory.json"

JS_FILES = ("static/app.js", "static/markdown.js")
HTML_FILE = "static/index.html"
LONG_FN_LINES = 80                 # 超过这么多行就点名（拆模块的下刀处）

# 后端事件的搜索范围：活代码。devtools/ 与 _archive/ 不算这个前端的真值。
BACKEND_PY_FILES = ("server.py", "action_agent.py", "agent_api.py")
BACKEND_PY_DIRS = ("framework", "tasks")
BACKEND_SKIP_PARTS = {"_archive", "tests", "node_modules"}

EVENT_JS_RES = (
    re.compile(r"""\bcase\s+["']([a-z][a-z0-9_]*)["']\s*:"""),
    re.compile(r"""\b(?:\w+\.type|\bt)\s*===?\s*["']([a-z][a-z0-9_]*)["']"""),
)
# 不是事件的 "type" 字面量：JSON-schema 类型与消息块类型
NON_EVENTS = {"text", "image_url", "function", "object", "array", "string",
              "integer", "boolean", "number", "json_object", "__done__",
              "hidden", "file", "rows", "select", "int", "none"}

def name_re(name: str):
    """标识符边界要带上 `$`：`$` 是本仓库最常用的函数名，`\b` 对它不成立。"""
    return re.compile(r"(?<![\w$])" + re.escape(name) + r"(?![\w$])")


# ---------- JS 剥皮：把注释与字符串内容抹成空格（长度、行数不变） ----------

def strip_js(text: str) -> str:
    """返回同长度的文本，注释与字符串/模板字面量的**内容**变成空格。

    为什么先剥皮：引用计数不能被注释和字符串污染（注释里提到函数名 ≠ 调了它），
    大括号配对也不能看见字符串里的 `}`。

    **模板插值 `${…}` 例外，必须保留**：里面是真代码。把整个模板抹成空格，
    `` `${formatTime(s.created_at)}` ``、`` `${railFileName(…)}` `` 这些真调用就全看不见，
    活函数会被误报成死的。**假死比假活危险**：假活只是没删干净，假死是把在跑的
    路径删掉。
    """
    out = list(text)
    i, n = 0, len(text)
    state = "code"          # code | line | block | sq | dq | tpl | regex
    quote_of = {"'": "sq", '"': "dq", "`": "tpl"}
    openers = []            # 开括号栈："b"=普通 `{`，"interp"=`${`（要回到模板态）
    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if state == "code":
            if c == "/" and nxt == "/":
                out[i] = out[i + 1] = " "
                state = "line"
                i += 2
                continue
            if c == "/" and nxt == "*":
                out[i] = out[i + 1] = " "
                state = "block"
                i += 2
                continue
            if c in quote_of:
                state = quote_of[c]
                i += 1
                continue
            if c == "{":
                openers.append("b")
                i += 1
                continue
            if c == "}":
                if openers and openers[-1] == "interp":
                    openers.pop()
                    out[i] = " "          # 这是 `${…}` 的收尾：回到模板态
                    state = "tpl"
                elif openers:
                    openers.pop()
                i += 1
                continue
            if c == "/":
                # 正则字面量：只在"这里该有个操作数"的位置才成立，否则除号会把
                # 后面整段吞掉（那正是假阴性的来源）
                j = i - 1
                while j >= 0 and text[j] in " \t":
                    j -= 1
                prev = text[j] if j >= 0 else "\n"
                if prev in "(,=:!&|?{;[\n+-*%":
                    state = "regex"
            i += 1
            continue
        if state == "line":
            if c == "\n":
                state = "code"
            else:
                out[i] = " "
            i += 1
            continue
        if state == "block":
            if c == "*" and nxt == "/":
                out[i] = out[i + 1] = " "
                state = "code"
                i += 2
                continue
            if c != "\n":
                out[i] = " "
            i += 1
            continue
        if state == "tpl":
            if c == "\\":
                out[i] = " "
                if i + 1 < n and text[i + 1] != "\n":
                    out[i + 1] = " "
                i += 2
                continue
            if c == "`":
                state = "code"
                i += 1
                continue
            if c == "$" and nxt == "{":
                out[i] = out[i + 1] = " "
                openers.append("interp")
                state = "code"            # 插值里是代码：不抹
                i += 2
                continue
            if c != "\n":
                out[i] = " "
            i += 1
            continue
        if state in ("sq", "dq"):
            if c == "\\":
                out[i] = " "
                if i + 1 < n and text[i + 1] != "\n":
                    out[i + 1] = " "
                i += 2
                continue
            if state == quote_of.get(c):
                state = "code"
                i += 1
                continue
            if c == "\n":                 # 单双引号不跨行
                state = "code"
                i += 1
                continue
            out[i] = " "
            i += 1
            continue
        if state == "regex":
            if c == "\\":
                out[i] = " "
                if i + 1 < n and text[i + 1] != "\n":
                    out[i + 1] = " "
                i += 2
                continue
            if c == "\n":                        # 正则不跨行：那不是正则，收回
                state = "code"
                i += 1
                continue
            if c == "/":
                state = "code"
            elif c != "\n":
                out[i] = " "
            i += 1
            continue
        i += 1
    return "".join(out)


# ---------- 顶层声明与函数体范围 ----------

DECL_RES = (
    ("function", re.compile(r"^(?:async\s+)?function\s+([A-Za-z_$][\w$]*)")),
    ("arrow", re.compile(r"^(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)"
                         r"(?:function\b|\([^)]*\)\s*=>|[A-Za-z_$][\w$]*\s*=>)")),
    ("class", re.compile(r"^class\s+([A-Za-z_$][\w$]*)")),
)


def _extent(lines, start_idx: int) -> int:
    """函数体的**结束行下标**（0-based）。顶层声明在第 0 列，所以配对到大括号回到
    0 层即为结束；单行箭头（同行 `;` 收尾、没有 `{`）算一行。
    """
    depth = 0
    seen_open = False
    for idx in range(start_idx, len(lines)):
        for ch in lines[idx]:
            if ch == "{":
                depth += 1
                seen_open = True
            elif ch == "}":
                depth -= 1
                if seen_open and depth == 0:
                    return idx
        if not seen_open:
            body = lines[idx].rstrip()
            if body.endswith(";") or body.endswith("}"):
                return idx
    return len(lines) - 1


def _declarations(stripped: str):
    """[{name, kind, start, end}]；start/end 是 0-based 行下标（含首尾）。"""
    lines = stripped.split("\n")
    out, taken = [], [False] * len(lines)
    for i, ln in enumerate(lines):
        if taken[i] or not ln or ln[0] in " \t":
            continue                   # 只认第 0 列的声明（本仓库的顶层风格）
        for kind, rx in DECL_RES:
            m = rx.match(ln)
            if not m:
                continue
            end = _extent(lines, i)
            for k in range(i, end + 1):
                taken[k] = True
            out.append({"name": m.group(1), "kind": kind, "start": i, "end": end})
            break
    return out


# ---------- 行区间取舍（函数体 / 顶层胶水） ----------

def _mask(nlines: int, ranges) -> list:
    inside = [False] * nlines
    for a, b in ranges:
        for i in range(max(0, a), min(nlines, b + 1)):
            inside[i] = True
    return inside


def _only(text: str, ranges) -> str:
    """只保留给定行区间内的行（其余换空行，行号不变）。"""
    lines = text.split("\n")
    keep = _mask(len(lines), ranges)
    return "\n".join(ln if keep[i] else "" for i, ln in enumerate(lines))


def _outside(text: str, ranges) -> str:
    """去掉给定行区间后的文本（= 顶层胶水代码）。"""
    lines = text.split("\n")
    keep = _mask(len(lines), ranges)
    return "\n".join("" if keep[i] else ln for i, ln in enumerate(lines))


def _count(text: str, name: str) -> int:
    return len(name_re(name).findall(text))


def _html_inline_names(html_raw: str) -> set:
    """HTML 里可能调 JS 的地方：内联事件处理器里的标识符。"""
    out = set()
    for m in re.finditer(r"\bon[a-z]+=\"([^\"]*)\"", html_raw):
        out.update(re.findall(r"[A-Za-z_$][\w$]*", m.group(1)))
    return out


# ---------- 汇总 ----------

def _emit_call_names() -> set:
    return {"emit", "_emit", "sink", "put_nowait"}


def _str_consts(node):
    """这个表达式里的字符串字面量；`A if cond else B` 两支都收。

    为什么专门处理 IfExp：`server.py:1607` 就是
    `{"type": "task_done" if status == "done" else "task_error"}`，
    按行正则只抓到 `task_done`，把 `task_error` 误报成"前端在等一个不会来的事件"。
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.IfExp):
        return _str_consts(node.body) + _str_consts(node.orelse)
    return []


def _backend_events() -> dict:
    """后端会发的事件类型（AST，不是行正则）。

    用 AST 的三个理由：docstring 里的反例（`ctx.emit("message", …)`）不算发，
    JSON-schema 的 `{"type": "json_object"}` 不算事件，三元发法两支都看得见。
    """
    hits: dict[str, list] = {}

    def add(name: str, where: str):
        if not re.fullmatch(r"[a-z][a-z0-9_]*", name) or name in NON_EVENTS:
            return
        hits.setdefault(name, []).append(where)

    files = [ROOT / f for f in BACKEND_PY_FILES]
    for d in BACKEND_PY_DIRS:
        base = ROOT / d
        if base.is_dir():
            files += sorted(base.rglob("*.py"))
    for p in files:
        if not p.is_file():
            continue
        try:
            rel = p.relative_to(ROOT).as_posix()
        except ValueError:
            continue
        if set(Path(rel).parts) & BACKEND_SKIP_PARTS:
            continue
        try:
            tree = ast.parse(p.read_text(encoding="utf-8"))
        except Exception:                                  # noqa: BLE001
            continue
        for node in ast.walk(tree):
            where = f"{rel}:{getattr(node, 'lineno', 1)}"
            if isinstance(node, ast.Call):
                fn = node.func
                fname = (fn.id if isinstance(fn, ast.Name)
                         else fn.attr if isinstance(fn, ast.Attribute) else "")
                if (fname in _emit_call_names() and node.args
                        and isinstance(node.args[0], ast.Constant)):
                    for s in _str_consts(node.args[0]):
                        add(s, where)
            elif isinstance(node, ast.Dict):
                for k, v in zip(node.keys, node.values):
                    if isinstance(k, ast.Constant) and k.value == "type":
                        for s in _str_consts(v):
                            add(s, where)
    return hits


def _frontend_events(js_raw: str, decls) -> dict:
    """前端认识的事件类型 → 首个出现位置（只认两个事件分发器体内）。

    喂**原文**：事件类型就写在字符串字面量里，剥皮后正好被抹成空格。
    """
    hits: dict[str, list] = {}
    for d in decls:
        if d["name"] not in ("handleTaskEvent", "handleEvent"):
            continue
        lines = js_raw.split("\n")[d["start"]:d["end"] + 1]
        for off, ln in enumerate(lines):
            for rx in EVENT_JS_RES:
                for m in rx.finditer(ln):
                    hits.setdefault(m.group(1), []).append(
                        f"{d['file']}:{d['start'] + off + 1}")
    return hits


MAP_LINE_RX = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*:\s*([A-Za-z_][A-Za-z0-9_]*)\s*,?\s*$")
# 三个分发器都是查表；一张都不能漏，漏了就是"事件对量具隐形"
EVENT_MAPS = ("TASK_EVENT_HANDLERS", "CHAT_EVENT_HANDLERS", "MANAGER_EVENT_HANDLERS")


def _task_event_map(js_raw: str, const_name: str = "TASK_EVENT_HANDLERS") -> dict:
    """事件映射表分发：`task_xxx: onXxxEvent` / 箭头函数两种值都合法。

    为什么单独抽：分发器是查表，事件名不再出现在 `handleTaskEvent` 的函数体里，
    而 `_frontend_events` **只扫那两个分发器的体内** —— 量具不跟着查表走，
    任务事件就对它直接隐形（`backend_only` 会虚高）。
    口径不跟着搬家的话，事件对表就退化成"只比聊天那一半"，而且是**静默**退化。
    """
    m = re.search(rf"const {const_name} = \{{(.*?)\n\}};", js_raw, re.S)
    if not m:
        return {"events": {}, "named": {}, "inline": [], "duplicates": []}
    base = js_raw[:m.start()].count("\n") + 1
    events: dict[str, list] = {}
    named: dict[str, str] = {}
    inline: list[str] = []
    seen: list[str] = []
    duplicates: list[str] = []

    def _note(key: str, where: str, fn: str = "") -> None:
        if key in seen:
            # 对象字面量里的重复键：JS 静默保留最后一个，前一个处理函数整个作废
            duplicates.append(f"{key}（{where}）")
        seen.append(key)
        events.setdefault(key, []).append(where)
        if fn:
            named[key] = fn
        else:
            inline.append(key)

    for off, ln in enumerate(m.group(1).split("\n"), start=1):
        s = ln.strip()
        if not s or s.startswith("//"):
            continue
        where = f"{JS_FILES[0]}:{base + off}"
        km = MAP_LINE_RX.match(ln)
        if km:
            _note(km.group(1), where, km.group(2))
        else:
            em = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*:", ln)
            if em:
                _note(em.group(1), where)
    return {"events": events, "named": named, "inline": inline,
            "duplicates": duplicates}


def _dom_ids(js_raw: str, html_raw: str) -> dict:
    """JS 查了哪些 id、HTML 里有哪些、JS 自己动态造了哪些。"""
    used = set(re.findall(r"""getElementById\(\s*["']([^"']+)["']""", js_raw))
    used |= set(re.findall(r"""\$\(\s*["']([^"']+)["']\s*\)""", js_raw))
    made = set(re.findall(r"""\.id\s*=\s*["']([^"']+)["']""", js_raw))
    made |= set(re.findall(r"""\bid=["']([^"']+)["']""", js_raw))
    html_ids = set(re.findall(r"""\bid=["']([^"']+)["']""", html_raw))
    missing = sorted(u for u in used if u not in html_ids and u not in made)
    return {"js_used": len(used), "html_ids": len(html_ids),
            "js_created": len(made), "missing": missing}


COMMENT_CODE_RX = re.compile(
    r"^\s*//\s*(?:function\s+|const\s+|let\s+|var\s+|if\s*\(|for\s*\(|while\s*\(|"
    r"\}\)?;?$|\w+\.\w+\(|\w+\([^)]*\)\s*[;{])")


# ---------- 话术对表：前端"按文本猜含义"的正则，后端有没有出处 ----------

# 拿 `/^找茬器/` 去嗅 progress 文本的那类东西：后端不发这些字的时候，
# 它天天在跑、永不命中，还装作"界面有分类"。这类漂移只能靠量具发现，靠人撞不见。
SNIFF_LINE_RX = re.compile(r"(?:\.test\(|\.match\(|^\s*(?:const|let|var)\s+\w*RE\w*\s*=)")
# 提正则字面量的**内容**：只认成对的 `/…/`（不含换行）。刻意不用带嵌套备选/转义的
# 写法——那种模式在六千多行的 JS 上会灾难性回溯，能把进程吊死。
REGEX_BODY_RX = re.compile(r"/([^/\n]*)/")
CJK_RX = re.compile(r"[\u4e00-\u9fff]{2,}")
EMOJI_RX = re.compile(r"[#*0-9]\ufe0f?|[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F900-\U0001F9FF]")
# 播报点的接收者**不能写死成 `ctx`**：`_progress(ctx_of(io), …)`（框架里就地取 ctx）与
# 任务侧的 `_progress(io, …)` 都是真在给人播一行。写死会把它们漏计，而"话术底数"这张表
# 是判断前端会不会漏掉某类过程的唯一依据——数错了，漏报就没人看得见。
PROGRESS_CALL_RX = re.compile(
    r"""(?:(?<!def )_progress\(\s*[^,\n]*,\s*|ctx\.progress\(\s*|io\.progress\(\s*|self\.progress\(\s*)(f?)(["'])""")
PROGRESS_DIRS = ("framework", "tasks")
PROGRESS_SKIP = {"_archive", "tests", "legacy", "__pycache__"}


TRACE_KINDS_JS_RX = re.compile(r"const TRACE_KINDS\s*=\s*\[([^\]]*)\]")


def _frontend_kinds(js_raw: str) -> list:
    """前端那份 7 类（`app.js` 的 `const TRACE_KINDS = […]`）。"""
    m = TRACE_KINDS_JS_RX.search(js_raw)
    if not m:
        return []
    return [x.strip().strip("\"'") for x in m.group(1).split(",") if x.strip()]


def _kind_contract() -> list:
    """7 类白名单：从 `framework/context.py` 的 `TRACE_KINDS` 现读，不在测试里抄第二份。"""
    src = (ROOT / "framework" / "context.py").read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "TRACE_KINDS" for t in node.targets):
            return [str(e.value) for e in node.value.elts]
    return []


def _lead_text(node) -> str:
    """取一条播报文本的**开头两个字符**（`"⚠️ …"`、`f"⚠️ {x}"`、`"⚠️ " + x` 都要认）。"""
    if node is None:
        return ""
    if isinstance(node, ast.Constant):
        return str(node.value)[:2]
    if isinstance(node, ast.JoinedStr) and node.values and isinstance(node.values[0], ast.Constant):
        return str(node.values[0].value)[:2]
    if isinstance(node, ast.BinOp):
        return _lead_text(node.left)
    if isinstance(node, ast.IfExp):
        return _lead_text(node.body)
    return ""


def _kind_coverage() -> dict:
    """播报有多少**真的带了类型**（ast 数，不看字符串）。

    框架要求 100%（它的话术是协议的一部分）；任务侧允许落 `note`（业务碎碎念就该被
    折叠），但**出事的行（⚠️／❌）必须声明 `problem`** —— 否则它会被
    折叠组埋掉，"出事看不见"比"难看"严重得多。
    """
    contract = _kind_contract()
    sites, typed, untyped, used = 0, 0, [], {}
    task_sites, task_typed, buried = 0, 0, []
    for scope, base in (("framework", "framework"), ("tasks", "tasks")):
        root = ROOT / base
        if not root.is_dir():
            continue
        for p in sorted(root.rglob("*.py")):
            rel = p.relative_to(ROOT).as_posix()
            if PROGRESS_SKIP & set(Path(rel).parts):
                continue
            try:
                tree = ast.parse(p.read_text(encoding="utf-8"))
            except Exception:                              # noqa: BLE001
                continue
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                fn = node.func
                if isinstance(fn, ast.Name) and fn.id == "_progress":
                    idx = 2
                elif isinstance(fn, ast.Attribute) and fn.attr == "progress":
                    idx = 1
                else:
                    continue
                # 定义不会是 Call，所以不用"第一个实参得是变量"这种土办法排除定义——
                # 那会把 `self.progress("硬字符串")` 整类**漏掉**，覆盖率就成了自欺。
                args = node.args
                need = 2 if isinstance(fn, ast.Name) else 1
                if len(args) < need:
                    continue
                kind_node = args[idx] if len(args) > idx else next(
                    (k.value for k in node.keywords if k.arg == "kind"), None)
                kind = (kind_node.value if isinstance(kind_node, ast.Constant)
                        else "«透传»" if kind_node is not None else "")
                if scope == "framework":
                    sites += 1
                    if kind_node is None:
                        untyped.append(f"{rel}:{node.lineno}")
                        continue
                    typed += 1
                    used[kind] = used.get(kind, 0) + 1
                else:
                    task_sites += 1
                    if kind:
                        task_typed += 1
                    if _lead_text(args[need - 1]) in ("⚠️", "❌") and kind != "problem":
                        buried.append(f"{rel}:{node.lineno}")
    return {"contract": contract, "framework_sites": sites, "typed": typed,
            "untyped": untyped, "kinds_used": dict(sorted(used.items())),
            "task_sites": task_sites, "task_typed": task_typed,
            "buried_warnings": buried}


def _backend_text() -> str:
    """后端活代码的全部文本（判断"这个词会不会出现在界面上"的底本）。

    故意取**全文**而不是只看 `ctx.progress(` 那一行：过程流的字面量还会从
    `server.py` 的 `run.emit({"type": "task_progress"…})`、legacy 真身（第 4/5 步的
    实现地）、`report.py` 这类被拼进去的模块里出来。口径必须偏保守——
    把还在用的词误判成死，和把死函数误判成活一样危险（见 `strip_js` 那条教训）。
    """
    parts = []
    for f in BACKEND_PY_FILES:
        p = ROOT / f
        if p.is_file():
            parts.append(p.read_text(encoding="utf-8"))
    for base in PROGRESS_DIRS:
        root = ROOT / base
        if not root.is_dir():
            continue
        for p in sorted(root.rglob("*.py")):
            rel = p.relative_to(ROOT).as_posix()
            if PROGRESS_SKIP & set(Path(rel).parts):
                continue
            try:
                parts.append(p.read_text(encoding="utf-8"))
            except Exception:                              # noqa: BLE001
                continue
    return "\n".join(parts)


def _vocabulary() -> dict:
    """过程流话术的底数：多少处、多少种前缀、多少处连前缀都没有。"""
    rows = []
    for base in PROGRESS_DIRS:
        root = ROOT / base
        if not root.is_dir():
            continue
        for p in sorted(root.rglob("*.py")):
            rel = p.relative_to(ROOT).as_posix()
            if PROGRESS_SKIP & set(Path(rel).parts):
                continue
            try:
                text = p.read_text(encoding="utf-8")
            except Exception:                              # noqa: BLE001
                continue
            for i, ln in enumerate(text.split("\n"), start=1):
                if ln.strip().startswith("def "):
                    continue                    # `def _progress(ctx, text)` 是定义不是播报
                m = PROGRESS_CALL_RX.search(ln)
                if not m:
                    continue
                body = ln[m.end():].strip().lstrip("\"'")
                pre = re.match(r"([^\u4e00-\u9fffA-Za-z0-9 ]{1,3})", body)
                rows.append({"where": f"{rel}:{i}",
                             "prefix": pre.group(1) if pre else "（无前缀）",
                             "scope": "framework" if rel.startswith("framework") else "tasks"})
    prefixes: dict[str, int] = {}
    for r in rows:
        prefixes[r["prefix"]] = prefixes.get(r["prefix"], 0) + 1
    return {
        "call_sites": len(rows),
        "distinct_prefixes": len(prefixes),
        "no_prefix": sum(1 for r in rows if r["prefix"] == "（无前缀）"),
        "by_scope": {k: sum(1 for r in rows if r["scope"] == k)
                     for k in ("framework", "tasks")},
        "prefixes": dict(sorted(prefixes.items(), key=lambda kv: (-kv[1], kv[0]))),
    }


def _sniffed_dead_literals(js_raw: str, corpus: str, frontend_raw: dict) -> list:
    """前端嗅探用的字面词里，后端与前端都不会产出的那些（＝永不命中的死分支）。

    出处算"活"的两种：① 后端活代码的 progress 字面量里有这个词；
    ② 前端自己会造出这串（比如 `addTaskProgress("🎉 任务完成")）——所以第二条要看
    它有没有出现在**嗅探行以外**。
    """
    sniff_lines = {i for i, ln in enumerate(js_raw.split("\n"), start=1)
                   if SNIFF_LINE_RX.search(ln)}
    live_outside = "\n".join(ln for i, ln in enumerate(js_raw.split("\n"), start=1)
                             if i not in sniff_lines)
    other_frontend = "\n".join(t for rel, t in frontend_raw.items()
                               if not rel.endswith("app.js"))
    dead: dict[str, int] = {}
    for i, ln in enumerate(js_raw.split("\n"), start=1):
        if i not in sniff_lines:
            continue
        for m in REGEX_BODY_RX.finditer(ln):
            pat = m.group(1)
            for tok in set(CJK_RX.findall(pat)) | set(EMOJI_RX.findall(pat)):
                if len(tok.strip()) < 2 and not EMOJI_RX.fullmatch(tok):
                    continue
                if tok in corpus or tok in live_outside or tok in other_frontend:
                    continue
                dead.setdefault(tok, i)
    return [{"literal": k, "line": v} for k, v in sorted(dead.items(), key=lambda kv: kv[1])]


def _commented_lines(text: str) -> list:
    return [i for i, ln in enumerate(text.split("\n"), start=1)
            if COMMENT_CODE_RX.match(ln)]


def collect() -> dict:
    """读真文件 + 后端事件真值 → analyze。"""
    raw = {}
    for rel in list(JS_FILES) + [HTML_FILE]:
        p = ROOT / rel
        raw[rel] = p.read_text(encoding="utf-8") if p.is_file() else ""
    talk = {"vocabulary": _vocabulary(),
            "kind_coverage": _kind_coverage(),
            "dead_sniffed_literals": _sniffed_dead_literals(
                raw.get(JS_FILES[0], ""), _backend_text(), raw)}
    return analyze(raw, _backend_events(), talk=talk)


def analyze(raw: dict, backend_events: dict | None = None, talk: dict | None = None) -> dict:
    """对给定的前端文本算清单。

    为什么要单独有这个缝：守门测试要能拿**几行夹具**验口径本身（比如"调用写在
    模板插值里算不算数"），而不是只能对真文件断言一个总数。`raw` 用 JS_FILES /
    HTML_FILE 同名键；`backend_events`／`talk` 缺省时自己去扫后端。
    """
    stripped, decls = {}, []
    for rel in JS_FILES:
        st = strip_js(raw.get(rel, ""))
        stripped[rel] = st
        for d in _declarations(st):
            d["file"] = rel
            decls.append(d)

    html_raw = raw.get(HTML_FILE, "")
    html_names = _html_inline_names(html_raw)
    per_file = {rel: [d for d in decls if d["file"] == rel] for rel in JS_FILES}

    # 顶层胶水 = 每个文件去掉所有函数体之后的部分；它是入口的来源
    glue = {rel: _outside(stripped[rel],
                          [(d["start"], d["end"]) for d in per_file[rel]])
            for rel in JS_FILES}
    all_glue = "\n".join(glue.values())
    all_stripped = "\n".join(stripped[rel] for rel in JS_FILES)

    names = {}
    for d in decls:
        names[d["name"]] = names.get(d["name"], 0) + 1
    duplicates = sorted(n for n, c in names.items() if c > 1)
    all_names = sorted(names)

    # 调用图：函数体内出现的其它顶层名（同名局部变量会白送一条边 → 偏保守）
    edges: dict[str, set] = {}
    for d in decls:
        body = _only(stripped[d["file"]], [(d["start"] + 1, d["end"])])
        bucket = edges.setdefault(d["name"], set())
        for nm in all_names:
            if nm != d["name"] and name_re(nm).search(body):
                bucket.add(nm)
    edges = {k: sorted(v) for k, v in edges.items()}

    roots: dict[str, str] = {}
    for nm in all_names:
        if name_re(nm).search(all_glue):
            roots[nm] = "顶层语句引用"
        if nm in html_names:
            roots.setdefault(nm, "index.html 内联处理器")
        if re.search(r"(?<![\w$])window\." + re.escape(nm) + r"(?![\w$])", all_stripped):
            roots.setdefault(nm, "挂到 window")

    live, stack = set(roots), list(roots)
    while stack:
        for nm in edges.get(stack.pop(), ()):
            if nm not in live:
                live.add(nm)
                stack.append(nm)

    fns = []
    for d in decls:
        nm = d["name"]
        own = [(d["start"], d["end"])]
        fns.append({
            "name": nm,
            "file": d["file"],
            "line": d["start"] + 1,
            "end_line": d["end"] + 1,
            "lines": d["end"] - d["start"] + 1,
            "kind": d["kind"],
            "self_refs": _count(_only(stripped[d["file"]],
                                      [(d["start"] + 1, d["end"])]), nm),
            "external_refs": _count(_outside(stripped[d["file"]], own), nm),
            "html_refs": _count(html_raw, nm),
            "reachable": nm in live,
            "root_reason": roots.get(nm, ""),
            "calls": edges.get(nm, []),
        })
    fns.sort(key=lambda f: (f["file"], f["line"]))

    dead = [f for f in fns if not f["reachable"]]
    long_fns = [f for f in fns if f["lines"] > LONG_FN_LINES]

    fe = _frontend_events(raw.get(JS_FILES[0], ""),
                          [d for d in decls if d["file"] == JS_FILES[0]])
    evmap = {"events": {}, "named": {}, "inline": [], "duplicates": []}
    for _map_name in EVENT_MAPS:
        part = _task_event_map(raw.get(JS_FILES[0], ""), _map_name)
        for _name, _where in part["events"].items():
            evmap["events"].setdefault(_name, []).extend(_where)
        evmap["named"].update(part["named"])          # name → 函数名（不是列表）
        evmap["inline"].extend(part["inline"])
        evmap["duplicates"].extend(part["duplicates"])
    for _name, _where in evmap["events"].items():
        fe.setdefault(_name, []).extend(_where)
    declared_js = {d["name"] for d in decls if d["file"] == JS_FILES[0]}
    handler_missing = sorted(f"{k} → {v}" for k, v in evmap["named"].items()
                             if v not in declared_js)
    be = backend_events if backend_events is not None else _backend_events()

    dom = _dom_ids("\n".join(raw.get(rel, "") for rel in JS_FILES), html_raw)
    commented = {rel: _commented_lines(raw.get(rel, "")) for rel in JS_FILES}
    if talk is None:
        talk = {"vocabulary": _vocabulary(),
                "kind_coverage": _kind_coverage(),
                "dead_sniffed_literals": _sniffed_dead_literals(
                    raw.get(JS_FILES[0], ""), _backend_text(), raw)}
    cov = talk.setdefault("kind_coverage", _kind_coverage())
    # 「透传」是包装层（engine.progress → ctx.progress(text, kind)），值不是字面量，
    # 不该算违约；但它也确实把类型带下去了，所以算已归类。
    off_contract = sorted(set(cov["kinds_used"]) - set(cov["contract"]) - {"«透传»"})
    talk["off_contract"] = off_contract
    # 两处 7 类必须一模一样：后端发的和前端认的错开，表现就是"某类永远没样式"
    talk["frontend_kinds"] = _frontend_kinds(raw.get(JS_FILES[0], ""))
    talk["contract_drift"] = sorted(set(cov["contract"]) ^ set(talk["frontend_kinds"]))

    return {
        "generated_by": "devtools/frontend_inventory.py（不要手改；改完前端重跑）",
        "scanned": list(JS_FILES) + [HTML_FILE],
        "note": ("reachable=从入口（index.html 内联处理器／顶层语句／window）走得到的。"
                 "口径偏保守：局部变量与顶层函数同名会白送一条边，所以 unreachable "
                 "才敢当删除依据，reachable 不能当保留证据。self_refs 是递归次数，"
                 "不算活证据。"),
        "thresholds": {"long_function_lines": LONG_FN_LINES},
        "counts": {
            "files": {rel: len(raw[rel].splitlines()) for rel in raw},
            "top_level_decls": len(fns),
            "dead_functions": len(dead),
            "dead_with_zero_external_refs": sum(1 for f in dead
                                                if f["external_refs"] == 0),
            "dead_lines": sum(f["lines"] for f in dead),
            "long_functions": len(long_fns),
            "long_function_lines": sum(f["lines"] for f in long_fns),
            "duplicate_names": len(duplicates),
            "event_types_frontend": len(fe),
            "event_types_backend": len(be),
            "event_types_frontend_only": len(set(fe) - set(be)),
            "event_types_backend_only": len(set(be) - set(fe)),
            "event_handler_missing": len(handler_missing),
            "dom_ids_missing": len(dom["missing"]),
            "commented_code_lines": sum(len(v) for v in commented.values()),
            "talk_call_sites": talk["vocabulary"]["call_sites"],
            "talk_distinct_prefixes": talk["vocabulary"]["distinct_prefixes"],
            "talk_no_prefix": talk["vocabulary"]["no_prefix"],
            "dead_sniffed_literals": len(talk["dead_sniffed_literals"]),
            "framework_progress_sites": cov["framework_sites"],
            "framework_progress_untyped": len(cov["untyped"]),
            "kinds_off_contract": len(off_contract),
            "task_buried_warnings": len(cov["buried_warnings"]),
            "kinds_contract_drift": len(talk["contract_drift"]),
        },
        "talk": talk,
        "functions": fns,
        "dead_functions": [{"name": f["name"], "file": f["file"], "line": f["line"],
                            "lines": f["lines"], "external_refs": f["external_refs"],
                            "self_refs": f["self_refs"],
                            "called_by_dead": sorted(
                                {g["name"] for g in dead
                                 if f["name"] in edges.get(g["name"], ())})}
                           for f in dead],
        "long_functions": [{"name": f["name"], "file": f["file"], "line": f["line"],
                            "lines": f["lines"]} for f in long_fns],
        "duplicate_names": duplicates,
        "events": {
            "frontend": {k: v[0] for k, v in sorted(fe.items())},
            "backend": {k: v[0] for k, v in sorted(be.items())},
            "frontend_only": sorted(set(fe) - set(be)),
            "backend_only": sorted(set(be) - set(fe)),
            # 映射表里写了具名 handler 却找不到那个函数 = 事件来了也没人处理（静默 no-op）
            "task_handler_missing": handler_missing,
            "task_handler_duplicates": evmap["duplicates"],
            "task_handler_inline": evmap["inline"],
        },
        "dom": dom,
        "commented_code_lines": {k: len(v) for k, v in commented.items()},
    }


def _payload(doc: dict) -> str:
    """比对口径：只比实质内容（generated_by／note 这类说明字段不参与）。"""
    keep = {k: doc[k] for k in ("counts", "functions", "dead_functions",
                                "long_functions", "duplicate_names", "events",
                                "dom", "commented_code_lines", "talk")}
    return json.dumps(keep, ensure_ascii=False, indent=2, sort_keys=True)


def as_markdown(doc: dict) -> str:
    c = doc["counts"]
    out = [f"顶层声明 **{c['top_level_decls']}** 个；**够不到的死函数 "
           f"{c['dead_functions']}** 个（{c['dead_lines']} 行；其中零外部引用 "
           f"{c['dead_with_zero_external_refs']}）；超过 "
           f"{doc['thresholds']['long_function_lines']} 行的函数 "
           f"**{c['long_functions']}** 个（{c['long_function_lines']} 行）；"
           f"重名 {c['duplicate_names']} 组。\n",
           f"事件类型：前端认识 {c['event_types_frontend']}、后端发 "
           f"{c['event_types_backend']}；**前端在等但后端不发 "
           f"{c['event_types_frontend_only']}** 个、**后端发了前端不接 "
           f"{c['event_types_backend_only']}** 个。\n",
           f"JS 查了但 HTML 没有、也不是 JS 自己造的 id：**{c['dom_ids_missing']}** 个；"
           f"注释掉的代码行：{c['commented_code_lines']}。\n"]
    if doc["dead_functions"]:
        out.append("\n### 死函数（从入口到不了）\n")
        out.append("| 函数 | 位置 | 行数 | 外部引用 | 递归 | 只被死函数调 |")
        out.append("|---|---|---|---|---|---|")
        for f in doc["dead_functions"]:
            out.append(f"| `{f['name']}` | `{f['file']}:{f['line']}` | {f['lines']} "
                       f"| {f['external_refs']} | {f['self_refs']} | "
                       f"{'、'.join(f['called_by_dead']) or '—'} |")
    if doc["long_functions"]:
        out.append("\n### 超长函数（拆结构的候选）\n")
        out.append("| 函数 | 位置 | 行数 |")
        out.append("|---|---|---|")
        for f in doc["long_functions"]:
            out.append(f"| `{f['name']}` | `{f['file']}:{f['line']}` | {f['lines']} |")
    ev = doc["events"]
    out.append("\n### 事件类型\n")
    out.append("- **前端等、后端不发**（死分支）："
               + ("、".join(f"`{x}`" for x in ev["frontend_only"]) or "无"))
    out.append("- **后端发、前端不接**："
               + ("、".join(f"`{x}`" for x in ev["backend_only"]) or "无"))
    out.append("\n前端分支位置：\n")
    for k, v in ev["frontend"].items():
        flag = " ⚠️后端不发" if k in ev["frontend_only"] else ""
        out.append(f"- `{k}` → `{v}`{flag}")
    out.append("\n后端事件真值：\n")
    for k, v in ev["backend"].items():
        flag = " ⚠️前端不接" if k in ev["backend_only"] else ""
        out.append(f"- `{k}` → `{v}`{flag}")
    if doc["dom"]["missing"]:
        out.append("\n### JS 查了但不存在的 DOM id\n")
        out.append("、".join(f"`{x}`" for x in doc["dom"]["missing"]))
    if doc["duplicate_names"]:
        out.append("\n### 重名声明（后者静默盖掉前者）\n")
        out.append("、".join(f"`{x}`" for x in doc["duplicate_names"]))
    v = doc["talk"]["vocabulary"]
    out.append(f"\n### 过程流话术（后端播进 `task_progress` 的字面量）\n")
    out.append(f"{v['call_sites']} 处（framework {v['by_scope']['framework']} / "
               f"tasks {v['by_scope']['tasks']}），**{v['distinct_prefixes']} 种前缀**，"
               f"其中 **{v['no_prefix']} 处连前缀都没有** —— "
               f"这就是为什么前端没法靠文本嗅探分类。\n")
    out.append("前缀频次：" + "、".join(f"`{k}`×{n}" for k, n in
                                    list(v["prefixes"].items())[:18]))
    dead = doc["talk"]["dead_sniffed_literals"]
    cov = doc["talk"]["kind_coverage"]
    out.append(f"\n### 播报归类（`kind`）覆盖率\n")
    out.append(f"框架 {cov['framework_sites']} 处播报里 **{cov['typed']} 处带了 `kind`**"
               + (f"，没带的：{'、'.join(cov['untyped'])}" if cov["untyped"] else "（全覆盖）")
               + "。任务侧一律按 `note` 兜底，不欠账。\n")
    out.append("实际用到的 kind：" + "、".join(f"`{k}`×{n}"
                                           for k, n in cov["kinds_used"].items()))
    out.append(f"\n后端契约 7 类：{'、'.join('`%s`' % k for k in cov['contract'])}；"
               f"前端认的：{'、'.join('`%s`' % k for k in doc['talk']['frontend_kinds'])}；"
               f"对不上：{doc['talk']['contract_drift'] or '无'}")
    out.append(f"\n### 前端嗅探用、但谁都不会发的字面词（永不命中的死分支）\n")
    out.append("、".join(f"`{d['literal']}`(app.js:{d['line']})" for d in dead) or "无")
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只检查已提交的清单是否过期")
    ap.add_argument("--md", action="store_true", help="打 markdown 表")
    args = ap.parse_args(argv)

    doc = collect()
    if args.md:
        print(as_markdown(doc))
        return 0
    body = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    if args.check:
        old = OUT.read_text(encoding="utf-8") if OUT.is_file() else ""
        try:
            same = _payload(json.loads(old)) == _payload(doc) if old else False
        except json.JSONDecodeError:
            same = False
        if not same:
            c = doc["counts"]
            print(f"前端清单过期了：现在应为 decls={c['top_level_decls']} "
                  f"dead={c['dead_functions']} long={c['long_functions']}"
                  f"（跑 `python devtools/frontend_inventory.py` 重生成）")
            return 1
        print("前端清单是最新的")
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(body, encoding="utf-8")
    c = doc["counts"]
    print(f"写了 {OUT.relative_to(ROOT)}：顶层声明 {c['top_level_decls']}、"
          f"死函数 {c['dead_functions']}（{c['dead_lines']} 行，零外部引用 "
          f"{c['dead_with_zero_external_refs']}）、超长函数 {c['long_functions']}、"
          f"前端等但后端不发的事件 {c['event_types_frontend_only']}、"
          f"缺失 DOM id {c['dom_ids_missing']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
