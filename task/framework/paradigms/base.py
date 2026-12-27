# -*- coding: utf-8 -*-
"""范式基类：定义一种步骤如何运行以及必填槽位校验。"""

from __future__ import annotations

from ..spec.model import StepFailed

__all__ = ["Paradigm", "StepFailed"]


def _slot(step, name: str) -> bool:
    if getattr(step, name, ""):
        return True
    agent = getattr(step, "agent", None)
    return bool(getattr(agent, name, "")) if agent is not None else False


class Paradigm:
    """一种步骤范式。子类实现 `run()` 并按需覆写 `validate()`。"""

    name: str = ""
    executor: str = ""              # code | llm | confirm | collab
    requires: tuple = ()

    def validate(self, step) -> list:
        problems = []
        for slot in self.requires:
            if not _slot(step, slot):
                problems.append(f"范式 {self.name} 要求槽位 {slot}（步骤「{step.name}」没填）")
        return problems

    def run(self, step, io):
        raise NotImplementedError(f"范式 {self.name} 没有实现 run()")
