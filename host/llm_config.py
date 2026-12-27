"""LLM / 多 LLM / 长期记忆配置读写与生效配置解析（仅由应用层经 config_store 读写）。

生效优先级（逐字段）：settings.local.json ⊕ settings.json 合并段 > 环境变量 > 内置默认值。
任务模型槽位由 :func:`resolve_task_llm_config` 解析后通过 ``Ports.resolve_llm_config`` 注入框架，
框架本身从不读取任何配置文件。
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request

from host import config_store

DEFAULTS = {
    "base_url": "http://127.0.0.1:8000/v1",
    "model": "your-model-name",
    "api_key": "",
    "temperature": 0.6,
    "max_tokens": 0,
    "timeout": 300.0,
    "stream_usage": True,
    "thinking": True,
}

_ENV_KEYS = {
    "base_url": ("CAD_LLM_BASE_URL", "OPENAI_BASE_URL"),
    "model": ("CAD_LLM_MODEL", "OPENAI_MODEL", "OPENAI_MODEL_NAME"),
    "api_key": ("CAD_LLM_API_KEY", "OPENAI_API_KEY"),
    "thinking": ("CAD_LLM_THINKING",),
}

MULTI_LLM_ROLES = ("llm1", "llm2", "llm3")
_MULTI_ROLES = MULTI_LLM_ROLES
_MULTI_DEFAULTS = {"base_url": "", "model": "", "api_key": ""}

MEMORY_DEFAULTS = {
    "base_url": "http://127.0.0.1:1234/v1",
    "model": "text-embedding-embeding",
    "api_key": "lm-studio",
}
_MEMORY_ENV_KEYS = {
    "base_url": "MEMORY_EMBED_BASE_URL",
    "model": "MEMORY_EMBED_MODEL",
    "api_key": "MEMORY_EMBED_API_KEY",
}

_lock = threading.RLock()

__all__ = [
    "DEFAULTS", "MEMORY_DEFAULTS", "MULTI_LLM_ROLES", "get_llm_config",
    "resolve_chat_llm_config", "resolve_task_llm_config", "effective_config_masked",
    "effective_config_with_sources", "save_llm_settings", "get_memory_config",
    "get_memory_config_masked", "save_memory_settings", "get_multi_llm_config",
    "get_multi_llm_raw", "effective_multi_llm_masked", "save_multi_llm_settings",
    "test_multi_llm_connection", "list_llm_models", "test_llm_connection",
]


def _as_bool(v, default=True) -> bool:
    if isinstance(v, bool):
        return v
    if v is None or v == "":
        return default
    if isinstance(v, (int, float)):
        return bool(v)
    s = str(v).strip().lower()
    if s in ("0", "false", "no", "off", "n", "否", "关"):
        return False
    if s in ("1", "true", "yes", "on", "y", "是", "开"):
        return True
    return default


def _env_value(key: str):
    for name in _ENV_KEYS.get(key, ()):
        val = os.environ.get(name)
        if val:
            return val
    return None


def _mask_key(key: str) -> str:
    key = key or ""
    if key in ("", "not-needed"):
        return "（不校验）"
    if len(key) <= 4:
        return key
    return "•" * 6 + key[-4:]


def get_llm_config() -> dict:
    """当前生效的主 LLM 配置（设置界面 > 环境变量 > 默认）。"""
    file_cfg = config_store.read_section("llm")
    out = {}
    for key, default in DEFAULTS.items():
        val = file_cfg.get(key)
        if val not in (None, ""):
            out[key] = val
            continue
        env_val = _env_value(key)
        out[key] = env_val if env_val is not None else default
    try:
        out["temperature"] = float(out["temperature"])
    except (TypeError, ValueError):
        out["temperature"] = DEFAULTS["temperature"]
    try:
        out["max_tokens"] = int(out["max_tokens"])
    except (TypeError, ValueError):
        out["max_tokens"] = DEFAULTS["max_tokens"]
    try:
        out["timeout"] = float(out["timeout"])
    except (TypeError, ValueError):
        out["timeout"] = DEFAULTS["timeout"]
    out["stream_usage"] = bool(out["stream_usage"])
    out["thinking"] = _as_bool(out["thinking"], True)
    out["api_key"] = out["api_key"] or "not-needed"
    return out


def resolve_chat_llm_config() -> dict:
    return get_llm_config()


def resolve_task_llm_config(scope: str = "LLM1") -> dict:
    """供 ``Ports.resolve_llm_config`` 使用：把 LLM1/llm1 等 scope 映射到 multi_llm 槽位。"""
    raw = str(scope or "LLM1").strip().lower()
    if raw in MULTI_LLM_ROLES:
        role = raw
    elif raw.startswith("llm") and raw[3:].isdigit() and f"llm{raw[3:]}" in MULTI_LLM_ROLES:
        role = f"llm{raw[3:]}"
    else:
        role = ""
    if role:
        r = get_multi_llm_raw(role)
        main = get_llm_config()
        return {
            "base_url": r["base_url"] or main["base_url"],
            "model": r["model"] or main["model"],
            "api_key": r["api_key"] or main["api_key"] or "not-needed",
            "temperature": main.get("temperature", 0.6),
            "timeout": main.get("timeout", 300.0),
            "thinking": main.get("thinking", True),
        }
    cfg = get_llm_config()
    return dict(cfg)


def effective_config_masked() -> dict:
    cfg = get_llm_config()
    cfg["api_key_masked"] = _mask_key(cfg.get("api_key"))
    return cfg


def effective_config_with_sources() -> dict:
    file_cfg = config_store.read_section("llm")
    out = {}
    for key, default in DEFAULTS.items():
        val = file_cfg.get(key)
        if val not in (None, ""):
            out[key] = {"value": val, "source": "settings.json"}
            continue
        env_val = _env_value(key)
        if env_val is not None:
            out[key] = {"value": env_val, "source": "环境变量"}
            continue
        out[key] = {"value": default, "source": "内置默认"}
    return out


def save_llm_settings(patch: dict) -> dict:
    allowed = set(DEFAULTS)
    clean = {k: v for k, v in (patch or {}).items() if k in allowed and v is not None}
    with _lock:
        current = config_store.read_section("llm")
        current.update(clean)
        config_store.write_section("llm", current)
    return get_llm_config()


def get_memory_config() -> dict:
    file_cfg = config_store.read_section("memory")
    out = {}
    for key, default in MEMORY_DEFAULTS.items():
        val = file_cfg.get(key)
        if val not in (None, ""):
            out[key] = val
            continue
        env_val = os.environ.get(_MEMORY_ENV_KEYS[key])
        out[key] = env_val if env_val else default
    return out


def get_memory_config_masked() -> dict:
    cfg = get_memory_config()
    cfg["api_key_masked"] = _mask_key(cfg.get("api_key"))
    return cfg


def save_memory_settings(patch: dict) -> dict:
    allowed = set(MEMORY_DEFAULTS)
    clean = {k: v for k, v in (patch or {}).items() if k in allowed and v is not None}
    with _lock:
        current = config_store.read_section("memory")
        current.update(clean)
        config_store.write_section("memory", current)
    return get_memory_config()


def get_multi_llm_config() -> dict:
    file_multi = config_store.read_section("multi_llm")
    main = get_llm_config()
    out = {}
    for role in MULTI_LLM_ROLES:
        rfile = file_multi.get(role) if isinstance(file_multi.get(role), dict) else {}
        r = {}
        for key, dflt in _MULTI_DEFAULTS.items():
            val = rfile.get(key)
            r[key] = val if val not in (None, "") else main.get(key, dflt)
        r["api_key"] = r["api_key"] or "not-needed"
        out[role] = r
    return out


def get_multi_llm_raw(role: str) -> dict:
    r = config_store.read_section("multi_llm").get(str(role or "").strip().lower())
    if not isinstance(r, dict):
        r = {}
    return {k: ("" if r.get(k) in (None, "") else r.get(k))
            for k in ("base_url", "model", "api_key")}


def effective_multi_llm_masked() -> dict:
    cfg = get_multi_llm_config()
    file_multi = config_store.read_section("multi_llm")
    for role, r in cfg.items():
        r["api_key_masked"] = _mask_key(r.get("api_key"))
        rfile = file_multi.get(role) if isinstance(file_multi.get(role), dict) else {}
        r["configured"] = {k: rfile.get(k) not in (None, "")
                           for k in ("base_url", "model", "api_key")}
    return cfg


def save_multi_llm_settings(patch: dict) -> dict:
    clean_roles = {}
    for role in MULTI_LLM_ROLES:
        rpatch = (patch or {}).get(role)
        if not isinstance(rpatch, dict):
            continue
        clean_roles[role] = {k: v for k, v in rpatch.items()
                             if k in _MULTI_DEFAULTS and v is not None}
    with _lock:
        current = config_store.read_section("multi_llm")
        for role, rpatch in clean_roles.items():
            existing = current.get(role) if isinstance(current.get(role), dict) else {}
            existing.update(rpatch)
            current[role] = existing
        config_store.write_section("multi_llm", current)
    return get_multi_llm_config()


def test_multi_llm_connection(role: str, cfg: dict) -> dict:
    base_url = (cfg or {}).get("base_url") or get_llm_config()["base_url"]
    model = (cfg or {}).get("model") or get_llm_config()["model"]
    api_key = (cfg or {}).get("api_key") or "not-needed"
    res = test_llm_connection({"base_url": base_url, "model": model, "api_key": api_key, "timeout": 15.0})
    res["role"] = role
    return res


def list_llm_models(cfg: dict) -> dict:
    base_url = (cfg or {}).get("base_url") or DEFAULTS["base_url"]
    api_key = (cfg or {}).get("api_key") or "not-needed"
    url = base_url.rstrip("/") + "/models"
    try:
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {api_key}"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"ok": False, "models": [],
                    "error": "服务没有 /models 端点（404）。若地址未含 /v1 请补上；否则只能手输模型名"}
        try:
            detail = json.loads(e.read().decode("utf-8", "replace"))
            if isinstance(detail, dict):
                err = detail.get("error")
                msg = (err.get("message") if isinstance(err, dict) else err) or detail.get("detail") or ""
            else:
                msg = str(detail)
        except Exception:
            msg = ""
        msg = str(msg).strip()[:160]
        hint = "。该服务要求有效的 API Key：在 API Key 框填入后重新获取（仍可直接手输模型名）" if e.code in (401, 403) else ""
        return {"ok": False, "models": [],
                "error": f"HTTP {e.code}{': ' + msg if msg else ''}{hint}"}
    except Exception as e:
        return {"ok": False, "models": [], "error": f"{type(e).__name__}: {e}"}
    items = data.get("data") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return {"ok": False, "models": [], "error": "响应不是预期的 data: [] 格式"}
    ids = {str(m.get("id") if isinstance(m, dict) else m) for m in items if (m.get("id") if isinstance(m, dict) else m)}
    return {"ok": True, "models": sorted(ids), "count": len(ids)}


def test_llm_connection(cfg: dict) -> dict:
    base_url = (cfg or {}).get("base_url") or DEFAULTS["base_url"]
    model = (cfg or {}).get("model") or DEFAULTS["model"]
    api_key = (cfg or {}).get("api_key") or "not-needed"
    try:
        timeout = float((cfg or {}).get("timeout") or 15)
    except (TypeError, ValueError):
        timeout = 15.0
    try:
        from openai import OpenAI
    except ImportError:
        return {"ok": False, "error": "服务器缺少 openai 库：pip install openai"}
    t0 = time.monotonic()
    try:
        import httpx
        client = OpenAI(api_key=api_key, base_url=base_url, timeout=min(timeout, 30.0),
                        max_retries=0, http_client=httpx.Client(trust_env=False))
        client.chat.completions.create(
            model=model, messages=[{"role": "user", "content": "ping"}], max_tokens=1)
        return {"ok": True, "model": model, "latency_ms": int((time.monotonic() - t0) * 1000)}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
