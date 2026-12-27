# -*- coding: utf-8 -*-
"""工具权限策略：一处声明元数据，执行前一道判断。

为什么要有这一层：对话链路原来是 ToolNode 拿到什么就执行什么，没有批准点。
"哪些工具会改东西"靠人记，而 ZWCAD 的删改落在用户自己的图纸上、不可回滚。

口径：
    · 每个工具声明 `{readonly, requires_confirm}`，**只读子集由过滤自动得出**，
      不再靠人工筛表（`readonly_subset`）。
    · 执行前只有一道 `check()`，返回放行/拒绝 + 理由。拒绝也要产出 ToolMessage，
      否则那个 tool_call 没人应答，下一轮请求会被后端判成非法历史。

三档模式：
    auto     默认，与既有行为一致：写类工具照常执行。不可逆操作（requires_confirm）
             在**接上确认通道后**于本档也会先问人；没通道时放行，不改变今天的行为。
    readonly 只放行只读工具，其余一律拒绝（观测用的会话/凭证该走这档）。
    confirm  写类工具执行前问人。**没有 approver 时失败即关闭**（拒绝），
             不静默放行——既然显式选了"要确认"，就不能在问不到人时偷偷动手。

`requires_confirm` 标的是**不可逆地改动用户已有数据**的操作：删图元、改已有图元
属性、删长期记忆。新增图元不算——那正是用户要它干的活。
"""

from __future__ import annotations

# name -> (readonly, requires_confirm)
TOOL_META = {
    # ---- 对话侧：只读 ----
    "load_drawing": (True, False),      # 只把磁盘内容读进内存，不写盘
    "analyze_drawing": (True, False),
    "present": (True, False),           # 只声明交付，不动文件
    "lookup_noun": (True, False),
    "load_skill": (True, False),
    "calculate_distance": (True, False),
    "calculate_angle": (True, False),
    "compare_values": (True, False),
    "list_uploads": (True, False),
    "read_uploaded_image": (True, False),
    "read_tool_result": (True, False),
    "read_transcript": (True, False),
    "memory_search": (True, False),
    # ---- 对话侧：写 ----
    "init_drawing": (False, False),     # 会丢掉当前未保存的文档
    "draw_line": (False, False),
    "create_circle": (False, False),
    "draw_arc": (False, False),
    "draw_regular_polygon": (False, False),
    "draw_regular_star": (False, False),
    "draw_pinwheel": (False, False),
    "save_drawing": (False, False),
    "write": (False, False),
    "memory_store": (False, False),
    "memory_delete": (False, True),     # 删用户的长期记忆，不可逆
    # ---- ZWCAD：只读 / 视图 ----
    "zwcad_status": (True, False),
    "zwcad_list_documents": (True, False),
    "zwcad_get_entity_info": (True, False),
    "zwcad_export_document": (True, False),   # 默认 snapshot；native 见 effective_meta
    "zwcad_zoom_extents": (True, False),
    "zwcad_zoom_to_entity": (True, False),
    "zwcad_regen": (True, False),
    "zwcad_activate_document": (True, False),  # 只切活动文档，不动图元
    # ---- ZWCAD：写 ----
    "zwcad_open_document": (False, False),
    "zwcad_add_line": (False, False),
    "zwcad_add_lwpolyline": (False, False),
    "zwcad_add_circle": (False, False),
    "zwcad_add_arc": (False, False),
    "zwcad_add_linear_dimension": (False, False),
    "zwcad_set_entity_color": (False, True),
    "zwcad_set_entity_line_weight": (False, True),
    "zwcad_delete_entity": (False, True),
}

MODES = ("auto", "readonly", "confirm")
DEFAULT_MODE = "auto"

# 未声明的工具按"会改东西"对待：宁可多挡一次，也不要把陌生工具当只读放过去。
_UNKNOWN = (False, False)


def meta_for(name: str) -> dict:
    readonly, confirm = TOOL_META.get(str(name or ""), _UNKNOWN)
    return {"readonly": bool(readonly), "requires_confirm": bool(confirm),
            "declared": str(name or "") in TOOL_META}


def effective_meta(name: str, args: dict) -> dict:
    """按实参修正元数据。

    `zwcad_export_document` 默认 snapshot（无副作用），但 mode=native 走 ZWCAD
    SaveAs，会改用户文档的保存路径——那一下就不是只读了。
    """
    meta = meta_for(name)
    if name == "zwcad_export_document":
        mode = str((args or {}).get("mode") or "snapshot").strip().lower()
        if mode == "native":
            meta = dict(meta, readonly=False)
    return meta


def readonly_subset(tools) -> list:
    """从工具表里过滤出只读子集。声明是唯一真源，不再人工筛。"""
    return [t for t in tools if meta_for(getattr(t, "name", "")).get("readonly")]


def undeclared(tools) -> list:
    """挂了但没声明元数据的工具名。守门测试用它盯住"加了工具忘了声明"。"""
    return sorted({getattr(t, "name", "") for t in tools
                   if not meta_for(getattr(t, "name", ""))["declared"]})


def check(name: str, args: dict, mode: str = DEFAULT_MODE, approver=None) -> tuple:
    """执行前唯一的一道判断。返回 (放行?, 理由)。

    approver: 可调用 fn(name, args) -> bool。只在需要确认时被调用；
              需要确认却没有 approver 时**拒绝**（失败即关闭）。
    """
    if mode not in MODES:
        return False, f"未知的权限模式 {mode!r}（可用：{'/'.join(MODES)}）"
    meta = effective_meta(name, args)

    if mode == "readonly" and not meta["readonly"]:
        return False, (f"当前会话是只读模式，{name} 会改动数据，已拒绝。"
                       "需要动手请切到可写模式。")

    needs_confirm = meta["requires_confirm"] or (mode == "confirm" and not meta["readonly"])
    if needs_confirm:
        if approver is None:
            if mode == "confirm":
                return False, (f"{name} 需要用户确认，但当前没有接确认通道，已拒绝（失败即关闭）。"
                               "不要重试同一个调用；改用只读手段，或告诉用户这一步需要他批准。")
            # auto 档没有确认通道：保持既有行为放行。requires_confirm 的声明不是摆设——
            # 通道一接上，这些不可逆操作在 auto 档也会先问人（见下面 approver 分支）。
            return True, ""
        try:
            ok = bool(approver(name, args))
        except Exception as e:
            return False, f"{name} 的确认过程出错（{type(e).__name__}: {e}），已拒绝。"
        if not ok:
            return False, f"用户没有批准 {name}，已拒绝。不要重试，按用户的意见改做法。"
    return True, ""