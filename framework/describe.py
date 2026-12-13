# framework/describe.py
"""任务清单（manifest）：**从 task.yaml + flow.yaml 投影出来的一份只读描述**。

谁用它
------
  · `devtools/verify_task.py`：一条命令自检"声明面是否自洽"；
  · 任务作者想确认"我这个任务一共几步、每步吃什么产什么"，直接看它。

为什么单独一层
--------------
任务是什么、几步、每步要什么/给什么/产出哪些文件 —— 这些**已经**由 `task.yaml` 与
`flow.yaml` 声明了。manifest 只是把它们整理成"稳定的 JSON 形状"，不是第二份真值。
字段改动只在这里发生，消费方就不会各写一套解析。
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from .kernel.flow_yaml import load_flow
from .kernel.spec import KernelError

__all__ = ["SCHEMA_VERSION", "manifest_for_dir", "manifest", "manifest_for_id"]

SCHEMA_VERSION = 1


def _read_task_yaml(pkg_dir: Path) -> dict:
    f = pkg_dir / "task.yaml"
    if not f.is_file():
        raise KernelError(f"{pkg_dir} 里没有 task.yaml（注册契约只有这一条）")
    doc = yaml.safe_load(f.read_text(encoding="utf-8-sig")) or {}
    if not isinstance(doc, dict):
        raise KernelError(f"{f} 必须是映射")
    return doc


def manifest_for_dir(pkg_dir, *, env=None, extra: dict | None = None) -> dict:
    """按任务包目录生成 manifest（不执行任何步骤）。"""
    pkg = Path(pkg_dir).resolve()
    spec = _read_task_yaml(pkg)
    flow_rel = str(spec.get("flow") or "flow").strip() or "flow"
    flow_dir = (pkg / flow_rel).resolve()
    wf = load_flow(flow_dir, env=env)

    steps, produced, needed = [], {}, {}
    for s in wf.steps:
        steps.append({
            "name": s.name,
            "kind": s.executor,
            "needs": list(s.needs or ()),
            "sees": list(s.sees or ()),
            "delivers": list(s.gives or ()),
            "deliverable": bool(s.deliverable),
            "deliverables": [dict(d) for d in (s.deliverables or ())],
            "console": bool(s.console),
            "note": s.note,
        })
        for key in (s.gives or ()):
            produced.setdefault(str(key), s.name)
        for key in (s.needs or ()):
            needed.setdefault(str(key), []).append(s.name)

    out = {
        "schema_version": SCHEMA_VERSION,
        "id": str(spec.get("id") or pkg.name),
        "name": str(spec.get("name") or ""),
        "description": str(spec.get("description") or ""),
        "flow": flow_rel,
        "workdir": str(spec.get("workdir") or f"{spec.get('id') or pkg.name}_work"),
        "form_module": str(spec.get("form") or ""),
        "skill": str(spec.get("skill") or ""),
        "tags": list(spec.get("tags") or []),
        "env": str(spec.get("env") or ""),
        "variants": sorted((spec.get("variants") or {}).keys()),
        "steps": steps,
        "produced": produced,
        "needed": needed,
    }
    out.update(extra or {})
    return out


def manifest(task_def: dict) -> dict:
    """按注册表条目生成 manifest（id / pkg_dir / variant 等透传）。"""
    pkg = task_def.get("pkg_dir")
    if not pkg:
        raise KernelError(f"任务条目 {task_def.get('id')!r} 没有 pkg_dir")
    extra = {k: task_def.get(k) for k in
             ("id", "variant", "variant_of", "tool_dir", "workdir") if task_def.get(k) is not None}
    return manifest_for_dir(pkg, extra=extra)


def manifest_for_id(task_id: str) -> dict:
    """按任务 id 生成 manifest（需要注册表已发现）。"""
    from . import registry

    entry = registry.TASKS.get(task_id)
    if entry is None:
        raise KernelError(f"注册表里没有任务 {task_id!r}（现有：{sorted(registry.TASKS)}）")
    return manifest(entry)


if __name__ == "__main__":                       # pragma: no cover
    import sys

    print(json.dumps(manifest_for_id(sys.argv[1]), ensure_ascii=False, indent=2))