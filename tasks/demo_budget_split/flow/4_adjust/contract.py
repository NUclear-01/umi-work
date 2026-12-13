# -*- coding: utf-8 -*-
"""agent 步的输出契约：人要改就交出**一处**改动，不改就交空的（`which = 0`）。

两条刻意的选择：

* 字段是**序号**而不是单位名。单位名是这一轮表单里来的（`weights`），写进契约就成了
  第二份真值；序号由 `sees` 里那份带序号的分配表给出，模型看得见、程序也对得上。
* 这里只收**形状与范围**。"改完之后加总还对不对、有没有跌破每份下限"由第 5 步按
  `rule.check_total` 判 —— 契约收形、判据收实，这条分工与真实任务一致。
"""

from __future__ import annotations

from framework.api import Integer, Record


RECORD = Record(
    Integer("which", "要改第几份（0=不改）", default=0, minimum=0, maximum=99),
    Integer("amount", "改成多少 (元)", default=0, minimum=0, maximum=10_000_000),
)
