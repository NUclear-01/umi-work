# -*- coding: utf-8 -*-
"""注册表验收：**任务文件夹里按契约放好文件，框架就认得这个任务**。

这里测的是"放进来 → 出现在列表"这条路本身，不碰任何业务逻辑：
纯声明式（只有 task.yaml + flow/），以及三种"放了但没生效"的静默失败
（id 与目录名不符 / 两处真值 / 语法坏了）。

跑法：
    python tests/test_registry.py
"""

from __future__ import annotations

import contextlib
import pathlib
import shutil
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _support import task_packages  # noqa: E402
from _support import sandbox  # noqa: E402
from framework import registry  # noqa: E402

TMP = sandbox("registry-sandbox")

STEP = '''# -*- coding: utf-8 -*-
def run(io, env) -> dict:
    io.progress("做完了")
    return {"out": {"ok": True}}
'''

# 一步只交自己声明的那个键：`读入` 声明 delivers: [raw]，就得真的返回 raw。
# 两步共用 STEP 会让「出结论」开跑时就缺 raw —— 引擎不强制 delivers，
# 这种夹具写错不会在加载期红，只会在真跑流程时炸（下面两条测试正是要真跑）。
READ_STEP = '''# -*- coding: utf-8 -*-
def run(io, env) -> dict:
    return {"raw": {"ok": True}}
'''

FLOW = """name: 两步示例
steps:
  - name: 读入
    type: code
    folder: 1_read
    delivers: [raw]

  - name: 出结论
    type: code
    folder: 2_out
    needs: [raw]
    delivers: [out]
"""


def _pkg(name: str, task_yaml: str, *, with_flow: bool = True) -> pathlib.Path:
    d = TMP / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "task.yaml").write_text(task_yaml, encoding="utf-8", newline="\n")
    if with_flow:
        flow = d / "flow"
        (flow / "1_read").mkdir(parents=True, exist_ok=True)
        (flow / "2_out").mkdir(parents=True, exist_ok=True)
        (flow / "flow.yaml").write_text(FLOW, encoding="utf-8", newline="\n")
        (flow / "1_read" / "step.py").write_text(READ_STEP, encoding="utf-8")
        (flow / "2_out" / "step.py").write_text(STEP, encoding="utf-8")
    return d


@contextlib.contextmanager
def sandbox(**packages: str):
    """在临时目录里造几个任务包，注册表只扫那里；退出后还原成真仓库的注册表。"""
    shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True)
    for name, body in packages.items():
        _pkg(name, body)
    saved_tasks, saved_errs = dict(registry.TASKS), list(registry.LOAD_ERRORS)
    registry.reset()
    try:
        yield TMP
    finally:
        registry.reset()
        shutil.rmtree(TMP, ignore_errors=True)
        registry.TASKS.update(saved_tasks)
        registry.LOAD_ERRORS.extend(saved_errs)


# ---------------------------------------------------------------- 真仓库

def test_every_task_package_on_disk_is_registered():
    """放了就该在。少了就是"任务静默消失"——最难查的那类问题。"""
    registry.discover()
    ids = {e["id"] for e in registry.TASKS.values()}
    dirs = {p.name for p in task_packages()}
    missing = sorted(dirs - ids)
    assert not missing, f"这些任务包在磁盘上但没进注册表：{missing}"
    assert registry.LOAD_ERRORS == [], f"有任务包没加载起来：{registry.LOAD_ERRORS}"


def test_discover_is_idempotent():
    registry.discover()
    before = {k: sorted(v) for k, v in registry.TASKS.items()}
    registry.discover()
    registry.discover()
    after = {k: sorted(v) for k, v in registry.TASKS.items()}
    assert before == after, "重复扫描改变了注册表（条目被覆盖或翻倍）"


def test_entry_points_at_a_real_runnable_task():
    """注册表里的每个条目都得可调用（`run`），不然要等用户点"开始"才炸。

    注：条目是 `Task.entries()` 的形状 —— workflow 是 callable 时不外露，
    真正给框架用的是 `run`。
    """
    registry.discover()
    for tid, entry in registry.TASKS.items():
        assert callable(entry.get("run")), f"{tid} 的条目没有可调用的 run"


# ---------------------------------------------------------------- 契约面

def test_a_folder_with_only_yaml_becomes_a_task():
    """**目标本身**：没有一行 Python 注册代码，放好文件就出现在列表里。"""
    with sandbox(sbx_sandbox_job="""
id: sbx_sandbox_job
name: 沙箱任务
description: 只有 task.yaml + flow/
flow: flow
workdir: sandbox_work
form: form.py
tags: [sandbox, demo]
""") as root:
        registry.discover(root=root)
        assert list(registry.TASKS) == ["sbx_sandbox_job"], sorted(registry.TASKS)
        assert registry.LOAD_ERRORS == [], registry.LOAD_ERRORS
        e = registry.TASKS["sbx_sandbox_job"]
        assert e["name"] == "沙箱任务" and e["workdir"] == "sandbox_work"
        assert e["tags"] == ["sandbox", "demo"], e["tags"]
        assert e["form_module"] == "tasks.sbx_sandbox_job.form", e["form_module"]
        assert e["pkg_dir"] == str(root / "sbx_sandbox_job")
        assert callable(e["run"]), "注册条目必须带可调用的 run（那是框架唯一会调的东西）"

        # `flow:` 指的是哪个目录 —— 装配出来确实是那两步
        from framework.kernel.flow_yaml import load_flow
        wf = load_flow(root / "sbx_sandbox_job" / "flow")
        assert [s.name for s in wf.steps] == ["读入", "出结论"], [s.name for s in wf.steps]


def test_underscore_prefixed_dirs_are_not_tasks():
    """模板与内部目录不该出现在用户的任务列表里。"""
    with sandbox(**{"__template_job": "id: __template_job\nname: 模板\n",
                    "_internal": "id: _internal\nname: 内部\n"}) as root:
        registry.discover(root=root)
        assert registry.TASKS == {}, sorted(registry.TASKS)


def test_id_must_equal_directory_name():
    """改名目录却忘了改 yaml ⇒ 任务会凭空消失。当场报错，不许静默。"""
    with sandbox(sbx_wrong_id="id: sbx_other_name\nname: 名字不符\n") as root:
        registry.discover(root=root)
        assert registry.TASKS == {}, sorted(registry.TASKS)
        assert len(registry.LOAD_ERRORS) == 1, registry.LOAD_ERRORS
        assert "必须等于目录名" in registry.LOAD_ERRORS[0][1], registry.LOAD_ERRORS


def test_task_yaml_entry_is_rejected_with_a_pointer_to_env():
    """入口只有 `env:`：写 `entry:` 当场报错，并指路到 `env:`。"""
    with sandbox(sbx_old_entry="""
id: sbx_old_entry
name: 旧入口
entry: sbx_old_entry_main.py
""") as root:
        registry.discover(root=root)
        assert registry.TASKS == {}, sorted(registry.TASKS)
        msg = registry.LOAD_ERRORS[0][1]
        assert "entry" in msg and "env" in msg, registry.LOAD_ERRORS


def test_env_ref_must_exist():
    """`env:` 指到不存在的文件 ⇒ 注册期就红（不是跑起来才发现）。"""
    with sandbox(sbx_bad_env="""
id: sbx_bad_env
name: env 不存在
env: nowhere.py:build_env
""") as root:
        registry.discover(root=root)
        assert registry.LOAD_ERRORS, "env 指到不存在的文件必须报错"
        assert "不存在" in registry.LOAD_ERRORS[0][1], registry.LOAD_ERRORS


def test_env_is_built_and_workdir_precreated():
    """框架建 EnvBase + 工作目录，任务 `build_env` 的返回值原样进 step。"""
    env_py = """# -*- coding: utf-8 -*-
class E:
    def __init__(self, base):
        self.base = base

def build_env(base):
    return E(base)
"""
    step_py = """# -*- coding: utf-8 -*-
def run(io, env):
    return {"out": {"kind": type(env).__name__,
                    "workdir": str(env.base.workdir),
                    "exists": env.base.workdir.is_dir()}}
"""
    with sandbox(sbx_env_ok="""
id: sbx_env_ok
name: 带 env 的任务
flow: flow
workdir: env_work
env: env.py:build_env
""") as root:
        pkg = root / "sbx_env_ok"
        (pkg / "env.py").write_text(env_py, encoding="utf-8")
        flow = pkg / "flow"
        (flow / "1_read").mkdir(parents=True, exist_ok=True)
        (flow / "2_out").mkdir(parents=True, exist_ok=True)
        (flow / "flow.yaml").write_text(FLOW, encoding="utf-8")
        (flow / "1_read" / "step.py").write_text(READ_STEP, encoding="utf-8")
        (flow / "2_out" / "step.py").write_text(step_py, encoding="utf-8")

        registry.discover(root=root)
        assert registry.LOAD_ERRORS == [], registry.LOAD_ERRORS
        e = registry.TASKS["sbx_env_ok"]

        from framework.context import TaskContext
        sess = root / "session"
        sess.mkdir()
        data = e["run"](TaskContext(emit=lambda ev: None, session_dir=sess))
        assert data["out"]["kind"] == "E", data
        assert data["out"]["exists"] is True, data
        assert pathlib.Path(data["out"]["workdir"]).name == "env_work", data


def test_one_broken_package_does_not_take_down_the_others():
    """一个包炸了只进 LOAD_ERRORS —— 这正是自动发现比手写注册表好的地方。"""
    with sandbox(sbx_good="id: sbx_good\nname: 好的\n",
                 sbx_broken="id: sbx_broken\n  : : 坏 yaml\n") as root:
        registry.discover(root=root)
        assert list(registry.TASKS) == ["sbx_good"], sorted(registry.TASKS)
        assert [p for p, _ in registry.LOAD_ERRORS] == ["sbx_broken"], registry.LOAD_ERRORS


def test_python_only_package_is_no_longer_a_task():
    """注册契约只有 `task.yaml`：只放 `*_main.py` / `TASKS={…}` 的目录不注册。"""
    shutil.rmtree(TMP, ignore_errors=True)
    (TMP / "sbx_legacy").mkdir(parents=True)
    (TMP / "sbx_legacy" / "sbx_legacy_main.py").write_text(
        "from framework.kernel import Task, Workflow, Step\n"
        "TASK = Task(id='sbx_legacy', name='老入口', "
        "workflow=lambda ctx: Workflow([Step('A', run=lambda io, env: None)]), "
        "workdir='legacy_work')\n", encoding="utf-8")
    (TMP / "sbx_legacy_old").mkdir(parents=True)
    (TMP / "sbx_legacy_old" / "main.py").write_text(
        "TASKS = {'sbx_legacy_old': {'id': 'sbx_legacy_old', 'name': '老式', "
        "'run': lambda ctx: None}}\n", encoding="utf-8")
    saved = dict(registry.TASKS)
    registry.reset()
    try:
        sys.path.insert(0, str(TMP.parent))
        registry.discover(root=TMP)
        assert registry.TASKS == {}, sorted(registry.TASKS)
        assert registry.LOAD_ERRORS == [], registry.LOAD_ERRORS
    finally:
        sys.path.remove(str(TMP.parent))
        registry.reset()
        registry.TASKS.update(saved)
        shutil.rmtree(TMP, ignore_errors=True)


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
            except Exception as e:                      # noqa: BLE001
                failed += 1
                print(f"ERROR {name}\n  {type(e).__name__}: {e}")
    print(f"\n{failed} failed")
    sys.exit(1 if failed else 0)
