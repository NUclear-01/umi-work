# -*- coding: utf-8 -*-
"""`gated-loop` 的判别器：轮次边界实测当前方案，把 `verdict` 与刷新次数写回总线。"""

from __future__ import annotations

from framework.api import load_sibling

_rule = load_sibling(__file__, "../_shared/rule.py")
measure = _rule.measure


def verify(io, env) -> dict:
    """实测最近交卷（`decision`）或最近一次试算（`last_trial`），返回并入总线的事实。"""
    data = io.raw()
    target = int(data.get("target") or 0)
    decision = data.get("decision") or {}
    trial = data.get("last_trial") or {}
    out = {"checks": int(data.get("checks") or 0) + 1}
    if decision.get("x") is not None:
        out["verdict"] = measure(decision["x"], target)
    elif trial.get("x") is not None:
        out["verdict"] = measure(trial["x"], target)
    else:
        out["verdict"] = data.get("verdict") or {}
    return out


def note(io, env, before: dict, after: dict) -> str:
    """`with.refresh_every: round` 时插在对话里的事实更新措辞。"""
    v = (after or {}).get("verdict") or {}
    if not v:
        return "⚡ 事实更新｜还没有任何实测得分：先用 try_x 交一版"
    old = ((before or {}).get("verdict") or {}).get("得分")
    delta = ("" if old is None else
             f"（上一版 {old}，{'↑' if v['得分'] > old else '↓' if v['得分'] < old else '＝'}）")
    return (f"⚡ 事实更新｜x={v.get('x')} 得分 {v.get('得分')}{delta}"
            f"｜目标 {v.get('目标')}｜{v.get('说明')}")
