# -*- coding: utf-8 -*-
"""`framework/settings.py`：框架读配置的唯一入口 + 宿主注入。

框架不 import 应用层的 `llm_config`：宿主启动时把读法注入进来，
框架单独跑时退回 `settings.json`（纯 JSON）。
"""

from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from framework import settings  # noqa: E402


def test_host_injection_overrides_and_resets():
    settings.reset()
    try:
        settings.bind_multi_llm(lambda slot: {"base_url": "http://x/v1",
                                              "model": f"m-{slot}", "api_key": "k"})
        assert settings.multi_llm_raw("llm2")["model"] == "m-llm2"

        settings.bind_llm(lambda: {"thinking": False})
        assert settings.llm_config()["thinking"] is False
    finally:
        settings.reset()

    # reset 后回到文件口径：settings.json 里 llm1 至少要有 base_url/model
    raw = settings.multi_llm_raw("llm1")
    assert isinstance(raw, dict)


def test_missing_slot_is_empty_not_main_model():
    settings.reset()
    raw = settings.multi_llm_raw("no_such_slot")
    assert raw == {}, raw


def test_bind_accepts_none():
    settings.bind_multi_llm(lambda slot: {"model": "x"})
    settings.bind_multi_llm(None)
    assert settings.multi_llm_raw("nope") == {}


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as e:
                failed += 1
                print(f"FAIL {name}\n  {e}")
    print(f"\n{failed} failed")
    sys.exit(1 if failed else 0)