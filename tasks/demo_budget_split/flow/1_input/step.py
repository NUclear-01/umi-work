# -*- coding: utf-8 -*-
"""第 1 步 · 收输入（code 步：多页表单）。

演示两件事凑在一起：

* **表单是任务自己的代码**，不是框架功能：`form.collect_values(io, ...)` 里怎么分页、
  怎么留空沿用，任务说了算；框架只负责把 `io.checkpoint(mode="multi_guide")` 送出去、
  把人的提交原样递回来（宿主对 `form.py` 的函数要求见 `docs/15-task-abi.md` §1）。
* **表单值落盘成一份可下载的文件**：声明在 `deliverables` 里，代码只 `io.deliver` 名字。
  下一轮人可以直接"导入这份文件"改几个数再跑 —— 这是"输入可复现"的最小做法。
"""

from __future__ import annotations

import pathlib

from tasks.demo_budget_split import form


def run(io, env) -> dict:
    wd = pathlib.Path(io.data_dir())
    wd.mkdir(parents=True, exist_ok=True)

    base = form.load_base(wd / form.CONFIG_NAME)      # 上一轮的值作这一轮的基底
    values, text = form.collect_values(io, base=base, workdir=wd)

    # 上传件同步（示例没有上传件，返回空列表；真实任务在这里搬上传件，见 docs/15-task-abi.md §1）
    missing = form.sync_session_files(io, wd, values, need_igs=False)
    for key, why in missing or []:
        io.progress(f"⚠️ 缺输入 {key}：{why}", "problem")

    outputs = pathlib.Path(io.outputs_dir())
    outputs.mkdir(parents=True, exist_ok=True)
    (outputs / form.CONFIG_NAME).write_text(text, encoding="utf-8")
    io.deliver(form.CONFIG_NAME)                      # label 取 flow.yaml 声明

    io.progress(f"输入：总额 {values['total']}，{len(values['weights'])} 个对象，"
                f"每份下限 {values['min_share']}", "step")
    return {"total": int(values["total"]),
            "weights": dict(values["weights"]),
            "min_share": int(values["min_share"])}
