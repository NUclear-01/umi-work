# -*- coding: utf-8 -*-
"""`gated-loop` 的确定性停止判据：实测得分达标即收手，不信模型自述。"""

from __future__ import annotations


def stop(io, env) -> bool:
    return bool(((io.raw().get("verdict") or {}).get("clean")))
