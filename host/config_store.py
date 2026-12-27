"""应用层配置文件读写（模板 settings.json ⊕ 本机覆盖 settings.local.json）。"""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

from host.paths import SETTINGS_FILE, SETTINGS_LOCAL_FILE

TEMPLATE_FILE = SETTINGS_FILE
LOCAL_FILE = SETTINGS_LOCAL_FILE

_LOCK = threading.RLock()

__all__ = ["TEMPLATE_FILE", "LOCAL_FILE", "merged", "template_doc", "local_doc",
           "read_section", "write_section", "drop_section", "split_sources"]


def _read_json(path: Path) -> dict:
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                return data
    except Exception as e:
        print(f"[config] 读 {path.name} 失败，按未配置处理: {e}", file=sys.stderr)
    return {}


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base or {})
    for key, val in (override or {}).items():
        cur = out.get(key)
        if isinstance(cur, dict) and isinstance(val, dict):
            out[key] = _deep_merge(cur, val)
        else:
            out[key] = val
    return out


def merged() -> dict:
    with _LOCK:
        return _deep_merge(_read_json(TEMPLATE_FILE), _read_json(LOCAL_FILE))


def template_doc() -> dict:
    with _LOCK:
        return _read_json(TEMPLATE_FILE)


def local_doc() -> dict:
    with _LOCK:
        return _read_json(LOCAL_FILE)


def read_section(name: str) -> dict:
    val = merged().get(str(name))
    return dict(val) if isinstance(val, dict) else {}


def _write_local_unlocked(doc: dict) -> None:
    LOCAL_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = LOCAL_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(LOCAL_FILE)


def write_section(name: str, value) -> dict:
    key = str(name)
    with _LOCK:
        doc = local_doc()
        if value is None:
            doc.pop(key, None)
        else:
            doc[key] = value
        _write_local_unlocked(doc)
    return read_section(key)


def update_section(name: str, updater) -> dict:
    with _LOCK:
        cur = local_doc().get(str(name))
        cur = dict(cur) if isinstance(cur, dict) else {}
        nxt = updater(cur)
        doc = local_doc()
        if nxt is None:
            doc.pop(str(name), None)
        else:
            doc[str(name)] = nxt
        _write_local_unlocked(doc)
    return read_section(name)


def drop_section(name: str) -> None:
    key = str(name)
    with _LOCK:
        doc = local_doc()
        if key in doc:
            doc.pop(key, None)
            _write_local_unlocked(doc)


def split_sources() -> dict:
    template = template_doc()
    local = local_doc()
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
