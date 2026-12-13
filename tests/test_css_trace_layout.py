# -*- coding: utf-8 -*-
"""`.tr-row` 的 flex 不许波及 `.tr-flow`。

思考那块 `<details class="tr-row tr-flow tr-think">` **也是 .tr-row**，但它需要的是
"标题在上、正文在下"的块级容器。被 flex 一拉就成了左右并排，`<summary>` 被挤到只剩
40px 宽，中文标题逐字竖排成一条，正文整块被顶到右边。

JS 侧的切片测不到布局，所以布局不变量在这里钉：
1. `.tr-flow` 必须明确写着 `display: block`；
2. 任何把 `.tr-row` 设成 flex 的规则，选择器必须显式排除 `.tr-flow`。
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# 先剥注释：不然报错时会把规则上面那段说明文字当成"选择器"打出来
CSS = re.sub(r"/\*.*?\*/", "", (ROOT / "static" / "style.css").read_text(encoding="utf-8"),
             flags=re.S)


def _rules():
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", CSS):
        sel = " ".join(m.group(1).split())
        yield sel, m.group(2)


def test_tr_flow_is_explicitly_block():
    ok = any(sel == ".tr-flow" and re.search(r"display:\s*block", body)
             for sel, body in _rules())
    assert ok, "`.tr-flow` 必须显式 display:block（details 是上下结构，不是并排）"


def test_no_flex_rule_lets_tr_row_swallow_tr_flow():
    bad = []
    for sel, body in _rules():
        if not re.search(r"display:\s*flex", body):
            continue
        for part in sel.split(","):
            if ".tr-row" in part and ".tr-flow" in part and ":not(.tr-flow)" not in part:
                bad.append(part.strip())
    assert not bad, f"这些 flex 规则会让 details 的 summary 与正文并排：{bad}"


def test_row_flex_rule_actually_exists():
    # 反向也要成立：图标+文本并排这件事得真有人声明，不能哪天整段被删掉变成
    # "图标和文本各占一行"（那也是一种"挤歪"，只是换了个方向）
    ok = any(":not(.tr-flow)" in sel and ".tr-row" in sel
             and re.search(r"display:\s*flex", body)
             for sel, body in _rules())
    assert ok, "找不到 `.tr-row:not(.tr-flow){display:flex}`，行首图标就不与文本并排了"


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
