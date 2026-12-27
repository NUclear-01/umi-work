# -*- coding: utf-8 -*-
"""这个示例的"判据"（**唯一真值**）。

为什么单独一个文件、还住在 `flow/_shared/`：`2_agent/` 这种目录名以数字开头，不是合法
Python 包名，步骤文件夹之间不能互相 import。刷新钩子、工具、下游校验步要用**同一条算式**，
就得让它住在能被各方按路径载起来的地方 —— 抄两份早晚漂成两种口径：

    from framework.api import load_sibling
    _rule = load_sibling(__file__, "../_shared/rule.py")

真实任务的对应物是 `tasks/<id>/flow/_shared/domain/`（共享目录；见 task/docs/02-task-authoring.md）。

### 为什么目标函数是一条"把峰藏起来"的抛物线

    score(x) = -(x - _PEAK)² + PEAK_VALUE        _PEAK 不导出，也不出现在任何提示词里

三个理由，每个都对应这套框架存在的一条理由：

1. **不能口算**。峰在哪只有程序知道，模型想拿高分就必须每轮真交一版拿结论 ——
   于是"迭代"不是走过场，`model.progress` 那条"只读资料不算进展"的判定也就有了对象。
2. **梯度是真的**。抛物线单侧单调：模型看一眼"上一版得分"就知道该往哪边挪，
   `refresh` 回灌的事实卡（"得分 1 → 16"）因此有信息量，而不是每轮报同一个数。
3. **达标即可，不必求最优**。目标 `target`（默认 45）之上有 5 个可行解 —— 真实工程就是
   这样：判据过了就该收手。`stop_when` 因此在达标那一轮直接结束，不让模型继续烧 token
   去够顶点。
"""

from __future__ import annotations

_PEAK = 7                 # 峰的位置：只有程序知道（不导出、不进提示词、不进事实卡）
PEAK_VALUE = 50           # 满分：可以告诉模型，到了没到一目了然
X_MIN, X_MAX = 0, 20      # 候选域：契约与工具都按这一条校验


def score(x) -> int:
    """目标函数的值。**这是示例里唯一的算式真身**，别在别处再写一遍。"""
    return -(int(x) - _PEAK) ** 2 + PEAK_VALUE


def measure(x, target: int) -> dict:
    """交上来的 x 合不合格、离目标还差多少。

    返回的形状就是模型每轮该看见的那几件事：值、得分、目标、差距、下一步方向。
    方向只说"往得分更高的方向挪"，不透露峰在哪 —— 这正是"程序给事实、模型做判断"
    这条分工的最小样板。
    """
    x = min(max(int(x), X_MIN), X_MAX)
    got = score(x)
    room = int(target) - got
    return {"x": x, "得分": got, "目标": int(target), "clean": room <= 0,
            "还差": max(0, room),
            "说明": ("达标（可以定稿）" if room <= 0 else f"离目标差 {room} 分，往得分更高的方向挪")}
