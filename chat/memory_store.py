# memory_store.py — UMI Work 长期记忆（跨会话向量记忆）
#
# 通用 RAG 记忆机制：LanceDB 存"文档行"（id/text/vector/元数据），
# 写入前用外部 embedding 服务向量化，检索用余弦相似度（默认 topN=4；
# 阈值必须按本地模型重新标定，见下）。另提供 delete 动作。
#
# 设计约束（对齐本项目红线）：
#   - 本模块 import 时零副作用、零网络、不强制依赖 lance（懒加载），
#     缺依赖或 embedding 服务离线时，所有公开函数返回人话字符串，绝不抛异常打断对话轮次。
#   - 公开函数返回值必须是 str（工具返回值要能序列化，见 README 红线 10）。
#   - embedding 走 httpx.Client(trust_env=False)，不吃系统代理（对齐 action_agent 口径）。
import os
import time
import uuid
import math
from pathlib import Path

import httpx

BASE_DIR = Path(__file__).parent
MEMORY_DIR = BASE_DIR / "memory_store"

# embedding 端点（LM Studio 按需服务；env 可覆盖，settings.json 暂不接入以保持模块自治）
EMBED_BASE_URL = os.environ.get("MEMORY_EMBED_BASE_URL", "http://127.0.0.1:1234/v1")
EMBED_MODEL = os.environ.get("MEMORY_EMBED_MODEL", "text-embedding-embeding")
EMBED_API_KEY = os.environ.get("MEMORY_EMBED_API_KEY", "lm-studio")
EMBED_TIMEOUT = float(os.environ.get("MEMORY_EMBED_TIMEOUT", "120"))

# 检索参数：TOP_N 是常见 RAG 默认值；THRESHOLD **不能**照抄英文场景的 0.25。
#
# 本项目的 embedding 模型（`text-embedding-qwen3-embedding-4b`，2560 维中文向量）
# 上，任意两段中文的余弦普遍落在 0.26–0.48，相关/无关大致是：
#   "工号"        × "我的工号是 A0013283。"            → 0.75
#   "工号"        × "我的猫叫年糕"                     → 0.40   ← 完全无关
#   "我猫叫什么名字" × "TSSD 是…"                      → 0.27   ← 完全无关
# 0.25 这个阈值是给英文短句场景定的，在这个模型上等于全量放行：表里只要攒够
# 三四条，memory_search 每次都把全部内容倒给模型，模型自己要去猜哪条有用 ——
# 表现就是"记忆失灵"（答含糊、把不相干的事当用户说过的）。
# 相关 ≥0.75、无关 ≤0.48，取 0.60 把噪声切干净；换了 embedding 模型要重新标定。
TOP_N = int(os.environ.get("MEMORY_TOP_N", "4"))
THRESHOLD = float(os.environ.get("MEMORY_THRESHOLD", "0.60"))
# 删除判定：与待删内容余弦相似度 ≥ 此值才动手（防误删）
DELETE_THRESHOLD = float(os.environ.get("MEMORY_DELETE_THRESHOLD", "0.90"))

_lance = None


class MemoryUnavailable(RuntimeError):
    """依赖缺失或 embedding 服务不可用（内部用；公开函数会捕获它并转成人话）。"""


def _user():
    """会话归属用户（与 server 的 CAD_AGENT_USER 同一口径），决定记忆表隔离。"""
    return os.environ.get("CAD_AGENT_USER", "default")


def _import_failure(mod: str, e: BaseException) -> MemoryUnavailable:
    """把 import 失败翻成人话：**没装**和**装了但原生库加载不起来**是两回事。

    同一个 site-packages 里叠了多个版本的 Arrow C++ 时（`lib.pyd` / `pyarrow/arrow.dll` /
    conda 的 `Library\\bin\\arrow.dll` 各写各的版本号），`pyarrow.lib` 会绑到对不上号的
    arrow.dll → `DLL load failed while importing lib`；而 `lance/__init__.py` 头一行就
    import pyarrow，于是整条链以 ImportError 收场。
    把所有 ImportError 都当成"没装"会让人去 `pip install pylance`，装完还是那句。
    所以这里按异常类型分开给话。
    """
    pip_name = {"lance": "pylance"}.get(mod, mod)
    if isinstance(e, ModuleNotFoundError):
        return MemoryUnavailable(f"{pip_name} 未安装（pip install {pip_name}）")
    return MemoryUnavailable(
        f"{pip_name} 已安装，但 `import {mod}` 起不来：{type(e).__name__}: {e}。"
        "这不是没装——多半是 pyarrow 的原生库叠了多个版本（pip 装过一份、conda 又装过一份），"
        "lib.pyd 与 arrow.dll 不是同一版本。修法：用**跑服务的那个解释器**重装自洽的一份，"
        '例如 python -m pip install --force-reinstall --no-deps --no-cache-dir "pyarrow==<版本>"')


def _require_lance():
    global _lance
    if _lance is None:
        try:
            import lance as _mod
        except ImportError as e:
            raise _import_failure("lance", e) from e
        _lance = _mod
    return _lance


def _table_path():
    MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    return str(MEMORY_DIR / f"{_user()}.lance")


def _open_table():
    """打开（首次则创建）当前用户的记忆表。列：id/text/vector/created_at。"""
    lance_mod = _require_lance()
    try:
        import pyarrow as pa                  # pyarrow 单独坏（arrow.dll 版本错位）也要说清
    except ImportError as e:
        raise _import_failure("pyarrow", e) from e
    path = _table_path()
    if not Path(path).exists():
        empty = pa.table({
            "id": pa.array([], type=pa.string()),
            "text": pa.array([], type=pa.string()),
            "vector": pa.array([], type=pa.list_(pa.float32())),
            "created_at": pa.array([], type=pa.float64()),
        })
        lance_mod.write_dataset(empty, path)
    return lance_mod.dataset(path)


def _embed_cfg():
    """当前生效的 embedding 配置：settings.json（设置界面「长期记忆」页签）> 环境变量 > 内置默认。
    每次调用现读（文件很小），设置界面保存后立即生效，无需重启。"""
    try:
        from host import llm_config
        cfg = llm_config.get_memory_config()
        return (cfg.get("base_url") or EMBED_BASE_URL,
                cfg.get("model") or EMBED_MODEL,
                cfg.get("api_key") or EMBED_API_KEY)
    except Exception:
        return EMBED_BASE_URL, EMBED_MODEL, EMBED_API_KEY


def _embed(texts):
    """批量向量化（OpenAI 兼容 /v1/embeddings 端点，默认 LM Studio）。失败抛 MemoryUnavailable。"""
    if not texts:
        return []
    base_url, model, api_key = _embed_cfg()
    try:
        with httpx.Client(trust_env=False, timeout=EMBED_TIMEOUT) as client:
            r = client.post(
                f"{base_url.rstrip('/')}/embeddings",
                headers={"Authorization": f"Bearer {api_key}"},
                json={"model": model, "input": texts},
            )
            r.raise_for_status()
            data = r.json()["data"]
        data.sort(key=lambda d: d.get("index", 0))
        return [list(d["embedding"]) for d in data]
    except Exception as e:
        raise MemoryUnavailable(f"嵌入服务不可用（{base_url} / {model}）: {e}") from e


def _cosine(a, b):
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    return dot / (na * nb) if na and nb else 0.0


def _table_rows(ds):
    return ds.to_table().to_pylist()


def _table_add(ds, rows):
    """向记忆表追加行。真实实现：write_dataset(mode='append')——lance 14 已移除 ds.add()。
    写入后数据集升到新版本，调用方须重新 _open_table() 才能看到新行（各公开函数本就各自重开）。"""
    lance_mod = _require_lance()
    import pyarrow as pa
    lance_mod.write_dataset(
        pa.table({
            "id": pa.array([r["id"] for r in rows]),
            "text": pa.array([r["text"] for r in rows]),
            "vector": pa.array([r["vector"] for r in rows], type=pa.list_(pa.float32())),
            "created_at": pa.array([r["created_at"] for r in rows]),
        }),
        _table_path(), mode="append",
    )


# ════════════════ 公开接口（返回 str / list[str]，永不抛异常） ════════════════

def store(text: str) -> str:
    """把一段信息存入长期记忆。用户明确要求"记住/保存"时调用。"""
    text = (text or "").strip()
    if not text:
        return "没有可保存的内容。"
    try:
        (vec,) = _embed([text])
        ds = _open_table()
        row_id = str(uuid.uuid4())
        _table_add(ds, [{"id": row_id, "text": text, "vector": vec, "created_at": time.time()}])
        preview = text if len(text) <= 60 else text[:60] + "…"
        return f"已存入长期记忆：{preview}"
    except MemoryUnavailable as e:
        return f"长期记忆暂不可用：{e}"
    except Exception as e:
        return f"存入记忆失败：{e}"


def _search_detail(query: str, top_n: int = None, threshold: float = None) -> tuple:
    """检索的真实结果：(命中列表, 失败原因)。

    为什么要有第二个返回值：search_hits 为了"绝不打断对话轮次"把异常吞成 []，
    于是**表是空的**、**embedding 服务挂了**、**表文件被换了（CAD_AGENT_USER 变了）**
    这三种完全不同的状况，回给用户的是同一句"没有找到相关的长期记忆"——
    现场根本分不清是"从没记过"还是"记忆坏了"。这里把原因透出来，供 search() 说人话。
    仍遵守公开函数不抛异常的红线：失败一律折成 (空列表, 原因字符串)。
    """
    query = (query or "").strip()
    if not query:
        return [], "empty-query"
    try:
        (qvec,) = _embed([query])
    except MemoryUnavailable:
        return [], "embed-unavailable"
    try:
        rows = _table_rows(_open_table())
    except MemoryUnavailable:
        return [], "store-unavailable"
    except Exception:
        return [], "store-error"
    if not rows:
        return [], "no-rows"
    scored = sorted(
        ((_cosine(qvec, r.get("vector") or []), r) for r in rows),
        key=lambda x: -x[0],
    )
    limit = top_n if top_n is not None else TOP_N
    floor = threshold if threshold is not None else THRESHOLD
    return [r["text"] for sim, r in scored[:limit] if sim >= floor], ""


def search_hits(query: str, top_n: int = None, threshold: float = None) -> list:
    """检索命中列表（内部用：自动召回注入）。永不抛异常，失败返回 []。"""
    return _search_detail(query, top_n=top_n, threshold=threshold)[0]


def search(query: str, top_n: int = None, threshold: float = None) -> str:
    """检索长期记忆（工具用，返回人话）。"""
    hits, reason = _search_detail(query, top_n=top_n, threshold=threshold)
    if hits:
        return "\n".join(f"- {h}" for h in hits)
    # 没命中要分清是"真没有"还是"记忆读不了"——否则用户和模型都会以为记忆丢了
    if reason == "embed-unavailable":
        return "没有找到相关的长期记忆。（注意：向量化服务当前不可用，这次检索没能真正执行，不代表没有相关记忆。）"
    if reason == "store-unavailable":
        return "没有找到相关的长期记忆。（注意：记忆库当前打不开，可能是依赖缺失或数据目录被占用，不代表没有相关记忆。）"
    if reason == "store-error":
        return "没有找到相关的长期记忆。（注意：读取记忆库时出错，这次检索没能真正执行。）"
    return "没有找到相关的长期记忆。"


def delete(text: str, threshold: float = None) -> str:
    """删除与给定内容最接近的一条记忆（相似度 ≥ DELETE_THRESHOLD 才动手）。"""
    text = (text or "").strip()
    if not text:
        return "没有可删除的内容描述。"
    try:
        (qvec,) = _embed([text])
        ds = _open_table()
        rows = _table_rows(ds)
        if not rows:
            return "长期记忆是空的，没有可删除的内容。"
        best_sim, best_row = max(
            ((_cosine(qvec, r.get("vector") or []), r) for r in rows),
            key=lambda x: x[0],
        )
        floor = threshold if threshold is not None else DELETE_THRESHOLD
        if best_sim < floor:
            return f"没有找到足够接近的记忆（最高相似度 {best_sim:.2f} < {floor}），未删除任何内容。"
        ds.delete(f'id = "{best_row["id"]}"')
        preview = best_row["text"]
        preview = preview if len(preview) <= 60 else preview[:60] + "…"
        return f"已删除记忆：{preview}"
    except MemoryUnavailable as e:
        return f"长期记忆暂不可用：{e}"
    except Exception as e:
        return f"删除记忆失败：{e}"


def list_memories() -> str:
    """列出当前用户的全部记忆（编号 + 时间 + 内容）。"""
    try:
        rows = _table_rows(_open_table())
    except MemoryUnavailable as e:
        return f"长期记忆暂不可用：{e}"
    except Exception as e:
        return f"读取记忆失败：{e}"
    if not rows:
        return "长期记忆是空的。"
    rows.sort(key=lambda r: r.get("created_at", 0))
    lines = []
    for i, r in enumerate(rows, 1):
        ts = time.strftime("%Y-%m-%d %H:%M", time.localtime(r.get("created_at", 0)))
        t = r["text"]
        t = t if len(t) <= 80 else t[:80] + "…"
        lines.append(f"{i}. [{ts}] {t}")
    return "\n".join(lines)
