# -*- coding: utf-8 -*-
"""五种步骤范式的注册与分派：code / agent / confirm / gated-loop / collab（封闭集合）。"""

from __future__ import annotations

from .agent import AgentParadigm
from .base import Paradigm, StepFailed
from .code import CodeParadigm
from .collab import CollabParadigm
from .confirm import ConfirmParadigm
from .gated_loop import GatedLoopParadigm

__all__ = ["Paradigm", "StepFailed", "PARADIGMS", "get", "for_step", "names"]

PARADIGMS: dict = {cls.name: cls() for cls in
                   (CodeParadigm, AgentParadigm, ConfirmParadigm, GatedLoopParadigm, CollabParadigm)}


def names() -> tuple:
    return tuple(PARADIGMS)


def get(name: str, default=None):
    key = str(name or "").strip()
    return PARADIGMS.get(key, default)


def for_step(step):
    name = getattr(step, "paradigm_name", "") or ""
    para = get(name)
    if para is None:
        raise StepFailed(f"步骤「{step.name}」的范式 {name!r} 未注册"
                         f"（已注册：{'、'.join(names())}）")
    return para
