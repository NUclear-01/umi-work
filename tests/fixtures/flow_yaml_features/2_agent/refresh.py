# -*- coding: utf-8 -*-
"""夹具 · 轮次刷新钩子（flow.yaml 的 `refresh:` 指这里）。

`refresh(io, h, ctx=…) -> dict`：每个模型轮次开始前调一次，返回的键并进运行态，
于是下一轮的 `sees` / `instruction` 看到的是**新事实**，而不是第一轮的旧结论。

这就是"agent 步自己迭代"的落点：以前任务只能在 code 步里手写 for 循环，
因为框架没有地方让它"每轮重新算一遍该给模型看的东西"。
"""

from __future__ import annotations

CALLS: list = []          # 测试用：被调了几轮


def refresh(io, env) -> dict:
    CALLS.append(len(io.raw()))
    return {"note_text": f"第 {len(CALLS)} 次刷新后的事实"}


def note(io, env, before: dict, after: dict) -> str:
    """事实卡的措辞出口（与 `refresh` 同文件 ⇒ 框架自动发现，不是 yaml 键）。

    框架只会按键名比差异；"该说什么话"是任务/领域的事。见 `framework/kernel/agent.py`
    的 `_round_refresher`。
    """
    return f"⚡ 夹具事实卡｜{after.get('note_text')}"


def reset() -> None:
    CALLS.clear()
