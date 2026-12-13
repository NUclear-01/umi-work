# -*- coding: utf-8 -*-
"""配置的**唯一读写入口**：模板（进版本库）⊕ 本机覆盖（不进版本库）。

为什么要拆成两个文件
------------------
`settings.json` 不能同时扮演两个角色：

  - 它进版本库 ⇒ 里面不能有密钥和机器专属的绝对路径；
  - 它又是本机真正生效的那份 ⇒ 删掉它就把别人的机器也删了。

两件事挤在一个文件里，本机的人就只能手改一个**会被提交**的模板，密钥迟早随一次提交进库。

拆开之后，两个文件的职责不再冲突：

| 文件 | 进版本库 | 内容 |
|---|---|---|
| `settings.json` | 是 | **模板**：字段说明 + 安全的占位值 |
| `settings.local.json` | 否 | **本机覆盖**：实际地址、密钥、本机路径 |

生效口径 = **模板 ⊕ 本机覆盖**（本机覆盖赢），逐层深合并：

  - 字典递归合并 —— 本地只写 `multi_llm.llm2` 不会抹掉模板里的 `llm1`；
  - 列表与标量整体替换 —— "这一段就改成这样"，不做逐元素合并。

**写永远写进本机覆盖文件。** 这样"设置界面里改一下"不会污染模板，
下一次 `git status` 干干净净 —— 这是让仓库能长期维护的前提，也是
"克隆一份就能跑起来"与"改完就脏"之间的分界线。

迁移
----
老仓库只要两步，本机行为完全不变：

  1. `settings.json` 复制成 `settings.local.json`（真配置原封不动搬过去）；
  2. `settings.json` 里的内网地址换成占位符。

依赖方向：框架读配置只走本模块；应用层（`llm_config` / `agent_api`）
也 import 本模块 —— 方向永远是 **宿主 → 框架**，框架不 import 应用层
（守门：`tests/test_layering.py::test_tasks_does_not_import_the_app_layer`）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from .paths import SETTINGS_FILE, SETTINGS_LOCAL_FILE

# 模板：进版本库，只放字段说明与占位值。
TEMPLATE_FILE = SETTINGS_FILE
# 本机覆盖：**不进版本库**（.gitignore 已收），放真地址 / 真密钥 / 真路径。
LOCAL_FILE = SETTINGS_LOCAL_FILE

__all__ = ["TEMPLATE_FILE", "LOCAL_FILE", "merged", "read_section",
           "write_section", "drop_section", "local_doc", "split_sources"]


def _read_json(path: Path) -> dict:
    """读一个 JSON 配置文件。坏了就当"没配"，但要让人听见（静默吞掉＝排查半天）。"""
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                return data
    except Exception as e:                       # noqa: BLE001 配置坏了不该让服务起不来
        print(f"[config] 读 {path.name} 失败，按未配置处理: {e}", file=sys.stderr)
    return {}


def _deep_merge(base: dict, override: dict) -> dict:
    """字典递归合并；列表与标量整体替换。"""
    out = dict(base or {})
    for key, val in (override or {}).items():
        cur = out.get(key)
        if isinstance(cur, dict) and isinstance(val, dict):
            out[key] = _deep_merge(cur, val)
        else:
            out[key] = val
    return out


def merged() -> dict:
    """此刻真正生效的那一份配置 = 模板 ⊕ 本机覆盖。"""
    return _deep_merge(_read_json(TEMPLATE_FILE), _read_json(LOCAL_FILE))


def read_section(name: str) -> dict:
    """生效配置里的某一段。没有就是空 dict（不是 None，调用方少写一层判空）。"""
    val = merged().get(str(name))
    return dict(val) if isinstance(val, dict) else {}


def local_doc() -> dict:
    """本机覆盖文件的原始内容（**只有本机那份**，不含模板）。"""
    return _read_json(LOCAL_FILE)


def write_section(name: str, value) -> dict:
    """把某一段写进**本机覆盖**文件，返回写完后生效的那一段。

    写的是根级的一个键。值是字典时**整段替换**（不与模板深合并）——
    调用方要保留同段里的其它字段，就自己先读再改（读用 `read_section`）。

    只碰这一个键：本机覆盖文件里其它段（llm / multi_llm / memory / …）原样保留。
    """
    key = str(name)
    doc = local_doc()
    if value is None:
        doc.pop(key, None)
    else:
        doc[key] = value
    LOCAL_FILE.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                          encoding="utf-8")
    return read_section(key)


def drop_section(name: str) -> None:
    """从本机覆盖里删掉一个键（退回模板里那一段）。"""
    key = str(name)
    doc = local_doc()
    if key in doc:
        doc.pop(key, None)
        LOCAL_FILE.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                              encoding="utf-8")


def split_sources() -> dict:
    """逐段标注"这一段来自模板还是本机覆盖"——设置界面要能说清来源。

    返回 `{段名: "模板" | "本机覆盖" | "模板+本机覆盖"}`。
    """
    template = _read_json(TEMPLATE_FILE)
    local = _read_json(LOCAL_FILE)
    out = {}
    for key in set(template) | set(local):
        in_t, in_l = key in template, key in local
        if in_t and in_l:
            out[key] = "模板+本机覆盖"
        elif in_l:
            out[key] = "本机覆盖"
        else:
            out[key] = "模板"
    return out
