# -*- coding: utf-8 -*-
"""新建任务的脚手架：**生成一份能直接跑的空任务**（框架侧一行不改）。

    python devtools/new_task.py my_task "我的任务" \\
        --steps read,measure,report --agent measure --tool dxf_measure.py

生成的东西（全部落在 `tasks/<id>/`）：

    task.yaml               任务声明（id / name / flow / workdir）——**注册就靠它**
    flow/flow.yaml          流程（needs 已经串好）
    flow/1_read/step.py     code 步模板（可自由改写）
    flow/2_measure/         agent 步模板（contract / prompt / instruction / skill / tool）
    flow/3_report/step.py   code 步模板（带产物声明）
    flow/_shared/toolchain/ 工具链存放说明（给了 --tool 时）
    tests/test_<id>.py      冒烟测试（假模型把整条链跑到底）

没有 Python 入口文件：真要挂运行期活对象（worker、账本…），
按 `task.yaml` 顶部说明加 `env: env.py:build_env`，那个文件导出 `build_env(base) -> 任意对象`。
**任务不自己 load_flow**：框架按 `flow:` 装配。
"""

from __future__ import annotations

import argparse
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
TASKS = ROOT / "tasks"

STEP_DOC = """# -*- coding: utf-8 -*-
\"\"\"{name}（code 步）。

**这段代码怎么写是自由的**，框架只认三件事：
    · 签名 `run(io, env)`（env 由 task.yaml 的 `env:` 装配；没写 env 时是框架的 EnvBase）
    · 返回值是 dict，键名与 flow.yaml 里这一步的 `delivers` 对得上
    · 失败就抛异常（别 return 空 dict 冒充成功）

`io` 能用的（**只用门面；`io.ctx/io.step/io.workflow` 已经关掉了**）：
    io.progress(text, kind="")     时间线播一行
    io.ask(prompt) / io.ask_form() / io.ask_number()
    io.checkpoint(prompt, mode=…)  挂起等人（choice / guide / multi_guide …）
    io.check_stop()                用户点了中止就抛（长循环每圈调一次）
    io.raw() / io.get(k)           读运行态（只读快照）
    io.put(k, v)                   写运行态
    io.deliver(filename)           登记产物（必须已在 outputs/ 且 yaml 里声明过）
    io.decl()                      本步的声明（产物/轮次预算），只读
    io.flow()                      整条流程的声明（只读）
    io.outputs_dir() / io.session_dir() / io.task_dir()
    io.program(argv, ...)          跑程序（流式进命令行面板）
    io.console(label)              命令行面板的一块（逐行喂 write/close）
\"\"\"

from __future__ import annotations
"""

AGENT_CONTRACT = '''# -*- coding: utf-8 -*-
"""agent 步的输出契约：模型必须交出来的字段（框架负责校验/合并）。"""

from __future__ import annotations

from framework.api import Integer, Record


RECORD = Record(
    Integer("value", "取值", default=0, minimum=0, maximum=1000),
)
'''

AGENT_PROMPT = '''# -*- coding: utf-8 -*-
"""静态任务书：第一次请求就发出去，之后不变。"""

PROMPT = """你在「{name}」这一步负责给出一个结论。

你会看到上游算好的事实。请交出一个 0-1000 的整数 value。
**结论不由你自己说**：先交一版候选拿程序算的结论，再按它改；最后按契约字段交出 value。
理由不超过三行。"""
'''

AGENT_INSTRUCTION = '''# -*- coding: utf-8 -*-
"""每轮指令：每次调用模型前重算（episode 之间也重算），所以能带上最新事实。"""

from __future__ import annotations


def build(data: dict) -> str:
    v = data.get("verdict") or {}
    lines = ["上游事实：\\n"
             f"- __KEY__ = {data.get('__KEY__')!r}"]
    if v:
        # 这一行就是"指令每轮按刚测出来的事实重建"：少了 refresh，模型第二轮还在凭
        # 第一轮自己写的草稿回忆"我刚才交的是几"。
        lines.append(f"上一版实测：候选 {v.get('候选')}，余量 {v.get('余量')}，"
                     f"{'合格' if v.get('clean') else '不合格'}。")
    else:
        lines.append("还没有任何实测结论：先交一版候选。")
    lines.append("改了主意就先复测，最后按契约字段交出 value。")
    return "\\n".join(lines)
'''

AGENT_SKILL = '''# {name} · 作业手册

## 这一步要做什么

给出一个 `value`。判断依据写在这里（领域知识），不要塞进代码注释。

## 交之前自查

- value 落在 0-1000；
- 理由不超过三行；
- 不要编造上游没给的数。
'''

AGENT_TOOLS = '''# -*- coding: utf-8 -*-
"""agent 步的工具（`tool/*.py` 自动发现：`make_tools(data, env, io)`）。

用不上就把 tool/ 整个删掉。约定：返回 `framework.api.ToolSpec` 列表；实现收
`(args, state)`，返回 dict 或 JSON 字符串；失败时的形状是 `{"error": "…"}`。

`flow.yaml` 的 `model.progress` 要列出这里"交一版"的那个工具名 —— 不声明，框架就分不清
"在读资料"和"在交卷"，`nudge_after` 那条提醒没有依据。
"""

from __future__ import annotations

import json

from framework.api import ToolSpec, load_sibling

judge = load_sibling(__file__, "../../_shared/rule.py").judge


def make_tools(data: dict, env, io=None) -> list:
    def _try_candidate(args, state):
        raw = (args or {}).get("value")
        if raw is None:
            return json.dumps({"error": "value 要传一个 0-1000 的整数"}, ensure_ascii=False)
        return json.dumps(judge(raw), ensure_ascii=False)

    return [ToolSpec(
        name="try_candidate",
        description="交一版候选 value，拿程序算的结论（余量合不合格）。改主意之前先试一版。",
        parameters={"type": "object",
                    "properties": {"value": {"type": "integer", "description": "0-1000 的候选"}},
                    "required": ["value"]},
        fn=_try_candidate)]
'''

# 口径住在 `flow/_shared/`（而不是步骤文件夹里）：`2_xxx/` 这种目录名不是合法模块名，
# 步骤之间没法互相 import，而刷新钩子与工具必须共用**同一条**算式。
SHARED_RULE = '''# -*- coding: utf-8 -*-
"""这一步的口径（唯一真值）—— 生成时是占位算式，换成你的领域判据。

住在这里而不是步骤文件夹里：`2_xxx/` 不是合法模块名，刷新钩子与工具没法互相 import；
同一条算式抄两遍，早晚漂成两份真值。
"""

from __future__ import annotations

LIMIT = 1000


def judge(candidate) -> dict:
    """一次"交卷"的结论：合不合格、离上限还有多少。"""
    n = int(candidate)
    return {"clean": 0 <= n <= LIMIT, "候选": n, "余量": LIMIT - n}
'''

AGENT_REFRESH = '''# -*- coding: utf-8 -*-
"""轮次刷新钩子（`flow.yaml` 的 `refresh:` 与 `stop_when:` 指这里）。

这一份是整套迭代范式的最小可用样板。少了它，`model.episodes: N` 只是"拿同一份上下文
重问 N 遍"（docs/09 规则 1）—— 模型每一轮看到的还是第一轮的旧话。三个函数各管一段：

    refresh(io, env) -> dict      每个 episode 开始前，把新事实算回运行态
    note(io, env, before, after)  `refresh_every: round` 时，每次工具往返之后往对话里
                                  插一条"这之间变了什么"（同文件 ⇒ 自动发现，不是 yaml 键）
    stop(io, env) -> bool         确定性判据：达标就收手，不等模型自己说"可以了"
"""

from __future__ import annotations

from framework.api import load_sibling

judge = load_sibling(__file__, "../_shared/rule.py").judge


def refresh(io, env) -> dict:
    data = io.raw()
    gave = data.get("__KEY__") or {}
    cand = gave.get("value") if isinstance(gave, dict) else None
    return {"checks": int(data.get("checks") or 0) + 1,
            "verdict": judge(cand) if cand is not None else {}}


def note(io, env, before: dict, after: dict) -> str:
    """事实卡的措辞。框架只会写 `verdict：{…}`，说人话是任务自己的事。"""
    v = (after or {}).get("verdict") or {}
    if not v:
        return "⚡ 事实更新｜还没有实测结论，先交一版候选"
    return (f"⚡ 事实更新｜候选 {v.get('候选')} 余量 {v.get('余量')}"
            f"｜{'合格' if v.get('clean') else '不合格，继续改'}")


def stop(io, env) -> bool:
    return bool(((io.raw().get("verdict") or {}).get("clean")))
'''

TASK_YAML = '''# 任务声明：**元信息的唯一真源**。
# 放好这个文件 + flow/ 目录，注册表（framework/registry.py::discover()）就认得这个任务。
# `id` 必须等于目录名；要自定义运行期上下文（会话句柄、worker）时再加：
#     env: env.py:build_env      # 那个文件导出 build_env(base) -> 任意对象（worker/账本…）

id: {id}
name: {name}
description: {desc}
flow: flow
workdir: {id}_work
tags: []
'''

SMOKE = '''# -*- coding: utf-8 -*-
"""{name} · 冒烟测试：假模型把整条链跑到底（不需要真 LLM / CAD）。"""

from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from _support import sandbox  # noqa: E402   # 沙箱在系统临时目录，仓库里不留残渣
from framework import registry  # noqa: E402
import framework.kernel.agent as K  # noqa: E402
from framework.context import TaskContext  # noqa: E402
from framework.kernel.flow_yaml import load_flow  # noqa: E402

PKG = ROOT / "tasks" / "{id}"
FLOW = PKG / "flow"


class _Out:
    ok = True
    message = "ok"
    notes: list = []
    violations: list = []
    rounds = 1
    attempts = 1
    changed = ["value"]
    values = {"value": 7}


def _fake_run_node(node, *, instruction, base_state, ctx=None, client=None, stop_when=None):
    return _Out()


class Ctx(TaskContext):
    def __init__(self, session):
        events: list = []
        super().__init__(emit=events.append, session_dir=session)
        self.events = events


def test_task_is_registered():
    registry.discover()
    assert "{id}" in registry.TASKS, sorted(registry.TASKS)


def test_chain_runs_with_a_fake_model():
    real = K.run_node
    K.run_node = _fake_run_node
    session = sandbox("{id}")
    (session / "outputs").mkdir(parents=True)
    try:
        wf = load_flow(FLOW.resolve())
        ctx = Ctx(session)
        ctx.task_dir = PKG
        wf.run(ctx)
        labels = [e.get("label") for e in ctx.events if e.get("type") == "task_step"]
        assert labels, "一步都没跑"
        arts = [e.get("filename") for e in ctx.events if e.get("type") == "task_artifact"]
        assert arts, "右栏没有任何产物"
    finally:
        K.run_node = real
        # 沙箱不用手工清：_support.sandbox() 的临时根在进程退出时整体删除


if __name__ == "__main__":
    failed = 0
    for fn_name, fn in sorted(globals().items()):
        if fn_name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {fn_name}")
            except AssertionError as e:
                failed += 1
                print(f"FAIL {fn_name}\\n  {e}")
    print(f"\\n{failed} failed")
    sys.exit(1 if failed else 0)
'''

TOOL_README = """# 工具链

把 `{tool}` 等实际程序放这里。

规矩：
1. **不改它们**。要调参（并行进程数之类）从我们自己这层注入（环境变量 / 启动器）；
2. 加一条指纹测试把哈希钉住（参照 `tests/test_tool_fingerprint.py`），
   否则出了怪现象永远分不清"是工具坏了"还是"编排坏了"；
3. 这些脚本只在 worker 子进程里跑（cwd = 会话工作目录），不 import 进主进程。
"""


def _key(folder: str) -> str:
    return re.sub(r"^\d+_", "", folder)


def _code_step(path: pathlib.Path, name: str, key: str, body: list[str],
               *, needs_outputs: bool = False) -> None:
    """写一个 code 步。`body` 是函数体内的行（不带缩进）。"""
    head = STEP_DOC.format(name=name)
    if needs_outputs:
        head += "\nimport pathlib\n"
    lines = [head, "", "", "def run(io, env) -> dict:"]
    lines.append(f'    io.progress("「{name}」开始")')
    lines += [f"    {ln}" if ln else "" for ln in body]
    lines.append(f'    return {{"{key}": {{"status": "TODO"}}}}')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def scaffold(task_id: str, name: str, desc: str, steps: list[str],
             agent: str = "", tool: str = "", force: bool = False) -> pathlib.Path:
    tid = re.sub(r"[^a-z0-9_]+", "_", str(task_id).strip().lower())
    if not tid or not tid[0].isalpha():
        raise SystemExit(f"任务 id 不合法：{task_id!r}（小写字母开头，允许数字与下划线）")
    pkg = TASKS / tid
    if pkg.exists() and not force:
        raise SystemExit(f"{pkg} 已存在；换个 id，或加 --force 覆盖")

    flow = pkg / "flow"
    flow.mkdir(parents=True, exist_ok=True)

    plan = []
    for i, raw in enumerate(steps, 1):
        folder = f"{i}_{re.sub(r'[^a-z0-9_]+', '_', raw.strip().lower()).strip('_') or 'step'}"
        plan.append((folder, raw.strip() == agent, raw.strip()))
    if agent and not any(a for _, a, _ in plan):
        raise SystemExit(f"--agent {agent!r} 不在 --steps 里：{[s for _, _, s in plan]}")

    yaml_lines = [f"name: {name}", f"description: {desc}", "steps:"]
    prev = ""
    for folder, is_agent, raw_name in plan:
        key = _key(folder)
        d = flow / folder
        d.mkdir(parents=True, exist_ok=True)

        yaml_lines += ["", f"  - name: {raw_name}",
                       f"    type: {'agent' if is_agent else 'code'}",
                       f"    folder: {folder}"]
        if prev:
            yaml_lines.append(f"    needs: [{prev}]")
        yaml_lines.append(f"    delivers: [{key}]")

        if is_agent:
            (d / "contract.py").write_text(AGENT_CONTRACT, encoding="utf-8", newline="\n")
            (d / "prompt.py").write_text(
                AGENT_PROMPT.replace("{name}", raw_name), encoding="utf-8", newline="\n")
            (d / "instruction.py").write_text(
                AGENT_INSTRUCTION.replace("__KEY__", prev or "input"),
                encoding="utf-8", newline="\n")
            # 口径的唯一真值：工具与刷新钩子共用同一条算式（见那个文件里的说明）
            shared = flow / "_shared"
            shared.mkdir(exist_ok=True)
            (shared / "rule.py").write_text(SHARED_RULE, encoding="utf-8", newline="\n")
            # 迭代三件套：refresh（把新事实算回运行态）+ note（事实卡措辞，同文件自动发现）
            # + stop（确定性判据）。少了 refresh 的 episodes 就是"拿同一份上下文重问一遍"。
            (d / "refresh.py").write_text(
                AGENT_REFRESH.replace("__KEY__", key), encoding="utf-8", newline="\n")
            (d / "skill").mkdir(exist_ok=True)
            (d / "skill" / "manual.md").write_text(
                AGENT_SKILL.replace("{name}", raw_name), encoding="utf-8", newline="\n")
            (d / "tool").mkdir(exist_ok=True)
            (d / "tool" / "tools.py").write_text(AGENT_TOOLS, encoding="utf-8", newline="\n")
            yaml_lines += [f"    sees: [{prev or 'input'}, verdict]   # needs 是依赖，sees 是模型能看见什么",
                           f"    contract: {folder}/contract.py:RECORD",
                           "    refresh: " + f"{folder}/refresh.py:refresh",
                           "    stop_when: " + f"{folder}/refresh.py:stop",
                           "    model:",
                           f"      writes: {key}",
                           "      temperature: 0",
                           "      max_rounds: 8",
                           "      max_attempts: 1",
                           "      episodes: 3                 # 轮次预算（唯一真源）",
                           "      progress: [try_candidate]   # 什么才算「这轮交了卷」",
                           "      nudge_after: 1              # 连着几轮只读不交卷就提醒",
                           "      refresh_every: round        # 事实按每次工具往返刷回对话",
                           "      timeout: 300.0",
                           "      stream: true"]
        else:
            first = not prev
            body = (["data = io.raw()",
                     'io.progress(f"运行态里的键：{sorted(data)}")'] if not first else
                    ['io.progress("（TODO：把这里换成真实现）")'])
            _code_step(d / "step.py", raw_name, key, body)
        prev = key

    # 最后一步如果是 code 步，给它加产物声明与落盘代码
    last_folder, last_agent, last_name = plan[-1]
    if not last_agent:
        last_key = _key(last_folder)
        (flow / last_folder / "step.py").write_text(
            STEP_DOC.format(name=last_name) + "\nimport pathlib\n\n\n"
            "def run(io, env) -> dict:\n"
            f'    io.progress("「{last_name}」开始")\n'
            "    out = io.outputs_dir() / "
            f"'{tid}_report.txt'\n"
            "    out.parent.mkdir(parents=True, exist_ok=True)\n"
            "    out.write_text('ok\\n', encoding='utf-8')\n"
            "    io.deliver(out.name)\n"
            '    io.progress(f"报告已写出：{out.name}")\n'
            f'    return {{"{last_key}": {{"status": "written", "file": out.name}}}}\n',
            encoding="utf-8", newline="\n")
        yaml_lines += ["    deliverables:",
                       f"      - {{file: {tid}_report.txt, label: 运行报告}}"]

    (flow / "flow.yaml").write_text("\n".join(yaml_lines) + "\n",
                                    encoding="utf-8", newline="\n")
    # 注册靠这个文件：放进 tasks/<id>/ 就自动被发现（不需要任何 Python 入口）
    (pkg / "task.yaml").write_text(
        TASK_YAML.replace("{id}", tid).replace("{name}", name).replace("{desc}", desc),
        encoding="utf-8", newline="\n")

    if tool:
        # 工具链 = 工程脚本黑盒，按"谁用"分目录；运行前由 assemble 扁平铺进会话目录。
        # 注意与 `<step>/tool/`（给模型的工具工厂）不是一回事，见 docs/09。
        (flow / "_shared" / "toolchain").mkdir(parents=True, exist_ok=True)
        (flow / "_shared" / "toolchain" / "README.md").write_text(
            TOOL_README.replace("{tool}", tool), encoding="utf-8", newline="\n")

    (ROOT / "tests" / f"test_{tid}.py").write_text(
        SMOKE.replace("{id}", tid).replace("{name}", name), encoding="utf-8", newline="\n")
    return pkg


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="新建一个任务骨架（不改框架）")
    ap.add_argument("task_id", help="任务 id，如 my_task")
    ap.add_argument("name", help="中文名，如 我的任务")
    ap.add_argument("--desc", default="", help="描述")
    ap.add_argument("--steps", default="read,process,report", help="步骤名（逗号分隔）")
    ap.add_argument("--agent", default="", help="哪一步是 agent 步（写步骤名）")
    ap.add_argument("--tool", default="", help="工具链脚本名（只生成说明，不拷贝）")
    ap.add_argument("--force", action="store_true", help="覆盖已存在的目录")
    a = ap.parse_args(argv[1:])

    steps = [s.strip() for s in a.steps.split(",") if s.strip()]
    pkg = scaffold(a.task_id, a.name, a.desc or a.name, steps,
                   agent=a.agent.strip(), tool=a.tool.strip(), force=a.force)
    print(f"已生成 {pkg}")
    print("\n下一步：")
    print(f"  1) 改 {pkg.name}/flow/flow.yaml 的步骤与依赖")
    print(f"  2) 填 {pkg.name}/flow/*/step.py（或 agent 那一套文件）")
    print('  3) python -c "from framework import registry as r; r.discover(); print(sorted(r.TASKS))"')
    print(f"  4) python tests/test_{pkg.name}.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))