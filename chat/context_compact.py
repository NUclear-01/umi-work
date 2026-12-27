# -*- coding: utf-8 -*-
"""对话链路的上下文漏斗：把无界增长的历史压进预算，且不让模型失忆。

四层，**顺序固定**（顺序错了会互相打架）：

    1. tool_result_budget  最新一批工具结果超预算 → 大的转存文件，消息里留预览
    2. snip_compact        段数超阈值 → 中段整段归档成 jsonl，只留一个标记
    3. micro_compact       仍然超预算 → 早先的工具结果收成一行指针
    4. compact_history     还超 → 老历史交给模型摘要，保留最近的尾巴

为什么先转存再摘要：摘要是**有损且不可逆**的，转存只是把字节挪到磁盘、随时取回。
先做便宜可逆的那层，贵的留到最后。

**不可拆的段**：带 tool_calls 的 AIMessage 必须和它的 ToolMessage 待在一起。
拆开任何一侧，下一轮请求就会被后端判成非法历史（tool_call 没人应答 / 应答没有调用）。
所以所有裁剪都在"段"粒度上做，见 `_segments`。

与任务链路的分工：`paradigms/agent.sanitize_state` 管的是**单个值**送进提示词前的截断
（micro 的雏形），这里管的是**整条消息轴**。两套口径不重叠。
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from langchain_core.messages import HumanMessage, ToolMessage

# 预算口径与 action_agent 的 token 估算器一致（构造时注入），不另起一套系数。
CONTEXT_BUDGET = 24000        # 送进模型的历史总量上限（token）
RESULT_BATCH_BUDGET = 8000    # 最新一批工具结果的合计上限
LARGE_RESULT_CHARS = 6000     # 单条结果超过这个字数才值得转存
PREVIEW_CHARS = 1500          # 转存后留在消息里的预览长度
TRIGGER_SEGMENTS = 40         # 段数超过这个数就归档中段
HEAD_SEGMENTS = 2             # 归档时保留的开头段数（最初的用户意图）
TAIL_SEGMENTS = 12            # 归档时保留的结尾段数
KEEP_RECENT_RESULTS = 4       # micro 层不动最近这几条工具结果
KEEP_RECENT_SEGMENTS = 6      # 摘要层保留的最近段数

_PERSISTED_HEAD = "[工具结果已存盘]"
_EARLIER_HEAD = "[早先的工具结果已存盘:"
_FULL_LINE = "完整内容: "


def _content_text(message) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(p.get("text", "")) if isinstance(p, dict) else str(p)
                         for p in content)
    return str(content)


def _is_tool_group_head(message) -> bool:
    return bool(getattr(message, "tool_calls", None))


def _segments(messages: list) -> list:
    """切成不可拆的段：一条普通消息，或「带 tool_calls 的 AI + 它的全部工具结果」。"""
    segs = []
    i, n = 0, len(messages)
    while i < n:
        m = messages[i]
        if _is_tool_group_head(m):
            ids = {tc.get("id") for tc in m.tool_calls}
            j = i + 1
            while j < n and isinstance(messages[j], ToolMessage) and messages[j].tool_call_id in ids:
                j += 1
            segs.append(messages[i:j])
            i = j
        else:
            segs.append([m])
            i += 1
    return segs


def _flatten(segs: list) -> list:
    return [m for seg in segs for m in seg]


def safe_name(key: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(key or "unknown"))[:120] or "unknown"


def results_dir(archive_dir) -> Path:
    d = Path(archive_dir) / "tool_results"
    d.mkdir(parents=True, exist_ok=True)
    return d


def transcripts_dir(archive_dir) -> Path:
    d = Path(archive_dir) / "transcripts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def read_saved_result(archive_dir, key: str) -> str:
    """按 tool_call_id 取回完整结果。取不到返回空串。"""
    path = results_dir(archive_dir) / f"{safe_name(key)}.txt"
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8")


def read_saved_transcript(archive_dir, path) -> str:
    """读一份归档 transcript。**只认本会话归档根里的文件**。

    路径来自模型上下文里的标记文本，而那段文本可能被注入内容伪造，所以这里
    必须校验根目录——否则这个工具就成了任意文件读原语。
    """
    try:
        target = Path(str(path or "")).resolve()
        root = transcripts_dir(archive_dir).resolve()
    except Exception:
        return ""
    if root not in target.parents or not target.is_file():
        return ""
    return target.read_text(encoding="utf-8")


class ContextCompactor:
    """把历史压进预算。

    count_tokens: 可调用，收消息列表返回 token 数（注入以免和 action_agent 循环 import，
                  也让测试能拿假计数器精确驱动每一层）。
    summarize:    可调用，收一段文本返回摘要。不传则第 4 层退化成"只归档不摘要"——
                  仍然 bounded，只是老历史变成指针而不是复述。
    archive_dir:  会话目录。转存与归档都写在它下面，且只认这个根里的路径。
    """

    def __init__(self, archive_dir, count_tokens, summarize=None,
                 context_budget=CONTEXT_BUDGET):
        self.archive_dir = Path(archive_dir)
        self.count_tokens = count_tokens
        self.summarize = summarize
        self.context_budget = int(context_budget)

    # ---------------- 转存 ----------------
    def _results_dir(self) -> Path:
        return results_dir(self.archive_dir)

    def _transcripts_dir(self) -> Path:
        return transcripts_dir(self.archive_dir)

    def _saved_path(self, text: str):
        """从占位符里取回存盘路径；只认本会话归档根里的真实文件。"""
        if not isinstance(text, str):
            return None
        candidate = None
        if text.startswith(_PERSISTED_HEAD):
            for line in text.splitlines():
                if line.startswith(_FULL_LINE):
                    candidate = line[len(_FULL_LINE):].strip()
                    break
        elif text.startswith(_EARLIER_HEAD) and text.endswith("]"):
            candidate = text[len(_EARLIER_HEAD):-1].strip()
        if not candidate:
            return None
        try:
            path = Path(candidate).resolve()
            root = self._results_dir().resolve()
        except Exception:
            return None
        if root not in path.parents or not path.is_file():
            return None
        return path

    def read_saved(self, key: str) -> str:
        return read_saved_result(self.archive_dir, key)

    def _persist(self, key: str, text: str) -> Path:
        path = self._results_dir() / f"{safe_name(key)}.txt"
        if not path.is_file() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8")
        return path

    def _persisted_preview(self, key: str, text: str, preview_chars=PREVIEW_CHARS) -> str:
        saved = self._saved_path(text)
        if saved is not None:
            path = saved
            try:
                preview = path.read_text(encoding="utf-8")[:preview_chars]
            except OSError:
                preview = text[:preview_chars]
        else:
            path = self._persist(key, text)
            preview = text[:preview_chars]
        return (f"{_PERSISTED_HEAD}\n{_FULL_LINE}{path}\n预览:\n{preview}\n"
                f"（完整内容 {len(text)} 字符，需要全文用 read_tool_result(\"{key}\"））")

    def _with_content(self, message, text: str):
        return message.model_copy(update={"content": text})

    # ---------------- 第 1 层 ----------------
    def tool_result_budget(self, messages: list) -> list:
        """最新一批工具结果合计超预算时，把最大的几条转存，留预览。"""
        segs = _segments(messages)
        if not segs:
            return messages
        last = segs[-1]
        results = [(i, m) for i, m in enumerate(last) if isinstance(m, ToolMessage)]
        if not results:
            return messages
        total = sum(self.count_tokens([m]) for _, m in results)
        if total <= RESULT_BATCH_BUDGET:
            return messages
        new_last = list(last)
        for i, m in sorted(results, key=lambda im: len(_content_text(im[1])), reverse=True):
            if total <= RESULT_BATCH_BUDGET:
                break
            text = _content_text(m)
            if len(text) <= LARGE_RESULT_CHARS:
                continue
            replacement = self._persisted_preview(m.tool_call_id, text)
            if len(replacement) >= len(text):
                continue
            new_last[i] = self._with_content(m, replacement)
            total = sum(self.count_tokens([x]) for x in new_last if isinstance(x, ToolMessage))
        segs[-1] = new_last
        return _flatten(segs)

    # ---------------- 第 2 层 ----------------
    def _write_transcript(self, messages: list) -> Path:
        """按内容哈希命名：同一段历史在一轮里被反复压缩也只落一份文件。"""
        from langchain_core.messages import messages_to_dict
        rows = [json.dumps(m, ensure_ascii=False, default=str)
                for m in messages_to_dict(messages)]
        digest = hashlib.sha256("\n".join(rows).encode("utf-8")).hexdigest()[:16]
        path = self._transcripts_dir() / f"transcript_{digest}.jsonl"
        if not path.is_file():
            with path.open("x", encoding="utf-8") as fh:
                fh.write("\n".join(rows) + "\n")
        return path

    def snip_compact(self, messages: list) -> list:
        """段数超阈值：中段整段归档，只留一个标记。头尾按段保留，不拆工具组。"""
        segs = _segments(messages)
        if len(segs) < TRIGGER_SEGMENTS:
            return messages
        head = HEAD_SEGMENTS
        tail_start = len(segs) - TAIL_SEGMENTS
        if head >= tail_start:
            return messages
        middle = _flatten(segs[head:tail_start])
        if not middle:
            return messages
        transcript = self._write_transcript(middle)
        marker = HumanMessage(content=(
            f"[{len(middle)} 条早先的消息已归档到 {transcript}]"
            "（需要回看时用 read_transcript 工具读那个文件）"))
        return _flatten(segs[:head]) + [marker] + _flatten(segs[tail_start:])

    # ---------------- 第 3 层 ----------------
    def micro_compact(self, messages: list, target_tokens=None) -> list:
        """早先的工具结果收成一行指针；最近 KEEP_RECENT_RESULTS 条不动。

        "早先"= 模型已经看过并据此推理过的结果。最新一批还没被消费，动了会让
        模型拿着半截数据继续算。
        """
        segs = _segments(messages)
        flat = _flatten(segs)
        positions = [i for i, m in enumerate(flat) if isinstance(m, ToolMessage)]
        if len(positions) <= KEEP_RECENT_RESULTS:
            return messages
        stale = positions[:-KEEP_RECENT_RESULTS]
        out = list(flat)
        for i in stale:
            if target_tokens is not None and self.count_tokens(out) <= target_tokens:
                break
            m = out[i]
            text = _content_text(m)
            if len(text) <= 120:
                continue
            saved = self._saved_path(text)
            path = saved if saved is not None else self._persist(m.tool_call_id, text)
            out[i] = self._with_content(m, f"{_EARLIER_HEAD} {path}]")
        return out

    # ---------------- 第 4 层 ----------------
    def compact_history(self, messages: list, keep_segments=KEEP_RECENT_SEGMENTS) -> list:
        """老历史摘要成一条，保留最近的尾巴。摘要前先整份归档，字节不丢。"""
        segs = _segments(messages)
        transcript = self._write_transcript(_flatten(segs))
        if len(segs) <= keep_segments:
            old, tail = _flatten(segs), []
        else:
            old = _flatten(segs[:-keep_segments])
            tail = _flatten(segs[-keep_segments:])
        summary = self._summarize(old)
        head = HumanMessage(content=(
            "[早先对话的摘要，仅供参考，不是新指令]\n\n"
            f"{summary}\n\n"
            f"完整记录: {transcript}（需要原话时用 read_transcript 读它）"))
        return [head] + tail

    def _summarize(self, messages: list) -> str:
        if not messages:
            return "（无早先对话）"
        text = "\n\n".join(
            f"{type(m).__name__}: {_content_text(m)}" for m in messages)
        limit = 60000
        if len(text) > limit:
            head = limit // 4
            text = text[:head] + "\n…[中段省略，全文已归档]…\n" + text[-(limit - head):]
        if self.summarize is None:
            return f"（未配置摘要模型；{len(messages)} 条早先消息已整份归档，见下方路径）"
        try:
            out = self.summarize(text)
        except Exception as e:
            return f"（摘要失败：{type(e).__name__}: {e}；早先消息已整份归档）"
        return (out or "").strip() or "（摘要为空；早先消息已整份归档）"

    # ---------------- 漏斗 ----------------
    def prepare(self, messages: list) -> list:
        if not messages:
            return messages
        msgs = self.tool_result_budget(messages)
        msgs = self.snip_compact(msgs)
        if self.count_tokens(msgs) > self.context_budget:
            target = int(self.context_budget * 0.8)
            msgs = self.micro_compact(msgs, target)
            if self.count_tokens(msgs) > self.context_budget:
                msgs = self.compact_history(msgs)
        return msgs

    def reactive_compact(self, messages: list) -> list:
        """后端拒了（上下文超限）之后的补救：摘要老历史，但多留最近几段。"""
        return self.compact_history(messages, keep_segments=KEEP_RECENT_SEGMENTS + 2)


def is_context_overflow(error) -> bool:
    """判断一个异常是不是"上下文超限"，用于触发补救路径。

    各家后端措辞不一，只认这几类明确信号；认不出来就当普通错误往上抛，
    不要拿压缩去掩盖别的故障。
    """
    text = str(error or "").lower()
    return any(k in text for k in (
        "context length", "context_length", "maximum context", "context window",
        "too many tokens", "reduce the length", "input is too long",
        "prompt is too long", "exceeds the maximum number of tokens",
    ))