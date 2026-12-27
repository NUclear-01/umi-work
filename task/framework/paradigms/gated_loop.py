# -*- coding: utf-8 -*-
"""gated-loop 范式：判别门控迭代（verifier + stop，episodes >= 2）。

模型出方案 -> 轮次边界调 verifier 刷新事实 -> stop 为真即收束 ->
若配置了 `deliver` 槽位则在干净通过时由框架调用一次。

`deliver` 返回 `{"error": ...}` 表示交付前提未齐，不是成果：人环门内由 agent.py 把错误
原话交给下一轮模型补齐；没有门的干净收束路径无人可交，步骤如实失败（绝不并账）。
"""

from __future__ import annotations

from .agent import AgentParadigm, run_agent_step, stop_callable
from .base import StepFailed


def _say(io, text: str, kind: str = "round") -> None:
    try:
        io.progress(text, kind)
    except Exception:                        # noqa: BLE001
        pass


class GatedLoopParadigm(AgentParadigm):
    name = "gated-loop"
    executor = "llm"
    requires = ("refresh", "stop_when")

    def validate(self, step):
        problems = super().validate(step)
        episodes = int(getattr(getattr(step, "agent", None), "episodes", 1) or 1)
        if episodes < 2:
            problems.append(
                f"范式 gated-loop 的步骤「{step.name}」只跑 {episodes} 轮："
                "判别器没有第二次机会，请给 budget.episodes >= 2")
        return problems

    def run(self, step, io):
        flow = io._workflow
        env = getattr(flow, "env", None)
        base_dir = getattr(flow, "base_dir", "") or ""
        hstate: dict = {}
        values = run_agent_step(step, io, hstate=hstate) or {}
        delivered = bool(hstate.get("delivered"))
        clean = self._clean(step, io, env, base_dir)
        if clean and not delivered:
            fn = step.resolve_deliver(base_dir)
            if callable(fn):
                out = fn(io, env)
                if isinstance(out, dict) and out.get("error"):
                    # 交付门明确报"前提未齐"：这不是成果，绝不能并账。走到这条路径说明
                    # 没有人环门可交（门内由 agent.py 把错误原话交给模型），只能如实失败。
                    raise StepFailed(f"「{step.name}」交付未就绪：{out['error']}")
                if isinstance(out, dict):
                    values.update(out)
                delivered = True
        if not values and not delivered and not hstate.get("accepted"):
            if clean:
                _say(io, f"ℹ️ 「{step.name}」判别已通过，没有新方案要交 —— 带着现有事实过关")
            else:
                raise StepFailed(f"「{step.name}」这个模型步骤没交出任何字段"
                                 "（上面那条 ⚠️ 写了原因；通常是对不上契约字段名）")
        if step.agent.writes:
            return {step.agent.writes: values} if values else {}
        return values

    @staticmethod
    def _clean(step, io, env, base_dir="") -> bool:
        try:
            fn = stop_callable(step.agent, base_dir)
        except Exception:                    # noqa: BLE001
            return False
        if not callable(fn):
            return False
        try:
            return bool(fn(io, env))
        except Exception as e:                # noqa: BLE001 判据坏了按未通过，但必须说出来
            _say(io, f"⚠️ 「{step.name}」停止判据 stop 抛异常（{type(e).__name__}: {e}），"
                     f"按未满足处理：本次不做干净收束交付", "problem")
            return False
