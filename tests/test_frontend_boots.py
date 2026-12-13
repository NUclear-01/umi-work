# -*- coding: utf-8 -*-
"""app.js 的**顶层**必须真的跑完（`devtools/frontend_boot.js` 在 node + 假环境里执行它）。

为什么不满足于 `node --check`：它只验语法。而 app.js 是一整份经典脚本，顶层一抛，
**后面的语句一条都不执行** —— 函数声明因为提升还在，首屏又是 `index.html` 的静态结构，
于是页面看起来完全正常，只是每个按钮都不响应。这种故障的现场就是用户报的那句
"点按的控件全部失效"，而控制台之外没有任何线索。

真出过一次：徽章改造成"进行中会绕的那一帧"时，`const THINK_ICON_SVG = …` 那行被顺手删掉，
下一行的 `badgeHtml("think", THINK_ICON_SVG)` 在顶层就 ReferenceError。语法检查绿、
DOM 探针也绿（它读的是静态 HTML），只有真点一下才发现。

node 不在就明说"跳过、不算绿"：静默通过比不测更坏。
"""
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOOT = ROOT / "devtools" / "frontend_boot.js"
APP = ROOT / "static" / "app.js"
NODE = shutil.which("node")


def _boot(target: Path) -> tuple[int, str]:
    p = subprocess.run([NODE, str(BOOT), str(target)], capture_output=True,
                       text=True, encoding="utf-8", errors="replace",
                       timeout=120, cwd=str(ROOT))
    return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()


def test_app_js_top_level_runs():
    """整个 app.js 的顶层跑到底，不抛。抛了就等于整站控件失效。"""
    if not NODE:
        print("SKIP test_app_js_top_level_runs：没有 node，跳过（不算绿）")
        return
    code, out = _boot(APP)
    assert code == 0, f"app.js 顶层没跑完 —— 页面会「界面在、点不动」：{out}"
    assert out.startswith("OK"), f"启动桩没给出 OK：{out}"


def test_boot_harness_actually_catches_a_broken_top_level(tmp_path=None):
    """自证有牙：造一份"顶层引用了不存在的名字"的 js，桩必须报 FAIL。

    少了这条，桩坏掉（比如拼错路径、vm 没抛）会退化成永远绿。
    """
    if not NODE:
        print("SKIP test_boot_harness_actually_catches_a_broken_top_level：没有 node，跳过（不算绿）")
        return
    import tempfile
    broken = Path(tempfile.mkdtemp(prefix="boot_teeth_")) / "broken.js"
    broken.write_text("const a = b;   // b 从来不存在：顶层就 ReferenceError\n"
                      "document.addEventListener('click', () => {});\n", encoding="utf-8")
    code, out = _boot(broken)
    assert code != 0, "顶层坏掉的脚本竟然跑通了 —— 这个桩不会替你发现任何事"
    assert "b is not defined" in out, f"报错没指到真正的坏点：{out}"


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as e:
                failed += 1
                print(f"FAIL {name}: {e}")
            except Exception as e:            # noqa: BLE001
                failed += 1
                print(f"ERROR {name}: {type(e).__name__}: {e}")
    print(f"{failed} failed")
    sys.exit(1 if failed else 0)
