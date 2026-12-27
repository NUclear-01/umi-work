# -*- coding: utf-8 -*-
"""第 1 步 · 收输入（code 步：多页表单）。

演示参数表单与可下载配置落盘：

* **表单是任务自己的代码**，不是框架功能：`form.collect_values(io, ...)` 里怎么分页、
  怎么留空沿用，任务说了算；框架通过 `run_form(io)` 发起 `mode="form"` 检查点并把人的提交递回来。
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

    # 上传件同步（示例没有上传件，返回空列表；真实任务在这里搬上传件，见 task/docs/02-task-authoring.md）
    missing = form.sync_session_files(io, wd, values, need_igs=False)
    for key, why in missing or []:
        io.progress(f"⚠️ 缺输入 {key}：{why}", "problem")

    outputs = pathlib.Path(io.outputs_dir())
    outputs.mkdir(parents=True, exist_ok=True)
    (outputs / form.CONFIG_NAME).write_text(text, encoding="utf-8")
    # 两份各干各的活：outputs/ 那份是交付（右栏可下载、下一轮可直接导入）；
    # 工作目录这份是"上一轮的值作这一轮的基底" —— `load_base` 只读工作目录，
    # 只写 outputs 的话两边永远对不上，留空的一轮跑的是默认值。
    (wd / form.CONFIG_NAME).write_text(text, encoding="utf-8")
    io.deliver(form.CONFIG_NAME)                      # label 取 steps.yaml 声明

    io.progress(f"输入：总额 {values['total']}，{len(values['weights'])} 个对象，"
                f"每份下限 {values['min_share']}", "step")
    return {"total": int(values["total"]),
            "weights": dict(values["weights"]),
            "min_share": int(values["min_share"])}
