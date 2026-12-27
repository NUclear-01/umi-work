# -*- coding: utf-8 -*-
"""第 5 步 · 出交付（code 步：**`io.collect_products` + 两种产物声明**）。

产物的名单**只有一处**：`steps.yaml` 的 `deliverables`。这一步因此不写任何文件名常量，
只把人交回来的改动算成最终结果、写进工作目录，然后一句 `io.collect_products(wd)`：

    按声明逐个：在不在？→ 拷进 outputs/ + 登记（label 取声明）；不在 → 播一条 ⚠️

为什么要这颗门面而不是自己写拷贝循环：仓库里这段样板出现过四份，其中两份还把名单
在 Python 里又抄了一遍 —— 两处真值早晚漂。加一张图只改 yaml 才是想要的行为。

`draft.csv` 是 optional：只有**未达标**那一版才写它。写了才 `collect_products` 收得到，
没写就什么都不发生（框架不替 optional 声明"变戏法"）。
"""

from __future__ import annotations

import pathlib

from framework.api import load_sibling

_rule = load_sibling(__file__, "../_shared/rule.py")


def run(io, env) -> dict:
    data = io.raw()
    alloc = dict(data.get("alloc") or {})
    rows = [dict(r) for r in (alloc.get("rows") or [])]
    total = int(data.get("total") or 0)
    min_share = int(data.get("min_share") or 0)
    change = dict(data.get("change") or {})
    rates = dict(data.get("rates") or {})

    reasons = []
    which, amount = int(change.get("which") or 0), int(change.get("amount") or 0)
    if which and 1 <= which <= len(rows):
        rows[which - 1]["amount"] = amount
        rows[which - 1]["人改过"] = True
        io.progress(f"按人的意见改了第 {which} 份 → {amount} 元", "human")
    elif which:
        reasons.append(f"人说的第 {which} 份不存在（只有 {len(rows)} 份），这一版没改")

    # 换算表：可选加工。没有 rates 就按原值走（第 2 步的 default 给的就是空表）
    if rates:
        for r in rows:
            r["amount"] = int(round(r["amount"] * float(rates.get(r["unit"], 1.0))))

    final = _rebalance(rows, total)
    if not _rule.check_total(final, total):
        reasons.append(f"加总 {sum(r['amount'] for r in final)} ≠ 总额 {total}")
    thin = [f"{r['unit']} 只分到 {r['amount']} < 下限 {min_share}"
            for r in final if r["amount"] < min_share]
    reasons += thin
    clean = not reasons

    wd = pathlib.Path(io.data_dir())
    wd.mkdir(parents=True, exist_ok=True)
    (wd / "alloc.csv").write_text(_csv(final), encoding="utf-8")
    (wd / "report.md").write_text(_report(final, total, reasons, clean, data), encoding="utf-8")
    if not clean:
        (wd / "draft.csv").write_text(_csv(final), encoding="utf-8")

    got = io.collect_products(wd)          # 名单只认 yaml，这里不写第二份
    io.progress(("可以交付：" if clean else "未达标（草稿已进右栏）：")
                + f" {len(final)} 份，加总 {sum(r['amount'] for r in final)}", "output")
    return {"delivered": got, "final": {"clean": clean, "rows": final, "reasons": reasons,
                                        "总合": sum(r["amount"] for r in final)}}


def _rebalance(rows: list, total: int) -> list:
    """把人改过的那份钉住，其余按权重把剩下的分完（加总必须等于 total）。"""
    pinned = [r for r in rows if r.get("人改过")]
    rest_at = [i for i, r in enumerate(rows) if not r.get("人改过")]
    left = int(total) - sum(int(r["amount"]) for r in pinned)
    if left < 0 or not rest_at:
        return rows                                    # 分超了：交给判据报 NG，不硬凑
    wsum = sum(float(rows[i].get("权重") or 0) for i in rest_at) or len(rest_at)
    raw = {i: left * (float(rows[i].get("权重") or 0) or 1.0) / wsum for i in rest_at}
    for i in rest_at:
        rows[i]["amount"] = int(raw[i])
    gap = left - sum(rows[i]["amount"] for i in rest_at)
    for i in sorted(rest_at, key=lambda k: raw[k] - int(raw[k]), reverse=True)[:max(0, gap)]:
        rows[i]["amount"] += 1
    return rows


def _csv(rows: list) -> str:
    lines = ["no,unit,weight,amount,pinned"]
    for i, r in enumerate(rows, 1):
        lines.append(f"{i},{r.get('unit')},{float(r.get('权重') or 0):g},"
                     f"{r.get('amount')},{1 if r.get('人改过') else 0}")
    return "\n".join(lines) + "\n"


def _report(rows: list, total: int, reasons: list, clean: bool, data: dict) -> str:
    lines = ["# 预算分配 · 交付说明", "",
             f"总额 {total} 元，{len(rows)} 份，加总 {sum(r['amount'] for r in rows)} 元。",
             f"结论：**{'可以交付' if clean else '未达标'}**", "",
             "| 序号 | 对象 | 金额 | 权重 | 人改过 |", "|---|---|---|---|---|"]
    for i, r in enumerate(rows, 1):
        lines.append(f"| {i} | {r.get('unit')} | {r.get('amount')} | "
                     f"{float(r.get('权重') or 0):g} | {'是' if r.get('人改过') else ''} |")
    if reasons:
        lines += ["", "## NG 明细", ""] + [f"- {x}" for x in reasons]
    note = str((data.get("change") or {}).get("note") or "").strip()
    if note:
        lines += ["", f"> 人的一句话结论：{note}"]
    return "\n".join(lines) + "\n"
