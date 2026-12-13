# framework/kernel/spec.py
"""声明式工作流的"形状"：Task / Workflow / Step / AgentSpec / CollabSpec / Role /
ScoreCard / Variant。

本文件**只有数据结构**：不做 I/O、不碰 ctx、不 import server、不调模型。
执行逻辑在 `framework/kernel/engine.py`（驱动）、`agent.py`（单模型步骤）、
`collab.py`（多模型协作步骤）、`console.py`（程序执行与终端流）。

为什么要这一层
--------------
任务不是 `run(ctx)` 大函数：步骤是字符串、执行器由任务自己写、步骤之间靠闭包变量时，
框架除了 `run(ctx)` 什么都不知道 —— 不知道哪一步是代码、哪一步要模型、哪一步会产出
交付物、哪一步在跑外部程序。这里把这四件事都变成**数据**，框架和前端都能直接消费。

三条约定
--------
1. **步骤名唯一且非空**：右栏、事件归属、数据归因全靠它当键。
2. **`delivers` 是"这一步会写哪些键"的声明，框架当场兑现**（内部字段叫 `Step.gives`；给
   用户看的文案一律写 `delivers`，别让人去找一个 yaml 里不存在的键）：这一步跑完，声明过
   却没出现的键当场失败（`optional` / `default` 的步骤按各自语义吸收）。它同时用于缺键
   报错时的"应该由谁产出"与 task_state 对账。真正写数据走 return 或 `io.put()`。
3. **产物只在 `deliverables` 里声明一处**：框架按它自动登记到右栏、按它核对文件；
   右栏给不给展开控件由 `deliverable` 派生（非 optional 的声明 ⇒ 一定有产物 ⇒ 给控件）。
   步骤代码只许 `io.deliver(名字)` 点名，不许自造 label、不许登记没声明过的文件。
   （没有交付物的步骤不保留展开控件 —— 这是产品要求，不是样式偏好。）
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Sequence

__all__ = [
    "KernelError",
    "StepInputMissing",
    "StepFailed",
    "SkillNotFound",
    "VariantError",
    "AgentSpec",
    "Role",
    "CollabSpec",
    "ScoreCard",
    "Step",
    "StepDecl",
    "Workflow",
    "Variant",
    "Task",
    "STEP_KINDS",
]


# ============================================================ 异常
class KernelError(Exception):
    """内核层的所有可预期错误都从这里派生，消息必须是人话（能直接播给用户看）。"""


class StepInputMissing(KernelError):
    """某一步声明的输入没拿到。消息里必须点名：缺哪个键、应该由哪一步产出。"""


class StepFailed(KernelError):
    """某一步执行失败且策略是 raise（默认）。消息里带原始异常类型。"""


class SkillNotFound(KernelError):
    """技能文件找不到。列出搜过的路径，别只说"没有"。"""


class VariantError(KernelError):
    """变体声明不合法（重名、缺 workdir、id 撞车）。"""


# ============================================================ 步骤执行器声明
STEP_KINDS = ("code", "llm", "collab")


@dataclass(frozen=True)
class StepDecl:
    """一步的**只读声明**（`io.decl()` / `io.flow()` 返回的就是它）。

    为什么要有这一层：步骤代码经常需要"本步声明了哪些产物 / 给了几轮预算"，别去摸
    `io.step.deliverables`、`io.step.agent.episodes` —— 那是直接摸框架的 `Step` 对象
    （改一个字段名就静默失效）。这里只暴露**声明本身**，`Step` 内部
    怎么实现与任务无关；前端 meta 与任务读到的也是同一份。
    """

    name: str
    kind: str
    deliverables: tuple = ()        # ({"file","label","optional"}, …)
    episodes: int = 1
    writes: str = ""

    def files(self, *, optional=None):
        """声明的文件名。`optional=True/False` 只看那一类；不给 = 全部。"""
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
    """一步里"交给单个模型"的那部分：说什么、能调什么、要回什么、用哪个模型。

    system   : 字符串，或 callable(data) -> str（要按当前数据拼提示词时用）
    prompt   : 任务书文件（"flow/2_decide/prompt.md"，相对 Workflow.base_dir）。框架按
               prompt → system(data) → skills 的顺序拼成 system prompt：文件放静态口径，
               callable 放随数据变化的那部分，手册最后（小节标题紧跟着它的正文）。
    skills   : 技能名（不带 .md），或 "flow/2_decide/skill/manual.md" 这样的文件引用。
               名字形态先找任务包的 `skill/`，再找全局 `skills/`；文件形态直接读。
               框架负责读文件、拼进 system，并在技能多于一页时挂一个 `load_skill`
               工具做渐进式披露 —— 任务不自己写这一段。
    tools    : ToolSpec 列表、callable(data) -> 列表，或 "flow/2_decide/tool/llm_tools.py:make_tools"
               （文件里注册工具；声明了 Workflow.context 时工厂收 (data, **context)）。
    output   : contract.Record 或 None。
               - 给了 Record  → 走参数补丁语义，返回经契约校验的字段字典；
               - 给了 None    → 走"工具提交"语义，返回工具写进草稿 state 的字典
                                （这是**一等接口**，不需要借 base_state 自己接）。
    writes   : 结果写进数据的哪个键；留空 = 用步骤名。结果本身是 dict 时按键合并。
    """

    system: "str | Callable[[dict], str]"
    prompt: str = ""                # 任务书 .md 的引用（相对 Workflow.base_dir）
    skills: tuple = ()
    tools: Any = None
    output: Any = None
    instruction: Any = ""          # str | callable(data) -> str；留空则用步骤 note
    scope: str = "LLM1"
    temperature: float = 0.1
    max_tokens: int = 1024
    max_rounds: int = 6
    max_attempts: int = 2
    stream: bool = False
    timeout: float = 600.0      # 单次请求超时；全断面校核可能几十秒，取值不能太紧
    episodes: int = 1           # 一个 agent 步跑几轮：每轮重算指令与上下文
    # `refresh:` 多久跑一次：`episode`（默认）= episode 之间；`round` = 每次工具调用之后。
    # 一次工具往返 = 一个 `max_rounds` 循环（几十轮）：只按"一个 episode 一次"，模型
    # 在一个 episode 里从头到尾看不见自己刚测出来的结论，只能凭那条已经掉出窗口的
    # assistant 文本回忆 —— 于是"重新规划"变成"重新想一遍"。
    # `round` 的那次不重算指令（system 已经定了），只往对话里插一条"事实更新"。
    refresh_every: str = "episode"
    # ---- 迭代范式的三条硬预算（治"看起来卡死"与"白烧 token"，见 docs/11 §9.12）----
    heartbeat: float = 15.0     # 生成期间每 N 秒播一条心跳（0=关）
    episode_timeout: float = 0.0    # 单个 episode 的时间预算（秒）；0=不限
    deadline: float = 0.0       # 整个 agent 步的时间预算（秒）；0=不限
    progress: tuple = ()        # 哪些工具算"提交了新事实"；空=不检查进展
    nudge_after: int = -1       # 连着几轮只读不交卷就提醒；-1=用框架默认，0=关掉
    # "已经不用再改了"的**确定性**判据。留空＝只靠模型自己决定何时收手，
    # 于是会出现"工具已报无 NG、模型还继续想 5 轮"。给了它，
    # 每次工具调用后与每轮之间都会问一次，一旦为真立刻收束。
    stop_when: Any = None       # callable(io, h) -> bool
    writes: str = ""
    name: str = ""

    def render_system(self, data: dict) -> str:
        text = self.system(data) if callable(self.system) else self.system
        return str(text or "")

    def render_instruction(self, data: dict, fallback: str = "", *, base_dir: str = "") -> str:
        inst = self.instruction
        if isinstance(inst, str) and inst.strip():
            from .refs import looks_like_callable_ref, resolve_callable
            if looks_like_callable_ref(inst):
                fn = resolve_callable(inst, base_dir, what="每轮指令")
                return str(fn(data) or "")
        if callable(inst):
            return str(inst(data) or "")
        return str(inst or fallback or "")

    def tools_for(self, data: dict, *, base_dir="", env=None, io=None) -> list:
        """工具工厂：`make_tools(data, env, io)`（门面 io 也一并递进去）。

        io 只在**工厂运行时**可用（每次 agent 步一份）：工具想"问人 / 登记产物 /
        检查中止"时用它；不要把它存到 env 上（那是跨步单例，会串）。
        """
        if self.tools is None:
            return []
        if callable(self.tools):
            return list(self.tools(data, env, io) or [])
        if isinstance(self.tools, str):
            from .refs import resolve_callable
            fn = resolve_callable(self.tools, base_dir, what="工具表")
            return list(fn(data, env, io) or [])
        return list(self.tools)


@dataclass
class Role:
    """多模型协作里的一个角色。

    submit: {字段名: 说明}。给了就由**框架**生成一个提交工具（工具名默认
            f"{name}_submit"），模型必须调它交结果 —— 不再靠 prompt 铁律。
            留空则该角色只回正文（适合"只给意见、不交结构化结果"的角色）。
    """

    name: str
    system: "str | Callable[[dict], str]"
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

    def render_system(self, data: dict) -> str:
        text = self.system(data) if callable(self.system) else self.system
        return str(text or "")


@dataclass
class CollabSpec:
    """一步里"交给多个模型协作"的那部分。

    循环形状只有一种：**每轮每个角色依次发言一次**，后一个角色看得到本轮前面所有发言
    （互馈）。产出者（`deliverable_role`，缺省 `roles[0]`）的提交进 payload 并被闸门判，
    其余角色的提交进 transcript、下一轮念给产出者听。两角色互馈的 actor/critic 是它，
    一个产出者 + N 个评审也是它。

    想要"每个角色只发言一次"的流水线，就写 `rounds: 1` —— 那是同一个循环的退化情形，
    不需要第二种语义。（这里曾经有个 `pattern: debate|relay` 键：schema 校验它、
    `CollabSpec` 存它，执行器从不读它，写 `relay` 得到的行为与 `debate` 完全一样。
    空转键比报错更难查，所以删了。）

    gate : callable(payload) -> `ScoreCard`（可选）。给了就每轮对这一轮的产出判一次，
           没给就是纯 LLM 协作（**这是与旧两角色闭环最大的区别：闸门可空**）。
    stop : callable(state) -> str|None。返回非空字符串就是停机理由。
    """

    roles: Sequence[Role]
    rounds: int = 3
    max_no_improvement: int = 2
    gate: Any = None
    stop: Any = None
    goal: str = ""
    instruction: Any = None     # callable(role_name, round, transcript, state) -> str
    writes: str = ""
    deliverable_role: str = ""  # 产出者角色名，默认 roles[0]

    def producer(self) -> "Role":
        if self.deliverable_role:
            for r in self.roles:
                if r.name == self.deliverable_role:
                    return r
        return self.roles[0]


@dataclass
class ScoreCard:
    """`collab.gate(payload)` 该回什么 —— 闸门那张「分数卡」的**规范形状**。

    框架只读这几样（`kernel/collab.py`），别的字段它不看：

        hard_ok            硬约束过没过（排名第一位，比质量分优先）
        quality            质量分（越大越好；"本轮有没有改进"就看排名）
        violations /
        hard_violations    违规明细（条数参与排名，越少越好）
        metrics            读数 dict（播报那一行用，最多列 4 个）
        render()           给**下一轮模型**看的文本卡（可选：没有就退回 str）

    为什么住在框架里：这张卡以前只有 `collab.py` 的一串 getattr 当协议，没有类型、
    没有文档，第一个写 collab 步的人只能去执行器里考古。它是框架协议的一部分，
    所以定义在这里，任务侧 `from framework.api import ScoreCard`。

    框架读它时仍然走 getattr 而不是 isinstance —— 真实任务的闸门通常回一个**更富**的
    对象（比如带约束集的判据结果），只要这几样名字对得上就认。这张 dataclass 是
    "最小且够用"的那一份，不是准入门槛。
    """

    hard_ok: bool
    quality: float = 0.0
    violations: list = field(default_factory=list)
    hard_violations: list = field(default_factory=list)
    metrics: dict = field(default_factory=dict)

    def render(self) -> str:
        """给下一轮角色看的文本卡：先说结论，再列还能改什么。"""
        lines = [f"硬约束：{'全过' if self.hard_ok else '未过'}；质量分 {self.quality:g}"]
        if self.metrics:
            lines.append("读数：" + "、".join(f"{k}={v}" for k, v in self.metrics.items()))
        bad = list(self.hard_violations or []) + list(self.violations or [])
        for x in bad[:4]:
            lines.append(f"- {x}")
        return "\n".join(lines)


@dataclass
class Step:
    """流程里的一步。

    三种执行器（按传了哪个字段自动判定，也可以用 kind 显式写死）：
        run     → 纯硬编码（kind="code"）
        agent   → 单模型（kind="llm"；flow.yaml 里 `type: agent` 与 `type: llm` 同义）
        collab  → 多模型协作（kind="collab"）

    界面相关（框架据此外发 task_plan.meta，前端据此渲染）：
        deliverables → 这一步会产出哪些文件（**产物声明的唯一一处**，见下）
        deliverable  → 这一步一定有产物（右栏才给展开控件；由非 optional 的 deliverables 派生）
        console      → 这一步会跑硬编码程序（前端给"命令行"入口）

    产物只声明在这里（flow.yaml 的 deliverables），代码里只许"点名"：
        每项 {"file", "label", "optional"}；框架在步骤成功后自动登记到右栏，
        非 optional 的缺文件即 `StepFailed`；optional 的（重导／重出那一版才有）
        缺了就跳过，不算失败。

    容错：
        optional → 失败不阻断后续（默认阻断）
        retry    → 失败重试次数
        default  → 失败时写进数据的兜底值（dict），写之前会播一条 problem 级消息
    """

    name: str
    kind: str = ""
    needs: tuple = ()
    sees: tuple = ()            # 模型上下文（与 needs 解耦）；空 = 同 needs
    gives: tuple = ()
    run: Any = None             # 硬编码步骤的实现（内联函数）；与 `code=` 二选一
    code: str = ""              # 硬编码步骤的实现（引用）："flow/1_input/step.py:run" 或 "包.模块:函数"
    agent: "AgentSpec | None" = None
    collab: "CollabSpec | None" = None
    deliverable: bool = False
    deliverables: tuple = ()    # ({"file","label","optional"}, …)：产物声明的唯一一处
    console: bool = False
    optional: bool = False
    retry: int = 0
    default: Any = None
    note: str = ""
    skill: str = ""          # 只用于界面提示（"这一步参考了哪份手册"）
    refresh: str = ""        # 生命周期钩子：每个模型轮次开始前重算"该给模型看的事实"
    park: str = ""           # 等人的时候怎么把本步占着的资源收起来（见 StepIO.parked）

    def __post_init__(self) -> None:
        # 当场校验：写错一步就在 import 期炸，而不是跑到一半才发现
        self.validate()

    # ---------------- 派生属性 ----------------
    @property
    def executor(self) -> str:
        """真正会被用的执行器。显式 kind 只做校验，不让它跟字段打架。"""
        if self.collab is not None:
            return "collab"
        if self.agent is not None:
            return "llm"
        return "code"

    def resolve_run(self, base_dir=""):
        """硬编码步骤的可调用入口：内联 `run=` 优先，否则解析 `code=` 引用。"""
        if callable(self.run):
            return self.run
        if not self.code:
            raise KernelError(f"步骤「{self.name}」是 code 类型，但没有 run 或 code")
        from .refs import resolve_callable
        return resolve_callable(self.code, base_dir, what=f"步骤「{self.name}」的代码")

    def resolve_refresh(self, base_dir=""):
        """轮次刷新钩子 `refresh: 文件:函数` → callable；没声明返回 None。"""
        if not str(self.refresh or "").strip():
            return None
        from .refs import resolve_callable
        return resolve_callable(self.refresh, base_dir,
                                what=f"步骤「{self.name}」的 refresh")

    def resolve_refresh_note(self, base_dir=""):
        """与 `refresh` **同一个文件**里的 `note(io, env, before, after) -> str`；没有则 None。

        这是"每轮事实卡"的措辞出口：`refresh` 已经把新事实算出来了，但并进运行态的是
        机器形状（`{"verdict": {…}}`），直接甩给模型读不出人话。措辞是领域知识 ⇒ 留在任务
        侧，与 `system.py` / `instruction.py` 一样按文件夹自动发现 —— 不再加一个 yaml 键
        （文件已经由 `refresh:` 指名了，多写一遍只会多一个写错的地方）。
        """
        ref = str(self.refresh or "").strip()
        if ":" not in ref:
            return None
        from .refs import resolve_callable
        try:
            fn = resolve_callable(ref.rpartition(":")[0] + ":note", base_dir,
                                  what=f"步骤「{self.name}」的 refresh 措辞")
        except KernelError:                 # 同文件没写 note —— 正常情况，退回框架的通用比对
            return None
        return fn if callable(fn) else None

    def resolve_park(self, base_dir=""):
        """`park: 文件:函数` → callable；没声明返回 None。

        约定：`park(io, env)` 把本步占着的资源收起来，并**返回**一个"怎么恢复"的可调用
        对象（返回 None = 不必恢复）。为什么"收"由任务点名、"成对"由框架保证：收不收取决于
        这次要等多久（一次人在环可能连问几轮，每轮都重启常驻进程会把等待变成几十秒），
        而"收了忘了起"是会真出事的错 —— 见 `StepIO.parked()`。
        """
        if not str(self.park or "").strip():
            return None
        from .refs import resolve_callable
        return resolve_callable(self.park, base_dir,
                                what=f"步骤「{self.name}」的 park")

    def validate(self) -> None:
        if not str(self.name or "").strip():
            raise KernelError("Step.name 不能为空")
        if self.deliverables:
            # 非 optional 的声明 ⇒ 这一步必然产出文件 ⇒ 右栏给展开控件（点开不会是空的）。
            # 只有 optional 声明（重导/重出那一版才有）不改变界面：空着就别给控件。
            if any(not (d or {}).get("optional") for d in self.deliverables):
                self.deliverable = True
            for d in self.deliverables:
                if not isinstance(d, dict) or not str(d.get("file") or "").strip():
                    raise KernelError(f"步骤「{self.name}」的 deliverables 每项都要有 file")
        if self.kind and self.kind not in STEP_KINDS:
            raise KernelError(f"步骤「{self.name}」的 kind={self.kind!r} 不合法（{STEP_KINDS}）")
        if self.kind and self.kind != self.executor:
            raise KernelError(
                f"步骤「{self.name}」声明 kind={self.kind}，但实际传的是 "
                f"{self.executor} 的执行器（run/agent/collab 三选一）")
        if self.executor == "code":
            if callable(self.run) and self.code:
                raise KernelError(f"步骤「{self.name}」的 run 与 code 只能给一个")
            if not (callable(self.run) or str(self.code or "").strip()):
                raise KernelError(f"步骤「{self.name}」是 code 类型，但没有 run 或 code")
        elif self.code:
            raise KernelError(f"步骤「{self.name}」的 code= 只能用于 code 步")
        if self.executor == "llm" and not isinstance(self.agent, AgentSpec):
            raise KernelError(f"步骤「{self.name}」的 agent 必须是 AgentSpec")
        if self.refresh and self.executor != "llm":
            raise KernelError(
                f"步骤「{self.name}」写了 refresh:，但 refresh 只对 agent 步有意义"
                f"（这一步是 {self.executor} 步；code 步自己控制循环，直接调就行）")
        if self.executor == "collab":
            if not isinstance(self.collab, CollabSpec) or not self.collab.roles:
                raise KernelError(f"步骤「{self.name}」的 collab 至少要有一个角色")

    def decl(self) -> StepDecl:
        """只读声明（步骤代码通过 `io.decl()` 拿到的是这个，不是 `Step` 本身）。"""
        a = self.agent
        return StepDecl(
            name=self.name,
            kind=self.executor,
            deliverables=tuple(dict(d) for d in (self.deliverables or ())),
            episodes=int(getattr(a, "episodes", 1) or 1),
            writes=str(getattr(a, "writes", "") or ""),
        )

    def meta(self) -> dict:
        return {
            "name": self.name,
            "kind": self.executor,
            "deliverable": bool(self.deliverable),
            "deliverables": [d.get("file") for d in self.deliverables],
            "console": bool(self.console),
            "skill": self.skill,
            "note": self.note,
        }


@dataclass
class Workflow:
    """一条按顺序推进的流程。动作只有一件：`run(ctx)`。

    故意**不**做 DAG / 并行 / 条件跳转：这些能力一旦进来，右栏"一步一行"的
    呈现、事件的步骤归属、中止的生效点全都要重设计。需要分支就在 step.run 里
    自己判 —— 那属于业务，不属于骨架。
    """

    steps: Sequence[Step]
    name: str = ""
    description: str = ""
    base_dir: str = ""                       # 步骤凭依物（flow/<step>/step.py、prompt.md…）的根
    env: Any = None                          # 运行期环境：由 task.yaml 的 `env:` 装配，框架原样传
    teardown: Any = None                     # 生命周期钩子：整条流程跑完（含异常/中止）后必调一次

    def __post_init__(self) -> None:
        self.steps = list(self.steps or [])
        if not self.steps:
            raise KernelError("Workflow 至少要有一个 Step")
        seen = set()
        for s in self.steps:
            s.validate()
            if s.name in seen:
                raise KernelError(f"步骤名重复：{s.name!r}（步骤名是右栏与数据归因的键）")
            seen.add(s.name)
        if self.teardown is not None and not callable(self.teardown):
            raise KernelError("Workflow.teardown 必须是 callable(env)")
        if self.base_dir:
            self._check_refs()

    def _check_refs(self) -> None:
        """声明期校验：路径形态的凭依物必须存在（模块形态留到 import 时）。"""
        from .refs import check_ref, looks_like_callable_ref, looks_like_path
        if self.teardown and isinstance(self.teardown, str):
            check_ref(self.teardown.split(":")[0], self.base_dir, what="teardown")
        for s in self.steps:
            if s.code:
                check_ref(str(s.code).split(":")[0], self.base_dir, what=f"步骤「{s.name}」的代码")
            if s.refresh:
                check_ref(str(s.refresh).split(":")[0], self.base_dir,
                          what=f"步骤「{s.name}」的 refresh")
            a = s.agent
            if a is None:
                continue
            check_ref(a.prompt, self.base_dir, what=f"步骤「{s.name}」的提示词") \
                if str(a.prompt or "").endswith((".md", ".txt")) else None
            if isinstance(a.tools, str):
                check_ref(a.tools.split(":")[0], self.base_dir, what=f"步骤「{s.name}」的工具表")
            if isinstance(a.instruction, str) and looks_like_callable_ref(a.instruction):
                check_ref(a.instruction.split(":")[0], self.base_dir,
                          what=f"步骤「{s.name}」的每轮指令")
            for entry in (a.skills or ()):
                if looks_like_path(entry):
                    check_ref(entry, self.base_dir, what=f"步骤「{s.name}」的技能手册")

    # ---------------- 只读视图 ----------------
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
        """哪个步骤声明了会产出这个键（缺输入时用来写"应该由谁产出"）。"""
        for s in self.steps:
            if key in (s.gives or ()):
                return s.name
        return ""

    def producers_map(self) -> dict:
        """{数据键: 步骤名}：缺输入时 TaskData 靠它写出"应该由哪一步产出"。"""
        out = {}
        for s in self.steps:
            for key in (s.gives or ()):
                out.setdefault(str(key), s.name)
        return out

    def run(self, ctx, *, plan: bool = True):
        from .engine import run_workflow       # 延迟导入：spec 不做 I/O
        try:
            return run_workflow(self, ctx, plan=plan)
        finally:
            self._teardown(ctx)

    def _teardown(self, ctx) -> None:
        """跑完必做一次的清理（关子进程、还锁…）。失败只播一条，不盖住真正的结果。

        钩子收 **env**（不是 ctx）：收尾要关的是任务自己在 env 上挂的 worker/面板，
        框架不该把自己的 ctx 递给任务。
        """
        fn = self.teardown
        if fn is None:
            return
        if isinstance(fn, str):
            from .refs import resolve_callable
            fn = resolve_callable(fn, self.base_dir, what="teardown")
        try:
            fn(self.env)
        except Exception as e:                  # noqa: BLE001
            try:
                ctx.progress(f"⚠️ 收尾（teardown）没成功：{type(e).__name__}: {e}", "problem")
            except Exception:                   # noqa: BLE001
                pass


# ============================================================ 任务与变体
@dataclass
class Variant:
    """同一任务的一套"工具链 + 会话目录"组合。

    为什么要有它：同一个业务任务常常需要两套"工具链 + 会话目录"（例如一套连真实的
    CAD 环境、一套用假数据调模型）。这种关系是**一个任务 + 两个变体**，不是两个平级任务 ——
    平级会让流程/判据/表单分成两份真值，而且两个包能注册成同一个 id、后写的覆盖
    前写的，正式任务就从注册表里消失了。
    """

    key: str
    label: str = ""
    id: str = ""              # 默认 f"{task.id}_{key}"
    workdir: str = ""         # 默认 f"{id}_work"
    tool_dir: Any = None      # 相对任务包目录（str）或绝对路径（Path）
    description: str = ""

    def resolve_id(self, task_id: str) -> str:
        return self.id or f"{task_id}_{self.key}"

    def resolve_workdir(self, task_id: str) -> str:
        return self.workdir or f"{self.resolve_id(task_id)}_work"


@dataclass
class Task:
    """一个任务：一条流程（或一个能按上下文造流程的工厂）+ 若干变体。

    workflow 可以是 Workflow，也可以是 callable(ctx) -> Workflow —— 后者给变体用：
    变体之间的差别就是工具链目录不同，而工具目录要到运行时（ctx.tool_dir）才定。

    没有 `run(ctx)` 入口：任务只能经 `task.yaml` 注册，流程只能由 `flow.yaml` 声明。
    """

    id: str
    name: str
    description: str = ""
    workflow: Any = None
    skill: str = ""
    form_module: str = ""
    workdir: str = ""
    variants: dict = field(default_factory=dict)
    tags: tuple = ()
    version: int = 1

    def __post_init__(self) -> None:
        if not str(self.id or "").strip():
            raise KernelError("Task.id 不能为空")
        if self.workflow is None:
            raise KernelError(f"任务 {self.id} 没有 workflow（只能由 flow.yaml 装配）")
        if not callable(self.workflow) and not isinstance(self.workflow, Workflow):
            raise KernelError(f"任务 {self.id} 的 workflow 必须是 Workflow 或 callable(ctx)")
        keys = set()
        for key, v in (self.variants or {}).items():
            if not isinstance(v, Variant):
                raise KernelError(f"任务 {self.id} 的变体 {key} 必须是 Variant")
            if key in keys:
                raise VariantError(f"任务 {self.id} 变体重名：{key}")
            keys.add(key)
            if v.resolve_id(self.id) == self.id:
                raise VariantError(f"任务 {self.id} 的变体 {key} 不该和本体同名")

    # ---------------- 注册表条目 ----------------
    def entries(self, pkg_dir=None) -> dict:
        """展开成注册表条目：本体一条 + 每个变体一条。

        条目形状与注册表条目一致（id/name/description/skill/form_module/run），
        额外带 variant/tool_dir/workdir/pkg_dir —— server 只透传，不解释。
        """
        out = {
            self.id: self._entry(pkg_dir=pkg_dir, variant="", tool_dir=None,
                                 workdir=self.workdir or f"{self.id}_work",
                                 name=self.name, description=self.description),
        }
        for key, v in (self.variants or {}).items():
            tid = v.resolve_id(self.id)
            out[tid] = self._entry(
                pkg_dir=pkg_dir, variant=key, tool_dir=v.tool_dir,
                workdir=v.resolve_workdir(self.id),
                name=f"{self.name}（{v.label or key}）",
                description=v.description or self.description,
            )
        return out

    def _entry(self, *, pkg_dir, variant, tool_dir, workdir, name, description) -> dict:
        return {
            "id": self.id if not variant else self._variant_id(variant),
            "name": name,
            "description": description,
            "skill": self.skill,
            "form_module": self.form_module,
            "run": self._make_run(variant=variant, tool_dir=tool_dir, workdir=workdir),
            "workflow": self.workflow if not callable(self.workflow) else None,
            "variant": variant,
            "variant_of": "" if not variant else self.id,
            "tool_dir": tool_dir,
            "workdir": workdir,
            "pkg_dir": str(pkg_dir) if pkg_dir else "",
            "tags": list(self.tags),
            "version": self.version,
        }

    def _variant_id(self, key: str) -> str:
        return self.variants[key].resolve_id(self.id)

    def _make_run(self, *, variant, tool_dir, workdir):
        def _run(ctx):
            # 让步骤工厂与步骤代码都能拿到"这次跑的是哪个变体"，不靠全局量
            _bind(ctx, variant=variant, tool_dir=tool_dir, workdir=workdir)
            wf = self.workflow(ctx) if callable(self.workflow) else self.workflow
            if not isinstance(wf, Workflow):
                raise KernelError(
                    f"任务 {self.id} 的 workflow 工厂返回了 {type(wf).__name__}，不是 Workflow")
            return wf.run(ctx)

        _run.__name__ = f"run_{self.id}" + (f"_{variant}" if variant else "")
        _run.__doc__ = f"{self.name}（会话目录 {workdir}）"
        return _run


def _bind(ctx, **kw) -> None:
    """把变体信息挂到 ctx 上（假 ctx 也吃得下：setattr 不挑类型）。"""
    for k, v in kw.items():
        try:
            setattr(ctx, k, v)
        except Exception:                     # pragma: no cover - 只读 ctx 才会到这里
            pass