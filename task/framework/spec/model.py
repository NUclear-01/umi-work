# -*- coding: utf-8 -*-
"""声明数据模型：Workflow / Step / StepDecl / AgentSpec / CollabSpec / Role / ScoreCard 与核心异常。

本模块只定义数据形状与只读声明投影，不执行步骤代码、不修改任务对象、不做网络调用。
文件路径形态的槽位在 `Step` 上保存为相对 `flow_dir` 的引用字符串，运行到该步时才解析。
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Sequence

__all__ = [
    "KernelError", "StepInputMissing", "StepFailed", "SkillNotFound", "VariantError",
    "NotDelivered", "AgentSpec", "Role", "CollabSpec", "ScoreCard", "Step", "StepDecl",
    "Workflow", "Variant", "STEP_KINDS",
]


class KernelError(Exception):
    """框架层的可预期错误基类，消息应可直接展示给人看。"""


class StepInputMissing(KernelError):
    """步骤声明的 `needs` 输入缺失。"""


class StepFailed(KernelError):
    """步骤执行失败。"""


class SkillNotFound(KernelError):
    """技能手册文件未找到。"""


class VariantError(KernelError):
    """任务变体声明不合法。"""


class NotDelivered(KernelError):
    """人决定不交付（确认步中止等）：任务以 `not_delivered` 正常收束，不计失败。"""


STEP_KINDS = ("code", "llm", "collab", "confirm")


def _invoke_flexible(fn, *args):
    """按函数签名传入它能接收的前 N 个位置参数（兼容少参工厂/提示词函数）。"""
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(*args)
    params = list(sig.parameters.values())
    if any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params):
        return fn(*args)
    pos = [p for p in params if p.kind in (inspect.Parameter.POSITIONAL_ONLY,
                                           inspect.Parameter.POSITIONAL_OR_KEYWORD)]
    return fn(*args[:len(pos)])


@dataclass(frozen=True)
class StepDecl:
    """`io.decl()` / `io.flow()` 返回的只读步骤声明。"""

    name: str
    kind: str
    deliverables: tuple = ()        # ({"file", "label", "optional"}, …)
    episodes: int = 1
    writes: str = ""
    paradigm: str = ""
    label: str = ""

    def files(self, *, optional=None):
        out = []
        for d in self.deliverables:
            if optional is not None and bool(d.get("optional")) != bool(optional):
                continue
            fn = str((d or {}).get("file") or "").strip()
            if fn:
                out.append(fn)
        return tuple(out)


@dataclass
class AgentSpec:
    """单模型循环的声明（字符串引用在运行时按 `base_dir` 惰性解析，不原地改写）。"""

    system: Any = ""                 # 内联文本 | callable(data) | "file.py:render_system"
    prompt: str = ""                 # "folder/prompt.py:PROMPT" | "folder/prompt.md" | 内联文本
    skills: tuple = ()
    tools: Any = None                # ToolSpec 列表 | callable | "folder/tools.py:make_tools"
    output: Any = None               # Record 实例或 "folder/contract.py:RECORD" 引用
    instruction: Any = ""            # str | callable | "folder/instruction.py:build"
    scope: str = "LLM1"
    temperature: float = 0.1
    max_tokens: int = 1024
    max_rounds: int = 6
    max_attempts: int = 2
    stream: bool = False
    timeout: float = 600.0
    episodes: int = 1
    refresh_every: str = "episode"
    heartbeat: float = 15.0
    episode_timeout: float = 0.0
    deadline: float = 0.0
    progress: tuple = ()
    nudge_after: int = -1
    stop_when: Any = None             # callable(io, env) | "folder/stop.py:stop" 引用
    human: Any = None                 # None/False=跳过人在环；dict=框架在 episode 边界直接问人
    writes: str = ""
    name: str = ""

    def render_system(self, data: dict, base_dir: str = "") -> str:
        from .refs import looks_like_callable_ref, resolve_attr
        s = self.system
        if isinstance(s, str) and base_dir and looks_like_callable_ref(s):
            s = resolve_attr(s, base_dir, what="system")
        text = _invoke_flexible(s, data) if callable(s) else s
        return str(text or "")

    def render_instruction(self, data: dict, fallback: str = "", *, base_dir: str = "") -> str:
        from .refs import looks_like_callable_ref, resolve_callable
        inst = self.instruction
        if isinstance(inst, str) and inst.strip():
            if base_dir and looks_like_callable_ref(inst):
                fn = resolve_callable(inst, base_dir, what="每轮指令")
                return str(_invoke_flexible(fn, data) or "")
        if callable(inst):
            return str(_invoke_flexible(inst, data) or "")
        return str(inst or fallback or "")

    def tools_for(self, data: dict, *, base_dir="", env=None, io=None) -> list:
        from .refs import resolve_callable
        t = self.tools
        if t is None:
            return []
        if isinstance(t, str):
            fn = resolve_callable(t, base_dir, what="工具表")
            return list(_invoke_flexible(fn, data, env, io) or [])
        if callable(t):
            return list(_invoke_flexible(t, data, env, io) or [])
        return list(t or [])


@dataclass
class Role:
    """多角色协作中的一个角色。"""

    name: str
    system: Any = ""
    skills: tuple = ()
    tools: Any = None
    submit: dict = field(default_factory=dict)
    scope: str = "LLM1"
    temperature: float = 0.1
    max_tokens: int = 2048
    max_rounds: int = 6
    submit_name: str = ""

    def tool_name(self) -> str:
        return self.submit_name or f"{self.name}_submit"

    def render_system(self, data: dict, base_dir: str = "") -> str:
        from .refs import looks_like_callable_ref, resolve_attr
        s = self.system
        if isinstance(s, str) and base_dir and looks_like_callable_ref(s):
            s = resolve_attr(s, base_dir, what=f"角色「{self.name}」的 system")
        text = _invoke_flexible(s, data) if callable(s) else s
        return str(text or "")


@dataclass
class CollabSpec:
    """多角色互馈声明。"""

    roles: Sequence[Role]
    rounds: int = 3
    max_no_improvement: int = 2
    gate: Any = None
    stop: Any = None
    goal: str = ""
    instruction: Any = None
    writes: str = ""
    deliverable_role: str = ""

    def producer(self) -> Role:
        if self.deliverable_role:
            for r in self.roles:
                if r.name == self.deliverable_role:
                    return r
        return self.roles[0]


@dataclass
class ScoreCard:
    """协作闸门的标准分数卡形状（框架读属性时仍按 duck-typing 读取）。"""

    hard_ok: bool
    quality: float = 0.0
    violations: list = field(default_factory=list)
    hard_violations: list = field(default_factory=list)
    metrics: dict = field(default_factory=dict)

    def render(self) -> str:
        lines = [f"硬约束：{'全过' if self.hard_ok else '未过'}；质量分 {self.quality:g}"]
        if self.metrics:
            lines.append("读数：" + "、".join(f"{k}={v}" for k, v in self.metrics.items()))
        bad = list(self.hard_violations or []) + list(self.violations or [])
        for x in bad[:4]:
            lines.append(f"- {x}")
        return "\n".join(lines)


@dataclass
class Step:
    """流程中的一步（`name` 是身份键，`display` 是界面展示文案）。"""

    name: str
    kind: str = ""
    paradigm: str = ""
    label: str = ""
    needs: tuple = ()
    sees: tuple = ()
    gives: tuple = ()
    run: Any = None
    code: str = ""
    agent: "AgentSpec | None" = None
    collab: "CollabSpec | None" = None
    confirm_ref: str = ""
    deliverable: bool = False
    deliverables: tuple = ()
    console: bool = False
    optional: bool = False
    retry: int = 0
    default: Any = None
    note: str = ""
    skill: str = ""
    refresh: str = ""            # verifier 槽位引用
    deliver: str = ""            # gated-loop 判别通过后的交付动作引用

    def __post_init__(self) -> None:
        self.validate()

    @property
    def executor(self) -> str:
        if self.collab is not None:
            return "collab"
        if self.agent is not None:
            return "llm"
        if str(self.paradigm or "").strip() == "confirm":
            return "confirm"
        return "code"

    @property
    def paradigm_name(self) -> str:
        explicit = str(self.paradigm or "").strip()
        if explicit:
            return explicit
        return {"code": "code", "llm": "agent", "collab": "collab", "confirm": "confirm"}[self.executor]

    @property
    def display(self) -> str:
        return str(self.label or self.name)

    def resolve_run(self, base_dir=""):
        from .refs import resolve_callable
        if callable(self.run):
            return self.run
        if not self.code:
            raise KernelError(f"步骤「{self.name}」是 code 类型，但没有 run 或 code")
        return resolve_callable(self.code, base_dir, what=f"步骤「{self.name}」的代码")

    def resolve_refresh(self, base_dir=""):
        from .refs import resolve_callable
        if not str(self.refresh or "").strip():
            return None
        return resolve_callable(self.refresh, base_dir, what=f"步骤「{self.name}」的 verifier")

    def resolve_deliver(self, base_dir=""):
        from .refs import resolve_callable
        if not str(self.deliver or "").strip():
            return None
        return resolve_callable(self.deliver, base_dir, what=f"步骤「{self.name}」的 deliver")

    def resolve_refresh_note(self, base_dir=""):
        ref = str(self.refresh or "").strip()
        if ":" not in ref:
            return None
        from .refs import resolve_attr
        try:
            fn = resolve_attr(ref.rpartition(":")[0] + ":note", base_dir,
                              what=f"步骤「{self.name}」的 verifier 措辞")
        except KernelError:
            return None
        return fn if callable(fn) else None

    def validate(self) -> None:
        if not str(self.name or "").strip():
            raise KernelError("Step.name 不能为空")
        if self.deliverables:
            if any(not (d or {}).get("optional") for d in self.deliverables):
                self.deliverable = True
            for d in self.deliverables:
                if not isinstance(d, dict) or not str(d.get("file") or "").strip():
                    raise KernelError(f"步骤「{self.name}」的 deliverables 每项都要有 file")
        if self.kind and self.kind not in STEP_KINDS:
            raise KernelError(f"步骤「{self.name}」的 kind={self.kind!r} 不合法（{STEP_KINDS}）")
        if self.kind and self.kind != self.executor:
            raise KernelError(
                f"步骤「{self.name}」声明 kind={self.kind}，但实际执行体是 {self.executor}")
        if self.executor == "code":
            if callable(self.run) and self.code:
                raise KernelError(f"步骤「{self.name}」的 run 与 code 只能给一个")
            if not (callable(self.run) or str(self.code or "").strip()):
                raise KernelError(f"步骤「{self.name}」是 code 类型，但没有 run 或 code")
        elif self.code:
            raise KernelError(f"步骤「{self.name}」的 code= 只能用于 code 步")
        if self.paradigm_name in ("agent", "gated-loop") and not isinstance(self.agent, AgentSpec):
            raise KernelError(f"步骤「{self.name}」的 agent 必须是 AgentSpec")
        if self.refresh and not self.agent:
            raise KernelError(f"步骤「{self.name}」写了 verifier/refresh，但它不是模型步骤")
        if self.executor == "collab":
            if not isinstance(self.collab, CollabSpec) or not self.collab.roles:
                raise KernelError(f"步骤「{self.name}」的 collab 至少要有一个角色")
        para = self._paradigm()
        if para is None:
            from ..paradigms import names as _paradigm_names
            raise KernelError(
                f"步骤「{self.name}」的 paradigm={self.paradigm_name!r} 未注册"
                f"（已注册：{'、'.join(_paradigm_names())}）")
        if para.executor != self.executor:
            raise KernelError(
                f"步骤「{self.name}」的 paradigm={para.name} 要求 {para.executor} 执行体，"
                f"但实际传的是 {self.executor}")

    def _paradigm(self):
        try:
            from ..paradigms import get as _get
        except Exception:
            return None
        return _get(self.paradigm_name)

    def decl(self) -> StepDecl:
        a = self.agent
        return StepDecl(
            name=self.name,
            kind=self.executor,
            deliverables=tuple(dict(d) for d in (self.deliverables or ())),
            episodes=int(getattr(a, "episodes", 1) or 1),
            writes=str(getattr(a, "writes", "") or ""),
            paradigm=self.paradigm_name,
            label=self.display,
        )

    def meta(self) -> dict:
        return {
            "name": self.name,
            "label": self.display,
            "paradigm": self.paradigm_name,
            "kind": self.executor,
            "deliverable": bool(self.deliverable),
            "deliverables": [d.get("file") for d in self.deliverables],
            "console": bool(self.console),
            "skill": self.skill,
            "note": self.note,
        }


@dataclass
class Workflow:
    """按顺序推进的声明式流程（不含执行期可变状态改写）。"""

    steps: Sequence[Step]
    name: str = ""
    description: str = ""
    base_dir: str = ""
    env: Any = None

    def __post_init__(self) -> None:
        self.steps = list(self.steps or [])
        if not self.steps:
            raise KernelError("Workflow 至少要有一个 Step")
        seen = set()
        for s in self.steps:
            s.validate()
            if s.name in seen:
                raise KernelError(f"步骤名重复：{s.name!r}（步骤名是归因的键）")
            seen.add(s.name)
        if self.base_dir:
            self._check_refs()

    def _check_refs(self) -> None:
        """加载期只检查文件存在与 AST 导出符号，绝不 import/exec 任务模块。"""
        from .refs import check_export, check_ref, looks_like_callable_ref, looks_like_path
        for s in self.steps:
            if s.code:
                check_export(str(s.code), self.base_dir, what=f"步骤「{s.name}」的代码")
            if s.refresh:
                check_export(str(s.refresh), self.base_dir, what=f"步骤「{s.name}」的 verifier")
            if s.deliver:
                check_export(str(s.deliver), self.base_dir, what=f"步骤「{s.name}」的 deliver")
            if s.confirm_ref:
                check_export(str(s.confirm_ref), self.base_dir, what=f"步骤「{s.name}」的 confirm")
            a = s.agent
            if a is None:
                continue
            if str(a.prompt or "").endswith((".md", ".txt")):
                check_ref(a.prompt, self.base_dir, what=f"步骤「{s.name}」的提示词")
            elif looks_like_callable_ref(a.prompt):
                check_export(a.prompt, self.base_dir, what=f"步骤「{s.name}」的提示词")
            if isinstance(a.output, str) and a.output.strip():
                check_export(a.output, self.base_dir, what=f"步骤「{s.name}」的输出契约")
            if isinstance(a.system, str) and looks_like_callable_ref(a.system):
                check_export(a.system, self.base_dir, what=f"步骤「{s.name}」的 system")
            if isinstance(a.stop_when, str) and a.stop_when.strip():
                check_export(a.stop_when, self.base_dir, what=f"步骤「{s.name}」的停止判据")
            if isinstance(a.tools, str):
                check_export(a.tools, self.base_dir, what=f"步骤「{s.name}」的工具表")
            if isinstance(a.instruction, str) and looks_like_callable_ref(a.instruction):
                check_export(a.instruction, self.base_dir, what=f"步骤「{s.name}」的每轮指令")
            for entry in (a.skills or ()):
                if looks_like_path(entry):
                    check_ref(entry, self.base_dir, what=f"步骤「{s.name}」的技能手册")
            c = s.collab
            if c is not None:
                for r in c.roles:
                    if isinstance(r.system, str) and looks_like_callable_ref(r.system):
                        check_export(r.system, self.base_dir, what=f"角色「{r.name}」的 system")
                    if isinstance(r.tools, str) and r.tools.strip():
                        check_export(r.tools, self.base_dir, what=f"角色「{r.name}」的工具表")

    @property
    def plan(self) -> list:
        return [s.name for s in self.steps]

    @property
    def meta(self) -> list:
        return [s.meta() for s in self.steps]

    def step(self, name: str) -> Step:
        for s in self.steps:
            if s.name == name:
                return s
        raise KernelError(f"流程里没有步骤 {name!r}（有：{'、'.join(self.plan)}）")

    def producer_of(self, key: str) -> str:
        for s in self.steps:
            if key in (s.gives or ()):
                return s.name
        return ""

    def producers_map(self) -> dict:
        out = {}
        for s in self.steps:
            for key in (s.gives or ()):
                out.setdefault(str(key), s.name)
        return out

    def run(self, ctx, *, plan: bool = True):
        from ..runtime.engine import run_workflow
        try:
            return run_workflow(self, ctx, plan=plan)
        finally:
            self._teardown(ctx)

    def _teardown(self, ctx) -> None:
        close = getattr(self.env, "close", None)
        if not callable(close):
            return
        try:
            close()
        except Exception as e:                  # noqa: BLE001
            try:
                ctx.progress(f"⚠️ 收尾（env.close）没成功：{type(e).__name__}: {e}", "problem")
            except Exception:                   # noqa: BLE001
                pass


@dataclass
class Variant:
    """同一任务的一套变体配置（工具目录 + 会话工作目录）。"""

    key: str
    label: str = ""
    id: str = ""
    workdir: str = ""
    tool_dir: Any = None
    description: str = ""

    def resolve_id(self, task_id: str) -> str:
        return self.id or f"{task_id}_{self.key}"

    def resolve_workdir(self, task_id: str) -> str:
        return self.workdir or f"{self.resolve_id(task_id)}_work"
