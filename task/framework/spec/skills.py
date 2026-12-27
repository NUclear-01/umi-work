# -*- coding: utf-8 -*-
"""技能手册（`*.md`）解析：只搜本步骤 `skill/` 目录、显式路径引用与显式注入的额外目录。

不引用任何应用层目录；应用层若确需追加公共手册目录，可通过 `Ports.extra_skill_dirs`
显式传入（排在最后，任务本步骤自己的手册优先）。
"""

from __future__ import annotations

from pathlib import Path

from .model import SkillNotFound

__all__ = ["skill_path", "load_skill_text", "skills_block", "clear_cache",
           "candidates", "SKILL_TOOL_NAME"]

SKILL_TOOL_NAME = "load_skill"

_CACHE: dict = {}          # str(path) -> ((mtime_ns, size), text)


def _as_path(entry, base_dir="") -> Path | None:
    s = str(entry or "")
    if not s or not ("/" in s or "\\" in s or s.endswith((".md", ".txt"))):
        return None
    p = Path(s)
    return p if p.is_absolute() else Path(base_dir or ".") / p


def candidates(name: str, task_dir=None, base_dir="", *, extra_dirs=(), step_dir=None) -> list:
    """该技能的全部候选路径（按优先级）：直接文件路径，或各 `skill/` 目录下的 `<name>.md`。"""
    direct = _as_path(name, base_dir)
    if direct is not None:
        return [direct]
    base = str(name or "").strip()
    if not base:
        return []
    if base.endswith(".md"):
        base = base[:-3]
    file = f"{base}.md"
    dirs = []
    for d in (Path(step_dir) / "skill" if step_dir else None,
              Path(task_dir) / "skill" if task_dir else None):
        if d is None:
            continue
        rp = d.resolve()
        if rp not in [x.resolve() for x in dirs]:
            dirs.append(d)
    for d in (extra_dirs or ()):
        dirs.append(Path(d))
    return [d / file for d in dirs]


def skill_path(name: str, task_dir=None, base_dir="", *, extra_dirs=(), step_dir=None) -> Path:
    cands = candidates(name, task_dir, base_dir, extra_dirs=extra_dirs, step_dir=step_dir)
    for p in cands:
        if p.is_file():
            return p
    searched = [str(p) for p in cands]
    raise SkillNotFound(
        f"找不到技能 {name!r}。搜过：\n    " + ("\n    ".join(searched) or "（无候选目录）")
        + "\n（把技能手册放到本步骤文件夹的 skill/*.md 下，或直接写相对文件路径）")


def load_skill_text(name: str, task_dir=None, base_dir="", *, extra_dirs=(), step_dir=None) -> str:
    p = skill_path(name, task_dir, base_dir, extra_dirs=extra_dirs, step_dir=step_dir)
    try:
        st = p.stat()
        stamp = (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        raise SkillNotFound(f"技能文件读不到：{p}")
    key = str(p.resolve())
    hit = _CACHE.get(key)
    if hit and hit[0] == stamp:
        return hit[1]
    try:
        text = p.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as e:
        raise SkillNotFound(f"技能文件不是 UTF-8：{p}（{e}）")
    _CACHE[key] = (stamp, text)
    return text


def skills_block(names, task_dir=None, base_dir="", *, extra_dirs=(), step_dir=None) -> tuple:
    """把若干技能拼成提示词段落，返回 `(block, loaded_names)`。"""
    names = [str(n).strip() for n in (names or []) if str(n).strip()]
    if not names:
        return "", []
    first = names[0]
    text = load_skill_text(first, task_dir, base_dir, extra_dirs=extra_dirs, step_dir=step_dir)
    head = (f"\n\n## 技能手册：{first}\n"
            f"（这份手册是这一步的领域口径，与代码同源；有疑问先查它，不要猜实现）\n\n")
    if len(names) > 1:
        others = "、".join(names[1:])
        head += (f"另有手册可按需加载：{others}。"
                 f"需要时调用 {SKILL_TOOL_NAME}(name) 读取，不要凭印象编。\n")
    return head + text, [first]


def clear_cache() -> None:
    _CACHE.clear()
