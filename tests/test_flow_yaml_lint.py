# -*- coding: utf-8 -*-
"""所有 flow.yaml 的语法自检（**纯静态**，不建任务、不跑步骤）。

立这一条的原因：`flow.yaml` 允许 tab 缩进时，YAML 会在**任务启动那一刻**
抛 ScannerError，界面上只显示"任务失败"，看起来像业务错误。
而且 `workflow` 是 callable 的任务，`load_flow` 发生在运行时 —— 所以
`tasks.LOAD_ERRORS` 里都看不到它。一次 tab 就能让整条任务起不来，代价太大。
"""

from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    import yaml
except ImportError:                       # pragma: no cover
    yaml = None


def _flows() -> list[pathlib.Path]:
    return sorted(p for p in (ROOT / "tasks").rglob("flow.yaml")
                  if "__pycache__" not in p.parts)


def test_no_tabs_in_any_flow_yaml():
    bad = []
    for p in _flows():
        text = p.read_text(encoding="utf-8")
        for i, line in enumerate(text.splitlines(), 1):
            if "\t" in line:
                bad.append(f"{p.relative_to(ROOT)}:{i}: 用 tab 缩进（YAML 不允许，必须用空格）")
    assert not bad, "\n".join(bad)


def test_no_bom_and_utf8_decodable():
    bad = []
    for p in _flows():
        raw = p.read_bytes()
        if raw.startswith(b"\xef\xbb\xbf"):
            bad.append(f"{p.relative_to(ROOT)}: 有 BOM（yaml.safe_load 会把它当正文）")
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError as e:
            bad.append(f"{p.relative_to(ROOT)}: 不是 UTF-8：{e}")
    assert not bad, "\n".join(bad)


def test_every_flow_parses_and_has_steps():
    if yaml is None:
        print("  （跳过：没有 pyyaml）")
        return
    bad = []
    for p in _flows():
        try:
            doc = yaml.safe_load(p.read_text(encoding="utf-8"))
        except Exception as e:                 # noqa: BLE001
            bad.append(f"{p.relative_to(ROOT)}: {type(e).__name__}: {str(e).splitlines()[0]}")
            continue
        steps = (doc or {}).get("steps")
        if not isinstance(steps, list) or not steps:
            bad.append(f"{p.relative_to(ROOT)}: 没有 steps")
            continue
        for i, s in enumerate(steps, 1):
            if not isinstance(s, dict) or not s.get("name") or not s.get("folder"):
                bad.append(f"{p.relative_to(ROOT)} 第 {i} 步缺 name/folder")
        # deliverables 的形状：每项必须有 file；optional 必须是布尔
        for s in steps:
            for d in (s.get("deliverables") or []):
                if not isinstance(d, dict) or not d.get("file"):
                    bad.append(f"{p.relative_to(ROOT)}「{s.get('name')}」的 deliverables 每项都要有 file")
                elif not isinstance(d.get("optional", False), bool):
                    bad.append(f"{p.relative_to(ROOT)}「{s.get('name')}」{d['file']} 的 optional 必须是 true/false")
    assert not bad, "\n".join(bad)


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