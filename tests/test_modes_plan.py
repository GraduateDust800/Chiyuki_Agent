"""Plan mode: read-only tool set plus a deliberately constrained shell.

Plan mode now exposes ``execute_shell`` so the model can inspect the workspace
and unpack user-uploaded archives into a temporary directory. The contract is
"read-only": write tools stay hidden and the mode prompt forbids modifying the
project. These tests pin both halves so a later cleanup cannot silently widen
the mode.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from src.modes import ModeManager


class PlanModeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        # An empty store: only the built-in modes are loaded.
        store = Path(self._tmp.name) / "modes.json"
        manager = ModeManager(store_path=str(store))
        self.mode = manager.get("plan")
        self.assertIsNotNone(self.mode)

    def tearDown(self):
        self._tmp.cleanup()

    def test_plan_allows_read_only_inspection(self):
        for name, plugin in (
            ("read_file", "file_ops"),
            ("grep", "file_ops"),
            ("glob", "file_ops"),
            ("list_files", "file_ops"),
            ("kb_search", "knowledge_base"),
            ("web_search", "web_search"),
        ):
            self.assertTrue(self.mode.allows_tool(name, plugin), name)

    def test_plan_exposes_shell_tool(self):
        self.assertTrue(self.mode.allows_plugin("shell"))
        self.assertTrue(self.mode.allows_tool("execute_shell", "shell"))

    def test_plan_still_hides_write_and_code_tools(self):
        self.assertFalse(self.mode.allows_tool("write_file", "file_ops"))
        self.assertFalse(self.mode.allows_tool("edit_file", "file_ops"))
        self.assertFalse(self.mode.allows_tool("pip_install", "code_exec"))
        self.assertFalse(self.mode.allows_plugin("code_exec"))
        self.assertFalse(self.mode.allows_tool("execute_python_code", "code_exec"))
        self.assertFalse(self.mode.allows_plugin("computer_control"))

    def test_plan_prompt_keeps_the_read_only_contract(self):
        prompt = self.mode.prompt.lower()
        self.assertIn("execute_shell", prompt)
        self.assertIn("temporary directory", prompt)
        self.assertIn("do not modify project files", prompt)


if __name__ == "__main__":
    unittest.main()
