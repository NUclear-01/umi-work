# framework/llm/node.py
"""任务侧唯一的 LLM 调用入口（"节点"）。

任务 = 确定性骨架 + 少数几个"借用模型随机应变"的关节。本模块把每个关节收敛成
同一个受治理的调用点：

    输入（当前状态 + 用户原话） -> 模型 -> 输出（参数补丁） -> 契约层收成干净值

它取代"每个任务各自手写一套 openai 循环"的老路。手写循环会稳定地丢掉六样东西，
这六样就是本模块的六条硬要求：

    1. stop 生效     —— 循环里必须 check_stopped()，中止要当场生效
    2. 过程可见      —— 每步都调 ctx.progress，用户不能只看到长时间静止
    3. token 记账    —— 任务轮的 usage 必须累计，不能恒为 0
    4. 无可变全局态  —— 工具以状态字典为参数，不往类级对象里写
    5. 错误口径统一  —— 不许把异常原文冒给用户（连服务内网地址一起）
    6. 不静默降级    —— 模型没答上来必须说出来，不许悄悄用默认值

1/2/3/6 是框架职责；4 是"工具函数以状态字典为参数"的写法约束；5 收敛
成两种出口：LLMUnavailable（服务不可用 -> 调用方**永久**切确定性模式）或
NodeResult(ok=False)（这一轮没听懂 -> 任务继续活着，等下一条指令）。

两种模式
--------
- tools 模式（spec.tools 非空）：有界工具循环。适合"模型需要分步改、改完自己
  校验"的关节，在语法约束解码的本地后端（LM Studio / llama.cpp server）上最稳。
- json 模式（spec.tools 为空）：单次结构化输出，直接要一份 JSON 补丁。少 N 个
  来回，适合"输入已经够了，只要一次翻译"的关节。后端不认 response_format 时自动
  退化为提示词约束 + 容错解析。

两种模式共用同一道出口：`Record.coerce()` + 必须朗读出来的违规说明。
"""

import json
import os
import queue
import threading
import time
from pathlib import Path

from ..runtime.timing import span as _time_span

from ..runtime.context import TaskStopped
from ..contract.record import Record

__all__ = [
    "LLMUnavailable",
    "ToolSpec",
    "NodeSpec",
    "NodeResult",
    "run_node",
    "build_client",
    "resolve_llm_config",
    "openai_tool_schema",
    "normalize_property",
    "langchain_tools_to_specs",
    "NUDGE_AFTER",
    "nudge_text",
]

DEFAULT_LLM = "LLM1"


class LLMUnavailable(Exception):
    """LLM 服务不可用（库缺失 / 未配置端口 / 连不上 / 鉴权失败）。"""


def _ports_of(ports=None, ctx=None):
    from ..ports import get_ports
    return ports or getattr(ctx, "ports", None) or get_ports()


def task_slot_of(scope=None) -> str:
    """节点 scope 归一：空 scope 落到默认 `"LLM1"`。"""
    return str(scope or "").strip() or DEFAULT_LLM


def resolve_llm_config(scope=None, *, ports=None, ctx=None) -> dict:
    """经 `Ports.resolve_llm_config(scope)` 取模型配置；未注入端口时抛 `LLMUnavailable`。"""
    p = _ports_of(ports, ctx)
    fn = getattr(p, "resolve_llm_config", None)
    if not callable(fn):
        raise LLMUnavailable(
            "未注入模型配置端口（Ports.resolve_llm_config）：请由应用层在启动时 configure_ports")
    try:
        cfg = fn(task_slot_of(scope))
    except LLMUnavailable:
        raise
    except Exception as e:                        # noqa: BLE001
        raise LLMUnavailable(f"读取模型槽位 {scope!r} 配置失败：{type(e).__name__}: {e}") from e
    if not isinstance(cfg, dict) or not cfg.get("model"):
        raise LLMUnavailable(f"模型槽位 {scope!r} 的配置为空或缺少 model 字段")
    return dict(cfg)


def build_client(scope=None, timeout=120.0, *, ports=None, ctx=None):
    """构造模型客户端，返回 `(client, cfg)`：优先 `ports.client_factory`，否则按端口配置构造 OpenAI。"""
    p = _ports_of(ports, ctx)
    factory = getattr(p, "client_factory", None)
    if callable(factory):
        made = factory(task_slot_of(scope), float(timeout))
        if not (isinstance(made, tuple) and len(made) == 2):
            raise LLMUnavailable("Ports.client_factory 必须返回 (client, cfg_dict)")
        client, cfg = made
        cfg = dict(cfg or {})
        if client is None:
            raise LLMUnavailable(f"Ports.client_factory 未返回客户端（scope={scope!r}）")
        return client, cfg

    try:
        from openai import OpenAI
    except ImportError as e:  # pragma: no cover
        raise LLMUnavailable("缺少 openai 库，请执行 pip install openai") from e
    cfg = resolve_llm_config(scope, ports=p)
    try:
        import httpx
        _http = httpx.Client(trust_env=False)
    except Exception:
        _http = None
    try:
        kwargs = dict(api_key=cfg.get("api_key") or "not-needed", base_url=cfg["base_url"],
                      timeout=timeout, max_retries=1)
        if _http is not None:
            kwargs["http_client"] = _http
        client = OpenAI(**kwargs)
    except Exception as e:
        raise LLMUnavailable(f"无法初始化模型客户端：{type(e).__name__}: {e}") from e
    return client, cfg


# ============================================================ 工具声明
def openai_tool_schema(properties, required=None):
    """手写工具 schema：object 外壳 + 去 title。

    刻意不自动从 pydantic 生成 —— 语法约束解码的后端对 anyOf / default:null 支持
    很差，而任务私有工具的参数量小到手写更省心、也更可审。
    """
    props = {}
    for k, v in (properties or {}).items():
        props[k] = {kk: vv for kk, vv in dict(v).items() if kk != "title"}
    return {"type": "object", "properties": props, "required": list(required or [])}


def normalize_property(prop):
    """把 pydantic 的 anyOf:[{type:X},{type:null}] 收成 {type:X}。

    仍在使用：任务若用 LangChain @tool（经 `langchain_tools_to_specs` 转换），
    schema 就是 pydantic 生成的。
    """
    if not isinstance(prop, dict):
        return prop
    prop = {k: v for k, v in prop.items() if not (k == "default" and v is None)}
    any_of = prop.get("anyOf")
    if isinstance(any_of, list):
        kinds = [b.get("type") for b in any_of
                 if isinstance(b, dict) and b.get("type") and b.get("type") != "null"]
        prop = dict(prop)
        prop.pop("anyOf", None)
        if len(kinds) == 1:
            prop["type"] = kinds[0]
        elif len(kinds) > 1:
            prop["type"] = kinds
    return prop


class ToolSpec:
    """一个任务私有工具。

    fn(args: dict, state: dict) -> str

    `state` 是**本次节点调用的局部草稿状态**，不是全局单例：直接 mutate 它即可
    改参数。这是"工具可测"的关键 —— 没有模块级状态，测试里就能并行反复调而不用
    担心上一次调用的残留。
    """

    __slots__ = ("name", "description", "parameters", "fn")

    def __init__(self, name, description, parameters, fn):
        self.name = name
        self.description = (description or "").strip()
        self.parameters = parameters or openai_tool_schema({})
        self.fn = fn

    def to_openai(self):
        return {"type": "function",
                "function": {"name": self.name,
                             "description": self.description,
                             "parameters": self.parameters}}

    def invoke(self, args, state):
        if not isinstance(args, dict):
            args = {}
        try:
            result = self.fn(args, state)
        except Exception as e:  # 工具异常回给模型，不让它掀掉整条任务
            return json.dumps({"error": f"{type(e).__name__}: {e}"}, ensure_ascii=False)
        if isinstance(result, str):
            return result
        try:
            return json.dumps(result, ensure_ascii=False, default=str)
        except Exception:  # pragma: no cover
            return str(result)


def langchain_tools_to_specs(tools, binder=None):
    """LangChain @tool 列表 -> ToolSpec 列表。

    binder: {工具名: fn(args, state)}，用来替换实现体、把工具从全局状态里解绑。
    """
    specs = []
    for t in tools:
        try:
            raw = t.args_schema.model_json_schema()
        except Exception:
            raw = {"properties": {}}
        props = {k: normalize_property(v) for k, v in (raw.get("properties") or {}).items()}
        name = getattr(t, "name", None) or getattr(t, "__name__", "tool")
        impl = (binder or {}).get(name)
        if impl is None:
            def impl(args, state, _t=t):
                return _t.invoke(args)
        specs.append(ToolSpec(
            name=name,
            description=getattr(t, "description", "") or "",
            parameters=openai_tool_schema(props, raw.get("required") or []),
            fn=impl,
        ))
    return specs


# ============================================================ 节点声明

# 连着几轮"只读资料不交卷"就提醒（episode 内外同一个数，节点可用 `nudge_after` 覆盖）。
# 取 1：读资料那几件工具每次返回的都是**全量事实**，第二轮往往在重复读；
# 交一版就清零，不会连锁打断。
NUDGE_AFTER = 1


class NodeSpec:
    """一个 LLM 节点的完整声明：说什么、能做什么、要回什么、用什么模型。

    参数:
        name        : 节点名（出现在 progress 与日志里）
        system      : str 或 callable(state) -> str
        record      : 输出契约（Record）。不传则只回文本、不做参数校验
        tools       : 非空则 tools 模式，否则 json 模式
        temperature : 参数抽取类节点建议 0~0.1；要文案的节点可以高
        model/scope : 按节点覆盖模型 / env 前缀（如 "MY_TASK"）
        max_rounds  : 工具循环轮数上限
        max_attempts: 一轮不收敛时的整体重试次数（把失败原因回灌再问一次）
        emit_tools  : 是否把每次工具调用作为 progress 播报出去
        stream      : True=用流式采样，并把模型每轮的正文按 token 增量播成
                      task_reasoning 事件（前端已有流式气泡）。默认 False，
                      只对需要"看见模型在想什么"的节点开启。
        tool_choice : "auto"（默认）或 "required"。编排类节点（manager）必须
                      用 "required"：强模型在 auto 下会回一段 prose 而不调
                      工具，循环就永远收不了尾。
        thinking    : 模型要不要"先想再答"。None（默认）= 跟随设置界面的
                      llm.thinking；True/False = 这个节点强制开/关。
        before_round: callable() -> str | None。每次工具往返之后、下一次采样之前
                      问一次，回一句"这一轮有什么不一样"，框架把它当**用户消息**插进
                      对话（不重发 system，也不重发指令）。给它是为了：一个 episode 里
                      模型自己测出来的事实，它原本看不见（那些结论只写进任务的运行态）。
                      抛异常不算失败：播一条 ⚠️ 然后当这轮没事实，绝不能把整步带崩。
        round_inbox: callable() -> str | None。轮间外部补充消息接口：每次工具
                      往返之后、下一次采样之前问一次，回的话当**用户消息**插进
                      对话（与 before_round 同一插入点，排在事实卡之后）。
        allow_text_reply: True 时，模型只回正文、一个工具都不调也算一次有效应答，
                      不发"只回了话"的催促。人环意见处理轮用：那一步按设计就是
                      "模型答人一句话，框架把答复展示给人再问一次"，催它调工具只会
                      把一次问答烧成三次调用。
    """

    def __init__(self, name, system, record=None, *, tools=None, temperature=0.1,
                 max_tokens=512, model=None, scope=None, max_rounds=6,
                 max_attempts=2, emit_tools=True, tool_choice="auto",
                 timeout=120.0, stream=False, thinking=None,
                 heartbeat=15.0, deadline_at=0.0, progress=(), nudge_after=None,
                 before_round=None, round_inbox=None, allow_text_reply=False):
        self.name = name
        self.system = system
        self.record = record
        self.tools = list(tools or [])
        self.temperature = float(temperature)
        self.max_tokens = int(max_tokens)
        self.model = model
        self.scope = scope
        self.max_rounds = int(max_rounds)
        self.max_attempts = max(1, int(max_attempts))
        self.emit_tools = bool(emit_tools)
        self.stream = bool(stream)
        self.tool_choice = tool_choice or "auto"
        self.timeout = float(timeout)
        self.thinking = thinking
        # 迭代型节点的三条硬预算（治"看起来卡死"这一整类症状，见 docs/11 §9.12）：
        #   heartbeat  生成期间每这么多秒播一条"还在动"的心跳（0=关）。思考型模型
        #              单轮可能刷一两万字，不播就没人分得清"在想"和"死了"。
        #   deadline_at 绝对时刻（time.monotonic() 基准，0=不限）。到点就**掐断这次生成**，
        #              而不是让一次失控的采样拖着整步走。
        #   progress   哪些工具算"提交了新事实"。空元组＝不检查进展。
        self.heartbeat = float(heartbeat or 0)
        self.deadline_at = float(deadline_at or 0)
        self.progress = tuple(progress or ())
        # 空转几轮就提醒：None/负数 = 用框架默认（NUDGE_AFTER），0 = 关掉提醒
        _na = NUDGE_AFTER if nudge_after is None or int(nudge_after) < 0 else int(nudge_after)
        self.nudge_after = max(0, _na)
        self.before_round = before_round
        self.round_inbox = round_inbox
        self.allow_text_reply = bool(allow_text_reply)

    @property
    def mode(self):
        return "tools" if self.tools else "json"

    def render_system(self, state):
        text = self.system(state) if callable(self.system) else self.system
        return text or ""


class NodeResult:
    """节点的一次执行结果。ok=False 只代表"这轮没听懂"，不代表任务该崩。"""

    __slots__ = ("ok", "values", "message", "usage", "attempts", "rounds",
                 "violations", "notes", "changed", "raw_patch",
                 "tools_called", "submitted", "timed_out", "exhausted")

    def __init__(self, ok, values, message, usage, attempts, rounds,
                 violations, notes, changed, raw_patch=None,
                 tools_called=(), submitted=(), timed_out=False, exhausted=False):
        self.ok = ok
        self.values = values
        self.message = message
        self.usage = usage
        self.attempts = attempts
        self.rounds = rounds
        self.violations = violations
        self.notes = notes
        self.changed = changed
        self.raw_patch = raw_patch
        # 这一趟调过哪些工具、其中哪些真交出了东西（没回 error）、有没有被时间预算掐断
        # —— 迭代范式靠这三个数判"有没有进展"：调过不算进展，交出才算。
        self.tools_called = list(tools_called or [])
        self.submitted = list(submitted or [])
        self.timed_out = bool(timed_out)
        self.exhausted = bool(exhausted)   # 轮次预算用完（和"失败"是两件事）

    def __repr__(self):  # pragma: no cover
        return (f"<NodeResult ok={self.ok} changed={self.changed} "
                f"attempts={self.attempts} rounds={self.rounds}>")


# ============================================================ 执行入口
def run_node(spec, *, instruction, base_state, ctx=None, client=None,
             stop_when=None):
    """执行一个 LLM 节点。

    参数:
        spec        : NodeSpec
        instruction : 用户原话（或上游拼好的指令文本）
        base_state  : 当前合法状态 dict。当作补丁底座，不被就地修改
        ctx         : RunContext 或 None。传了才负责 stop / progress / usage
        client      : 注入的 OpenAI 兼容客户端（测试传假客户端）
    返回:
        NodeResult
    抛出:
        LLMUnavailable  服务不可用 -> 调用方永久降级
        TaskStopped     用户中止 -> 由任务线程按既有方式处理
    """
    base_state = dict(base_state or {})
    ports = getattr(ctx, "ports", None)
    if client is None:
        client, cfg = build_client(spec.scope, spec.timeout, ports=ports)
    else:
        try:
            cfg = resolve_llm_config(spec.scope, ports=ports)
        except LLMUnavailable:
            cfg = {"model": getattr(client, "model", "") or ""}
    model = spec.model or cfg.get("model") or getattr(client, "model", "") or ""
    usage = {"prompt": 0, "completion": 0, "calls": 0}

    # 记账本：这一趟调过哪些工具、其中哪些真交出了东西、有没有被时间预算掐断。
    # 迭代范式（paradigms/agent.py）要用它判"这一轮到底有没有进展"——只读资料不算进展，
    # 调了但回 error 也不算。
    book = {"tools": [], "submitted": [], "timed_out": False}
    if spec.mode == "json":
        res = _run_json(spec, client, model, instruction, base_state, ctx, usage)
    else:
        res = _run_tools(spec, client, model, instruction, base_state, ctx, usage,
                         stop_when=stop_when, book=book)
    res.tools_called = list(book["tools"])
    res.submitted = list(book["submitted"])
    res.timed_out = bool(book["timed_out"]) or res.timed_out
    return res


# ---------------------------------------------------------- tools 模式
def _run_tools(spec, client, model, instruction, base_state, ctx, usage,
               stop_when=None, book=None):
    book = book if book is not None else {"tools": [], "submitted": [], "timed_out": False}
    scratch = dict(base_state)
    first_call = True
    rounds_used = 0
    feedback = ""
    # 输出预算是可调的：带长推理的模型会把 token 全花在思考上，若撞到
    # finish_reason=length，下一次重问就放宽上限（而不是用同一个预算再撞一次）。
    token_budget = spec.max_tokens

    for attempt in range(1, spec.max_attempts + 1):
        _check_stop(ctx)
        if attempt > 1:
            _progress(ctx, f"🔁 再问一次「{spec.name}」（{feedback}）", "round")
        messages = [
            {"role": "system", "content": spec.render_system(scratch)},
            {"role": "user", "content": _user_block(instruction, spec, scratch) + feedback_block(feedback)},
        ]
        before = dict(scratch)

        try:
            # 空转计数：只在本轮一个"提交"都没有时累加，交了就清零。
            # 提醒必须发生在 episode 内部：一个 episode 里连读两轮资料还没交卷时，
            # 框架不能一声不吭（否则用户看到的就是长时间静止）。
            stalled_local = 0
            attempt_tools = 0      # 这一趟调过几个工具（"一个都没调"是 #4 那条路）
            nudged = 0
            for _round in range(spec.max_rounds):
                _check_stop(ctx)
                rounds_used += 1
                resp, msg = _chat(spec, client, model, messages, attempt,
                                  max_tokens=token_budget, ctx=ctx, round_no=_round + 1)
                _p, _c, _has_usage = _usage_parts(resp)
                _prev_peak = int(((getattr(ctx, "context_stats", None) or {})
                                  .get("peak_prompt") or 0))
                _account(ctx, usage, resp)
                if _has_usage and _p > _prev_peak:
                    _capture_prompt_breakdown(ctx, spec, messages, _p, _c, _round + 1)
                first_call = False

                calls = getattr(msg, "tool_calls", None)
                attempt_tools += len(calls or [])
                text = (getattr(msg, "content", "") or "").strip()
                try:
                    finish_reason = resp.choices[0].finish_reason
                except Exception:  # pragma: no cover - 假客户端/后端形状差异
                    finish_reason = None
                stats = getattr(resp, "stats", None) or {}

                # 被时间预算掐断：这不是"模型没听懂"，是"这轮不该再等"。
                # 交给上层（迭代范式）决定是收束还是换下一轮，别在这儿重试烧 token。
                if stats.get("timed_out"):
                    book["timed_out"] = True
                    _progress(ctx, f"⏳ 「{spec.name}」第 {_round + 1} 次调用生成超过时间预算，已掐断", "round")
                    return _fail(spec, ctx, usage, attempt, rounds_used,
                                 reason="这一轮生成超过时间预算", base_state=base_state)

                # 参数残缺的调用不许当"没传参"糊过去：照空参跑一遍只会拿到一句
                # error，模型以为交过卷了、事实却没刷新，下一轮还照着旧账想。
                # 整轮不执行（半截的一批候选不是模型的本意），要求它重发。
                loaded = [_load_args(getattr(getattr(c, "function", None), "arguments", None))
                          for c in (calls or [])]
                broken = [getattr(getattr(c, "function", None), "name", "?")
                          for c, (_a, _ok) in zip(calls or [], loaded) if not _ok]
                if broken:
                    _progress(ctx, f"⚠️ 「{spec.name}」第 {_round + 1} 次调用的工具参数不完整"
                                   f"（{'、'.join(broken)}：生成被截断或不是合法 JSON），"
                                   f"本轮未执行，已要求重发", "problem")
                    messages.append({
                        "role": "user",
                        "content": "上一条工具调用的参数不完整（生成被截断或不是合法 JSON），"
                                   "这次没有执行。请重新完整给出参数再调一次。",
                    })
                    continue

                # 每轮小结：把"这一轮模型到底干了什么"摊开。
                # 耗时、思考字数、以及它调了哪些工具 —— 交没交出事实要等工具跑完
                # 才知道（回 error 就是没交出），所以结论在下面单独播一条。
                names = [getattr(getattr(c, "function", None), "name", "?") for c in (calls or [])]
                hit, failed = [], []
                bit = [f"📊 「{spec.name}」第 {_round + 1} 次调用"]
                if stats.get("elapsed") is not None:
                    bit.append(f"用时 {stats['elapsed']:.0f}s")
                if stats.get("thinking_chars"):
                    bit.append(f"思考 {stats['thinking_chars']} 字")
                if names:
                    tools_txt = "、".join(names[:4]) + ("…" if len(names) > 4 else "")
                    bit.append(f"工具 {len(names)}：{tools_txt}")
                elif text:
                    bit.append(f"回了 {len(text)} 字，不再调工具")
                _progress(ctx, "｜".join(bit), "round")
                # 被 max_tokens 截断、又什么都没拿到：绝不能当成"模型回了一句已完成"。
                # 这是数据缺失（常见于带长推理的模型：1024 token 全烧在思考上，
                # 工具调用还没吐出来就断了），必须重问；重问仍不行就诚实失败。
                if not calls and finish_reason == "length":
                    feedback = (f"输出被 max_tokens={token_budget} 截断"
                                "（既没有工具调用，也没有可用正文）")
                    _progress(ctx, f"⚠️ 「{spec.name}」{feedback}", "problem")
                    if attempt < spec.max_attempts:
                        # 重问时放宽预算：常见是思考把 2048 全吃掉了
                        token_budget = min(max(int(token_budget) * 2, 2048), 16384)
                        break
                    return NodeResult(False, dict(base_state), feedback, dict(usage),
                                      attempt, rounds_used, [], [], [], None)
                if not calls:
                    # 工具提交语义的节点（没有输出契约）靠工具交卷：只回话、一个工具都没调
                    # 就直接收尾，等于这一步没结论 —— 人在环步最容易被一句闲聊打死。
                    # 把这句话留在对话里、提醒它接着干；轮数预算照常算，提醒次数有上限。
                    # `allow_text_reply` 的轮次除外：那一步纯正文就是应答本身。
                    if (spec.record is None and not attempt_tools and not spec.allow_text_reply
                            and nudged < NO_TOOL_NUDGES and _round + 1 < spec.max_rounds):
                        nudged += 1
                        messages.append({"role": "assistant", "content": text})
                        messages.append({"role": "user", "content": NO_TOOL_NUDGE})
                        _progress(ctx, f"💡 「{spec.name}」只回了话、没调工具，已提醒它接着干",
                                  "problem")
                        continue
                    return _finalize(spec, scratch, base_state, ctx, usage,
                                     attempt, rounds_used,
                                     message=text or "模型既没调用工具，也没给出文字结果。")

                # assistant 的 tool_calls 必须回填成纯 dict：直接塞 SDK 的
                # ChatCompletionMessage 对象，下一轮序列化会炸。
                messages.append({
                    "role": "assistant",
                    "content": getattr(msg, "content", "") or "",
                    "tool_calls": [
                        {"id": tc.id, "type": "function",
                         "function": {"name": tc.function.name,
                                      "arguments": tc.function.arguments or "{}"}}
                        for tc in calls
                    ],
                })

                for tc in calls:
                    _check_stop(ctx)
                    name = tc.function.name
                    book["tools"].append(name)
                    args, _ok = _load_args(getattr(tc.function, "arguments", None))
                    tool = _find(spec.tools, name)
                    if spec.emit_tools:
                        _progress(ctx, f"🛠️ {name}({_brief(args)})", "tool")
                    if tool is None:
                        out = json.dumps({"error": f"未知工具: {name}"}, ensure_ascii=False)
                    else:
                        with _time_span(ctx, "tool", name, round=_round + 1,
                                        args_chars=len(str(args))) as _tsp:
                            out = tool.invoke(args, scratch)
                            _tsp.meta["out_chars"] = len(out or "")
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": out})
                    if _submitted(out):
                        book["submitted"].append(name)
                        if name in spec.progress:
                            hit.append(name)
                    elif name in spec.progress:
                        failed.append(name)

                    # "已经不用再改了"由**判据**决定，而不是等模型自己收手 ——
                    # 否则会出现"工具已报无 NG、模型还继续想 5 轮"。
                    # 判据本身抛异常按"未满足"继续，但必须说出来：静默当成 False 会让
                    # 一个写坏的 stop.py 把全部轮次烧光，看上去却只是"一直没收敛"。
                    if stop_when is not None:
                        try:
                            done = bool(stop_when())
                        except Exception as e:    # noqa: BLE001 判据坏了不影响主流程
                            done = False
                            _progress(ctx, f"⚠️ 「{spec.name}」停止判据抛异常"
                                           f"（{type(e).__name__}: {_short(e)}），按未满足处理", "problem")
                        if done:
                            _progress(ctx, f"✅ 「{spec.name}」判据已满足，收束（第 {_round + 1} 次调用）", "round")
                            return _finalize(spec, scratch, base_state, ctx, usage,
                                             attempt, rounds_used,
                                             message="已满足停止判据：无需再调整。")

                # 轮次边界：任务把"模型这一轮自己测出来的事实"插回对话（`refresh_every: round`）。
                # 位置在 stop_when 之后 —— 判据已满足就根本不该再喂信息；在空转提醒之前 ——
                # 提醒针对"这一轮没交卷"，而它下一眼该先看见事实，再看见催促。
                note = _round_note(spec, ctx, _round + 1)
                if note:
                    messages.append({"role": "user", "content": note})

                # 轮间外部补充消息：经 round_inbox 在下一次采样前进对话。
                extra_note = _round_inbox_note(spec, ctx)
                if extra_note:
                    messages.append({"role": "user", "content": extra_note})

                if spec.progress:
                    if hit:
                        _progress(ctx, f"✅ 「{spec.name}」第 {_round + 1} 次调用交出 "
                                       f"{len(hit)} 次新事实", "round")
                        stalled_local = 0
                    else:
                        stalled_local += 1
                        if failed:
                            _progress(ctx, f"⚠️ 「{spec.name}」第 {_round + 1} 次调用提交失败"
                                           f"（{'、'.join(failed)} 回了 error），事实没有刷新",
                                      "problem")
                        else:
                            _progress(ctx, f"⚠️ 「{spec.name}」第 {_round + 1} 次调用没有提交任何新事实"
                                           f"（只在读资料）", "round")
                        if spec.nudge_after and stalled_local == spec.nudge_after:
                            # 塞进对话本身，不等下一个 episode：一个 episode 内它就该听见
                            messages.append({"role": "user",
                                             "content": nudge_text(spec, stalled_local)})
                            _progress(ctx, f"💡 「{spec.name}」连着 {stalled_local} 次调用只读资料没交卷，"
                                           f"已提醒它先交一版", "problem")

            # 轮数用尽：有改动就认（部分进展也算数），没改动才谈重试或失败
            if scratch != before:
                return _finalize(spec, scratch, base_state, ctx, usage, attempt, rounds_used,
                                 message=f"已按能确定的部分调整（工具轮次达到 {spec.max_rounds} 上限）。")
            feedback = feedback or f"工具调用超过 {spec.max_rounds} 轮仍未收敛"
            if attempt < spec.max_attempts:
                continue
            # **轮数用尽不是"没听懂"**：节点可能已经交了几批校核、正把超限值一路往下压，
            # 只是预算到了。拿通用文案报错会同时犯两个错：
            # 对用户说"换个说法再试试"（误导），对上层说"这步失败"（于是 episodes 全废）。
            _progress(ctx, f"ℹ️ 「{spec.name}」这一轮的来回次数用完了（{spec.max_rounds} 次），"
                           f"已提交的结果都还在", "round")
            return NodeResult(False, dict(base_state),
                              f"这一轮的来回次数用完了（{spec.max_rounds} 次）："
                              f"该带着刷新过的事实再想一轮",
                              dict(usage), attempt, rounds_used, [], [], [], None,
                              exhausted=True)

        except TaskStopped:
            raise
        except LLMUnavailable:
            raise
        except Exception as e:
            if first_call:
                # 第一次调用就炸：八成是服务没起，别把这条指令当"没听懂"处理
                _raise_if_unavailable(e)
            _progress(ctx, f"⚠️ 「{spec.name}」这轮没跑通：{_short(e)}", "problem")
            return _fail(spec, ctx, usage, attempt, rounds_used,
                         reason=_short(e), base_state=base_state)

    return _fail(spec, ctx, usage, spec.max_attempts, rounds_used,
                 reason=feedback or "多次尝试后仍没拿到可用参数", base_state=base_state)


def _user_block(instruction, spec, state):
    """把当前状态一并交给模型：省掉"先调 get_current_params"那一整轮往返。"""
    block = instruction or ""
    if spec.record is not None:
        block += ("\n\n当前参数（不要改的就别出现在结果里）：\n"
                  + json.dumps(_brief_state(state), ensure_ascii=False, default=str))
    return block


def feedback_block(feedback):
    if not feedback:
        return ""
    return (f"\n\n（上一次尝试失败：{feedback}。这次请直接调用工具给出明确参数，"
            f"不要反问。）")


# ---------------------------------------------------------- json 模式
def _run_json(spec, client, model, instruction, base_state, ctx, usage):
    last_reason = "模型没有返回可解析的参数"

    for attempt in range(1, spec.max_attempts + 1):
        _check_stop(ctx)
        if attempt > 1:
            _progress(ctx, f"🔁 再问一次「{spec.name}」（{last_reason}）", "round")
        system = spec.render_system(base_state)
        system += ("\n\n只输出一个 JSON 对象，键为要修改的参数名，值为新值；"
                   "不需要改的字段不要输出；不要输出解释文字，不要代码围栏。")
        if spec.record is not None:
            system += "\n\n可修改的参数：\n" + spec.record.prompt_schema()
        user = (instruction or "") + "\n\n当前参数：" \
            + json.dumps(_brief_state(base_state), ensure_ascii=False, default=str)
        if attempt > 1:
            user += f"\n\n（上一次失败原因：{last_reason}。这次必须输出 JSON 对象。）"

        try:
            # ctx 必须传：流式分支的条件就是 `stream and ctx`，而心跳与时间预算都长在
            # 流式读取上 —— 不传 ctx，json 模式的 stream/heartbeat/episode_timeout
            # 全是空转键（一次 HTTP 往返：既不心跳也掐不断）。
            resp, msg = _chat(spec, client, model,
                              [{"role": "system", "content": system},
                               {"role": "user", "content": user}],
                              attempt, want_json=True, ctx=ctx, round_no=attempt)
            _account(ctx, usage, resp)
        except TaskStopped:
            raise
        except LLMUnavailable:
            raise
        except Exception as e:
            _raise_if_unavailable(e)
            _progress(ctx, f"⚠️ 「{spec.name}」调用失败：{_short(e)}", "problem")
            return _fail(spec, ctx, usage, attempt, 0, reason=_short(e), base_state=base_state)

        # 被时间预算掐断：这不是"模型没听懂"，是"这轮不该再等"（与 _run_tools 同一语义）。
        # 交给上层（迭代范式）决定是收束还是换下一轮，别在这儿重试烧 token。
        stats = getattr(resp, "stats", None) or {}
        if stats.get("timed_out"):
            _progress(ctx, f"⏳ 「{spec.name}」第 {attempt} 次调用生成超过时间预算，已掐断", "round")
            out = _fail(spec, ctx, usage, attempt, 0,
                        reason="这一轮生成超过时间预算", base_state=base_state)
            out.timed_out = True
            return out

        patch = _extract_json(getattr(msg, "content", "") or "")
        if patch is None:
            last_reason = "返回内容里没有可解析的 JSON"
            continue
        if not patch:
            # 空对象 = 模型认为无需修改，这是合法回答，不是失败
            return _finalize(spec, dict(base_state), base_state, ctx, usage,
                             attempt, 1, message="这条指令不需要改参数。", raw_patch={})
        merged = dict(base_state)
        merged.update(patch)
        return _finalize(spec, merged, base_state, ctx, usage, attempt, 1,
                         message="", raw_patch=patch)

    return _fail(spec, ctx, usage, spec.max_attempts, 0,
                 reason=last_reason, base_state=base_state)


# ---------------------------------------------------------- 共用收尾
def _finalize(spec, merged, base_state, ctx, usage, attempt, rounds,
              message="", raw_patch=None):
    """唯一出口：契约层。违规一律朗读给用户，绝不静默。"""
    if spec.record is None:
        clean = dict(merged)
        violations, notes = [], []
        changed = [k for k in clean if _differs(clean.get(k), base_state.get(k))]
    else:
        coerced = spec.record.coerce(merged, base=base_state)
        clean, violations, notes, changed = (coerced.values, coerced.violations,
                                             coerced.notes, coerced.changed)

    for note in notes:
        _progress(ctx, f"⚠️ {note}", "problem")

    if not changed:
        return NodeResult(True, clean, message or "参数没有变化。", dict(usage),
                          attempt, rounds, violations, notes, changed, raw_patch)
    text = message or ("已更新：" + "、".join(f"{k}={_brief_val(clean[k])}" for k in changed))
    return NodeResult(True, clean, text, dict(usage), attempt, rounds,
                      violations, notes, changed, raw_patch)


def _fail(spec, ctx, usage, attempt, rounds, reason, base_state=None):
    msg = f"没听懂这条指令（{reason}）。换个说法再试一次。"
    _progress(ctx, f"ℹ️ {msg}", "note")
    return NodeResult(False, dict(base_state or {}), msg, dict(usage), attempt,
                      rounds, [], [], [], None)


# ---------------------------------------------------------- 传输细节
def _thinking_on(spec):
    """这个节点要不要"先想再答"：节点显式设定优先，缺省 True。"""
    v = getattr(spec, "thinking", None)
    return True if v is None else bool(v)


def _no_think_extra():
    """关思考的请求体口径。

    Qwen3 系（vLLM / SGLang 起的 OpenAI 兼容服务）认的是 chat_template_kwargs 里的
    enable_thinking。对本项目的后端：带上它，返回里不再有
    reasoning_content；顶层的 enable_thinking 字段被忽略（照样思考），所以只发这一个。
    别的后端不认识就忽略——不认的字段不会报错，最多是"关不掉"。
    """
    return {"chat_template_kwargs": {"enable_thinking": False}}


def _chat(spec, client, model, messages, attempt, want_json=False, max_tokens=None,
          ctx=None, round_no=1):
    kwargs = dict(
        model=model,
        messages=messages,
        # 重试越靠后越确定：第二次还飘，就说明这个温度下它飘得稳定
        temperature=max(0.0, round(spec.temperature - 0.05 * (attempt - 1), 3)),
        max_tokens=max_tokens or spec.max_tokens,
    )
    if not _thinking_on(spec):
        kwargs["extra_body"] = _no_think_extra()
    if spec.tools:
        kwargs["tools"] = [t.to_openai() for t in spec.tools]
        kwargs["tool_choice"] = spec.tool_choice
    elif want_json:
        kwargs["response_format"] = {"type": "json_object"}
    if getattr(spec, "stream", False) and ctx is not None:
        return _chat_stream(spec, client, kwargs, ctx, round_no)
    resp = client.chat.completions.create(**kwargs)
    choices = getattr(resp, "choices", None) or []
    if not choices:
        raise RuntimeError("模型返回了空 choices")
    msg = choices[0].message
    think = _reasoning_of(msg)
    if think and ctx is not None:
        _emit_reasoning(ctx, think, round_no, "thinking", done=True)
    return resp, msg


REASONING_KEYS = ("reasoning_content", "reasoning", "thinking", "reasoning_text")


def _reasoning_of(obj):
    """各家后端的"隐藏思考"字段名不统一，逐个试。拿不到就返回空串。"""
    for k in REASONING_KEYS:
        v = getattr(obj, k, None)
        if isinstance(v, str) and v.strip():
            return v
    return ""


def _emit_reasoning(ctx, text, round_no, channel, done=False):
    if not text and not done:
        return
    try:
        ctx.emit({"type": "task_reasoning", "content": text, "round": round_no,
                  "channel": channel, "done": done})
    except Exception:  # 播报失败不能拖垮调用
        pass


class _ShimFn:
    __slots__ = ("name", "arguments")

    def __init__(self, name, arguments):
        self.name = name
        self.arguments = arguments


class _ShimCall:
    __slots__ = ("id", "function")

    def __init__(self, cid, name, arguments):
        self.id = cid
        self.function = _ShimFn(name, arguments)


class _ShimMsg:
    __slots__ = ("role", "content", "tool_calls")

    def __init__(self, content, tool_calls):
        self.role = "assistant"
        self.content = content
        self.tool_calls = tool_calls or None


class _ShimChoice:
    __slots__ = ("finish_reason", "message")

    def __init__(self, finish_reason, message):
        self.finish_reason = finish_reason
        self.message = message


class _ShimResp:
    __slots__ = ("choices", "usage", "stats")

    def __init__(self, choice, usage, stats=None):
        self.choices = [choice]
        self.usage = usage
        # 这轮花了多久、刷了多少思考字（每轮小结与心跳要用；非流式没有就是 None）
        self.stats = stats


_STREAM_END = object()      # 读线程收尾的哨兵（不能拿 None：chunk 自己就可能是 None）


def _chat_stream(spec, client, kwargs, ctx, round_no, flush_at=120):
    """流式采样：正文按 token 增量播成 task_reasoning，tool_calls 自己拼回来。

    返回 (_ShimResp, _ShimMsg)，形状与 openai 的 ChatCompletion 一致，
    上层（_run_tools / _account）不用改。

    流在**另一个线程**里读：上游一静默（模型服务卡住、网关把整段憋到最后才吐），
    `for chunk in stream` 就停在 next() 上 —— 心跳与 deadline 若都写在这个循环体里，
    静默期间既没有心跳、也永远掐不断，界面看上去就是"服务死了"。所以主线程按 tick
    从队列取数，取不到也能对表。
    """
    stream = client.chat.completions.create(stream=True, stream_options={"include_usage": True},
                                            **kwargs)
    text, pending, plen = [], [], 0
    think, tpending, tplen = [], [], 0
    calls = {}
    finish, usage = None, None

    def flush(final=False):
        nonlocal pending, plen, tpending, tplen
        piece = "".join(pending)
        tpiece = "".join(tpending)
        pending, plen, tpending, tplen = [], 0, [], 0
        if piece:
            _emit_reasoning(ctx, piece, round_no, "content")
        if tpiece:
            _emit_reasoning(ctx, tpiece, round_no, "thinking")
        if final:
            _emit_reasoning(ctx, "", round_no, "content", done=True)
            _emit_reasoning(ctx, "", round_no, "thinking", done=True)

    t0 = time.monotonic()
    hb = float(getattr(spec, "heartbeat", 0) or 0)
    deadline_at = float(getattr(spec, "deadline_at", 0) or 0)
    last_beat, n_text, n_think = t0, 0, 0
    last_chunk = t0
    timed_out = False

    def beat(elapsed: float) -> None:
        # 心跳：思考型模型单轮可能刷上万字，没有这条就没人分得清"在想"和"死了"
        silent = time.monotonic() - last_chunk
        tail = f"｜上游 {silent:.0f}s 没有新内容" if hb and silent >= hb else ""
        _progress(ctx, f"✍️ {spec.name} 生成中 {elapsed:.0f}s"
                       f"｜思考 {n_think} 字 · 正文 {n_text} 字{tail}", "round")

    if hb:
        # 连上了、一个字还没吐出来的那段时间最容易误判成"卡死"：流一开就播一条 0s。
        # 前端据此从 0 起本地按秒走字（字数仍以下面的定时心跳为真值），
        # 不必为此把后端改成每秒一条——那会把过程流与会话日志刷满。
        beat(0.0)

    chunks = queue.Queue()
    halt = threading.Event()

    def _pump():
        try:
            for chunk in stream:
                if halt.is_set():
                    break
                chunks.put(chunk)
        except BaseException as e:                 # noqa: BLE001 异常走同一条通道
            chunks.put(e)
        finally:
            chunks.put(_STREAM_END)

    threading.Thread(target=_pump, name="llm-stream", daemon=True).start()
    tick = min(0.5, hb / 2) if hb else 0.5

    try:
        while True:
            try:
                chunk = chunks.get(timeout=tick)
            except queue.Empty:
                # 上游一个 chunk 都没有：照常对表，心跳与 deadline 都得在
                now = time.monotonic()
                if hb and now - last_beat >= hb:
                    last_beat = now
                    beat(now - t0)
                if deadline_at and now >= deadline_at:
                    timed_out = True
                    break
                continue
            if chunk is _STREAM_END:
                break
            if isinstance(chunk, BaseException):
                raise chunk
            now = time.monotonic()
            last_chunk = now
            if hb and now - last_beat >= hb:
                last_beat = now
                beat(now - t0)
            if deadline_at and now >= deadline_at:
                timed_out = True
                break
            if getattr(chunk, "usage", None) is not None:
                usage = chunk.usage
            if not getattr(chunk, "choices", None):
                continue
            ch = chunk.choices[0]
            finish = ch.finish_reason or finish
            d = getattr(ch, "delta", None) or getattr(ch, "message", None)
            if d is None:
                continue
            piece = getattr(d, "content", None)
            if piece:
                text.append(piece)
                pending.append(piece)
                plen += len(piece)
                n_text += len(piece)
                if plen >= flush_at:
                    flush()
            for key in REASONING_KEYS:      # 隐藏思考单独一条通道，别和正文混在一个气泡里
                rp = getattr(d, key, None)
                if isinstance(rp, str) and rp:
                    think.append(rp)
                    tpending.append(rp)
                    tplen += len(rp)
                    n_think += len(rp)
                    if tplen >= flush_at:
                        flush()
                    break
            for tc in (getattr(d, "tool_calls", None) or []):
                slot = calls.setdefault(int(getattr(tc, "index", 0) or 0), ["", "", ""])
                if getattr(tc, "id", None):
                    slot[0] += tc.id
                fn = getattr(tc, "function", None)
                if fn is not None:
                    if getattr(fn, "name", None):
                        slot[1] += fn.name
                    if getattr(fn, "arguments", None):
                        slot[2] += fn.arguments
    finally:
        halt.set()            # 读线程不许再往队列里堆（它可能正卡在 next() 上）
    flush(final=True)
    if timed_out:
        # 到点了：把这次生成**掐断**（不消费完的流要关掉，否则连接挂着）
        try:
            stream.close()
        except Exception:                       # noqa: BLE001 关掉失败也不能抛到业务里
            pass
        finish = "timeout"
    made = [_ShimCall(cid or f"call_{k}", name, args or "{}")
            for k, (cid, name, args) in sorted(calls.items())]
    msg = _ShimMsg("".join(text), made or None)
    resp = _ShimResp(_ShimChoice(finish, msg), usage)
    resp.stats = {"elapsed": time.monotonic() - t0, "thinking_chars": n_think,
                  "text_chars": n_text, "timed_out": timed_out}
    return resp, msg


def _usage_parts(resp):
    """从 response 顶层 usage 取 (prompt, completion, 是否有 usage)。"""
    meta = getattr(resp, "usage", None)
    if meta is None:
        return 0, 0, False
    if isinstance(meta, dict):
        p = meta.get("input_tokens") or meta.get("prompt_tokens") or 0
        c = meta.get("output_tokens") or meta.get("completion_tokens") or 0
    else:
        p = getattr(meta, "input_tokens", None) or getattr(meta, "prompt_tokens", None) or 0
        c = getattr(meta, "output_tokens", None) or getattr(meta, "completion_tokens", None) or 0
    try:
        return int(p or 0), int(c or 0), True
    except (TypeError, ValueError):  # pragma: no cover
        return 0, 0, False


def _capture_prompt_breakdown(ctx, spec, messages, p, c, round_no):
    """在新峰值调用上落一份 prompt 组分原文（只给实验统计，不进模型上下文）。

    记录的是这一次请求的可见内容：system 三块、工具 schema、user/instruction、
    assistant+tool 历史。组件 token 由离线按同一套文本拆分；实际总量仍是 API
    返回的 `prompt_tokens`。
    """
    if ctx is None or p <= 0:
        return
    try:
        comp = dict(getattr(ctx, "prompt_components", {}) or {})
        if not any(comp.values()) and messages and messages[0].get("role") == "system":
            comp["system_task"] = str(messages[0].get("content") or "")
        tools_text = ""
        if getattr(spec, "tools", None):
            tools_text = json.dumps([t.to_openai() for t in spec.tools],
                                    ensure_ascii=False, default=str)
        instruction, history = [], []
        for m in messages or []:
            role = m.get("role")
            if role == "user":
                instruction.append(str(m.get("content") or ""))
            elif role in ("assistant", "tool"):
                text = str(m.get("content") or "")
                if role == "assistant" and m.get("tool_calls"):
                    text += "\n" + json.dumps(m.get("tool_calls"),
                                              ensure_ascii=False, default=str)
                history.append(text)
        out = {
            "node": str(getattr(spec, "name", "") or ""),
            "round": int(round_no or 0),
            "prompt_tokens": int(p),
            "completion_tokens": int(c),
            "components": {
                "system_task": str(comp.get("system_task") or ""),
                "system_dynamic": str(comp.get("system_dynamic") or ""),
                "system_skill": str(comp.get("system_skill") or ""),
                "tools_schema": tools_text,
                "instruction": "\n".join(instruction),
                "history": "\n".join(history),
            },
        }
        path = Path(ctx.session_dir) / "prompt_peak.jsonl"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(out, ensure_ascii=False, default=str) + "\n")
    except Exception:                             # noqa: BLE001 统计不能拖垮任务
        pass


def _account(ctx, usage, resp):
    """token 计量：后端没回 usage 就跳过，不猜数字。

    **usage 在 response 顶层**（OpenAI Chat Completions 的形状），不在
    message 上。ChatCompletionMessage 没有 usage 字段，从 message 读会永远拿到
    None，表现就是"跑了一堆真调用、统计栏全是 0"。
    """
    p, c, has = _usage_parts(resp)
    if not has:
        return
    usage["prompt"] += p
    usage["completion"] += c
    usage["calls"] += 1
    adder = getattr(ctx, "add_usage", None)
    if callable(adder):
        adder(p, c)


def _load_args(raw):
    """工具参数 → (dict, 可用与否)。

    残缺 JSON（生成被截断）必须报"不可用"：退化成 {} 等于替模型交了一份空参数，
    工具照跑、回一句 error，上层却按工具名记成"提交了新事实" —— 事实没刷新，
    模型和人却都以为这一轮交过卷了。空串仍按 {} 处理：无参工具本来就合法。
    """
    if isinstance(raw, dict):
        return raw, True
    if not raw:
        return {}, True
    try:
        parsed = json.loads(raw)
    except Exception:
        return {}, False
    return (parsed, True) if isinstance(parsed, dict) else ({}, False)


def _submitted(out) -> bool:
    """这次调用真交出东西了吗：工具自己报的 error 一律不算。

    回 error 就是事实没被刷新；按工具名记成"有进展"会让空转计数清零、该有的
    提醒被吞掉。认不出来的返回（不是 JSON）按交出处理，只抓明说的失败。
    """
    try:
        payload = json.loads(out) if isinstance(out, str) else out
    except Exception:
        return True
    return not (isinstance(payload, dict) and "error" in payload)


def _extract_json(text):
    """容忍小模型的常见毛病：代码围栏、前后带解释、嵌套花括号。"""
    if not text:
        return None
    body = text.strip()
    if body.startswith("```"):
        body = body.strip("`").strip()
        if body[:4].lower() == "json":
            body = body[4:].strip()
    start = body.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(body)):
        ch = body[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    obj = json.loads(body[start:i + 1])
                    return obj if isinstance(obj, dict) else None
                except Exception:
                    return None
    return None


def _find(tools, name):
    for t in tools:
        if t.name == name:
            return t
    return None


_UNAVAILABLE_KEYS = ("connection", "connect", "refused", "unavailable", "timeout",
                     "timed out", "name resolution", "apiconnection", "eof occurred",
                     "502", "503", "dns")


def _raise_if_unavailable(err):
    """只在"第一次调用就失败"时判定服务不可用。

    连不上 / 超时 / 5xx = 后端压根没起来，每条指令都重试只是白等；跑了两轮才出错
    = 偶发，本轮失败即可，不该把整个 Agent 废掉。
    """
    text = f"{type(err).__name__}: {err}".lower()
    if any(k in text for k in _UNAVAILABLE_KEYS):
        raise LLMUnavailable(_short(err))


def _short(err):
    s = f"{type(err).__name__}: {err}"
    return s if len(s) <= 200 else s[:197] + "..."


def _brief(args):
    if not args:
        return ""
    try:
        return ", ".join(f"{k}={_brief_val(v)}" for k, v in list(args.items())[:6])
    except Exception:  # pragma: no cover
        return ""


def _brief_val(v):
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    s = str(v)
    return s if len(s) <= 20 else s[:17] + "..."


def _brief_state(state):
    out = {}
    for k, v in (state or {}).items():
        out[k] = int(v) if isinstance(v, float) and float(v).is_integer() else v
    return out


def _differs(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return a != b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return float(a) != float(b)
    return a != b


def _round_note(spec, ctx, round_no: int) -> str:
    """问一次 `spec.before_round()`：这轮工具往返之间，事实有什么变化（没有就回 ""）。

    坏掉的钩子不许把整步带崩（和任务侧 `_announce` 同一条教训）：播一行 ⚠️，这一轮当没事实。
    `timings.jsonl` 因此多一种 `kind=note` —— "事实卡平均多少字"是判断"还该不该往里塞东西"
    的唯一读数，这种东西靠临时起服务现量是量不出来的。
    """
    fn = getattr(spec, "before_round", None)
    if not callable(fn):
        return ""
    try:
        with _time_span(ctx, "note", spec.name, round=round_no) as _sp:
            text = str(fn() or "").strip()
            _sp.meta["note_chars"] = len(text)
    except TaskStopped:
        raise                                   # 人按了停止，不能被"刷新失败"糊过去
    except Exception as e:                       # noqa: BLE001 刷不出事实不许拖垮这次生成
        _progress(ctx, f"⚠️ 「{spec.name}」第 {round_no} 次调用刷新事实失败："
                       f"{type(e).__name__}: {e}", "problem")
        return ""
    if not text:
        return ""
    head = text.splitlines()[0]
    _progress(ctx, head if len(head) <= 160 else head[:160] + "…", "round")
    return text


def _round_inbox_note(spec, ctx) -> str:
    """问一次 `spec.round_inbox()` 取外部补充文本；钩子异常只播报不掀任务。"""
    fn = getattr(spec, "round_inbox", None)
    if not callable(fn):
        return ""
    try:
        return str(fn() or "").strip()
    except Exception as e:                   # noqa: BLE001
        _progress(ctx, f"⚠️ 外部补充消息没取到：{type(e).__name__}", "problem")
        return ""


# 工具提交语义的节点里，模型只回话、一个工具都没调：提醒它接着干（最多两次）。
NO_TOOL_NUDGES = 2
NO_TOOL_NUDGE = ("你刚才只回了话，这一步还没有调用任何工具，所以不算完成。"
                 "把话说完之后请继续调用工具推进：该问的再问一次、该交的交上来——"
                 "这一步只能靠工具交卷，正文不会被当成结果。")


def nudge_text(spec, stalled: int) -> str:
    """空转提醒的统一文案：episode 内（轮循环里塞进对话）与 episode 之间共用。

    只加一句"请继续"是没有用的：模型会连着几轮调只读工具读资料、每次烧掉
    上万 token 的思考，却一次都不提交校核（`spec.progress` 声明就是为它准备的）。
    """
    want = "、".join(spec.progress) or "能改变事实的工具"
    return (f"⚠️ 你已经连续 {stalled} 次只读资料、没有提交校核。"
            f"下一个动作必须调用 {want} 把当前方案交上去，拿到程序复测的结论之后"
            f"再决定要不要继续改。不要重复读取同一批资料——"
            f"交错了有程序兜底，一次都不交才是真卡住。")


def _progress(ctx, text, kind=""):
    if ctx is None:
        return
    try:
        ctx.progress(text, kind)
    except Exception:  # pragma: no cover - 进度不能反过来搞死任务
        pass


def _check_stop(ctx):
    if ctx is None:
        return
    checker = getattr(ctx, "check_stopped", None)
    if callable(checker):
        checker()
