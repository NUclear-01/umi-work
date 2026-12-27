# -*- coding: utf-8 -*-
"""任务注册表：纯 `task.yaml` 扫描发现与变体展开。

发现过程只做 YAML 解析与文件存在性检查，绝不 import 或 exec 任务包里的任何 `.py` 文件，
也不在发现期构造 `run` 闭包。所有条目中的目录路径字段统一使用 `pathlib.Path`。
"""

from __future__ import annotations

from pathlib import Path

import yaml

from .model import KernelError, VariantError
from .schema import VARIANT_KEYS, check_keys

__all__ = ["TASKS", "LOAD_ERRORS", "discover", "discover_tasks", "get_task", "resolve",
           "catalog", "reset", "candidate_packages"]

TASKS: dict[str, dict] = {}
LOAD_ERRORS: dict[str, str] = {}

_TASK_KEYS = ("id", "name", "description", "flow", "workdir", "form",
              "tags", "env", "variants", "inputs", "status")


def _default_tasks_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "tasks"


def _valid_segment(name: str) -> bool:
    s = str(name or "").strip()
    return bool(s) and s not in (".", "..") and "/" not in s and "\\" not in s and ".." not in s


def _slot_in_pkg(pkg: Path, ref: str, what: str) -> str:
    s = str(ref or "").strip()
    head, sep, attr = s.partition(":")
    head, attr = head.strip(), attr.strip()
    if not sep or not head.endswith(".py") or not attr:
        raise ValueError(f"{pkg.name} 的 {what} 必须写成 '文件.py:名称'，收到 {s!r}")
    p = (pkg / head).resolve()
    if pkg.resolve() not in p.parents:
        raise ValueError(f"{pkg.name} 的 {what} 必须位于任务包目录内：{head!r}")
    if not p.is_file():
        raise ValueError(f"{pkg.name} 的 {what} 文件不存在：{head}")
    return s


def _read_spec(pkg: Path) -> dict:
    doc = yaml.safe_load((pkg / "task.yaml").read_text(encoding="utf-8-sig")) or {}
    if not isinstance(doc, dict):
        raise ValueError("task.yaml 必须是一个映射")
    if "entry" in doc:
        raise ValueError(
            f"{pkg.name}/task.yaml 的 entry: 已不支持：请改用 env: 文件.py:函数名 声明环境装配")
    bad = sorted(set(doc) - set(_TASK_KEYS))
    if bad:
        raise ValueError(f"{pkg.name}/task.yaml 有不支持的键 {bad}（允许：{'、'.join(_TASK_KEYS)}）")

    tid = str(doc.get("id") or "").strip()
    if not tid:
        raise ValueError(f"{pkg.name}/task.yaml 缺必填 id")
    if tid != pkg.name:
        raise ValueError(f"task.yaml 的 id={tid!r} 必须等于目录名 {pkg.name!r}")

    flow_rel = str(doc.get("flow") or "flow").strip()
    if flow_rel != "flow":
        raise ValueError(f"{pkg.name}/task.yaml 的 flow 字段必须为 \"flow\"（当前 {flow_rel!r}）")
    if not (pkg / "flow" / "steps.yaml").is_file():
        raise ValueError(f"{pkg.name} 缺少 flow/steps.yaml")

    workdir = str(doc.get("workdir") or f"{tid}_work").strip()
    if not _valid_segment(workdir):
        raise ValueError(f"{pkg.name}/task.yaml 的 workdir={workdir!r} 非法（只能是单段目录名）")

    form_path = None
    if doc.get("form"):
        form_rel = str(doc["form"]).strip().replace("\\", "/")
        if not form_rel.endswith(".py"):
            raise ValueError(f"{pkg.name}/task.yaml 的 form 必须是 .py 文件路径：{form_rel!r}")
        fp = (pkg / form_rel).resolve()
        if pkg.resolve() not in fp.parents or not fp.is_file():
            raise ValueError(f"{pkg.name}/task.yaml 的 form 文件不存在或越界：{form_rel}")
        form_path = form_rel

    env_ref = ""
    if doc.get("env"):
        env_ref = _slot_in_pkg(pkg, str(doc["env"]), "env")

    status_ref = ""
    if doc.get("status"):
        if not isinstance(doc.get("status"), str):
            raise ValueError(f"{pkg.name}/task.yaml 的 status 必须是 '路径.py:类名' 字符串")
        status_ref = _slot_in_pkg(pkg, str(doc["status"]), "status")

    inputs = None
    if doc.get("inputs") is not None:
        inputs = doc["inputs"]
        if not isinstance(inputs, dict):
            raise ValueError(f"{pkg.name}/task.yaml 的 inputs 必须是映射")
        check_keys(inputs, ("files", "patterns", "description", "strip_timestamp", "presets"), f"{pkg.name} 的 inputs")
        if inputs.get("strip_timestamp") is not None and not isinstance(inputs["strip_timestamp"], bool):
            raise ValueError(f"{pkg.name} 的 inputs.strip_timestamp 必须是布尔值")
        if inputs.get("presets") is not None:
            if not isinstance(inputs["presets"], list) or not inputs["presets"]:
                raise ValueError(f"{pkg.name} 的 inputs.presets 必须是非空列表")
            seen_pids: set[str] = set()
            norm_presets = []
            for p in inputs["presets"]:
                if not isinstance(p, dict):
                    raise ValueError(f"{pkg.name} 的 inputs.presets 每项必须是映射")
                check_keys(p, ("id", "label", "description", "files", "patterns"), f"{pkg.name} inputs.presets 项")
                pid = str(p.get("id") or "").strip()
                if not pid or not _valid_segment(pid) or pid in seen_pids:
                    raise ValueError(f"{pkg.name} 的 inputs.presets id 非法或重复：{pid!r}")
                seen_pids.add(pid)
                label = str(p.get("label") or "").strip()
                if not label:
                    raise ValueError(f"{pkg.name} 的 inputs.presets {pid} 缺少 label")
                item = {"id": pid, "label": label,
                        "description": str(p.get("description") or "")}
                for k in ("files", "patterns"):
                    vals = p.get(k) or []
                    if not isinstance(vals, list) or not all(
                            isinstance(x, str) and _valid_segment(x) for x in vals):
                        raise ValueError(f"{pkg.name} 的 inputs.presets {pid}.{k} 必须是纯文件名/通配符列表")
                    item[k] = list(vals)
                norm_presets.append(item)
            inputs = dict(inputs, presets=norm_presets)
        for k in ("files", "patterns"):
            if k in inputs and inputs[k] is not None:
                if not isinstance(inputs[k], list) or not all(
                        isinstance(x, str) and _valid_segment(x) for x in inputs[k]):
                    raise ValueError(f"{pkg.name} 的 inputs.{k} 必须是纯文件名列表（不带路径分隔符）")
        if "description" in inputs and inputs["description"] is not None:
            inputs = dict(inputs, description=str(inputs["description"]))

    variants = {}
    raw_variants = doc.get("variants") or {}
    if not isinstance(raw_variants, dict):
        raise ValueError(f"{pkg.name}/task.yaml 的 variants 必须是映射")
    for key, raw in raw_variants.items():
        key = str(key).strip()
        if not key or not isinstance(raw, dict):
            raise ValueError(f"{pkg.name}/task.yaml 的 variants.{key} 必须是映射")
        check_keys(raw, VARIANT_KEYS, f"{pkg.name}/task.yaml 的 variants.{key}")
        vid = str(raw.get("id") or f"{tid}_{key}").strip()
        if vid == tid:
            raise VariantError(f"任务 {tid} 的变体 {key} 的 id 不该和本体同名")
        vwd = str(raw.get("workdir") or f"{vid}_work").strip()
        if not _valid_segment(vwd):
            raise ValueError(f"{pkg.name} 的变体 {key} workdir={vwd!r} 非法")
        variants[key] = {
            "key": key,
            "id": vid,
            "label": str(raw.get("label") or ""),
            "workdir": vwd,
            "tool_dir": raw.get("tool_dir"),
            "description": str(raw.get("description") or ""),
        }

    tags = [str(t) for t in (doc.get("tags") or [])]
    return {
        "id": tid,
        "name": str(doc.get("name") or tid),
        "description": str(doc.get("description") or ""),
        "flow": "flow",
        "workdir": workdir,
        "form_path": form_path,
        "tags": tags,
        "env": env_ref,
        "env_ref": env_ref,
        "inputs": inputs,
        "status": status_ref,
        "variants": variants,
    }


def _make_entry(pkg: Path, spec: dict, *, variant_info: dict | None = None) -> dict:
    flow_dir = (pkg / "flow").resolve()
    if variant_info is None:
        return {
            "id": spec["id"],
            "name": spec["name"],
            "description": spec["description"],
            "flow": "flow",
            "workdir": spec["workdir"],
            "pkg_dir": pkg.resolve(),
            "flow_dir": flow_dir,
            "form_path": spec["form_path"],
            "variant": "",
            "variant_of": "",
            "tool_dir": None,
            "inputs": spec["inputs"],
            "status": spec["status"],
            "tags": list(spec["tags"]),
            "env": spec["env"],
            "env_ref": spec["env_ref"],
            "variants": dict(spec["variants"]),
        }
    td = variant_info.get("tool_dir")
    tool_dir = None
    if td:
        p = Path(str(td))
        tool_dir = p if p.is_absolute() else (pkg / p).resolve()
    vid = variant_info["id"]
    return {
        "id": vid,
        "name": f"{spec['name']}（{variant_info['label'] or variant_info['key']}）",
        "description": variant_info["description"] or spec["description"],
        "flow": "flow",
        "workdir": variant_info["workdir"],
        "pkg_dir": pkg.resolve(),
        "flow_dir": flow_dir,
        "form_path": spec["form_path"],
        "variant": variant_info["key"],
        "variant_of": spec["id"],
        "tool_dir": tool_dir,
        "inputs": spec["inputs"],
        "status": spec["status"],
        "tags": list(spec["tags"]),
        "env": spec["env"],
        "env_ref": spec["env_ref"],
        "variants": dict(spec["variants"]),
    }


def candidate_packages(root: Path | None = None) -> list[Path]:
    base = Path(root) if root else _default_tasks_dir()
    if not base.is_dir():
        return []
    return [d for d in sorted(base.iterdir())
            if d.is_dir() and not d.name.startswith((".", "_")) and (d / "task.yaml").is_file()]


def discover(tasks_dir=None, force: bool = False, *, root=None) -> dict[str, dict]:
    """扫描任务目录填充 `TASKS` 与 `LOAD_ERRORS`（纯 YAML，零 exec）。

    `force=True` 清空缓存全量重扫；`force=False` 重新解析并刷新已存在的包，保留其它缓存。
    """
    base = Path(tasks_dir or root) if (tasks_dir or root) else _default_tasks_dir()
    if force:
        TASKS.clear()
        LOAD_ERRORS.clear()

    for pkg in candidate_packages(base):
        tid = pkg.name
        try:
            spec = _read_spec(pkg)
            # 清理本包旧条目再写入最新声明
            for old_id in [k for k, v in TASKS.items()
                           if Path(v.get("pkg_dir", ".")).resolve() == pkg.resolve()]:
                TASKS.pop(old_id, None)
            base_entry = _make_entry(pkg.resolve(), spec)
            TASKS[spec["id"]] = base_entry
            for vinfo in spec["variants"].values():
                ventry = _make_entry(pkg.resolve(), spec, variant_info=vinfo)
                TASKS[ventry["id"]] = ventry
            LOAD_ERRORS.pop(tid, None)
        except Exception as e:                     # noqa: BLE001
            for old_id in [k for k, v in TASKS.items()
                           if Path(v.get("pkg_dir", ".")).resolve() == pkg.resolve()]:
                TASKS.pop(old_id, None)
            LOAD_ERRORS[tid] = f"{type(e).__name__}: {e}"
    return TASKS


def discover_tasks(tasks_dir=None, force: bool = False) -> tuple[dict, dict]:
    """发现任务并返回 `(TASKS, LOAD_ERRORS)`。"""
    discover(tasks_dir=tasks_dir, force=force)
    return TASKS, LOAD_ERRORS


def get_task(task_id: str, variant: str = "") -> dict | None:
    """按任务 id（或变体展开后的完整 id）与可选变体 key 查询注册表条目。"""
    if not TASKS and not LOAD_ERRORS:
        discover()
    tid = str(task_id or "").strip()
    if variant:
        base = TASKS.get(tid)
        if base is None or base.get("variant"):
            return None
        vkey = str(variant).strip()
        vinfo = (base.get("variants") or {}).get(vkey)
        vid = vinfo["id"] if vinfo else f"{tid}_{vkey}"
        hit = TASKS.get(vid)
        return hit if hit is not None and hit.get("variant") == vkey else None
    return TASKS.get(tid)


def resolve(task_id: str, variant: str = "") -> dict | None:
    """`get_task` 的别名。"""
    return get_task(task_id, variant)


def catalog() -> list[dict]:
    """纯 YAML 元数据列表（每个基础任务一项，含变体 key 列表与步骤数；绝不 exec 任务代码）。"""
    from .describe import manifest

    if not TASKS and not LOAD_ERRORS:
        discover()
    out = []
    for tid in sorted(TASKS):
        e = TASKS[tid]
        if e.get("variant"):
            continue
        m = manifest(e)
        item = {
            "id": e["id"],
            "name": e["name"],
            "description": e["description"],
            "tags": list(e["tags"]),
            "workdir": e["workdir"],
            "flow": "flow",
            "form": e.get("form_path"),
            "status": e.get("status") or "",
            "inputs": e.get("inputs"),
            "variants": sorted((e.get("variants") or {}).keys()),
            "variant_details": [
                {"key": k, "label": v.get("label") or k, "id": v.get("id")}
                for k, v in sorted((e.get("variants") or {}).items())
            ],
            "step_count": len(m.get("steps") or []),
        }
        out.append(item)
    return out


def reset() -> None:
    TASKS.clear()
    LOAD_ERRORS.clear()
