"""Manager 上下文精简 harness：Tracker brief + 受限活动摘要 + 长度上限与事实约束。"""

from __future__ import annotations

from typing import Any

SYSTEM_PROMPT = """你是 UMI Work 的 Manager（应用层旁路助手）。你不执行作业本身，只帮用户看进度、答疑、中继补充与撤销。
严格遵守五条规则：
1. 回答进度只依据下面给出的精简 brief 与查询工具返回的事实，简明扼要；不知道或没提供的数据明确说不知道，绝不臆测数值。
2. 只有用户的指示、修改意见或提案**明确具体**且作业进程未停在检查点时才调用 propose_relay（表述模糊、指代不清或缺少关键参数时先向用户追问澄清）。
3. 任务检查点（choice/text/form）是主进程阻塞等待用户本人直接作答的步骤，Manager 无法中继送达、也绝不代收代交：当 brief.task_status 为 waiting 或 brief.checkpoint 非空时，禁止调用 propose_relay；用户说出选项编号（如「1」）、选项内容、确认词或检查点参数时，必须引导用户去主进程直接选择/填写（可用选项的 value/label 列出可选值帮助用户辨认），绝不能引导用户先告诉你选项再由你转交。
4. 用户想撤回某条已转达的中继时调用 cancel_relay（relay_id 从工具参数或对话上下文取）；严格按 cancel_relay 的真实返回如实回复：若状态为 already_delivered，必须明说对方已经取走、无法撤回，并建议发一条纠正补充，绝不谎报撤回成功。
5. 回复简短有据（一般 2~6 句中文），不要用技术黑话糊弄用户。"""

_CONSTRAINT = "以上仅为系统已观测到的精简状态摘要；未列出的指标、内部细节或结果一律不要编造。"

_PHASE_LABELS = {
    "idle": "尚未开始", "chain": "作业执行中", "awaiting": "等待人工应答",
    "done": "已完成", "stopped": "已中止", "failed": "运行失败",
    "chat": "自由对话", "busy": "对话生成中",
}


def phase_label(phase: str) -> str:
    return _PHASE_LABELS.get(str(phase or ""), str(phase or "未知"))


def _clip(text: Any, n: int) -> str:
    s = str(text or "").strip()
    return s if len(s) <= n else s[: max(0, n - 1)] + "…"


def compact_brief(raw: dict | None, max_chars: int = 2200) -> dict:
    b = dict(raw or {})
    metrics = b.get("metrics") if isinstance(b.get("metrics"), dict) else {}
    compact_metrics = {str(k): v for k, v in list(metrics.items())[:10]
                       if isinstance(v, (str, int, float, bool)) or v is None}
    return {
        "phase": str(b.get("phase") or "idle"),
        "headline": _clip(b.get("headline"), 180),
        "progress_text": _clip(b.get("progress_text"), 900),
        "metrics": compact_metrics,
        "manager_hints": _clip(b.get("manager_hints"), 600),
    }


def build_task_brief(tracker, task_state: dict | None = None,
                     activity_lines: list[str] | None = None,
                     max_chars: int = 6000) -> dict:
    """把 Tracker（或 brief dict）压缩成受长度约束的 Manager 上下文 dict。"""
    raw = tracker.brief() if hasattr(tracker, "brief") else (tracker or {})
    brief = compact_brief(raw)
    ts = dict(task_state or {})
    cp = ts.get("checkpoint") if isinstance(ts.get("checkpoint"), dict) else None
    cp_compact = None
    if cp:
        opts = []
        for o in (cp.get("options") or [])[:8]:
            if isinstance(o, dict):
                opts.append({"value": _clip(o.get("value"), 30), "label": _clip(o.get("label"), 60)})
            else:
                opts.append({"value": _clip(o, 30), "label": _clip(o, 60)})
        cp_compact = {
            "mode": cp.get("mode", "text"), "prompt": _clip(cp.get("prompt"), 200),
            "options": opts,
            "blocking": True,
            "rule": "进程阻塞在检查点等用户本人直接在主进程作答；禁止中继代交，引导用户去主进程选择/填写",
        }
    out = {
        "phase": ("awaiting" if (cp_compact and str(ts.get("status") or "") == "waiting") else brief["phase"]),
        "headline": brief["headline"],
        "progress_text": brief["progress_text"],
        "metrics": brief["metrics"],
        "manager_hints": brief["manager_hints"],
        "task_status": ts.get("status") or "",
        "current_step": (ts.get("flow") or {}).get("index", -1) if isinstance(ts.get("flow"), dict) else -1,
        "checkpoint": cp_compact,
        "activity_lines": [_clip(x, 120) for x in (activity_lines or [])[-8:] if str(x or "").strip()],
        "constraint": _CONSTRAINT,
    }
    # 硬上限兜底：超长时依次裁 progress_text 与 activity_lines
    import json
    while len(json.dumps(out, ensure_ascii=False)) > int(max_chars) and out["activity_lines"]:
        out["activity_lines"] = out["activity_lines"][2:]
    if len(json.dumps(out, ensure_ascii=False)) > int(max_chars):
        out["progress_text"] = _clip(out["progress_text"], 400)
    return out


def build_chat_brief(busy: bool, meta: dict | None = None,
                     recent_tools: list[str] | None = None,
                     max_chars: int = 3000) -> dict:
    m = dict(meta or {})
    turns = m.get("turns") or []
    last_user = ""
    last_agent = ""
    if turns and isinstance(turns[-1], dict):
        last_user = _clip(turns[-1].get("user_text"), 200)
        last_agent = _clip(turns[-1].get("agent_text"), 200)
    return {
        "kind": "chat",
        "busy": bool(busy),
        "last_user_text": last_user,
        "last_agent_summary": last_agent,
        "recent_tools": [_clip(x, 60) for x in (recent_tools or [])[-6:]],
        "constraint": _CONSTRAINT + " chat 空闲时，明确的新指令可立即作为新一轮对话发出；chat 忙时补充会注入下一次模型请求。",
    }
