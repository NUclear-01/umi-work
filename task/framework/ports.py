# -*- coding: utf-8 -*-
"""外部能力注入端口：`Ports` 数据类与进程级默认端口配置。

框架本身不读取任何配置文件、不感知应用层目录。所有外部能力（模型配置、模型客户端、
工具链解释器路径、轮间外部补充消息、额外技能目录）都通过 `Ports` 上的可调用对象注入：
应用层在启动时调用 `configure_ports(...)` 注入进程默认端口，或在构造 `RunHandle`
时为单次运行传入独立的 `Ports`（单次运行的端口优先于进程默认端口）。
"""

from __future__ import annotations

import sys
import threading
from dataclasses import dataclass, fields
from typing import Any, Callable

from .spec.model import KernelError

__all__ = [
    "Ports", "configure_ports", "get_ports",
    "default_resolve_python", "resolve_python_slot", "tool_python",
]


@dataclass
class Ports:
    """外部世界能力缝。只持有调用方注入的函数，自身绝不打开或写入文件。"""

    resolve_llm_config: Callable[[str], dict] | None = None
    resolve_python: Callable[[str], str] | None = None
    client_factory: Callable[[str, float], tuple[Any, dict]] | None = None
    inbox: Callable[[], list[str]] | None = None
    on_inbox_delivered: Callable[[list[str], dict], None] | None = None
    extra_skill_dirs: tuple = ()


_DEFAULT_PORTS = Ports()
_PORT_LOCK = threading.RLock()


def configure_ports(ports: Ports | None = None, **kwargs) -> Ports:
    """配置进程级默认端口（应用启动时注入；传 None 字段即清空该端口）。"""
    global _DEFAULT_PORTS
    with _PORT_LOCK:
        if ports is not None:
            if not isinstance(ports, Ports):
                raise TypeError(f"configure_ports 第一个位置参数须为 Ports，收到 {type(ports).__name__}")
            _DEFAULT_PORTS = ports
        if kwargs:
            allowed = {f.name for f in fields(Ports)}
            unknown = sorted(set(kwargs) - allowed)
            if unknown:
                raise TypeError(f"未知端口字段：{unknown}（可用：{sorted(allowed)}）")
            import dataclasses
            _DEFAULT_PORTS = dataclasses.replace(_DEFAULT_PORTS, **kwargs)
        return _DEFAULT_PORTS


def get_ports() -> Ports:
    """取进程级默认 `Ports` 实例。"""
    with _PORT_LOCK:
        return _DEFAULT_PORTS


def default_resolve_python(slot: str = "") -> str:
    """默认解释器解析：空槽位或 `"default"` 返回当前解释器，具名槽位报错。"""
    s = str(slot or "").strip()
    if s in ("", "default"):
        return sys.executable
    raise KernelError(f"解释器槽位 {s!r} 未配置：请由应用层注入 Ports.resolve_python(slot)")


def resolve_python_slot(slot: str = "", ports: Ports | None = None) -> str:
    """按槽位解析解释器绝对路径：优先 `ports.resolve_python`，空槽位/默认回退 `sys.executable`。"""
    p = ports or get_ports()
    s = str(slot or "").strip()
    fn = getattr(p, "resolve_python", None)
    if callable(fn):
        val = fn(s)
        if val:
            return str(val)
        if s in ("", "default"):
            return sys.executable
        raise KernelError(f"解释器槽位 {s!r} 解析失败：resolve_python 未返回有效路径")
    return default_resolve_python(s)


def tool_python(slot: str = "") -> str:
    """任务侧辅助：按注入的 `resolve_python(slot)` 取解释器路径。"""
    return resolve_python_slot(slot)
