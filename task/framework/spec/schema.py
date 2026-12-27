# -*- coding: utf-8 -*-
"""`steps.yaml` 的键白名单、归一化与子表校验（纯数据转换，不 import 任务代码）。"""

from __future__ import annotations

from pathlib import Path

from . import refs
from .model import CollabSpec, KernelError, Role

__all__ = [
    "MODEL_KEYS", "COLLAB_KEYS", "ROLE_KEYS", "VARIANT_KEYS",
    "REFRESH_EVERY", "SEES_ALL", "check_keys", "as_tuple",
    "normalize_collab",
]


MODEL_KEYS = ("name", "temperature", "max_tokens", "max_rounds", "max_attempts",
              "stream", "writes", "scope", "timeout", "episodes", "refresh_every",
              "heartbeat", "episode_timeout", "deadline", "progress", "nudge_after",
              "human")

COLLAB_KEYS = ("rounds", "max_no_improvement", "goal", "gate", "stop",
               "writes", "deliverable_role", "instruction", "roles")

ROLE_KEYS = ("name", "system", "system_file", "skills", "tools", "submit",
             "scope", "temperature", "max_tokens", "max_rounds", "submit_name")

VARIANT_KEYS = ("label", "id", "workdir", "tool_dir", "description")

REFRESH_EVERY = ("episode", "round")

SEES_ALL = "all"


def check_keys(row: dict, allowed: tuple, where: str) -> None:
    unknown = sorted(set(row) - set(allowed))
    if unknown:
        raise KernelError(f"{where} 有不认识的键：{unknown}"
                          f"（认识的：{'、'.join(allowed)}）")


def as_tuple(value, *, what: str) -> tuple:
    """`needs/sees/delivers` 的归一：字符串 = 一个键，列表 = 多个键（防标量拆成单字符）。"""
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


def normalize_collab(row: dict, flow_dir: Path, name: str, folder_name: str = "") -> CollabSpec:
    """`collab:` 块 -> `CollabSpec`（槽位存引用字符串，文件须在本步骤文件夹内）。"""
    block = row.get("collab")
    if not isinstance(block, dict):
        raise KernelError(f"步骤「{name}」的 collab: 必须是映射")
    check_keys(block, COLLAB_KEYS, f"步骤「{name}」的 collab")

    folder_name = folder_name or str(row.get("folder") or "").strip()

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
            if ":" not in system_file:
                raise KernelError(f"步骤「{name}」角色「{rname}」的 system_file 需写成 '文件名.py:属性'：{system_file!r}")
            system = refs.step_slot_ref(
                system_file, flow_dir, folder_name,
                what=f"角色「{rname}」的 system_file")
        else:
            system = str(r.get("system") or "").strip()
            if not system:
                raise KernelError(f"步骤「{name}」角色「{rname}」缺 system（或用 system_file 引用）")

        tools = r.get("tools")
        if isinstance(tools, str) and tools.strip():
            tools = refs.step_slot_ref(
                tools, flow_dir, folder_name, default_attr="make_tools",
                what=f"角色「{rname}」的 tools")
        elif isinstance(tools, (list, tuple)):
            tools = list(tools)
        elif tools is not None:
            raise KernelError(f"步骤「{name}」角色「{rname}」的 tools 只收引用字符串或列表")

        skills = tuple(str(x) for x in (r.get("skills") or ()))
        for sk in skills:
            if refs.looks_like_path(sk):
                refs.check_ref(sk, flow_dir, what=f"角色「{rname}」的技能手册")

        roles.append(Role(
            name=rname,
            system=system,
            skills=skills,
            tools=tools,
            submit=dict(r.get("submit") or {}),
            scope=str(r.get("scope") or "LLM1"),
            temperature=float(r.get("temperature", 0.1)),
            max_tokens=int(r.get("max_tokens", 2048)),
            max_rounds=int(r.get("max_rounds", 6)),
            submit_name=str(r.get("submit_name") or ""),
        ))

    def _ref(key, default_rel="", default_attr=""):
        raw = str(block.get(key) or "").strip()
        if not raw and not default_rel:
            return None
        return refs.step_slot_ref(raw, flow_dir, folder_name,
                                  default_rel=default_rel, default_attr=default_attr,
                                  what=f"步骤「{name}」的 collab.{key}")

    gate_ref = _ref("gate", default_rel="gate.py", default_attr="gate")
    stop_ref = _ref("stop")
    inst_ref = _ref("instruction")

    return CollabSpec(
        roles=roles,
        rounds=int(block.get("rounds", 3)),
        max_no_improvement=int(block.get("max_no_improvement", 2)),
        gate=gate_ref,
        stop=stop_ref,
        goal=str(block.get("goal") or ""),
        instruction=inst_ref,
        writes=str(block.get("writes") or ""),
        deliverable_role=str(block.get("deliverable_role") or ""),
    )
