# framework/settings.py
"""框架读配置的**唯一入口**（宿主可注入）。

依赖方向：框架不许 import 应用层模块（`llm_config`），否则"框架能不能单独跑"
取决于应用层在不在。方向反过来 —— 宿主启动时把读配置的函数注进来：

    # 宿主（server / app_main）启动时可选地注入
    from framework import settings
    settings.bind_multi_llm(llm_config.get_multi_llm_raw)
    settings.bind_llm(llm_config.get_llm_config)

没注入时用默认实现：直接读 `settings.json`（纯 JSON，不 import 应用层）。
"""

from __future__ import annotations

import os

from .config import merged

__all__ = ["bind_llm", "bind_multi_llm", "llm_config", "multi_llm_raw", "reset"]

_multi_getter = None              # host-injected: callable(slot) -> dict
_llm_getter = None                # host-injected: callable() -> dict


def bind_multi_llm(getter) -> None:
    """宿主注入"读某个 multi_llm 槽位"的函数（传 `None` 恢复默认）。"""
    global _multi_getter
    _multi_getter = getter if callable(getter) else None


def bind_llm(getter) -> None:
    """宿主注入"读主 LLM 配置"的函数（传 `None` 恢复默认）。"""
    global _llm_getter
    _llm_getter = getter if callable(getter) else None


def reset() -> None:
    """清掉注入（测试用）。"""
    global _multi_getter, _llm_getter
    _multi_getter = None
    _llm_getter = None


def _file_doc() -> dict:
    """生效配置 = 模板 ⊕ 本机覆盖（见 `framework/config.py`）。

    框架自己不拼这两个文件：合并口径只有一份真源，改一次全局生效。
    """
    return merged()


def multi_llm_raw(slot: str) -> dict:
    """某个槽位的原始配置：没填就是空串，**不替你回退主模型**。"""
    if _multi_getter is not None:
        try:
            return dict(_multi_getter(slot) or {})
        except Exception:                    # noqa: BLE001 宿主读失败就退回文件
            pass
    raw = (_file_doc().get("multi_llm") or {}).get(slot)
    if not isinstance(raw, dict):
        return {}
    return {k: raw.get(k) or "" for k in ("base_url", "model", "api_key")}


def llm_config() -> dict:
    """主 LLM 配置（框架只关心 `thinking` 这类"怎么调"的开关）。

    默认实现只合并 `settings.json` 的 `llm` 段与 `CAD_LLM_THINKING`；
    宿主注入时以宿主为准（应用层的 env/默认值规则不搬进框架）。
    """
    if _llm_getter is not None:
        try:
            return dict(_llm_getter() or {})
        except Exception:                    # noqa: BLE001
            pass
    cfg = dict(_file_doc().get("llm") or {})
    env = os.environ.get("CAD_LLM_THINKING")
    if env and "thinking" not in cfg:
        cfg["thinking"] = str(env).strip().lower() not in ("0", "false", "no", "off")
    return cfg