# -*- coding: utf-8 -*-
"""第 3 步 · 算分配（code 步：**外部程序 + `retry`**）。

`console: true` + `io.program(...)` 是"跑一个硬编码程序"这一类步骤的标准形状：

* 程序的每一行 stdout 由**框架**发成命令行面板的事件（协议只有一份，任务不许自己拼）；
  这里只负责把 argv 拼对、把结果收对；
* `io.program` **不抛异常**：非零退出码要自己判（`ProcResult.ok`）。
  忘了判就会出现"脚本失败、界面却播成功"；
* 失败就 `raise` —— 抛出去才有 `retry` / `default` / `optional` 这些声明式容错可用。

为什么示例也要用外部脚本而不是直接 import 一个函数：真实任务的计算常在**另一个解释器**
里（要 OCC / 别的依赖），且工具链不许 import 项目内任何模块 ——
于是"解释器从 `settings.json` 的槽位取"这条纪律（`framework/api.py::tool_python`）
在这里也必须演示一次。示例没有第二条工具链环境，就用当前解释器。
"""

from __future__ import annotations

import json
import pathlib

from framework.api import resolve_python

SCRIPT = "allocate.py"


def run(io, env) -> dict:
    weights = dict(io.get("weights") or {})
    total = int(io.get("total") or 0)
    min_share = int(io.get("min_share") or 0)

    wd = pathlib.Path(io.data_dir())
    wd.mkdir(parents=True, exist_ok=True)
    script = pathlib.Path(__file__).resolve().parent / "script" / SCRIPT
    out = wd / "alloc.json"

    # 解释器按**槽位名**要，绝对路径只进 settings.json（写死路径的下一步骤就是它的故障报告）
    slot = resolve_python("demo")            # 没配这一项 ⇒ 回服务自己的解释器
    if slot.get("warning"):
        io.progress(f"⚠️ 解释器：{slot['warning']}", "problem")
    res = io.program([slot["path"], str(script),
                      "--total", str(total),
                      "--weights", ",".join(f"{k}={v:g}" for k, v in weights.items()),
                      "--min-share", str(min_share),
                      "--out", str(out)],
                     cwd=str(wd), label="分配计算")
    if not res.ok:
        raise RuntimeError(f"{SCRIPT} 没跑成（退出码 {res.exit_code}"
                           f"{'，超时' if res.timed_out else ''}）：\n{res.tail(12)}")
    if not out.is_file():
        raise RuntimeError(f"{SCRIPT} 退出码 0 却没写出 {out.name}（脚本与步骤的约定断了）")

    result = json.loads(out.read_text(encoding="utf-8"))
    for line in result.get("reasons") or []:
        io.progress(f"⚠️ {line}", "problem")
    io.progress(f"分配完成：{len(result.get('rows') or [])} 份，加总 {result.get('总合')}"
                + ("（有 NG）" if not result.get("clean") else ""), "output")
    return {"alloc": result}
