# framework/kernel/agent.py
"""单模型步骤的执行器：`AgentSpec` → `NodeSpec` → `run_node`。

只有一层：把"声明"翻译成 `framework/llm_node.py` 已经治理好的那次调用，不新造循环。
stop / progress / usage / 重试 / 错误出口全部继承 llm_node 的既有保证。

这里额外做的三件事（任务不必自己写）：
  1. **技能绑定**：`AgentSpec.skills` 由框架读文件、拼进 system prompt；
     多份技能时挂一个 `load_skill` 工具做渐进式披露。
  2. **结构化输出**：`output=Record` 走参数补丁语义；`output=None` 走
     "工具提交"语义（模型的 submit 工具把结果写进草稿 state，原样取回）。
  3. **给模型看的数据**：按这一步的 `sees` 挑键（`sees` 缺省退回 `needs`；
     两个都没声明就递全部，但每个值截断），避免把整份运行态塞进上下文。
"""

from __future__ import annotations

import json
import time

from ..llm_node import (NUDGE_AFTER, LLMUnavailable, NodeSpec, ToolSpec, nudge_text,
                        openai_tool_schema, run_node)
from ..manager import relay_of, worker_reply
from ..timing import span as _time_span
from .facade import ctx_of, data_of, workflow_of
from .flow_schema import SEES_ALL
from .skills import load_skill_text, skills_block

__all__ = ["run_agent_step", "sanitize_state"]

# 单个值送进提示词的上限：整份运行态塞进去会把上下文吃光，模型反而不看重点。
PROMPT_VALUE_CHARS = 1200


def sanitize_state(data: dict, keys=None) -> dict:
    """挑出给模型看的那部分数据：可 JSON、单值截断。"""
    src = data or {}
    if keys:
        src = {k: src[k] for k in keys if k in src}
    out = {}
    for k, v in src.items():
        if isinstance(v, (str, int, float, bool)) or v is None:
            text = v if not isinstance(v, str) else v
            if isinstance(text, str) and len(text) > PROMPT_VALUE_CHARS:
                text = text[:PROMPT_VALUE_CHARS] + f"…（共 {len(v)} 字符）"
            out[k] = text
            continue
        try:
            text = json.dumps(v, ensure_ascii=False, default=str)
        except Exception:                       # pragma: no cover
            text = str(v)
        if len(text) > PROMPT_VALUE_CHARS:
            text = text[:PROMPT_VALUE_CHARS] + f"…（共 {len(text)} 字符）"
        out[k] = text
    return out


def _load_skill_tool(task_dir, names, base_dir="") -> ToolSpec:
    """多份技能时的按需加载工具（第一份已经内联进 system 了）。"""
    pool = [n for n in names if n]
    desc = "读取一份技能手册的全文。可用：" + "、".join(pool)

    def _fn(args, _state):
        name = str((args or {}).get("name") or "").strip()
        if not name:
            return json.dumps({"error": "请给出 name", "可用": pool}, ensure_ascii=False)
        if name not in pool:
            return json.dumps({"error": f"没有这份手册：{name}", "可用": pool},
                              ensure_ascii=False)
        try:
            return load_skill_text(name, task_dir, base_dir=base_dir)
        except Exception as e:                  # noqa: BLE001
            return json.dumps({"error": f"{type(e).__name__}: {e}"}, ensure_ascii=False)

    return ToolSpec(
        name="load_skill",
        description=desc,
        parameters=openai_tool_schema({"name": {"type": "string", "description": desc}},
                                      ["name"]),
        fn=_fn,
    )


def run_agent_step(step, io, client=None):
    """跑一个 LLM 步骤。成功返回要并进数据的 dict；没交出可用结果时返回 None
    （引擎据此把这一步判成失败，见 `kernel/engine.py::_dispatch`）。

    抛：TaskStopped（中止）、LLMUnavailable（服务不可用，调用方永久降级）。

    `client` 是测试缝：不传就走设置里配的模型；传了就用注入的假客户端跑**完整的工具循环**。
    没有这颗缝时，想测"模型怎么调工具、判据何时收束"只能整只换掉 `run_node`（等于把要测
    的东西一起换掉了）。假客户端见 `framework.testing.FakeModel`。
    """
    spec = step.agent
    ctx = ctx_of(io)
    data = data_of(io).raw()
    base_dir = getattr(workflow_of(io), "base_dir", "") or ""
    env = getattr(workflow_of(io), "env", None)      # 任务自己的运行期对象，框架只转手

    # system prompt 的拼法：prompt.md（静态任务书）→ system(data)（契约/动态）→ skills（领域手册）
    # 手册放最后：任务书里"## 可修改的参数"这类小节标题必须紧跟着它的正文（契约渲染）。
    parts = []
    if spec.prompt:
        from .refs import read_text
        p = str(spec.prompt)
        # 以 .md/.txt 结尾的才是文件引用；其余是内联文本（prompt.py 的 PROMPT 走这条）
        parts.append(read_text(p, base_dir, what="提示词") if p.endswith((".md", ".txt")) else p)
    parts.append(spec.render_system(data))
    skill_names = list(spec.skills or ())
    if skill_names:
        block, _loaded = skills_block(skill_names, io.task_dir(), base_dir=base_dir)
        if block:
            parts.append(block)
    system = "\n\n".join(p.strip() for p in parts if p and str(p).strip())

    tools = spec.tools_for(data, base_dir=base_dir, env=env, io=io)
    if len(skill_names) > 1:
        tools = tools + [_load_skill_tool(io.task_dir(), skill_names, base_dir)]

    # 有输出契约 → 参数补丁语义（base 是当前数据，模型只改该改的字段）
    # 没有输出契约 → 工具提交语义（不把历史数据当 base，免得回填整份运行态）
    # `sees` 与 `needs` 是两个概念：needs 是数据依赖，sees 是"模型要看见什么"。
    # 缺省时退回 needs —— 不声明 sees 的步骤因此行为不变（向后兼容）。
    # `sees: all` = 递全部（逐值截断），排障用；否则按 sees，缺省退回 needs。
    keys = None if step.sees == (SEES_ALL,) else (step.sees or step.needs or None)
    base_state = sanitize_state(data, keys) if spec.output is not None else {}

    node = NodeSpec(
        name=spec.name or step.name,
        system=system,
        record=spec.output,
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

    # ---- episodes：一个 agent 步跑 N 轮，每轮重算指令与上下文
    # 为什么不是"一个大循环 60 轮"：上下文不能无限长，而"每轮重新看一眼当前结论"
    # 才是收敛的关键。episode 之间：先跑这一步声明的 `refresh:`（把新事实算进
    # 数据），再重算 instruction 与 base_state。
    # 没有 refresh 的 episodes 只是"拿同一份上下文重问一次"，收益有限 —— 那时别写 episodes，
    # 让模型在一次调用里用工具自己迭代。声明写法见 flow_yaml 的 `refresh:`。
    refresh = step.resolve_refresh(base_dir)
    # 事实刷新的两种口径（`model.refresh_every`）：episode 之间重算指令（下面那个 for 干的），
    # 或每次工具往返之后往对话里插一条"有什么不一样"。后者**不**重发 system —— 那是几万字
    # 的整份重发，而一条事实卡就够模型改主意了。
    if getattr(spec, "refresh_every", "episode") == "round" and callable(refresh):
        node.before_round = _round_refresher(step, io, env, base_dir, refresh, keys)
    # ---- Manager 传话接口：用户在作业 Agent 思考时递的话，下一轮注入前送进去 ----
    sid = str(getattr(ctx, "sid", "") or "")
    if not sid:
        sd = getattr(ctx, "session_dir", None)
        sid = sd.name if sd is not None else ""
    inbox = relay_of(sid) if sid else None
    if inbox is not None:
        node.manager_inbox = _manager_inbox(inbox, ctx, step, client, spec)

    values: dict = {}
    episodes = max(1, int(getattr(spec, "episodes", 1) or 1))
    # 时间预算：`deadline` 管整步，`episode_timeout` 管单轮。到点不是"失败"，是
    # **不再迭代**：手里已有的结论照样交给下一步去定稿（迭代型任务的常识）。
    t_step = time.monotonic()
    step_deadline = (t_step + float(spec.deadline)) if getattr(spec, "deadline", 0) else 0.0
    stalled = 0            # 连续"只读不交卷"的轮数（只有声明了 progress 才统计）
    if inbox is not None:
        inbox.set_active(True)      # 迭代期间 Manager 的转述通道开着
    try:
        for ep in range(1, episodes + 1):
            if step_deadline and time.monotonic() >= step_deadline:
                _progress(ctx, f"⏳ 「{step.name}」整步时间预算用完（{spec.deadline:.0f}s），"
                               f"停在第 {ep}/{episodes} 轮，带着已有结论继续", "round")
                break
            node.deadline_at = _episode_deadline(spec, step_deadline, t_step)
            if callable(refresh):
                fresh = _refresh(refresh, io, env)
                if fresh:
                    data_of(io).update(fresh, by=step.name)
            # 开这一轮**之前**先看判据：refresh 刚把新事实算出来，如果事情已经办完，
            # 就不该再花钱问模型一次。（只在轮次之间判是不够的 —— 那会让最后一轮白问。）
            if ep > 1 and _already_done(spec, io, env, step, ep):
                break
            data = data_of(io).raw()
            base_state = sanitize_state(data, keys) if spec.output is not None else {}
            instruction = spec.render_instruction(data, fallback=step.note, base_dir=base_dir)
            # 提醒阈值 episode 内外同一个数：-1 = 框架默认，0 = 关掉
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
                                   stop_when=_stop_check(spec, io, env))
                    _sp.meta.update({"rounds": getattr(res, "rounds", 0),
                                     "attempts": getattr(res, "attempts", 0),
                                     "ok": bool(getattr(res, "ok", False))})
            except (LLMUnavailable,):
                raise

            # 进展判定（迭代范式的地基）：**读过资料不算进展，改变事实才算**；
            # 调了但工具回 error 也不算（事实没被刷新）。
            # 声明了 progress 才统计；没声明就退回"模型自己决定何时收手"的老语义。
            if spec.progress:
                hit = [n for n in (getattr(res, "submitted", None) or []) if n in spec.progress]
                stalled = 0 if hit else stalled + 1
                _progress(ctx, f"📈 「{step.name}」第 {ep} 轮结束：提交新事实 {len(hit)} 次"
                               + ("" if hit else f"（连续 {stalled} 轮空转）"), "round")
            if not res.ok:
                if getattr(res, "timed_out", False):
                    # 单个 episode 超时 ≠ 整步超时：还有 episode 预算、且整步 deadline 没到，
                    # 就刷新事实再开一轮（`episodes` 本来就是"给它几次机会"的意思）。
                    # 只有最后一轮 / 整步 deadline 到了才收束。
                    if ep < episodes and not (step_deadline and time.monotonic() >= step_deadline):
                        _progress(ctx, f"⏳ 「{step.name}」第 {ep} 轮超时：刷新事实后继续第 {ep + 1} 轮",
                                  "round")
                        continue
                    _progress(ctx, f"⏳ 「{step.name}」第 {ep} 轮超时：不再继续迭代，"
                                   f"把已有的结论交给下一步", "round")
                    break
                if getattr(res, "exhausted", False):
                    # 轮次预算用完 ≠ 这一步办砸了。模型可能已经连着交了几批校核、超限值一路在降，
                    # 只是这一轮的来回次数到顶了 —— 正确的下一步是**刷新事实再开一轮**，不是 return None。
                    if ep < episodes:
                        _progress(ctx, f"⏳ 「{step.name}」第 {ep} 轮把 {node.max_rounds} 次来回用完了，"
                                       f"刷新事实后继续第 {ep + 1} 轮", "round")
                        continue
                    _progress(ctx, f"⏳ 「{step.name}」{episodes} 轮的轮次预算都用完仍未消解完，"
                                   f"带着已有结论收束（该由人在环定夺了）", "round")
                    break
                _progress(ctx, f"⚠️ 「{step.name}」第 {ep} 轮模型没交出可用结果：{res.message}", "problem")
                return None
            got = res.values if isinstance(res.values, dict) else {}
            if not got:
                _progress(ctx, f"⚠️ 「{step.name}」第 {ep} 轮模型没有产出任何字段（{res.message}）", "problem")
                return None
            values.update(got)
            changed = [k for k in (res.changed or [])]
            if changed:
                _progress(ctx, f"🧩 「{step.name}」交出：" + "、".join(f"{k}" for k in changed[:6])
                          + ("…" if len(changed) > 6 else ""), "round")
            # 判据已满足就别再开下一个 episode（模型会"继续思考"，白烧 token）
            check = _stop_check(spec, io, env)
            if check is not None:
                try:
                    if check():
                        _progress(ctx, f"✅ 「{step.name}」判据已满足，不再继续下一轮", "round")
                        break
                except Exception:              # noqa: BLE001
                    pass

            # 让下一轮至少能看到"这一轮交出了什么"（真正的决策量刷新靠上游刷新点）
            if spec.writes:
                try:
                    data_of(io).update({spec.writes: dict(values)}, by=step.name)
                except Exception:                 # noqa: BLE001 记不上不影响主流程
                    pass
    finally:
        if inbox is not None:
            inbox.set_active(False)
    return values


def _episode_deadline(spec, step_deadline: float, t_step: float) -> float:
    """这一轮该在什么时候被掐断（取"单轮预算"与"整步预算"里更早的那个）。

    思考型模型一次生成可能刷上万字；没有这条，一次失控的采样能把整步拖到天荒地老，
    而且界面上完全静默 —— 用户只能手动中止。
    """
    ep = float(getattr(spec, "episode_timeout", 0) or 0)
    now = time.monotonic()
    cands = [x for x in (step_deadline, (now + ep) if ep else 0.0) if x]
    return min(cands) if cands else 0.0


def _nudge(spec, stalled: int) -> str:
    """上一轮整个 episode 只读不交卷 —— 这一轮开头把话说重。

    文案只有一份（`llm_node.nudge_text`）：episode 内的提醒由轮循环直接塞进对话，
    episode 之间的提醒拼在这里，两处必须说同一句话，否则模型学到的是两套口径。
    """
    return "\n\n" + nudge_text(spec, stalled)


def _refresh(fn, io, env) -> dict:
    """轮次刷新钩子：`refresh(io, env) -> dict`，返回的键并进运行态。

    它是"这一轮该给模型看什么事实"的算法（例：把当前参数再提交校核一遍，取回新结论）。
    抛错就让它抛 —— 刷不出新结论还继续问模型，等于拿旧结论骗模型。
    （TaskStopped 因此也照常往外传。）
    """
    got = fn(io, env)
    if got is None:
        return {}
    if not isinstance(got, dict):
        raise TypeError(f"refresh 必须返回 dict（要合并进运行态），返回了 {type(got).__name__}")
    return got


def _round_refresher(step, io, env, base_dir, refresh, keys):
    """造一个 `NodeSpec.before_round`：跑一次 `refresh:`，回一句"这之间变了什么"。

    只说**变了的那几项**，不重述上下文 —— 重述等于每轮再发一遍 system，而这个钩子的全部
    意义就是便宜。措辞优先用任务给的同文件 `note(io, env, before, after)`：措辞是领域知识，
    把 `verdict` 这种键名直接甩给模型，它读不出"① 影响从 1010mm 缩到 80mm"这层意思。
    没写 `note` 就退回按 `sees` 的键逐项比对（通用兜底，任何任务零成本生效）。
    """
    note = step.resolve_refresh_note(base_dir)

    def _both():
        """同一份运行态的两种读法：给措辞的**原始形状**，与用来比差异的"模型看得见的那份"。

        必须分开：`sanitize_state` 会把 dict/list 压成截断过的 JSON 串（那是给提示词的
        尺寸治理），拿它去喂 `note` 就等于把 `verdict.get("regions")` 写成在字符串上取键。
        """
        raw = data_of(io).raw()
        picked = {k: raw[k] for k in keys if k in raw} if keys else dict(raw)
        return picked, sanitize_state(raw, keys)

    def _once() -> str:
        before, seen = _both()
        fresh = _refresh(refresh, io, env)
        if not fresh:
            return ""
        data_of(io).update(fresh, by=step.name)
        now, now_seen = _both()
        if seen == now_seen:
            return ""                            # 一个字都没变就别插话
        if note:
            text = str(note(io, env, before, now) or "").strip()
            if text:
                return text
        return _facts_delta(seen, now_seen)

    return _once


def _facts_delta(before: dict, after: dict, *, width: int = 90, limit: int = 6) -> str:
    """通用兜底的事实卡：按 `sees` 的键比，只列变了的那几项（值截断，条数封顶）。

    口径 = `sees`：模型能看见什么就只比什么。别的键变了它也无从利用，写进去只是长。
    """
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


def _already_done(spec, io, env, step, ep) -> bool:
    """轮次开始前的一问：判据已满足就别再开一轮（省一次模型调用，也防止白改）。"""
    check = _stop_check(spec, io, env)
    if check is None:
        return False
    try:
        done = bool(check())
    except Exception:                        # noqa: BLE001 判据读不到就当没满足，照常问
        return False
    if done:
        _progress(ctx_of(io), f"✅ 「{step.name}」判据已满足，不必再开第 {ep} 轮", "round")
    return done


def _stop_check(spec, io, env):
    """把 flow.yaml 里声明的停止判据包成 () -> bool；没声明就返回 None。"""
    fn = getattr(spec, "stop_when", None)
    if not callable(fn):
        return None

    def _check() -> bool:
        return bool(fn(io, env))
    return _check


def _manager_inbox(inbox, ctx, step, client, spec):
    """造一个 `NodeSpec.manager_inbox`：取走 Manager 的转述，并让作业 Agent 回一句。

    回应走独立通信（不进任务对话），一批转述只回一次 —— 用户要的是"它听见了"，
    不是每轮都复述一遍。回应拿不到也记一条诚实的 ack，不让用户干等。
    """
    def _take() -> str:
        notes = inbox.drain()
        if not notes:
            return ""
        _ack_once(inbox, ctx, step, client, spec, notes)
        return ("📨 用户通过 Manager 转述（请在这一轮照它调整）：\n"
                + "\n".join(f"- {n}" for n in notes))
    return _take


def _ack_once(inbox, ctx, step, client, spec, notes):
    try:
        if client is None:
            from ..llm_node import build_client
            client, cfg = build_client(spec.scope, timeout=60.0)
        else:
            cfg = {"model": getattr(client, "model", "") or ""}
        text, usage = worker_reply(client, cfg.get("model") or spec.model or "",
                                   "\n".join(notes), step.name)
        inbox.ack(text or "（作业 Agent 收到了，但没写出回应）")
        add = getattr(ctx, "add_usage", None)
        if callable(add) and (usage.get("prompt") or usage.get("completion")):
            add(usage.get("prompt", 0), usage.get("completion", 0))
    except Exception as e:                   # noqa: BLE001 回应拿不到也不许拖垮任务
        inbox.ack(f"（回应没取到：{type(e).__name__}）")


def _progress(ctx, text, kind=""):
    try:
        ctx.progress(text, kind)
    except Exception:                        # 播报失败不能拖垮调用
        pass