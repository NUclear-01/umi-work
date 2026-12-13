# -*- coding: utf-8 -*-
"""第 3 步 · 按**变体口径**放行（code 步）。

`task.yaml` 的 `variants` 到这里才落地。框架做的事：

    每个变体一条注册条目（id = `<本体>_<键>`、独立 workdir、`tool_dir` 指向口径目录）
    运行时把 variant / tool_dir 绑到 ctx，再由 `build_base` 放进 `EnvBase`

所以步骤代码只问两件事，**不写死任何变体名**：

    env.variant     这次是哪一口径（"" = 本体）
    env.tool_dir    这一口径的目录（None = 本体，用 `_DEFAULT`）

同一份评审结果，严口径不放行、松口径放行 —— 这就是 variants 的用法：
**流程一份，口径各一份**，而不是复制两个几乎一样的任务包（那两个真值必然漂）。
"""

from __future__ import annotations

import importlib.util
import pathlib

from framework.api import load_sibling

_plan = load_sibling(__file__, "../_shared/plan.py")

_DEFAULT = {"label": "默认口径（没选变体）", "min_quality": 70, "require_all_hard": True}


def run(io, env) -> dict:
    panel = dict(io.get("panel") or {})
    best = dict(panel.get("best") or {})
    card = panel.get("best_card")
    order = list(best.get("顺序") or [])
    cost = _plan.trip_cost(order)
    bad = _plan.hard_problems(order)

    rule = _load_rule(env)
    quality = float(getattr(card, "quality", max(0, 100 - cost)) or 0)
    hard_ok = bool(getattr(card, "hard_ok", not bad))
    reasons = []
    if rule["require_all_hard"] and bad:
        reasons += bad
    if quality < float(rule["min_quality"]):
        reasons.append(f"质量分 {quality:g} < 门槛 {rule['min_quality']}")
    ok = not reasons

    text = _report(order, cost, quality, hard_ok, ok, reasons, panel, rule, env)
    outputs = pathlib.Path(io.outputs_dir())
    outputs.mkdir(parents=True, exist_ok=True)
    (outputs / "review.md").write_text(text, encoding="utf-8")
    io.deliver("review.md")
    io.progress(f"按「{rule['label']}」判定：{'放行' if ok else '不放行'}"
                + ("" if ok else " —— " + "；".join(reasons)), "output")
    return {"publish": {"ok": ok, "rule": rule["label"], "variant": getattr(env, "variant", ""),
                        "顺序": order, "换乘代价": cost, "质量分": quality, "reasons": reasons}}


def _load_rule(env) -> dict:
    """从 `env.tool_dir` 载这一口径的 `rule.py`；没有就用 `_DEFAULT`。"""
    tool_dir = getattr(env, "tool_dir", None)
    if not tool_dir:
        return dict(_DEFAULT)
    fp = pathlib.Path(str(tool_dir)) / "rule.py"
    if not fp.is_file():
        # 变体声明了目录却没有 rule.py：宁可响亮地报错，也不要静默回落到默认口径
        # （"选了严口径、跑的却是默认值"是最难查的那类错）
        raise FileNotFoundError(f"变体口径目录缺 {fp}（task.yaml 的 variants.tool_dir 指到这里）")
    spec = importlib.util.spec_from_file_location("variant_rule", str(fp))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return dict(mod.PUBLISH)


def _report(order, cost, quality, hard_ok, ok, reasons, panel, rule, env) -> str:
    lines = ["# 巡检顺序评审报告", "",
             f"变体：**{rule['label']}**（variant={getattr(env, 'variant', '') or '（本体）'}）",
             f"最终顺序：{'→'.join(order) or '（空）'}，换乘代价 {cost} 小时，质量分 {quality:g}，"
             f"硬约束{'全过' if hard_ok else '未过'}。",
             f"结论：**{'放行' if ok else '不放行'}**", "",
             f"评审轮次：{panel.get('rounds')}，停机理由：`{panel.get('stop_reason')}`", "",
             "## 各轮提交", ""]
    for t in panel.get("transcript") or []:
        body = t.get("submit") or t.get("message") or ""
        lines.append(f"- 第 {t.get('round')} 轮 {t.get('role')}：{body}")
    if reasons:
        lines += ["", "## 不放行的原因", ""] + [f"- {x}" for x in reasons]
    return "\n".join(lines) + "\n"
