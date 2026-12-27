# -*- coding: utf-8 -*-
"""每轮指令：把**当前那份分配表**摆在人话前面。

这一步的 `sees` 点名叫了 `alloc / total / min_share`，所以 `data` 里有它们；
指令每轮重建（框架负责），任务只管"这一轮该让他看见什么"。
"""

from __future__ import annotations


def build(data: dict) -> str:
    alloc = data.get("alloc") or {}
    rows = alloc.get("rows") or []
    lines = [f"总额 {data.get('total')}，每份下限 {data.get('min_share')}。", "当前分配表（序号从 1 起）："]
    for i, r in enumerate(rows, 1):
        lines.append(f"  {i}. {r['unit']}：{r['amount']} 元（权重 {r.get('权重'):g}）")
    if not alloc.get("clean"):
        lines.append("程序判它**不合格**：" + "；".join(alloc.get("reasons") or []))
    lines.append("先 ask_human 听人说；要改就问清是哪一份、改成多少，然后 submit。"
                 "不改就 submit(which=0)。")
    return "\n".join(lines)
