# -*- coding: utf-8 -*-
"""agent 步的**刷新钩子**（`flow.yaml` 的 `refresh:` / `stop_when:` 指这里）。

这一步演示的是这套框架最值钱、也最容易被抄漏的那件事：**声明式迭代**。
只写 `model.episodes: 3` 而没有 `refresh`，等于"拿同一份上下文重问三遍"（docs/09 规则 1）
—— 模型每轮看到的还是第一轮的旧话。三个钩子各管一段，全部由框架在**轮次边界**调用
（任务代码里因此不需要写一个 `for`）：

    refresh(io, env) -> dict       每个 episode 开始前把新事实算回运行态（返回值并进数据）
    note(io, env, before, after)   `refresh_every: round` 时，每次工具往返之后往对话里
                                   插一条"这之间变了什么"（与 refresh 同文件 ⇒ 自动发现）
    stop(io, env) -> bool          确定性判据：达标就收手，不等模型自己决定何时停

真实任务里"新事实"通常来自一次外部计算（子进程跑一遍校核，见 docs/15-task-abi.md）；
这里用一条纯算术当替身，好让示例不装任何 CAD 也能跑通。
"""

from __future__ import annotations

from framework.api import load_sibling      # 按路径载兄弟模块（门面，见 docs/15）

_rule = load_sibling(__file__, "../_shared/rule.py")
measure = _rule.measure                     # 口径的唯一真值（见那个文件的说明）


def refresh(io, env) -> dict:
    """把模型上一轮交出的 `decision` 量一遍，写成下一轮看得见的 `verdict`。

    没有这一步，模型第 2 轮只能凭第 1 轮自己写的草稿回忆"我刚才交的是几、几分"。
    `checks` 顺手记一笔账：界面上"刷了几次"与"模型空转几轮"是两个人要看的数。
    """
    data = io.raw()
    target = int(data.get("target") or 0)
    decision = data.get("decision") or {}
    out = {"checks": int(data.get("checks") or 0) + 1}
    if decision.get("x") is not None:
        out["verdict"] = measure(decision["x"], target)
    else:
        out.setdefault("verdict", data.get("verdict") or {})
    return out


def note(io, env, before: dict, after: dict) -> str:
    """事实卡的措辞。框架只会写 `verdict：{…}`，说人话是任务自己的事。

    `before` / `after` 是**同一份运行态的刷新前后**（原始形状，不是压成字符串那份），
    所以能直接读 `["verdict"]["得分"]`。别改它们 —— 写运行态是 `refresh` 的事。
    """
    v = (after or {}).get("verdict") or {}
    if not v:
        return "⚡ 事实更新｜还没有任何实测得分：先用 try_x 交一版"
    old = ((before or {}).get("verdict") or {}).get("得分")
    delta = "" if old is None else f"（上一版 {old}，{'↑' if v['得分'] > old else '↓' if v['得分'] < old else '＝'}）"
    return (f"⚡ 事实更新｜x={v.get('x')} 得分 {v.get('得分')}{delta}"
            f"｜目标 {v.get('目标')}｜{v.get('说明')}")


def stop(io, env) -> bool:
    """达标就收：判据是**算出来的**，不信模型自述"我觉得可以了"。

    框架在两处问它：一次模型调用收束之后（还要不要开下一个 episode）、
    以及每个 episode 开始之前（refresh 刚把新事实算出来 —— 已经办完就别再花钱问模型）。
    """
    return bool(((io.raw().get("verdict") or {}).get("clean")))
