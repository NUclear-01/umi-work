# -*- coding: utf-8 -*-
"""松口径（`variants.loose.tool_dir` 指向这里）。

与严口径差**只有这两个数**：允许带 NG 放行、门槛更低。
用途不是"降低质量"，而是演示同一份评审结果在两个口径下结论不同 ——
真实场景里对应"方案评审"与"应急放行"两条不同的通道。
"""

PUBLISH = {
    "label": "松口径",
    "min_quality": 55,
    "require_all_hard": False,     # 允许带 NG 放行（报告里仍逐条列出 NG）
}
