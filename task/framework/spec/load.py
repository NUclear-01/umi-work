# -*- coding: utf-8 -*-
"""`flow/steps.yaml`（spec: 2）声明加载与步骤文件夹模板校验。

加载期只做：YAML 解析、键白名单/范式作用域校验、步骤文件夹存在性与 AST 导出符号检查，
绝不 import 或 exec 任何任务 `.py` 文件。所有槽位在 `Step`/`AgentSpec` 上保存为相对
`flow_dir` 的规范引用字符串（或纯闭包包装），到运行该步时才惰性解析。
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from . import refs
from .model import AgentSpec, KernelError, Step, Workflow
from .schema import (MODEL_KEYS, REFRESH_EVERY, SEES_ALL, as_tuple, check_keys,
                     normalize_collab)

__all__ = ["load_flow", "load_steps", "build_workflow", "verify_folder_template",
           "V2_TOP_KEYS", "V2_STEP_KEYS"]

V2_TOP_KEYS = ("spec", "name", "description", "steps")
V2_STEP_KEYS = (
    "id", "name", "paradigm", "folder",
    "needs", "sees", "delivers", "artifacts",
    "console", "ui", "note", "retry", "optional", "default",
    "contract", "sop", "tools", "verifier", "stop", "deliver",
    "budget", "with", "collab",
)

PARADIGM_NAMES = ("code", "agent", "confirm", "gated-loop", "collab")

_KEY_SCOPE = {
    "console": ("code",),
    "ui": ("code",),
    "sees": ("agent", "gated-loop", "collab"),
    "contract": ("agent", "gated-loop"),
    "sop": ("agent", "gated-loop"),
    "tools": ("agent", "gated-loop"),
    "budget": ("agent", "gated-loop"),
    "with": ("agent", "gated-loop"),
    "stop": ("agent", "gated-loop"),
    "verifier": ("gated-loop",),
    "deliver": ("gated-loop",),
    "collab": ("collab",),
}

_HUMAN_KEYS = ("enabled", "skip", "when", "ready", "deliver", "on_accept",
               "prompt", "options", "accept", "reask", "feedback_key")

_FOLDER_RE = re.compile(r"^[0-9A-Za-z_\-一-龥]+$")

_FORBIDDEN = {
    "code": ("prompt.py", "prompt.md", "instruction.py", "system.py", "contract.py",
             "tools.py", "tool", "verifier.py", "stop.py", "deliver.py", "confirm.py"),
    "agent": ("step.py", "tool", "verifier.py", "deliver.py", "confirm.py"),
    "confirm": ("step.py", "prompt.py", "prompt.md", "instruction.py", "system.py",
                "tools.py", "tool", "verifier.py", "deliver.py", "stop.py", "contract.py"),
    "gated-loop": ("step.py", "tool", "confirm.py"),
    "collab": ("step.py", "tool", "prompt.md"),
}


# ---------------------------------------------------------------- 原始 YAML

def load_steps(flow_dir) -> dict:
    """纯 YAML 读取 `<flow_dir>/steps.yaml` 并做顶层与步骤键白名单校验（不构建 Step）。"""
    flow_dir = Path(flow_dir).resolve()
    path = flow_dir / "steps.yaml"
    if not path.is_file():
        raise KernelError(f"找不到 {path}（流程声明文件只有 steps.yaml）")
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
    except yaml.YAMLError as e:
        raise KernelError(f"steps.yaml 解析失败：{e}")
    if not isinstance(doc, dict):
        raise KernelError("steps.yaml 顶层必须是映射")
    check_keys(doc, V2_TOP_KEYS, "steps.yaml 顶层")
    version = doc.get("spec", 2)
    try:
        v_int = int(version)
    except (TypeError, ValueError):
        raise KernelError(f"steps.yaml 的 spec={version!r}：只支持 spec: 2")
    if v_int != 2:
        raise KernelError(f"steps.yaml 的 spec={version!r}：只支持 spec: 2")
    rows = doc.get("steps")
    if not isinstance(rows, list) or not rows:
        raise KernelError("steps.yaml 里没有非空 steps 列表")
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise KernelError(f"steps.yaml 第 {i} 步必须是映射")
        check_keys(row, V2_STEP_KEYS, f"steps.yaml 第 {i} 步")
        para = str(row.get("paradigm") or "code").strip()
        if para not in PARADIGM_NAMES:
            raise KernelError(f"steps.yaml 第 {i} 步的 paradigm={para!r} 未注册"
                              f"（已注册：{'、'.join(PARADIGM_NAMES)}）")
    out = dict(doc)
    out["spec"] = 2
    return out


# ---------------------------------------------------------------- 模板校验

def _folder_problems_for_name(flow_dir: Path, folder_name: str) -> list[str]:
    problems = []
    if (not folder_name or folder_name == "_shared"
            or "/" in folder_name or "\\" in folder_name or ".." in folder_name
            or not _FOLDER_RE.match(folder_name)):
        problems.append(f"非法的 folder 名称 {folder_name!r}：必须是 flow/ 下的一级目录名"
                        "（字母/数字/下划线/连字符/中文，且不能是 _shared）")
        return problems
    if not (flow_dir / folder_name).is_dir():
        problems.append(f"步骤文件夹不存在：flow/{folder_name}")
    return problems


def _step_folder_problems(flow_dir: Path, row: dict) -> list[str]:
    problems = []
    name = str(row.get("id") or row.get("name") or row.get("folder") or "").strip()
    folder_name = str(row.get("folder") or "").strip()
    for p in _folder_problems_for_name(flow_dir, folder_name):
        problems.append(f"步骤「{name}」：{p}")
    if problems:
        return problems

    folder = flow_dir / folder_name
    para = str(row.get("paradigm") or "code").strip()

    for item in _FORBIDDEN.get(para, ()):
        if (folder / item).exists():
            problems.append(f"步骤「{name}」（{para}）不允许存在 {folder_name}/{item}")

    def check_func(rel_file: str, fn_name: str, required: bool = True, label: str = ""):
        p = folder / rel_file
        label = label or rel_file
        if not p.is_file():
            if required:
                problems.append(f"步骤「{name}」缺少必需文件 {folder_name}/{rel_file}")
            return False
        try:
            syms = refs.module_symbols(p)
        except KernelError as e:
            problems.append(f"步骤「{name}」的 {label}：{e}")
            return False
        if fn_name not in syms["functions"]:
            problems.append(f"步骤「{name}」的 {folder_name}/{rel_file} 必须定义函数 `def {fn_name}(...)`")
            return False
        return True

    def check_ref_export(ref_str: str, default_attr: str, what: str) -> None:
        try:
            canon = refs.step_slot_ref(ref_str, flow_dir, folder_name,
                                       default_attr=default_attr, what=what)
            if canon:
                refs.check_export(canon, str(flow_dir), what=f"步骤「{name}」的{what}")
        except KernelError as e:
            problems.append(str(e))

    if para == "code":
        check_func("step.py", "run")
    elif para in ("agent", "gated-loop"):
        py_p, md_p = folder / "prompt.py", folder / "prompt.md"
        if py_p.is_file() and md_p.is_file():
            problems.append(f"步骤「{name}」的 {folder_name} 下 prompt.py 与 prompt.md 只能二选一")
        elif not py_p.is_file() and not md_p.is_file():
            problems.append(f"步骤「{name}」的 {folder_name} 下缺少 prompt.py 或 prompt.md")
        elif py_p.is_file():
            try:
                syms = refs.module_symbols(py_p)
                if not ({"PROMPT", "build_prompt"} & syms["names"]):
                    problems.append(f"步骤「{name}」的 {folder_name}/prompt.py 需导出 PROMPT 或 build_prompt")
            except KernelError as e:
                problems.append(str(e))
        if "tools" in row and not isinstance(row["tools"], list):
            problems.append(f"步骤「{name}」的 tools 必须是非空工具名列表")
        if (folder / "tools.py").is_file():
            try:
                syms = refs.module_symbols(folder / "tools.py")
                if not ("make_tools" in syms["functions"] or "TOOLS" in syms["assigns"]):
                    problems.append(f"步骤「{name}」的 tools.py 必须导出 make_tools(data, env, io) 或 TOOLS")
            except KernelError as e:
                problems.append(str(e))
        if (folder / "instruction.py").is_file():
            check_func("instruction.py", "build")
        if (folder / "system.py").is_file():
            check_func("system.py", "render_system")
        if row.get("contract"):
            check_ref_export(str(row["contract"]), "RECORD", "contract")
        elif (folder / "contract.py").is_file():
            try:
                if "RECORD" not in refs.module_symbols(folder / "contract.py")["assigns"]:
                    problems.append(f"步骤「{name}」的 contract.py 必须定义 RECORD = Record(...)")
            except KernelError as e:
                problems.append(str(e))
        if row.get("stop"):
            check_ref_export(str(row["stop"]), "stop", "stop")
        if para == "agent" and (folder / "stop.py").is_file():
            check_func("stop.py", "stop")
        if para == "gated-loop":
            if row.get("verifier"):
                check_ref_export(str(row["verifier"]), "verify", "verifier")
            else:
                check_func("verifier.py", "verify")
            if not row.get("stop"):
                check_func("stop.py", "stop")
            if row.get("deliver"):
                check_ref_export(str(row["deliver"]), "deliver", "deliver")
            elif (folder / "deliver.py").is_file():
                check_func("deliver.py", "deliver")
            for _src in (row.get("budget"), row.get("with")):
                if isinstance(_src, dict) and "human" in _src:
                    try:
                        _normalize_human(_src["human"], flow_dir, folder_name, name)
                    except KernelError as e:
                        problems.append(str(e))
            b = row.get("budget") if isinstance(row.get("budget"), dict) else {}
            eps = b.get("episodes", 1)
            try:
                if int(eps) < 2:
                    problems.append(f"步骤「{name}」gated-loop 要求 budget.episodes >= 2（当前 {eps}）")
            except (TypeError, ValueError):
                problems.append(f"步骤「{name}」的 budget.episodes 必须是整数：{eps!r}")
    elif para == "confirm":
        check_func("confirm.py", "build_view")
    elif para == "collab":
        block = row.get("collab")
        if not isinstance(block, dict) or not isinstance(block.get("roles"), list) or not block.get("roles"):
            problems.append(f"步骤「{name}」collab 必须声明非空 collab.roles")
        else:
            try:
                normalize_collab(row, flow_dir, name, folder_name)
            except KernelError as e:
                problems.append(str(e))
        if isinstance(block, dict):
            for k in ("gate", "stop", "instruction"):
                raw_ref = block.get(k)
                if raw_ref:
                    check_ref_export(str(raw_ref), k, f"collab.{k}")
                elif k == "gate" and not (folder / "gate.py").is_file():
                    problems.append(f"步骤「{name}」collab 未声明 gate 且缺少默认 {folder_name}/gate.py")
        try:
            _check_step_keys(para, row, name)
        except KernelError as e:
            problems.append(str(e))

    return problems


def _flow_layout_problems(flow_dir: Path, rows: list) -> list[str]:
    problems = []
    declared = {str(r.get("folder") or "").strip() for r in rows if isinstance(r, dict)}
    allowed = declared | {"steps.yaml", "__pycache__", "_shared"}
    if not flow_dir.is_dir():
        return [f"flow 目录不存在：{flow_dir}"]
    for child in sorted(flow_dir.iterdir(), key=lambda p: p.name):
        if child.name in allowed or child.name.startswith("."):
            continue
        if child.is_dir():
            problems.append(f"孤儿文件夹未在 steps.yaml 声明：{child.name}（共享工具请放 flow/_shared/）")
        else:
            problems.append(f"flow/ 下不允许放置未声明的文件：{child.name}（只允许 steps.yaml 与声明的 folder 目录）")
    return problems


def verify_folder_template(flow_dir, step_row_or_folder_info) -> list[str]:
    """检查 `flow/` 目录组织与指定步骤文件夹模板是否合规，返回问题清单（空 = 通过）。

    `step_row_or_folder_info` 可为 steps.yaml 中的一行 dict，或步骤 `folder` 目录名。
    全部检查基于文件存在性与 `ast.parse`，绝不执行任何任务代码。
    """
    flow_dir = Path(flow_dir).resolve()
    if isinstance(step_row_or_folder_info, dict):
        row = dict(step_row_or_folder_info)
    else:
        folder_name = str(step_row_or_folder_info or "")
        row = {"folder": folder_name, "paradigm": "code"}
        try:
            for r in load_steps(flow_dir)["steps"]:
                if str(r.get("folder")) == folder_name:
                    row = dict(r)
                    break
        except KernelError:
            pass
    try:
        rows = load_steps(flow_dir)["steps"]
    except KernelError:
        rows = [row]
    return _flow_layout_problems(flow_dir, rows) + _step_folder_problems(flow_dir, row)


# ---------------------------------------------------------------- Step 构建

def _check_step_keys(paradigm: str, row: dict, name: str) -> None:
    for key, allowed in _KEY_SCOPE.items():
        if key in row and paradigm not in allowed:
            raise KernelError(
                f"步骤「{name}」是 {paradigm} 步，`{key}:` 没有执行体消费它"
                f"（写在 {'、'.join(allowed)} 步上才有意义）—— 加载期拒绝，不留空转键")
    if "ui" in row:
        if not isinstance(row.get("ui"), dict):
            raise KernelError(f"步骤「{name}」的 ui 必须是映射（目前只有 ui.console）")
        check_keys(row["ui"], ("console",), f"步骤「{name}」的 ui")
    if "default" in row and not isinstance(row.get("default"), dict):
        raise KernelError(f"步骤「{name}」的 default 必须是映射"
                          f"（失败时写进运行态的兜底值），收到 {row.get('default')!r}")
    if "sees" in row and isinstance(row.get("with"), dict) and "context" in row["with"]:
        raise KernelError(f"步骤「{name}」同时写了 `sees:` 与 `with.context:` —— 两者同义，留一个即可")


def _deliverables(items) -> list:
    out, seen = [], set()
    for it in (items or ()):
        if isinstance(it, str):
            it = {"file": it}
        it = dict(it or {})
        file = str(it.get("file") or "").strip()
        if not file:
            raise KernelError(f"artifacts 里有一项缺 file：{it!r}")
        if file in seen:
            raise KernelError(f"artifacts 里 {file} 重复声明了")
        seen.add(file)
        out.append({"file": file,
                    "label": str(it.get("label") or file),
                    "optional": bool(it.get("optional"))})
    return out


def load_flow(flow_dir, *, env=None) -> Workflow:
    """装载 `<flow_dir>/steps.yaml` 为 `Workflow`（纯声明级，不 import/exec 步骤模块）。"""
    flow_dir = Path(flow_dir).resolve()
    doc = load_steps(flow_dir)
    rows = doc["steps"]

    all_problems = list(_flow_layout_problems(flow_dir, rows))
    for row in rows:
        for p in _step_folder_problems(flow_dir, row):
            if p not in all_problems:
                all_problems.append(p)

    steps = []
    for i, row in enumerate(rows, 1):
        steps.append(_build_step(row, flow_dir, i))

    wf = Workflow(steps, name=str(doc.get("name") or ""),
                  description=str(doc.get("description") or ""),
                  base_dir=str(flow_dir), env=env)
    from .validate import validate_workflow
    problems = all_problems + list(validate_workflow(wf))
    if problems:
        raise KernelError("steps.yaml 校验没过：\n  " + "\n  ".join(problems))
    return wf


def build_workflow(task_entry: dict, env=None) -> Workflow:
    """按任务条目 `flow_dir` 装配 `Workflow`（不执行任何步骤文件）。"""
    entry = task_entry or {}
    flow_dir = entry.get("flow_dir")
    if flow_dir is None:
        pkg = entry.get("pkg_dir")
        if not pkg:
            raise KernelError("task_entry 缺少 flow_dir 与 pkg_dir")
        flow_dir = Path(pkg) / str(entry.get("flow") or "flow")
    wf = load_flow(flow_dir, env=env)
    wf.task_id = str(entry.get("variant_of") or entry.get("id") or "")
    wf.pkg_dir = Path(entry["pkg_dir"]) if entry.get("pkg_dir") else Path(flow_dir).parent
    wf.workdir_name = str(entry.get("workdir") or "")
    wf.variant = str(entry.get("variant") or "")
    wf.form_path = entry.get("form_path")
    return wf


def _build_step(row: dict, flow_dir: Path, index: int) -> Step:
    check_keys(row, V2_STEP_KEYS, f"steps.yaml 第 {index} 步")
    step_id = str(row.get("id") or "").strip()
    label = str(row.get("name") or "").strip()
    name = step_id or label
    if not name:
        raise KernelError(f"steps.yaml 第 {index} 步缺 id（或 name）")
    paradigm = str(row.get("paradigm") or "code").strip()
    if paradigm not in PARADIGM_NAMES:
        raise KernelError(f"步骤「{name}」的 paradigm={paradigm!r} 未注册"
                          f"（已注册：{'、'.join(PARADIGM_NAMES)}）")
    _check_step_keys(paradigm, row, name)

    needs = as_tuple(row.get("needs"), what=f"步骤「{name}」的 needs")
    sees = as_tuple(row.get("sees"), what=f"步骤「{name}」的 sees")
    gives = as_tuple(row.get("delivers"), what=f"步骤「{name}」的 delivers")

    model = dict(row.get("budget") or {}) if isinstance(row.get("budget"), dict) else {}
    with_ = dict(row.get("with") or {}) if isinstance(row.get("with"), dict) else {}
    context = with_.pop("context", None)
    if context is not None:
        sees = as_tuple(context, what=f"步骤「{name}」的 with.context")
    model.update(with_)

    if SEES_ALL in sees and len(sees) > 1:
        raise KernelError(f"步骤「{name}」的 sees 里 `all` 不能和别的键混写")
    if sees and SEES_ALL not in sees and not set(needs) <= (set(sees) | set(gives)):
        raise KernelError(
            f"步骤「{name}」的 sees 必须是 needs 的超集（或声明本步 delivers 的键）；缺："
            f"{sorted(set(needs) - set(sees) - set(gives))}")

    folder_name = str(row.get("folder") or "").strip()
    folder = flow_dir / folder_name
    ui = row.get("ui") if isinstance(row.get("ui"), dict) else {}
    console = row.get("console")
    if console is None:
        console = ui.get("console")

    common = dict(
        name=name,
        paradigm=paradigm,
        label=label,
        needs=needs,
        sees=sees,
        gives=gives,
        console=bool(console),
        optional=bool(row.get("optional")),
        retry=int(row.get("retry") or 0),
        note=str(row.get("note") or ""),
        deliverables=tuple(_deliverables(row.get("artifacts"))),
        default=row.get("default") if isinstance(row.get("default"), dict) else None,
    )

    if paradigm == "code":
        return Step(code=f"{folder_name}/step.py:run", **common)
    if paradigm == "confirm":
        return Step(confirm_ref=f"{folder_name}/confirm.py:build_view", **common)
    if paradigm == "collab":
        return Step(collab=normalize_collab(row, flow_dir, name, folder_name), **common)

    spec = _agent_spec(row, folder, flow_dir, folder_name, name, paradigm, model)
    if paradigm == "gated-loop":
        refresh_ref = _canon_verifier(row, flow_dir, folder_name, name) if row.get("verifier") \
            else f"{folder_name}/verifier.py:verify"
    else:
        refresh_ref = ""
    return Step(
        agent=spec,
        refresh=refresh_ref,
        deliver=_deliver_ref(row, flow_dir, folder_name, name),
        **common,
    )


def _canon_verifier(row, flow_dir, folder_name, name) -> str:
    raw = str(row.get("verifier") or "").strip()
    return refs.step_slot_ref(raw, flow_dir, folder_name, default_attr="verify",
                              what=f"步骤「{name}」的 verifier") or ""


def _deliver_ref(row, flow_dir, folder_name, name) -> str:
    if str(row.get("paradigm") or "code").strip() != "gated-loop":
        return ""
    ref = refs.step_slot_ref(str(row.get("deliver") or "").strip(), flow_dir, folder_name,
                             default_rel="deliver.py", default_attr="deliver",
                             what=f"步骤「{name}」的 deliver")
    return ref or ""


def _tools_factory(tools_py: Path):
    """tools.py 的惰性工厂闭包：运行到本步时才加载模块，不缓存/改写共享声明。"""
    def _make(data, env=None, io=None):
        mod = refs.load_module(tools_py)
        fn = getattr(mod, "make_tools", None)
        if callable(fn):
            return list(fn(data, env, io) or [])
        items = getattr(mod, "TOOLS", None)
        if isinstance(items, (list, tuple)):
            return list(items)
        raise KernelError(f"{tools_py} 里既没有可调用的 make_tools 也没有 TOOLS 列表")
    _make.__name__ = f"tools_{tools_py.parent.name}"
    return _make


def _filter_tools(base_factory, want: list, name: str):
    want = [str(x).strip() for x in want if str(x).strip()]
    if not want:
        return base_factory

    def _filtered(data, env=None, io=None):
        items = list(base_factory(data, env, io) if callable(base_factory) else (base_factory or []))
        have = {getattr(t, "name", "") for t in items}
        missing = [n for n in want if n not in have]
        if missing:
            raise KernelError(
                f"步骤「{name}」的 tools 声明了 {'、'.join(missing)}，"
                f"但工具工厂没有产出它（现有：{'、'.join(sorted(have)) or '无'}）")
        return [t for t in items if getattr(t, "name", "") in want]
    _filtered.__name__ = f"tools_{name}_filtered"
    return _filtered


def _agent_spec(row: dict, folder: Path, flow_dir: Path, folder_name: str,
                name: str, paradigm: str, model: dict) -> AgentSpec:
    unknown = sorted(set(model) - set(MODEL_KEYS))
    if unknown:
        raise KernelError(f"步骤「{name}」的 budget/with 有未知字段：{unknown}")

    contract_ref = None
    if row.get("contract"):
        contract_ref = refs.step_slot_ref(str(row["contract"]), flow_dir, folder_name,
                                          default_attr="RECORD",
                                          what=f"步骤「{name}」的 contract")
    elif (folder / "contract.py").is_file():
        contract_ref = f"{folder_name}/contract.py:RECORD"

    system_ref = ""
    if (folder / "system.py").is_file():
        system_ref = f"{folder_name}/system.py:render_system"

    prog = model.get("progress") or ()
    model["progress"] = (prog,) if isinstance(prog, str) else tuple(
        str(x) for x in (prog if isinstance(prog, (list, tuple)) else [prog]))

    py_p = folder / "prompt.py"
    if py_p.is_file():
        try:
            syms = refs.module_symbols(py_p)
        except KernelError:
            syms = {"names": set()}
        attr = "PROMPT" if "PROMPT" in syms["names"] else "build_prompt"
        prompt = f"{folder_name}/prompt.py:{attr}"
    else:
        prompt = f"{folder_name}/prompt.md"

    every = str(model.pop("refresh_every", "episode") or "episode").strip().lower()
    if every not in REFRESH_EVERY:
        raise KernelError(f"步骤「{name}」的 refresh_every 只能是 "
                          f"{' / '.join(REFRESH_EVERY)}，收到 {every!r}")
    has_verifier = paradigm == "gated-loop" or bool(row.get("verifier"))
    if every != "episode" and not has_verifier:
        raise KernelError(f"步骤「{name}」写了 refresh_every: {every} 却没有 verifier —— "
                          f"没有可刷新的判别器")

    stop_ref = None
    if row.get("stop"):
        stop_ref = refs.step_slot_ref(str(row["stop"]), flow_dir, folder_name,
                                      default_attr="stop", what=f"步骤「{name}」的 stop")
    elif (folder / "stop.py").is_file():
        stop_ref = f"{folder_name}/stop.py:stop"

    skills = tuple(f"{folder_name}/skill/{p.name}"
                   for p in sorted((folder / "skill").glob("*.md"))) \
        if (folder / "skill").is_dir() else ()
    if str(row.get("sop") or "").strip():
        sop_ref = refs.step_slot_ref(str(row["sop"]), flow_dir, folder_name,
                                     default_attr="", what=f"步骤「{name}」的 sop")
        if not sop_ref.endswith(".md"):
            raise KernelError(f"步骤「{name}」的 sop 必须指向本步骤文件夹内的 .md 文件，收到 {sop_ref!r}")
        skills = tuple(skills) + (sop_ref,)

    tools_py = folder / "tools.py"
    base_tools = _tools_factory(tools_py) if tools_py.is_file() else None
    tools = _filter_tools(base_tools, row.get("tools") or (), name) if row.get("tools") else base_tools

    instruction = f"{folder_name}/instruction.py:build" if (folder / "instruction.py").is_file() else ""

    return AgentSpec(
        system=system_ref,
        prompt=prompt,
        skills=skills,
        tools=tools,
        output=contract_ref,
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
        human=_normalize_human(model.pop("human", None), flow_dir, folder_name, name),
        stop_when=stop_ref,
        writes=str(model.pop("writes", "")),
    )


def _normalize_human(raw, flow_dir, folder_name: str, name: str) -> dict | None:
    """归一化 `with/budget.human`：False/enabled:false/skip:true 返回 None（跳过人在环）。"""
    if raw is None or raw is False:
        return None
    if raw is True:
        raw = {}
    if not isinstance(raw, dict):
        raise KernelError(f"步骤「{name}」的 human 必须是 false/true 或字典：{raw!r}")
    unknown = sorted(set(raw) - set(_HUMAN_KEYS))
    if unknown:
        raise KernelError(f"步骤「{name}」的 human 有未知字段：{unknown}（可选：{'、'.join(_HUMAN_KEYS)}）")
    if raw.get("skip") or raw.get("enabled") is False:
        return None

    when = str(raw.get("when") or "clean").strip().lower()
    if when == "always":
        when = "episode"
    if when not in ("clean", "episode"):
        raise KernelError(f"步骤「{name}」的 human.when 只能是 clean / episode，收到 {when!r}")

    def _fn_ref(key: str, attr: str) -> str:
        val = raw.get(key)
        if not val:
            return ""
        ref = refs.step_slot_ref(str(val), flow_dir, folder_name,
                                 default_attr=attr, what=f"步骤「{name}」human.{key}")
        refs.check_export(ref, str(flow_dir), what=f"步骤「{name}」human.{key}",
                          require_function=True)
        return ref

    prompt_raw = raw.get("prompt") or ""
    prompt_ref = ""
    prompt_text = ""
    if prompt_raw:
        if callable(prompt_raw):
            raise KernelError(f"步骤「{name}」的 human.prompt 请写本步骤内字符串引用或文本，不要内联函数")
        s = str(prompt_raw).strip()
        if refs.looks_like_callable_ref(s):
            prompt_ref = refs.step_slot_ref(s, flow_dir, folder_name,
                                           default_attr="prompt",
                                           what=f"步骤「{name}」human.prompt")
            refs.check_export(prompt_ref, str(flow_dir), what=f"步骤「{name}」human.prompt",
                              require_function=True)
        else:
            prompt_text = str(prompt_raw)

    options = raw.get("options")
    if options is None:
        options = [{"value": "1", "label": "1 接受并进入下一步"},
                   {"value": "2", "label": "2 继续调整（输入修改要求）"}]
    norm_opts = []
    if isinstance(options, list):
        for o in options:
            if isinstance(o, dict) and o.get("value") is not None:
                norm_opts.append({"value": str(o.get("value")),
                                  "label": str(o.get("label") or o.get("value"))})
            elif isinstance(o, (str, int)):
                norm_opts.append({"value": str(o), "label": str(o)})
    if options and not norm_opts:
        raise KernelError(f"步骤「{name}」的 human.options 必须是非空选项列表")

    accept = as_tuple(raw["accept"] if "accept" in raw else ("1",), what=f"步骤「{name}」human.accept")
    reask = as_tuple(raw["reask"] if "reask" in raw else ("2",), what=f"步骤「{name}」human.reask")

    return {
        "when": when,
        "ready": _fn_ref("ready", "ready"),
        "deliver": _fn_ref("deliver", "deliver"),
        "on_accept": _fn_ref("on_accept", "on_accept"),
        "prompt": prompt_ref or prompt_text,
        "options": tuple(norm_opts),
        "accept": tuple(str(x) for x in accept),
        "reask": tuple(str(x) for x in reask),
        "feedback_key": str(raw.get("feedback_key", "human_feedback") or "").strip(),
    }
