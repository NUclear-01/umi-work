# -*- coding: utf-8 -*-
"""flow.yaml 驱动的流程声明：每个阶段一个文件夹，YAML 只写"名称/类型/文件夹/交付"。

为什么是 YAML
-------------
步骤顺序、类型、凭依物、交付物都是**数据**，不该再藏进 Python 闭包。任务作者改流程时只动
`flow/flow.yaml` 与对应文件夹，不用碰框架：

    flow/
      flow.yaml
      1_read/step.py              code 阶段：def run(io, env)
      2_decide/
        prompt.py                 PROMPT（静态任务书）或 PROMPT = callable()
        prompt.md                 （没有 prompt.py 时读这份）
        system.py                 动态 system：def render_system(data)（自动发现）
        instruction.py            每轮指令：def build(data)
        contract.py               输出契约：RECORD = Record(...)
        skill/*.md                该阶段的手册（全部注入，第一份内联、其余按需加载）
        tool/*.py                 该阶段工具：def make_tools(data, env, io) 或 TOOLS 列表

YAML 形状：

    steps:
      - name: 读输入
        type: code                 # code | agent | collab
        folder: 1_read
        needs: [workdir]           # 数据契约（标量或列表都行，统一归一成元组）
        delivers: [params]         # 写进总线的**数据键**（不是文件）
        console: true              # 这一步会跑硬编码程序（前端给命令行入口）
        note: ...                  # 一句话锚点（只对 console 步播报）
      - name: 算一算
        type: agent
        folder: 2_decide
        needs: [params]
        sees: [params, verdict]    # 模型可见的键；缺省 = needs；必须覆盖 needs（自己 delivers 的除外）
        delivers: [decision]       # `sees: all` = 递全部（逐值截断，排障用）
        contract: 2_decide/contract.py:RECORD   # 输出契约（相对 flow 目录；不给=工具提交语义）
        # system / prompt.py / instruction.py / skill/ / tool/ 都在 folder 里自动发现，不是 yaml 键
        model: {scope: LLM1, max_rounds: 8, episodes: 1, timeout: 300.0}
      - name: 评审
        type: collab               # 多模型协作（角色/闸门在 collab: 里）
        folder: 4_review
        needs: [decision]
        delivers: [review]
        collab:
          rounds: 3                # 每轮每个角色发言一次；要"每人只说一次"的流水线就写 1
          goal: 选出更好的方案
          gate: 4_review/gate.py:score      # 可选：确定性闸门（回 spec.ScoreCard）
          writes: review
          roles:
            - {name: actor, system_file: 4_review/actor.py:render, submit: {decision: 方案}}
            - {name: critic, system: 你是评审，只挑毛病。, submit: {issues: 问题}}
      - name: 出报告
        type: code
        folder: 3_report
        delivers: [layout]
        deliverables:              # **产物声明的唯一一处**：文件 + 右栏上的说明
          - {file: out.dxf, label: 结果图}
          - {file: draft.dxf, label: 未收敛草稿, optional: true}   # 有时才有 ⇒ 缺了不算失败

    键白名单/归一/校验的唯一真源是 `flow_schema.py`（每个键要么真接线、要么当场报错）。

    `env` 由 `task.yaml` 的 `env:` 装配；框架只把它原样传给步骤/钩子/工具工厂。

    `deliverables` 是"这一步会产生哪些文件"的唯一声明处，代码里只许 `io.deliver(名字)` 点名：
      · 非 optional：这一步必然产出，框架在步骤成功后按原名核对并登记（缺文件 ⇒ 步骤失败）；
      · optional  ：这一步可能产出（重导/重出那一版才有），只有代码点名时才登记，缺了不算失败。
    `needs` / `delivers` 与它无关：前者传数据（TaskData），后者是给人下载的文件。

阶段间传递只有一条：`needs` / `delivers` → `TaskData`。缺键当场点名该由哪一步产出；
每一步返回的 dict 按键并进总线；`deliverables` 里的文件必须真的写进 `outputs/`。
"""

from __future__ import annotations

from pathlib import Path

import yaml

from . import refs
from .flow_schema import (MODEL_KEYS, REFRESH_EVERY, TOP_KEYS, check_keys,
                          normalize_collab, normalize_step)
from .spec import AgentSpec, KernelError, Step, Workflow

__all__ = ["load_flow"]


def load_flow(flow_dir, *, env=None) -> Workflow:
    """读 `<flow_dir>/flow.yaml`，返回可直接跑的 `Workflow`。

    `env`：任务自己的运行期对象（由 task.yaml 的 `env:` 装配）。框架只保存与转手，
    不解释里面有什么 —— `run(io, env)` / `refresh(io, env)` / `make_tools(data, env)`。
    """
    flow_dir = Path(flow_dir)
    yaml_path = flow_dir / "flow.yaml"
    if not yaml_path.is_file():
        raise KernelError(f"找不到 flow.yaml：{yaml_path}")
    try:
        doc = yaml.safe_load(yaml_path.read_text(encoding="utf-8-sig")) or {}
    except yaml.YAMLError as e:
        raise KernelError(f"flow.yaml 解析失败：{e}")
    rows = doc.get("steps") or []
    if not isinstance(rows, list) or not rows:
        raise KernelError(f"{yaml_path} 里没有 steps")
    check_keys(doc, TOP_KEYS, f"{yaml_path.name} 顶层")
    steps = [_build_step(row, flow_dir, i, env) for i, row in enumerate(rows, 1)]

    teardown = doc.get("teardown")
    return Workflow(
        steps,
        name=str(doc.get("name") or ""),
        description=str(doc.get("description") or ""),
        base_dir=str(flow_dir),
        env=env,
        # 收尾钩子：整条流程跑完（含失败与中止）必调一次，例如关掉子进程句柄
        teardown=refs.resolve_attr(teardown, flow_dir, what="teardown") if teardown else None,
    )


def _build_step(row, flow_dir: Path, index: int, env=None) -> Step:
    # 归一/校验/步型约束都在 flow_schema（唯一真源）；这里只负责"把声明变成 Step"
    info = normalize_step(row, index)
    name, kind = info["name"], info["kind"]
    folder_name = str(row.get("folder") or "").strip()
    if not folder_name:
        raise KernelError(f"步骤「{name}」缺 folder（凭依文件夹）")
    folder = flow_dir / folder_name
    if not folder.is_dir():
        raise KernelError(f"步骤「{name}」的凭依文件夹不存在：{folder}")

    common = dict(
        name=name,
        needs=info["needs"],
        sees=info["sees"],
        gives=info["gives"],
        console=bool(row.get("console")),
        optional=bool(row.get("optional")),
        retry=int(row.get("retry") or 0),
        note=str(row.get("note") or ""),
        deliverables=tuple(_deliverables(row.get("deliverables"))),
        default=row.get("default") if isinstance(row.get("default"), dict) else None,
        # 轮次刷新钩子（只对 agent 步合法；写错步型在 schema 里就拦下）
        refresh=str(row.get("refresh") or "").strip(),
        # 等人期间的资源收放（收与起成对，见 StepIO.parked）
        park=str(row.get("park") or "").strip(),
    )

    if kind == "code":
        step_py = folder / "step.py"
        if not step_py.is_file():
            raise KernelError(f"步骤「{name}」是 code 类型，但 {step_py} 不存在")
        return Step(code=f"{folder_name}/step.py:run", **common)

    if kind in ("agent", "llm"):
        return Step(agent=_agent_spec(row, folder, flow_dir, name, env), **common)

    if kind == "collab":
        return Step(collab=normalize_collab(row, flow_dir, name), **common)

    raise KernelError(f"步骤「{name}」的 type={kind!r} 不支持")


def _agent_spec(row, folder: Path, flow_dir: Path, name: str, env=None) -> AgentSpec:
    model = dict(row.get("model") or {})
    unknown = sorted(set(model) - set(MODEL_KEYS))
    if unknown:
        raise KernelError(f"步骤「{name}」的 model 有未知字段：{unknown}")

    contract = row.get("contract")
    output = refs.resolve_attr(contract, flow_dir, what=f"步骤「{name}」的输出契约") \
        if contract else None

    # `progress` 写成 `progress: [run_tool]` 或干脆一个字符串都行，统一成元组
    prog = model.get("progress") or ()
    model["progress"] = (prog,) if isinstance(prog, str) else tuple(
        str(x) for x in (prog if isinstance(prog, (list, tuple)) else [prog]))

    system = row.get("system")
    if not system and (folder / "system.py").is_file():
        # 自动发现：步骤文件夹里的 `system.py:render_system`（与 instruction.py 同一约定）。
        # 动态 system 因此住在自己那一步的文件夹里 —— 把别包的函数路径写进 yaml 会把
        # 两个步骤包耦合在一起，别这么写。
        system = f"{folder.name}/system.py:render_system"
    # 无论来自 yaml 还是自动发现，都要**解析成可调用**再交给 AgentSpec
    # （`AgentSpec.render_system` 只对 callable 调用，字符串会被当正文原样返回）。
    system = refs.resolve_attr(system, flow_dir, what=f"步骤「{name}」的 system") \
        if system else ""

    prompt = _prompt_ref(folder, flow_dir)
    # 停止判据（可选）。约定与 system 一样：住在该步骤文件夹里。
    stop_when = row.get("stop_when")
    if stop_when:
        stop_when = refs.resolve_attr(stop_when, flow_dir,
                                      what=f"步骤「{name}」的停止判据")

    skills = tuple(f"{folder.name}/skill/{p.name}"
                   for p in sorted((folder / "skill").glob("*.md"))) \
        if (folder / "skill").is_dir() else ()
    tools = _tools_factory(folder, flow_dir, env)

    # `refresh_every`：刷新钩子跑在 episode 之间还是每次工具往返之后。
    # 拼错不能当成"用默认"—— 那会把"每轮刷事实"静默变成"每 episode 刷一次"。
    every = str(model.pop("refresh_every", "episode") or "episode").strip().lower()
    if every not in REFRESH_EVERY:
        raise KernelError(f"步骤「{name}」的 model.refresh_every 只能是 "
                          f"{' / '.join(REFRESH_EVERY)}，收到 {every!r}")
    if every != "episode" and not str(row.get("refresh") or "").strip():
        raise KernelError(f"步骤「{name}」写了 refresh_every: {every} 却没有 refresh —— "
                          f"这句话没有东西可刷，只会让人以为事实是新的")

    instruction = ""
    ins = folder / "instruction.py"
    if ins.is_file():
        instruction = f"{folder.name}/instruction.py:build"

    return AgentSpec(
        system=system,
        prompt=prompt,
        skills=skills,
        tools=tools,
        output=output,
        instruction=instruction,
        name=str(model.pop("name", "") or name),
        scope=str(model.pop("scope", "LLM1")),
        temperature=float(model.pop("temperature", 0.1)),
        max_tokens=int(model.pop("max_tokens", 1024)),
        max_rounds=int(model.pop("max_rounds", 6)),
        max_attempts=int(model.pop("max_attempts", 2)),
        stream=bool(model.pop("stream", False)),
        timeout=float(model.pop("timeout", 600.0)),
        episodes=int(model.pop("episodes", 1)),
        refresh_every=every,
        heartbeat=float(model.pop("heartbeat", 15.0)),
        episode_timeout=float(model.pop("episode_timeout", 0.0)),
        deadline=float(model.pop("deadline", 0.0)),
        progress=tuple(model.pop("progress", ())),
        nudge_after=int(model.pop("nudge_after", -1)),
        stop_when=stop_when,
        writes=str(model.pop("writes", "")),
    )


def _prompt_ref(folder: Path, flow_dir: Path) -> str:
    """prompt.py 的 PROMPT（静态文本）优先；否则退回 prompt.md 的文件引用。"""
    py = folder / "prompt.py"
    if py.is_file():
        mod = refs.load_module(py, flow_dir)
        text = getattr(mod, "PROMPT", None)
        if callable(text):
            text = text()
        if text:
            return str(text)
        raise KernelError(f"{py} 里没有 PROMPT 文本")
    md = folder / "prompt.md"
    if md.is_file():
        return f"{folder.name}/prompt.md"
    return ""


def _tools_factory(folder: Path, flow_dir: Path, env=None):
    """tool/*.py 里的 make_tools(data, env, io)（或 TOOLS 列表）合成一个工具工厂。"""
    tool_dir = folder / "tool"
    if not tool_dir.is_dir():
        return None
    fns, lists = [], []
    for p in sorted(tool_dir.glob("*.py")):
        mod = refs.load_module(p, flow_dir)
        fn = getattr(mod, "make_tools", None)
        if callable(fn):
            fns.append(fn)
        elif isinstance(getattr(mod, "TOOLS", None), (list, tuple)):
            lists.append(list(mod.TOOLS))
    if not fns and not lists:
        raise KernelError(f"{tool_dir} 里没有任何 make_tools / TOOLS")

    def _make(data, env_=None, io_=None):
        """`make_tools(data, env, io)` 的合成器（env/io 原样传，不拆 kwargs）。"""
        use = env_ if env_ is not None else env
        out = []
        for fn in fns:
            out.extend(fn(data, use, io_) or [])
        for items in lists:
            out.extend(items)
        return out

    _make.__name__ = f"tools_{folder.name}"
    return _make


def _deliverables(items) -> list:
    """产物声明：文件必须由这一步写进 outputs/，框架负责登记到右栏并核对存在。

    每项 {"file", "label", "optional"}，同一步里文件名不许重复（右栏一行一版，
    重名会让"这一步到底产出了什么"变得没法核对）。
    """
    out, seen = [], set()
    for it in (items or ()):
        if isinstance(it, str):
            it = {"file": it}
        it = dict(it or {})
        file = str(it.get("file") or "").strip()
        if not file:
            raise KernelError(f"deliverables 里有一项缺 file：{it!r}")
        if file in seen:
            raise KernelError(f"deliverables 里 {file} 重复声明了")
        seen.add(file)
        out.append({"file": file,
                    "label": str(it.get("label") or file),
                    "optional": bool(it.get("optional"))})
    return out