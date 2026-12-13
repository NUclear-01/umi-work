# -*- coding: utf-8 -*-
"""确定性闸门（`collab.gate` / `collab.stop`）。

`gate(payload) -> 分数卡`：**每轮对这一轮的产出判一次**。框架拿它做三件事：

    排名 (hard_ok, quality, -违规条数)  ⇒ 谁最好
    与上一版比有没有改进                ⇒ 连续 N 轮无改进就停
    卡片喂回下一轮                      ⇒ 模型照事实改，不照感觉改

两条纪律：

1. **分数只在这里算**。两位评审的"通过/意见"进 transcript 供主笔参考，
   但它们**不参与排名** —— 一旦让模型给分，"收敛"就变成模型的自述。
2. **硬约束与质量问题分开**。漏站/重复是硬约束（不能放行）；代价高是质量问题
   （可以放行，只是分低）。混在一起会让排名自相矛盾。
"""

from __future__ import annotations

from framework.api import ScoreCard, load_sibling

_plan = load_sibling(__file__, "../_shared/plan.py")

GOOD_ENOUGH = 85          # 到了这条线就停机收工（质量分口径见 score）


def score(payload) -> ScoreCard:
    order = list((payload or {}).get("顺序") or [])
    bad = _plan.hard_problems(order)
    cost = _plan.trip_cost(order)
    quality = max(0, 100 - cost)                 # 代价 10 小时 ⇒ 90 分；走远路直接掉下来
    return ScoreCard(
        hard_ok=not bad, quality=float(quality), hard_violations=bad,
        metrics={"换乘代价": cost, "站数": len(order)})


def stop(state) -> str:
    """自定义停机判据：够好就早停，别把 `rounds` 预算烧完。

    返回**非空字符串**就是停机理由（框架记进 `panel["stop_reason"]`）。
    返回空串 = 继续下一轮。没给这个钩子时，框架自己按
    `rounds` 用尽 / `max_no_improvement` 连续无改进来停。
    """
    best = (state or {}).get("best_card")
    if best is not None and getattr(best, "hard_ok", False) \
            and float(getattr(best, "quality", 0)) >= GOOD_ENOUGH:
        return "good_enough"
    return ""
