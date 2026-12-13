# framework/kernel/flow_schema.py
"""`flow.yaml` 的键白名单、归一化与校验 —— **唯一真源**。

集中在这里的原因：声明面的每一条约束都必须在加载期失败，不能留到运行时。
要守住的两类错误：

  · **空转键**：白名单里有点名、解析代码却不读它 —— 写了不报错也不生效，
    比报错更难查。所以**每个键要么真接线、要么不在白名单**；
  · **静默误读**：`needs: workdir`（标量）被 `tuple()` 拆成逐字符键。所以标量
    一律归一成元组，`sees ⊇ needs` 在加载期校验，`type: collab` / `variants:` 也在这里声明。

loader、脚手架、前端 manifest 读的都是这一份。
"""

from __future__ import annotations

from pathlib import Path

from . import refs
from .spec import CollabSpec, KernelError, Role

__all__ = [
    "TOP_KEYS", "STEP_KEYS", "MODEL_KEYS", "COLLAB_KEYS", "ROLE_KEYS", "VARIANT_KEYS",
    "STEP_TYPES", "REFRESH_EVERY", "check_keys", "as_tuple", "normalize_step",
    "normalize_collab",
]

TOP_KEYS = ("name", "description", "steps", "teardown")

# 步骤级白名单：**每个键都必须被解析代码真的读**。
# （prompt / instruction / tools / skill 不是 yaml 键：它们靠文件夹自动发现。）
STEP_KEYS = (
    "name", "type", "folder",
    "needs", "sees", "delivers",          # 数据契约
    "deliverables", "console", "note",    # 界面/产物
    "optional", "retry", "default",       # 容错
    "contract", "system", "stop_when", "refresh", "park", "model",   # agent 步 / 资源
    "collab",                             # collab 步
)

MODEL_KEYS = ("name", "temperature", "max_tokens", "max_rounds", "max_attempts",
              "stream", "writes", "scope", "timeout", "episodes", "refresh_every",
              "heartbeat", "episode_timeout", "deadline", "progress", "nudge_after")

COLLAB_KEYS = ("rounds", "max_no_improvement", "goal", "gate", "stop",
               "writes", "deliverable_role", "instruction", "roles")

ROLE_KEYS = ("name", "system", "system_file", "skills", "tools", "submit",
             "scope", "temperature", "max_tokens", "max_rounds", "submit_name")

VARIANT_KEYS = ("label", "id", "workdir", "tool_dir", "description")

# `agent` 与 `llm` 是同一种步型的两个写法（执行器只有一个，内部一律叫 `llm`，
# 见 `spec.STEP_KINDS`）。写 `agent` 是给任务作者看的口径 —— 这一步交给智能体；
# `llm` 留着是因为它更早、外部声明文件里还在用。两者行为完全一致，没有第二种语义。
STEP_TYPES = ("code", "agent", "llm", "collab")

# `model.refresh_every` 的两种口径。`episode`（默认）保持这一能力出现之前的行为：
# 事实只在 episode 之间搬回运行态。`round` = 每次工具往返之后都刷一次，并把
# "有什么不一样"作为一条用户消息插进对话（不重发 system）。
REFRESH_EVERY = ("episode", "round")

# `sees` 的特殊值：递全部（逐值截断），只用于排障
SEES_ALL = "all"


def check_keys(row: dict, allowed: tuple, where: str) -> None:
    """未知键当场报错（拼错的 `defualt:` 会让"有兜底"变成幻觉）。"""
    unknown = sorted(set(row) - set(allowed))
    if unknown:
        raise KernelError(f"{where} 有 flow.yaml 不认识的键：{unknown}"
                          f"（认识的：{'、'.join(allowed)}）")


def as_tuple(value, *, what: str) -> tuple:
    """`needs/sees/delivers` 的归一：字符串 = 一个键，列表 = 多个键。

    标量必须包成单元素：`tuple("workdir")` 会把它拆成逐字符键（`needs: workdir`）。
    """
    if value is None:
        return ()
    if isinstance(value, str):
        items = [value]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise KernelError(f"{what} 只收字符串或列表（收到 {type(value).__name__}：{value!r}）")
    out = []
    for it in items:
        s = str(it).strip()
        if not s:
            raise KernelError(f"{what} 里有空键（{value!r}）")
        if s not in out:
            out.append(s)
    return tuple(out)


def normalize_step(row: dict, index: int) -> dict:
    """校验并归一一步的公共字段。返回 {name, kind, needs, sees, gives, console...}。"""
    if not isinstance(row, dict):
        raise KernelError(f"flow.yaml 第 {index} 步不是映射：{row!r}")
    name = str(row.get("name") or "").strip()
    if not name:
        raise KernelError(f"flow.yaml 第 {index} 步缺 name")
    check_keys(row, STEP_KEYS, f"第 {index} 步「{name}」")

    kind = str(row.get("type") or "code").strip().lower()
    if kind not in STEP_TYPES:
        raise KernelError(f"步骤「{name}」的 type={kind!r} 不支持（{' / '.join(STEP_TYPES)}）")

    needs = as_tuple(row.get("needs"), what=f"步骤「{name}」的 needs")
    sees = as_tuple(row.get("sees"), what=f"步骤「{name}」的 sees")
    gives = as_tuple(row.get("delivers"), what=f"步骤「{name}」的 delivers")

    if SEES_ALL in needs or SEES_ALL in gives:
        raise KernelError(f"步骤「{name}」：`all` 只能用在 sees（`sees: all` 表示递全部）")
    if SEES_ALL in sees and len(sees) > 1:
        raise KernelError(f"步骤「{name}」：`sees: all` 不能和别的键混写（收到 {list(sees)}）")
    if sees and SEES_ALL not in sees:
        # sees ⊇ needs 的例外：本步**自己产出的**键不必给模型看（它还没算出来）。
        missing = [k for k in needs if k not in sees and k not in gives]
        if missing:
            raise KernelError(
                f"步骤「{name}」：sees 必须是 needs 的超集（模型可见范围不能小于数据依赖）。"
                f"缺：{missing}。要么补进 sees，要么写成 `sees: all`"
                f"（自己 delivers 的键不受这条约束）")

    # 执行器与声明面的一致性：写错的键不许静默失效
    if kind == "code":
        for bad in ("contract", "system", "stop_when", "refresh", "model", "collab"):
            if bad in row:
                raise KernelError(f"步骤「{name}」是 code 步，不该写 {bad}:"
                                  f"（要用轮次/契约就改成 type: agent）")
    if kind in ("agent", "llm"):
        if "collab" in row:
            raise KernelError(f"步骤「{name}」是 agent 步，不该写 collab:")
    if kind == "collab":
        if "collab" not in row:
            raise KernelError(f"步骤「{name}」是 collab 步，缺少 collab: 块")
        for bad in ("contract", "model", "system", "stop_when", "refresh"):
            if bad in row:
                raise KernelError(f"步骤「{name}」是 collab 步，不该写 {bad}:"
                                  f"（角色/闸门/停机都在 collab: 里声明）")
    if row.get("console") and kind != "code":
        raise KernelError(f"步骤「{name}」：console: true 只对 code 步有意义（这一步是 {kind}）")

    return {"name": name, "kind": kind, "needs": needs, "sees": sees, "gives": gives}


def normalize_collab(row: dict, flow_dir: Path, name: str) -> CollabSpec:
    """`type: collab` 的声明 → `CollabSpec`（角色/闸门/停机理由）。"""
    block = row.get("collab")
    if not isinstance(block, dict):
        raise KernelError(f"步骤「{name}」的 collab: 必须是映射")
    check_keys(block, COLLAB_KEYS, f"步骤「{name}」的 collab")

    rows = block.get("roles")
    if not isinstance(rows, list) or not rows:
        raise KernelError(f"步骤「{name}」的 collab.roles 至少要有一个角色")
    roles, seen = [], set()
    for i, r in enumerate(rows, 1):
        if not isinstance(r, dict):
            raise KernelError(f"步骤「{name}」第 {i} 个角色不是映射：{r!r}")
        rname = str(r.get("name") or "").strip()
        if not rname:
            raise KernelError(f"步骤「{name}」第 {i} 个角色缺 name")
        if rname in seen:
            raise KernelError(f"步骤「{name}」角色重名：{rname}")
        seen.add(rname)
        check_keys(r, ROLE_KEYS, f"步骤「{name}」的角色「{rname}」")

        system_file = str(r.get("system_file") or "").strip()
        if system_file:
            # 与 agent 步的 `prompt.py:PROMPT` 同一口径：文件里那个名字**是字符串就当正文，
            # 是可调用就每轮调一次**（`Role.render_system` 负责分派）。以前这里走
            # resolve_callable，只认可调用 —— 名字暗示"文件里那个东西"、实现却要求"函数"，
            # 照字面写常量的人当场撞 `没有可调用的 'WRITER'`。
            system = refs.resolve_attr(system_file, flow_dir,
                                       what=f"角色「{rname}」的 system")
        else:
            system = str(r.get("system") or "").strip()
            if not system:
                raise KernelError(f"步骤「{name}」角色「{rname}」缺 system（或用 system_file 引用）")

        if not callable(system) and not str(system or "").strip():
            raise KernelError(f"步骤「{name}」角色「{rname}」的 system_file={system_file!r} "
                              f"指向的东西是空的（既不可调用也没有正文）")

        tools = r.get("tools")
        if isinstance(tools, str) and tools.strip():
            tools = refs.resolve_callable(tools, flow_dir, what=f"角色「{rname}」的工具表")
        elif isinstance(tools, (list, tuple)):
            tools = list(tools)
        elif tools is not None:
            raise KernelError(f"步骤「{name}」角色「{rname}」的 tools 只收引用或列表")

        roles.append(Role(
            name=rname,
            system=system,
            skills=tuple(str(x) for x in (r.get("skills") or ())),
            tools=tools,
            submit=dict(r.get("submit") or {}),
            scope=str(r.get("scope") or "LLM1"),
            temperature=float(r.get("temperature", 0.1)),
            max_tokens=int(r.get("max_tokens", 2048)),
            max_rounds=int(r.get("max_rounds", 6)),
            submit_name=str(r.get("submit_name") or ""),
        ))

    def _ref(key):
        ref = str(block.get(key) or "").strip()
        return refs.resolve_attr(ref, flow_dir, what=f"步骤「{name}」的 collab.{key}") \
            if ref else None

    return CollabSpec(
        roles=roles,
        rounds=int(block.get("rounds", 3)),
        max_no_improvement=int(block.get("max_no_improvement", 2)),
        gate=_ref("gate"),
        stop=_ref("stop"),
        goal=str(block.get("goal") or ""),
        instruction=_ref("instruction"),
        writes=str(block.get("writes") or ""),
        deliverable_role=str(block.get("deliverable_role") or ""),
    )