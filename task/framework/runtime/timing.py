# -*- coding: utf-8 -*-
"""runtime · 计时（横切能力，任务代码无需参与）。

谁都要用它：引擎埋步骤点、`llm/node.py` 埋工具点、`paradigms/agent.py` 埋轮次点，
而它们互相之间有 import 方向 —— 所以计时器本身不许 import 任何项目模块，
放在 `framework/runtime/` 的最底层。

设计原则：**任务代码不许自己计时。**
    没有 `t0 = time.time()`、没有 `print(耗时)`、没有把秒数塞进返回值。
    谁想知道"这一步/这次工具/这次模型花了多久"，就向框架要；框架在固定的四个
    位置自动埋点：

        step    每一步的执行时长（含重试的总时长）
        tool    每一次工具调用的时长（在 `llm/node.py` 的工具循环里）
        llm     一次模型步骤的时长，附带轮数/重试数/token
        note    一次"事实更新"插进对话的开销，附带 `note_chars`（`refresh_every: round` 才有）

为什么放在框架层而不是任务里：
    · 只有框架知道"一步"的边界 —— 任务里拿到的是一段函数体，自己掐表必然漏掉重试、
      跳过、失败分支；
    · 聚合口径必须全项目一致（p50/p95、按 kind 分组），各任务各写一遍就没法比；
    · 关掉它应该是"配置 + 一行"，不该动任务代码。

`note` 为什么也记：往模型对话里塞东西是有代价的（每轮都塞就是每轮多几百到几千字），
"平均多大、还在不在合理范围"只能回头查，靠临时起服务现量是量不出来的。

怎么用（任务侧什么都不用做）：

    from framework.runtime.timing import summary, span

    with span(ctx, "tool", "run_tool"):      # 需要细粒度的实现可以用
        ...

    summary(ctx)      # [{"kind": "step", "name": "生成链", "count": 1, "total": 12.3,
                      #   "avg": 12.3, "max": 12.3, "meta": {...}}, …]

事件：每次采集都外发一条 `{"type": "task_timing", …}`（前端/看板按需消费，
服务端对未知事件原样透传）。

落盘：ctx 带会话目录时，同一份数据另落 `<会话目录>/timings.jsonl`（一行一条，
与 `session.json` 并排）。事件流会随会话结束消散，而"某个工具一次吐多少字""这一步
慢在哪"是要**回头查**的：没有这份文件，这类判断只能另起 worker 现量一遍。
工具条目带 `args_chars`/`out_chars`，`out_chars` 就是那条判断的直接读数。
"""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_SLOT = "_kernel_timing"


@dataclass(frozen=True)
class Timing:
    """一次采集。`seconds` 用 monotonic 差值，不受系统时钟调整影响。"""
    kind: str                    # step | tool | llm
    name: str
    seconds: float
    meta: dict = field(default_factory=dict)


class Recorder:
    """采集器。一个 run 一个，挂在 ctx 上（不挂会话）。

    `path` 给了就往那儿落一份 JSONL（一行一条）。落盘的理由：
    这些数据不能只在内存的事件流里 —— 会话一结束就查不到，于是"某工具一次吐多少字"
    这种判断只能另起 worker 现量一遍（`out_chars` 明明每次都记了）。
    一个 run 一个文件（首次覆盖写），因为**日志描述的是最近这一次跑**。
    """

    __slots__ = ("_items", "_sink", "_path", "_fresh", "enabled")

    def __init__(self, sink=None, *, enabled: bool = True, path=None):
        self._items: list[Timing] = []
        self._sink = sink
        self._path = Path(path) if path else None
        self._fresh = False
        self.enabled = enabled

    # ---------------- 采集 ----------------
    def add(self, t: Timing) -> None:
        if not self.enabled:
            return
        self._items.append(t)
        if self._sink is not None:
            try:
                self._sink({"type": "task_timing", "kind": t.kind, "name": t.name,
                            "seconds": round(t.seconds, 4), "meta": t.meta})
            except Exception:              # noqa: BLE001 看板坏了不许连累任务
                pass
        if self._path is not None:
            self._append(Timing(t.kind, t.name, t.seconds, t.meta))

    def _append(self, t: Timing) -> None:
        """一行一条 JSON。**写不动就算了**：计时日志不许把任务带崩。"""
        row = {"ts": round(time.time(), 3), "kind": t.kind, "name": t.name,
               "seconds": round(t.seconds, 4)}
        if t.meta:
            row["meta"] = t.meta
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            mode = "a" if self._fresh else "w"          # 首个 run 覆盖，之后追加
            with self._path.open(mode, encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            self._fresh = True
        except Exception:                               # noqa: BLE001
            self._path = None                           # 一次失败就别每步都试

    @contextmanager
    def span(self, kind: str, name: str, **meta: Any):
        """`with rec.span("step", "生成链") as sp:` —— 可以在块内往 `sp.meta` 里补信息
        （比如 LLM 跑完才知道的轮数/重试数）。异常也会记账，`meta` 里标 `ok=False`。"""
        started = time.perf_counter()
        box = {"meta": dict(meta), "ok": True}
        try:
            yield _SpanHandle(box)
        except BaseException:
            box["ok"] = False
            raise
        finally:
            m = dict(box["meta"])
            if not box["ok"]:
                m["ok"] = False
            self.add(Timing(kind, name, time.perf_counter() - started, m))

    # ---------------- 汇总 ----------------
    def items(self) -> list[Timing]:
        return list(self._items)

    def summary(self) -> list[dict]:
        """按 (kind, name) 聚合：次数、总时长、均值、最大、最近一次的 meta。"""
        acc: dict[tuple[str, str], dict] = {}
        for t in self._items:
            k = (t.kind, t.name)
            row = acc.setdefault(k, {"kind": t.kind, "name": t.name, "count": 0,
                                     "total": 0.0, "max": 0.0, "meta": {}})
            row["count"] += 1
            row["total"] += t.seconds
            row["max"] = max(row["max"], t.seconds)
            if t.meta:
                row["meta"] = dict(t.meta)
        out = []
        for row in acc.values():
            row["total"] = round(row["total"], 4)
            row["avg"] = round(row["total"] / row["count"], 4) if row["count"] else 0.0
            row["max"] = round(row["max"], 4)
            out.append(row)
        out.sort(key=lambda r: (-r["total"], r["kind"], r["name"]))
        return out

    def wall(self) -> float:
        return round(sum(t.seconds for t in self._items if t.kind == "step"), 4)


class _SpanHandle:
    """`span` 的句柄：块内可以 `sp.meta["rounds"] = 3`（块结束时才落账）。"""

    __slots__ = ("meta",)

    def __init__(self, box: dict):
        self.meta = box["meta"]


def _log_path(ctx):
    """`<会话目录>/timings.jsonl`，与 `session.json` 并排。

    为什么**不**优先用 `workdir_path`：那个属性是跑起来之后才赋的
    （`server.py` 里 `run.context.workdir_path = ...`），而 recorder 在第一个 span
    就建好并挂在 ctx 上——按"有 workdir 就用"会把同一个 run 的日志劈成两份
    （前半截在会话目录、后半截在工作目录）；变体任务更有多个工作目录。
    会话目录一定存在、每个 run 一份，是唯一确定的落点。

    找不到会话目录就**不落盘**：测试里的假 ctx、没有会话上下文的调用，
    都不该因此报错，也不该往进程当前目录吐一个谁都不认识的文件。
    """
    d = getattr(ctx, "session_dir", None)
    return Path(str(d)) / "timings.jsonl" if d and str(d).strip() else None


def recorder(ctx=None) -> Recorder:
    """取（或建）本次运行的采集器。**实例挂在 ctx 上**，两个会话不串。"""
    if ctx is None:
        return Recorder(enabled=False)
    rec = getattr(ctx, _SLOT, None)
    if rec is None:
        sink = getattr(ctx, "emit", None)
        rec = Recorder(sink=sink if callable(sink) else None, path=_log_path(ctx))
        try:
            setattr(ctx, _SLOT, rec)
        except Exception:                  # noqa: BLE001 ctx 不可写就退化成不记
            pass
    return rec


@contextmanager
def span(ctx, kind: str, name: str, **meta):
    """便捷入口：`with span(ctx, "step", step.name): …`。ctx 为 None 时静默。"""
    with recorder(ctx).span(kind, name, **meta) as h:
        yield h


def mark() -> float:
    """一个起点。任务层要报已用多久（比如命令行面板的 elapsed）时用这个，
    不要自己 import time —— 计时的口径归框架。"""
    return time.perf_counter()


def elapsed(t0: float, *, ndigits: int = 2) -> float:
    """从 mark() 到现在多少秒（已经 round 好，直接进事件）。"""
    return round(time.perf_counter() - float(t0 or 0.0), ndigits)


def summary(ctx) -> list[dict]:
    return recorder(ctx).summary()


def wall(ctx) -> float:
    return recorder(ctx).wall()