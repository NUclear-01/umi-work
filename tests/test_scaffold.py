# -*- coding: utf-8 -*-
"""脚手架本身的自检：`devtools/new_task.py` 生成的东西必须"开箱能跑"。

生成 → 解析 → 跑冒烟 → **删干净**（不留注册项，免得污染前端任务列表）。
"""

from __future__ import annotations

import pathlib
import shutil
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "devtools"))

import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location("new_task", ROOT / "devtools" / "new_task.py")
new_task = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(new_task)

TID = "sbx_scaffold_probe"
PKG = ROOT / "tasks" / TID
TEST_FILE = ROOT / "tests" / f"test_{TID}.py"


def _cleanup() -> None:
    shutil.rmtree(PKG, ignore_errors=True)
    TEST_FILE.unlink(missing_ok=True)


def test_scaffold_generates_a_runnable_task():
    _cleanup()
    try:
        pkg = new_task.scaffold(TID, "脚手架探针", "自检用", ["read", "judge", "report"],
                                agent="judge")
        assert pkg == PKG

        # 注册声明 / 流程 / 三个步骤文件夹都在（**没有 Python 入口**：注册只靠 task.yaml）
        assert (PKG / "task.yaml").is_file()
        assert not (PKG / f"{TID}_main.py").exists(), "纯声明式任务不该有 Python 入口"
        flow = PKG / "flow"
        assert (flow / "flow.yaml").is_file()
        for folder in ("1_read", "2_judge", "3_report"):
            assert (flow / folder).is_dir(), folder

        # code 步有 step.py；agent 步有那一套（没有 step.py）
        assert (flow / "1_read" / "step.py").is_file()
        assert not (flow / "2_judge" / "step.py").exists()
        for name in ("contract.py", "prompt.py", "instruction.py", "refresh.py",
                     "skill/manual.md", "tool/tools.py"):
            assert (flow / "2_judge" / name).is_file(), name
        assert (flow / "_shared" / "rule.py").is_file(), \
            "口径要有一份真值：刷新钩子与工具共用同一条算式，抄两遍早晚漂"

        # 最后一步行产物声明
        yaml_text = (flow / "flow.yaml").read_text(encoding="utf-8")
        assert "deliverables:" in yaml_text and f"{TID}_report.txt" in yaml_text
        assert "type: agent" in yaml_text and "contract: 2_judge/contract.py:RECORD" in yaml_text

        # **迭代三件套必须开箱就有**。只写 `episodes` 而没有 `refresh`，按 docs/09 规则 1
        # 就是"拿同一份上下文重问几遍"。这一度正是模板缺的东西 —— 框架最核心的预设范式，
        # 偏偏缺席于"新任务拿到的第一份代码"里，照抄的人不会知道自己少配了什么。
        for decl in ("refresh: 2_judge/refresh.py:refresh",
                     "stop_when: 2_judge/refresh.py:stop",
                     "refresh_every: round",
                     "progress: [try_candidate]",
                     "nudge_after: 1"):
            assert decl in yaml_text, f"脚手架没写出这一行：{decl}"

        # 冒烟测试也生成了，而且据此能跑
        assert TEST_FILE.is_file()
        rc = __import__("subprocess").run([sys.executable, "-X", "utf8", str(TEST_FILE)],
                                          capture_output=True, text=True, encoding="utf-8")
        assert rc.returncode == 0, (rc.stdout or "") + (rc.stderr or "")
        assert "PASS test_task_is_registered" in (rc.stdout or ""), rc.stdout
        assert "PASS test_chain_runs_with_a_fake_model" in (rc.stdout or ""), rc.stdout
    finally:
        _cleanup()


def test_scaffold_refuses_to_overwrite_without_force():
    _cleanup()
    try:
        new_task.scaffold(TID, "脚手架探针", "", ["read", "report"])
        try:
            new_task.scaffold(TID, "脚手架探针", "", ["read", "report"])
        except SystemExit as e:
            assert "已存在" in str(e), e
            return
        raise AssertionError("目录已存在时应当拒绝（除非 --force）")
    finally:
        _cleanup()


def test_scaffold_validates_agent_name():
    _cleanup()
    try:
        try:
            new_task.scaffold(TID, "x", "", ["read", "report"], agent="nope")
        except SystemExit as e:
            assert "--agent" in str(e), e
            return
        raise AssertionError("--agent 写了不存在的步骤名时应当报错")
    finally:
        _cleanup()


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