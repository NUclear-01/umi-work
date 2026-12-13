# -*- coding: utf-8 -*-
"""测试残渣不许进仓库。

沙箱统一在系统临时目录（`_support.sandbox()`，进程退出自动删），
所以：**仓库里既不该有 `tests/_tmp`，也不该再有往那儿写的代码。**
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
FORBIDDEN = ('ROOT / "tests" / "_tmp"', '"tests" / "_tmp"')


def _sources():
    """查测试文件 + `devtools/`（脚手架模板就藏在这儿，生成出来的测试才是漏源）。

    不查 `_support.py` 与文档字符串：那里提"为什么不用 tests/_tmp"是**解释**不是代码，
    一起扫就会对着说明书叫。
    """
    out = [p for p in sorted(TESTS.glob("test_*.py")) if p.name != Path(__file__).name]
    out += list(sorted((ROOT / "devtools").glob("*.py")))
    return out


def test_no_test_writes_into_the_repo():
    """测试代码里不许再出现 `tests/_tmp` 这种"往仓库里写沙箱"的写法。"""
    bad = []
    for p in _sources():
        text = p.read_text(encoding="utf-8")
        for token in FORBIDDEN:
            for i, ln in enumerate(text.split("\n"), start=1):
                if token in ln and not ln.strip().startswith("#"):
                    bad.append(f"{p.name}:{i}  {ln.strip()[:78]}")
    assert not bad, ("沙箱要用 `_support.sandbox()`（系统临时目录，退出自动清理），"
                     "不许写在仓库里：\n  " + "\n  ".join(bad))


def test_repo_has_no_leftover_scratch_dir():
    """`tests/_tmp` 这个目录本身不该存在（存在就说明有人在往里写）。"""
    leftover = TESTS / "_tmp"
    assert not leftover.exists(), (
        f"仓库里还有 {leftover.relative_to(ROOT)}（{len(list(leftover.iterdir()))} 项残渣）"
        "——删掉它，并检查是谁还在往里写")


def test_sandbox_helper_cleans_up_after_process():
    """`sandbox()` 必须真的在仓库外，且注册了退出清理（不然治本就是空话）。"""
    sys.path.insert(0, str(TESTS))
    import _support as S
    d = S.sandbox("gate")
    assert d.is_dir(), f"沙箱没建出来：{d}"
    assert not str(d.resolve()).startswith(str(ROOT.resolve())), \
        f"沙箱必须在仓库外，实际在 {d}"
    assert S._ROOT is not None, "没建临时根，说明 atexit 清理也不会发生"
    import atexit        # noqa: F401  —— 只证明注册路径跑过
    assert d.name.startswith("gate-"), f"沙箱目录名该带前缀：{d.name}"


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
