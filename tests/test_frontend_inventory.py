# -*- coding: utf-8 -*-
"""前端清单的闸：`docs/static-inventory.json` 的读数要能信。

`static/app.js` 体量大、零测试覆盖，要瘦身就得先有读数；而**读数本身也会错**——
若把整个模板字符串抹成空格，`` `${formatTime(…)}` `` 这种真调用就看不见，活函数被
判死。假死比假活危险：假活只是没删干净，假死是把在跑的路径删掉。所以下面既有
"清单不许过期"，也有**独立复核每个死函数**（用原始文本再数一遍，不依赖同一套
启发式），还有拿几行夹具验口径本身的两条。
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

INV = ROOT / "docs" / "static-inventory.json"

# —— 显式记名的债务账 ——
# 死函数：从任何入口都到不了。要删就往这里划掉一行；新长出来的死函数会当场红。
# 账清干净之后**必须保持空集**。
KNOWN_DEAD: set = set()
# 前端在等、后端永远不会发的事件（死分支）。必须保持空集：
# 再加一条"等一个不会来的事件"的分支就会红。
KNOWN_FRONTEND_ONLY_EVENTS: set = set()
# 后端在发、前端没接的事件（框架能力尚无界面使用者，不是缺陷）。
KNOWN_BACKEND_ONLY_EVENTS = {"task_data", "task_timing"}
# JS 查了但 index.html 里没有、JS 自己也不创建的 id。**必须保持空集**：
# 查错名字不会报错，只是那条绑定静默不生效。
KNOWN_MISSING_DOM_IDS: set = set()
# 超长函数只许降不许升（放宽就得在这里改数并到 docs/14 说明为什么）。
# 棘轮钉在 0：再写出一个 80 行以上的前端函数就是退步，会被这条咬住。
LONG_FUNCTION_BASELINE = 0


def _tool():
    spec = importlib.util.spec_from_file_location(
        "frontend_inventory", ROOT / "devtools" / "frontend_inventory.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _committed():
    assert INV.is_file(), (
        "没有 docs/static-inventory.json（跑 python devtools/frontend_inventory.py）")
    return json.loads(INV.read_text(encoding="utf-8"))


def _static_text() -> dict:
    out = {}
    for p in (ROOT / "static").iterdir():
        if p.is_file():
            out[p.relative_to(ROOT).as_posix()] = p.read_text(encoding="utf-8")
    return out


def _analyze(js: str, html: str = "") -> dict:
    mod = _tool()
    return mod.analyze({mod.JS_FILES[0]: js, mod.JS_FILES[1]: "",
                        mod.HTML_FILE: html}, backend_events={})


# ---------- 清单本身 ----------

def test_committed_inventory_is_not_stale():
    """清单是生成的：前端改了没重跑 ⇒ 文档数字与真相不一致，红。"""
    tool = _tool()
    assert tool._payload(_committed()) == tool._payload(tool.collect()), (
        "docs/static-inventory.json 过期了："
        "跑 `python devtools/frontend_inventory.py` 重生成")


def test_dead_set_is_named():
    """死函数必须逐个记名。新死一个 ⇒ 红；删掉一个不改 ⇒ 也红。"""
    got = {f["name"] for f in _committed()["dead_functions"]}
    assert got == KNOWN_DEAD, (
        f"死函数清单与记名不符：新增 {sorted(got - KNOWN_DEAD)}、"
        f"已消失 {sorted(KNOWN_DEAD - got)}")


def test_dead_functions_are_really_unreferenced():
    """**独立复核**每个死函数：原始文本里除声明行外不得再出现（注释行除外）。

    这条故意不用工具那套剥皮逻辑——它换个口径再数一遍，专治"启发式自己骗自己"。
    模板插值造成的假死（`formatTime` 这种）就是这一类。
    """
    text = _static_text()
    app = text["static/app.js"]
    others = {k: v for k, v in text.items() if k != "static/app.js"}
    for row in _committed()["dead_functions"]:
        nm = row["name"]
        rx = re.compile(r"(?<![\w$])" + re.escape(nm) + r"(?![\w$])")
        bad = []
        for i, ln in enumerate(app.split("\n"), start=1):
            if not rx.search(ln):
                continue
            if i == row["line"]:                       # 声明自己
                continue
            if re.match(r"^\s*(?://|\*|/\*)", ln):     # 注释里提一嘴不算调用
                continue
            bad.append(f"app.js:{i}")
        for rel, body in others.items():
            if rx.search(body):
                bad.append(rel)
        assert not bad, f"{nm} 被判死，可这些地方还在用它：{bad}"


def test_no_duplicate_top_level_names():
    """同名顶层函数声明两次＝后者静默盖掉前者（和 worker 里那个重复键同一类错）。"""
    dups = _committed()["duplicate_names"]
    assert not dups, f"顶层重名：{dups}"


def test_long_functions_do_not_grow():
    """超长函数只许降不许升：这是瘦身的棘轮，不是统计。"""
    got = _committed()["counts"]["long_functions"]
    assert got <= LONG_FUNCTION_BASELINE, (
        f"超过 80 行的函数从 {LONG_FUNCTION_BASELINE} 涨到 {got}；"
        "要么先拆，要么改 LONG_FUNCTION_BASELINE 并在 docs/14 写明理由")


# ---------- 口径的两条命门（夹具） ----------

def test_template_interpolation_counts_as_a_call():
    """`${f()}` 里的调用**是**调用。整段抹模板会把真调用一起抹掉 → 假死。"""
    js = "function host() {\n" \
         "  return `<b>${onlyInTemplate()}</b>`;\n" \
         "}\n" \
         "function onlyInTemplate() { return 1; }\n" \
         "host();\n"
    dead = {f["name"] for f in _analyze(js)["dead_functions"]}
    assert dead == set(), f"模板插值里的调用没算数，误判为死：{dead}"


def test_comments_do_not_count_as_references():
    """反过来：注释里提到函数名**不算**调用，否则死代码永远数不出来。"""
    js = "function live() { return 1; }\n" \
         "// live();  以前这里调过\n" \
         "/* live(); */\n" \
         "function unused() { return 2; }\n" \
         "live();\n"
    dead = {f["name"] for f in _analyze(js)["dead_functions"]}
    assert dead == {"unused"}, f"注释污染了引用计数，死函数判成：{dead}"


def test_dead_chain_is_also_dead():
    """只被死函数调用的函数也是死的（只看"零引用"会漏掉这一串）。"""
    js = "function orphanRoot() { return helper(); }\n" \
         "function helper() { return 1; }\n" \
         "function live() { return 2; }\n" \
         "live();\n"
    dead = {f["name"] for f in _analyze(js)["dead_functions"]}
    assert dead == {"orphanRoot", "helper"}, f"闭包没走到：{dead}"


def test_html_inline_handler_is_a_root():
    """`onclick="go()"` 里的函数是入口：没有它整片 UI 都会被误判成死。"""
    js = "function go() { return 1; }\nfunction never() { return 2; }\n"
    out = _analyze(js, html='<button onclick="go()">x</button>')
    dead = {f["name"] for f in out["dead_functions"]}
    assert dead == {"never"}, f"内联处理器没当入口，死函数判成：{dead}"


def test_duplicate_names_are_reported():
    js = "function dup() { return 1; }\nfunction dup() { return 2; }\ndup();\n"
    assert _analyze(js)["duplicate_names"] == ["dup"], "重名没被报出来"


# ---------- 与后端对表 ----------

def test_frontend_does_not_wait_for_events_that_never_come():
    """前端 `t === "x"` 的分支，后端必须真会发。多一个少一个都要改记名清单。"""
    ev = _committed()["events"]
    got = set(ev["frontend_only"])
    assert got == KNOWN_FRONTEND_ONLY_EVENTS, (
        f"前端等但后端不发的事件与记名不符：新增 {sorted(got - KNOWN_FRONTEND_ONLY_EVENTS)}、"
        f"已修掉 {sorted(KNOWN_FRONTEND_ONLY_EVENTS - got)}")


def test_ternary_emissions_are_counted():
    """`{"type": "task_done" if … else "task_error"}` 两支都算发过。

    按行正则只抓得到前半，会把 `task_error` 误报成"前端在等一个不会来的事件"。
    """
    ev = _committed()["events"]
    for t in ("task_done", "task_error"):
        assert t in ev["backend"], f"后端事件没认出来：{t}"


def test_backend_events_the_frontend_ignores_are_named():
    """后端在发、前端不接的，也记名：新增一条要么接上、要么写清为什么不管。"""
    got = set(_committed()["events"]["backend_only"])
    assert got == KNOWN_BACKEND_ONLY_EVENTS, (
        f"与记名不符：新增 {sorted(got - KNOWN_BACKEND_ONLY_EVENTS)}、"
        f"已接上 {sorted(KNOWN_BACKEND_ONLY_EVENTS - got)}")


def test_task_event_handlers_all_exist():
    """映射表里的具名 handler 必须真有其人。

    `task_done: onTaskDOneEvent` 这种拼错不会让 JS 报错（`const` 表在解析期取不到
    就是 `undefined`；标识符未定义会直接 ReferenceError，但**写成字符串或指向别的
    函数就不会**）；更要紧的是"这一类事件其实没人处理"这件事得有人记。
    """
    missing = _committed()["events"]["task_handler_missing"]
    assert not missing, "事件映射指向不存在的函数：" + "、".join(missing)
    dup = _committed()["events"]["task_handler_duplicates"]
    assert not dup, ("事件映射里有重复键（JS 只认最后一个，前一个处理函数整个作废，"
                     "而且是静默的）：" + "、".join(dup))


def test_frontend_event_extractor_is_not_blind():
    """量具得仍然认得 27 种事件——**抽取口径**跟不上代码结构就会静默失明。

    分发走查表（`EVENT_MAPS`）时，事件名不在分发器函数体里；`_frontend_events` 若只扫
    那几个分发器的体内，17 种任务事件就对量具隐形，`backend_only` 会从 2 涨到 19。
    "记名集合"那道闸会吵醒，这条棘轮则让报错直接指向病因。
    """
    got = _committed()["counts"]["event_types_frontend"]
    assert got >= 27, (f"量具只认得 {got} 种前端事件（基线 27）——分发/抽取口径搬家了，"
                       "`_frontend_events`/`_task_event_map` 要跟着改")


def test_missing_dom_ids_are_named():
    """JS 查了却不存在的 id 记名：新增的要么修掉名字，要么记在这里。"""
    got = set(_committed()["dom"]["missing"])
    assert got == KNOWN_MISSING_DOM_IDS, (
        f"缺失 DOM id 与记名不符：新增 {sorted(got - KNOWN_MISSING_DOM_IDS)}、"
        f"已修掉 {sorted(KNOWN_MISSING_DOM_IDS - got)}")


def test_docs_cite_the_measured_frontend_numbers():
    """docs/14 里引用的前端数字必须等于清单（不许手抄过期）。"""
    c = _committed()["counts"]
    doc = (ROOT / "docs" / "14-next-work.md").read_text(encoding="utf-8")
    pat = re.compile(r"前端实测[：:]\s*(\d+)\s*个顶层函数[，,]\s*(\d+)\s*个死函数")
    m = pat.search(doc)
    assert m, "docs/14 里没有「前端实测：N 个顶层函数，M 个死函数」这行读数"
    assert (int(m.group(1)), int(m.group(2))) == (c["top_level_decls"],
                                                 c["dead_functions"]), (
        f"docs/14 的前端数字过期：文档 ({m.group(1)},{m.group(2)}) ≠ "
        f"清单 ({c['top_level_decls']},{c['dead_functions']})")


def test_app_js_parses_under_node():
    """零测试覆盖的前端，最便宜的一道保险：`node --check` 全文件语法。

    删多一个 `}` 或把一个函数删得只剩半个 `else if`，**整页 JS 会静默罢工而后端测试
    全绿**（前端没有任何自动化）。本机有 node 就能跑；没有 node 的机器跳过这条
    （不假装守住了）。
    """
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        return
    for rel in ("static/app.js", "static/markdown.js"):
        p = ROOT / rel
        r = subprocess.run([node, "--check", str(p)], capture_output=True,
                           text=True, encoding="utf-8")
        assert r.returncode == 0, f"{rel} 过不了 node --check：\n{(r.stderr or '')[:900]}"


def test_no_dangling_reference_to_removed_helpers():
    """删掉的函数不许留下调用残渣：清单里每个死函数的名字，原文里只能有声明行。

    这条与 `test_dead_functions_are_really_unreferenced` 同一口径，但盯的是
    **记名清单外**的名字：既不在账上、也不该在原文里出现。
    """
    gone = {"isDataUrl", "guideKeyWhitelist", "consoleReset", "renderTaskSteps",
            "loopFmt", "loopSection", "loopLine", "buildLoopViewSections",
            "renderLoopView", "resetLoopView"}
    removed = gone - {f["name"] for f in _committed()["functions"]}
    app = _static_text()["static/app.js"]
    leftovers = []
    for nm in sorted(removed):
        if re.search(r"(?<![\w$])" + re.escape(nm) + r"(?![\w$])", app):
            leftovers.append(nm)
    assert not leftovers, f"这些函数已从清单消失但 app.js 里还留着引用：{leftovers}"


def test_no_dead_text_sniffing():
    """前端拿正则嗅 progress 文本时，那个字面词必须真有人发（后端或前端自己）。

    没人发的嗅探：天天跑、永不命中，还让界面看起来"有角色分类"。
    这里必须保持空集：再写一条嗅探而没人发那个字，就红。
    """
    dead = _committed()["talk"]["dead_sniffed_literals"]
    assert not dead, "这些嗅探字面词谁都不发（永不命中的死分支）：" + "、".join(
        f"{d['literal']}(app.js:{d['line']})" for d in dead)


def test_trace_vocabulary_is_measured_not_claimed():
    """docs/14 里引用的话术底数必须等于清单（"30 种前缀"这种话不许手抄）。"""
    v = _committed()["talk"]["vocabulary"]
    doc = (ROOT / "docs" / "14-next-work.md").read_text(encoding="utf-8")
    m = re.search(r"话术实测[：:]\s*(\d+)\s*处[，,]\s*(\d+)\s*种前缀", doc)
    assert m, "docs/14 缺「话术实测：N 处，M 种前缀」这行读数"
    assert (int(m.group(1)), int(m.group(2))) == (v["call_sites"], v["distinct_prefixes"]), (
        f"docs/14 的话术数字过期：文档 {m.groups()} ≠ 清单 "
        f"({v['call_sites']},{v['distinct_prefixes']})")


def test_framework_progress_is_fully_typed():
    """框架的每一处过程流播报都必须带 `kind`；任务侧不受此限（缺省即 note）。

    为什么只强制框架：`kind` 的语义是"发的人负责归类"，框架的话术是**协议的一部分**
    （前端要按它折叠/上色），必须由它自己说清是什么。任务侧话术是内容不是协议，
    缺省落 `note` 由前端统一降权呈现（docs/14）——所以这里不数它们。
    """
    cov = _committed()["talk"]["kind_coverage"]
    assert cov["framework_sites"] >= 40, (
        f"框架播报只数出 {cov['framework_sites']} 处，多半是扫描口径坏了（守门扫了个寂寞）")
    assert cov["typed"] == cov["framework_sites"], (
        "这些框架播报没带 kind（前端只能猜）：" + "、".join(cov["untyped"]))


def test_trace_kinds_are_the_seven_we_agreed():
    """7 类是和用户定过的口径，谁都不许悄悄加第 8 类。

    白名单的真值在 `framework/context.py` 的 `TRACE_KINDS`；这里钉的是"那 7 个就是
    那 7 个"，加了类就得同步改这里 + 前端映射 + docs/14 的七类表。
    """
    cov = _committed()["talk"]["kind_coverage"]
    assert cov["contract"] == ["step", "round", "tool", "problem", "human", "output", "note"], \
        f"TRACE_KINDS 被改了：{cov['contract']}"
    off = _committed()["talk"]["off_contract"]
    assert not off, f"这些 kind 不在契约上：{off}"


def test_frontend_and_backend_agree_on_trace_kinds():
    """后端发的 7 类与前端认的 7 类必须是**同一份**（错位＝某类永远没样式）。

    两处各写一遍是没办法的事（一个在 Python 一个在 JS），所以更要盯死：
    真值分别是 `framework/context.py` 的 `TRACE_KINDS` 与 `static/app.js` 的
    `const TRACE_KINDS`，清单把两边都读出来做对称差。
    """
    t = _committed()["talk"]
    assert t["frontend_kinds"], "app.js 里找不到 const TRACE_KINDS——前端的归类表丢了"
    drift = t["contract_drift"]
    assert not drift, (
        f"前后端的 kind 对不上：后端 {t['kind_coverage']['contract']} / "
        f"前端 {t['frontend_kinds']}（差集 {drift}）")


def test_task_warnings_are_not_buried_in_chatter():
    """任务侧 `⚠️`／`❌` 开头的播报必须声明 `kind="problem"`。

    `note`（业务碎碎念）默认收进折叠组，于是有个陷阱：一条没带 kind 的警告会安静地
    躺在"业务详情"里，**出事看不见比难看严重得多**。
    所以这条闸只盯一件事：看起来是出事的行，不许落在会被折叠的类里。
    """
    cov = _committed()["talk"]["kind_coverage"]
    buried = cov["buried_warnings"]
    assert not buried, "这些出事行没声明 problem，会被折叠组埋掉：" + "、".join(buried)
    # 任务侧带 kind 的行数是棘轮（只许涨不许跌）：跌了说明有人在往回拆归类
    assert cov["task_typed"] >= 16, (
        f"任务侧带 kind 的播报从 16 掉到 {cov['task_typed']}，谁在拆归类？")


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as e:
                failed += 1
                print(f"FAIL {name}\n  {e}")
    print(f"\n{failed} failed")
    sys.exit(1 if failed else 0)
