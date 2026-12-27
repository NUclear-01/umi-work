# -*- coding: utf-8 -*-
"""agent 步的每轮指令：每次调用模型前重算一次（episode 之间也是）。

`data` 是当前运行态（按这一步的 `sees` 挑过），所以指令可以带上"这一轮最新的事实"。
这就是 `needs` 与 `sees` 要分开的原因：`needs` 管"这步吃什么才跑得动"，
`sees` 管"模型该看见什么"（见 `task/docs/02-task-authoring.md` §3）。
"""

from __future__ import annotations

from framework.api import load_sibling

# 满分只有一个真源：口径住在 _shared/rule.py，这里只引用（写死一个数就是第二份真值）
PEAK_VALUE = load_sibling(__file__, "../_shared/rule.py").PEAK_VALUE


def build(data: dict) -> str:
    target = data.get("target")
    v = data.get("verdict") or {}
    checks = data.get("checks") or 0
    lines = [f"目标：交出一个整数 x，让程序打的**得分 ≥ {target}**（满分 {PEAK_VALUE}）。",
             "峰在哪只有程序知道，所以别猜 —— 交一版看得分，再按方向挪。"]
    if v:
        # 这一行就是"指令每轮按刚测出来的事实重建"：没有 refresh，模型第二轮还在凭
        # 第一轮自己写的草稿回忆"我刚才交的是几"。
        lines.append(f"目前最好的一版：x={v.get('x')} 得分 {v.get('得分')}｜{v.get('说明')}。")
    else:
        lines.append("还没有任何实测得分：先 try_x 交一版。")
    if checks:
        lines.append(f"（本轮之前已经刷新过 {checks} 次事实。）")
    lines.append("注意：read_rules 只算读资料，不算交卷；改一版就 try_x 复测一次，"
                 "最后按契约字段交出 x。")
    return "\n".join(lines)
