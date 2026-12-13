"""仓库级目录常量（框架与宿主共用）。

只有这里定义路径；别处不要各自 `Path(__file__).parent.parent` 再算一遍 ——
导入 `tasks/__init__.py` 顺带建目录、把路径常量挂在"任务"名下都是错的职责划分。
"""

from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

OUTPUTS_DIR = PROJECT_ROOT / "outputs"
UPLOADS_DIR = PROJECT_ROOT / "uploads"
USER_HISTORY_DIR = PROJECT_ROOT / "user_history"
STATIC_DIR = PROJECT_ROOT / "static"
SKILLS_DIR = PROJECT_ROOT / "skills"          # 全局技能手册（任务包 skill/ 优先于它）
NOUNS_DIR = PROJECT_ROOT / "nouns"            # 名词表
TASKS_DIR = PROJECT_ROOT / "tasks"            # 任务包的家
SETTINGS_FILE = PROJECT_ROOT / "settings.json"    # 配置**模板**（进版本库：只有说明与占位值）
SETTINGS_LOCAL_FILE = PROJECT_ROOT / "settings.local.json"   # 本机覆盖（不进版本库）

# 运行时产物目录：源码仓库只需要目录本身，不需要里面的东西（见 .gitignore）
for _dir in (OUTPUTS_DIR, UPLOADS_DIR, USER_HISTORY_DIR):
    _dir.mkdir(parents=True, exist_ok=True)

__all__ = ["PROJECT_ROOT", "OUTPUTS_DIR", "UPLOADS_DIR", "USER_HISTORY_DIR",
           "STATIC_DIR", "SKILLS_DIR", "NOUNS_DIR", "TASKS_DIR", "SETTINGS_FILE",
           "SETTINGS_LOCAL_FILE"]
