# zwcad_bridge.py
"""ZWCAD 实时联动 —— COM 操作封装层（本项目里唯一碰 COM 的模块）。

职责边界
--------
1. 只做"连接正在运行的 ZWCAD / 操作它的文档 / 读地图元"，不做几何计算、不做绘图策略。
2. 所有公开函数都是**同步**的，内部把 COM 调用投递到一条专用的 STA 线程执行。
   ZWCAD 的 COM 接口是单线程套间（STA）模型，绝不能在 FastAPI 的事件循环线程里直接调。
3. 降级优先：ZWCAD 没运行、pywin32 没装、文档没绑定 —— 一律返回
   ``{"status": "error", "code": ..., "message": ..., "hint": ...}``，
   绝不抛异常、绝不崩溃，让 ezdxf 链路照常工作。

MCP 层（zwcad_mcp_server.py）与 langchain 适配层（mcp_tools.py）都只依赖本模块，
所以"MCP 无状态 + 每个操作都要显式 document 参数"这条约束在这里落地。
"""
import functools
import json
import os
import queue
import re
import threading
import time
from concurrent.futures import Future, TimeoutError as FutureTimeout
from pathlib import Path

# 允许绑定的文档上限（前端 + 后端 API + Agent 三层共用同一个数字）
MAX_BOUND_DOCUMENTS = 3

# ZWCAD 的 ProgID（版本无关名优先，再试带版本名）
PROG_IDS = ("ZWCAD.Application", "ZWCAD.Application.2024")

DEFAULT_COM_TIMEOUT = 25.0
EXPORT_COM_TIMEOUT = 120.0
# 附着到已经开着的 ZWCAD 很快；冷启动要等它自己初始化完，超时给足
ATTACH_TIMEOUT = 20.0
LAUNCH_TIMEOUT = 150.0
CONNECT_CACHE_SEC = 3.0
CONNECT_FAIL_CACHE_SEC = 5.0
# ZWCAD 刚开起来时 COM 类工厂还没就绪：这段时间不去附着，否则 COM 会自作主张
# 再拉起一个实例，也会白等一次超时
ZWCAD_STARTUP_GRACE_SEC = 25.0
# 自愈换线程的节流：一个窗口期内最多换这么多次
RECYCLE_WINDOW_SEC = 60.0
MAX_RECYCLES_PER_WINDOW = 4

# ZcSaveAsType 枚举值（取自本机 ZWCAD 类型库 ZWCAD21.tlb）
DXF_SAVEAS_TYPES = {
    "R12": 1, "R13": 5, "R14": 9, "R2000": 13, "R2004": 25, "R2007": 37,
    "R2010": 49, "R2013": 61, "R2018": 65,
}
DEFAULT_DXF_VERSION = "R2010"

_TRUE_VALUES = ("1", "true", "yes", "on")


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in _TRUE_VALUES


class ZwcadError(Exception):
    """ZWCAD 侧的可预期失败（前端与 Agent 都要能读懂并降级）。"""

    def __init__(self, message: str, code: str = "error", hint: str = ""):
        super().__init__(message)
        self.message = message
        self.code = code
        self.hint = hint

    def to_result(self) -> dict:
        out = {"status": "error", "code": self.code, "message": self.message}
        if self.hint:
            out["hint"] = self.hint
        return out


def _probe_timeout(process_running: bool) -> float:
    """进程已在 -> 只是附着，给短超时；进程不在但允许拉起 -> 冷启动要给足时间。"""
    if process_running:
        return ATTACH_TIMEOUT
    if _env_flag("ZWCAD_ALLOW_LAUNCH", False):
        return LAUNCH_TIMEOUT
    return 8.0


def _as_result(fn):
    """把公开操作统一成"永远返回 dict、永不抛异常"的形态。"""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            out = fn(*args, **kwargs)
        except ZwcadError as e:
            return e.to_result()
        except Exception as e:  # COM 抛出的任何东西都不许冒到事件循环里
            return {
                "status": "error",
                "code": "com_error",
                "message": f"ZWCAD 调用失败：{type(e).__name__}: {e}",
                "hint": "请确认 ZWCAD 仍在运行、目标文档没有被锁定，然后重试。",
            }
        if isinstance(out, dict) and "status" not in out:
            merged = {"status": "ok"}
            merged.update(out)
            out = merged
        return out

    return wrapper


# ============================================================ COM 后端探测
_backend_lock = threading.Lock()
_backend_cache = {}


def _load_backend():
    """探测可用的 COM 客户端库：pywin32 优先，comtypes 兜底。"""
    with _backend_lock:
        if _backend_cache.get("tried"):
            return _backend_cache.get("name")
        name = None
        try:
            import win32com.client  # noqa: F401
            import pythoncom  # noqa: F401
            name = "win32com"
        except Exception:
            try:
                import comtypes.client  # noqa: F401
                name = "comtypes"
            except Exception:
                name = None
        _backend_cache["tried"] = True
        _backend_cache["name"] = name
        return name


def com_backend():
    """当前可用的 COM 客户端库名；None 表示本机没有 pywin32/comtypes。"""
    return _load_backend()

# ============================================================ 专用 STA 工作线程
class _StaWorker:
    """一条专用的单线程套间（STA）线程，所有 COM 调用都在它上面执行。

    单独一条线程的原因：ZWCAD 的 IDispatch 是 Apartment 模型，跨线程直接调用会被
    COM 隐式封送甚至死锁；FastAPI 的事件循环线程更不该持有这些对象。
    """

    def __init__(self):
        self._q = queue.Queue()
        self._thread = None
        self._ready = threading.Event()
        self._startup_error = None
        self._lock = threading.Lock()
        self._busy_since = None      # 正在执行的那次调用的起始时间（None = 空闲）
        self._gen = 0                # STA 线程代际，每回收一次 +1
        self._wedged_gen = None      # 已判定卡死并放弃的那一代
        self._recycle_times = []     # 近期换线程的时间戳（节流用）
        self.recycles = 0            # 累计自愈（换线程）次数，用于排查

    def _init_com(self):
        backend = _load_backend()
        if backend == "win32com":
            import pythoncom
            pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
        elif backend == "comtypes":
            import ctypes
            ctypes.oledll.ole32.CoInitializeEx(None, 0x2)
        else:
            raise ZwcadError(
                "本机没有可用的 COM 客户端库，无法连接 ZWCAD。",
                code="dependency",
                hint="请在运行 Web 服务的环境里安装 pywin32：pip install pywin32",
            )

    def _uninit_com(self):
        try:
            if _load_backend() == "win32com":
                import pythoncom
                pythoncom.CoUninitialize()
            else:
                import ctypes
                ctypes.oledll.ole32.CoUninitialize()
        except Exception:
            pass

    def _loop(self, q):
        try:
            self._init_com()
        except BaseException as e:          # 线程起不来 -> 让调用方拿到明确错误
            self._startup_error = e
            self._ready.set()
            return
        self._ready.set()
        while True:
            item = q.get()
            if item is None:
                break
            fn, fut = item
            if fut.set_running_or_notify_cancel():
                self._busy_since = time.time()
                try:
                    fut.set_result(fn())
                except BaseException as e:
                    try:
                        fut.set_exception(e)
                    except Exception:
                        pass
                finally:
                    self._busy_since = None
        self._uninit_com()

    def _ensure_started(self):
        if self._thread is not None and self._thread.is_alive():
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._ready.clear()
            self._startup_error = None
            q = self._q
            self._thread = threading.Thread(target=self._loop, args=(q,), name="zwcad-com-sta", daemon=True)
            self._thread.start()
            if not self._ready.wait(timeout=10.0):
                raise ZwcadError("ZWCAD 的 COM 工作线程启动超时。", code="com_thread",
                                 hint="请重试；若持续失败，检查是否有安全软件拦截 COM 初始化。")
            if self._startup_error is not None:
                raise ZwcadError(f"无法初始化 COM 线程：{self._startup_error}", code="com_thread",
                                 hint="请安装 pywin32：pip install pywin32")

    def _recycle_if_wedged(self, gen: int, timed_out_at: float, timeout: float) -> bool:
        """卡死的 STA 线程不能一直堵在后面：换线程并丢掉旧的连接缓存。

        判定：到点时线程还在跑同一次调用，或者自己根本没被拿走（队头被堵住）
        ——说明 ZWCAD 完全没回话（模态对话框 / 冷启动 / 跨进程封送被拦）。
        旧线程是 daemon，释放后自己恢复也只会把结果丢进废弃队列。
        """
        if gen != self._gen:
            return False                  # 排队期间线程已被换过，这次只是被连累
        if self._wedged_gen == gen:
            return False                  # 这一代已经放弃过一次
        busy = self._busy_since
        still_busy = busy is not None and timed_out_at - busy >= timeout - 1.0
        if not (still_busy or not self._q.empty()):
            return False                  # 调用已执行完成，只是结果没赶上，线程没坏
        recent = [t for t in self._recycle_times if timed_out_at - t <= RECYCLE_WINDOW_SEC]
        if len(recent) >= MAX_RECYCLES_PER_WINDOW:
            self._recycle_times = recent
            return False                  # 短时间内已经换太多次，停手避免线程风暴
        self._recycle_times = recent + [timed_out_at]
        self._wedged_gen = gen
        self._gen = gen + 1
        self.recycles += 1
        self._q = queue.Queue()
        self._thread = None
        self._busy_since = None
        try:
            _reset_connect_cache()   # 旧的 Application 代理属于已废弃的套间
        except Exception:
            pass
        return True

    def call(self, fn, timeout: float = DEFAULT_COM_TIMEOUT):
        self._ensure_started()
        fut = Future()
        q = self._q
        gen = self._gen
        q.put((fn, fut))
        try:
            return fut.result(timeout=timeout)
        except FutureTimeout:
            recycled = self._recycle_if_wedged(gen, time.time(), timeout)
            if recycled:
                hint = ("请切到 ZWCAD 窗口，关掉对话框 / 结束正在运行的命令；"
                       "本模块已换用新的 COM 线程，直接重试即可。")
            else:
                hint = ("COM 线程还被上一次调用卡住：请结束 ZWCAD 进程重开，"
                       "或者连续几次刷新等它自己恢复。")
            raise ZwcadError(
                f"ZWCAD 在 {timeout:.0f} 秒内没有响应（可能正卡在命令或对话框上）。",
                code="timeout",
                hint=hint,
            )


_worker = _StaWorker()


def _com_call(fn, timeout: float = DEFAULT_COM_TIMEOUT):
    """对外唯一触碰 COM 的入口：把 fn 投到 STA 线程执行并等待结果。"""
    return _worker.call(fn, timeout=timeout)


# ============================================================ 参数/值转换
def _as_float(value, field: str) -> float:
    if isinstance(value, bool):
        raise ZwcadError(f"参数 {field} 不是数字：{value!r}", code="bad_arg")
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ZwcadError(f"参数 {field} 必须是数字，收到 {value!r}", code="bad_arg") from None


def normalize_points(points):
    """[[x,y],...] / [{x,y},...] / JSON 字符串 / 扁平 [x0,y0,x1,y1,...] → [(x,y),...]"""
    if isinstance(points, str):
        try:
            points = json.loads(points)
        except Exception:
            raise ZwcadError("points 不是合法的 JSON 数组。", code="bad_arg") from None
    if isinstance(points, dict):
        points = [points]
    if not isinstance(points, (list, tuple)):
        raise ZwcadError("points 必须是坐标数组。", code="bad_arg")

    seq = list(points)
    if seq and all(isinstance(p, (int, float)) and not isinstance(p, bool) for p in seq):
        if len(seq) % 2:
            raise ZwcadError("扁平坐标数组的长度必须是 2 的倍数。", code="bad_arg")
        return [(float(seq[i]), float(seq[i + 1])) for i in range(0, len(seq), 2)]

    out = []
    for p in seq:
        if isinstance(p, (list, tuple)) and len(p) >= 2:
            out.append((_as_float(p[0], "x"), _as_float(p[1], "y")))
        elif isinstance(p, dict) and "x" in p and "y" in p:
            out.append((_as_float(p["x"], "x"), _as_float(p["y"], "y")))
        else:
            raise ZwcadError(f"无法解析坐标 {p!r}（期望 [x, y] 或 {'{'}'x':..,'y':..{'}'}）。",
                             code="bad_arg")
    return out

def _xyz(value):
    """把 COM 返回的点（tuple / SAFEARRAY / VARIANT）归一成浮点三元组。"""
    try:
        if value is None:
            return None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return (float(value), 0.0, 0.0)
        nums = [float(v) for v in value if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if not nums:
            return None
        while len(nums) < 3:
            nums.append(0.0)
        return (nums[0], nums[1], nums[2])
    except Exception:
        return None


def _flat_coords(value):
    """把多段线的扁平坐标数组转成 [[x, y], ...]。"""
    try:
        nums = [float(v) for v in value if isinstance(v, (int, float)) and not isinstance(v, bool)]
    except Exception:
        return []
    return [[round(nums[i], 6), round(nums[i + 1], 6)] for i in range(0, len(nums) - 1, 2)]


def _variant(kind: str, payload):
    """显式包成 SAFEARRAY(VT_R8)，避免 pywin32 对 VARIANT 数组的封送歧义。"""
    if _load_backend() != "win32com":
        return payload
    try:
        import pythoncom
        from win32com.client import VARIANT
        return VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, payload)
    except Exception:
        return payload


def _point_variant(x: float, y: float, z: float = 0.0):
    return _variant("point", (float(x), float(y), float(z)))


def _array_variant(values):
    return _variant("array", tuple(float(v) for v in values))


# ============================================================ 连接 ZWCAD 与文档定位
def _kernel32():
    """kernel32 + 关键函数签名（64 位句柄必须按指针宽度返回，否则会被截断）。"""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_ssize_t
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [ctypes.c_ssize_t]
    kernel32.OpenProcess.restype = ctypes.c_ssize_t
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    return kernel32


def _proc_entries():
    """枚举 [(pid, 可执行文件名小写), ...]。

    只用 kernel32 的 Toolhelp 快照：EnumProcesses 由 psapi 导出
    （kernel32 里那名叫 K32EnumProcesses），这里不依赖它。
    """
    import ctypes
    from ctypes import wintypes

    class ProcessEntry32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    out = []
    try:
        kernel32 = _kernel32()
        snap = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)   # TH32CS_SNAPPROCESS
        if snap <= 0:                                            # -1 = INVALID_HANDLE_VALUE
            return out
        entry = ProcessEntry32W()
        entry.dwSize = ctypes.sizeof(ProcessEntry32W)
        try:
            ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                out.append((int(entry.th32ProcessID), (entry.szExeFile or "").lower()))
                ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snap)
    except Exception:
        return out
    return out


def zwcad_pids():
    """正在运行的 ZWCAD 主进程 PID 列表。"""
    return [pid for pid, name in _proc_entries()
            if name.endswith("zwcad.exe") or "zwcad" in name]


def zwcad_process_running() -> bool:
    """用户是否已经手动打开了 ZWCAD（ZWCAD 不进 ROT，只能查进程表）。"""
    return bool(zwcad_pids())


def zwcad_uptime_sec():
    """最早那个 ZWCAD 进程已经跑了多少秒；取不到返回 None。

    用来躲开"刚双击图标、COM 类工厂还没注册好"的窗口期：这时候附着，
    COM 会另起一个 ZWCAD 实例，既慢又容易被误判成没运行。
    """
    import ctypes

    pids = zwcad_pids()
    if not pids:
        return None
    kernel32 = _kernel32()
    hundred_ns_per_sec = 10_000_000.0
    filetime_to_unix = 11644473600.0     # FILETIME 纪元(1601) 与 Unix 纪元(1970) 的秒差
    best = None
    for pid in pids:
        handle = kernel32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if handle <= 0:
            continue
        try:
            creation = ctypes.c_ulonglong(0)
            scratch = ctypes.c_ulonglong(0)
            if kernel32.GetProcessTimes(handle, ctypes.byref(creation), ctypes.byref(scratch),
                                        ctypes.byref(scratch), ctypes.byref(scratch)):
                started = creation.value / hundred_ns_per_sec - filetime_to_unix
                uptime = time.time() - started
                best = uptime if best is None or uptime > best else best
        except Exception:
            pass
        finally:
            kernel32.CloseHandle(handle)
    return best


_connect_state = {
    "lock": threading.Lock(),
    "app": None,           # 成功连上的 Application 对象（只在 STA 线程上用）
    "prog_id": None,
    "expires": 0.0,
    "fail_at": 0.0,        # 失败也要缓存几秒，否则每次探测都去卡 20 秒
    "fail": None,
    "inflight": False,     # 正在连接中：其它调用直接快速失败，不排队堵死
    "since": 0.0,
}


def _reset_connect_cache():
    with _connect_state["lock"]:
        _connect_state["app"] = None
        _connect_state["prog_id"] = None
        _connect_state["expires"] = 0.0


def _rot_app_candidates():
    """扫描运行对象表（ROT）：GetActiveObject 按 ProgID 只能命中一个实例，多开时兜一遍。"""
    out = []
    if _load_backend() != "win32com":
        return out
    try:
        import pythoncom
        import win32com.client
        rot = pythoncom.GetRunningObjectTable()
        bind_ctx = pythoncom.CreateBindCtx(0)
        for moniker in rot.EnumRunning():
            try:
                name = moniker.GetDisplayName(bind_ctx, None)
            except Exception:
                continue
            if not name or "ZWCAD" not in name.upper():
                continue
            try:
                obj = rot.GetObject(moniker)
                app = win32com.client.Dispatch(obj.QueryInterface(pythoncom.IUnknown))
            except Exception:
                continue
            if app is not None:
                out.append(app)
    except Exception:
        return []
    return out


def _connect_locked(backend, allow_launch):
    """真正的连接动作（必须在 _connect_state["lock"] 内、STA 线程上执行）。"""
    errors = []

    # 1) 标准途径：ROT / GetActiveObject（AutoCAD 系一般注册，ZWCAD 不注册）
    for prog_id in PROG_IDS:
        try:
            if backend == "win32com":
                import win32com.client
                return win32com.client.GetActiveObject(prog_id), prog_id
            import comtypes.client
            return comtypes.client.GetActiveObject(prog_id), prog_id
        except Exception as e:
            errors.append(f"GetActiveObject({prog_id}): {getattr(e, 'hex_exc', None) or type(e).__name__}")

    for app in _rot_app_candidates():
        return app, "ROT"

    # 2) ZWCAD 不注册 ROT：进程在跑就用 Dispatch 附着到它（单实例服务器会直接返回现有实例）
    running = zwcad_process_running()
    if running:
        uptime = zwcad_uptime_sec()
        if uptime is not None and uptime < ZWCAD_STARTUP_GRACE_SEC:
            raise ZwcadError(
                f"ZWCAD 正在启动中（进程才跑了 {int(uptime)} 秒），还没准备好接受自动化。",
                code="starting",
                hint=f"请等约 {int(ZWCAD_STARTUP_GRACE_SEC):.0f} 秒，等主界面完全出来后在面板里点“刷新”。",
            )
    if running or allow_launch:
        for prog_id in PROG_IDS:
            try:
                if backend == "win32com":
                    import win32com.client
                    return win32com.client.Dispatch(prog_id), prog_id
                import comtypes.client
                return comtypes.client.CreateObject(prog_id, dynamic=1), prog_id
            except Exception as e:
                errors.append(f"Dispatch({prog_id}): {type(e).__name__}: {str(e)[:120]}")
        hint = ("ZWCAD 进程在但 COM 附着失败：等它完全启动（首屏加载完、关掉所有对话框）再刷新；"
                "部分版本需以 ZWCAD.exe /Automation 启动才暴露自动化接口。")
        raise ZwcadError("附着到已运行的 ZWCAD 失败。", code="attach_failed", hint=hint)

    detail = "（" + "; ".join(errors[:2]) + "）" if errors else ""
    raise ZwcadError(
        "没有检测到正在运行的 ZWCAD。" + detail,
        code="not_running",
        hint="请先手动打开 ZWCAD 并加载至少一张图纸，再回“ZWCAD 链接”面板刷新。"
             "若希望由本程序拉起 ZWCAD，可设环境变量 ZWCAD_ALLOW_LAUNCH=1。",
    )


def _connect():
    """取得 ZWCAD Application 对象（只在 STA 线程上调用；默认不擅自拉起 ZWCAD）。

    带三重保护：成功结果短缓存、失败短缓存、连接中并发合并 ——
    冷启动可能几十秒不返回，不能让每个工具调用都去堵这条 STA 线程。
    """
    backend = _load_backend()
    if backend is None:
        raise ZwcadError(
            "本机未安装 COM 客户端库（pywin32/comtypes），无法连接 ZWCAD。",
            code="dependency",
            hint="在运行 Web 服务的 conda 环境里执行 pip install pywin32 后重启服务。",
        )

    now = time.time()
    allow_launch = _env_flag("ZWCAD_ALLOW_LAUNCH", False)
    st = _connect_state
    if st["app"] is not None and st["expires"] > now:
        return st["app"], st["prog_id"]
    if st["fail"] is not None and now - st["fail_at"] < CONNECT_FAIL_CACHE_SEC:
        raise st["fail"]
    if st["inflight"]:
        raise ZwcadError(
            "正在连接 ZWCAD，请稍后再试。",
            code="connecting",
            hint="首次连接可能要等 ZWCAD 启动完成（最长约 2 分钟）。",
        )

    with st["lock"]:
        if st["app"] is not None and st["expires"] > time.time():
            return st["app"], st["prog_id"]
        if st["fail"] is not None and time.time() - st["fail_at"] < CONNECT_FAIL_CACHE_SEC:
            raise st["fail"]
        if st["inflight"]:
            raise ZwcadError(
                "正在连接 ZWCAD，请稍后再试。",
                code="connecting",
                hint="首次连接可能要等 ZWCAD 启动完成（最长约 2 分钟）。",
            )
        st["inflight"] = True
        st["since"] = time.time()

    timeout = ATTACH_TIMEOUT if zwcad_process_running() or not allow_launch else LAUNCH_TIMEOUT
    try:
        app, prog_id = _connect_locked(backend, allow_launch)
    except ZwcadError as e:
        st["fail"] = e
        st["fail_at"] = time.time()
        st["app"] = None
        raise
    finally:
        st["inflight"] = False

    st["app"] = app
    st["prog_id"] = prog_id
    st["expires"] = time.time() + CONNECT_CACHE_SEC
    st["fail"] = None
    return app, prog_id


def _safe_getattr(obj, name, default=None):
    try:
        return getattr(obj, name)
    except Exception:
        return default


def _norm_path(value) -> str:
    return str(value or "").replace("/", "\\").strip().rstrip('"').lower()


def _doc_name(doc):
    return str(_safe_getattr(doc, "Name", "") or "")


def _doc_full_name(doc):
    return str(_safe_getattr(doc, "FullName", "") or "")


def _entity_count(doc):
    ms = _safe_getattr(doc, "ModelSpace")
    if ms is None:
        return None
    try:
        return int(ms.Count)
    except Exception:
        return None


def _doc_identity(doc, index: int, active_name: str, active_full: str) -> dict:
    """文档的可序列化身份卡：document 参数就用里面的 document 字段。"""
    name = _doc_name(doc)
    full = _doc_full_name(doc)
    saved = _safe_getattr(doc, "Saved")
    active = bool(full and _norm_path(full) == _norm_path(active_full)) or bool(
        name and name.lower() == (active_name or "").lower())
    return {
        "index": index,
        "name": name,
        "full_name": full,
        # 已保存的图用完整路径做主键，未保存的新图退化成文档名
        "document": full or name,
        "active": active,
        "saved": bool(saved) if saved is not None else None,
        "entity_count": _entity_count(doc),
    }


def _collect_documents(app):
    docs = _safe_getattr(app, "Documents")
    if docs is None:
        raise ZwcadError("ZWCAD 没有暴露 Documents 集合。", code="com_api")
    try:
        count = int(docs.Count)
    except Exception:
        count = 0
    active_doc = _safe_getattr(app, "ActiveDocument")
    active_name = _doc_name(active_doc) if active_doc is not None else ""
    active_full = _doc_full_name(active_doc) if active_doc is not None else ""

    infos = []
    for i in range(count):
        try:
            doc = docs.Item(i)
        except Exception:
            continue
        if doc is None:
            continue
        try:
            infos.append(_doc_identity(doc, i, active_name, active_full))
        except Exception:
            continue
    return infos


def _match_document(app, document: str):
    """把显式传入的 document 标识解析成 (doc, identity)。

    解析顺序：完整路径 -> 文档名 -> "#序号"/纯序号 -> 唯一子串。
    找不到或有歧义时报错，并把候选列出来，方便 Agent 自我纠正。
    """
    key = (document or "").strip()
    if not key:
        raise ZwcadError(
            "缺少 document 参数：必须先说明要操作哪个 ZWCAD 文档。",
            code="need_document",
            hint="先调 zwcad_list_documents 看可用的 document 取值。",
        )

    infos = _collect_documents(app)
    if not infos:
        raise ZwcadError(
            "ZWCAD 正在运行，但一个文档都没有打开。",
            code="no_document",
            hint="请在 ZWCAD 里打开图纸，或用 zwcad_open_document 打开/新建文档。",
        )

    chosen = None
    exact = [d for d in infos if d["full_name"] and _norm_path(d["full_name"]) == _norm_path(key)]
    if not exact:
        exact = [d for d in infos if (d["name"] or "").lower() == key.lower()]
    if len(exact) == 1:
        chosen = exact[0]
    else:
        m = re.match(r"^#?(\d+)$", key)
        by_index = [d for d in infos if m and d["index"] == int(m.group(1))]
        if by_index:
            chosen = by_index[0]
        else:
            low = key.lower()
            partial = [d for d in infos
                       if low in d["full_name"].lower() or low in d["name"].lower()]
            if len(partial) == 1:
                chosen = partial[0]
            elif len(partial) > 1:
                raise ZwcadError(
                    f"document={key!r} 匹配到多个文档，请改用完整路径。",
                    code="ambiguous_document",
                    hint="候选：" + "; ".join(d["document"] for d in partial[:5]),
                )
            else:
                raise ZwcadError(
                    f"ZWCAD 里没有名为 {key!r} 的文档（可能已被关闭）。",
                    code="not_found_document",
                    hint="当前可用文档：" + "; ".join(d["document"] for d in infos[:5]),
                )

    try:
        doc = app.Documents.Item(chosen["index"])
    except Exception as e:
        raise ZwcadError(f"无法取到文档对象：{e}", code="com_api") from None
    return doc, chosen


def _model_space(doc):
    ms = _safe_getattr(doc, "ModelSpace")
    if ms is None:
        raise ZwcadError("目标文档拿不到 ModelSpace（可能只读或处于受保护状态）。", code="com_api")
    return ms


def _activate(doc):
    """ZWCAD 的视口命令只作用于活动文档，所以 zoom 前必须先切过去。"""
    try:
        doc.Activate()
    except Exception:
        pass


def _set_layer(doc, entity, layer):
    if not layer:
        return
    name = str(layer)
    try:
        entity.Layer = name
        return
    except Exception:
        pass
    # 图层不存在时 ZWCAD 会拒绝赋值：建好图层再试一次
    try:
        _safe_getattr(doc, "Layers").Add(name)
        entity.Layer = name
    except Exception:
        pass


def _entity_handle(entity):
    return str(_safe_getattr(entity, "Handle", "") or "")

# ZWCAD 的 entity.ObjectName 返回的是 AcDb* 类名，要映射成 DXF 类型码
_OBJECT_NAME_TO_DXF = {
    "AcDbLine":          "LINE",
    "AcDbCircle":        "CIRCLE",
    "AcDbArc":           "ARC",
    "AcDbPolyline":      "LWPOLYLINE",
    "AcDb2dPolyline":    "POLYLINE",
    "AcDb3dPolyline":    "POLYLINE",
    "AcDbText":          "TEXT",
    "AcDbMText":         "MTEXT",
    "AcDbPoint":         "POINT",
    "AcDbBlockReference": "INSERT",
    "AcDbEllipse":       "ELLIPSE",
    "AcDbSpline":        "SPLINE",
    "AcDbFace":          "3DFACE",
    "AcDbHatch":         "HATCH",
    "AcDbLeader":        "LEADER",
    "AcDbMLeader":       "MULTILEADER",
    "AcDbDimension":     "DIMENSION",
    "AcDbAlignedDimension":    "DIMENSION",
    "AcDbRotatedDimension":    "DIMENSION",
    "AcDbRadialDimension":     "DIMENSION",
    "AcDbDiametricDimension":  "DIMENSION",
    "AcDb3PointAngularDimension": "DIMENSION",
    "AcDb2LineAngularDimension":  "DIMENSION",
    "AcDbOrdinateDimension":   "DIMENSION",
}


def _entity_dxf_type(entity):
    object_name = str(_safe_getattr(entity, "ObjectName", "") or "")
    if object_name in _OBJECT_NAME_TO_DXF:
        return _OBJECT_NAME_TO_DXF[object_name], object_name
    return (object_name or "UNKNOWN"), object_name

def _entity_geometry(entity, dxf_type) -> dict:
    """按类型尽力读取几何数据（读不到就跳过，不影响其它属性）。"""
    geo = {}
    if dxf_type == "LINE":
        geo["start"] = _xyz(_safe_getattr(entity, "StartPoint"))
        geo["end"] = _xyz(_safe_getattr(entity, "EndPoint"))
        length = _safe_getattr(entity, "Length")
        if isinstance(length, (int, float)) and not isinstance(length, bool):
            geo["length"] = round(float(length), 6)
    elif dxf_type == "CIRCLE":
        geo["center"] = _xyz(_safe_getattr(entity, "Center"))
        radius = _safe_getattr(entity, "Radius")
        if isinstance(radius, (int, float)) and not isinstance(radius, bool):
            geo["radius"] = round(float(radius), 6)
    elif dxf_type == "ARC":
        geo["center"] = _xyz(_safe_getattr(entity, "Center"))
        for attr, field in (("Radius", "radius"), ("StartAngle", "start_angle"),
                           ("EndAngle", "end_angle")):
            v = _safe_getattr(entity, attr)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                geo[field] = round(float(v), 6)
    elif dxf_type in ("LWPOLYLINE", "POLYLINE"):
        geo["points"] = _flat_coords(_safe_getattr(entity, "Coordinates") or ())
        geo["closed"] = bool(_safe_getattr(entity, "Closed") or False)
    elif dxf_type in ("TEXT", "MTEXT"):
        text = _safe_getattr(entity, "TextString")
        if text is None:
            text = _safe_getattr(entity, "Text")
        geo["text"] = str(text or "")
        geo["insertion_point"] = _xyz(_safe_getattr(entity, "InsertionPoint")) or \
            _xyz(_safe_getattr(entity, "Location"))
        height = _safe_getattr(entity, "Height")
        if isinstance(height, (int, float)) and not isinstance(height, bool):
            geo["height"] = round(float(height), 6)
    elif dxf_type == "POINT":
        geo["position"] = _xyz(_safe_getattr(entity, "Coordinates"))
    return geo


def _entity_dict(entity, with_geometry: bool = True) -> dict:
    dxf_type, object_name = _entity_dxf_type(entity)
    item = {
        "handle": _entity_handle(entity),
        "type": dxf_type,
        "object_name": object_name,
        "layer": str(_safe_getattr(entity, "Layer", "") or ""),
    }
    if with_geometry:
        item["geometry"] = _entity_geometry(entity, dxf_type)
    return item


def _entity_at(ms, index: int):
    try:
        return ms.Item(index)
    except Exception:
        return None


def _find_entity(doc, handle: str):
    key = (handle or "").strip()
    if not key:
        raise ZwcadError("缺少 handle 参数。", code="bad_arg",
                         hint="handle 来自 zwcad_get_entity_info 或上一次新增图元的返回值。")
    clean = key.lstrip("#").strip()
    try:
        entity = doc.HandleToObject(clean)
        if entity is not None:
            return entity
    except Exception:
        pass
    ms = _model_space(doc)
    try:
        total = int(ms.Count)
    except Exception:
        total = 0
    for i in range(total):
        entity = _entity_at(ms, i)
        if entity is not None and _entity_handle(entity).lower() == clean.lower():
            return entity
    raise ZwcadError(
        f"文档里找不到 handle={handle!r} 的图元（可能已被删除）。",
        code="not_found_entity",
        hint="用 zwcad_get_entity_info 重新取一次 handle 列表。",
    )


# ============================================================ 公开操作（全部返回 dict）
@_as_result
def status() -> dict:
    """联动链路整体可用状态：前端灯色 + Agent 判断能不能干活都读这里。"""
    backend = com_backend()
    out = {
        "com_backend": backend,
        "running": False,
        "prog_id": None,
        "version": "",
        "document_count": 0,
        "allow_launch": _env_flag("ZWCAD_ALLOW_LAUNCH", False),
        "dxf_versions": sorted(DXF_SAVEAS_TYPES),
        "sta_recycles": _worker.recycles,
    }
    if backend is None:
        out["error"] = "本机没有安装 pywin32/comtypes，无法进行 ZWCAD COM 自动化。"
        out["code"] = "dependency"
        out["hint"] = "在运行 Web 服务的环境里 pip install pywin32 后重启服务。"
        return out

    out["process_running"] = zwcad_process_running()

    def _probe():
        app, prog_id = _connect()
        return {
            "prog_id": prog_id,
            "version": str(_safe_getattr(app, "Version", "") or ""),
            "documents": _collect_documents(app),
        }

    try:
        data = _com_call(_probe, timeout=_probe_timeout(out["process_running"]))
    except ZwcadError as e:
        out["error"] = e.message
        out["code"] = e.code
        out["hint"] = e.hint
        return out

    out["running"] = True
    out["prog_id"] = data["prog_id"]
    out["version"] = data["version"]
    out["documents"] = data["documents"]
    out["document_count"] = len(data["documents"])
    out["attached"] = bool(out.get("process_running"))
    return out


@_as_result
def discover() -> dict:
    """一次调用拿全"能不能连 + 有哪些文档"（前端面板与 MCP list_documents 都用它）。"""
    out = {"com_backend": com_backend(), "running": False, "count": 0,
           "max_bind": MAX_BOUND_DOCUMENTS, "documents": []}
    out["process_running"] = zwcad_process_running()
    if out["com_backend"] is None:
        out["code"] = "dependency"
        out["error"] = "本机没有安装 pywin32/comtypes，无法连接 ZWCAD。"
        out["hint"] = "在运行 Web 服务的环境里 pip install pywin32 后重启服务。"
        return out

    def _work():
        app, prog_id = _connect()
        return prog_id, _collect_documents(app)

    try:
        prog_id, docs = _com_call(_work, timeout=_probe_timeout(out["process_running"]))
    except ZwcadError as e:
        out["code"] = e.code
        out["error"] = e.message
        out["hint"] = e.hint
        return out

    out["attached"] = True
    out["running"] = True
    out["prog_id"] = prog_id
    out["documents"] = docs
    out["count"] = len(docs)
    return out

# ============================================================ 选区读取（LISP 中转）
# ZWCAD 的 SelectionSet 类对象在 STA 线程上 COM 封送不稳定：同一个对象两次读
# Count 可能得到不同结果（PickfirstSelectionSet / ActiveSelectionSet /
# SelectionSets.Item(i) 三条路径都是如此）。绕过它只有一条路：让 ZWCAD
# 用它自己的 LISP 引擎读选区、dump 到文件，Python 读文件。

# LISP 源码：把当前预选的 handle dump 到 %TEMP%\zwcad_sel.txt
# 每次调用 get_selection 时写到临时文件、由 ZWCAD 加载执行。
# 这是"运行时中转"而不是"维护资产"——不留磁盘残留，用户无感知。
_LISP_SOURCE = r'''
(defun _zwdumpsel (/ tmp file f ss i h)
  (setq tmp (getenv "TEMP"))
  (if (not tmp) (setq tmp "C:/Windows/Temp"))
  (setq file (strcat tmp "/zwcad_sel.txt"))
  (setq f (open file "w"))
  (if f
    (progn
      (setq ss (ssget "_I"))
      (if (not ss) (setq ss (ssget "_P")))
      (if ss
        (progn
          (setq i 0)
          (while (< i (sslength ss))
            (setq h (cdr (assoc 5 (entget (ssname ss i)))))
            (if h (write-line h f))
            (setq i (1+ i))
          )
        )
      )
      (write-line "END" f)
      (close f)
    )
  )
  (princ)
)
'''


def _selection_via_lisp(doc) -> list:
    """让 ZWCAD 内部读预选、把 handle 落文件，Python 读文件。

    为什么走 LISP 中转：ZWCAD 的 SelectionSet 类对象在 STA 线程上 COM 封送
    不稳定（三个属性路径都撞过"读一次就失效"）。ZWCAD 自己 (ssget "_I") 是
    内部机制，不受影响。

    为什么写临时文件而不是内嵌字符串：ZWCAD 命令行单行长度有限，长表达式
    会被截断。所以 LISP 源码写到 %TEMP%，SendCommand 只发短的 (load ...)。

    为什么 (load ...) 和 (_zwdumpsel) 必须包进 (progn ...)：
    SendCommand 把字符串按"键盘输入"送进命令行，`\n` 才是回车。
    两个顶层表达式会被当作两条独立命令；中间那条命令结束时 ZWCAD 会
    清掉 pickfirst，等 (_zwdumpsel) 跑起来时 (ssget "_I") 已经是空的。
    (progn ...) 让整串对命令行而言只是"一条命令"，pickfirst 全程有效。
    """
    import os as _os
    import time as _time

    tmp_dir = _os.environ.get("TEMP") or "C:\\Windows\\Temp"
    out_file = Path(tmp_dir) / "zwcad_sel.txt"
    lsp_file = Path(tmp_dir) / "zwcad_dump_sel.lsp"

    try:
        out_file.unlink(missing_ok=True)
        lsp_file.write_text(_LISP_SOURCE, encoding="ascii")
    except Exception:
        return []

    # LISP 里路径用正斜杠，避免反斜杠转义问题
    lsp_path = str(lsp_file).replace("\\", "/")
    cmd = f'(progn (load "{lsp_path}") (_zwdumpsel))\n'
    try:
        _activate(doc)
        _time.sleep(0.3)
        doc.SendCommand(cmd)
    except Exception:
        return []

    deadline = _time.time() + 3.0
    while _time.time() < deadline:
        if out_file.exists():
            try:
                text = out_file.read_text(encoding="ascii", errors="ignore")
            except Exception:
                text = ""
            if "END" in text:
                handles = [ln.strip() for ln in text.splitlines()
                           if ln.strip() and ln.strip() != "END"]
                try:
                    out_file.unlink(missing_ok=True)
                    lsp_file.unlink(missing_ok=True)
                except Exception:
                    pass
                return handles
        _time.sleep(0.05)
    return []


@_as_result
def get_selection() -> dict:
    """读用户当前在 ZWCAD 里选中的图元清单（只读，不修改任何东西）。

    实现路径：不通过 COM 读 SelectionSet（STA 线程上不可靠），
    让 ZWCAD 用 LISP 把 handle dump 到临时文件，Python 读文件后用
    HandleToObject 反查图元（这个 COM 接口是稳的）。

    注意：SendCommand 送给命令行时 ZWCAD 会清掉隐含选择集（"_I"），所以
    LISP 里实际生效的是 fallback 分支 (ssget "_P")，也就是"上一次命令的
    选择集"。绝大多数情况下它等于用户刚框选的图元，但如果用户在框选之后
    又执行过别的操作，可能读到不一致的结果。要更稳的话，改用
    (ssgetfirst) 读"当前亮显"。
    """
    def _work():
        backend = _load_backend()
        if backend is None:
            raise ZwcadError("本机没有 COM 客户端库。", code="dependency")
        try:
            app, _ = _connect_locked(backend, allow_launch=False)
        except ZwcadError as e:
            return {"document": "", "count": 0, "entities": [], "source": "",
                    "note": f"ZWCAD 未就绪：{e.message}"}

        doc = _safe_getattr(app, "ActiveDocument")
        if doc is None:
            raise ZwcadError("没有活动文档。", code="no_document")

        handles = _selection_via_lisp(doc)
        entities = []
        warnings = []
        for h in handles:
            try:
                ent = doc.HandleToObject(h)
            except Exception as e:
                warnings.append(f"HandleToObject({h}): {type(e).__name__}: {e}")
                continue
            if ent is None:
                warnings.append(f"HandleToObject({h}) -> None")
                continue
            try:
                entities.append(_entity_dict(ent))
            except Exception as e:
                warnings.append(f"_entity_dict({h}): {type(e).__name__}: {e}")
                continue

        result = {
            "document": _doc_full_name(doc) or _doc_name(doc),
            "count": len(entities),
            "entities": entities,
            "source": "lisp",
        }
        if warnings:
            result["warnings"] = warnings
        return result

    return _com_call(_work, timeout=70.0)

@_as_result
def list_documents() -> dict:
    """列出用户手动打开的 ZWCAD 文档（前端“ZWCAD 链接”面板的数据源）。"""
    def _work():
        app, _ = _connect()
        return _collect_documents(app)

    docs = _com_call(_work)
    return {"documents": docs, "count": len(docs), "max_bind": MAX_BOUND_DOCUMENTS}


@_as_result
def open_document(path: str = "", activate: bool = True, new_document: bool = False) -> dict:
    """在 ZWCAD 里打开已有图纸，或新建一个空白文档。

    典型链路：ezdxf 工具先把 DXF 存进会话产物目录 -> 本函数把它推进 ZWCAD 实时查看。
    """
    def _work():
        app, _ = _connect()
        docs = _safe_getattr(app, "Documents")
        if docs is None:
            raise ZwcadError("ZWCAD 没有暴露 Documents 集合。", code="com_api")

        raw = (path or "").strip()
        if not raw:
            if not new_document:
                raise ZwcadError(
                    "open_document 需要 path（图纸绝对路径），或者 new_document=True。",
                    code="bad_arg",
                )
            doc = _safe_getattr(docs, "Add")
            doc = doc() if doc is not None else None
            if doc is None:
                raise ZwcadError("ZWCAD 拒绝了新建文档的请求。", code="com_api")
        else:
            p = Path(raw)
            if not p.is_absolute():
                raise ZwcadError(
                    f"path 必须是服务器本机的绝对路径，收到 {raw!r}。",
                    code="bad_arg",
                    hint="先用 save_drawing 落盘，再把该文件的绝对路径传进来。",
                )
            if not p.exists():
                raise ZwcadError(f"文件不存在：{p.name}", code="bad_arg",
                                 hint="确认它已由 save_drawing 保存成功。")
            doc = docs.Open(str(p), False, True)

        if doc is None:
            raise ZwcadError("ZWCAD 未能打开目标文档。", code="com_api")
        if activate:
            _activate(doc)
        infos = _collect_documents(app)
        want_full = _norm_path(_doc_full_name(doc))
        for info in infos:
            if want_full and _norm_path(info["full_name"]) == want_full:
                return {"document": info}
        return {"document": _doc_identity(doc, max(len(infos) - 1, 0),
                                        _doc_name(doc), _doc_full_name(doc))}

    return _com_call(_work)

@_as_result
def activate_document(document: str) -> dict:
    """把指定文档切为 ZWCAD 的活动文档（多文档绑定时用来换焦点）。"""
    def _work():
        app, _ = _connect()
        doc, info = _match_document(app, document)
        try:
            doc.Activate()
        except Exception as e:
            raise ZwcadError(f"切换活动文档失败：{e}", code="com_api") from None
        return {"document": info["document"], "active": True,
                "entity_count": _entity_count(doc)}

    return _com_call(_work)


@_as_result
def add_line(document: str, start_x, start_y, end_x, end_y, layer: str = "0", focus=True) -> dict:
    """在指定文档的模型空间实时画一条直线，返回新图元的 handle。"""
    sx, sy = _as_float(start_x, "start_x"), _as_float(start_y, "start_y")
    ex, ey = _as_float(end_x, "end_x"), _as_float(end_y, "end_y")

    def _work():
        app, _ = _connect()
        doc, info = _match_document(app, document)
        ms = _model_space(doc)
        entity = ms.AddLine(_point_variant(sx, sy), _point_variant(ex, ey))
        _set_layer(doc, entity, layer)
        _regen_and_focus(app, doc, entity, focus=bool(focus))
        return {
            "document": info["document"],
            "handle": _entity_handle(entity),
            "type": "LINE",
            "layer": str(layer),
            "start": [sx, sy],
            "end": [ex, ey],
        }

    return _com_call(_work)


@_as_result
def add_lwpolyline(document: str, points, closed=False, layer: str = "0", focus=True) -> dict:
    """在指定文档里实时画一条轻量多段线（LWPOLYLINE）。points 支持 [[x,y],...] 或 JSON 串。"""
    pts = normalize_points(points)
    if len(pts) < 2:
        raise ZwcadError("多段线至少需要 2 个顶点。", code="bad_arg")
    want_closed = bool(str(closed).strip().lower() in ("1", "true", "yes", "on")) if isinstance(
        closed, str) else bool(closed)

    def _work():
        app, _ = _connect()
        doc, info = _match_document(app, document)
        ms = _model_space(doc)
        flat = [v for pt in pts for v in pt]
        entity = ms.AddLightWeightPolyline(_array_variant(flat))
        try:
            entity.Closed = want_closed
        except Exception:
            pass
        _set_layer(doc, entity, layer)
        _regen_and_focus(app, doc, entity, focus=bool(focus))
        return {
            "document": info["document"],
            "handle": _entity_handle(entity),
            "type": "LWPOLYLINE",
            "layer": str(layer),
            "vertex_count": len(pts),
            "closed": want_closed,
        }

    return _com_call(_work)


# ---- 角度换算：用户给度数，COM 要弧度 ------------------------------------
def _deg_to_rad(value, field: str) -> float:
    import math
    return math.radians(_as_float(value, field))


@_as_result
def add_circle(document: str, center_x, center_y, radius, layer: str = "0", focus=True) -> dict:
    """在指定文档里实时画一个圆，返回新图元的 handle。"""
    cx, cy = _as_float(center_x, "center_x"), _as_float(center_y, "center_y")
    r = _as_float(radius, "radius")
    if r <= 0:
        raise ZwcadError(f"半径必须为正数，收到 {r!r}", code="bad_arg")

    def _work():
        app, _ = _connect()
        doc, info = _match_document(app, document)
        ms = _model_space(doc)
        entity = ms.AddCircle(_point_variant(cx, cy), r)
        _set_layer(doc, entity, layer)
        _regen_and_focus(app, doc, entity, focus=bool(focus))
        return {
            "document": info["document"],
            "handle": _entity_handle(entity),
            "type": "CIRCLE",
            "layer": str(layer),
            "center": [cx, cy],
            "radius": r,
        }

    return _com_call(_work)


@_as_result
def add_arc(document: str, center_x, center_y, radius, start_angle, end_angle,
            layer: str = "0", focus=True) -> dict:
    """在指定文档里实时画一段圆弧（角度单位：度，逆时针为正），返回 handle。"""
    cx, cy = _as_float(center_x, "center_x"), _as_float(center_y, "center_y")
    r = _as_float(radius, "radius")
    if r <= 0:
        raise ZwcadError(f"半径必须为正数，收到 {r!r}", code="bad_arg")
    sa, ea = _deg_to_rad(start_angle, "start_angle"), _deg_to_rad(end_angle, "end_angle")

    def _work():
        app, _ = _connect()
        doc, info = _match_document(app, document)
        ms = _model_space(doc)
        entity = ms.AddArc(_point_variant(cx, cy), r, sa, ea)
        _set_layer(doc, entity, layer)
        _regen_and_focus(app, doc, entity, focus=bool(focus))
        return {
            "document": info["document"],
            "handle": _entity_handle(entity),
            "type": "ARC",
            "layer": str(layer),
            "center": [cx, cy],
            "radius": r,
            "start_angle": _as_float(start_angle, "start_angle"),
            "end_angle": _as_float(end_angle, "end_angle"),
        }

    return _com_call(_work)


@_as_result
def add_linear_dimension(document: str, start_x, start_y, end_x, end_y,
                         dim_offset, mode: str = "aligned", layer: str = "0", focus=True) -> dict:
    """在指定文档里实时画一个线性/对齐尺寸标注，返回 handle。

    mode: aligned=对齐尺寸（平行于被测线段）/ horizontal=水平 / vertical=垂直。
    start/end 是被测线段的两个端点；dim_offset 是标注线到被测对象的距离。
    """
    sx, sy = _as_float(start_x, "start_x"), _as_float(start_y, "start_y")
    ex, ey = _as_float(end_x, "end_x"), _as_float(end_y, "end_y")
    off = _as_float(dim_offset, "dim_offset")
    m = (mode or "aligned").strip().lower()
    # AcDimLinearTypeEnum：aligned=0, rotated=1, horizontal=2, vertical=3
    measure_type = {"aligned": 0, "horizontal": 2, "vertical": 3}.get(m, 0)
    if m not in ("aligned", "horizontal", "vertical"):
        raise ZwcadError(f"mode 只能是 aligned/horizontal/vertical，收到 {mode!r}", code="bad_arg")

    def _work():
        app, _ = _connect()
        doc, info = _match_document(app, document)
        ms = _model_space(doc)
        p1 = _point_variant(sx, sy)
        p2 = _point_variant(ex, ey)
        # 标注线位置：沿垂直方向偏移 dim_offset
        import math
        dx, dy = ex - sx, ey - sy
        length = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / length, dx / length   # 单位法向量
        dim_point = _point_variant(sx + nx * off, sy + ny * off)
        entity = ms.AddLinearDim(measure_type, p1, p2, dim_point)
        _set_layer(doc, entity, layer)
        _regen_and_focus(app, doc, entity, focus=bool(focus))
        return {
            "document": info["document"],
            "handle": _entity_handle(entity),
            "type": "DIMENSION",
            "mode": m,
            "layer": str(layer),
            "start": [sx, sy],
            "end": [ex, ey],
            "offset": off,
        }

    return _com_call(_work)


@_as_result
def set_entity_color(document: str, handle: str, color) -> dict:
    """把指定图元的颜色改成 ACI 色号（1-255）或 TrueColor（0xRRGGBB）。

    color 传 1-255 的整数 → ACI 色号；传 6 位十六进制字符串（如 "FF0000"）→ TrueColor。
    """
    key = (handle or "").strip()

    def _work():
        app, _ = _connect()
        doc, info = _match_document(app, document)
        entity = _find_entity(doc, key)
        c = str(color).strip()
        applied = None
        if re.fullmatch(r"[0-9A-Fa-f]{6}", c):
            try:
                entity.TrueColor = int(c, 16)
                applied = f"truecolor #{c.upper()}"
            except Exception:
                pass
        if applied is None:
            try:
                aci = int(float(c))
            except (TypeError, ValueError):
                raise ZwcadError(
                    f"color 既不是 6 位十六进制（如 FF0000）也不是 ACI 色号：{color!r}",
                    code="bad_arg")
            if not (1 <= aci <= 255):
                raise ZwcadError(f"ACI 色号必须在 1-255，收到 {aci}", code="bad_arg")
            try:
                entity.Color = aci
                applied = f"aci {aci}"
            except Exception as e:
                raise ZwcadError(f"设置颜色失败：{e}", code="com_api") from None
        _regen_and_focus(app, doc)
        return {
            "document": info["document"],
            "handle": key,
            "color": applied,
        }

    return _com_call(_work)


@_as_result
def set_entity_line_weight(document: str, handle: str, weight) -> dict:
    """把指定图元的线条厚度（线宽）改掉。weight 单位：1/100 毫米（50=0.5mm, 90=0.9mm）。

    常用值：-1=ByLayer, -2=ByBlock, 13=0.13mm, 25=0.25mm, 35=0.35mm, 50=0.5mm, 70=0.7mm, 90=0.9mm。
    """
    key = (handle or "").strip()
    w = _as_float(weight, "weight")

    def _work():
        app, _ = _connect()
        doc, info = _match_document(app, document)
        entity = _find_entity(doc, key)
        try:
            entity.LineWeight = int(w)
        except Exception as e:
            raise ZwcadError(f"设置线宽失败：{e}", code="com_api") from None
        _regen_and_focus(app, doc)
        return {
            "document": info["document"],
            "handle": key,
            "line_weight": int(w),
            "line_weight_mm": round(w / 100.0, 3),
        }

    return _com_call(_work)


@_as_result
def delete_entity(document: str, handle: str) -> dict:
    """按 handle 删除指定文档里的一个图元。"""
    key = (handle or "").strip()

    def _work():
        app, _ = _connect()
        doc, info = _match_document(app, document)
        entity = _find_entity(doc, key)
        dxf_type, _ = _entity_dxf_type(entity)
        try:
            entity.Erase()
        except Exception:
            entity.Delete()
        _regen_and_focus(app, doc, entity=None, focus=False)
        return {"document": info["document"], "deleted_handle": key.lstrip("#"), "type": dxf_type}

    return _com_call(_work)


@_as_result
def zoom_extents(document: str) -> dict:
    """把指定文档缩放到显示全部图元（等价 ZWCAD 的 ZOOM → 范围）。"""
    def _work():
        app, _ = _connect()
        doc, info = _match_document(app, document)
        _activate(doc)
        try:
            doc.Regen(0)
        except Exception:
            pass
        zoom = _safe_getattr(app, "ZoomExtents")
        if zoom is None:
            raise ZwcadError("这个 ZWCAD 版本没有提供 ZoomExtents 接口。", code="com_api")
        zoom()
        return {"document": info["document"], "zoom": "extents"}

    return _com_call(_work)


def _entity_bbox(entity):
    """取图元包围盒：优先 GetBoundingBox，失败再按已知几何推算。"""
    pts = []
    try:
        raw = entity.GetBoundingBox()
    except Exception:
        raw = None
    if raw is not None:
        if isinstance(raw, (tuple, list)):
            for item in raw:
                one = _xyz(item)
                if one:
                    pts.append(one)
        else:
            one = _xyz(raw)
            if one:
                pts.append(one)
    if len(pts) >= 2:
        return ((min(p[0] for p in pts), min(p[1] for p in pts)),
                (max(p[0] for p in pts), max(p[1] for p in pts)))

    dxf_type, _ = _entity_dxf_type(entity)
    geo = _entity_geometry(entity, dxf_type)
    if geo.get("start") and geo.get("end"):
        return (geo["start"][:2], geo["end"][:2])
    if geo.get("center") and isinstance(geo.get("radius"), (int, float)):
        cx, cy = geo["center"][0], geo["center"][1]
        r = float(geo["radius"])
        return ((cx - r, cy - r), (cx + r, cy + r))
    if geo.get("points"):
        xs = [p[0] for p in geo["points"]]
        ys = [p[1] for p in geo["points"]]
        return ((min(xs), min(ys)), (max(xs), max(ys)))
    return None


def _regen_and_focus(app, doc, entity=None, focus=True):
    """写操作收尾：强制刷新显示 + 可选聚焦到新图元。"""
    try:
        doc.Regen(True)     # True = 强制重生成整个图形
    except Exception:
        try:
            doc.Regen(0)
        except Exception:
            pass
    if focus and entity is not None:
        try:
            _activate(doc)
            box = _entity_bbox(entity)
            if box:
                (x0, y0), (x1, y1) = box
                if abs(x1 - x0) < 1e-9:
                    x0, x1 = x0 - 1.0, x1 + 1.0
                if abs(y1 - y0) < 1e-9:
                    y0, y1 = y0 - 1.0, y1 + 1.0
                pad = 0.3
                lower = _point_variant(x0 - (x1 - x0) * pad, y0 - (y1 - y0) * pad)
                upper = _point_variant(x1 + (x1 - x0) * pad, y1 + (y1 - y0) * pad)
                zoom = _safe_getattr(app, "ZoomWindow")
                if zoom is not None:
                    zoom(lower, upper)
        except Exception:
            pass


@_as_result
def zoom_to_entity(document: str, handle: str, margin=0.15) -> dict:
    """聚焦到某个图元：读它的包围盒，按 margin 留白后窗口缩放。"""
    pad_ratio = max(0.0, _as_float(margin, "margin"))

    def _work():
        app, _ = _connect()
        doc, info = _match_document(app, document)
        entity = _find_entity(doc, handle)
        _activate(doc)
        box = _entity_bbox(entity)
        if not box:
            raise ZwcadError("拿不到该图元的包围盒，无法聚焦。", code="com_api",
                             hint="可改用 zwcad_zoom_extents 查看整个图形。")
        (x0, y0), (x1, y1) = box
        if abs(x1 - x0) < 1e-9:
            x0, x1 = x0 - 1.0, x1 + 1.0
        if abs(y1 - y0) < 1e-9:
            y0, y1 = y0 - 1.0, y1 + 1.0
        lower = _point_variant(x0 - (x1 - x0) * pad_ratio, y0 - (y1 - y0) * pad_ratio)
        upper = _point_variant(x1 + (x1 - x0) * pad_ratio, y1 + (y1 - y0) * pad_ratio)
        zoom = _safe_getattr(app, "ZoomWindow")
        if zoom is None:
            raise ZwcadError("这个 ZWCAD 版本没有提供 ZoomWindow 接口。", code="com_api")
        zoom(lower, upper)
        return {
            "document": info["document"],
            "handle": _entity_handle(entity),
            "bbox": {"lower_left": [round(x0, 4), round(y0, 4)],
                     "upper_right": [round(x1, 4), round(y1, 4)]},
        }

    return _com_call(_work)


@_as_result
def regen(document: str) -> dict:
    """重生成指定文档：增删图元后让 ZWCAD 显示立刻刷新。"""
    def _work():
        app, _ = _connect()
        doc, info = _match_document(app, document)
        try:
            doc.Regen(True)
        except Exception as e:
            raise ZwcadError(f"重生成失败：{e}", code="com_api") from None
        return {"document": info["document"], "entity_count": _entity_count(doc)}

    return _com_call(_work)


@_as_result
def get_entity_info(document: str, handle: str = "", limit=60) -> dict:
    """读取文档现状：给 handle 就只返回那一个图元，否则列模型空间清单（默认 60 个）。"""
    try:
        max_items = int(limit) if limit else 60
    except (TypeError, ValueError):
        max_items = 60
    max_items = max(1, min(max_items, 500))
    want = (handle or "").strip()

    def _work():
        app, _ = _connect()
        doc, info = _match_document(app, document)
        if want:
            entity = _find_entity(doc, want)
            return {"document": info["document"], "count": 1, "returned": 1,
                    "entities": [_entity_dict(entity)]}
        ms = _model_space(doc)
        total = int(_safe_getattr(ms, "Count", 0) or 0)
        entities = []
        for i in range(min(total, max_items)):
            entity = _entity_at(ms, i)
            if entity is None:
                continue
            try:
                entities.append(_entity_dict(entity))
            except Exception:
                continue
        return {"document": info["document"], "count": total, "returned": len(entities),
                "entities": entities, "truncated": total > len(entities)}

    return _com_call(_work)

# ============================================================ 导出 DXF
def _snapshot_entities(doc):
    """把 ZWCAD 模型空间读成可序列化清单（快照导出用）。"""
    ms = _model_space(doc)
    total = int(_safe_getattr(ms, "Count", 0) or 0)
    items, skipped = [], {}
    for i in range(total):
        entity = _entity_at(ms, i)
        if entity is None:
            continue
        try:
            data = _entity_dict(entity)
        except Exception:
            continue
        if data["type"] in _SNAPSHOT_SUPPORTED:
            items.append(data)
        else:
            skipped[data["type"]] = skipped.get(data["type"], 0) + 1
    return items, skipped


_DXF_VERSION_TO_ACAD = {
    "R12": "r12", "R13": "r2000", "R14": "r2000", "R2000": "r2000",
    "R2004": "r2004", "R2007": "r2007", "R2010": "r2010",
    "R2013": "r2013", "R2018": "r2018",
}


def _write_dxf_snapshot(items, out_path: Path, dxf_version: str) -> dict:
    """用 ezdxf 把快照图元写成 DXF（不依赖 ZWCAD 自己的 SaveAs 语义）。"""
    try:
        import ezdxf
    except Exception:
        raise ZwcadError("本机没有 ezdxf，无法生成 DXF 快照。", code="dependency",
                         hint="pip install ezdxf") from None

    doc = ezdxf.new(_DXF_VERSION_TO_ACAD.get(dxf_version, "r2010"), setup=True)
    msp = doc.modelspace()
    counts = {}
    for item in items:
        geo = item.get("geometry") or {}
        attribs = {"layer": item.get("layer") or "0"}
        kind = item.get("type")
        try:
            if kind == "LINE" and geo.get("start") and geo.get("end"):
                msp.add_line(geo["start"][:2], geo["end"][:2], dxfattribs=attribs)
            elif kind == "CIRCLE" and geo.get("center"):
                msp.add_circle(geo["center"][:2], float(geo.get("radius") or 0), dxfattribs=attribs)
            elif kind == "ARC" and geo.get("center"):
                msp.add_arc(geo["center"][:2], float(geo.get("radius") or 0),
                            float(geo.get("start_angle") or 0),
                            float(geo.get("end_angle") or 90), dxfattribs=attribs)
            elif kind == "LWPOLYLINE" and geo.get("points"):
                msp.add_lwpolyline(geo["points"], format="xy",
                                   close=bool(geo.get("closed")), dxfattribs=attribs)
            elif kind == "TEXT" and geo.get("text"):
                writer = msp.add_text(str(geo["text"]),
                                      dxfattribs=dict(attribs,
                                                      height=float(geo.get("height") or 2.5)))
                writer.set_placement((geo.get("insertion_point") or [0, 0])[:2])
            elif kind == "MTEXT" and geo.get("text"):
                writer = msp.add_mtext(str(geo["text"]), dxfattribs=attribs)
                writer.set_location((geo.get("insertion_point") or [0, 0])[:2])
            else:
                continue
            counts[kind] = counts.get(kind, 0) + 1
        except Exception:
            continue

    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(str(out_path))
    return counts


def _default_export_dir() -> Path:
    raw = os.environ.get("ZWCAD_EXPORT_DIR", "").strip()
    if raw:
        return Path(raw)
    return Path(__file__).resolve().parents[1] / "data" / "outputs" / "zwcad"


@_as_result
def export_document(document: str, filename: str = "", directory: str = "",
                    dxf_version: str = DEFAULT_DXF_VERSION, mode: str = "snapshot") -> dict:
    """把 ZWCAD 文档的现状导出成 DXF，交给 ezdxf 侧继续分析/加工。

    mode="snapshot"（默认，无副作用）：COM 读回图元 -> ezdxf 写一份新 DXF。
    mode="native"：用 ZWCAD 自己的 SaveAs 存 DXF（保真度更高，但会把当前文档的
    保存路径切到导出文件上 —— 只有在明确接受这个副作用时才用）。
    """
    version = (dxf_version or DEFAULT_DXF_VERSION).strip().upper()
    if version not in DXF_SAVEAS_TYPES:
        raise ZwcadError(f"不支持的 dxf_version={dxf_version!r}。", code="bad_arg",
                         hint="可选：" + ", ".join(sorted(DXF_SAVEAS_TYPES)))
    want_mode = (mode or "snapshot").strip().lower()
    if want_mode not in ("snapshot", "native"):
        raise ZwcadError(f"mode 只能是 snapshot / native，收到 {mode!r}。", code="bad_arg")

    def _work():
        app, _ = _connect()
        doc, info = _match_document(app, document)
        base = _doc_name(doc) or "zwcad_export.dwg"
        stem = re.sub(r"\.(dw[gtabf]|dxf)$", "", base, flags=re.I) or "zwcad_export"
        raw_name = (filename or "").strip() or (stem + ".dxf")
        if not raw_name.lower().endswith(".dxf"):
            raw_name += ".dxf"
        target = Path(raw_name)
        if not target.is_absolute():
            out_dir = Path(directory) if (directory or "").strip() else _default_export_dir()
            target = out_dir / raw_name
        target = Path(str(target))

        result = {"document": info["document"], "filename": target.name,
                  "dxf_version": version, "mode": want_mode}

        if want_mode == "native":
            errors = []
            for args in ((str(target), DXF_SAVEAS_TYPES[version]), (str(target),)):
                try:
                    doc.SaveAs(*args)
                    result["path"] = str(target)
                    result["note"] = "ZWCAD 已把当前文档另存为该 DXF，文档的保存路径已切换。"
                    return result
                except Exception as e:
                    errors.append(f"{type(e).__name__}: {e}")
            result["native_error"] = "; ".join(errors[:2])
            result["mode"] = "snapshot"

        items, skipped = _snapshot_entities(doc)
        counts = _write_dxf_snapshot(items, target, version)
        result["entity_count"] = len(items)
        result["written"] = counts
        result["skipped_types"] = skipped
        result["path"] = str(target)
        if skipped:
            result["note"] = ("这些类型的图元无法逐一定形还原，已跳过："
                              + ", ".join(f"{k}x{v}" for k, v in list(skipped.items())[:6]))
        return result

    return _com_call(_work, timeout=EXPORT_COM_TIMEOUT)


# ============================================================ 自检 CLI
def _cli(argv):
    import pprint
    cmd = (argv[0] if argv else "status").lower()
    if cmd == "status":
        pprint.pprint(status())
    elif cmd == "documents":
        pprint.pprint(list_documents())
    elif cmd == "entities" and len(argv) > 1:
        pprint.pprint(get_entity_info(argv[1]))
    elif cmd == "line" and len(argv) > 5:
        pprint.pprint(add_line(argv[1], argv[2], argv[3], argv[4], argv[5]))
    elif cmd == "export" and len(argv) > 1:
        pprint.pprint(export_document(argv[1]))
    else:
        print("用法: python zwcad_bridge.py "
              "[status|documents|entities <doc>|line <doc> x1 y1 x2 y2|export <doc>]")


if __name__ == "__main__":
    import sys
    _cli(sys.argv[1:])
