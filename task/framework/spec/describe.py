# -*- coding: utf-8 -*-
"""任务清单 `manifest`：纯 `task.yaml` + `flow/steps.yaml` YAML 投影（绝不 load_flow 或 exec）。"""

from __future__ import annotations

import copy
from pathlib import Path

import yaml

from .load import V2_STEP_KEYS, load_steps
from .model import KernelError

__all__ = ["manifest_for_dir", "manifest", "manifest_for_id", "task_manifest"]

_PROJ_KEYS = tuple(k for k in V2_STEP_KEYS)


def _read_task_yaml(pkg_dir: Path) -> dict:
    f = Path(pkg_dir) / "task.yaml"
    if not f.is_file():
        raise KernelError(f"{pkg_dir} 里没有 task.yaml")
    doc = yaml.safe_load(f.read_text(encoding="utf-8-sig")) or {}
    if not isinstance(doc, dict):
        raise KernelError(f"{f} 必须是映射")
    return doc


def manifest_for_dir(pkg_dir, *, variant: str = "", extra: dict | None = None) -> dict:
    """按任务包目录生成纯 YAML 只读投影。"""
    pkg = Path(pkg_dir).resolve()
    spec = _read_task_yaml(pkg)
    flow_rel = str(spec.get("flow") or "flow").strip() or "flow"
    flow_dir = pkg / flow_rel
    doc = load_steps(flow_dir)

    steps = []
    for row in doc.get("steps") or []:
        item = {k: copy.deepcopy(row[k]) for k in _PROJ_KEYS if k in row}
        item["paradigm"] = str(row.get("paradigm") or "code")
        if "id" not in item and row.get("name"):
            item["id"] = row["name"]
        steps.append(item)

    tid = str(spec.get("id") or pkg.name)
    workdir = str(spec.get("workdir") or f"{tid}_work")
    name = str(spec.get("name") or tid)
    vkey = str(variant or "")

    variants = spec.get("variants") or {}
    if vkey and isinstance(variants, dict) and isinstance(variants.get(vkey), dict):
        v = variants[vkey]
        tid = str(v.get("id") or f"{tid}_{vkey}")
        workdir = str(v.get("workdir") or f"{tid}_work")
        label = str(v.get("label") or vkey)
        name = f"{name}（{label}）"

    out = {
        "id": tid,
        "name": name,
        "description": str(spec.get("description") or ""),
        "tags": list(spec.get("tags") or []),
        "workdir": workdir,
        "flow": flow_rel,
        "steps": steps,
        "variants": sorted(variants.keys()) if isinstance(variants, dict) else [],
    }
    if spec.get("form"):
        out["form"] = str(spec["form"])
    if spec.get("inputs") is not None:
        out["inputs"] = copy.deepcopy(spec["inputs"])
    if vkey:
        out["variant"] = vkey
    for k, v in (extra or {}).items():
        if v is not None:
            out[k] = v
    return out


def manifest(task_entry_or_id, *, variant: str = "") -> dict:
    """按注册表条目或任务 id 生成 manifest（纯 YAML，不执行任何任务代码）。"""
    if isinstance(task_entry_or_id, str):
        from . import registry
        entry = registry.get_task(task_entry_or_id, variant=variant)
        if entry is None:
            raise KernelError(f"注册表里没有任务 {task_entry_or_id!r}"
                              + (f" 变体 {variant!r}" if variant else ""))
        return manifest(entry)
    entry = task_entry_or_id or {}
    pkg = entry.get("pkg_dir")
    if not pkg:
        raise KernelError(f"任务条目 {entry.get('id')!r} 没有 pkg_dir")
    vkey = variant if variant is not None else (entry.get("variant") or "")
    if variant == "" and entry.get("variant"):
        vkey = entry["variant"]
    extra = {}
    if entry.get("variant"):
        # 变体条目自身的 id/name/workdir 与 task.yaml 变体段一致，直接沿用条目字段
        extra.update({"id": entry.get("id"), "name": entry.get("name"),
                      "workdir": entry.get("workdir")})
    return manifest_for_dir(pkg, variant=vkey or "", extra=extra)


def manifest_for_id(task_id: str, variant: str = "") -> dict:
    return manifest(task_id, variant=variant)


def task_manifest(task_id: str, variant: str = "") -> dict:
    return manifest(task_id, variant=variant)
