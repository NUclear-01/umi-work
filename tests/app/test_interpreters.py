"""应用层解释器槽位解析测试：槽位表、环境变量覆盖、错误提示与 resolve_path 注入值。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from host import config_store, interpreters


class InterpreterSlotTests(unittest.TestCase):
    def test_configured_slots_resolve_and_unknown_raises(self):
        py = sys.executable
        cfg = {"default_python_slot": "occ_env", "pythons": {"occ_env": py, "other": py}}
        with patch.object(config_store, "merged", return_value=cfg), patch.object(config_store, "local_doc", return_value={"pythons": cfg["pythons"]}):
            self.assertEqual(interpreters.default_slot_name(), "occ_env")
            self.assertEqual(interpreters.resolve_path("occ_env"), py)
            self.assertEqual(interpreters.resolve_path("other"), py)
            self.assertEqual(interpreters.resolve_path(""), py)
            with self.assertRaises(ValueError) as ctx:
                interpreters.resolve_path("nonexistent_slot")
            self.assertIn("occ_env", str(ctx.exception))

    def test_configured_missing_file_for_named_slot_raises(self):
        cfg = {"default_python_slot": "broken", "pythons": {"broken": "C:/definitely/not/here/python.exe"}}
        with patch.object(config_store, "merged", return_value=cfg):
            with self.assertRaises(ValueError):
                interpreters.resolve_path("broken")

    def test_env_var_overrides_slot(self):
        with tempfile.TemporaryDirectory() as td:
            fake_exe = Path(td) / "python.exe"
            fake_exe.write_bytes(b"")
            slot = "custom_occ"
            env_name = interpreters.env_var_for(slot)
            cfg = {"default_python_slot": slot, "pythons": {slot: sys.executable}}
            with patch.object(config_store, "merged", return_value=cfg), patch.dict(os.environ, {env_name: str(fake_exe)}):
                r = interpreters.resolve(slot)
                self.assertEqual(Path(r["path"]), fake_exe)
