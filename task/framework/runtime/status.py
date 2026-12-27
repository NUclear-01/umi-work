# -*- coding: utf-8 -*-
"""框架通用兜底状态机 `DefaultTracker`：未自定义 `status` 的任务用它生成简洁进度摘要。

纯计算、无文件写入与外部 I/O：只吃事件字典与 `TaskData.raw()` 快照，随时可通过重放重建。
"""

from __future__ import annotations

__all__ = ["DefaultTracker", "resolve_status_tracker"]


class DefaultTracker:
    """维护阶段、当前步、最近关键行与已完步数的最小通用状态机。"""

    def __init__(self) -> None:
        self.steps: list[str] = []
        self.meta: list = []
        self.index: int = -1
        self.phase: str = "idle"
        self.waiting: str = ""
        self.last_lines: list[str] = []
        self.artifacts: list[str] = []
        self.done_count: int = 0
        self.error: str = ""

    def feed(self, event: dict, data_snapshot: dict | None = None) -> None:
        if not isinstance(event, dict):
            return
        etype = str(event.get("type") or "")
        if etype == "task_plan":
            self.steps = [str(x) for x in (event.get("steps") or [])]
            self.meta = list(event.get("meta") or [])
        elif etype == "task_step":
            idx = event.get("index")
            try:
                self.index = int(idx)
            except (TypeError, ValueError):
                self.index = self.index + 1
            if self.phase not in ("done", "failed", "stopped"):
                self.phase = "chain"
            self.waiting = ""
        elif etype == "task_progress":
            content = str(event.get("content") or "").strip()
            if content:
                line = content if len(content) <= 120 else content[:117] + "…"
                self.last_lines.append(line)
                self.last_lines = self.last_lines[-6:]
        elif etype == "checkpoint":
            self.phase = "awaiting"
            self.waiting = str(event.get("prompt") or "").strip()
        elif etype == "checkpoint_resolved":
            self.waiting = ""
            if self.phase == "awaiting":
                self.phase = "chain"
        elif etype == "task_artifact":
            fn = str(event.get("filename") or "").strip()
            if fn and fn not in self.artifacts:
                self.artifacts.append(fn)
        elif etype == "task_done":
            st = str(event.get("status") or "done")
            self.phase = "done" if st in ("done", "not_delivered") else "stopped"
            if st == "not_delivered":
                self.error = str(event.get("error") or "人决定不交付")
        elif etype == "task_abort":
            self.phase = "stopped"
        elif etype == "task_error":
            self.phase = "failed"
            self.error = str(event.get("error") or event.get("content") or "运行失败")

    def brief(self) -> dict:
        total = len(self.steps)
        cur_label = ""
        if 0 <= self.index < total:
            cur_label = self.steps[self.index]
        if self.phase == "idle":
            headline = "任务尚未开始"
            phase = "idle"
        elif self.phase == "awaiting":
            headline = f"等待人工应答：{self.waiting or cur_label}"
            phase = "awaiting"
        elif self.phase == "done":
            if self.error:
                headline = "未交付收束（人决定不交付）"
            else:
                headline = "任务流程已走完"
            phase = "done"
        elif self.phase == "stopped":
            headline = "任务已被中止"
            phase = "stopped"
        elif self.phase == "failed":
            headline = f"任务失败：{self.error}"
            phase = "failed"
        else:
            headline = f"正在执行「{cur_label or '初始化'}」（第 {max(1, self.index + 1)}/{total or '?'} 步）"
            phase = "chain"

        done_est = max(0, self.index) if self.phase in ("chain", "awaiting") else (total if self.phase == "done" else 0)
        details = [f"当前阶段：{headline}"]
        if self.steps:
            details.append("流程：" + " → ".join(self.steps))
        if self.last_lines:
            details.append("最近播报：" + "；".join(self.last_lines[-3:]))
        metrics = {
            "done_steps": min(done_est, total) if total else 0,
            "total_steps": total,
            "artifact_count": len(self.artifacts),
        }
        if cur_label:
            metrics["current_step"] = cur_label
        hints = ("这是框架通用状态摘要（任务未声明自定义 status Tracker）："
                 "phase 为 idle/chain/awaiting/done/stopped/failed，done_steps/total_steps 是步骤进度；"
                 "若需领域指标含义请查看任务最近播报行或询问任务步骤产物。")
        return {
            "phase": phase,
            "headline": headline[:160],
            "progress_text": "\n".join(details)[:1200],
            "metrics": metrics,
            "manager_hints": hints,
        }


def resolve_status_tracker(task_entry: dict):
    """若任务 `task.yaml` 声明了 `status` 槽位则惰性 import 返回类/工厂，否则返回 `DefaultTracker`。"""
    entry = task_entry or {}
    ref = str(entry.get("status") or "").strip()
    if not ref:
        return DefaultTracker
    from ..spec.refs import resolve_attr
    pkg = entry.get("pkg_dir")
    return resolve_attr(ref, str(pkg), what=f"任务 {entry.get('id')!r} 的 status Tracker")
