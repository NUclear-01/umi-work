# -*- coding: utf-8 -*-
"""spec · 加载期校验（**只读声明，不执行**）。

v2 的 `steps.yaml` 在加载时过这一关，报出来的都是"人话 + 指哪一步"：

    1. 范式已注册、范式要求的槽位填了（`paradigms/<name>.validate`）；
    2. 数据闭包：`needs` 里的每个键，必须由**前面的步骤**声明产出；
    3. 步骤身份唯一（`name` 是数据归因与右栏的键）；
    4. 产物名在同一步内不重复（重名会让"这步产出了什么"没法核对）。

为什么要在加载期做：这些错误在运行期会表现成"缺输入 / 右栏少一项 / 数据归错步骤"，
排查要翻半天播报。声明是静态的，就该在静态期红。
"""

from __future__ import annotations

__all__ = ["validate_workflow"]


def validate_workflow(wf) -> list:
    """返回问题清单（空 = 通过）。调用方决定抛还是只播报。"""
    problems: list = []
    produced: set = set()
    seen: set = set()
    for step in wf.steps:
        if step.name in seen:
            problems.append(f"步骤身份重复：{step.name!r}（步骤名是数据归因与右栏的键）")
        seen.add(step.name)

        missing = [k for k in (step.needs or ()) if k not in produced]
        if missing:
            problems.append(
                f"步骤「{step.name}」需要 {'、'.join(missing)}，"
                f"但前面的步骤没有声明产出它（已有：{'、'.join(sorted(produced)) or '无'}）")

        para = step._paradigm()
        if para is not None:
            problems.extend(para.validate(step))

        files = [str((d or {}).get("file") or "") for d in (step.deliverables or ())]
        dup = sorted({f for f in files if f and files.count(f) > 1})
        if dup:
            problems.append(f"步骤「{step.name}」的产物重名：{'、'.join(dup)}")

        produced |= set(step.gives or ())
    return problems
