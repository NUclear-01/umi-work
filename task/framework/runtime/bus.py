# framework/data.py
"""步骤之间的数据总线（`TaskData`）。

为什么需要它
------------
步骤之间传的东西不能靠 Python 闭包变量：流程一复杂（人在环循环、多轮重试、
多个可选分支），这些变量就退化成几十个局部量 + 模块级单例，于是"这一步拿到了
什么、上一步产出了什么"在界面上完全看不见，也没法单步复现。

`TaskData` 只解决三件事：
  1. 取：`require()` 缺键时**点名**缺哪个、应该由哪一步产出；
  2. 存：`put()` 记下"谁写的、什么时候写的"，写进 `task_state.data` 给界面回看；
  3. 控：只收可 JSON 序列化的值，单个值超限截断 —— 它是**决策量的通道**，
     不是文件柜。产物走 `ctx.artifact()`。

纪律（写进任务时请守住）：
  - 放参数、判定、结论、文件名；不放几何体/大二进制/DataFrame；
  - 键名用稳定的英文短名（`verdict` / `chain` / `params`），它会出现在界面与
    历史记录里，改键名等于改展示。
"""

from __future__ import annotations

import json
import time

from ..spec.model import KernelError

__all__ = ["TaskData", "DataValueMissing", "MAX_VALUE_CHARS"]

# 单个值进快照时的上限：超过就只留一句"截断说明"，避免把 task_state 撑爆。
# 内存里仍然是原值，步骤之间照常取用。
MAX_VALUE_CHARS = 12_000


class DataValueMissing(KernelError):
    pass


def _jsonable(value):
    """能不能进快照。不能就退化成 repr（截断），但**不报错**——业务值优先。"""
    try:
        json.dumps(value, ensure_ascii=False, default=str)
        return True
    except Exception:                       # pragma: no cover - default=str 几乎不会失败
        return False


def _clip(value):
    """快照用的截断：字符串按长度、容器按 JSON 文本长度。"""
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except Exception:                       # pragma: no cover
        return f"<{type(value).__name__}>"
    if len(text) <= MAX_VALUE_CHARS:
        return value
    return f"<{type(value).__name__} 太大，快照省略 {len(text)} 字符>"


class TaskData:
    """一次任务运行内的共享数据。一个任务一个实例（挂在 ctx.data 上）。

    参数:
        emit       : callable(ev) —— 有值变化时推一条 `task_data` 事件（可选）
        producers  : {key: step_name} —— 缺键报错时用来说明"应该由谁产出"
    """

    def __init__(self, emit=None, producers=None):
        self._values: dict = {}
        self._meta: dict = {}          # key -> {"by", "ts"}
        self._emit = emit
        self._producers = dict(producers or {})
        self._by = ""                  # 当前步骤名（由引擎在每步开始时设置）

    # ---------------- 读 ----------------
    def __contains__(self, key) -> bool:
        return key in self._values

    def __len__(self) -> int:
        return len(self._values)

    def keys(self):
        return list(self._values.keys())

    def raw(self) -> dict:
        """整份数据的浅拷贝（给模型当 base_state、给快照、给测试）。"""
        return dict(self._values)

    def get(self, key, default=None):
        return self._values.get(key, default)

    def require(self, *keys):
        """按顺序取若干键。缺任何一个都抛 `DataValueMissing`，一次把缺的全说完。"""
        missing = [k for k in keys if k not in self._values]
        if missing:
            raise DataValueMissing(self._missing_message(missing))
        if len(keys) == 1:
            return self._values[keys[0]]
        return tuple(self._values[k] for k in keys)

    def _missing_message(self, missing) -> str:
        parts = []
        for k in missing:
            who = self._producers.get(k) or ""
            parts.append(f"{k}（应由「{who}」产出）" if who else f"{k}（没有任何步骤声明产出它）")
        have = "、".join(self._values) or "空"
        return ("这一步缺输入：" + "；".join(parts)
                + f"。当前已有的键：{have}。"
                + "两条路：要么让上游那一步真的产出这个键（先看它的播报，⚠️ 那行就是原因；"
                  "steps.yaml 的 `delivers` 只是声明，不会替你写值），"
                  "要么这一步的 `needs` 写错了键名。")

    # ---------------- 写 ----------------
    def set_producers(self, producers: dict) -> None:
        """引擎在开跑前注入 {key: step_name}（缺键报错时用）。"""
        self._producers = dict(producers or {})

    def set_step(self, name: str) -> None:
        """引擎在每步开始时调用：之后所有 put 都归因到这一步。"""
        self._by = str(name or "")

    def put(self, key, value) -> None:
        key = str(key)
        if not key:
            raise KernelError("TaskData.put() 的键不能为空")
        self._values[key] = value
        self._meta[key] = {"by": self._by, "ts": time.time()}
        self._notify(key)

    def update(self, values, *, by: str = "") -> None:
        if not isinstance(values, dict):
            raise KernelError(f"TaskData.update() 只收 dict，收到 {type(values).__name__}")
        for k, v in values.items():
            key = str(k)
            self._values[key] = v
            self._meta[key] = {"by": by or self._by, "ts": time.time()}
        if values:
            self._notify_many(list(values.keys()))

    # ---------------- 展示 ----------------
    def snapshot(self) -> dict:
        """给 `task_state.data` 与界面：每个键的值 + 谁写的 + 什么时候。"""
        out = {}
        for key, value in self._values.items():
            meta = self._meta.get(key) or {}
            out[key] = {
                "value": _clip(value),
                "by": meta.get("by", ""),
                "ts": meta.get("ts", 0),
            }
        return out

    def summary(self) -> list:
        """给 `task_data` 事件的轻量形态：[{key, by, size, preview}]。"""
        out = []
        for key, value in self._values.items():
            meta = self._meta.get(key) or {}
            try:
                size = len(json.dumps(value, ensure_ascii=False, default=str))
            except Exception:               # pragma: no cover
                size = 0
            out.append({
                "key": key,
                "by": meta.get("by", ""),
                "size": size,
                "preview": _preview(value),
            })
        return out

    # ---------------- 内部 ----------------
    def _notify(self, key) -> None:
        self._notify_many([key])

    def _notify_many(self, keys) -> None:
        if not callable(self._emit):
            return
        try:
            self._emit({"type": "task_data", "keys": list(keys),
                        "items": self.summary()})
        except Exception:                   # 播报失败不能反过来搞死任务
            pass


def _preview(value, limit=120) -> str:
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, default=str)
        except Exception:                   # pragma: no cover
            text = str(value)
    text = text.replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"