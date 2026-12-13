# -*- coding: utf-8 -*-
"""行首 marker ↔ 矢量图标 的一致性闸。

规矩是：**后端文案里的 emoji 只是 marker**，上屏的一律是 `index.html` 内联 sprite 里的
描边图标。这条测试盯三件会静默坏掉的事：

1. 话术里新加一种前缀，忘了配图标 ⇒ 那行还是露出 emoji 字形（跟其他行不一致，没人会报错）；
2. 表里指了个 sprite 里没有的 symbol ⇒ 浏览器画一个空洞，肉眼在浅色主题下几乎看不出；
3. sprite 里留了没人用的 symbol / 图标不是同一套风格（描边、24 网格、currentColor）。
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "static" / "app.js"
HTML = ROOT / "static" / "index.html"
INVENTORY = ROOT / "docs" / "static-inventory.json"


def _map():
    """app.js 里 TRACE_ICON_IDS 的 marker → symbol id。"""
    js = APP.read_text(encoding="utf-8")
    m = re.search(r"const TRACE_ICON_IDS = \{(.*?)\n\};", js, re.S)
    assert m, "app.js 里找不到 TRACE_ICON_IDS"
    return dict(re.findall(r'"([^"]+)"\s*:\s*"(i-[a-z0-9-]+)"', m.group(1)))


def _symbols():
    """index.html 内联 sprite 的 symbol id → 那一段开标签。"""
    html = HTML.read_text(encoding="utf-8")
    return dict(re.findall(r'<symbol id="(i-[a-z0-9-]+)"([^>]*)>', html))


def _markers_in_the_wild():
    """清单里真出现过的话术前缀，只留"是图形符号"的那些（① ② 步骤号、`{` 这种解析噪声不算）。"""
    vocab = json.loads(INVENTORY.read_text(encoding="utf-8"))["talk"]["vocabulary"]["prefixes"]
    out = {}
    for prefix, count in vocab.items():
        mark = prefix.strip().replace("\ufe0f", "")
        if not mark:
            continue
        cp = ord(mark[0])
        # 图形符号算 marker；① ② ③ 这类"圈起来数字"是**文字**（`① 带内高度`
        # 是点名判据），不是图标位，别把它们卷进来
        iconic = (0x2190 <= cp <= 0x2BFF and not 0x2460 <= cp <= 0x24FF) \
            or 0x1F000 <= cp <= 0x1FAFF
        if iconic:
            out[mark] = count
    return out


def test_every_live_marker_has_an_icon():
    missing = sorted(m for m in _markers_in_the_wild() if m not in _map())
    assert not missing, (
        f"话术里这些行首 marker 没有图标，会以 emoji 字形上屏：{missing}"
        "（加图标：index.html 加 <symbol> + app.js 的 TRACE_ICON_IDS 加一行）")


def test_every_icon_points_to_a_real_symbol():
    syms = set(_symbols())
    dangling = sorted({i for i in _map().values() if i not in syms})
    assert not dangling, f"TRACE_ICON_IDS 指向 sprite 里不存在的 symbol：{dangling}"


def _ui_uses():
    """sprite 的引用者：`<use href="#i-…">` 与 `iconHtml("i-…")` / `iconLabel("i-…")` 都算。

    两种写法都得数：HTML 里是字面 `#i-…`，app.js 里 `iconHtml()` 在运行时才拼出 `#`，
    扫源码只能看到带引号的 id。
    """
    out = set()
    for f in (APP, HTML):
        text = f.read_text(encoding="utf-8")
        out |= set(re.findall(r'#(i-[a-z0-9-]+)', text))
        out |= set(re.findall(r'"(i-[a-z0-9-]+)"', text))
    return out


def test_no_dead_symbols_in_the_sprite():
    """sprite 里每个 symbol 都要有人用 —— 或被 marker 表查到，或被界面引用。

    界面控件的图标不走 marker 表（按钮不是过程行），所以"有没有人用"必须两处一起数；
    只数一处会逼着人把 UI 图标也塞进 marker 表，那张表就再也不是"线上协议"了。
    """
    used = set(_map().values()) | _ui_uses()
    dead = sorted(set(_symbols()) - used)
    assert not dead, f"sprite 里这些 symbol 没人引用（要么接上、要么删掉）：{dead}"


# 有 emoji 呈现的象形符号：一上屏就是系统彩色字体，成了全场唯一会变样的一处
PICTOGRAPHIC = re.compile("["
                          "\U0001F000-\U0001FAFF"      # 各类象形符号（📦 🖥 📋 …）
                          "⌚-⏿"                  # 时间与控制符号（⏹ ⏳ ⏸ ⏩ ⏱ ⌛）
                          "☀-➿"                   # 杂项符号与 dingbat（⚠ ✅ ✏ ✔ ✖ ❌ ❓ ❗）
                          "⬀-⯿"                   # 箭头与几何补充（⬇）
                          "◀▶"                # 这俩有 emoji 呈现；■ ● ▸ ▾ ▼ 没有
                          "]")
# 单色排版符号：跟着 `color` 走、不换字形，属于"文字"而不是"图标位"
TYPOGRAPHIC = set("⌫⏎↩↻⇧⇨➡✓✕")     # ✓ ✕ 是单色 dingbat，作状态字符用（步骤条 / 状态镜）
# 落在过程行里的文案：行首 marker 会被 traceIconFor 剥掉换成图标，所以允许保留
TRACE_SINK = re.compile(r"addTaskProgress\(|appendTaskProcessLine\(")
PARSING = re.compile(r"=\s*/[^/\s]|\.test\(|\.match\(|\.exec\(|startsWith\(|indexOf\(")


def _chrome_lines():
    """前端会上屏的字符串所在行：跳过注释与 marker 查表那一段。"""
    for f in (APP, HTML):
        in_map = False
        for no, ln in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            s = ln.strip()
            if s.startswith("const TRACE_ICON_IDS"):
                in_map = True
            if in_map:
                if s.startswith("};"):
                    in_map = False
                continue
            if s.startswith(("//", "*", "/*", "<!--")):
                continue
            yield f.name, no, re.sub(r"\s//.*$", "", s)   # 行尾注释里提到 marker 不算上屏


def test_no_pictograph_reaches_the_screen():
    """界面上一个 emoji 也不许出现：图标只有 sprite 那一套描边矢量（`docs/09`「播报文案」）。

    为什么值得钉：这类不一致不报错、不崩溃，只是那一处随操作系统换字形、换颜色、换宽度，
    跟别的控件对不齐 —— 而**没有任何用户可见的故障**会替我们发现它。

    唯一放行的位置是过程行（`addTaskProgress` / `appendTaskProcessLine`）：那里的行首符号
    是后端与前端之间的 marker，渲染时被剥掉换成图标。所以这里同时钉第二件事——
    **过程行里用了 marker，就必须是查表认得的**，否则它会原样上屏（清单只量后端话术，
    前端自己写的过程行没人量，最容易漏）。
    """
    marks = {k.replace("️", "") for k in _map()}
    bad = []
    for f, no, s in _chrome_lines():
        if PARSING.search(s):        # 比对后端文本的字面量：不上屏
            continue
        glyphs = set(PICTOGRAPHIC.findall(s)) - TYPOGRAPHIC
        if not glyphs:
            continue
        if TRACE_SINK.search(s) and {g.replace("️", "") for g in glyphs} <= marks:
            continue
        bad.append(f"{f}:{no} {''.join(sorted(glyphs))} — {s[:78]}")
    assert not bad, ("这些地方把象形符号直接写进了上屏文本（或用了没登记图标的过程行 marker），"
                     "应换成 iconHtml(\"i-…\") / <use href=\"#i-…\">，或把 marker 登记进 "
                     "TRACE_ICON_IDS：" + "；".join(bad[:8]))


def test_sprite_is_all_the_same_house_style():
    # 24 网格 + 描边 + currentColor：跟 ◈/扳手/书 那三个徽章同一套，颜色才能跟类别色走
    for sid, attrs in sorted(_symbols().items()):
        assert 'viewBox="0 0 24 24"' in attrs, f"{sid} 不在 24 网格上"
        assert 'stroke="currentColor"' in attrs, f"{sid} 没走 currentColor，主题切换会脱色"
        assert 'fill="none"' in attrs, f"{sid} 是实心底块，不是描边图标"


def test_sprite_is_local_not_a_network_thing():
    html = HTML.read_text(encoding="utf-8")
    block = html[html.index('<symbol id='):html.index("</svg>")]
    assert "<image" not in block and ".png" not in block and ".svg\"" not in block, \
        "sprite 里不许混进位图或外部引用（本地矢量资产，离线也要画得出来）"


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as e:
                fails += 1
                print(f"FAIL {name}: {e}")
    print(f"{fails} failed")
    sys.exit(1 if fails else 0)
