# -*- coding: utf-8 -*-
"""第 2 步 · 读换算表（code 步：**`default:` 的样板**）。

`flow.yaml` 给这一步写了 `default: {rates: {}}`。语义（`framework/kernel/engine.py`）：

    这一步抛异常 → 播一条 ⚠️（带原因）→ 把 default 这份 dict 并进运行态 → **继续往下跑**

为什么换算表配这个：它是**可选加工** —— 没有它，"按权重分钱"照样成立，
只是少一次单位换算。为一份可选输入把整条任务判死，是容错里最常见的过度反应。

和另外两条的分工（三条各在一个步骤上演示，别混）：

    retry     失败再试一次（只治"抛异常"那类偶发失败）
    default   失败写一份兜底值继续（本步）
    optional  失败什么都不写、也不拦后续（见第 6 步归档）
"""

from __future__ import annotations

import csv
import pathlib

REQUIRED_HEADERS = ("from", "to", "rate")


def run(io, env) -> dict:
    session = pathlib.Path(io.session_dir() or io.data_dir())
    src = session / "uploads" / "rates.csv"
    if not src.is_file():
        # 抛出去正好演示 default：消息里写清"下一步该怎么办"，别让人猜
        raise FileNotFoundError(f"没有 {src.name}（可选输入：放会话 uploads/ 下即生效，"
                                "这一步会按空换算表继续）")

    rates = {}
    with src.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        got = [h.strip().lower() for h in (reader.fieldnames or [])]
        if not all(h in got for h in REQUIRED_HEADERS):
            raise ValueError(f"{src.name} 缺列：需要 {list(REQUIRED_HEADERS)}，现有 {got}")
        for row in reader:
            rates[str(row["from"]).strip()] = float(row["to"] or 0) or 1.0
    io.progress(f"换算表：{len(rates)} 条", "step")
    return {"rates": rates}
