# -*- coding: utf-8 -*-
"""桩清单的闸：清单不许过期、空壳不许被真路径调用、文档里的数字不许手抄。

`domain/judges.py` 那批桩的形与签名都是真的，实现是 `TODO(fill)` ——
新同事或别的 agent 照着调，跑到那一行才炸。这个事实光写在 docs 里靠人记会过期，
所以把它变成生成的清单（`docs/stub-inventory.json`）+ 下面这四条闸。
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

INV = ROOT / "docs" / "stub-inventory.json"


def _tool():
    spec = importlib.util.spec_from_file_location("stub_inventory",
                                                  ROOT / "devtools" / "stub_inventory.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _fresh():
    return _tool().collect()


def _committed():
    assert INV.is_file(), "没有 docs/stub-inventory.json（跑 python devtools/stub_inventory.py）"
    return json.loads(INV.read_text(encoding="utf-8"))


def test_committed_inventory_is_not_stale():
    """清单是生成的。代码改了没重跑 ⇒ 文档说的桩数和真相不一致，红。"""
    tool = _tool()
    now = _fresh()
    assert tool._payload(_committed()) == tool._payload(now), (
        "docs/stub-inventory.json 过期了：跑 `python devtools/stub_inventory.py` 重生成")


def test_no_todo_fill_stub_is_called_by_live_code():
    """最要紧的一条：**没有任何活路径在调空壳**。

    有调用点意味着某条真路径一调就 `NotImplementedError`。
    清单会一直报这个数字，接线之前它必须保持 0。
    """
    bad = [r for r in _committed()["stubs"] if r["kind"] == "todo_fill" and r["callsites"]]
    assert not bad, "这些待填桩被真路径调用了：" + "; ".join(
        f"{r['symbol']}←{r['callsites'][0]}" for r in bad)


def test_every_stub_says_where_the_truth_is():
    """裸 `TODO(fill)` 不许多：说明里得写清真身在哪（core.py:行号 / 手册 § / 判据名）。

    反例：某个 `runtime/state.next_id` 只写 `TODO(fill)`，docstring 说"扫目录取最大
    +1"，而真身是 `len(_SESS["archive"]) + 1` —— 照 docstring 实现就会换一种
    算法、续不上同一批的编号。
    """
    thin = [r for r in _committed()["stubs"]
            if r["kind"] == "todo_fill" and len(r["message"].replace("TODO(fill)", "").strip(" :：")) < 8]
    assert not thin, "这些桩没说清真身在哪：" + ", ".join(
        f"{r['file']}:{r['line']}" for r in thin)


def test_docs_cite_the_generated_numbers():
    """文档里写"几处待填 / 几处被调用"的地方，必须等于清单里的数（不许手抄过期）。"""
    c = _committed()["counts"]
    pat = re.compile(r"(\d+)\s*处待填\s*/\s*(\d+)\s*处被活代码调用")
    files = [ROOT / "README.md"] + sorted((ROOT / "docs").glob("*.md"))
    checked = 0
    for f in files:
        if not f.is_file():
            continue
        for m in pat.finditer(f.read_text(encoding="utf-8")):
            checked += 1
            assert (int(m.group(1)), int(m.group(2))) == (c["todo_fill"],
                                                          c["todo_fill_with_callsites"]), (
                f"{f.name} 里的桩数字过期：文档 ({m.group(1)},{m.group(2)}) ≠ "
                f"清单 ({c['todo_fill']},{c['todo_fill_with_callsites']})")
    assert checked, "文档里一处都没引用桩数字 —— 那这条例等于没守"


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
