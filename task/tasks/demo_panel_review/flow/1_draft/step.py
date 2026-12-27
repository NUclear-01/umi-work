# -*- coding: utf-8 -*-
"""第 1 步 · 出初稿（code 步）。

初稿**由程序给**，不由模型给：collab 步要演的是"多角色把一版改到收敛"，
所以起点必须确定、可复现。真实任务里这里通常是"上一版归档的方案"或"规则拼出的候选"。

故意给一版**合规但不是最优**的顺序：硬约束全过（能放行）、换乘代价偏高（质量分低）——
这样评审团既有东西可挑，闸门也能演出"改进 / 无改进"两种走向。
"""

from __future__ import annotations

from framework.api import load_sibling

_plan = load_sibling(__file__, "../_shared/plan.py")


def run(io, env) -> dict:
    order = ["码头", "泵站", "变电"]            # 合规，但走了那条 30 小时的远路
    draft = {"顺序": order, "为什么": "沿用值班表原序（未考虑换乘代价）",
             "代价": _plan.trip_cost(order), "漏站": _plan.hard_problems(order)}
    io.progress(f"初稿：{'→'.join(order)}，换乘代价 {draft['代价']} 小时", "step")
    return {"draft": draft}
