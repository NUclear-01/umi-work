# -*- coding: utf-8 -*-
"""生成**桩清单**（`docs/stub-inventory.json`）——docs 里的桩数字不许手抄。

为什么要有这个工具
------------------
`domain/judges.py`、`runtime/geometry.py` 里有一批"形状与签名都是真的、实现是
`raise NotImplementedError("TODO(fill)…")"的桩。它们是给**替换 legacy** 用的
占位，但对外读起来和真 API 一模一样：新同事或别的 agent 照着调用，跑到那一行才炸。
手抄进 docs 的数字还会悄悄过期，没人会记得改文档。

于是把清单变成生成的：

    python devtools/stub_inventory.py            # 重新生成 docs/stub-inventory.json
    python devtools/stub_inventory.py --check    # 只检查：过期就退出码 1（守门测试用）
    python devtools/stub_inventory.py --md       # 打一张 markdown 表（贴进 docs 用）

分两类，危险程度完全不同：

    todo_fill   `TODO(fill)` 桩 —— 欠的实现，**必须零调用点**（有调用点＝真路径会炸）
    abstract    裸 `raise NotImplementedError` —— 抽象接口，故意留给实现方，正常

调用点怎么数（`callsites`）：在活代码树里搜 `名字(`，排除三类噪声 —— 桩自己所在文件、
`runtime/legacy/`（同名函数是它的实现、不是引用）、`_archive/` 与 `tests/`。
这是**启发式**，不装作精确：它只需要回答"有没有人已经在调这个空壳"。
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "stub-inventory.json"

SCAN_DIRS = ("framework", "tasks")            # 活代码；_archive / tests / static 不算
NOISE_PARTS = {"legacy", "_archive", "tests", "node_modules"}
RAISE_RE = re.compile(r"raise\s+NotImplementedError\s*(?:\((.*)\))?")


def _py_files():
    for d in SCAN_DIRS:
        base = ROOT / d
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*.py")):
            if NOISE_PARTS & set(p.relative_to(base).parts):
                continue
            yield p


def _enclosing(tree, line: int) -> str:
    """这一行落在哪个函数/方法里（给出 `类.方法` 这样的可读名字）。"""
    best = ""
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            a = getattr(node, "lineno", 0)
            b = getattr(node, "end_lineno", a)
            if a <= line <= b:
                name = node.name
                best = f"{best}.{name}" if best and not best.endswith(".") else (
                    f"{best}.{name}" if best else name)
    return best or "<模块>"


def _kind(message: str) -> str:
    return "todo_fill" if "TODO(fill" in (message or "") else "abstract"


def _rel(p: Path) -> str:
    return p.relative_to(ROOT).as_posix()


def _is_noise(rel: str) -> bool:
    parts = set(Path(rel).parts)
    return bool(parts & NOISE_PARTS)


def _scan_asts(all_files) -> dict:
    """{rel: tree}（只解析一次，调用点与提及都靠它）。"""
    out = {}
    for rel, text in all_files.items():
        try:
            out[rel] = ast.parse(text)
        except SyntaxError:
            out[rel] = None
    return out


def _callee_names(tree) -> dict:
    """{被调名字: [行号]} —— 只认**调用**（`ast.Call`），所以 `def 同名(` 与注释都不算。

    方法桩按属性名匹配（`geo.some_fn(` 算 `some_fn` 的调用点）。
    这是启发式：它只需要回答"有没有人已经在调这个空壳"。
    """
    hits: dict[str, list] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        name = f.id if isinstance(f, ast.Name) else (
            f.attr if isinstance(f, ast.Attribute) else None)
        if name:
            hits.setdefault(name, []).append(node.lineno)
    return hits


def _mention_lines(tree, text: str) -> dict:
    """{名字: [行号]} —— **文字提及**：注释里、docstring 里出现这个名字。

    为什么单独算一列：代码不调、但 `instruction.py` 与手册还在替它说话，同样是漂移 ——
    提示词是**对模型的承诺**，比注释更要紧。
    """
    import io as _io
    import tokenize

    hits: dict[str, list] = {}
    try:
        for tok in tokenize.generate_tokens(_io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                for w in re.findall(r"[A-Za-z_][\w.]*", tok.string):
                    hits.setdefault(w, []).append(tok.start[0])
    except (tokenize.TokenError, IndentationError):
        pass
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef,
                             ast.ClassDef)):
            doc = ast.get_docstring(node)          # type: ignore[arg-type]
            if doc:
                for w in re.findall(r"[A-Za-z_][\w.]*", doc):
                    ln = getattr(node, "lineno", 1)
                    hits.setdefault(w, []).append(ln)
    return hits


def _imports_of(tree) -> set:
    """这个文件 import 了哪些模块名 / 符号名（用来判"有没有 import 关系"）。"""
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                out.add(a.name)
                out.add((a.asname or a.name).split(".")[-1])
        elif isinstance(n, ast.ImportFrom):
            mod = n.module or ""
            if n.level:
                mod = "." * n.level + mod
            if mod:
                out.add(mod)
            for a in n.names:
                out.add(a.name)
                if mod:
                    out.add(f"{mod}.{a.name}")
    return out


def _count_callsites(name: str, own_rel: str, asts, mentions, imports) -> tuple:
    """返回 (调用点, 文字提及)。

    调用点必须**同时**满足两件事，否则同名噪声会冒充"有人在调空壳"：
      ① 那行是调用（`ast.Call`，含 `obj.name(` 这种属性调用）；
      ② 那个文件与本桩模块有 import 关系（`from .decide import …`／`import …decide`）。
    这样能挡掉两类假阳性：`pyenv.candidates()` 那种同名不同物、
    `ports.py` 里 Protocol 的同名**定义**（那是接口声明，不是调用）。
    排除：自己所在文件、`legacy/`、`_archive/`、`tests/`。
    """
    stem = Path(own_rel).stem
    own_pkg = str(Path(own_rel).parent)
    calls, texts = [], []
    for rel, tree in asts.items():
        if rel == own_rel or _is_noise(rel) or tree is None:
            continue
        related = (str(Path(rel).parent) == own_pkg                      # 同包
                   or any(m == stem or m.endswith("." + stem) for m in imports[rel]))
        lines = _callee_names(tree).get(name)
        if lines and related:
            calls.append(f"{rel}:{lines[0]}" if len(lines) == 1 else f"{rel}×{len(lines)}")
            continue
        m = mentions[rel].get(name)
        if m and related:
            # 提及只在"有关系"的文件里才算：`verdict`／`space` 这类通用词
            # 在无关模块的 docstring 里到处出现，全收进来这列就成噪声了
            # ——而且**只记文件不记行号**：行号会被无关改动顶动（在桩上面的文件里
            # 加两行 docstring，清单就得重生成一次），而"谁提到了这条桩"才有用
            texts.append(rel)
    return sorted(calls), sorted(texts)


def collect() -> dict:
    files = {}
    for p in _py_files():
        try:
            files[_rel(p)] = p.read_text(encoding="utf-8")
        except Exception:                                   # noqa: BLE001
            continue

    asts = _scan_asts(files)
    mentions = {rel: (_mention_lines(t, files[rel]) if t is not None else {})
                for rel, t in asts.items()}
    imports = {rel: (_imports_of(t) if t is not None else set())
               for rel, t in asts.items()}

    rows = []
    for rel, text in files.items():
        tree = asts.get(rel)
        if tree is None:
            continue
        lines = text.splitlines()
        for i, ln in enumerate(lines, start=1):
            m = RAISE_RE.search(ln)
            if not m:
                continue
            message = (m.group(1) or "").strip().strip("\"'")
            sym = _enclosing(tree, i)
            bare = sym.rsplit(".", 1)[-1]
            calls, texts = (_count_callsites(bare, rel, asts, mentions, imports)
                            if bare != "<模块>" else ([], []))
            rows.append({
                "file": rel,
                "line": i,
                "symbol": sym,
                "name": bare,
                "kind": _kind(message),
                "message": message,
                "callsites": calls,
                "mentions": texts,
            })
    rows.sort(key=lambda r: (r["kind"] != "todo_fill", r["file"], r["line"]))
    todo = [r for r in rows if r["kind"] == "todo_fill"]
    return {
        "generated_by": "devtools/stub_inventory.py（不要手改；改完重跑）",
        "scanned": list(SCAN_DIRS),
        "note": ("callsites=有人真在调（todo_fill 有调用点＝真路径会炸）；"
                 "mentions=只在注释/docstring/提示词里被提到。"
                 "同名定义与 legacy 不计入。"),
        "counts": {
            "todo_fill": len(todo),
            "abstract": len(rows) - len(todo),
            "todo_fill_with_callsites": sum(1 for r in todo if r["callsites"]),
            "todo_fill_mentioned_only": sum(1 for r in todo
                                            if not r["callsites"] and r["mentions"]),
            "by_file": _by_file(todo),
        },
        "stubs": rows,
    }


def _by_file(rows) -> dict:
    out: dict[str, int] = {}
    for r in rows:
        out[r["file"]] = out.get(r["file"], 0) + 1
    return dict(sorted(out.items(), key=lambda kv: (-kv[1], kv[0])))


def _payload(doc: dict) -> str:
    """比对口径：去掉生成时间之类会抖的东西，只比实质内容。"""
    return json.dumps({"counts": doc["counts"], "stubs": doc["stubs"]},
                      ensure_ascii=False, indent=2, sort_keys=True)


def as_markdown(doc: dict) -> str:
    c = doc["counts"]
    out = [f"待填桩 **{c['todo_fill']}** 处，抽象接口 {c['abstract']} 处；"
           f"其中**真被调用** {c['todo_fill_with_callsites']} 处、"
           f"仅被文字提及 {c['todo_fill_mentioned_only']} 处。\n"]
    cur = None
    for r in doc["stubs"]:
        if r["kind"] != cur:
            cur = r["kind"]
            out.append(f"\n### {cur}\n")
            out.append("| 位置 | 符号 | 说明 | 调用点 | 文字提及 |")
            out.append("|---|---|---|---|---|")
        note = r["message"] or "（裸 raise）"
        cs = "、".join(f"`{x}`" for x in r["callsites"][:3]) or "—"
        ms = "、".join(f"`{x}`" for x in r["mentions"][:3]) or "—"
        out.append(f"| `{r['file']}:{r['line']}` | `{r['symbol']}` | {note} | {cs} | {ms} |")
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
            print(f"桩清单过期了：现在应为 todo_fill={c['todo_fill']} "
                  f"abstract={c['abstract']}（跑 `python devtools/stub_inventory.py` 重生成）")
            return 1
        print("桩清单是最新的")
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(body, encoding="utf-8")
    c = doc["counts"]
    print(f"写了 {OUT.relative_to(ROOT)}：todo_fill={c['todo_fill']} "
          f"abstract={c['abstract']} 真被调用的待填桩={c['todo_fill_with_callsites']} "
          f"仅文字提及={c['todo_fill_mentioned_only']}")
    for f, n in c["by_file"].items():
        print(f"   {n:2}  {f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
