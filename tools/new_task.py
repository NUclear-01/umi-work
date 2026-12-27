"""新任务包脚手架：按五种封闭范式模板生成 `task.yaml` + `flow/` 目录。

用法：
    python -X utf8 tools/new_task.py my_task --name "我的任务" --steps code,agent,confirm,gated-loop,collab
    python -X utf8 tools/new_task.py my_task --with-form --with-tracker
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "task"))

import yaml  # noqa: E402

PARADIGMS = ("code", "agent", "confirm", "gated-loop", "collab")

CODE_STEP = '''def run(io, env):
    io.progress("执行示例 code 步骤", "step")
    return {"answer": io.get("question", "")}
'''

AGENT_PROMPT = "你负责根据输入完成本步骤工作，调用工具或直接给出结果。输入：{{question}}\n"

AGENT_TOOLS = '''from framework.api import ToolSpec, openai_tool_schema


def make_tools(data, env, io):
    def _lookup(args, state):
        return "已知问题：" + str(data.get("question", ""))

    return [ToolSpec(name="lookup_input", description="读取输入参数",
                     parameters=openai_tool_schema({"detail": {"type": "string"}}, []),
                     fn=_lookup)]
'''

AGENT_STOP = '''def stop(io, env):
    return bool(io.get("agent_result"))
'''

GL_VERIFIER = '''def verify(io, env):
    """轮次/episode 边界刷新事实：返回要并入数据总线的 dict（无副作用则返回 {}）。"""
    return {"round_checked": True}


def note(io, env, before, now):
    return ""
'''

GL_STOP = '''def stop(io, env):
    return bool(io.get("loop_done"))
'''

CONFIRM_PY = '''def build_view(io, env):
    return {
        "prompt": "请确认当前结果是否可以交付？",
        "mode": "choice",
        "options": [
            {"value": "approve", "label": "通过，交付"},
            {"value": "revise", "label": "需要修改"},
            {"value": "abort", "label": "不交付（终止任务）"},
        ],
        "items": [{"label": "输入", "value": str(io.get("question", ""))}],
    }


def on_feedback(io, env, feedback):
    return {"review_feedback": feedback}
'''

COLLAB_GATE = '''from framework.api import ScoreCard


def gate(payload):
    """闸门打分：返回 ScoreCard（hard_ok 硬约束是否全过，quality 质量分）。"""
    text = str(payload) if payload is not None else ""
    return ScoreCard(hard_ok=bool(text), quality=float(min(10, len(text) // 10)))
'''

FORM_PY = '''def schema(base):
    base = dict(base or {})
    return {
        "title": "参数填写",
        "layout": "flat",
        "pages": [{
            "title": "基本参数",
            "fields": [
                {"key": "question", "label": "问题或目标描述", "type": "text",
                 "default": base.get("question", ""), "required": True},
            ],
        }],
    }


def parse_import(text, filename=""):
    from framework.api import parse_literal_assignments
    return parse_literal_assignments(text)
'''

TRACKER_PY = '''class Tracker:
    """任务侧状态机示例：Manager 只读取它产出的精简 brief（纯计算，不做 I/O）。"""

    def __init__(self):
        self.phase = "idle"
        self.done_steps = 0
        self.last_note = ""

    def feed(self, event, data_snapshot=None):
        t = event.get("type")
        if t == "task_start":
            self.phase = "running"
        elif t == "task_step":
            self.phase = f"step:{event.get('index', 0) + 1}"
        elif t == "task_progress":
            self.last_note = str(event.get("content") or "")[:120]
        elif t == "task_done":
            self.phase = str(event.get("status") or "done")

    def brief(self) -> dict:
        return {
            "phase": self.phase,
            "headline": f"当前阶段 {self.phase}",
            "progress_text": self.last_note,
            "metrics": {},
            "manager_hints": "本任务是通用示例，优先回答当前阶段与最近进展。",
        }
'''


def write_yaml(path: Path, obj) -> None:
    path.write_text(yaml.safe_dump(obj, allow_unicode=True, sort_keys=False), encoding="utf-8")


def make_step_files(folder: Path, paradigm: str, name: str, index: int) -> dict:
    folder.mkdir(parents=True, exist_ok=True)
    row = {"id": f"s{index}", "name": name, "paradigm": paradigm, "folder": folder.name}
    if paradigm == "code":
        (folder / "step.py").write_text(CODE_STEP, encoding="utf-8")
        row["delivers"] = ["answer"]
    elif paradigm == "agent":
        (folder / "prompt.md").write_text(AGENT_PROMPT, encoding="utf-8")
        (folder / "tools.py").write_text(AGENT_TOOLS, encoding="utf-8")
        (folder / "stop.py").write_text(AGENT_STOP, encoding="utf-8")
        row["delivers"] = ["agent_result"]
        row["budget"] = {"max_rounds": 6}
    elif paradigm == "confirm":
        (folder / "confirm.py").write_text(CONFIRM_PY, encoding="utf-8")
        row["delivers"] = ["confirmed"]
    elif paradigm == "gated-loop":
        (folder / "prompt.md").write_text("围绕目标迭代改进，每次调用工具提交改进结果。\n", encoding="utf-8")
        (folder / "verifier.py").write_text(GL_VERIFIER, encoding="utf-8")
        (folder / "stop.py").write_text(GL_STOP, encoding="utf-8")
        row["delivers"] = ["loop_result"]
        row["budget"] = {"episodes": 2, "max_rounds": 4}
        row["with"] = {"refresh_every": "round"}
    elif paradigm == "collab":
        (folder / "gate.py").write_text(COLLAB_GATE, encoding="utf-8")
        row["collab"] = {
            "rounds": 2,
            "goal": "多角色互馈完成方案",
            "gate": "gate.py:gate",
            "roles": [
                {"name": "proposer", "system": "你提出方案并调用提交工具。", "submit": {"plan": "方案内容"}},
                {"name": "reviewer", "system": "你评审并补充修改建议。", "submit": {"critique": "评审意见"}},
            ],
        }
    return row


def main() -> int:
    ap = argparse.ArgumentParser(description="按框架五范式契约生成新任务包")
    ap.add_argument("task_id", help="任务 id（字母数字下划线，目录名）")
    ap.add_argument("--name", default="", help="任务显示名")
    ap.add_argument("--steps", default="code,confirm", help="逗号分隔的范式序列：" + ",".join(PARADIGMS))
    ap.add_argument("--with-form", action="store_true", help="生成 form.py 表单定制")
    ap.add_argument("--with-tracker", action="store_true", help="生成 flow/_shared/status.py 状态机")
    ap.add_argument("--output", default="", help="父目录（默认 task/tasks），测试可指定临时目录")
    args = ap.parse_args()

    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", args.task_id):
        print("task_id 须以字母开头、只含字母数字下划线", file=sys.stderr)
        return 2
    parent_dir = Path(args.output) if args.output else (ROOT / "task" / "tasks")
    pkg = parent_dir / args.task_id
    if pkg.exists():
        print(f"目录已存在：{pkg}", file=sys.stderr)
        return 2

    kinds = [k.strip() for k in args.steps.split(",") if k.strip()]
    bad = [k for k in kinds if k not in PARADIGMS]
    if not kinds or bad:
        print(f"未知范式：{bad}；可选 {PARADIGMS}", file=sys.stderr)
        return 2

    (pkg / "flow" / "_shared").mkdir(parents=True)
    rows = []
    for i, kind in enumerate(kinds, 1):
        folder_name = f"{i}_{kind.replace('-', '_')}"
        rows.append(make_step_files(pkg / "flow" / folder_name, kind, folder_name, i))

    write_yaml(pkg / "flow" / "steps.yaml", {"spec": 2, "name": args.name or args.task_id, "steps": rows})

    spec = {
        "id": args.task_id,
        "name": args.name or args.task_id,
        "description": "新建任务（请补充描述）",
        "workdir": f"{args.task_id}_work",
    }
    if args.with_form:
        (pkg / "form.py").write_text(FORM_PY, encoding="utf-8")
        spec["form"] = "form.py"
    if args.with_tracker:
        (pkg / "flow" / "_shared" / "status.py").write_text(TRACKER_PY, encoding="utf-8")
        spec["status"] = "flow/_shared/status.py:Tracker"
    write_yaml(pkg / "task.yaml", spec)

    from tools.verify_task import verify_package  # noqa: E402
    problems = verify_package(pkg)
    if problems:
        print("脚手架生成后自检发现问题：", *problems, sep="\n  - ", file=sys.stderr)
        return 1
    print(f"已生成 {pkg}，自检通过。可继续修改 task.yaml 与 flow/ 内槽位。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
