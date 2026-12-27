# -*- coding: utf-8 -*-
"""agent 步的工具（`tools.py` 自动发现：`make_tools(data, env, io)`）。

约定四条：

* 返回 `framework.api.ToolSpec` 列表；参数表用普通 dict 写（框架负责转成 JSON Schema）。
* 实现收 `(args, state)`：`args` 是模型给的参数，`state` 是当前草稿 —— **别往草稿里塞私货**，
  要交的东西走契约字段（`contract.py`）。
* 返回 dict 或 JSON 字符串都行；失败时的形状是 `{"error": "…"}`，模型看得懂并会改。
* 工厂每次 agent 步调一次，`io` 只在这里可用（工具要问人 / 登记产物 / 查中止就用它），
  **不要把它存到 `env` 上** —— env 是跨步单例，会串。

这里刻意给两个工具，是为了演示 `model.progress` 的意义：

    read_rules  只读资料    ← 读它不算进展
    try_x       交一版复测  ← steps.yaml 的 progress 只点名它

不声明 `progress`，框架就分不清"在读资料"和"在交卷"，`nudge_after` 那条提醒也就没有依据
（用户看到的就是长时间静止的界面）。
"""

from __future__ import annotations

import json

from framework.api import ToolSpec, load_sibling

_rule = load_sibling(__file__, "../_shared/rule.py")
measure = _rule.measure


def make_tools(data: dict, env, io=None) -> list:
    target = int((data or {}).get("target") or 0)

    def _read_rules(args, state):
        # 只读工具：每次回**全量**口径，模型连读几件也还不算交卷（progress 不含它）
        return json.dumps({"候选域": f"{_rule.X_MIN}-{_rule.X_MAX}",
                           "满分": _rule.PEAK_VALUE,
                           "目标": target,
                           "算法": "程序按一条未知的目标函数打分，峰在哪只有程序知道",
                           "提示": "只读资料不算交卷：想知道得分就 try_x"},
                          ensure_ascii=False)

    def _try_x(args, state):
        raw = (args or {}).get("x")
        if raw is None:
            return json.dumps({"error": "x 要传一个整数"}, ensure_ascii=False)
        try:
            x = int(raw)
        except (TypeError, ValueError):
            return json.dumps({"error": f"x 要传整数，收到 {raw!r}"}, ensure_ascii=False)
        if not _rule.X_MIN <= x <= _rule.X_MAX:
            return json.dumps({"error": f"x 只能在 {_rule.X_MIN}-{_rule.X_MAX} 之间"},
                              ensure_ascii=False)
        # 这就是"交一版拿结论"：得分由程序算，不由模型自述。实测事实还要写回运行态 ——
        # `decision` 要到 episode 收束才落账，episode 内的 verifier 与每轮事实卡
        # （refresh_every: round）读的正是这份 last_trial（见 verifier.py）。
        fact = measure(x, target)
        if isinstance(state, dict):
            state["x"] = x          # 让契约交卷的 scratch 带上最近实测的 x
        if io is not None:
            io.put(last_trial=fact)
        return json.dumps({"候选": x, **fact}, ensure_ascii=False)

    return [
        ToolSpec(name="read_rules",
                 description="读口径：候选域、满分、目标分（只读，不产生新事实）。",
                 parameters={"type": "object", "properties": {}},
                 fn=_read_rules),
        ToolSpec(name="try_x",
                 description="交一个候选 x，拿程序算出的得分与达标判断。想改主意就先试一版。",
                 parameters={"type": "object",
                             "properties": {"x": {"type": "integer",
                                                  "description": "候选整数"}},
                             "required": ["x"]},
                 fn=_try_x),
    ]
