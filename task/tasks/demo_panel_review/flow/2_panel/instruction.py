# -*- coding: utf-8 -*-
"""每轮给每个角色的指令（`collab.instruction`）。

不给这个钩子时，框架有一套默认措辞（`collab.py::_default_instruction`：目标 + 当前产出 +
事实卡 + 最近三轮发言）。写它只有一个理由：**这个角色该看什么、以什么口径看**，
是任务自己的领域判断，不该由框架代拟。

框架递来的是**一个 bundle dict**（不是位置参数）：

    role / role_name / round / transcript / payload / card / data / step

两个现场记下的接口小坑（写示例就是为了把它们撞出来）：

* bundle 里**没有 `goal`** —— 目标要从 `bundle["step"].collab.goal` 取（下面这么干了）。
  默认指令能直接用 `spec.goal`，自定义指令却只能绕到 step 上，这条不对称值得在框架里抹平。
* `card` 是**上一轮的**卡片（本轮还没判），所以主笔看到的是"上一版为什么不行"，
  不是"这一版行不行" —— 别在文案里把它写成本轮结论。

还有一条纪律：这里**不许出现分数或结论**，那是 `gate` 的活。
"""

from __future__ import annotations


def for_role(bundle: dict) -> str:
    bundle = bundle or {}
    name = str(bundle.get("role_name") or "")
    rnd = int(bundle.get("round") or 1)
    payload = bundle.get("payload")
    card = bundle.get("card")
    transcript = list(bundle.get("transcript") or [])
    step = bundle.get("step")
    goal = str(getattr(getattr(step, "collab", None), "goal") or "").strip()

    head = [f"第 {rnd} 轮。你是「{name}」。"]
    if goal:
        head.append("目标：" + goal)
    if payload is not None:
        head.append(f"当前版本：{payload.get('顺序')}｜理由：{payload.get('为什么')}")
    if card is not None:
        head.append("上一版的闸门事实卡（分数由程序算，你不许改分）：\n" + _render(card))

    if name == "主笔":
        for item in transcript[-2:]:
            if item.get("role") != "主笔" and item.get("submit"):
                head.append(f"{item.get('role')} 上一轮说：{item.get('submit')}")
        head.append("改一版就用 主笔_submit 交（顺序 + 为什么）；没改动就别交。")
    else:
        head.append("只提一条可执行的修改建议；不要打分、不要替主笔改。"
                    f"用 {name}_submit 交「通过」「意见」。")
    return "\n".join(head)


def _render(card) -> str:
    render = getattr(card, "render", None)
    return str(render()) if callable(render) else str(card)
