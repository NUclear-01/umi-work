# framework/kernel/skills.py
"""技能（skill）解析：把 `*.md` 手册按需读进模型提示词。

"技能"不能只是任务卡上的一行装饰：真正读手册必须是框架能力，否则每个任务都要
自己手写一遍 `load_skill()`，各任务读法还不一样。规格：

    搜索顺序：<任务包>/skill/<name>.md  →  <仓库根>/skills/<name>.md
    （任务私有技能优先：同名时任务自己的手册覆盖全局的 —— 任务目录里那份
      才是跟着这份代码演进的那一份）

读文件失败不静默：抛 `SkillNotFound`，消息里列出**搜过的每一条路径**。
按 (路径, mtime) 缓存，改手册不用重启服务。
"""

from __future__ import annotations

from pathlib import Path

from .spec import SkillNotFound

__all__ = ["skill_path", "load_skill_text", "skills_block", "clear_cache", "SKILL_TOOL_NAME"]

# 技能多于 1 份时，框架会挂这个工具做渐进式披露（模型自己决定什么时候读第二份）
SKILL_TOOL_NAME = "load_skill"

_CACHE: dict = {}          # str(path) -> (mtime, text)
_SEARCHED: list = []


def _root() -> Path:
    """仓库根目录（tasks/ 的上一级）。不 import tasks 包，避免循环依赖。"""
    return Path(__file__).resolve().parents[2]


def _as_path(entry, base_dir="") -> Path | None:
    """技能也可以直接写成文件（"flow/2_decide/skill/manual.md"），相对 base_dir 解析。"""
    s = str(entry or "")
    if not s or not ("/" in s or "\\" in s or s.endswith((".md", ".txt"))):
        return None
    p = Path(s)
    return p if p.is_absolute() else Path(base_dir or ".") / p


def candidates(name: str, task_dir=None, base_dir="") -> list:
    """该技能的全部候选路径（按优先级）。`name` 允许带 .md 后缀。"""
    direct = _as_path(name, base_dir)
    if direct is not None:
        return [direct]
    base = str(name or "").strip()
    if not base:
        return []
    if base.endswith(".md"):
        base = base[:-3]
    file = f"{base}.md"
    out = []
    if task_dir:
        out.append(Path(task_dir) / "skill" / file)
    out.append(_root() / "skills" / file)
    return out


def skill_path(name: str, task_dir=None, base_dir="") -> Path:
    """找到就给绝对路径；找不到抛 SkillNotFound（带全部候选路径）。"""
    global _SEARCHED
    cands = candidates(name, task_dir, base_dir)
    for p in cands:
        if p.is_file():
            return p
    _SEARCHED = [str(p) for p in cands]
    raise SkillNotFound(
        f"找不到技能 {name!r}。搜过：\n    " + "\n    ".join(_SEARCHED)
        + "\n（任务私有技能放 <任务包>/skill/*.md，公共技能放 skills/*.md，"
          "也可以直接写文件路径）")


def load_skill_text(name: str, task_dir=None, base_dir="") -> str:
    """读技能正文（带 mtime 缓存）。"""
    p = skill_path(name, task_dir, base_dir)
    try:
        mtime = p.stat().st_mtime
    except OSError:                          # 刚被删掉：当没找到
        raise SkillNotFound(f"技能文件读不到：{p}")
    key = str(p)
    hit = _CACHE.get(key)
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        text = p.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as e:
        raise SkillNotFound(f"技能文件不是 UTF-8：{p}（{e}）")
    _CACHE[key] = (mtime, text)
    return text


def skills_block(names, task_dir=None, base_dir="") -> tuple:
    """把若干技能拼成提示词段落。

    返回 (block, loaded_names)：
        block        —— 拼好的 markdown 段落（空 = 没有技能）
        loaded_names —— 真的加载进来的技能名（技能多于 1 份时，框架只内联第一份，
                        其余留给 load_skill 工具）
    """
    names = [str(n).strip() for n in (names or []) if str(n).strip()]
    if not names:
        return "", []
    first = names[0]
    text = load_skill_text(first, task_dir, base_dir)
    head = (f"\n\n## 技能手册：{first}\n"
            f"（这份手册是这一步的领域口径，与代码同源；有疑问先查它，不要猜实现）\n\n")
    if len(names) > 1:
        others = "、".join(names[1:])
        head += (f"另有手册可按需加载：{others}。"
                 f"需要时调用 {SKILL_TOOL_NAME}(name) 读取，不要凭印象编。\n")
    return head + text, [first]


def clear_cache() -> None:
    _CACHE.clear()