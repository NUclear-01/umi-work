"""任务注册表：`tasks/` 下**按契约放好文件**的目录，自动出现在 `TASKS` 里。

发现规则（`discover()`，显式调用，import 本包不干活）
----------------------------------------------------
扫 `tasks/` 的每个一级子目录（`_` 或 `.` 前缀跳过 ⇒ 模板与归档不进列表）：

1. 目录里有 `task.yaml` ⇒ 任务包：id / name / description / flow / workdir / form /
   skill / tags 全在 yaml 里；要挂运行期活对象（worker、账本…）时再写
   `env: <文件>.py:build_env`。**框架自己装配 Workflow**。
   —— 元信息只许写在 `task.yaml` 一处。
2. 没有 `task.yaml` ⇒ 跳过：注册契约只有一条，流程只能由 `flow.yaml` 声明
   （`main.py` / `TASKS={…}` 这类旧入口不受支持）。

一个 `Task` 带 `Variant` 时注册会**展开成多条**：本体 + 每个变体，
变体条目带 `variant_of` 指回本体。

任何一个包加载失败都只进 `LOAD_ERRORS`（前端能看到"哪个任务没起来"），
不影响别的任务。
"""

from __future__ import annotations

import logging
from pathlib import Path

from framework.kernel.spec import Task, Variant
from framework.paths import TASKS_DIR

logger = logging.getLogger(__name__)

TASKS: dict[str, dict] = {}
LOAD_ERRORS: list[tuple[str, str]] = []

_yaml = None                  # 延迟导入：没有 pyyaml 时其余任务照样能注册


def _load_yaml():
    global _yaml
    if _yaml is None:
        try:
            import yaml as _y
        except ImportError as e:            # pragma: no cover
            raise RuntimeError("task.yaml 需要 pyyaml") from e
        _yaml = _y
    return _yaml


# ---------------------------------------------------------------- 声明式（task.yaml）

def _read_spec(pkg: Path) -> dict:
    doc = _load_yaml().safe_load((pkg / "task.yaml").read_text(encoding="utf-8-sig")) or {}
    if not isinstance(doc, dict):
        raise ValueError("task.yaml 必须是一个映射")
    tid = str(doc.get("id") or pkg.name).strip()
    if not tid:
        raise ValueError("task.yaml 缺 id")
    if tid != pkg.name:
        raise ValueError(f"task.yaml 的 id={tid!r} 必须等于目录名 {pkg.name!r}"
                         f"（否则目录改名任务就消失了，没人发现）")
    return doc


def _form_module(pkg: Path, form: str) -> str:
    """`form: form.py` / `form: form` / `form: sub/form.py` → 可 import 的模块路径。"""
    rel = str(form or "").strip().replace("\\", "/")
    if not rel:
        return ""
    rel = rel[:-3] if rel.endswith(".py") else rel
    parts = [p for p in rel.split("/") if p and p != "."]
    return ".".join(["tasks", pkg.name, *parts])


def _task_from_spec(pkg: Path, spec: dict) -> Task:
    """task.yaml → Task。

    装配是**框架**的事：框架算 `EnvBase`（路径/名字）→ 建工作目录 →
    调任务可选的 `env:`（`xxx.py:build_env(base_fn) -> env`）→ 自己 `load_flow`。
    任务不写 `build_workflow`，也不自己 `load_flow`。
    """
    from framework.kernel.env import build_base, ensure_workdir
    from framework.kernel.flow_yaml import load_flow
    from framework.kernel.refs import resolve_callable

    if str(spec.get("entry") or "").strip():
        raise ValueError(
            f"{pkg.name}/task.yaml 的 entry: 已移除（任务不再自己装配 Workflow）；"
            f"改用 env: <文件>.py:build_env —— 见 docs/15-task-abi.md")

    from framework.kernel.flow_schema import VARIANT_KEYS, check_keys

    env_rel = str(spec.get("env") or "").strip()
    env_fn = resolve_callable(env_rel, pkg,
                              what=f"{pkg.name} 的 env 装配") if env_rel else None

    flow_rel = str(spec.get("flow") or "flow").strip() or "flow"
    flow_dir = (pkg / flow_rel).resolve()
    tid = str(spec.get("id") or pkg.name).strip()
    workdir_name = str(spec.get("workdir") or f"{tid}_work")

    variants: dict[str, Variant] = {}
    for key, raw in (spec.get("variants") or {}).items():
        key = str(key).strip()
        if not key or not isinstance(raw, dict):
            raise ValueError(f"{pkg.name}/task.yaml 的 variants.{key} 必须是映射")
        check_keys(raw, VARIANT_KEYS, f"{pkg.name}/task.yaml 的 variants.{key}")
        variants[key] = Variant(
            key=key,
            label=str(raw.get("label") or ""),
            id=str(raw.get("id") or ""),
            workdir=str(raw.get("workdir") or ""),
            tool_dir=raw.get("tool_dir"),
            description=str(raw.get("description") or ""),
        )

    def _workflow(ctx, _dir=flow_dir, _env=env_fn, _id=tid, _wd=workdir_name):
        base = build_base(ctx, task_id=_id, pkg_dir=pkg, flow_dir=_dir,
                          workdir_name=_wd)
        ensure_workdir(base)
        env = _env(base) if _env is not None else base
        return load_flow(_dir, env=env)

    return Task(
        id=tid,
        name=str(spec.get("name") or tid),
        description=str(spec.get("description") or ""),
        workflow=_workflow,
        form_module=_form_module(pkg, spec.get("form")),
        skill=str(spec.get("skill") or ""),
        workdir=workdir_name,
        variants=variants,
        tags=tuple(spec.get("tags") or ()),
    )


# ---------------------------------------------------------------- 条目归一

def _normalize(entry: dict, *, pkg_dir: Path, source: str) -> dict:
    """条目补默认字段。跑不起来 = 注册表里没有，不是"半个任务"。"""
    if not isinstance(entry, dict):
        raise TypeError(f"{source} 的任务条目必须是 dict，收到 {type(entry).__name__}")
    out = dict(entry)
    if not callable(out.get("run")):
        raise TypeError(f"{source} 的任务 {out.get('id')!r} 没有可调用的 run")
    out.setdefault("variant", "")
    out.setdefault("variant_of", "")
    out.setdefault("tool_dir", None)
    out.setdefault("workdir", "")
    out.setdefault("skill", "")
    out.setdefault("form_module", "")
    out.setdefault("tags", [])
    out["pkg_dir"] = str(pkg_dir)
    out["source"] = source
    return out


# ---------------------------------------------------------------- 入口

def candidate_packages(root: Path | None = None) -> list[Path]:
    """可能被注册的目录：`tasks/` 下非 `_`/`.` 开头的一级目录（按名字排序）。"""
    base = Path(root) if root else TASKS_DIR
    if not base.is_dir():
        return []
    return [d for d in sorted(base.iterdir())
            if d.is_dir() and not d.name.startswith((".", "_"))]


def discover(*, root: Path | None = None, force: bool = False) -> dict[str, dict]:
    """扫描并填充 `TASKS`（幂等：已注册过的包不重复注册）。返回 `TASKS`。"""
    for pkg in candidate_packages(root):
        already = any(str(pkg) == e.get("pkg_dir") for e in TASKS.values())
        if already and not force:
            continue
        try:
            if not (pkg / "task.yaml").is_file():
                continue                           # 注册契约只有 task.yaml 一条
            task = _task_from_spec(pkg, _read_spec(pkg))
            items = {tid: _normalize(e, pkg_dir=pkg, source=f"{pkg.name}/task.yaml")
                     for tid, e in task.entries(pkg_dir=pkg).items()}
            for tid, entry in items.items():
                if tid in TASKS and TASKS[tid].get("pkg_dir") != str(pkg):
                    logger.warning(f"⚠️ 任务 id {tid!r} 被 {pkg.name} 覆盖"
                                   f"（原属 {TASKS[tid].get('pkg_dir')}）")
                TASKS[tid] = entry
        except Exception as e:                     # noqa: BLE001
            LOAD_ERRORS.append((pkg.name, f"{type(e).__name__}: {e}"))
            logger.error(f"❌ 任务包 {pkg.name} 注册失败: {e}", exc_info=True)

    logger.info(f"🚀 任务注册表就绪：{len(TASKS)} 个任务")
    if LOAD_ERRORS:
        logger.warning(f"⚠️ {len(LOAD_ERRORS)} 个任务包没加载起来（见 LOAD_ERRORS）")
    return TASKS


def reset() -> None:
    """清空注册表（测试用）。"""
    TASKS.clear()
    LOAD_ERRORS.clear()


__all__ = ["TASKS", "LOAD_ERRORS", "discover", "reset", "candidate_packages"]
