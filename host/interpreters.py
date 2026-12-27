"""应用层工具链解释器槽位解析与探测（配置来自 settings.json ⊕ settings.local.json）。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from host import config_store as config
from host.paths import PROJECT_ROOT

ENV_VAR = "CADAGENT_PYTHON"
KEY = "python_occ"
PYTHONS_KEY = "pythons"
PACKAGES_KEY = "python_packages"
DEFAULT_SLOT_KEY = "default_python_slot"
CAD_SLOT = "occ"

SRC_SETTINGS = "设置配置（settings.json）"
SRC_OWN = "服务自身解释器"

CAD_REQUIRED = (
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


def default_slot_name() -> str:
    cfg = config.merged()
    s = str(cfg.get(DEFAULT_SLOT_KEY) or cfg.get("default_python") or "").strip()
    if s and Path(s).is_file():
        return s
    return s or CAD_SLOT


def env_var_for(name: str = "") -> str:
    slot = str(name or "").strip()
    if not slot or slot in ("default", CAD_SLOT):
        return ENV_VAR
    tail = re.sub(r"[^0-9A-Za-z]+", "_", slot).strip("_").upper()
    if not tail:
        tail = "S" + hashlib.md5(slot.encode("utf-8")).hexdigest()[:8].upper()
    return f"{ENV_VAR}_{tail}"


def slots() -> dict[str, str]:
    data = config.merged()
    out: dict[str, str] = {}
    named = data.get(PYTHONS_KEY)
    if isinstance(named, dict):
        for key, val in named.items():
            s = str(val or "").strip()
            if s and not str(key).startswith("_"):
                out[str(key).strip()] = s
    legacy = str(data.get(KEY) or "").strip()
    if legacy:
        out.setdefault(CAD_SLOT, legacy)
    direct = str(data.get("default_python") or "").strip()
    if direct and Path(direct).is_file() and direct.lower().endswith(".exe"):
        out.setdefault("default", direct)
    return out


def required_for(name: str = "") -> tuple:
    slot = str(name or "").strip()
    data = config.merged()
    table = data.get(PACKAGES_KEY)
    want = table.get(slot) if isinstance(table, dict) else None
    if want is None and slot in ("", "default", CAD_SLOT):
        return CAD_REQUIRED if slot != "default" or CAD_SLOT in slots() else ()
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
    sl = str(name or "").strip()
    if not sl or sl == "default":
        sl = default_slot_name()
    return slots().get(sl, "")


def save_path(path: str, name: str = "") -> str:
    slot = str(name or "").strip() or default_slot_name()
    path = str(path or "").strip()

    def _upd(cur):
        cur = dict(cur)
        if path:
            cur[slot] = path
        else:
            cur.pop(slot, None)
        return cur or None
    config.update_section(PYTHONS_KEY, _upd)
    if slot == CAD_SLOT and config.local_doc().get(KEY):
        config.write_section(KEY, None)
    return path


def looks_like_python(path) -> bool:
    p = Path(str(path or ""))
    if os.name == "nt":
        return p.suffix.lower() == ".exe" and p.name.lower().startswith("python")
    return p.name.startswith(("python", "python3"))


def validate_executable(path) -> Path:
    raw = str(path or "").strip().strip('"')
    if not raw:
        raise ValueError("路径是空的")
    p = Path(raw)
    if not p.is_file():
        raise ValueError(f"{raw} 不存在（是不是别人机器上的路径？换机器就会漂掉）")
    if not looks_like_python(p):
        raise ValueError(f"{p.name} 不是 python 可执行文件（只接受 python.exe / python3）")
    return p


def own_python() -> str:
    return sys.executable


def resolve(name: str = "") -> dict:
    raw_slot = str(name or "").strip()
    slot = default_slot_name() if raw_slot in ("", "default") else raw_slot
    env = str(os.environ.get(env_var_for(slot)) or "").strip()
    saved = slots().get(slot, "") or (raw_slot if raw_slot == slot and Path(raw_slot).is_file() else "")
    if raw_slot not in ("", "default") and raw_slot not in slots() and raw_slot != CAD_SLOT and Path(raw_slot).is_file():
        saved = raw_slot
    notes = []
    for src, cand in ((f"环境变量 {env_var_for(slot)}", env), (SRC_SETTINGS, saved)):
        if not cand:
            continue
        if Path(cand).is_file():
            return {"path": cand, "source": src, "warning": "", "env_var": env, "saved": saved, "slot": slot}
        notes.append(f"{src} 指向 {cand}，但文件不存在，已跳过")
    if notes and raw_slot not in ("", "default"):
        raise ValueError("；".join(notes))
    if raw_slot not in ("", "default") and not saved and slot not in slots():
        available = "、".join(sorted(slots())) or "无"
        raise ValueError(f"解释器槽位 {raw_slot!r} 未配置（已配置槽位：{available}）")
    return {"path": own_python(), "source": SRC_OWN, "warning": "；".join(notes),
            "env_var": env, "saved": saved, "slot": slot}


def resolve_path(name: str = "") -> str:
    return resolve(name)["path"]


def tool_python(name: str = "") -> str:
    return resolve_path(name)


def _conda_env_roots() -> list[Path]:
    roots: list[Path] = []
    seen: set[str] = set()

    def add(p):
        p = Path(p)
        if p.is_dir() and str(p).lower() not in seen:
            seen.add(str(p).lower())
            roots.append(p)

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
    cand = [env_dir / "Lib" / "site-packages"]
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
    if sp is None:
        return False
    try:
        return (sp / dirname).is_dir() or (sp / (dirname + ".py")).is_file() \
            or next(sp.glob(dirname + "-*.dist-info"), None) is not None
    except OSError:
        return False


def _exe_in(env_dir: Path) -> Path | None:
    for name in ("python.exe", "Scripts/python.exe", "bin/python3", "bin/python"):
        p = env_dir / name
        if p.is_file():
            return p
    return None


def candidates() -> list[dict]:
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
        env_dir = py.parent if py.parent.name != "Scripts" else py.parent.parent
        sp = _site_packages(env_dir)
        pkgs = {disp: _installed(sp, dirname) for disp, _imp, dirname in CAD_REQUIRED}
        out.append({"path": rp, "label": label, "kind": kind, "packages": pkgs,
                    "complete": all(pkgs.values()), "own": rp.lower() == own})

    add(Path(sys.executable), f"{Path(sys.prefix).name}（服务自身）", "own")
    for root in _conda_env_roots():
        envs = root / "envs"
        if envs.is_dir():
            try:
                for d in sorted(envs.iterdir()):
                    if d.is_dir():
                        py = _exe_in(d)
                        if py:
                            add(py, d.name, "conda")
            except OSError:
                pass
        else:
            py = _exe_in(root)
            if py:
                add(py, root.name, "conda")
    for name in (".venv", "venv", "env"):
        py = _exe_in(PROJECT_ROOT / name)
        if py:
            add(py, f"{PROJECT_ROOT.name}/{name}", "venv")
    for s in slots().values():
        if str(Path(s)).lower() not in seen and Path(s).is_file():
            add(Path(s), f"{Path(s).parent.name}（配置中）", "saved")
    return out


def probe(path, timeout: int = 40, name: str = "") -> dict:
    p = validate_executable(path)
    req = required_for(name)
    mods = [(disp, imp) for disp, imp, _dir in req]
    try:
        r = subprocess.run([str(p), "-X", "utf8", "-c", _PROBE_SRC % (mods,)],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "path": str(p), "error": f"{timeout} 秒内没回应"}
    except OSError as e:
        return {"ok": False, "path": str(p), "error": f"起不来：{type(e).__name__}: {e}"}
    if r.returncode != 0:
        tail = ((r.stderr or r.stdout or "").strip().splitlines() or [""])[-1]
        return {"ok": False, "path": str(p), "error": f"退出码 {r.returncode}：{tail[:200]}"}
    try:
        info = json.loads((r.stdout or "").strip().splitlines()[-1])
    except Exception:
        return {"ok": False, "path": str(p), "error": f"版本信息读不出：{(r.stdout or '').strip()[:200]}"}
    missing = [n for n, ver in (info.get("packages") or {}).items() if not ver]
    info.update({"ok": True, "path": str(p), "missing": missing, "required": [d for d, _i, _x in req]})
    return info


def state(name: str = "") -> dict:
    try:
        eff = resolve(name)
        warning = ""
    except ValueError as e:
        eff = {"path": own_python(), "source": SRC_OWN, "slot": name or "default", "warning": str(e)}
    return {"effective": eff, "warning": warning or eff.get("warning", ""), "own": own_python(),
            "key": KEY, "slot": eff["slot"], "env_var": env_var_for(eff["slot"]), "slots": slots(),
            "required": [d for d, _i, _x in required_for(eff["slot"])], "candidates": candidates()}
