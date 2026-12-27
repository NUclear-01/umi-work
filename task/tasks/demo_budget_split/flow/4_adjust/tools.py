# -*- coding: utf-8 -*-
"""第 4 步的工具：**人在环的三种问法**都在这里。

| 工具 | 用的门面 | 什么时候用它 |
|---|---|---|
| `ask_human` | `io.checkpoint(mode="choice")` | 有明确几个走向让人按（接受 / 要改 / 说停） |
| `ask_amount` | `io.ask_number(is_int=True)` | 只缺**一个数**（"改成多少元"） |
| `ask_change` | `io.ask_form(Record.form_fields())` | 一次要收齐**几个相关值**，别让来回问三遍 |
| `show_plan` | —— 只读 | 模型要复述现状时读，不算交卷 |
| `submit` | 写 `state` + 置 `env` 标记 | 唯一交卷出口 |
| `abort` | 抛异常 | 人说停：停下是**失败态**，不许包装成"完成" |

三条纪律：

1. **问人要走门面**（`io`），别自己 print：这样前端才有那张"待答的卡"，中止也才进得来。
2. **人给的数不许模型加工**：原样收下来，判据在第 5 步按程序口径再过一遍。
3. **交卷写进 `state`**（框架拿 `state` 当契约补丁的底座），标记放 `env`；
   `io` 是每步一份的门面，**不许存到 env 上**（那是跨步单例，会串）。

`contract.py` 住在以数字开头的目录里，不是合法包名 —— 所以按路径载，
这正是 `framework.api.load_sibling` 存在的理由（别抄一份 loader）。
"""

from __future__ import annotations

import json

from framework.api import ToolSpec, load_sibling

RECORD = load_sibling(__file__, "contract.py").RECORD


def _ok(**kw) -> str:
    return json.dumps(kw, ensure_ascii=False, default=str)


def _pick(resp):
    """人在环的回复形状不统一（有的回 dict、有的回裸值），这里收一次。"""
    return resp.get("value") if isinstance(resp, dict) else resp


def _form_values(resp) -> dict:
    """`ask_form` 的两种回法都认：`{"value": {字段…}}`（真 ctx）或直接给字段字典（假件）。"""
    val = resp.get("value") if isinstance(resp, dict) else None
    if isinstance(val, dict):
        return val
    return dict(resp) if isinstance(resp, dict) else {}


def make_tools(data, env, io=None) -> list:
    data = dict(data or {})
    alloc = dict(data.get("alloc") or {})
    rows = list(alloc.get("rows") or [])

    def _plan_text() -> list:
        return [f"{i}. {r.get('unit')}：{r.get('amount')} 元" for i, r in enumerate(rows, 1)]

    def _show(args, state):
        return _ok(rows=_plan_text(), clean=bool(alloc.get("clean")),
                   reasons=list(alloc.get("reasons") or []),
                   hint="只读事实：要复述数字就照这里抄，不要自己算")

    def _ask_human(args, state):
        if io is not None:
            io.check_stop()
        ng = ("\n（程序判它不合格：" + "；".join(alloc.get("reasons") or []) + "）"
              if not alloc.get("clean") else "")
        ans = io.checkpoint(
            "这一版分配你看行不行：\n" + "\n".join(_plan_text()) + ng,
            mode="choice",
            options=[{"value": "1", "label": "1  接受这一版，不用改"},
                     {"value": "2", "label": "2  要改某一份（接着说改哪份、改成多少）"},
                     {"value": "3", "label": "3  先别定，停下"}]) if io is not None else ""
        return _ok(answer=str(_pick(ans) or ""),
                   hint="归类：接受 → submit(which=0)；要改 → 问清后 submit(which, amount)；"
                        "说停 → abort(reason=原话)")

    def _ask_amount(args, state):
        which = int((args or {}).get("which") or 0)
        got = io.ask_number(f"第 {which} 份改成多少元？", default=0, is_int=True) \
            if io is not None else 0
        return _ok(which=which, amount=int(_pick(got) or 0), hint="这是人给的数，原样用")

    def _ask_change(args, state):
        got = io.checkpoint(
            "一次说清：改第几份、改成多少", mode="form",
            form_schema={"title": "修改分配", "layout": "flat", "pages": [
                {"title": "修改分配", "fields": [
                    {"key": "which", "label": "要改第几份（0=不改）", "type": "number",
                     "default": 0, "min": 0, "max": 99},
                    {"key": "amount", "label": "改成多少 (元)", "type": "number",
                     "default": 0, "min": 0, "max": 10000000},
                ]}]},
            base_values={"which": 0, "amount": 0},
        ) if io is not None else {}
        val = _form_values(got)
        return _ok(which=int(val.get("which") or 0), amount=int(val.get("amount") or 0),
                   hint="which=0 表示人其实没要改")

    def _submit(args, state):
        which = int((args or {}).get("which") or 0)
        amount = int((args or {}).get("amount") or 0)
        note = str((args or {}).get("note") or "").strip()
        state["which"], state["amount"] = which, amount      # 交卷＝写进契约补丁的底座
        env.submitted, env.note = True, note                 # 标记放 env（stop_when 读它）
        if io is not None:
            io.progress("人已交卷：" + (f"第 {which} 份 → {amount} 元" if which else "不改"),
                        "human")
        return _ok(ok=True)

    def _abort(args, state):
        reason = str((args or {}).get("reason") or "").strip() or "人要求停下"
        raise RuntimeError(f"按人的意思停下：{reason}（这一版不交付）")

    return [
        ToolSpec(name="show_plan", description="看当前分配表（带序号，只读）。",
                 parameters={"type": "object", "properties": {}}, fn=_show),
        ToolSpec(name="ask_human", description="把人这一轮的原话拿回来（选项式）。",
                 parameters={"type": "object", "properties": {}}, fn=_ask_human),
        ToolSpec(name="ask_amount",
                 description="只缺一个数时用它：问第 which 份改成多少元。",
                 parameters={"type": "object",
                             "properties": {"which": {"type": "integer", "description": "序号"}},
                             "required": ["which"]}, fn=_ask_amount),
        ToolSpec(name="ask_change",
                 description="一次收齐两件事：改第几份、改成多少（表单式，别来回问三遍）。",
                 parameters={"type": "object", "properties": {}}, fn=_ask_change),
        ToolSpec(name="submit",
                 description="交卷：不改就 which=0；改就 which=序号、amount=新数额。",
                 parameters={"type": "object",
                             "properties": {"which": {"type": "integer"},
                                            "amount": {"type": "integer"},
                                            "note": {"type": "string"}},
                             "required": ["which"]}, fn=_submit),
        ToolSpec(name="abort", description="人说停：立刻停下（失败态，别替他拍板）。",
                 parameters={"type": "object",
                             "properties": {"reason": {"type": "string"}},
                             "required": ["reason"]}, fn=_abort),
    ]
