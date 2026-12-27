"""一键运行 UMI Work V3 全部测试（Python unittest + 前端 node:test）。

用法（在仓库根目录执行）：
    python -X utf8 tools/run_tests.py            # 跑全部
    python -X utf8 tools/run_tests.py py         # 只跑 Python unittest
    python -X utf8 tools/run_tests.py js         # 只跑 Node 前端测试
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run_py() -> int:
    cmd = [sys.executable, "-X", "utf8", "-m", "unittest", "discover", "-s", "tests", "-t", ".", "-v"]
    print("== Python tests ==", " ".join(cmd), flush=True)
    return subprocess.run(cmd, cwd=ROOT).returncode


def run_js() -> int:
    node = shutil.which("node")
    if not node:
        print("未找到 node，跳过前端测试", file=sys.stderr)
        return 1
    files = sorted(str(p) for p in (ROOT / "tests" / "frontend").glob("*.test.mjs"))
    if not files:
        print("未找到 tests/frontend/*.test.mjs")
        return 0
    print("== Node frontend tests ==", len(files), "files", flush=True)
    return subprocess.run([node, "--test", *files], cwd=ROOT).returncode


def main() -> int:
    which = sys.argv[1] if len(sys.argv) > 1 else "all"
    rc = 0
    if which in ("all", "py"):
        rc |= run_py()
    if which in ("all", "js"):
        rc |= run_js()
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
