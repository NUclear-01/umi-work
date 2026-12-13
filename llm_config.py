# llm_config.py
"""LLM 配置中心：设置界面 -> settings.json -> 每一轮 Agent/任务调用。

三级优先级（逐字段）：
    settings.json（设置界面保存的值）> 环境变量 > 内置默认值

放在单独模块的原因：action_agent 和 framework/llm_node 两条链路必须共用同一份
配置，否则"设置里改了 Base URL、任务还在打旧地址"就是必然的坑。
所有读取都发生在**调用时**而不是 import 时——设置界面保存后下一轮即生效，
不需要重启服务。
"""

import os
import threading
import time

from framework import config

# 兼容别名：老代码可能还 import 这个名字。**读**请走 framework.config 的合并口径。
SETTINGS_FILE = config.TEMPLATE_FILE

# 内置默认值：与历史硬编码行为一致，settings.json 不存在时零行为变化
DEFAULTS = {
    "base_url": "http://127.0.0.1:8000/v1",   # 回环占位；真地址写在 settings.local.json 或环境变量里
    "model": "your-model-name",
    "api_key": "",                 # 空 = 不校验 key 的本地服务
    "temperature": 0.6,
    "max_tokens": 0,               # 0 = 不限制
    "timeout": 300.0,
    "stream_usage": True,          # stream_options.include_usage：真实 prompt tokens 的唯一来源
    "thinking": True,              # 模型是否"先想再答"。False = 请求里带
                                   # chat_template_kwargs.enable_thinking=false（Qwen3 系后端认这个）
}

# 环境变量回退（老部署靠它们跑，继续认）
_ENV_KEYS = {
    "base_url": ("CAD_LLM_BASE_URL", "OPENAI_BASE_URL"),
    "model": ("CAD_LLM_MODEL", "OPENAI_MODEL", "OPENAI_MODEL_NAME"),
    "api_key": ("CAD_LLM_API_KEY", "OPENAI_API_KEY"),
    "thinking": ("CAD_LLM_THINKING",),
}

_lock = threading.Lock()


def _env_value(key):
    for name in _ENV_KEYS.get(key, ()):
        val = os.environ.get(name)
        if val:
            return val
    return None


def _load_file() -> dict:
    """生效的 llm 段 = 模板 ⊕ 本机覆盖（见 framework/config.py）。"""
    return config.read_section("llm")


def get_llm_config() -> dict:
    """返回当前生效的完整 LLM 配置（settings.json > 环境变量 > 默认值）。"""
    file_cfg = _load_file()
    out = {}
    for key, default in DEFAULTS.items():
        val = file_cfg.get(key)
        if val not in (None, ""):
            out[key] = val
            continue
        env_val = _env_value(key)
        out[key] = env_val if env_val is not None else default
    # 数值字段兜底：settings.json 里手写了坏值不该让整条链路崩掉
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


def _as_bool(v, default=True):
    """配置文件/环境变量里写的是字符串（"0"、"false"、"off"）也要认。"""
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


def _mask_key(key: str) -> str:
    """api_key 回显掩码。内部占位值 not-needed（= 没有 key）要显示成
    "（不校验）"，否则掩码会变成 "••••••d"，用户看不懂。"""
    key = key or ""
    if key in ("", "not-needed"):
        return "（不校验）"
    if len(key) <= 4:
        return key
    return "•" * 6 + key[-4:]


def effective_config_masked() -> dict:
    """给设置界面回显用：api_key 只留尾巴，其余与 get_llm_config 一致。"""
    cfg = get_llm_config()
    cfg["api_key_masked"] = _mask_key(cfg.get("api_key"))
    return cfg


def effective_config_with_sources() -> dict:
    """给设置界面用：逐字段标注当前生效值来自哪一层（三级优先级的可视化）。

    返回 {字段: {"value": 原始值, "source": "settings.json" | "环境变量" | "内置默认"}}。
    数值字段的类型兜底（坏值退回默认）不改变这里的 source 标注——值显示用
    get_llm_config 的兜底结果，source 按原始查找，两者在正常输入下总是一致的。
    """
    file_cfg = _load_file()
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
    """合并保存 LLM 设置到 settings.json，返回保存后的完整配置。

    patch 只允许白名单字段；缺 key 表示"这一项不动"。
    """
    allowed = set(DEFAULTS)
    clean = {k: v for k, v in (patch or {}).items() if k in allowed and v not in (None,)}
    with _lock:
        current = _load_file()
        current.update(clean)
        # 写**本机覆盖**，只碰 llm 这一段：本机覆盖里 multi_llm / memory 原样保留
        # （旧实现直接写 {"llm": current}，保存主模型就会清空多 LLM 角色配置）。
        # 模板是进版本库的那一份，不该被设置界面写脏。
        config.write_section("llm", current)
    return get_llm_config()


# --------------------------------------------------------------- 长期记忆（embedding）配置
# 记忆向量化走外部 embedding 服务（默认 LM Studio，OpenAI 兼容 /v1/embeddings）。
# 优先级与主 LLM 一致：settings.json（设置界面）> 环境变量 > 内置默认。
# memory_store.py 每次调用时读 get_memory_config()（不缓存），设置界面保存后立即生效。

MEMORY_DEFAULTS = {
    "base_url": os.environ.get("MEMORY_EMBED_BASE_URL", "http://127.0.0.1:1234/v1"),
    "model": os.environ.get("MEMORY_EMBED_MODEL", "text-embedding-embeding"),
    "api_key": os.environ.get("MEMORY_EMBED_API_KEY", "lm-studio"),
}
_MEMORY_ENV_KEYS = {
    "base_url": "MEMORY_EMBED_BASE_URL",
    "model": "MEMORY_EMBED_MODEL",
    "api_key": "MEMORY_EMBED_API_KEY",
}


def _load_memory_file() -> dict:
    """生效的 memory 段 = 模板 ⊕ 本机覆盖。"""
    return config.read_section("memory")


def get_memory_config() -> dict:
    """当前生效的 embedding 配置（settings.json > 环境变量 > 内置默认）。"""
    file_cfg = _load_memory_file()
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
    """给设置界面回显用：api_key 只留尾巴。"""
    cfg = get_memory_config()
    cfg["api_key_masked"] = _mask_key(cfg.get("api_key"))
    return cfg


def save_memory_settings(patch: dict) -> dict:
    """合并保存 embedding 设置到 settings.json 的 "memory" 键，返回保存后的完整配置。"""
    allowed = set(MEMORY_DEFAULTS)
    clean = {k: v for k, v in (patch or {}).items() if k in allowed and v is not None}
    with _lock:
        current = _load_memory_file()
        current.update(clean)
        config.write_section("memory", current)
    return get_memory_config()


# --------------------------------------------------------------- 多 LLM 槽位配置
# settings.json 里的 "multi_llm" 键：llm1 / llm2 / llm3 三个**通用槽位**，
# 各一份 base_url/model/api_key；每个槽位干什么由任务模块自己决定
# （如两角色互馈的任务用 llm1/llm2 当 actor/critic）。
# 留空 = 退回主 LLM 配置（get_llm_config），即"同模型自协同"。
# 任务侧 run_node 按节点 scope（LLM1/LLM2/LLM3 小写匹配）从这里取配置，
# 这是多 LLM 在调用时真正生效的唯一入口（llm_node.build_client）。
_MULTI_ROLES = ("llm1", "llm2", "llm3")
# 对外名字：server / 前端 / 测试都从这里取角色清单，避免各处再硬编码一份。
MULTI_LLM_ROLES = _MULTI_ROLES
_MULTI_DEFAULTS = {
    "base_url": "",   # 空 = 用主 LLM 的 base_url
    "model": "",      # 空 = 用主 LLM 的 model
    "api_key": "",    # 空 = 用主 LLM 的 api_key
}


def _load_multi_file() -> dict:
    """生效的 multi_llm 段 = 模板 ⊕ 本机覆盖。"""
    return config.read_section("multi_llm")


def get_multi_llm_config() -> dict:
    """返回每个角色生效的完整配置（multi_llm > 主 llm 配置 > 默认值）。"""
    file_multi = _load_multi_file()
    main = get_llm_config()
    out = {}
    for role in _MULTI_ROLES:
        rfile = file_multi.get(role) if isinstance(file_multi.get(role), dict) else {}
        r = {}
        for key, dflt in _MULTI_DEFAULTS.items():
            val = rfile.get(key)
            if val not in (None, ""):
                r[key] = val
                continue
            # 退回主 LLM 配置（同模型自协同的默认路径）
            r[key] = main.get(key, dflt)
        r["api_key"] = r["api_key"] or "not-needed"
        out[role] = r
    return out


def get_multi_llm_raw(role: str) -> dict:
    """某个槽位在 settings.json 里的**原样值**：没填就是空串，不替你回退主模型。

    任务模式的口径是"只吃 multi_llm"，所以必须能分辨"填了"和"没填"——
    get_multi_llm_config() 会把空字段补成主模型，看不出这个区别。
    """
    file_multi = _load_multi_file()
    r = file_multi.get(str(role or "").strip().lower())
    if not isinstance(r, dict):
        r = {}
    out = {}
    for key in ("base_url", "model", "api_key"):
        v = r.get(key)
        out[key] = "" if v in (None, "") else v
    return out


def effective_multi_llm_masked() -> dict:
    """给设置界面回显：每个角色的 api_key 只留尾巴，并标注哪些字段是显式配置。

    configured 为 {base_url/model/api_key: bool}，False = 该字段留空、实际回退
    到主 LLM 配置（同模型自协同）。界面上据此区分"显式配置"和"回退主配置"。
    """
    cfg = get_multi_llm_config()
    file_multi = _load_multi_file()
    for role, r in cfg.items():
        r["api_key_masked"] = _mask_key(r.get("api_key"))
        rfile = file_multi.get(role) if isinstance(file_multi.get(role), dict) else {}
        r["configured"] = {
            k: rfile.get(k) not in (None, "")
            for k in ("base_url", "model", "api_key")
        }
    return cfg


def save_multi_llm_settings(patch: dict) -> dict:
    """合并保存多 LLM 设置到 settings.json 的 "multi_llm" 键，返回保存后的完整配置。"""
    clean_roles = {}
    for role in _MULTI_ROLES:
        rpatch = (patch or {}).get(role)
        if not isinstance(rpatch, dict):
            continue
        allowed = set(_MULTI_DEFAULTS)
        clean_roles[role] = {
            k: v for k, v in rpatch.items() if k in allowed and v not in (None,)
        }
    with _lock:
        current = _load_multi_file()
        for role, rpatch in clean_roles.items():
            existing = current.get(role) if isinstance(current.get(role), dict) else {}
            existing.update(rpatch)
            current[role] = existing
        # 只更新 multi_llm 这一段，别丢掉 llm 或其它键；写进本机覆盖而非模板。
        config.write_section("multi_llm", current)
    return get_multi_llm_config()


def test_multi_llm_connection(role: str, cfg: dict) -> dict:
    """测某一个 multi_llm 槽位（llm1/llm2/llm3）的连通性。"""
    base_url = (cfg or {}).get("base_url") or get_llm_config()["base_url"]
    model = (cfg or {}).get("model") or get_llm_config()["model"]
    api_key = (cfg or {}).get("api_key") or "not-needed"
    try:
        timeout = 15.0
    except (TypeError, ValueError):
        timeout = 15.0
    try:
        from openai import OpenAI
    except ImportError:
        return {"ok": False, "error": "服务器缺少 openai 库：pip install openai"}
    t0 = time.monotonic()
    try:
        client = OpenAI(api_key=api_key, base_url=base_url,
                        timeout=timeout, max_retries=0)
        client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": "ping"}],
            max_tokens=1,
        )
        return {"ok": True, "role": role, "model": model,
                "latency_ms": int((time.monotonic() - t0) * 1000)}
    except Exception as e:
        return {"ok": False, "role": role,
                "error": f"{type(e).__name__}: {e}"}


def list_llm_models(cfg: dict) -> dict:
    """拉取 OpenAI 兼容服务的模型清单：GET {base_url}/models。

    设置界面「自动加载模型」用。约定：
      - base_url 已经带 /v1（默认如此）→ 直接拼 /models
      - 404 时多半是地址少了 /v1，错误信息里给提示而不是静默失败
      - 不少本地推理服务根本不实现 /models：返回 ok=False + 原因，
        前端仍允许手输模型名（加载失败不阻断任何操作）
    只返回 id 列表并排序去重，服务端不留存任何东西。
    """
    base_url = (cfg or {}).get("base_url") or DEFAULTS["base_url"]
    api_key = (cfg or {}).get("api_key") or "not-needed"
    url = base_url.rstrip("/") + "/models"
    import json as _json
    import urllib.error
    import urllib.request
    try:
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {api_key}"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = _json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"ok": False, "models": [],
                    "error": "服务没有 /models 端点（404）。若地址未含 /v1 请补上；否则只能手输模型名"}
        # 上游带 JSON 错误体（如 {"error":{"message":"missing or wrong API key"}}）：
        # 把原因原样带给用户，只报 "HTTP 401" 让人分不清是 key 错了还是访问口令错了。
        try:
            detail = _json.loads(e.read().decode("utf-8", "replace"))
            if isinstance(detail, dict):
                err = detail.get("error")
                msg = (err.get("message") if isinstance(err, dict) else err) or detail.get("detail") or ""
            else:
                msg = str(detail)
        except Exception:
            msg = ""
        msg = str(msg).strip()[:160]
        hint = "。该服务要求有效的 API Key：在 API Key 框填入后重新获取（仍可直接手输模型名）" \
            if e.code in (401, 403) else ""
        return {"ok": False, "models": [],
                "error": f"HTTP {e.code}{': ' + msg if msg else ''}{hint}"}
    except Exception as e:
        return {"ok": False, "models": [], "error": f"{type(e).__name__}: {e}"}
    items = data.get("data") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return {"ok": False, "models": [], "error": "响应不是预期的 data: [] 格式"}
    ids = set()
    for m in items:
        mid = m.get("id") if isinstance(m, dict) else m
        if mid:
            ids.add(str(mid))
    return {"ok": True, "models": sorted(ids), "count": len(ids)}


def test_llm_connection(cfg: dict) -> dict:
    """用给定配置发一次最小补全，验证连通性。返回 {ok, model, latency_ms, error?}。"""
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
        client = OpenAI(api_key=api_key, base_url=base_url,
                        timeout=min(timeout, 30.0), max_retries=0)
        client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": "ping"}],
            max_tokens=1,
        )
        return {"ok": True, "model": model,
                "latency_ms": int((time.monotonic() - t0) * 1000)}
    except Exception as e:
        text = f"{type(e).__name__}: {e}"
        # 内网地址/服务细节直接回显给同机用户是有用的；这里不做脱敏
        return {"ok": False, "error": text}
