# -*- coding: utf-8 -*-
"""agent 范式的单模型循环执行（也供 gated-loop 复用）。

声明对象（`Step`/`AgentSpec`）在运行期只读：动态拼接的提示词、解析出的契约/工具/判据
都放进本次 `run()` 的局部变量与局部 `NodeSpec` 中，绝不写回 `step.agent`。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from ..llm.node import (NUDGE_AFTER, LLMUnavailable, NodeSpec, ToolSpec, nudge_text,
                        openai_tool_schema, run_node)
from ..runtime.timing import span as _time_span
from ..spec.model import _invoke_flexible
from ..spec.refs import (looks_like_callable_ref, read_text, resolve_attr,
                         resolve_callable)
from ..spec.schema import SEES_ALL
from ..spec.skills import load_skill_text, skills_block

from .base import Paradigm, StepFailed

__all__ = ["run_agent_step", "sanitize_state", "AgentParadigm", "stop_callable"]

PROMPT_VALUE_CHARS = 1200


def sanitize_state(data: dict, keys=None) -> dict:
    src = data or {}
    if keys:
        src = {k: src[k] for k in keys if k in src}
    out = {}
    for k, v in src.items():
        if isinstance(v, (str, int, float, bool)) or v is None:
            if isinstance(v, str) and len(v) > PROMPT_VALUE_CHARS:
                out[k] = v[:PROMPT_VALUE_CHARS] + f"…（共 {len(v)} 字符）"
            else:
                out[k] = v
            continue
        try:
            text = json.dumps(v, ensure_ascii=False, default=str)
        except Exception:
            text = str(v)
        if len(text) > PROMPT_VALUE_CHARS:
            text = text[:PROMPT_VALUE_CHARS] + f"…（共 {len(text)} 字符）"
        out[k] = text
    return out


def _contract_only(values, record_obj) -> dict:
    """带契约的节点只把**契约字段**并回运行态。

    `_finalize` 经 `Record.coerce` 返回的是 base ⊕ 契约字段，而 base 是 `sanitize_state`
    的展示用副本（容器已字符串化、长串已截断）。整份并账会把 `sees` 里的原值静默改写
    ——正是本框架按 bug 处理的"静默纠正"。没有契约（或认不出契约）时原样返回。
    """
    keys = getattr(record_obj, "by_key", None)
    if not isinstance(values, dict) or not isinstance(keys, dict) or not keys:
        return values
    return {k: v for k, v in values.items() if k in keys}


def _io_warn(io, text: str) -> None:
    """经任务门面播一条 problem（`io` 在测试里可能是替身，所以不假设它一定有 progress）。"""
    fn = getattr(io, "progress", None)
    if not callable(fn):
        return
    try:
        fn(text, "problem")
    except Exception:
        pass


def _load_skill_tool(task_dir, names, base_dir="", extra_dirs=(), step_dir=None) -> ToolSpec:
    pool = [n for n in names if n]
    desc = "读取一份技能手册的全文。可用：" + "、".join(pool)

    def _fn(args, _state):
        name = str((args or {}).get("name") or "").strip()
        if not name:
            return json.dumps({"error": "请给出 name", "可用": pool}, ensure_ascii=False)
        if name not in pool and name not in [n.rsplit("/", 1)[-1] for n in pool]:
            return json.dumps({"error": f"没有这份手册：{name}", "可用": pool},
                              ensure_ascii=False)
        try:
            target = name if name in pool else next(
                (n for n in pool if n.rsplit("/", 1)[-1] == name or n.endswith("/" + name + ".md")),
                name)
            return load_skill_text(target, task_dir, base_dir=base_dir,
                                   extra_dirs=extra_dirs, step_dir=step_dir)
        except Exception as e:                  # noqa: BLE001
            return json.dumps({"error": f"{type(e).__name__}: {e}"}, ensure_ascii=False)

    return ToolSpec(
        name="load_skill",
        description=desc,
        parameters=openai_tool_schema({"name": {"type": "string", "description": desc}}, ["name"]),
        fn=_fn,
    )


def _prompt_text(prompt_ref: str, base_dir: str, view: dict) -> str:
    p = str(prompt_ref or "")
    if not p:
        return ""
    if p.endswith((".md", ".txt")) and ":" not in p:
        return read_text(p, base_dir, what="提示词")
    if looks_like_callable_ref(p):
        val = resolve_attr(p, base_dir, what="提示词")
        if callable(val):
            val = _invoke_flexible(val, view)
        return str(val or "")
    return p


def stop_callable(spec, base_dir: str):
    """把 `AgentSpec.stop_when`（callable 或引用字符串）解析成本次运行的局部 callable。"""
    sw = getattr(spec, "stop_when", None)
    if callable(sw):
        return sw
    if isinstance(sw, str) and sw.strip() and base_dir:
        return resolve_callable(sw, base_dir, what="停止判据")
    return None


def _human_callables(human: dict, step, base_dir: str, stop_fn) -> dict:
    def _resolve(key):
        ref = str(human.get(key) or "").strip()
        return resolve_callable(ref, base_dir, what=f"human.{key}") if ref else None

    deliver_fn = _resolve("deliver")
    if deliver_fn is None:
        deliver_fn = step.resolve_deliver(base_dir)
    prompt_raw = human.get("prompt") or ""
    prompt_fn = (resolve_callable(prompt_raw, base_dir, what="human.prompt")
                 if isinstance(prompt_raw, str) and looks_like_callable_ref(prompt_raw) else None)
    return {
        "ready": _resolve("ready") or stop_fn,
        "deliver": deliver_fn,
        "on_accept": _resolve("on_accept"),
        "prompt": prompt_fn,
    }


def _human_gate_due(human: dict, ready_fn, io, env) -> bool:
    if human.get("when") == "episode":
        return True
    if not callable(ready_fn):
        return False
    try:
        return bool(_invoke_flexible(ready_fn, io, env))
    except Exception as e:                  # noqa: BLE001 判据坏了不问人，但必须说出来
        _io_warn(io, f"⚠️ human.ready 判据抛异常（{type(e).__name__}: {e}），按未就绪处理（本轮不问人）")
        return False


def _run_human_gate(human: dict, fns: dict, step, io, env, bus, values: dict, ctx, last_reply="") -> dict:
    """框架在 episode 边界直接问人：交付与定稿走确定性函数，不消耗模型轮次。"""
    while True:
        check_stop = getattr(io, "check_stop", None)
        if callable(check_stop):
            check_stop()
        deliver_fn = fns.get("deliver")
        delivered_now = False
        if callable(deliver_fn):
            try:
                out = _invoke_flexible(deliver_fn, io, env) or {}
            except Exception as e:                  # noqa: BLE001
                out = {"error": f"{type(e).__name__}: {e}"}
            if isinstance(out, dict) and out.get("error"):
                _progress(ctx, f"⚠️ 「{step.name}」交付尚未就绪：{out['error']}（本轮交模型处理）", "problem")
                # 错误原话交给调用方拼进本轮指令：播报一行不等于模型看得见
                return {"delivered": False, "deliver_error": str(out["error"])}
            if isinstance(out, dict) and out:
                values.update(out)
                bus.update(out, by=step.name)
            delivered_now = True

        prompt_fn = fns.get("prompt")
        if callable(prompt_fn):
            prompt = str(_invoke_flexible(prompt_fn, io, env) or "").strip()
        else:
            prompt = str(human.get("prompt") or
                         "本轮结果已就绪。回「1」接受并进入下一步；直接输入修改意见则继续调整。")
            prompt = prompt.replace("{layout}", str(bus.raw().get("layout") or getattr(env, "issued", "") or ""))
        if last_reply:
            prompt = f"💬 模型答复：{last_reply}\n\n" + prompt
        if not prompt:
            prompt = "本轮结果已就绪，是否接受？"

        options = [dict(o) for o in (human.get("options") or ())]
        mode = "choice" if options else "text"
        if hasattr(io, "checkpoint"):
            raw = io.checkpoint(prompt=prompt, mode=mode, options=options or None)
        else:
            raw = {"value": io.ask(prompt, mode=mode, options=options or None)}
        if isinstance(raw, dict):
            v = raw.get("value")
            text = str(v if v is not None and str(v).strip() != "" else (raw.get("content") or "")).strip()
        else:
            text = str(raw or "").strip()

        if text in (human.get("accept") or ()):
            acc_fn = fns.get("on_accept")
            acc = _invoke_flexible(acc_fn, io, env) if callable(acc_fn) else {}
            if isinstance(acc, dict) and acc:
                values.update(acc)
                bus.update(acc, by=step.name)
            _progress(ctx, f"✅ 「{step.name}」人已确认接受，直接收束（未调用模型）", "human")
            return {"accepted": True, "delivered": delivered_now}
        if text and text in (human.get("reask") or ()):
            _progress(ctx, f"「{step.name}」人选择继续调整：请直接输入具体修改意见后回车", "human")
            continue
        if not text:
            continue
        fb_key = human.get("feedback_key")
        if fb_key:
            bus.update({fb_key: text}, by=step.name)
        _progress(ctx, f"📨 收到人的意见，交回「{step.name}」处理：{text[:120]}", "human")
        return {"accepted": False, "feedback": text, "delivered": delivered_now}


def run_agent_step(step, io, client=None, hstate=None):
    spec = step.agent
    ctx = io._ctx
    bus = io._data
    flow = io._workflow
    data = bus.raw()
    base_dir = getattr(flow, "base_dir", "") or ""
    env = getattr(flow, "env", None)
    ports = getattr(ctx, "ports", None)
    extra_dirs = tuple(getattr(ports, "extra_skill_dirs", ()) or ())

    keys = None if step.sees == (SEES_ALL,) else (step.sees or step.needs or None)

    def sees_view(d: dict) -> dict:
        return {k: d[k] for k in keys if k in d} if keys else dict(d)

    prompt_text = _prompt_text(spec.prompt, base_dir, sees_view(data)) if spec.prompt else ""
    parts = [prompt_text] if prompt_text else []
    dynamic_text = spec.render_system(sees_view(data), base_dir=base_dir)
    parts.append(dynamic_text)

    folder_rel = ""
    if "/" in str(spec.prompt or ""):
        folder_rel = str(spec.prompt).split("/", 1)[0]
    step_dir = str(Path(base_dir) / folder_rel) if (folder_rel and base_dir) else None

    skill_names = list(spec.skills or ())
    skill_text = ""
    if skill_names:
        block, _loaded = skills_block(skill_names, io.task_dir(), base_dir=base_dir,
                                      extra_dirs=extra_dirs, step_dir=step_dir)
        skill_text = block or ""
        if block:
            parts.append(block)
    system = "\n\n".join(p.strip() for p in parts if p and str(p).strip())
    if ctx is not None:
        ctx.prompt_components = {
            "system_task": str(prompt_text or ""),
            "system_dynamic": str(dynamic_text or ""),
            "system_skill": str(skill_text or ""),
        }

    tools = spec.tools_for(sees_view(data), base_dir=base_dir, env=env, io=io)
    if len(skill_names) > 1:
        tools = tools + [_load_skill_tool(io.task_dir(), skill_names, base_dir,
                                          extra_dirs=extra_dirs, step_dir=step_dir)]

    record_obj = spec.output
    if isinstance(record_obj, str) and record_obj.strip():
        record_obj = resolve_attr(record_obj, base_dir, what=f"步骤「{step.name}」的输出契约")

    base_state = sanitize_state(data, keys) if record_obj is not None else {}
    stop_fn = stop_callable(spec, base_dir)

    node = NodeSpec(
        name=spec.name or step.name,
        system=system,
        record=record_obj,
        tools=tools or None,
        temperature=spec.temperature,
        max_tokens=spec.max_tokens,
        scope=spec.scope,
        max_rounds=spec.max_rounds,
        max_attempts=spec.max_attempts,
        stream=spec.stream,
        timeout=spec.timeout,
        heartbeat=spec.heartbeat,
        progress=spec.progress,
        nudge_after=(None if spec.nudge_after < 0 else spec.nudge_after),
    )

    refresh = step.resolve_refresh(base_dir)
    if getattr(spec, "refresh_every", "episode") == "round" and callable(refresh):
        node.before_round = _round_refresher(step, io, env, base_dir, refresh, keys)

    inbox_fn = getattr(ports, "inbox", None)
    ack_fn = getattr(ports, "on_inbox_delivered", None)
    if callable(inbox_fn):
        def _round_inbox():
            texts = [str(t) for t in (inbox_fn() or []) if str(t).strip()]
            if not texts:
                return ""
            if callable(ack_fn):
                try:
                    ack_fn(texts, {"step": step.name})
                except Exception:                   # noqa: BLE001
                    pass
            return ("📨 用户补充说明（请在这一轮结合它调整）：\n"
                    + "\n".join(f"- {n}" for n in texts))
        node.round_inbox = _round_inbox

    human = getattr(spec, "human", None) or None
    human_fns = _human_callables(human, step, base_dir, stop_fn) if human is not None else {}
    hstate = hstate if hstate is not None else {}

    values: dict = {}
    episodes = max(1, int(getattr(spec, "episodes", 1) or 1))
    t_step = time.monotonic()
    step_deadline = (t_step + float(spec.deadline)) if getattr(spec, "deadline", 0) else 0.0
    stalled = 0
    last_reply = ""

    for ep in range(1, episodes + 1):
        if step_deadline and time.monotonic() >= step_deadline:
            _progress(ctx, f"⏳ 「{step.name}」整步时间预算用完（{spec.deadline:.0f}s），"
                           f"停在第 {ep}/{episodes} 轮，带着已有结论继续", "round")
            break
        node.deadline_at = _episode_deadline(spec, step_deadline, t_step)
        reset_peaks = getattr(ctx, "reset_episode_peaks", None)
        if callable(reset_peaks):
            reset_peaks()
        if callable(refresh):
            fresh = _refresh(refresh, io, env)
            if fresh:
                bus.update(fresh, by=step.name)
        feedback_for_round = ""
        deliver_error = ""
        if human is not None and _human_gate_due(human, human_fns.get("ready"), io, env):
            gate = _run_human_gate(human, human_fns, step, io, env, bus, values, ctx, last_reply)
            last_reply = ""
            if gate.get("accepted"):
                hstate["accepted"] = True
                if gate.get("delivered"):
                    hstate["delivered"] = True
                break
            feedback_for_round = str(gate.get("feedback") or "")
            deliver_error = str(gate.get("deliver_error") or "").strip()
        # 门把话交给模型的两种轮：人的意见、交付门报错。两者都不能被 stop 判据当场收束
        # （否则 0 次模型调用，播报里却写着"本轮交模型处理"），也都允许模型不交字段——
        # 下一轮 episode 门会重新交付/重新提问。
        gate_round = bool(feedback_for_round or deliver_error)
        if not gate_round and _already_done(stop_fn, io, env, ctx, step, ep):
            break
        data = bus.raw()
        base_state = sanitize_state(data, keys) if record_obj is not None else {}
        instruction = spec.render_instruction(sees_view(data), fallback=step.note,
                                              base_dir=base_dir)
        if deliver_error:
            instruction = ("⚠️ 交付门报错，交付前提未齐。请先按下面的原因补齐"
                           "（补齐后框架会自动重新交付并问人，不要自己问人）：\n"
                           f"{deliver_error}\n\n") + instruction
        if feedback_for_round:
            instruction = (f"📨 人的原话（请优先回应/处理这句，不要把它当成模型自己的决定）："
                           f"「{feedback_for_round}」\n\n") + instruction
        # 人的意见那一轮，模型纯正文作答就是应答本身（答复会展示给人并再次交付询问），
        # 不发"只回了话没调工具"的催促。
        node.allow_text_reply = bool(feedback_for_round)
        nudge_at = NUDGE_AFTER if spec.nudge_after < 0 else int(spec.nudge_after)
        nudge_on = bool(spec.progress) and nudge_at > 0 and stalled >= nudge_at
        if nudge_on:
            instruction += _nudge(spec, stalled)
        if episodes > 1:
            _progress(ctx, f"「{step.name}」第 {ep}/{episodes} 轮"
                           + ("（上一轮没提交校核，已提醒）" if nudge_on else ""), "round")
        try:
            with _time_span(ctx, "llm", spec.name or step.name, episode=ep) as _sp:
                res = run_node(node, instruction=instruction,
                               base_state=base_state, ctx=ctx, client=client,
                               stop_when=_stop_check(stop_fn, io, env))
                _usage = getattr(res, "usage", None) or {}
                _sp.meta.update({"rounds": getattr(res, "rounds", 0),
                                 "attempts": getattr(res, "attempts", 0),
                                 "ok": bool(getattr(res, "ok", False)),
                                 "prompt": int(_usage.get("prompt") or 0),
                                 "completion": int(_usage.get("completion") or 0)})
                stats = getattr(ctx, "context_stats", None) or {}
                _sp.meta.update({
                    "episode_peak_prompt": int(stats.get("episode_peak_prompt") or 0),
                    "episode_peak_context": int(stats.get("episode_peak_context") or 0),
                })
        except LLMUnavailable:
            raise

        if spec.progress:
            hit = [n for n in (getattr(res, "submitted", None) or []) if n in spec.progress]
            stalled = 0 if hit else stalled + 1
            _progress(ctx, f"📈 「{step.name}」第 {ep} 轮结束：提交新事实 {len(hit)} 次"
                           + ("" if hit else f"（连续 {stalled} 轮空转）"), "round")
        if not res.ok:
            if getattr(res, "timed_out", False):
                if ep < episodes and not (step_deadline and time.monotonic() >= step_deadline):
                    _progress(ctx, f"⏳ 「{step.name}」第 {ep} 轮超时：刷新事实后继续第 {ep + 1} 轮",
                              "round")
                    continue
                _progress(ctx, f"⏳ 「{step.name}」第 {ep} 轮超时：不再继续迭代，"
                               f"把已有的结论交给下一步", "round")
                break
            if getattr(res, "exhausted", False):
                if ep < episodes:
                    _progress(ctx, f"⏳ 「{step.name}」第 {ep} 轮把 {node.max_rounds} 次来回用完了，"
                                   f"刷新事实后继续第 {ep + 1} 轮", "round")
                    continue
                _progress(ctx, f"⏳ 「{step.name}」{episodes} 轮的轮次预算都用完仍未消解完，"
                               f"带着已有结论收束", "round")
                break
            _progress(ctx, f"⚠️ 「{step.name}」第 {ep} 轮模型没交出可用结果：{res.message}", "problem")
            return None
        got = _contract_only(res.values, record_obj)
        if not got and not gate_round:
            _progress(ctx, f"⚠️ 「{step.name}」第 {ep} 轮模型没有产出任何字段（{res.message}）", "problem")
            return None
        values.update(got)
        changed = [k for k in (res.changed or [])]
        if changed:
            _progress(ctx, f"🧩 「{step.name}」交出：" + "、".join(f"{k}" for k in changed[:6])
                      + ("…" if len(changed) > 6 else ""), "round")
        if human is not None and feedback_for_round:
            msg_text = str(getattr(res, "message", "") or "").strip()
            if msg_text and not (getattr(res, "submitted", None) or []):
                last_reply = msg_text
                _progress(ctx, f"💬 模型答复：{last_reply[:1500]}", "output")
            if human.get("feedback_key"):
                try:
                    bus.update({human["feedback_key"]: ""}, by=step.name)
                except Exception:                   # noqa: BLE001
                    pass
        check = _stop_check(stop_fn, io, env)
        if check is not None and not (human is not None and gate_round):
            try:
                if check():
                    _progress(ctx, f"✅ 「{step.name}」判据已满足，不再继续下一轮", "round")
                    break
            except Exception as e:               # noqa: BLE001 判据坏了按未满足，但必须说出来
                _progress(ctx, f"⚠️ 「{step.name}」停止判据 stop 抛异常（{type(e).__name__}: {e}），"
                               f"按未满足处理，继续下一轮", "problem")

        if spec.writes:
            try:
                bus.update({spec.writes: dict(values)}, by=step.name)
            except Exception:
                pass
    return values


def _episode_deadline(spec, step_deadline: float, t_step: float) -> float:
    ep = float(getattr(spec, "episode_timeout", 0) or 0)
    now = time.monotonic()
    cands = [x for x in (step_deadline, (now + ep) if ep else 0.0) if x]
    return min(cands) if cands else 0.0


def _nudge(spec, stalled: int) -> str:
    return "\n\n" + nudge_text(spec, stalled)


def _refresh(fn, io, env) -> dict:
    got = fn(io, env)
    if got is None:
        return {}
    if not isinstance(got, dict):
        raise TypeError(f"refresh 必须返回 dict（要合并进运行态），返回了 {type(got).__name__}")
    return got


def _round_refresher(step, io, env, base_dir, refresh, keys):
    note = step.resolve_refresh_note(base_dir)

    def _both():
        raw = io._data.raw()
        picked = {k: raw[k] for k in keys if k in raw} if keys else dict(raw)
        return picked, sanitize_state(raw, keys)

    def _once() -> str:
        before, seen = _both()
        fresh = _refresh(refresh, io, env)
        if not fresh:
            return ""
        io._data.update(fresh, by=step.name)
        now, now_seen = _both()
        if seen == now_seen:
            return ""
        if note:
            text = str(note(io, env, before, now) or "").strip()
            if text:
                return text
        return _facts_delta(seen, now_seen)

    return _once


def _facts_delta(before: dict, after: dict, *, width: int = 90, limit: int = 6) -> str:
    lines = []
    for k in after:
        if k in before and before[k] == after[k]:
            continue
        lines.append(f"{k}：{_brief_value(after[k], width)}")
        if len(lines) >= limit:
            break
    return "⚡ 事实更新\n" + "\n".join(lines) if lines else ""


def _brief_value(v, width: int) -> str:
    s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, sort_keys=True,
                                                default=str)
    s = " ".join(str(s).split())
    return s if len(s) <= width else s[:width] + f"…（共 {len(s)} 字）"


def _already_done(stop_fn, io, env, ctx, step, ep) -> bool:
    check = _stop_check(stop_fn, io, env)
    if check is None:
        return False
    try:
        done = bool(check())
    except Exception as e:                   # noqa: BLE001 判据坏了按未满足，但必须说出来
        _progress(ctx, f"⚠️ 「{step.name}」停止判据 stop 抛异常（{type(e).__name__}: {e}），"
                       f"按未满足处理", "problem")
        return False
    if done:
        _progress(ctx, f"✅ 「{step.name}」判据已满足，不必再开第 {ep} 轮", "round")
    return done


def _stop_check(stop_fn, io, env):
    if not callable(stop_fn):
        return None

    def _check() -> bool:
        return bool(stop_fn(io, env))
    return _check


def _progress(ctx, text, kind=""):
    try:
        ctx.progress(text, kind)
    except Exception:
        pass


class AgentParadigm(Paradigm):
    """单模型工具循环。产出按 `writes` 并账；模型一个字段都没交则步骤失败。"""

    name = "agent"
    executor = "llm"

    def run(self, step, io):
        hstate: dict = {}
        values = run_agent_step(step, io, hstate=hstate)
        if not values and not hstate.get("accepted"):
            raise StepFailed(f"「{step.name}」这个模型步骤没交出任何字段"
                             "（上面那条 ⚠️ 写了原因；通常是对不上契约字段名，"
                             "或提示词没让它非答不可）")
        if step.agent.writes:
            return {step.agent.writes: values}
        return values
