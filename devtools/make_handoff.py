# -*- coding: utf-8 -*-
"""生成交接件 `HANDOFF.local.md`：模板 + 真实地址与凭据 = 一份自洽的文档。

    python devtools/make_handoff.py                     # 默认 http://127.0.0.1:8321
    python devtools/make_handoff.py --base http://10.1.2.3:8321
    python devtools/make_handoff.py --check             # 只校验模板还填得满，不写文件

为什么要有这个脚本：**交接物必须是一份文档**，不是"读这份 md，再去翻那个 json，
再自己拼地址"。但把密钥写进版本库里的文档更糟。所以：
版本库里放**模板**（`AGENT_HANDOFF.md`，只有 `{{…}}` 占位），交付时生成**这一份**。
生成而不是手抄 —— 手抄的第二份必然漂，而漂得最狠的一定是凭据和地址这两行。
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "AGENT_HANDOFF.md"
OUT = ROOT / "HANDOFF.local.md"
PLACEHOLDERS = ("{{BASE_URL}}", "{{READ_TOKEN}}", "{{ACT_TOKEN}}")
BEGIN = "<!-- TEMPLATE-ONLY-BEGIN"
END = "<!-- TEMPLATE-ONLY-END -->"


def _strip_template_only(text: str) -> str:
    """剥掉只给仓库读者看的那一段（"这一份是模板、去跑生成器"）。

    生成件是**发给对方的**：让对方去跑你仓库里的脚本、告诉他"这只是模板"，
    等于把交接物写成半成品 —— 这一段必须整段消失，而不是留着解释。
    """
    i, j = text.find(BEGIN), text.find(END)
    if i == -1 or j == -1 or j < i:
        return text
    return (text[:i] + text[j + len(END):]).lstrip("\n")


def _stamp(text: str, base: str) -> str:
    """标题下面盖一行出生信息：哪份模板、什么时候、对着哪个地址。"""
    import time

    line = (f"> 由 `AGENT_HANDOFF.md` 于 {time.strftime('%Y-%m-%d %H:%M')} 生成"
            f"（`python devtools/make_handoff.py`）｜服务地址 {base}\n> "
            f"这份含密钥与凭据：只发给接入方，别提交进仓库、别贴公共日志。\n\n")
    nl = text.find("\n\n")
    out = text if nl == -1 else text[:nl + 2] + line + text[nl + 2:]
    return re.sub(r"\n{3,}", "\n\n", out)          # 剥完模板段留下的空洞


def _tokens(path: pathlib.Path) -> dict:
    """按 `agent_tokens.json` → 环境变量 的顺序找两把 token。"""
    out = {"read": "", "act": ""}
    if path.is_file():
        try:
            d = json.loads(path.read_text(encoding="utf-8-sig"))    # 容忍 BOM（Windows 常写）
            out["read"] = str(d.get("read") or "")
            out["act"] = str(d.get("act") or "")
        except Exception as e:                                       # noqa: BLE001
            print(f"读 {path.name} 失败：{type(e).__name__}: {e}", file=sys.stderr)
    import os
    out["read"] = out["read"] or os.environ.get("CAD_AGENT_READ_TOKEN", "")
    out["act"] = out["act"] or os.environ.get("CAD_AGENT_ACT_TOKEN", "")
    return out


def _utf8_stdout() -> None:
    """把标准流切成 UTF-8（`errors="replace"`）。

    不这么干的话：`python devtools/make_handoff.py` 在 GBK 控制台下**因为打不出 `⚠` 而崩**，
    崩溃点还在"服务连不上"那句提醒上 —— 最需要看清的话反而说不出来。
    """
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                                   # noqa: BLE001 被重定向/老版本：算了
            pass


def _alive(base: str) -> bool:
    """地址是不是真有个服务在听（不配 token 的 `hello` 就该回 200）。"""
    try:
        with urllib.request.urlopen(base.rstrip("/") + "/api/agent/hello", timeout=6) as r:
            return r.status == 200
    except Exception:                                                # noqa: BLE001
        return False


def main() -> int:
    ap = argparse.ArgumentParser(description="生成交接件 HANDOFF.local.md")
    ap.add_argument("--base", default="http://127.0.0.1:8321", help="服务地址（填进文档用）")
    ap.add_argument("--tokens", default=str(ROOT / "agent_tokens.json"))
    ap.add_argument("--out", default=str(OUT))
    ap.add_argument("--check", action="store_true", help="只检查模板与凭据是否齐，不写文件")
    args = ap.parse_args()
    _utf8_stdout()

    if not TEMPLATE.is_file():
        print(f"找不到模板：{TEMPLATE}", file=sys.stderr)
        return 1
    text = TEMPLATE.read_text(encoding="utf-8")
    missing_in_template = [p for p in PLACEHOLDERS if p not in text]
    if missing_in_template:
        print(f"模板里少了这些占位（模板被改过？生成件会缺信息）：{missing_in_template}",
              file=sys.stderr)
        return 1

    t = _tokens(pathlib.Path(args.tokens))
    empty = [k for k in ("read", "act") if not t[k]]
    if empty:
        print(f"缺 token：{empty}。配好 {args.tokens} 或设环境变量 "
              f"CAD_AGENT_READ_TOKEN / CAD_AGENT_ACT_TOKEN 再来。", file=sys.stderr)
        return 1
    if args.check:
        print(f"模板可生成：3 个占位都在、两把 token 齐备（{args.tokens}）")
        return 0

    for key, val in (("BASE_URL", args.base.rstrip("/")),
                     ("READ_TOKEN", t["read"]), ("ACT_TOKEN", t["act"])):
        text = text.replace("{{" + key + "}}", val)
    text = _stamp(_strip_template_only(text), args.base.rstrip("/"))

    leftover = sorted(set(re.findall(r"\{\{[^}]*\}\}", text)))
    if leftover:
        print(f"还有没被替换的占位，不写出：{leftover}", file=sys.stderr)
        return 1
    if "TEMPLATE-ONLY" in text:
        print("模板专属段没剥干净，不写出", file=sys.stderr)
        return 1

    out = pathlib.Path(args.out)
    out.write_text(text, encoding="utf-8")
    print(f"写了 {out.name}（{len(text)} 字）｜地址 {args.base}｜"
          f"read …{t['read'][-6:]}｜act …{t['act'][-6:]}")
    if _alive(args.base):
        print("服务在线：这份交接件现在就能用。")
    else:
        print(f"⚠ {args.base} 现在连不上 —— 先起服务（或在 qwen 环境 uvicorn 起 8321），"
              f"否则对方拿到的是打不开的地址。")
    print("提醒：这份含密钥，已在 .gitignore 里；只发给接入方，别提交、别贴公共日志。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
