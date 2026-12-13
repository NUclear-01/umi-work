# framework/manager.py
"""Manager：在自定义流程之外另起一套状态机，随时回答"现在进展到哪个阶段"。

为什么要有它
------------
任务流程（`flow.yaml`）是任务作者写的：第几步、叫什么、哪一步要模型，只有它自己知道。
用户想问"现在到哪了"，只能去读那条流程的日志，或者等任务自己播报。

Manager 是**流程之外**的第二套状态机：它只吃公开的事件协议（`task_start` /
`task_plan` / `task_step` / `checkpoint` / `task_console_*` / `task_artifact` /
`task_usage` / `task_done` / `task_error`），自己维护"阶段 → 此刻在做什么 → 在等谁"，
于是：

  - 前端有一个独立的进程入口，随时打开；
  - 用户用和普通 Agent 一样的流式对话问它，它照着状态机快照回答；
  - 换任何任务都成立 —— 它不认识任何任务名、不读 flow.yaml、不碰运行态。

只读：Manager 不改任务、不发任务事件、不调工具。它是咨询入口，不是第二个执行者。

传话人：唯一被允许的"写"是往信箱里放一句话。作业 Agent 在下一轮提示词注入前
自己取走（`NodeSpec.manager_inbox`），并在独立通信里回 Manager 一句；Manager 把
这句回应转告用户。除此之外它仍然只读。
"""

from __future__ import annotations

import threading
import time

from .llm_node import REASONING_KEYS, LLMUnavailable

__all__ = [
    "PHASES", "PHASE_LABELS", "ACTIVITY_LABELS", "TERMINAL_PHASES",
    "ManagerMachine", "brief", "build_messages", "stream_answer",
    "RELAY_MARK", "RelayInbox", "relay_of", "drop_relay", "split_relay",
    "worker_reply",
]

# 状态机的全部状态。前端照这张表画阶段条，测试照这张表钉转移。
PHASES = ("idle", "preparing", "running", "awaiting", "stopping",
          "done", "failed", "stopped")

PHASE_LABELS = {
    "idle": "未启动",
    "preparing": "已启动，流程展开中",
    "running": "执行中",
    "awaiting": "在等人应答",
    "stopping": "已请求中止，等生效",
    "done": "已完成",
    "failed": "失败",
    "stopped": "已中止",
}

TERMINAL_PHASES = frozenset({"done", "failed", "stopped"})

# 阶段之外的一个正交读数：这一步此刻在干什么。
ACTIVITY_LABELS = {
    "": "—",
    "compute": "流程计算中",
    "program": "外部程序在跑",
    "model": "模型生成中",
}

# 允许的转移。表里没有的转移一律忽略（宁可停在旧状态，不可跳到假状态）。
ALLOWED = {
    # 终态事件是权威的：机器没看见 task_start（进程重启后补喂）也得落到位。
    "idle": {"preparing", "done", "failed", "stopped"},
    "preparing": {"running", "awaiting", "stopping", "done", "failed", "stopped"},
    "running": {"awaiting", "stopping", "done", "failed", "stopped"},
    "awaiting": {"running", "stopping", "done", "failed", "stopped"},
    "stopping": {"awaiting", "done", "failed", "stopped"},
    "done": {"preparing"},
    "failed": {"preparing"},
    "stopped": {"preparing"},
}

_TIMELINE_MAX = 40
_HISTORY_MAX = 8

SYSTEM_PROMPT = (
    "你是 UMI Work 的 Manager：一个只读的进程观察者，兼任用户与作业 Agent 之间的传话人。\n"
    "你手里只有一份「状态机快照」，用户问的是这次任务现在进展到哪个阶段。\n"
    "规则：\n"
    "1. 只依据快照回答；快照里没有的（步骤名、参数、产物内容、模型说过什么）"
    "一律回答「快照里没有」。\n"
    "2. 不许编造步骤名，不许预测下一步会怎样，不许替用户做决定。\n"
    "3. 你不能改任务、不能中止任务、不能调工具；用户要改要停，请他去任务视图里操作。\n"
    "4. 传话：用户若想把一句吩咐或提示交给正在迭代的作业 Agent，你的回答第一行"
    "只写「【转述】」四个字加括号，第二行起是要转述的原话——忠实转述，别加自己的"
    "意见、别扩写、别替它答应什么。\n"
    "5. 只有快照里写着「转述通道：开着」时才允许转述；写着关着就直接告诉用户"
    "现在送不进去、等作业 Agent 进入迭代再说，不要加「【转述】」。\n"
    "6. 用户只是问进度、问状态、问在等什么时，不要加「【转述】」。\n"
    "7. 用中文，三五句以内：先答「到哪一步了」，再补一句「此刻在做什么 / 在等什么」。\n"
)

# 转述的协议标记：模型把它写在第一行，服务端据此把这句话放进信箱而不是当普通回答。
RELAY_MARK = "【转述】"


def _int(value, default=-1) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _usage_of(meta) -> dict:
    """openai 的 usage → 对话协议那一份形状（后端没回 usage 就给 0，不猜）。"""
    if meta is None:
        return {"prompt": 0, "completion": 0, "total": 0, "estimated": False}
    if isinstance(meta, dict):
        p = meta.get("prompt_tokens") or meta.get("input_tokens") or 0
        c = meta.get("completion_tokens") or meta.get("output_tokens") or 0
    else:
        p = getattr(meta, "prompt_tokens", None) or getattr(meta, "input_tokens", None) or 0
        c = (getattr(meta, "completion_tokens", None)
             or getattr(meta, "output_tokens", None) or 0)
    p, c = _int(p, 0), _int(c, 0)
    return {"prompt": p, "completion": c, "total": p + c, "estimated": False}


class ManagerMachine:
    """一次会话的 Manager 状态机。线程安全：任务线程喂事件，HTTP 线程读快照。"""

    def __init__(self):
        self._lock = threading.RLock()
        self.reset()

    # ---------------- 生命周期 ----------------
    def reset(self):
        with self._lock:
            self.phase = "idle"
            self.activity = ""
            self.task_id = ""
            self.task_name = ""
            self.steps: list = []
            self.index = -1
            self.waiting = None
            self.stop_requested = False
            self.artifacts: list = []
            self.usage: dict = {}
            self.console: dict = {}
            self.last_note = ""
            self.last_human = ""
            self.started_at = None
            self.updated_at = time.time()
            self.timeline: list = []

    def _go(self, phase: str, reason: str = "") -> bool:
        if phase == self.phase or phase not in ALLOWED.get(self.phase, ()):
            return False
        self.timeline.append({"ts": time.time(), "from": self.phase,
                              "to": phase, "reason": reason})
        del self.timeline[:-_TIMELINE_MAX]
        self.phase = phase
        return True

    def _set_steps(self, steps, meta):
        meta = list(meta or [])
        out = []
        for i, label in enumerate(steps or []):
            m = meta[i] if i < len(meta) and isinstance(meta[i], dict) else {}
            out.append({"label": str(label), "kind": str(m.get("kind") or ""),
                        "console": bool(m.get("console"))})
        self.steps = out

    # ---------------- 喂事件 ----------------
    def feed(self, ev):
        """吃一条任务事件。只认公开协议里的字段，不读运行态对象。"""
        if not isinstance(ev, dict):
            return
        fn = _HANDLERS.get(str(ev.get("type") or ""))
        if fn is None:
            return
        with self._lock:
            self.updated_at = time.time()
            fn(self, ev)

    def _live(self) -> bool:
        """还在跑吗：没启动或已终态时，过程类事件一律不记（记了就是假状态）。"""
        return self.phase != "idle" and self.phase not in TERMINAL_PHASES

    def _on_task_start(self, ev):
        self.reset()
        self.task_id = str(ev.get("task_id") or "")
        self.task_name = str(ev.get("name") or "")
        self.started_at = time.time()
        self.updated_at = self.started_at
        self._go("preparing", "任务已启动")

    def _on_task_plan(self, ev):
        self._set_steps(ev.get("steps"), ev.get("meta"))

    def _on_task_step(self, ev):
        if not self._live():
            return
        self.index = _int(ev.get("index"), self.index)
        label = str(ev.get("label") or "")
        if not self.steps and label:
            self._set_steps([label], [])
        self.activity = "compute"
        # 等人/中止途中的步骤事件不该把状态拽回"执行中"：那一问还挂着。
        if self.phase in ("preparing", "running"):
            self._go("running", f"进入第 {self.index + 1} 步：{label}" if label else "进入下一步")

    def _on_checkpoint(self, ev):
        if not self._live():
            return
        self.waiting = {"prompt": str(ev.get("prompt") or ""),
                        "mode": str(ev.get("mode") or "text"),
                        "since": time.time()}
        self.activity = ""
        self._go("awaiting", "在等人应答")

    def _on_checkpoint_resolved(self, ev):
        if not self._live():
            return
        self.last_human = str(ev.get("content") or "")
        self.waiting = None
        self._go("running", "人已应答，继续执行")

    def _on_task_abort(self, ev):
        if not self._live():
            return
        self.stop_requested = True
        self._go("stopping", "已请求中止（下一步生效）")

    def _on_terminal(self, ev):
        status = str(ev.get("status") or "")
        phase = status if status in TERMINAL_PHASES else "failed"
        self.waiting = None
        self.activity = ""
        self._go(phase, {"done": "任务完成", "failed": "任务失败",
                         "stopped": "任务已中止"}[phase])

    def _on_task_progress(self, ev):
        text = str(ev.get("content") or "").strip()
        if text:
            self.last_note = text

    def _on_task_reasoning(self, ev):
        if not self._live():
            return
        if ev.get("done") is True:
            if self.activity == "model":
                self.activity = "compute"
        else:
            self.activity = "model"

    def _on_console_begin(self, ev):
        if not self._live():
            return
        self.console = {"state": "running", "label": str(ev.get("label") or ""),
                        "cmdline": " ".join(str(a) for a in (ev.get("cmdline") or [])),
                        "exit_code": None}
        self.activity = "program"

    def _on_console_end(self, ev):
        if not self._live():
            return
        state = ("timed_out" if ev.get("timed_out")
                 else "stopped" if ev.get("stopped") else "exit")
        self.console = dict(self.console or {})
        self.console.update({"state": state, "exit_code": ev.get("exit_code")})
        if self.activity == "program":
            self.activity = "compute"

    def _on_task_artifact(self, ev):
        name = str(ev.get("filename") or "")
        if name:
            self.artifacts.append({"filename": name, "label": str(ev.get("label") or ""),
                                   "step": _int(ev.get("step"), self.index)})

    def _on_task_usage(self, ev):
        u = ev.get("usage")
        if isinstance(u, dict):
            self.usage = {k: _int(u.get(k), 0) for k in ("prompt", "completion", "calls")}

    # ---------------- 落盘状态垫底 ----------------
    def restore(self, state):
        """用落盘的 `task_state` 垫底：进程重启后、别的进程跑的会话，也问得出进展。"""
        if not isinstance(state, dict):
            return
        with self._lock:
            self.reset()
            flow = state.get("flow") or {}
            self._set_steps(flow.get("steps"), flow.get("meta"))
            self.index = _int(flow.get("index"), -1)
            self.task_id = str(state.get("task_id") or "")
            self.task_name = str(state.get("task_name") or "")
            self.started_at = state.get("started_at")
            self.stop_requested = bool(state.get("stop_requested"))
            u = state.get("usage") or {}
            self.usage = {k: _int(u.get(k), 0) for k in ("prompt", "completion", "calls")}
            cp = state.get("checkpoint")
            if isinstance(cp, dict):
                self.waiting = {"prompt": str(cp.get("prompt") or ""),
                                "mode": str(cp.get("mode") or "text"), "since": None}
            for item in (state.get("rail") or []):
                if isinstance(item, dict) and item.get("kind") == "artifact":
                    self.artifacts.append({
                        "filename": str(item.get("filename") or ""),
                        "label": str(item.get("label") or ""),
                        "step": _int(item.get("step"), -1)})
            notes = [str(x).strip() for x in (state.get("progress") or []) if str(x).strip()]
            if notes:
                self.last_note = notes[-1]
            cm = state.get("console_meta") or {}
            if isinstance(cm, dict) and cm:
                self.console = {"state": str(cm.get("state") or ""),
                                "label": str(cm.get("label") or ""),
                                "exit_code": cm.get("exit_code")}
            status = str(state.get("status") or "")
            phase = {"waiting": "awaiting", "running": "running"}.get(status, status)
            if phase == "running" and self.waiting:
                phase = "awaiting"
            self.phase = phase if phase in PHASES and phase != "idle" else "idle"

    # ---------------- 读 ----------------
    def _step_states(self):
        out = []
        for i, s in enumerate(self.steps):
            if self.phase == "done":
                st = "done"
            elif self.phase in ("failed", "stopped"):
                st = "done" if i < self.index else "halted" if i == self.index else "pending"
            elif i < self.index:
                st = "done"
            elif i == self.index:
                st = "awaiting" if self.phase == "awaiting" else "active"
            else:
                st = "pending"
            out.append({"label": s["label"], "kind": s["kind"], "state": st})
        return out

    def snapshot(self) -> dict:
        with self._lock:
            now = time.time()
            cur = self.steps[self.index] if 0 <= self.index < len(self.steps) else None
            return {
                "phase": self.phase,
                "phase_label": PHASE_LABELS.get(self.phase, self.phase),
                "terminal": self.phase in TERMINAL_PHASES,
                "activity": self.activity,
                "activity_label": ACTIVITY_LABELS.get(self.activity, ""),
                "task_id": self.task_id,
                "task_name": self.task_name,
                "step": {"index": self.index, "total": len(self.steps),
                         "label": cur["label"] if cur else "",
                         "kind": cur["kind"] if cur else ""},
                "steps": self._step_states(),
                "waiting": dict(self.waiting) if self.waiting else None,
                "stop_requested": self.stop_requested,
                "artifacts": [dict(a) for a in self.artifacts][-50:],
                "artifact_count": len(self.artifacts),
                "usage": dict(self.usage),
                "console": dict(self.console),
                "last_note": self.last_note,
                "last_human": self.last_human,
                "started_at": self.started_at,
                "updated_at": self.updated_at,
                "elapsed": round(now - float(self.started_at), 1) if self.started_at else 0,
                "timeline": [dict(t) for t in self.timeline][-20:],
                "phases": [{"id": p, "label": PHASE_LABELS[p]} for p in PHASES],
            }


_HANDLERS = {
    "task_start": ManagerMachine._on_task_start,
    "task_plan": ManagerMachine._on_task_plan,
    "task_step": ManagerMachine._on_task_step,
    "checkpoint": ManagerMachine._on_checkpoint,
    "checkpoint_resolved": ManagerMachine._on_checkpoint_resolved,
    "task_abort": ManagerMachine._on_task_abort,
    "task_done": ManagerMachine._on_terminal,
    "task_error": ManagerMachine._on_terminal,
    "task_progress": ManagerMachine._on_task_progress,
    "task_reasoning": ManagerMachine._on_task_reasoning,
    "task_console_begin": ManagerMachine._on_console_begin,
    "task_console_end": ManagerMachine._on_console_end,
    "task_artifact": ManagerMachine._on_task_artifact,
    "task_usage": ManagerMachine._on_task_usage,
}


def brief(snapshot: dict) -> str:
    """状态机快照 → 喂给模型的那几行字。只说快照里真有的。"""
    s = snapshot or {}
    step = s.get("step") or {}
    lines = [f"阶段：{s.get('phase_label') or '未知'}（{s.get('phase') or 'idle'}）"]
    if s.get("task_name"):
        lines.append(f"任务：{s['task_name']}（{s.get('task_id') or '—'}）")
    if step.get("total"):
        where = f"第 {max(0, _int(step.get('index'), -1) + 1)}/{step['total']} 步"
        if step.get("label"):
            where += f"「{step['label']}」"
        if step.get("kind"):
            where += f"（类型 {step['kind']}）"
        lines.append("当前步：" + where)
    else:
        lines.append("当前步：还没有进入任何步骤")
    if s.get("activity_label") and s.get("activity_label") != "—":
        lines.append(f"此刻在做什么：{s['activity_label']}")
    relay = s.get("relay") or {}
    if relay:
        if relay.get("active"):
            lines.append(f"转述通道：开着（作业 Agent 正在迭代；待转述 {relay.get('pending', 0)} 条）")
        else:
            lines.append("转述通道：关着（此刻不在迭代循环里）")
    waiting = s.get("waiting")
    if waiting:
        lines.append(f"在等谁：{waiting.get('prompt') or '（快照里没有这一问的原文）'}")
    if s.get("stop_requested"):
        lines.append("中止：已请求，尚未生效")
    steps = s.get("steps") or []
    if steps:
        marks = {"done": "已完成", "active": "进行中", "awaiting": "在等人",
                 "pending": "未开始", "halted": "停在这里"}
        lines.append("步骤一览：" + "；".join(
            f"{i + 1}. {x.get('label') or '（无名）'}［{marks.get(x.get('state'), '—')}］"
            for i, x in enumerate(steps)))
    if s.get("artifact_count"):
        names = "、".join(a.get("filename") or "" for a in (s.get("artifacts") or [])[-5:])
        lines.append(f"已落产物 {s['artifact_count']} 个（最近：{names}）")
    u = s.get("usage") or {}
    if u.get("prompt") or u.get("completion") or u.get("calls"):
        lines.append(f"已用 token：输入 {u.get('prompt', 0)} / 输出 {u.get('completion', 0)}"
                     f"（模型调用 {u.get('calls', 0)} 次）")
    if s.get("last_note"):
        lines.append(f"最近一条过程播报：{s['last_note']}")
    if s.get("last_human"):
        lines.append(f"人最近一句原话：{s['last_human']}")
    for t in (s.get("timeline") or [])[-5:]:
        lines.append(f"转移：{PHASE_LABELS.get(t.get('from'), '?')} → "
                     f"{PHASE_LABELS.get(t.get('to'), '?')}（{t.get('reason') or '—'}）")
    return "\n".join(lines)


def build_messages(snapshot: dict, history, question: str) -> list:
    """系统提示 + 快照 + 最近几轮问答 + 这一问。"""
    msgs = [{"role": "system",
             "content": SYSTEM_PROMPT + "\n【状态机快照】\n" + brief(snapshot)}]
    for turn in list(history or [])[-_HISTORY_MAX:]:
        role = turn.get("role") if isinstance(turn, dict) else ""
        content = str((turn or {}).get("content") or "") if isinstance(turn, dict) else ""
        if role in ("user", "assistant") and content:
            msgs.append({"role": role, "content": content})
    msgs.append({"role": "user", "content": str(question or "")})
    return msgs


def _friendly(err: Exception) -> str:
    """口径与任务侧一致：不把异常原文（连内网地址一起）冒给用户。"""
    if isinstance(err, LLMUnavailable):
        return f"Manager 用不了模型：{err}"
    return f"Manager 暂时答不上来（{type(err).__name__}）"


def stream_answer(question, snapshot, history, on_event, *, scope=None,
                  client=None, timeout=120.0, max_tokens=700):
    """流式问一次 Manager。事件与对话链路同名（turn_start / reasoning / thinking /
    final_answer / error），前端用同一套读法；返回最终正文（出错时返回空串）。"""
    emit = on_event if callable(on_event) else (lambda ev: None)
    emit({"type": "turn_start"})
    t0 = time.time()
    try:
        if client is None:
            from .llm_node import build_client
            client, cfg = build_client(scope, timeout=timeout)
        else:
            cfg = {"model": getattr(client, "model", "") or ""}
        stream = client.chat.completions.create(
            model=cfg.get("model") or "",
            messages=build_messages(snapshot, history, question),
            stream=True, stream_options={"include_usage": True},
            temperature=0.2, max_tokens=max_tokens)
        text, usage = [], {}
        for chunk in stream:
            u = getattr(chunk, "usage", None)
            if u is not None:
                usage = _usage_of(u)
            choices = getattr(chunk, "choices", None) or []
            if not choices:
                continue
            d = getattr(choices[0], "delta", None)
            if d is None:
                continue
            piece = getattr(d, "content", None)
            if piece:
                text.append(piece)
                emit({"type": "thinking", "content": piece})
            for key in REASONING_KEYS:
                rp = getattr(d, key, None)
                if isinstance(rp, str) and rp:
                    emit({"type": "reasoning", "content": rp})
                    break
        answer = "".join(text).strip()
        if not answer:
            emit({"type": "error", "content": "Manager 这次没有给出正文（模型空响应）"})
            return ""
        emit({"type": "final_answer", "content": answer, "usage": usage,
              "elapsed_sec": round(time.time() - t0, 2)})
        return answer
    except Exception as e:                       # noqa: BLE001 咨询入口不许把栈冒给用户
        emit({"type": "error", "content": _friendly(e)})
        return ""


# ============================================================ 传话信箱
#
# Manager 唯一被允许的"写"：把用户的一句话放进信箱。作业 Agent 的轮循环在下一轮
# 提示词注入前自己取走（NodeSpec.manager_inbox），取走时在独立通信里回一句，
# 回应再经信箱转告用户。信箱不认识任务、不认识流程，只认识"会话"这一个键。

_RELAY_EVENTS_MAX = 12


class RelayInbox:
    """一次会话的传话信箱。线程安全：HTTP 线程放话，任务线程取话。"""

    def __init__(self):
        self._lock = threading.RLock()
        self.active = False            # 作业 Agent 是否正在迭代（轮循环开/关）
        self._pending: list = []
        self._events: list = []
        self._seq = 0

    def set_active(self, on: bool):
        with self._lock:
            self.active = bool(on)

    def _event(self, kind: str, text: str) -> dict:
        self._seq += 1
        ev = {"seq": self._seq, "kind": kind, "text": str(text), "ts": time.time()}
        self._events.append(ev)
        del self._events[:-_RELAY_EVENTS_MAX]
        return dict(ev)

    def post(self, note: str):
        """Manager 收下一句转述。通道关着时不收（收了也送不进去，等于骗用户）。"""
        text = str(note or "").strip()
        with self._lock:
            if not self.active or not text:
                return None
            self._pending.append(text)
            return self._event("posted", text)

    def drain(self) -> list:
        """轮循环取走待注入的转述：取走即"已送达"，注不注入由调用方负责。"""
        with self._lock:
            notes = list(self._pending)
            self._pending.clear()
            if notes:
                self._event("delivered", "；".join(notes))
            return notes

    def ack(self, text: str):
        """作业 Agent 的一次回应（一批转述只回一次）。"""
        with self._lock:
            return self._event("ack", str(text or "").strip())

    def snapshot(self) -> dict:
        with self._lock:
            return {"active": self.active, "pending": len(self._pending),
                    "seq": self._seq,
                    "events": [dict(e) for e in self._events]}


_RELAYS: dict = {}
_RELAY_LOCK = threading.Lock()


def relay_of(sid: str) -> RelayInbox:
    key = str(sid or "")
    with _RELAY_LOCK:
        box = _RELAYS.get(key)
        if box is None:
            box = RelayInbox()
            _RELAYS[key] = box
        return box


def drop_relay(sid: str):
    with _RELAY_LOCK:
        _RELAYS.pop(str(sid or ""), None)


def split_relay(text: str):
    """把模型回答拆成 (要转述的话, 普通回答)。第一行是标记才算转述。

    标记与内容同行（「【转述】xxx」）也认：模型偶尔会把两行并成一行。
    """
    s = str(text or "").strip()
    lines = s.split("\n")
    first = lines[0].strip()
    if not first.startswith(RELAY_MARK):
        return None, s
    inline = first[len(RELAY_MARK):].strip()
    rest = "\n".join(lines[1:]).strip()
    note = "\n".join(x for x in (inline, rest) if x).strip()
    return note, ""


ACK_SYSTEM = (
    "你是正在执行任务的作业 Agent。用户通过 Manager 转述了一句话给你。"
    "请用一句中文（60 字以内）回应 Manager：确认收到了什么、你会怎么对待它。"
    "不要调用工具，不要展开推理，不要复述任务书。"
)


def worker_reply(client, model, note, step_name=""):
    """作业 Agent 对转述的一次独立回应：不进任务对话、只回这一次。

    返回 (回应正文, usage)。usage 形状与对话协议一致；后端没回就给 0，不猜。
    """
    resp = client.chat.completions.create(
        model=model or "",
        messages=[{"role": "system", "content": ACK_SYSTEM},
                  {"role": "user",
                   "content": f"当前步骤：{step_name or '—'}\n用户转述：{note}"}],
        stream=False, temperature=0.2, max_tokens=200)
    text = ""
    try:
        text = (resp.choices[0].message.content or "").strip()
    except Exception:                       # noqa: BLE001 形状差异不该把回应弄丢
        text = ""
    return text, _usage_of(getattr(resp, "usage", None))
