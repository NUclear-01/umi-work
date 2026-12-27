# -*- coding: utf-8 -*-
"""示例任务的运行期对象：只演示**收尾**。

框架在流程结束（含失败与中止）时调一次 `close()`。为什么收尾不写在声明面：
"什么时候收"是机制（框架定），"收什么"才属于任务（这里只是播一行）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class Env:
    base: Any
    closed: int = 0

    def notify(self, text: str, kind: str = "") -> None:
        self.base.notify(text, kind)

    def close(self) -> None:
        self.closed += 1
        self.notify("示例会话收尾：本任务没有常驻资源（env.close 演示）", "note")


def build_env(base) -> Env:
    return Env(base=base)
