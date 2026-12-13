# -*- coding: utf-8 -*-
"""前端切片的真测试（node + 假 DOM）。

切片要靠这里真的跑断言，不能只停在注释里的承诺。`devtools/frontend_slice.py` 把切片
变成能执行的东西，并且**先自证有牙**（`test_harness_catches_a_broken_policy`：故意把
策略改坏，断言必须红）。

node 不在就明说"跳过、不算绿"：静默通过比不测更坏。
"""
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SLICER = ROOT / "devtools" / "frontend_slice.py"
CASE_DIR = ROOT / "tests" / "frontend"
APP = ROOT / "static" / "app.js"
NODE = shutil.which("node")

# 有标记但还没写断言的切片（逐个销账；新增标记而不写断言 = 这条红）
KNOWN_MISSING_SLICES = {"CARDS", "CONSOLE", "STEPBAR", "THINK"}


def _py(*args):
    return subprocess.run([sys.executable, "-X", "utf8", str(SLICER), *args],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180)


def _slice_names():
    p = _py("--list")
    return [x.strip() for x in (p.stdout or "").split("\n") if x.strip()]


def test_every_slice_marker_has_a_case_or_is_named():
    """切片标记不许继续当装饰：要么有断言，要么在这张欠账表上点名。"""
    names = set(_slice_names())
    assert names, "一个切片标记都没找到 —— 抽取口径或标记格式坏了"
    have = {f.stem for f in CASE_DIR.glob("*.js")} if CASE_DIR.is_dir() else set()
    extra = sorted(names - have - KNOWN_MISSING_SLICES)
    assert not extra, f"新切片 {'、'.join(extra)} 只有标记没有断言（别再造空头承诺）"
    stale = sorted(have - names)
    assert not stale, f"断言文件 {'、'.join(stale)} 对应的切片已被删（残渣）"
    # 欠账表也要自清：账销了还留在表上，下一个读它的人就不知道哪些其实有断言
    paid = sorted(KNOWN_MISSING_SLICES & have)
    assert not paid, (f"欠账表里的 {'、'.join(paid)} 已经有断言文件了，"
                      "把它从 KNOWN_MISSING_SLICES 删掉")


def test_every_case_passes_in_node():
    """`tests/frontend/*.js` 全部在 node 里跑（新写一份断言就自动进闸，不用改这里）。"""
    if not NODE:
        print("SKIP test_every_case_passes_in_node：没有 node，跳过（不算绿）")
        return
    cases = sorted(f.stem for f in CASE_DIR.glob("*.js"))
    assert cases, "一份 .js 断言都没有 —— 那 B5 就还是空头承诺"
    bad = []
    for name in cases:
        p = _py("--run", name)
        out = (p.stdout or "") + (p.stderr or "")
        m = re.search(r"(\d+) failed", out)
        if p.returncode != 0 or not m or m.group(1) != "0":
            bad.append(f"{name}: {out.strip()[:400]}")
    assert not bad, "切片断言没过：\n" + "\n---\n".join(bad)
    print(f"  切片断言 {len(cases)} 份全过：{'、'.join(cases)}")


def test_harness_catches_a_broken_policy():
    """量具自己要有牙：把 `note` 的规则设成永不命中，TRACEROW 必须红。"""
    if not NODE:
        print("SKIP test_harness_catches_a_broken_policy：没有 node，跳过（不算绿）")
        return
    src = APP.read_bytes()
    anchor = 'if (k === "note") {'
    try:
        text = src.decode("utf-8")
        assert text.count(anchor) == 1, f"锚点变了（{text.count(anchor)} 处），换锚而不是放宽"
        APP.write_bytes(text.replace(anchor, "if (false) {").encode("utf-8"))
        p = _py("--run", "TRACEROW")
        out = ((p.stdout or "") + (p.stderr or "")).strip().split("\n")
        assert p.returncode != 0, "策略被改坏还是绿的 → 这个测试工具是摆设"
        assert any("碎碎念进折叠组" in ln for ln in out), f"该报的具体断言没报出来：{out[:4]}"
    finally:
        APP.write_bytes(src)
        assert APP.read_bytes() == src, "app.js 还原失败"


def test_slice_markers_are_paired_and_not_nested():
    """标记必须**配对且不嵌套**。

    嵌套的后果：`[FORMFIELD]` 落在 `[CARDS-BEGIN]` 里面就被整块吞掉——`--list` 少一个
    名字，写好的断言**安静地不执行**，看起来还是绿的。嵌套不会自己报错，只能靠这条闸。
    """
    r = _py("--check")
    assert r.returncode == 0, (r.stdout or "") + (r.stderr or "")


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
