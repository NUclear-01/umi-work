"""应用层路径常量（宿主、chat、前端静态目录、数据根目录）。"""

from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
HOST_DIR = PROJECT_ROOT / "host"
CHAT_DIR = PROJECT_ROOT / "chat"
TASK_PKG_ROOT = PROJECT_ROOT / "task"
FRAMEWORK_DIR = TASK_PKG_ROOT / "framework"
TASKS_DIR = TASK_PKG_ROOT / "tasks"

STATIC_DIR = HOST_DIR / "static"
SETTINGS_FILE = HOST_DIR / "settings.json"
SETTINGS_LOCAL_FILE = HOST_DIR / "settings.local.json"
AGENT_TOKENS_FILE = HOST_DIR / "agent_tokens.json"

DATA_DIR = PROJECT_ROOT / "data"
CHAT_SESSIONS_DIR = DATA_DIR / "chat_sessions"
TASK_SESSIONS_DIR = DATA_DIR / "task_sessions"
LEGACY_USER_DIR = DATA_DIR / "user_history"


def ensure_session_roots() -> None:
    CHAT_SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    TASK_SESSIONS_DIR.mkdir(parents=True, exist_ok=True)


def safe_rel_path(rel: str) -> str:
    raw = str(rel or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or (len(raw) > 1 and raw[1] == ":"):
        raise ValueError(f"需要相对路径，收到：{rel!r}")
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ValueError(f"相对路径不许含 ..：{rel!r}")
    return "/".join(parts)


def resolve_under(base: Path | str, rel: str) -> Path:
    root = Path(base).resolve()
    target = (root / safe_rel_path(rel)).resolve()
    if target != root and root not in target.parents:
        raise ValueError(f"路径越界：{rel!r}")
    return target


def inside_task_package(task_id: str, rel: str) -> Path:
    import re
    tid = str(task_id or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", tid):
        raise ValueError(f"非法任务 id：{task_id!r}")
    pkg_root = (TASKS_DIR / tid).resolve()
    if not pkg_root.is_dir():
        raise FileNotFoundError(f"任务包不存在：{task_id}")
    return resolve_under(pkg_root, rel)
