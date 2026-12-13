# -*- coding: utf-8 -*-
"""静态自检：未定义名字、坏路径、门面属性写错。

为什么要它：`import` 只跑模块顶层，**函数体里的错要等那一步真的执行才炸**。
典型形态三种：

    1. 调 `_shared(...)`，定义却叫 `_old_shared`                  → NameError
    2. 相对路径少算一层（`../../` 应为 `../`）                     → FileNotFoundError
    3. 调 `io.checkpoint`（StepIO 上没有这个方法）                 → AttributeError

这三种都只在"跑到那一步"时爆，所以要在静态层先挡下来。
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "devtools"))

from _support import task_packages  # noqa: E402
from _support import sandbox_file  # noqa: E402   # 沙箱在系统临时目录，仓库里不留残渣

_spec = importlib.util.spec_from_file_location("lint_names", ROOT / "devtools" / "lint_names.py")
lint = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lint)

PACKAGES = task_packages()          # 每个任务包都扫，写死一个包名 = 别的包没人查


def test_no_undefined_names():
    bad = []
    for pkg in PACKAGES:
        for p in sorted(pkg.rglob("*.py")):
            if any(s in p.parts for s in ("__pycache__", "legacy", "toolchain", "data")):
                continue
            bad += lint.undefined_names(p)
    assert not bad, "\n".join(bad)


def test_no_broken_relative_paths():
    """`load_file(x, "a/b.py")` 里的相对路径必须真的解析得到。"""
    bad = []
    for pkg in PACKAGES:
        for p in sorted(pkg.rglob("*.py")):
            if any(s in p.parts for s in ("__pycache__", "legacy", "toolchain", "data")):
                continue
            bad += lint.bad_path_literals(p)
    assert not bad, "\n".join(bad)


def test_no_wrong_facade_attributes():
    """io./h./ctx. 上不许出现不存在的属性（那是运行到才炸的 AttributeError）。"""
    allowed = lint._allowed(ROOT)
    bad = []
    for pkg in PACKAGES:
        for p in sorted(pkg.rglob("*.py")):
            if any(s in p.parts for s in ("__pycache__", "legacy", "toolchain", "data")):
                continue
            bad += lint.bad_facade_attrs(p, allowed)
    assert not bad, "\n".join(bad)


def test_linter_actually_catches_a_name_error():
    """自测：造一个未定义名字，linter 必须抓到（否则上面三条都是摆设）。"""
    tmp = sandbox_file("lint_probe.py")
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text('def run(io):\n    return _not_defined_anywhere()\n', encoding="utf-8")
    try:
        hits = lint.undefined_names(tmp)
        assert hits and "_not_defined_anywhere" in hits[0], hits
    finally:
        tmp.unlink(missing_ok=True)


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