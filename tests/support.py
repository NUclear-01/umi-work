"""测试公共设施：仓库 sys.path 引导、临时目录上下文、脚本化假 LLM 客户端。

本模块只依赖标准库，不依赖框架内部实现细节；假客户端实现 OpenAI 兼容的
`client.chat.completions.create(**kwargs)` 接口（支持非流式与 stream=True）。
"""

from __future__ import annotations

import json
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[1]
TASK_ROOT = REPO_ROOT / "task"


def ensure_repo_path() -> tuple[Path, Path]:
    for p in (str(TASK_ROOT), str(REPO_ROOT)):
        if p not in sys.path:
            sys.path.insert(0, p)
    return REPO_ROOT, TASK_ROOT


@contextmanager
def temp_dir():
    with tempfile.TemporaryDirectory(prefix="umi_test_") as td:
        yield Path(td)


def _fn_call(name: str, args, cid: str):
    raw_args = args if isinstance(args, str) else json.dumps(args or {}, ensure_ascii=False)
    fn = SimpleNamespace(name=name, arguments=raw_args)
    return SimpleNamespace(id=cid, type="function", function=fn, index=0)


class _FakeStream:
    def __init__(self, chunks):
        self._chunks = chunks

    def __iter__(self):
        return iter(self._chunks)

    def close(self):
        return None


def _make_chunks(item: dict):
    content = item.get("content") or ""
    reasoning = item.get("reasoning") or ""
    tcs = item.get("tool_calls") or []
    chunks = []
    if reasoning:
        d = SimpleNamespace(content=None, reasoning_content=reasoning, tool_calls=None)
        chunks.append(SimpleNamespace(choices=[SimpleNamespace(delta=d, finish_reason=None)], usage=None))
    if content:
        d = SimpleNamespace(content=content, reasoning_content=None, tool_calls=None)
        chunks.append(SimpleNamespace(choices=[SimpleNamespace(delta=d, finish_reason=None)], usage=None))
    for i, tc in enumerate(tcs):
        tc_ns = _fn_call(tc["name"], tc.get("args", {}), f"call_fake_{i}")
        fn_delta = SimpleNamespace(name=tc_ns.function.name, arguments=tc_ns.function.arguments)
        tc_delta = SimpleNamespace(index=i, id=tc_ns.id, function=fn_delta)
        d = SimpleNamespace(content=None, reasoning_content=None, tool_calls=[tc_delta])
        chunks.append(SimpleNamespace(choices=[SimpleNamespace(delta=d, finish_reason=None)], usage=None))
    finish = "tool_calls" if tcs else (item.get("finish_reason") or "stop")
    chunks.append(SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=None), finish_reason=finish)], usage=None))
    usage = SimpleNamespace(prompt_tokens=int(item.get("prompt_tokens", 120)),
                            completion_tokens=int(item.get("completion_tokens", 30)))
    chunks.append(SimpleNamespace(choices=[], usage=usage))
    return _FakeStream(chunks)


def _make_response(item: dict):
    tcs = [_fn_call(tc["name"], tc.get("args", {}), f"call_fake_{i}")
           for i, tc in enumerate(item.get("tool_calls") or [])]
    msg = SimpleNamespace(content=item.get("content") or "", tool_calls=tcs or None,
                          reasoning_content=item.get("reasoning") or None)
    usage = SimpleNamespace(prompt_tokens=int(item.get("prompt_tokens", 120)),
                            completion_tokens=int(item.get("completion_tokens", 30)))
    choice = SimpleNamespace(finish_reason="tool_calls" if tcs else (item.get("finish_reason") or "stop"), message=msg)
    return SimpleNamespace(choices=[choice], usage=usage)


class ScriptedLLM:
    """脚本化假模型：按顺序消费剧本条目，或交给 `handler(messages, kwargs)` 决定返回。

    剧本条目可以是字符串（直接作为正文）或 dict：``{"content": ..., "reasoning": ...,
    "tool_calls": [{"name": ..., "args": {...}}], "prompt_tokens": ..., "completion_tokens": ...}``。
    ``requests`` 记录每次模型调用的完整消息快照与 kwargs，供断言注入内容与 harness 上下文长度。
    """

    def __init__(self, script=None, handler=None):
        self.script = list(script or [])
        self.handler = handler
        self.requests: list[dict] = []

    def push(self, *items) -> None:
        for it in items:
            self.script.append(it)

    def create(self, **kwargs):
        msgs = kwargs.get("messages") or []
        snapshot = json.loads(json.dumps(msgs, ensure_ascii=False, default=str))
        self.requests.append({"messages": snapshot, "stream": bool(kwargs.get("stream")), "kwargs": kwargs})
        if self.handler is not None:
            raw = self.handler(msgs, kwargs)
        elif self.script:
            raw = self.script.pop(0)
        else:
            raw = "（假模型默认回答）"
        if isinstance(raw, str):
            item = {"content": raw}
        elif isinstance(raw, dict):
            item = raw
        else:
            raise TypeError(f"剧本条目必须是 str 或 dict，收到 {type(raw).__name__}")
        if kwargs.get("stream"):
            return _make_chunks(item)
        return _make_response(item)

    def factory(self, scope: str = "", timeout: float = 60.0):
        client = self

        class _Completions:
            def create(self, **kwargs):
                return client.create(**kwargs)

        class _Chat:
            completions = _Completions()

        class _Client:
            chat = _Chat()

        _ = scope, timeout
        return _Client(), {"model": "fake-scripted", "api_key": "fake", "base_url": "http://127.0.0.1"}
