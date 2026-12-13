# -*- coding: utf-8 -*-
"""夹具 · 出结论步：产物写进 outputs/，由框架按 flow.yaml 的声明登记。"""

from __future__ import annotations

import pathlib


def run(io, env) -> dict:
    verdict = io.get("verdict") or {}
    out = io.outputs_dir() / "report.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(f"score={verdict.get('score')}\n", encoding="utf-8")
    return {"report": {"score": verdict.get("score"), "file": out.name}}


TEARDOWNS: list = []      # 测试用：teardown 被调了几次、带着什么


def cleanup(env) -> None:
    """整条流程跑完（含失败与中止）必调一次的收尾。真实任务里这里是关子进程句柄。"""
    TEARDOWNS.append(getattr(ctx, "workdir", "?"))
