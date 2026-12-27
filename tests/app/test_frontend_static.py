"""前端静态红线测试：logo/symbol 资产原样、无旧单文件引用、ESM 语法与相对 import 路径有效。"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "task"))

from tests.support import REPO_ROOT

STATIC = REPO_ROOT / "host" / "static"

EXPECTED_SYMBOLS = {
    "i-warn", "i-x", "i-check", "i-check-circle", "i-info", "i-hourglass", "i-stop", "i-pause",
    "i-play", "i-repeat", "i-undo", "i-bot", "i-layers", "i-scale", "i-pen", "i-flag", "i-user",
    "i-bulb", "i-trend", "i-chart", "i-monitor", "i-wrench", "i-think", "i-calc", "i-box", "i-doc",
    "i-sparkle", "i-search", "i-cpu",
    "i-gear", "i-eye", "i-eye-off", "i-download", "i-import", "i-copy", "i-clipboard", "i-trash",
    "i-pin", "i-clip", "i-help", "i-globe", "i-code", "i-palette", "i-image", "i-eraser",
    "i-arrow-down", "i-link", "i-chev-left", "i-chev-right", "i-receipt",
}


class FrontendStaticTests(unittest.TestCase):
    def test_symbols_and_logos_preserved(self):
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        syms = set(re.findall(r'<symbol\s+[^>]*id="([^"]+)"', html))
        self.assertEqual(syms, EXPECTED_SYMBOLS)
        sprite_match = re.search(r'<svg xmlns="http://www\.w3\.org/2000/svg"[^>]*>(.*?)</svg>\s*(?=<div|<!--|$)', html, re.S)
        svg_blocks = re.findall(r'<svg[^>]*style="display:none[^"]*"[^>]*>(.*?)</svg>', html, re.S)
        sprite_html = svg_blocks[0] if svg_blocks else (sprite_match.group(1) if sprite_match else "")
        self.assertNotIn("<image", sprite_html)
        self.assertNotIn(".png", sprite_html)
        for logo_file in ("umi-logo-orbit-refined.png", "umi-logo-orbit-refined.svg",
                          "umi-logo-orbit-gray.svg", "umi-logo-still-gray.svg"):
            self.assertTrue((STATIC / "icons" / logo_file).is_file(), f"缺 logo 文件 {logo_file}")
        self.assertIn("/umi-logo-orbit-refined.png", html)

    def test_no_inline_handlers_and_esm_entry(self):
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r'\son(?:click|change|input|submit|load)=', html))
        self.assertIn('type="module"', html)
        self.assertIn("/js/main.js", html)
        self.assertNotIn("/app.js", html)
        self.assertFalse((STATIC / "app.js").exists(), "旧 app.js 应已删除")

    def test_esm_syntax_and_relative_imports_resolve(self):
        node = shutil.which("node")
        self.assertIsNotNone(node, "需要 node 进行 ESM 语法检查")
        js_dir = STATIC / "js"
        files = sorted(js_dir.rglob("*.js"))
        self.assertGreater(len(files), 5)
        bad_syntax, bad_imports = [], []
        for f in files:
            src = f.read_text(encoding="utf-8")
            r = subprocess.run([node, "--input-type=module", "--check"], input=src,
                               text=True, capture_output=True, encoding="utf-8")
            if r.returncode != 0:
                bad_syntax.append(f"{f.relative_to(STATIC)}: {r.stderr[:200]}")
            for m in re.finditer(r'''(?:from|import)\s+["'](\.[^"']+)["']''', src):
                target = (f.parent / m.group(1)).resolve()
                if not target.is_file():
                    bad_imports.append(f"{f.relative_to(STATIC)} -> {m.group(1)}")
        self.assertEqual(bad_syntax, [], "\n".join(bad_syntax))
        self.assertEqual(bad_imports, [], "\n".join(bad_imports))

    def test_user_account_controls_inside_settings_not_sidebar(self):
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("user-badge-row", html.split('id="settingsModal"')[0], "左下侧栏不应常驻账号徽标与退出按钮")
        settings_part = html.split('id="settingsModal"')[1].split('id="taskInputModal"')[0]
        self.assertIn('id="userBadge"', settings_part)
        self.assertIn('id="logoutBtn"', settings_part)

    def test_form_explanations_live_in_help_popovers_not_surface(self):
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        js = (STATIC / "js" / "forms.js").read_text(encoding="utf-8")
        self.assertIn("form-help-btn", js)
        self.assertIn("form-help-popover", js)
        self.assertNotIn("task-form-hint", js, "字段 hint 不得平铺在表单表面，应进 ? 弹层")
        self.assertNotIn('el("div", "form-page-intro', js, "页/节 intro 不得作为大段文字平铺")
        self.assertNotIn("task-form-note", html, "底部草稿恢复说明不应平铺在操作栏")

        from framework import api as fw
        prev_ports = fw.get_ports()
        try:
            fw.discover_tasks(force=True)
            schema = fw.load_form_schema(fw.get_task("demo_budget_split"))
        finally:
            fw.configure_ports(prev_ports)
        for page in schema["pages"]:
            for sec in page.get("sections") or []:
                self.assertFalse(str(sec.get("intro", "")).startswith("配图："), "配图必须走 image 渲染，不能当路径文字显示")
            for f in page.get("fields") or []:
                self.assertNotIn("docs/", str(f.get("hint") or ""))


if __name__ == "__main__":
    unittest.main()
