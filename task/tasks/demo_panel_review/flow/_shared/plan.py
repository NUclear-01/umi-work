# -*- coding: utf-8 -*-
"""评审对象的口径（**唯一真值**）：三站巡检顺序的代价与硬约束。

真实任务的对应物是 `tasks/<id>/domain/`：判据与代价都是纯函数，能单测。
闸门（`2_panel/gate.py`）、初稿（`1_draft`）、放行（`3_publish`）都用这一份。
"""

from __future__ import annotations

STATIONS = ("泵站", "变电", "码头")

# 两站之间的换乘代价（小时）。对称表，故意留一条远路（泵站↔码头）让"顺序"有意义。
LEG_COST = {("泵站", "变电"): 6, ("变电", "码头"): 4, ("泵站", "码头"): 30}
MISSING_LEG = 100            # 表里没有这一段 ⇒ 按远路罚（不猜、不静默给小分）


def leg(a: str, b: str) -> int:
    for key in ((a, b), (b, a)):
        if key in LEG_COST:
            return LEG_COST[key]
    return MISSING_LEG


def trip_cost(order) -> int:
    order = list(order or [])
    return sum(leg(order[i], order[i + 1]) for i in range(len(order) - 1))


def hard_problems(order) -> list:
    """硬约束：非空、不重复、覆盖全部站点。

    只把**不能放行**的算硬约束；"代价高"是质量问题，走质量分，不走违规条数。
    这条分工决定了排名里 (硬约束, 质量分, 违规条数) 的次序不会互相打架。
    """
    order = list(order or [])
    out = []
    if not order:
        out.append("没给出顺序")
    if len(order) != len(set(order)):
        out.append("站点重复")
    missing = [s for s in STATIONS if s not in order]
    if missing:
        out.append("漏站：" + "、".join(missing))
    extra = [s for s in order if s not in STATIONS]
    if extra:
        out.append("不认识的站点：" + "、".join(extra))
    return out


def best_order() -> list:
    """穷举出来的最优顺序（测试与"基线"用它，模型不需要知道）。"""
    from itertools import permutations
    return min(permutations(STATIONS), key=trip_cost)
