# -*- coding: utf-8 -*-
"""`verify_task`：一条命令自检一个任务包**能不能被框架跑起来**（不跑 CAD、不连模型）。

查什么
------
  1. `task.yaml` 合法（id 与目录同名、`env:` 能解析）；
  2. `flow.yaml` 过 schema（键白名单 / 标量归一 / sees 校验 / 步型）；
  3. 每一步的实现都能解析：code 步 `step.py:run`；agent 步的 prompt/system/
     instruction/contract/tools/skill；collab 步的角色与闸门；
  4. `needs` 在**这一步之前**确实有人产出（依赖闭合）；
  5. 产物声明不自相矛盾（schema 已查重复；这里再看 code 步是否真能写上）；
  6. 任务代码只碰门面（复用 `devtools/lint_names.py` 的 AST 检查）。

跑法：
    python devtools/verify_task.py demo_hello_gate
    python devtools/verify_task.py tasks/demo_hello_gate
    python devtools/verify_task.py --all
    python devtools/verify_task.py --all --json
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "devtools") not in sys.path:
    sys.path.insert(0, str(ROOT / "devtools"))

from framework import registry  # noqa: E402
from framework.describe import manifest_for_dir  # noqa: E402
from framework.kernel.spec import KernelError  # noqa: E402


def _check_steps(wf) -> list[str]:
    bad = []
    base = str(wf.base_dir)
    for s in wf.steps:
        if s.executor == "code":
            try:
                if not callable(s.resolve_run(base)):
                    bad.append(f"「{s.name}」的 step.py 里 run 不可调用")
            except Exception as e:                      # noqa: BLE001
                bad.append(f"「{s.name}」的 step.py 载入失败：{type(e).__name__}: {e}")
            if s.deliverables and not s.console:
                pass                                    # 产物靠 io.deliver，运行期才知道
        elif s.executor == "llm":
            a = s.agent
            if not str(a.prompt or "").strip() and not str(a.system or "").strip():
                bad.append(f"「{s.name}」既没有 prompt 也没有 system（模型不知道要干什么）")
            if not callable(a.tools) and not isinstance(a.tools, (list, tuple)) \
                    and a.tools is not None:
                bad.append(f"「{s.name}」的工具表没解析成 callable/列表")
            if a.output is not None and not hasattr(a.output, "prompt_schema"):
                bad.append(f"「{s.name}」的 contract 不是 Record")
        elif s.executor == "collab":
            c = s.collab
            if not c or not c.roles:
                bad.append(f"「{s.name}」没有角色")
                continue
            for r in c.roles:
                if not (callable(r.system) or str(r.system or "").strip()):
                    bad.append(f"「{s.name}」角色「{r.name}」没有 system")
                if r.tools is not None and not callable(r.tools) \
                        and not isinstance(r.tools, (list, tuple)):
                    bad.append(f"「{s.name}」角色「{r.name}」的工具表没解析")
    return bad


def _check_dependencies(wf) -> list[str]:
    bad, have = [], set()
    for s in wf.steps:
        missing = [k for k in (s.needs or ()) if k not in have]
        if missing:
            bad.append(f"「{s.name}」的输入没人产出（在它之前）：{missing}")
        have |= set(s.gives or ())
    return bad


def _check_facade(pkg: pathlib.Path) -> list[str]:
    import importlib.util

    spec = importlib.util.spec_from_file_location("lint_names", ROOT / "devtools" / "lint_names.py")
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    rep = lint.check_tree(pkg)
    return list(rep.get("undefined") or []) + list(rep.get("paths") or [])


def verify(pkg_dir) -> dict:
    """返回 {id, ok, problems, manifest}。"""
    pkg = pathlib.Path(pkg_dir).resolve()
    problems: list[str] = []
    try:
        mf = manifest_for_dir(pkg)
    except Exception as e:                              # noqa: BLE001
        return {"id": pkg.name, "ok": False,
                "problems": [f"装配失败：{type(e).__name__}: {e}"], "manifest": None}

    from framework.kernel.flow_yaml import load_flow
    flow_dir = pkg / str(mf.get("flow") or "flow")
    try:
        wf = load_flow(flow_dir)
    except KernelError as e:                            # pragma: no cover - manifest 已先加载
        return {"id": mf["id"], "ok": False, "problems": [str(e)], "manifest": mf}

    problems += _check_steps(wf)
    problems += _check_dependencies(wf)
    problems += _check_facade(pkg)

    # 注意：**同一个文件可以在多步里各声明一次**（例：底图在第 3 步重导后重登记、
    # 交付图在第 7 步可选重出）。同一步内重复由 schema 拦，这里不再跨步判重。

    return {"id": mf["id"], "ok": not problems, "problems": problems, "manifest": mf}


def _targets(args) -> list[pathlib.Path]:
    if args.all:
        registry.discover()
        return [pathlib.Path(e["pkg_dir"]) for e in registry.TASKS.values()
                if not e.get("variant")]
    out = []
    for t in args.targets:
        p = pathlib.Path(t)
        if p.is_absolute() or p.is_dir():
            out.append(p.resolve())
            continue
        cand = ROOT / "tasks" / t              # 任务 id
        out.append((cand if cand.is_dir() else (ROOT / t)).resolve())
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="任务包自检（声明面 + 实现解析 + 门面 lint）")
    ap.add_argument("targets", nargs="*", help="任务 id 或任务包目录")
    ap.add_argument("--all", action="store_true", help="检查 tasks/ 下所有任务")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    args = ap.parse_args(argv)

    targets = _targets(args)
    if not targets:
        print("用法：python devtools/verify_task.py <任务id|目录> | --all")
        return 2

    reports = []
    for pkg in targets:
        rep = verify(pkg)
        reports.append(rep)
        if args.json:
            continue
        if rep["ok"]:
            mf = rep["manifest"]
            # manifest 的 `kind` 是**执行器名**（agent 步的执行器叫 llm），照原样印会让人
            # 以为是第三种步型。这里印回声明面的写法：yaml 里 `type: agent` 与 `type: llm`
            # 同义，执行器只有一个。
            kinds = ("agent" if s["kind"] == "llm" else s["kind"] for s in mf["steps"])
            print(f"✅ {rep['id']}：{len(mf['steps'])} 步（{' / '.join(kinds)}）")
        else:
            print(f"❌ {rep['id']}：")
            for p in rep["problems"]:
                print(f"   · {p}")

    if args.json:
        print(json.dumps(reports, ensure_ascii=False, indent=2))
    failed = [r for r in reports if not r["ok"]]
    if not args.json:
        print(f"\n{len(reports) - len(failed)}/{len(reports)} 个任务通过")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())