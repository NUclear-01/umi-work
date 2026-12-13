# framework/kernel/console.py
"""跑硬编码程序，并把它的输出**实时**送到前端（命令行面板的数据源）。

要避免的三种形态（全都不让人看）：
  · `subprocess.run(capture_output=True)` —— 阻塞跑完，只取最后 3 行（生成链 200 秒）；
  · `Popen(..., stderr=None)` —— worker 的打印直接进了服务端控制台；
  · 进度行 —— 只有任务代码主动 `ctx.progress()` 的那几句。

这里给一个原语，三件事一起解决：
  1. **流式**：stdout/stderr 合并、逐行读、100ms 批量推进事件缓冲；
  2. **可中止**：用户点中止时，跑着的子进程立刻被杀（不等它自己跑完）；
  3. **不污染进度流**：输出进 `task_console` 事件（前端命令行面板），
     `echo=True` 才顺手把它摘要成一行 `task_progress`。

事件契约（新增，与既有事件不冲突）：
    task_console_begin  {cmdline[], cwd, label, step, step_label}
    task_console        {seq, lines[], step}
    task_console_end    {exit_code, elapsed, total, timed_out, label}
"""

from __future__ import annotations

import os
import shlex
import subprocess
import threading
import time
from collections import deque

from framework.timing import elapsed as _elapsed, mark as _mark

__all__ = ["ProcResult", "Console", "run_program"]

# 一次事件最多带多少行：行太密时按批合并，别把事件流冲成大水漫灌
BATCH_LINES = 40
BATCH_SECONDS = 0.12

# 默认只保留尾部这么多行进结果/快照；前端有自己的一万行上限
RESULT_LINES = 4000


class ProcResult:
    """一次程序执行的结果。"""

    __slots__ = ("argv", "exit_code", "lines", "elapsed", "timed_out", "stopped", "total")

    def __init__(self, argv, exit_code, lines, elapsed, timed_out=False, stopped=False,
                 total=0):
        self.argv = list(argv or [])
        self.exit_code = int(exit_code)
        self.lines = list(lines or [])
        self.elapsed = float(elapsed)
        self.timed_out = bool(timed_out)
        self.stopped = bool(stopped)
        self.total = int(total or len(self.lines))

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and not self.stopped

    def tail(self, n: int = 20) -> str:
        return "\n".join(self.lines[-max(1, int(n)):])

    def __repr__(self):                      # pragma: no cover
        return (f"<ProcResult exit={self.exit_code} lines={len(self.lines)} "
                f"elapsed={self.elapsed:.1f}s>")

    def raise_for_status(self, hint: str = ""):
        """退出码非 0 时抛 RuntimeError，消息里带尾部输出（几百行脚本的排错入口）。"""
        if self.ok:
            return self
        if self.stopped:
            raise RuntimeError("程序被中止")
        if self.timed_out:
            raise RuntimeError(f"程序超时（{self.elapsed:.0f}s）。最后输出：\n{self.tail(12)}")
        raise RuntimeError(
            (hint + "：" if hint else "")
            + f"程序退出码 {self.exit_code}（{self.elapsed:.1f}s）。最后输出：\n{self.tail(12)}")


class Console:
    """命令行面板的一块：把**行流**变成 `task_console*` 事件。一个程序一次。

    任务代码通过 `io.console(...)` 拿到它（`step.py` 里不要再自己拼事件）：
        con = io.console(label="生成链", cmdline=[py, "toolchain.py"])
        con.write("生成链：开始")     # 逐行，第一次写会自动发 begin
        con.close(exit_code=0)        # 收尾（幂等）

    推送策略：**来一行推一行，不攒批**（早期攒 40 行再发，前端看着像卡死）。
    空行照发：工具拿 `print("\n")` 分段（`check` 每个 case 之间就这么干），
    吃掉空行会让整份报告粘成一片。只有"还没开张"时的前导空行丢掉。
    """

    def __init__(self, ctx, *, label: str = "", cmdline=(), cwd: str = "〈本会话目录〉"):
        self.ctx = ctx
        self.label = str(label or "")
        self.cmdline = [str(x) for x in (cmdline or ())]
        self.cwd = cwd
        self.seq = 0
        self.total = 0
        self._opened = False
        self._closed = False
        self._lock = threading.Lock()      # 只保护计数（reader 线程 + 主线程都可能写）
        self._t0 = _mark()

    # ---------------- 外部入口 ----------------
    def write(self, line) -> None:
        """收一行输出 → **立刻**推一个事件（空行也照发，前导空行除外）。"""
        text = str(line).rstrip("\r\n")
        if not text.strip() and not self._opened:
            return
        self._ensure_open()
        with self._lock:
            if self._closed:
                return
            self.seq += 1
            self.total += 1
            seq, total = self.seq, self.total
        self._emit({"type": "task_console", "seq": seq, "lines": [text],
                    "total": total, "step": self._step_index()})

    def flush(self) -> None:
        """兼容入口：现在每行即时推，没有攒着的行。"""
        return None

    def close(self, *, exit_code: int = 0, timed_out: bool = False,
              stopped: bool = False) -> None:
        """收尾。**幂等**：失败路径可能调两次。"""
        if self._closed:
            return
        self._ensure_open()          # 一行都没有也要有个 begin，面板才知道"跑过"
        with self._lock:
            self._closed = True
            total = self.total
        idx, lbl = _step_info(self.ctx)
        self._emit({"type": "task_console_end",
                    "exit_code": int(exit_code),
                    "elapsed": _elapsed(self._t0),
                    "total": total,
                    "timed_out": bool(timed_out),
                    "stopped": bool(stopped),
                    "label": self.label,
                    "step": idx, "step_label": lbl})

    # ---------------- 内部 ----------------
    def _step_index(self) -> int:
        return _step_info(self.ctx)[0]

    def _ensure_open(self) -> None:
        if self._opened:
            return
        self._opened = True
        idx, lbl = _step_info(self.ctx)
        self._emit({"type": "task_console_begin",
                    "cmdline": self.cmdline,
                    "cwd": self.cwd,
                    "label": self.label,
                    "step": idx, "step_label": lbl})

    def _emit(self, ev: dict) -> None:
        emit = getattr(self.ctx, "emit", None)
        if not callable(emit):
            return
        try:
            emit(ev)
        except Exception:                  # noqa: BLE001 面板坏了不许连累任务
            pass


def _step_info(ctx) -> tuple:
    try:
        flow = getattr(ctx, "flow", None) or {}
        idx = int(flow.get("index", -1))
        steps = flow.get("steps") or []
        label = steps[idx] if 0 <= idx < len(steps) else ""
        return idx, label
    except Exception:                        # pragma: no cover
        return -1, ""


def _stop_requested(ctx) -> bool:
    """中止请求：优先看 stop_requested（显式态），再看 _stopped。"""
    if bool(getattr(ctx, "stop_requested", False)):
        return True
    return bool(getattr(ctx, "_stopped", False))


def _kill_tree(proc, grace: float = 1.5) -> None:
    """尽量把这一棵进程树收掉。

    顺序是踩出来的：Windows 上 `taskkill /T /F` 在受限环境里会返回 "Access denied"
    （沙箱不允许杀任意进程），但 `terminate()`（TerminateProcess 自己的子进程）
    永远可用且是毫秒级。所以先 terminate，再给一次 taskkill 的机会（收孙子进程），
    最后才是 kill。**不看 taskkill 的返回码就 return 是错的** —— 那样等于没杀。
    """
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
    except Exception:                        # pragma: no cover
        pass
    try:
        proc.wait(timeout=grace)
        return
    except Exception:                        # pragma: no cover - 还没死，继续
        pass
    if os.name == "nt":
        try:
            r = subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               capture_output=True, timeout=8)
            if r.returncode == 0:
                try:
                    proc.wait(timeout=grace)
                    return
                except Exception:            # pragma: no cover
                    pass
        except Exception:                    # pragma: no cover
            pass
    try:
        proc.kill()
    except Exception:                        # pragma: no cover
        pass


def _cwd_label(cwd, ctx) -> str:
    """给用户看的目录名：只说"会话工作目录"，不泄露服务器绝对路径。"""
    try:
        session = getattr(ctx, "session_dir", None)
        if session is not None:
            base = os.path.abspath(str(session))
            full = os.path.abspath(str(cwd or base))
            if full == base:
                return "〈本会话目录〉"
            if full.startswith(base + os.sep):
                return "〈本会话目录〉/" + os.path.relpath(full, base).replace(os.sep, "/")
    except Exception:                        # pragma: no cover
        pass
    return "〈会话工作目录〉"


def run_program(ctx, argv, *, cwd=None, env=None, label="", echo=False,
                max_lines: int = RESULT_LINES, timeout=None, shell=False) -> ProcResult:
    """跑一个程序，边跑边把输出推进事件缓冲。返回 ProcResult（不自动抛异常）。

    参数:
        argv      : 列表（推荐）或字符串（shell=True 时）
        cwd       : 工作目录，默认 = 会话目录（任务里通常是它自己的 `<名字>_work`）
        label     : 这一步在界面上叫什么（空 = 用程序名）
        echo      : True 时把关键行同时 `ctx.progress()` 出去（默认关，免得刷屏）
        max_lines : 结果里保留的尾部行数（事件照常全推，前端自己控上限）
        timeout   : 秒。超时会杀进程树并置 timed_out
    """
    argv_list = ([argv] if isinstance(argv, str) and not shell else
                 (shlex.split(argv) if isinstance(argv, str) else list(argv or [])))
    if not argv_list:
        raise ValueError("run_program 需要至少一个可执行名")
    cwd_path = str(cwd or getattr(ctx, "session_dir", "") or os.getcwd())
    env_map = dict(os.environ)
    env_map.setdefault("PYTHONUTF8", "1")
    env_map.setdefault("PYTHONIOENCODING", "utf-8")
    env_map.update({str(k): str(v) for k, v in (env or {}).items()})
    # 子进程的 stdout 是管道，Python 默认块缓冲（8KB）：只 print 几十行的脚本会把整段
    # 输出攒到进程退出才交出来，界面看着就是"卡半天、然后瞬间刷一堆"。
    # 这里强制无缓冲；放在 update 之后，调用方给的 env 也覆盖不掉。
    env_map["PYTHONUNBUFFERED"] = "1"

    step_idx, step_label = _step_info(ctx)
    shown = label or os.path.basename(str(argv_list[0]))
    emit = getattr(ctx, "emit", None)

    def _emit(ev):
        if callable(emit):
            try:
                emit(ev)
            except Exception:                # 事件通道坏了也不能让程序跑不成
                pass

    _emit({"type": "task_console_begin",
           "cmdline": [str(a) for a in argv_list],
           "cwd": _cwd_label(cwd_path, ctx),
           "label": shown, "step": step_idx, "step_label": step_label})

    started = time.time()
    buf: list = []
    tail: "deque" = deque(maxlen=max(1, int(max_lines)))
    buf_lock = threading.Lock()
    state = {"total": 0, "seq": 0, "lost": 0}

    try:
        proc = subprocess.Popen(
            argv_list, cwd=cwd_path, env=env_map,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            bufsize=1, shell=bool(shell))
    except Exception as e:
        _emit({"type": "task_console",
               "lines": [f"[启动失败] {type(e).__name__}: {e}"], "seq": 0, "step": step_idx})
        _emit({"type": "task_console_end", "exit_code": -1, "elapsed": 0.0,
               "total": 1, "timed_out": False, "label": shown})
        raise

    def _flush(force=False):
        with buf_lock:
            if not buf:
                return
            lines = buf[:]
            buf.clear()
        state["total"] += len(lines)
        state["seq"] += 1
        _emit({"type": "task_console", "seq": state["seq"],
               "lines": lines, "step": step_idx})
        if echo:
            for line in lines[-2:]:
                text = line.strip()
                if text:
                    try:
                        ctx.progress("   " + text[:300], "output")
                    except Exception:        # pragma: no cover
                        pass

    def _reader():
        last = time.time()
        try:
            while True:
                line = proc.stdout.readline()
                if line == "":
                    break
                with buf_lock:
                    if len(buf) < max_lines * 4:      # 极端刷屏时丢行而不是吃光内存
                        buf.append(line.rstrip("\r\n"))
                    else:
                        state["lost"] += 1
                tail.append(line.rstrip("\r\n"))      # 结果里保留的尾部（有界）
                now = time.time()
                with buf_lock:
                    need = len(buf) >= BATCH_LINES
                if need or (now - last) >= BATCH_SECONDS:
                    _flush()
                    last = now
        finally:
            _flush()
            try:
                proc.stdout.close()
            except Exception:                # pragma: no cover
                pass

    reader = threading.Thread(target=_reader, name="task-console", daemon=True)
    reader.start()

    timed_out = False
    stopped = False
    deadline = (time.time() + float(timeout)) if timeout else None
    try:
        while proc.poll() is None:
            if _stop_requested(ctx):
                stopped = True
                _kill_tree(proc)
                break
            if deadline is not None and time.time() > deadline:
                timed_out = True
                _kill_tree(proc)
                break
            time.sleep(0.15)
    finally:
        try:
            proc.wait(timeout=10)
        except Exception:                    # pragma: no cover
            _kill_tree(proc)
        reader.join(timeout=3)
        _flush()

    elapsed = time.time() - started
    exit_code = proc.returncode if proc.returncode is not None else -1
    with buf_lock:
        lost = state["lost"]
    _emit({"type": "task_console_end", "exit_code": exit_code,
           "elapsed": round(elapsed, 2), "total": state["total"],
           "timed_out": timed_out, "stopped": stopped, "lost": lost,
           "label": shown})
    if echo and state["total"]:
        try:
            ctx.progress(f"🖥️ {shown} 结束：退出码 {exit_code}，{elapsed:.1f}s，"
                         f"{state['total']} 行输出（点任务头「命令行」看全文）", "output")
        except Exception:                    # pragma: no cover
            pass

    lines = list(tail)
    return ProcResult(argv_list, exit_code, lines, elapsed, timed_out, stopped,
                      total=state["total"])