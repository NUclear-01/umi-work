# -*- coding: utf-8 -*-
"""前端切片测试：把 app.js 里标了 `[名字-BEGIN/END]` 的**零依赖片段**抽出来，
拼上假 DOM 与 `tests/frontend/<名字>.js` 的断言，交给 node 跑。

为什么要有这个：`static/app.js` 六千多行、没有运行时自动化，"可切片直接验证"只写在
注释里就是空头承诺。这里让承诺可执行：`--run TRACEROW` 真的会在 node 里断言归类策略。

用法：
    python devtools/frontend_slice.py --list
    python devtools/frontend_slice.py --run TRACEROW
末行统一打 `N failed`，与 `tests/test_*.py` 的口径一致，方便 Python 侧的闸复用。
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "static" / "app.js"
CASES = ROOT / "tests" / "frontend"

MARK = re.compile(r"// ==== \[([A-Z0-9_]+)-(BEGIN|END)\]")


def scan() -> tuple[dict[str, str], list[str]]:
    r"""按**行**扫切片块，返回 {名字: 代码} 与问题清单。

    跨行正则（`\[X-BEGIN\](.*?)\[X-END\]`）配对不行：块一旦互相嵌套（`[CARDS]` 跨上百行、
    把后加的 `[FORMFIELD]` 整个吞掉），被吞的那个就**悄悄消失** —— `--list` 少一个名字，
    写好的断言永远不会被执行，还以为自己测到了。按行配对才能把这种事变成报错。
    """
    lines = APP.read_text(encoding="utf-8").splitlines()
    out: dict[str, str] = {}
    problems: list[str] = []
    open_name, start = None, 0
    for i, ln in enumerate(lines, start=1):
        m = MARK.search(ln)
        if not m:
            continue
        name, kind = m.group(1), m.group(2)
        if kind == "BEGIN":
            if open_name:
                problems.append(f"[{name}-BEGIN]（行 {i}）嵌在 [{open_name}] 里 —— "
                                f"它会被整块吞掉，请把标记挪出去")
                continue
            open_name, start = name, i
        else:
            if open_name != name:
                problems.append(f"[{name}-END]（行 {i}）不配对：当前打开的是 "
                                f"{open_name or '（没有）'}")
                continue
            body = "\n".join(lines[start:i - 1])
            out[name] = body.split("\n", 1)[1].strip() if "\n" in body else ""
            open_name = None
    if open_name:
        problems.append(f"[{open_name}-BEGIN] 到文件尾都没关")
    return out, problems


def slices() -> dict[str, str]:
    return scan()[0]


def marker_problems() -> list[str]:
    return scan()[1]

# 极简假 DOM：只给切片需要的那几样。故意不做事件、样式、布局——
# 越少的假 DOM 越不容易"在假环境里绿、在真浏览器里红"。
SHIM = """
const __children = new WeakMap();
function __el(tag) {
  const n = {
    tagName: String(tag || "div").toUpperCase(),
    className: "", textContent: "", isConnected: true, parent: null,
    children: [],
    classList: {
      add(...cs) {
        const s = new Set(String(n.className || "").split(/\\s+/).filter(Boolean));
        for (const c of cs) s.add(c);
        n.className = [...s].join(" ");
      },
      contains(c) {
        return String(n.className || "").split(/\\s+/).includes(c);
      },
      // 思考行定型要 toggle("live") 换图标帧；不给这颗，真实 app.js 的代码在切片里直接炸
      toggle(c, on) {
        const s = new Set(String(n.className || "").split(/\\s+/).filter(Boolean));
        const want = on === undefined ? !s.has(c) : !!on;
        if (want) s.add(c); else s.delete(c);
        n.className = [...s].join(" ");
        return want;
      },
    },
    appendChild(c) { c.parent = n; n.children.push(c); return c; },
    // applyTraceIcon 要把图标插到文本前面（行首图标）
    get firstChild() { return n.children.length ? n.children[0] : null; },
    insertBefore(c, ref) {
      const at = ref ? n.children.indexOf(ref) : -1;
      c.parent = n;
      if (at < 0) n.children.push(c); else n.children.splice(at, 0, c);
      return c;
    },
    // 属性与监听只记账、不执行（QCARD 那批构造器会 setAttribute/addEventListener；
    // 真要点一下就前进，测的是"挂了什么"，不是"点了以后怎样"——那是集成层的事）
    attrs: {},
    setAttribute(k, v) { n.attrs[String(k)] = String(v); },
    getAttribute(k) { return n.attrs[k] === undefined ? null : n.attrs[k]; },
    listeners: {},
    addEventListener(type, fn) { (n.listeners[type] = n.listeners[type] || []).push(fn); },
    dataset: {},
    remove() {
      // 真实 DOM 里子节点会跟着失联。假 DOM 不递归就会测不出"整块撤掉、里面的
      // 文本节点却还 isConnected"这类真 bug（TASKFLOW 的"半截话被撤"就靠它）。
      const mark = (x) => { x.isConnected = false; for (const c of x.children || []) mark(c); };
      mark(n);
      if (n.parent) n.parent.children = n.parent.children.filter(x => x !== n);
    },
    _all() {
      const out = [];
      for (const c of n.children) { out.push(c); out.push(...(c._all ? c._all() : [])); }
      return out;
    },
    querySelector(sel) { return n.querySelectorAll(sel)[0] || null; },
    querySelectorAll(sel) {
      const cls = sel.replace(/^\\./, "");
      return n._all().filter(x => String(x.className || "").split(/\\s+/).includes(cls)
                                 || x.tagName === sel.toUpperCase());
    },
  };
  let html;
  Object.defineProperty(n, "innerHTML", {
    get: () => html,
    set: (v) => { html = v; n._usedInnerHTML = true; },
  });
  __children.set(n, n.children);
  return n;
}
const document = { createElement: __el };
const maskServerPaths = (s) => String(s);   // 切片不测脱敏，那边有它自己的测试
// TASKFLOW 那一段要的宿主环境（越像真的越好，但绝不做布局/事件/样式）
const window = { renderMarkdown: (s) => String(s) };
let chatAutoFollow = true;
const __scrolls = [];
function queueScroll(force) { __scrolls.push(force === true); }
let __clears = 0;
function _clearToolChip() { __clears += 1; }
const __body = __el("div");
function ensureTaskProcessHost() { return { querySelector: () => __body }; }
function __classes(root) {
  const out = [];
  const walk = (n) => { for (const c of n.children || []) { out.push(String(c.className || "")); walk(c); } };
  walk(root);
  return out;
}
"""


def run_one(name: str) -> int:
    problems = marker_problems()
    if problems:
        print("切片标记本身有问题（先修标记再谈测试）：\n  " + "\n  ".join(problems))
        return 2
    body = slices().get(name)
    if not body:
        print(f"找不到切片 [{name}-BEGIN]…[{name}-END]（现有：{sorted(slices())}）")
        return 2
    case = CASES / f"{name}.js"
    if not case.is_file():
        print(f"缺断言文件 {case.relative_to(ROOT)}")
        return 2
    script = "\n".join([
        "'use strict';",
        SHIM,
        "// ==== 切片共用的常量与小函数（从 app.js 原样抠出） ====",
        consts(),
        helpers(),
        f"// ==== 从 static/app.js 抽出的 [{name}] 片段 ====",
        body,
        f"// ==== {case.name} 的断言 ====",
        case.read_text(encoding="utf-8"),
        "console.log(`${__fails.length} failed`);",
        "if (__fails.length) { console.error(__fails.join('\\n')); process.exit(1); }",
    ])
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
        f.write(script)
        tmp = f.name
    try:
        p = subprocess.run(["node", tmp], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60)
    finally:
        Path(tmp).unlink(missing_ok=True)
    out = (p.stdout or "") + (p.stderr or "")
    print(out.strip()[:4000])
    return p.returncode


def consts() -> str:
    r"""把 app.js 里那三颗 logo 常量原样搬进切片（理由同 `helpers()`：抄一份会漂）。"""
    src = APP.read_text(encoding="utf-8")
    out = []
    for name in ("LOGO_LIVE_HTML", "LOGO_STILL_HTML", "BADGE_LIVE_HTML"):
        m = re.search(rf"^const {name} = .*?;$", src, re.M)
        assert m, f"app.js 里找不到 const {name}：切片拼装依赖它，改名要同步这里"
        out.append(m.group(0))
    return "\n".join(out)


def helpers() -> str:
    r"""把 app.js 里那三颗通用小函数原样搬进切片。

    为什么不抄一份进 SHIM：抄的那份会漂 —— 真实现改了（换图标尺寸、换转义表），
    切片还在验旧行为，绿得没有意义。按名字抠源码，改一处两边一起变。
    """
    src = APP.read_text(encoding="utf-8")
    out = []
    for name in ("escapeHtml", "iconHtml", "iconLabel"):
        m = re.search(rf"^function {name}\(", src, re.M)
        assert m, f"app.js 里找不到 {name}()：切片拼装依赖它，改名要同步这里"
        depth, start = 0, src.index("{", m.start())
        for j in range(start, len(src)):
            if src[j] == "{":
                depth += 1
            elif src[j] == "}":
                depth -= 1
                if depth == 0:
                    out.append(src[m.start():j + 1])
                    break
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--list", action="store_true", help="列出可切片的名字")
    ap.add_argument("--check", action="store_true",
                    help="检查标记配对与不嵌套（有问题退出码 1）")
    ap.add_argument("--run", metavar="NAME", help="跑一个切片的断言")
    a = ap.parse_args(argv)
    if a.check:
        sl, problems = scan()
        for k in sorted(sl):
            print(f"  {k:10} {len(sl[k].splitlines()):4} 行")
        for p in problems:
            print(f"  ⚠️ {p}")
        return 1 if problems else 0
    if a.list:
        for k in sorted(slices()):
            print(k)
        return 0
    if a.run:
        return run_one(a.run)
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
