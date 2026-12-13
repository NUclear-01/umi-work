# framework/kernel/env.py
"""运行期环境（`EnvBase`）：框架在 `load_flow` **之前**把"路径与名字"准备好。

为什么要有它
------------
这些路径与名字不能由任务在 `flow/entry.py` 里自己拼（`h / pkg_dir / flow_dir /
workdir_name`）再塞进 `Workflow.context`：那样框架的 agent 执行器还得
`ctx_kw.get("h")`，框架就认识了任务的键名。现在：

    base = build_base(ctx, …)          # 框架算路径/名字（任务不用拼）
    ensure_workdir(base)               # 会话工作目录在这里就建好
    env  = task.env_fn(base)           # 任务可选：自己的活对象（worker / 账本…）
    wf   = load_flow(flow_dir, env=env)

之后框架只做"建一次、原样传"：`run(io, env)`、`refresh(io, env)`、
`make_tools(data, env, io)`、`stop_when(io, env)`、`teardown(env)`。框架里**不出现
任何任务的键名**；任务也不自己 `load_flow`。

约定
----
`EnvBase` 是**只读**的（frozen）：路径、名字、以及两个能力函数
（`notify` 给人播报、`zwcad_bindings` 读当前 CAD 绑定）。
任务要可变的活对象（worker、判据账本、已交付版本），就写 `env.py` 自定义一个
dataclass 把 `base` 包起来 —— 见 `docs/15-task-abi.md`。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

__all__ = ["EnvBase", "build_base", "ensure_workdir"]


def _noop(text: str, kind: str = "") -> None:
    return None


def _no_bindings() -> list:
    return []


@dataclass(frozen=True)
class EnvBase:
    """一次运行的环境底座（只读）。任务通过 `env.base` 拿到它。"""

    task_id: str
    pkg_dir: Path                 # tasks/<id>/
    flow_dir: Path                # tasks/<id>/flow/
    session_dir: Path             # user_history/default/<会话>/
    sessions_root: Path           # …/default/（扫历史会话用）
    outputs_dir: Path             # 会话/outputs/
    uploads_dir: Path             # 会话/uploads/
    workdir: Path                 # 会话/<workdir_name>/（框架预建空目录）
    workdir_name: str             # task.yaml 的 workdir:
    variant: str = ""             # 变体 key（"" = 本体）
    tool_dir: Path | None = None  # 变体自带的工具链目录（可选）
    # 能力（不是数据）：给人播报一行；读当前 ZWCAD 绑定（每次现读）
    notify: Callable[[str, str], None] = _noop
    zwcad_bindings: Callable[[], list] = _no_bindings


def build_base(ctx, *, task_id: str, pkg_dir, flow_dir, workdir_name: str) -> EnvBase:
    """从宿主 `ctx` + task.yaml 算出 `EnvBase`（框架侧唯一一处拼路径）。"""
    session = Path(getattr(ctx, "session_dir", None) or Path.cwd())
    name = str(workdir_name or "").strip()
    workdir = Path(getattr(ctx, "workdir_path", None) or (session / name if name else session))
    outs = Path(getattr(ctx, "outputs_dir", None) or (session / "outputs"))
    tool_dir = getattr(ctx, "tool_dir", None)

    def _notify(text, kind=""):
        try:
            ctx.progress(text, kind)
        except Exception:                # noqa: BLE001 播报失败不许拖垮任务
            pass

    zw = getattr(ctx, "get_zwcad_bindings", None)

    return EnvBase(
        task_id=str(task_id),
        pkg_dir=Path(pkg_dir),
        flow_dir=Path(flow_dir),
        session_dir=session,
        sessions_root=session.parent,
        outputs_dir=outs,
        uploads_dir=session / "uploads",
        workdir=workdir,
        workdir_name=name,
        variant=str(getattr(ctx, "variant", "") or ""),
        tool_dir=(Path(tool_dir) if tool_dir else None),
        notify=_notify,
        zwcad_bindings=(zw if callable(zw) else _no_bindings),
    )


def ensure_workdir(base: EnvBase) -> Path:
    """把会话工作目录建出来（幂等）。**在第一步之前就建**，见 docs/15 §4。"""
    base.workdir.mkdir(parents=True, exist_ok=True)
    return base.workdir