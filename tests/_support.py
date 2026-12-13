# -*- coding: utf-8 -*-
"""测试之间共用的小工具（不是测试文件，不会被当用例跑）。

用法：`import _support as S` 前先
    sys.path.insert(0, str(pathlib.Path(__file__).parent))
"""

from __future__ import annotations

import atexit
import shutil
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / "tasks"

_ROOT: str | None = None


def _root() -> str:
    global _ROOT
    if _ROOT is None:
        _ROOT = tempfile.mkdtemp(prefix="alpha-tests-")
        # 进程退出（含中途 fail）就整体删掉：测试残渣不进仓库，
        # 不靠"记得手工清 tests/_tmp"。
        atexit.register(shutil.rmtree, _ROOT, ignore_errors=True)
    return _ROOT


def sandbox(prefix: str = "t") -> Path:
    """一次性沙箱目录，在**系统临时目录**里，进程退出自动清理。

    为什么不用 `tests/_tmp`：写在仓库里就得靠每个测试自觉收尾，
    一漏就是几十个残渣目录。每次调用都新开一个目录，同名不互相覆盖；
    要固定路径请自己拼在返回值下面。
    """
    return Path(tempfile.mkdtemp(dir=_root(), prefix=f"{prefix}-"))


def sandbox_file(name: str) -> Path:
    """沙箱里的一个文件路径（父目录已存在，文件本身还没有）。"""
    return sandbox("f") / name


def task_packages() -> list[Path]:
    """`tasks/` 下的任务包：**放了 `task.yaml`** 的目录。

    与 `framework/registry.py` 的发现同口径（`_`/`.` 前缀与 `kernel` 不算任务包），
    所以"守门测试扫了几个包"和"前端能看到几个任务"是同一份判断。
    注册契约只有 `task.yaml` 一条。
    """
    out = []
    for d in sorted(p for p in TASKS.iterdir() if p.is_dir()):
        if d.name.startswith((".", "_")) or d.name == "kernel":
            continue
        if (d / "task.yaml").is_file():          # 注册契约只有 task.yaml 一条
            out.append(d)
    return out


def source_files(base: Path, *, skip_parts=("__pycache__",)):
    return [p for p in base.rglob("*.py") if p.is_file() and not (set(p.parts) & set(skip_parts))]


def fake_env(session, *, pkg_dir=None, flow_dir=None, workdir_name="work", **extra):
    """`env` 替身 —— **只有 `framework.testing.fake_env` 一份实现**。

    这里一度自己抄了一份，还带着某个任务的账本字段（`last_verdict / trial_log / issued`）：
    同一件事两份真源，改门面就得改两处，而且每个抄它的人都以为那些字段是框架规定的。
    公共替身不认识任何任务；任务自己的字段用 `**extra` 传进来。
    """
    from framework.testing import fake_env as _impl

    return _impl(session, pkg_dir=pkg_dir, flow_dir=flow_dir,
                 workdir_name=workdir_name, **extra)
