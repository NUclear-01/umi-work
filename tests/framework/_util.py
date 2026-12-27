"""框架层测试内部工具：在临时目录快速拼装声明式任务包。"""

from __future__ import annotations

from pathlib import Path

import yaml


def write_task_pkg(root: Path, task_id: str, steps: list[dict], *,
                   task_extra: dict | None = None, files: dict[str, str] | None = None,
                   step_spec: int = 2) -> dict:
    pkg = Path(root) / task_id
    flow = pkg / "flow"
    flow.mkdir(parents=True, exist_ok=True)
    spec = {"id": task_id, "name": task_id, "description": "测试夹具任务", "workdir": f"{task_id}_work"}
    if task_extra:
        spec.update(task_extra)
    (pkg / "task.yaml").write_text(yaml.safe_dump(spec, allow_unicode=True, sort_keys=False), encoding="utf-8")
    doc = {"spec": step_spec, "name": task_id, "steps": steps}
    (flow / "steps.yaml").write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), encoding="utf-8")
    for row in steps:
        folder = row.get("folder")
        if folder and not folder.startswith("_"):
            (flow / folder).mkdir(parents=True, exist_ok=True)
    for rel, content in (files or {}).items():
        p = pkg / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    form_path = spec.get("form") if spec.get("form") else None
    return {
        "id": task_id,
        "name": spec["name"],
        "pkg_dir": pkg,
        "flow_dir": flow,
        "flow": "flow",
        "workdir": spec["workdir"],
        "form_path": form_path,
        "form": form_path,
        "inputs": spec.get("inputs"),
        "status": spec.get("status"),
        "env": spec.get("env"),
        "variant": "",
    }
