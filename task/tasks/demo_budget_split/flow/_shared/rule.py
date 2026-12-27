# -*- coding: utf-8 -*-
"""这个示例的口径（**唯一真值**）：按权重分一笔钱，并判它合不合格。

住 `_shared/` 的原因与 `demo_hello_gate` 一样：数字开头的步骤目录不是合法包名，
第 3 步（外部脚本）、第 5 步（出报告）要用同一套算法，就只能有一份。

真实任务的对应物是 `tasks/<id>/domain/`：判据与决策做成**纯函数**，
不碰文件、不碰进程，所以能单测（见 `tests/test_example_budget_split.py`）。
"""

from __future__ import annotations


def allocate(total: int, weights: dict, min_share: int) -> dict:
    """按权重分配（最大余数法），保证 **加总正好等于 total**。

    为什么不用"每份各自四舍五入"：那样加总会比总额多 1 元或少 1 元，
    而"分完了的钱和对账单不一致"是这类任务最典型的静默错。
    所以这里把舍入余数按小数部分从大到小补给前几份，最后一条吸收误差。

    每份低于 `min_share` 就 **报不合格、不硬凑** —— 与真实判据同一条纪律：
    宁可给出 NG 明细，也不要交一份"看着分完了其实不成立"的方案。
    """
    units = [str(u) for u in (weights or {}) if float(weights[u]) > 0]
    if not units or int(total) <= 0:
        return {"clean": False, "rows": [], "总合": 0,
                "reasons": ["没有可分的对象（权重全为 0 或总额 ≤ 0）"]}
    wsum = sum(float(weights[u]) for u in units)
    raw = {u: int(total) * float(weights[u]) / wsum for u in units}
    rows_out = {u: int(raw[u]) for u in units}
    left = int(total) - sum(rows_out.values())
    for u in sorted(units, key=lambda k: raw[k] - int(raw[k]), reverse=True)[:max(0, left)]:
        rows_out[u] += 1

    rows = [{"unit": u, "amount": rows_out[u], "权重": float(weights[u])}
            for u in sorted(units, key=lambda k: -float(weights[k]))]
    thin = [f"{r['unit']} 只分到 {r['amount']} < 下限 {min_share}"
            for r in rows if r["amount"] < int(min_share)]
    return {"clean": not thin, "rows": rows, "总合": sum(r["amount"] for r in rows),
            "reasons": [f"低于每份下限：{'；'.join(thin)}"] if thin else []}


def to_csv(result: dict) -> str:
    """分配结果 → CSV 文本（外部脚本与报告共用一份口径）。"""
    lines = ["unit,weight,amount"]
    for r in result.get("rows") or []:
        lines.append(f"{r['unit']},{r['权重']:g},{r['amount']}")
    return "\n".join(lines) + "\n"


def check_total(rows: list, total: int) -> bool:
    """加总核对：交付前最后一道闸（对不上就不出交付文件）。"""
    return sum(int(r.get("amount") or 0) for r in rows or []) == int(total)
