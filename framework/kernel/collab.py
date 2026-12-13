# framework/kernel/collab.py
"""多模型协作步骤的执行器：`CollabSpec` → 每轮每角色一次 `run_node` → 闸门 → 停机。

三个自由度（每个都要能单独成立）
----------------------------------

1. **角色数不设限**：N 个角色，每个角色自己的 system / tools / 提交字段；
2. **闸门可空**：没有确定性闸门的"纯 LLM 协作"（辩论、评审、多视角汇总）
       是合法用法，不该被 ConstraintSet 绑住；
3. **提交靠工具**：`Role.submit` 一给，框架就生成 `xxx_submit` 工具交给模型。
       模型必须真的调用它才算交出结果 —— prompt 铁律会漂，工具不会。

收敛语义（这几条不能改）
  · 第 1 轮是基线，不算"无改进"；
  · 排名 = (硬约束过没过, 质量分, -违规条数)；
  · 连续 max_no_improvement 轮无改进 → 停；最优已过硬约束记 `converged`，
    否则记 `no_improvement`（"到顶"与"哑火"必须可区分）；
  · 给了 `stop(state)` 就以它的返回值为停机理由。

闸门那张卡的形状定义在 `spec.ScoreCard`（任务侧 `from framework.api import ScoreCard`）。
本文件读它一律走 getattr 而不是 isinstance：真实任务的闸门通常回一个更富的对象，
名字对得上就认。
"""

from __future__ import annotations

import json

from ..llm_node import NodeSpec, ToolSpec, openai_tool_schema, run_node
from .facade import ctx_of, data_of
from .skills import skills_block

__all__ = ["run_collab_step"]


# ------------------------------------------------------------ 提交工具
def _field_schema(desc) -> dict:
    """submit 的字段声明：给 str 就是"字符串字段"的说明，给 dict 就当 openai schema 用。"""
    if isinstance(desc, dict):
        out = dict(desc)
        out.setdefault("type", "object")
        return out
    return {"type": "string", "description": str(desc or "")}


def _submit_tool(role) -> ToolSpec:
    props = {name: _field_schema(desc) for name, desc in (role.submit or {}).items()}

    def _fn(args, state):
        for k, v in (args or {}).items():
            if k in (role.submit or {}):
                state[k] = v
        missing = [k for k in (role.submit or {}) if k not in state]
        if missing:
            return json.dumps({"ok": False, "missing": missing,
                               "error": "这些字段必须一起提交：" + "、".join(missing)},
                              ensure_ascii=False)
        return json.dumps({"ok": True}, ensure_ascii=False)

    desc = (f"提交你的结果（{role.name}）。字段：" + "、".join(role.submit or {})
            + "。这是唯一的提交出口：只回正文等于没有交出结果。")
    return ToolSpec(name=role.tool_name(), description=desc,
                    parameters=openai_tool_schema(props, list(props)), fn=_fn)


def _role_node(role, task_dir) -> NodeSpec:
    system = role.render_system({})
    names = list(role.skills or ())
    if names:
        block, _ = skills_block(names, task_dir)
        system += block
    if callable(role.tools):
        tools = list(role.tools({}) or ())
    else:
        tools = list(role.tools or ())
    if role.submit:
        tools = tools + [_submit_tool(role)]
    return NodeSpec(
        name=role.name,
        system=system,
        record=None,
        tools=tools or None,
        temperature=role.temperature,
        max_tokens=role.max_tokens,
        scope=role.scope,
        max_rounds=role.max_rounds,
        max_attempts=2,
        emit_tools=True,
    )


# ------------------------------------------------------------ 提示词
def _json(obj, limit=3000) -> str:
    try:
        text = json.dumps(obj, ensure_ascii=False, default=str)
    except Exception:                        # pragma: no cover
        text = str(obj)
    return text if len(text) <= limit else text[:limit] + "…"


def _default_instruction(spec, role, rnd, history, payload, card, brief=None) -> str:
    lines = []
    if spec.goal:
        lines.append(f"目标：{spec.goal}")
    if brief:
        lines.append("本步输入（只读）：" + _json(brief, 2000))
    if payload is not None:
        lines.append(f"当前产出（{spec.producer().name}）：{_json(payload)}")
    if card is not None:
        try:
            lines.append("确定性闸门给出的事实：\n" + card.render())
        except Exception:                    # 卡片形状不定：退回 repr
            lines.append("确定性闸门给出的事实：\n" + str(card))
    for item in history[-3:]:
        who = item.get("role", "")
        body = item.get("submit") or item.get("message") or ""
        lines.append(f"{who} 本轮说：{_json(body, 1200)}")
    lines.append(f"你是「{role.name}」，第 {rnd}/{spec.rounds} 轮。")
    if role.submit:
        lines.append("用 " + role.tool_name() + " 提交：" + "、".join(role.submit or {})
                     + "。不要只回正文。")
    else:
        lines.append("给出你的判断与理由（正文即可，不必调用工具）。")
    return "\n".join(lines)


def _rank(card):
    if card is None:
        return (0, 0.0, 0)
    hard_ok = bool(getattr(card, "hard_ok", True))
    quality = getattr(card, "quality", None)
    try:
        quality = float(quality) if quality is not None else 0.0
    except (TypeError, ValueError):
        quality = 0.0
    bad = getattr(card, "hard_violations", None) or getattr(card, "violations", None) or []
    return (1 if hard_ok else 0, quality, -len(bad))


# ------------------------------------------------------------ 主循环
def run_collab_step(step, io):
    """跑一个多模型协作步骤。返回一整个结果 dict（引擎把它放在 step.writes 或步骤名下）。"""
    spec = step.collab
    ctx = ctx_of(io)
    roles = list(spec.roles)
    producer = spec.producer()
    nodes = {r.name: _role_node(r, io.task_dir()) for r in roles}
    # 这一步声明过的输入照例递给模型 —— 否则模型看不到上游产出，只会凭空猜
    brief = None
    try:
        from .agent import sanitize_state
        brief = sanitize_state(data_of(io).raw(), step.needs or None)
    except Exception:                        # pragma: no cover - 沙箱/假 ctx
        brief = None

    transcript = []
    payloads = []
    cards = []
    payload = None
    card = None
    best = None
    best_card = None
    best_rank = None
    no_improvement = 0
    stop_reason = ""
    rounds_done = 0

    for rnd in range(1, max(1, int(spec.rounds)) + 1):
        ctx.check_stopped()
        rounds_done = rnd
        ctx.progress(f"「{step.name}」第 {rnd}/{spec.rounds} 轮："
                     + " → ".join(r.name for r in roles), "round")
        round_submits = {}
        for role in roles:
            ctx.check_stopped()
            if callable(spec.instruction):
                bundle = {"role": role, "role_name": role.name, "round": rnd,
                          "transcript": transcript, "payload": payload, "card": card,
                          "data": brief, "step": step}
                instr = str(spec.instruction(bundle) or "")
            else:
                instr = _default_instruction(spec, role, rnd, transcript, payload, card,
                                             brief)
            try:
                res = run_node(nodes[role.name], instruction=instr,
                               base_state={}, ctx=ctx)
            except Exception as e:           # LLMUnavailable / TaskStopped 要真冒上去
                if type(e).__name__ in ("TaskStopped", "LLMUnavailable"):
                    raise
                ctx.progress(f"⚠️ 「{role.name}」这一轮没跑通：{type(e).__name__}: {e}", "problem")
                res = None
            submit = {}
            message = ""
            if res is not None:
                submit = res.values if isinstance(res.values, dict) else {}
                message = str(res.message or "")
            round_submits[role.name] = submit
            transcript.append({
                "round": rnd, "role": role.name, "submit": submit,
                "message": message, "ok": bool(res is not None and res.ok),
            })
            if role.name == producer.name:
                payload = submit or None
                if submit:
                    payloads.append(submit)
                    ctx.progress(f"🧩 「{role.name}」交出：" + "、".join(list(submit)) , "round")
            else:
                body = submit or message
                if body:
                    ctx.progress(f"⚖️ 「{role.name}」：{_json(body, 400)}", "round")

        # ---- 闸门（可空）：判这一轮的产出
        if spec.gate is not None and payload is not None:
            try:
                card = spec.gate(payload)
                cards.append(card)
            except Exception as e:           # 闸门坏了不许弄死主循环
                ctx.progress(f"⚠️ 闸门评分失败（按无分处理）：{type(e).__name__}: {e}", "problem")
                card = None
            if card is not None:
                rank = _rank(card)
                if best_rank is None or rank > best_rank:
                    best, best_card, best_rank = payload, card, rank
                    no_improvement = 0
                else:
                    no_improvement += 1
                ctx.progress(f"🧮 闸门：{'硬约束全过' if _rank(card)[0] else '硬约束未过'}"
                             + _metrics_note(card), "round")
                if no_improvement >= max(1, int(spec.max_no_improvement)):
                    stop_reason = _stop_reason(best_card, no_improvement)
                    break
        elif payload is not None and best is None:
            best = payload

        # ---- 自定义停机
        if callable(spec.stop):
            state = {"round": rnd, "payload": payload, "card": card,
                     "best": best, "best_card": best_card,
                     "no_improvement": no_improvement, "transcript": transcript}
            try:
                why = spec.stop(state)
            except Exception as e:           # pragma: no cover
                ctx.progress(f"⚠️ 自定义停机判据出错：{type(e).__name__}: {e}", "problem")
                why = ""
            if why:
                stop_reason = str(why)
                break

    if not stop_reason:
        stop_reason = "rounds_exhausted" if rounds_done >= int(spec.rounds) else "stopped_early"

    out = {
        "rounds": rounds_done,
        "stop_reason": stop_reason,
        "best": best if best is not None else payload,
        "best_card": best_card,
        "payloads": payloads,
        "cards": cards,
        "transcript": transcript,
    }
    ctx.progress(f"🏁 「{step.name}」收尾：{stop_reason}，共 {rounds_done} 轮"
                 + (f"，最优{'硬约束全过' if _rank(best_card)[0] else '仍未过硬约束'}"
                    if best_card is not None else ""), "round")
    return out


def _metrics_note(card):
    metrics = getattr(card, "metrics", None) or {}
    if not metrics:
        return ""
    try:
        return "｜" + "、".join(f"{k}={v}" for k, v in list(metrics.items())[:4])
    except Exception:                        # pragma: no cover
        return ""


def _stop_reason(best_card, rounds_without_progress) -> str:
    hard_ok = best_card is not None and bool(getattr(best_card, "hard_ok", False))
    if hard_ok:
        return "converged"
    return f"no_improvement({rounds_without_progress})"