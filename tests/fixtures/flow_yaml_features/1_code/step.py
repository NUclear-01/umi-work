# -*- coding: utf-8 -*-
"""夹具 · code 步：写一个种子文件并交出数据键。

签名写成 `run(io, env)`：框架按 (io, env) 调用，
为空时按 (io) 调 —— 两种都吃得下才不会被调用方式绑死。
"""

from __future__ import annotations

import pathlib


def run(io, env) -> dict:
    out = io.outputs_dir() / "seed.txt"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("17\n", encoding="utf-8")
    return {"seed": 17, "note_text": "夹具种子"}
