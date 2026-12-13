# -*- coding: utf-8 -*-
"""工具链 Python 的单一真值：设置界面 → settings.json → 环境变量 → 服务自身解释器。

调用点（"用哪个解释器"只有这一个答案，且必须可见）：
    · `tasks/<任务>/runtime/worker.py`：常驻校核子进程用哪个解释器起
    · `tasks/<任务>/flow/<步骤>/step.py`：命令行面板里显示的 cmdline 就是它
    · 设置界面用的 `state() / candidates() / probe()`（server.py 还没有对应路由，见 docs/11 §13）

优先级：**settings.json（界面里存的）> 环境变量 CADAGENT_PYTHON > 服务自身解释器**，
与 LLM 配置那套一致。理由：用户在设置界面里选完就该生效；要是被一个看不见的环境变量
顶掉，"我明明选了 occ 槽"就永远解释不清。环境变量留给不带界面跑（CI、脚本）的场景。

规矩：绝对路径只进 `settings.json`，**永远不许写进代码** —— 否则换一台机器只剩
"找不到解释器"，而且界面上看不出实际用的是哪个。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from framework import config
from framework.paths import PROJECT_ROOT

# 解释器槽位。**默认那一个**是历史名字，也是 CAD 工具链：settings.json 的 `python_occ`
# + 环境变量 `CADAGENT_PYTHON`。别的工具链用**具名槽位**：
#
#     settings.json   {"pythons": {"点云": "…/python.exe"},
#                      "python_packages": {"点云": ["open3d"]}}
#     环境变量         CADAGENT_PYTHON_点云 / CADAGENT_PYTHON_<名字大写>
#
# 为什么要有具名槽位：以前全局只有一个槽位，第二个任务要另一套环境时只能把绝对路径
# 硬写进步骤里 —— 那正是本模块开头禁止的写法（换机器就漂，而且没人知道它是谁的）。
ENV_VAR = "CADAGENT_PYTHON"
KEY = "python_occ"
PYTHONS_KEY = "pythons"
PACKAGES_KEY = "python_packages"
CAD_SLOT = "occ"               # 默认槽位（历史键 python_occ 就是它）

SRC_SETTINGS = "设置界面（settings.json）"
SRC_OWN = "服务自身解释器"
# 环境变量的名字按槽位现算（`env_var_for`），所以这里不存"那个"环境变量文案。

# 工具链真要用到的包：缺一个，生成链就会在几十分钟后以 ImportError 收场。
# (展示名, 探测用的 import 路径, site-packages 里的目录名)
REQUIRED = (
    ("pythonocc", "OCC.Core.IGESControl", "OCC"),
    ("ezdxf", "ezdxf", "ezdxf"),
    ("shapely", "shapely", "shapely"),
    ("rtree", "rtree", "rtree"),
    ("numpy", "numpy", "numpy"),
)

_PROBE_SRC = (
    "import json,sys\n"
    "out={'version':sys.version.split()[0],'python':sys.executable,'packages':{}}\n"
    "mods=%r\n"
    "for name,mod in mods:\n"
    "    v=None\n"
    "    try:\n"
    "        m=__import__(mod,fromlist=['x'])\n"
    "        v=getattr(m,'__version__',None)\n"
    "        if v is None:\n"
    "            from importlib import metadata\n"
    "            v=metadata.version(name)\n"
    "    except Exception:\n"
    "        v=None\n"
    "    out['packages'][name]=v\n"
    "print(json.dumps(out,ensure_ascii=False))\n"
)


# ---------------------------------------------------------------- 读写 settings.json
def _read_settings() -> dict:
    """生效配置 = 模板 ⊕ 本机覆盖（见 framework/config.py）。

    模板里只有占位值，真地址与真路径在本机覆盖里 —— 所以这一层必须走合并口径，
    直接读模板文件会拿到"空地址"，解释器解析会落空。
    """
    return config.merged()


def env_var_for(name: str = "") -> str:
    """槽位对应的环境变量名：默认槽 = `CADAGENT_PYTHON`，具名 = `CADAGENT_PYTHON_<名字>`。

    槽位名建议用 ASCII。非 ASCII 的名字不能直接被环境变量规则吃掉 —— 两个中文槽位
    若都退化成同一个空后缀，就会共用一个变量（更糟的是撞上默认槽）。所以退化成**稳定
    摘要**后缀：`hashlib` 而不是 `hash()`，后者每个进程的种子不同，设变量与读变量的
    是两个进程，用它会永远对不上。
    """
    slot = str(name or "").strip()
    if not slot or slot == CAD_SLOT:
        return ENV_VAR
    tail = re.sub(r"[^0-9A-Za-z]+", "_", slot).strip("_").upper()
    if not tail:
        tail = "S" + hashlib.md5(slot.encode("utf-8")).hexdigest()[:8].upper()
    return f"{ENV_VAR}_{tail}"


def slots() -> dict:
    """配置里所有解释器槽位 `{名字: 路径}`（历史的单键 `python_occ` 就是槽位 `occ`）。"""
    data = _read_settings()
    out: dict[str, str] = {}
    named = data.get(PYTHONS_KEY)
    if isinstance(named, dict):
        for key, val in named.items():
            s = str(val or "").strip()
            if s:
                out[str(key).strip()] = s
    legacy = str(data.get(KEY) or "").strip()
    if legacy:
        out.setdefault(CAD_SLOT, legacy)
    return out


def required_for(name: str = "") -> tuple:
    """这一槽位**该有哪些包**：默认槽（CAD 工具链）用 `REQUIRED`；具名槽只认
    settings.json 的 `python_packages: {槽位: [包名…]}`，没写就等于"没有要求"。

    为什么要分开：以前对任何解释器都拿 CAD 那五个包去判，非 CAD 任务每次探测都收到五条
    对它毫无意义的"缺包"警告 —— 这种警告看多了，真缺的那条也就没人看了。
    """
    slot = str(name or "").strip() or CAD_SLOT
    if slot == CAD_SLOT:
        return REQUIRED
    table = _read_settings().get(PACKAGES_KEY)
    want = table.get(slot) if isinstance(table, dict) else None
    out = []
    for item in (want or []):
        if isinstance(item, dict):
            pkg = str(item.get("name") or "").strip()
            imp = str(item.get("import") or pkg).strip()
        else:
            pkg = str(item or "").strip()
            imp = pkg
        if pkg:
            out.append((pkg, imp or pkg, (imp or pkg).split(".")[0]))
    return tuple(out)


def saved_path(name: str = "") -> str:
    """界面里存的某个槽位解释器路径（未配置 = 空串）。"""
    return slots().get(str(name or "").strip() or CAD_SLOT, "")


def save_path(path: str, name: str = "") -> str:
    """把某个槽位写进 settings.json（空串 = 删掉这一条，退回服务自身解释器）。

    只碰这一条：文件里 llm / multi_llm / memory 那些段原样保留。默认槽仍写历史的
    `python_occ` 键 —— 别动别人机器上正在用的配置。
    """
    slot = str(name or "").strip() or CAD_SLOT
    path = str(path or "").strip()
    # 写**本机覆盖**而不是模板：模板要进版本库，在那里写绝对路径等于把
    # "别人机器上的路径"公开出去。模板里没有 `python_occ` 这一条，所以"删掉"
    # 是真的退回服务自身解释器，而不是复活模板里的占位值。
    if slot == CAD_SLOT:
        config.write_section(KEY, path or None)
    else:
        named = config.read_section(PYTHONS_KEY)
        if path:
            named[slot] = path
        else:
            named.pop(slot, None)
        config.write_section(PYTHONS_KEY, named or None)
    return path


# ---------------------------------------------------------------- 校验与解析
def looks_like_python(path) -> bool:
    p = Path(str(path or ""))
    if not str(p.name):
        return False
    if os.name == "nt":
        return p.suffix.lower() == ".exe" and p.name.lower().startswith("python")
    return p.name.startswith(("python", "python3"))


def validate_executable(path) -> Path:
    """路径必须真存在、真是 python 可执行文件；否则报人话。"""
    raw = str(path or "").strip().strip('"')
    if not raw:
        raise ValueError("路径是空的")
    p = Path(raw)
    if not p.is_file():
        raise ValueError(f"{raw} 不存在（是不是别人机器上的路径？换机器就会漂掉）")
    if not looks_like_python(p):
        raise ValueError(f"{p.name} 不是 python 可执行文件（只接受 python.exe / python3.exe）")
    return p


def own_python() -> str:
    return sys.executable


def resolve(name: str = "") -> dict:
    """这一轮工具链到底会用哪个解释器，以及为什么用它。

    存了但文件不在：**不静默退回**，把 warning 带出来——这正是 settings.json 里
    留着别人机器路径（C:\\Users\\<别人>\\...）时最难查的那种故障。
    """
    slot = str(name or "").strip() or CAD_SLOT
    env = str(os.environ.get(env_var_for(slot)) or "").strip()
    saved = saved_path(slot)
    notes = []
    # 环境变量名按槽位说：具名槽报成 `CADAGENT_PYTHON` 会让人去查别人的配置。
    src_env = f"环境变量 {env_var_for(slot)}"
    for src, cand in ((SRC_SETTINGS, saved), (src_env, env)):
        if not cand:
            continue
        if Path(cand).is_file():
            return {"path": cand, "source": src, "warning": "", "env_var": env, "saved": saved, "slot": slot}
        notes.append(f"{src} 指向 {cand}，但这个文件在本机不存在，已跳过")
    if notes:
        return {"path": own_python(), "source": SRC_OWN, "warning": "；".join(notes),
                "env_var": env, "saved": saved, "slot": slot}
    return {"path": own_python(), "source": SRC_OWN, "warning": "", "env_var": env, "saved": saved, "slot": slot}


def tool_python(name: str = "") -> str:
    """某个槽位的工具链解释器路径（只关心路径用它；要连带警告一起看用 `resolve(name)`）。

    `name` 留空 = 默认槽位（CAD 那条链）。第二个工具链环境写进 settings.json 的
    `pythons: {名字: 路径}`，任务侧 `tool_python("名字")` 就能拿到 —— 不必把绝对路径
    硬写进步骤里（换机器就漂，而且没人知道它是谁的）。
    """
    return resolve(name)["path"]


def cad_python() -> str:
    """这一次 CAD 用哪个解释器 —— `tool_python()` 的历史别名（默认槽位就是它）。"""
    return resolve()["path"]


# ---------------------------------------------------------------- 候选环境探测
def _conda_env_roots() -> list[Path]:
    roots: list[Path] = []
    seen: set[str] = set()

    def add(p):
        try:
            p = Path(p)
        except Exception:
            return
        if not p.is_dir():
            return
        key = str(p).lower()
        if key not in seen:
            seen.add(key)
            roots.append(p)

    # 服务自己就在某个 conda env 里时，兄弟目录就是候选环境（最可靠的一条）
    pref = Path(sys.prefix)
    if pref.parent.name.lower() == "envs":
        add(pref.parent)
    home = Path(os.path.expanduser("~"))
    program_data = os.environ.get("ProgramData") or r"C:\ProgramData"
    for base in (home / "AppData" / "Local", home, Path(program_data)):
        for name in ("miniconda3", "anaconda3", "miniforge3", "micromamba"):
            add(base / name)
    return roots


def _site_packages(env_dir: Path) -> Path | None:
    cand = [env_dir / "Lib" / "site-packages"]           # Windows（含 conda on Windows）
    lib = env_dir / "lib"
    if lib.is_dir():
        try:
            cand += [d / "site-packages" for d in lib.iterdir() if d.is_dir()]
        except OSError:
            pass
    for c in cand:
        if c.is_dir():
            return c
    return None


def _installed(sp: Path | None, dirname: str) -> bool:
    """不起进程判包在不在：site-packages 里有对应目录或 dist-info 就算。

    这是列表用的**粗判**；真要确认版本、真要看 import 得不得，用 probe()。
    """
    if sp is None:
        return False
    try:
        if (sp / dirname).is_dir() or (sp / (dirname + ".py")).is_file():
            return True
        return next(sp.glob(dirname + "-*.dist-info"), None) is not None
    except OSError:
        return False


def _exe_in(env_dir: Path) -> Path | None:
    for name in ("python.exe", "Scripts/python.exe", "bin/python3", "bin/python"):
        p = env_dir / name
        if p.is_file():
            return p
    return None


def candidates() -> list[dict]:
    """本机候选解释器（含服务自身）。只摸目录，不起进程，界面要点开就出来。"""
    out: list[dict] = []
    seen: set[str] = set()
    own = str(Path(sys.executable).resolve()).lower()

    def add(py: Path, label: str, kind: str):
        try:
            rp = str(py.resolve())
        except OSError:
            return
        if rp.lower() in seen:
            return
        seen.add(rp.lower())
        env_dir = py.parent
        sp = _site_packages(env_dir)
        pkgs = {disp: _installed(sp, dirname) for disp, _imp, dirname in REQUIRED}
        out.append({"path": rp, "label": label, "kind": kind,
                    "packages": pkgs, "complete": all(pkgs.values()),
                    "own": rp.lower() == own})

    add(Path(sys.executable), f"{Path(sys.prefix).name}（服务自身）", "own")
    for root in _conda_env_roots():
        envs = root / "envs"
        if envs.is_dir():
            try:
                for d in sorted(envs.iterdir()):
                    if not d.is_dir():
                        continue
                    py = _exe_in(d)
                    if py:
                        add(py, d.name, "conda")
            except OSError:
                pass
        else:
            py = _exe_in(root)                    # 根目录本身可能就是个环境
            if py:
                add(py, root.name, "conda")
    for name in (".venv", "venv", "env"):         # 项目里的 venv
        py = _exe_in(PROJECT_ROOT / name)
        if py:
            add(py, f"{PROJECT_ROOT.name}/{name}", "venv")
    saved = saved_path()
    if saved and str(Path(saved)).lower() not in seen:
        add(Path(saved), f"{Path(saved).parent.name}（settings.json 里存的）", "saved")
    return out


def probe(path, timeout: int = 40, name: str = "") -> dict:
    """真起一次进程：报版本与每个包能不能 import。慢（OCC 要几秒），只给"测试"按钮用。"""
    p = validate_executable(path)
    mods = [(disp, imp) for disp, imp, _dir in (required_for(name) or REQUIRED)]
    try:
        r = subprocess.run([str(p), "-X", "utf8", "-c", _PROBE_SRC % (mods,)],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "path": str(p),
                "error": f"{timeout} 秒内没回应（解释器被杀软拦了，或这台机器的盘在睡）"}
    except OSError as e:
        return {"ok": False, "path": str(p), "error": f"起不来：{type(e).__name__}: {e}"}
    if r.returncode != 0:
        tail = ((r.stderr or r.stdout or "").strip().splitlines() or [""])[-1]
        return {"ok": False, "path": str(p),
                "error": f"退出码 {r.returncode}：{tail[:200]}"}
    try:
        info = json.loads((r.stdout or "").strip().splitlines()[-1])
    except Exception:
        return {"ok": False, "path": str(p),
                "error": f"版本信息读不出：{(r.stdout or '').strip()[:200]}"}
    missing = [name for name, ver in (info.get("packages") or {}).items() if not ver]
    info.update({"ok": True, "path": str(p), "missing": missing,
                 "required": [d for d, _i, _x in (required_for(name) or REQUIRED)]})
    return info


def state(name: str = "") -> dict:
    """给设置界面的一次性快照（`name` = 看哪个槽位；留空看默认槽）。"""
    eff = resolve(name)
    req = required_for(name) or REQUIRED
    return {"effective": eff, "own": own_python(), "key": KEY, "slot": eff["slot"],
            "env_var": env_var_for(name), "slots": slots(),
            "required": [d for d, _i, _x in req],
            "candidates": candidates()}
