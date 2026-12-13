# -*- coding: utf-8 -*-
"""流程级收尾（`flow.yaml` 顶层的 `teardown:` 指这里）。

框架在 `Workflow.run` 的 `finally` 里调一次，**失败与中止也算跑完**。收的是任务自己
挂在 `env` 上的活对象（worker 子进程、命令行面板…）。

这个示例没有常驻资源，那为什么还要写它？

1. 让"这一步会收尾"在**声明面**上看得见 —— 新用户抄 flow.yaml 时抄得到这一行，
   等真要挂子进程时不会漏掉；
2. 顺带演示 `env` 的两副面孔：`task.yaml` 没写 `env:` 时，框架把 `EnvBase` 原样传进来
   （所以这里能拿到 `notify`）；写了 `env:` 时传的是任务自己 `build_env(base)` 建的对象。

`notify(text, kind)` 是 `EnvBase` 给任务的一行播报能力（背后是宿主的 progress）。
收尾里**不许抛**：那时真正的原因还在往外冒，别让一句播报把它盖掉。
"""

from __future__ import annotations


def close_session(env) -> None:
    if env is None:
        return
    notify = getattr(env, "notify", None)
    if callable(notify):
        try:
            notify("示例会话收尾：本任务没有常驻资源（teardown 演示）", "note")
        except Exception:                  # noqa: BLE001 收尾失败不许覆盖真正的原因
            pass
    # 真实任务的对应物在这里做的是：
    #     env.worker.close() → env.console.close(exit_code=0)
    # 子进程的 cwd 是会话工作目录，Windows 下它活着就删不掉那个目录。
