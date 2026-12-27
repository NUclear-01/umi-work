# -*- coding: utf-8 -*-
"""collab 范式：多角色互馈（每轮每角色一次 run_node -> 闸门评分 -> 停机判据）。"""

from __future__ import annotations

import json

from ..llm.node import NodeSpec, ToolSpec, openai_tool_schema, run_node
from ..spec.model import _invoke_flexible
from ..spec.refs import resolve_callable
from ..spec.schema import SEES_ALL
from ..spec.skills import skills_block

from .base import Paradigm

__all__ = ["run_collab_step", "CollabParadigm"]


def _field_schema(desc) -> dict:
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


def _role_tools(role, view, base_dir, env, io):
    t = role.tools
    if isinstance(t, str) and t.strip():
        fn = resolve_callable(t, base_dir, what=f"角色「{role.name}」的工具表")
        return list(_invoke_flexible(fn, view, env, io) or [])
    if callable(t):
        return list(_invoke_flexible(t, view, env, io) or [])
    return list(t or [])


def _voice(role, task_dir, view, base_dir="", extra_dirs=(), env=None, io=None) -> tuple:
    system = str(role.render_system(view, base_dir=base_dir) or "")
    names = list(role.skills or ())
    if names:
        block, _ = skills_block(names, task_dir, base_dir=base_dir, extra_dirs=extra_dirs)
        if block:
            system += block
    tools = _role_tools(role, view, base_dir, env, io)
    if role.submit:
        tools = tools + [_submit_tool(role)]
    return system, (tools or None)


def _role_node(role, task_dir, view, base_dir="", extra_dirs=(), env=None, io=None) -> NodeSpec:
    system, tools = _voice(role, task_dir, view, base_dir, extra_dirs, env, io)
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


def _json(obj, limit=3000) -> str:
    try:
        text = json.dumps(obj, ensure_ascii=False, default=str)
    except Exception:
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
        except Exception:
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


def run_collab_step(step, io):
    spec = step.collab
    ctx = io._ctx
    bus = io._data
    flow = io._workflow
    base_dir = getattr(flow, "base_dir", "") or ""
    env = getattr(flow, "env", None)
    ports = getattr(ctx, "ports", None)
    extra_dirs = tuple(getattr(ports, "extra_skill_dirs", ()) or ())
    task_dir = io.task_dir()

    gate_fn = spec.gate
    if isinstance(gate_fn, str) and gate_fn.strip():
        gate_fn = resolve_callable(gate_fn, base_dir, what="collab.gate")
    stop_fn = spec.stop
    if isinstance(stop_fn, str) and stop_fn.strip():
        stop_fn = resolve_callable(stop_fn, base_dir, what="collab.stop")
    inst_fn = spec.instruction
    if isinstance(inst_fn, str) and inst_fn.strip():
        inst_fn = resolve_callable(inst_fn, base_dir, what="collab.instruction")

    roles = list(spec.roles)
    producer = spec.producer()
    keys = None if step.sees == (SEES_ALL,) else (step.sees or step.needs or None)

    def sees_view(d: dict) -> dict:
        return {k: d[k] for k in keys if k in d} if keys else dict(d or {})

    view: dict = {}
    brief = None
    try:
        from .agent import sanitize_state
        raw = bus.raw()
        view = sees_view(raw)
        brief = sanitize_state(raw, keys)
    except Exception:
        brief = None
    nodes = {r.name: _role_node(r, task_dir, view, base_dir, extra_dirs, env, io) for r in roles}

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
        try:
            view = sees_view(bus.raw())
        except Exception:
            pass
        for r in roles:
            nodes[r.name].system, nodes[r.name].tools = _voice(
                r, task_dir, view, base_dir, extra_dirs, env, io)
        ctx.progress(f"「{step.name}」第 {rnd}/{spec.rounds} 轮："
                     + " → ".join(r.name for r in roles), "round")
        for role in roles:
            ctx.check_stopped()
            if callable(inst_fn):
                bundle = {"role": role, "role_name": role.name, "round": rnd,
                          "transcript": transcript, "payload": payload, "card": card,
                          "data": brief, "step": step}
                instr = str(inst_fn(bundle) or "")
            else:
                instr = _default_instruction(spec, role, rnd, transcript, payload, card,
                                             brief)
            try:
                res = run_node(nodes[role.name], instruction=instr,
                               base_state={}, ctx=ctx)
            except Exception as e:
                if type(e).__name__ in ("TaskStopped", "LLMUnavailable"):
                    raise
                ctx.progress(f"⚠️ 「{role.name}」这一轮没跑通：{type(e).__name__}: {e}", "problem")
                res = None
            submit = {}
            message = ""
            if res is not None:
                submit = res.values if isinstance(res.values, dict) else {}
                message = str(res.message or "")
            transcript.append({
                "round": rnd, "role": role.name, "submit": submit,
                "message": message, "ok": bool(res is not None and res.ok),
            })
            if role.name == producer.name:
                payload = submit or None
                if submit:
                    payloads.append(submit)
                    ctx.progress(f"🧩 「{role.name}」交出：" + "、".join(list(submit)), "round")
            else:
                body = submit or message
                if body:
                    ctx.progress(f"⚖️ 「{role.name}」：{_json(body, 400)}", "round")

        if gate_fn is not None and payload is not None:
            try:
                card = gate_fn(payload)
                cards.append(card)
            except Exception as e:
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

        if callable(stop_fn):
            state = {"round": rnd, "payload": payload, "card": card,
                     "best": best, "best_card": best_card,
                     "no_improvement": no_improvement, "transcript": transcript}
            try:
                why = stop_fn(state)
            except Exception:
                ctx.progress("⚠️ 自定义停机判据出错，忽略本次停机", "problem")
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
    except Exception:
        return ""


def _stop_reason(best_card, rounds_without_progress) -> str:
    hard_ok = best_card is not None and bool(getattr(best_card, "hard_ok", False))
    if hard_ok:
        return "converged"
    return f"no_improvement({rounds_without_progress})"


class CollabParadigm(Paradigm):
    """多角色互馈。产出按 `collab.writes`（缺省用步骤名）并进数据总线。"""

    name = "collab"
    executor = "collab"

    def validate(self, step):
        problems = []
        collab = getattr(step, "collab", None)
        if collab is None or not getattr(collab, "roles", None):
            problems.append(f"范式 collab 的步骤「{step.name}」至少要有一个角色")
        return problems

    def run(self, step, io):
        out = run_collab_step(step, io)
        key = step.collab.writes or step.name
        return {key: out}
