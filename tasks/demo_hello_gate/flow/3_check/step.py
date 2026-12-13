# -*- coding: utf-8 -*-
"""第 3 步 · 校验并出报告（code 步：产物声明 + optional 产物 + 重试）。

产物只有**一处声明**：`flow.yaml` 的 `deliverables`。代码里只写名字：

    io.deliver("report.txt")            # label 取 yaml 声明，不在这里再写一遍

两种声明两种收口（框架在步骤成功后核对，见 `framework/kernel/engine.py`）：

* 非 optional —— 必然产出：文件没落进 outputs/ 就是这一步失败，框架当场报，右栏不会缺项；
* optional —— 可能产出：框架不自动登记，只认代码里的 `io.deliver`。所以"未达标才有草稿"
  这种条件产物必须自己在代码里点名（下面 draft.txt 就是这么办的）。

产物是**外部程序**生成的（不在 outputs/ 里）时，别手写拷贝循环：用
`io.collect_products(源目录)`，它按 yaml 名单逐个搬 + 登记 + 缺项播 ⚠️（真实用法见 `docs/15-task-abi.md` 与 `framework/kernel/engine.py`）。

`retry: 1` 只对"抛异常"的那类失败生效；想用兜底值继续走是 `default:`，
想失败也不拦后续是 `optional:` —— 三者都在 yaml 里，不藏在任务代码里。
"""

from __future__ import annotations

import pathlib

from framework.api import load_sibling

measure = load_sibling(__file__, "../_shared/rule.py").measure


def run(io, env) -> dict:
    data = io.raw()
    target = int(data.get("target") or 0)
    x = int((data.get("decision") or {}).get("x") or 0)
    v = measure(x, target)

    outputs = pathlib.Path(io.outputs_dir())
    outputs.mkdir(parents=True, exist_ok=True)

    text = (f"target={target} x={x} 得分={v['得分']} 达标={v['clean']}\n"
            f"结论：{v['说明']}\n")
    (outputs / "report.txt").write_text(text, encoding="utf-8")
    io.deliver("report.txt")                      # label 来自 flow.yaml
    io.progress(f"校验结果：{text.strip()}", "output")

    if not v["clean"]:
        # 未达标：多给一份草稿（optional 产物），让人能在右栏看到"差在哪、下一步挪哪"
        (outputs / "draft.txt").write_text(
            f"未达标草稿：x={x} 得分 {v['得分']}，离目标 {target} 还差 {v['还差']} 分。\n"
            f"{v['说明']}\n", encoding="utf-8")
        io.deliver("draft.txt")                   # optional 只认这一句点名
        io.progress(f"未达标：{v['说明']}", "problem")

    return {"report": {"clean": v["clean"], "得分": v["得分"], "x": x,
                       "text": text.strip()}}
