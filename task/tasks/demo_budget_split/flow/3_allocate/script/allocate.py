# -*- coding: utf-8 -*-
"""外部脚本 · 把一笔钱按权重分开（`io.program` 的靶子）。

**自足**：只吃命令行参数、只写一个 json，不 import 项目内任何模块 ——
这是 `toolchain/` 那套工程脚本的同一条纪律（真实任务里它们跑在另一个解释器里，
可能根本没有本仓库在 `sys.path` 上）。因此口径在这里**抄了一份**，
并用 `tests/test_example_budget_split.py` 钉住两边必须给出同一个结果：
示例可以接受这一份重复（换来"脚本能独立跑"这条真实约束的可见性），
真实任务请把口径放进 `domain/`，脚本从会话目录读。
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys


def allocate(total: int, weights: dict, min_share: int) -> dict:
    units = [str(u) for u in weights if float(weights[u]) > 0]
    if not units or int(total) <= 0:
        return {"clean": False, "rows": [], "总合": 0,
                "reasons": ["没有可分的对象（权重全为 0 或总额 ≤ 0）"]}
    wsum = sum(float(weights[u]) for u in units)
    raw = {u: int(total) * float(weights[u]) / wsum for u in units}
    each = {u: int(raw[u]) for u in units}
    left = int(total) - sum(each.values())
    for u in sorted(units, key=lambda k: raw[k] - int(raw[k]), reverse=True)[:max(0, left)]:
        each[u] += 1
    rows = [{"unit": u, "amount": each[u], "权重": float(weights[u])}
            for u in sorted(units, key=lambda k: -float(weights[k]))]
    thin = [f"{r['unit']} 只分到 {r['amount']} < 下限 {min_share}"
            for r in rows if r["amount"] < int(min_share)]
    return {"clean": not thin, "rows": rows, "总合": sum(r["amount"] for r in rows),
            "reasons": [f"低于每份下限：{'；'.join(thin)}"] if thin else []}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="按权重分配一笔钱（示例用外部脚本）")
    ap.add_argument("--total", required=True, type=int)
    ap.add_argument("--weights", required=True, help="甲=3,乙=2,丙=1")
    ap.add_argument("--min-share", type=int, default=0)
    ap.add_argument("--out", required=True, help="结果 json 的输出路径")
    a = ap.parse_args(argv)

    weights = {}
    for frag in str(a.weights).replace("，", ",").split(","):
        if "=" not in frag:
            print(f"跳过看不懂的片段：{frag!r}", file=sys.stderr)
            continue
        k, _, raw = frag.partition("=")
        try:
            weights[k.strip()] = float(raw)
        except ValueError:
            print(f"跳过权重不是数的片段：{frag!r}", file=sys.stderr)

    # 一行行 print：这些行走命令行面板，是界面里"这一步在干什么"的唯一来源
    print(f"[allocate] 总额 {a.total}，对象 {len(weights)} 个，每份下限 {a.min_share}")
    result = allocate(a.total, weights, a.min_share)
    for r in result["rows"]:
        print(f"[allocate]   {r['unit']}: {r['amount']}（权重 {r['权重']:g}）")
    for line in result["reasons"]:
        print(f"[allocate] NG {line}", file=sys.stderr)
    print(f"[allocate] 加总 {result['总合']}，clean={result['clean']}")

    out = pathlib.Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[allocate] 已写 {out.name}")
    # 有 NG 时**故意不退非零**：方案算出来了，只是不合格 —— 交给判据与人在环处理，
    # 而不是让步骤"失败"（失败会走 retry/default，语义完全不同）。
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
