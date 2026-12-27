# -*- coding: utf-8 -*-
"""第 6 步 · 归档（code 步：**`optional: true` 的样板**）。

`steps.yaml` 给这一步写了 `optional: true`。语义与 `default:` 的区别就在这一条上：

    optional  失败 ⇒ 播一条 ⚠️，**什么都不写进运行态**，后面照常跑完
    default   失败 ⇒ 播一条 ⚠️，把 yaml 里那份兜底值写进运行态，后面照常跑完

为什么归档配 optional 而不配 default：归档成功与否**不该改变交付内容**。
方案已经算完、图已经出完，归档系统没配/不通，就该让人看见"这次没归档上"，
而不是把整条任务判死，也不该伪造一个"归档完成"的值骗下游。

这里用"没配归档目标"这个真实条件来演示（`BUDGET_ARCHIVE_DIR` 环境变量）：
默认不配 ⇒ 每次都失败 ⇒ 正好看见 optional 的样子。想让它成功，设一个存在的目录即可。
"""

from __future__ import annotations

import json
import os
import pathlib
import time


def run(io, env) -> dict:
    dest = os.environ.get("BUDGET_ARCHIVE_DIR", "").strip()
    if not dest:
        raise RuntimeError("没配归档目标：设环境变量 BUDGET_ARCHIVE_DIR 指到一个可写目录"
                           "（这一步是 optional，失败只播一条，不影响交付）")
    d = pathlib.Path(dest)
    if not d.is_dir():
        raise RuntimeError(f"归档目标不存在或不可写：{d}")

    final = dict(io.get("final") or {})
    tag = time.strftime("%Y%m%d-%H%M%S")
    fp = d / f"budget-{tag}.json"
    fp.write_text(json.dumps({"total": io.get("total"), "rows": final.get("rows") or [],
                              "clean": bool(final.get("clean")),
                              "delivered": io.get("delivered") or []},
                             ensure_ascii=False, indent=1), encoding="utf-8")
    io.progress(f"已归档：{fp.name}", "output")
    return {"archived": str(fp)}
