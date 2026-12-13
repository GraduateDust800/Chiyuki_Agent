"""``execute_python_code`` can append code to the most recent script.

Building a script in stages (imports → helpers → main logic) should leave
everything in one runnable file instead of scattering fragments.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from src.tools import ToolRegistry

from plugins.code_exec import main as code_exec


class _Ctx:
    def __init__(self, registry):
        self.tool_registry = registry
        self.hook_manager = None


def _registry() -> ToolRegistry:
    registry = ToolRegistry(record_usage=False)
    code_exec.CodeExecPlugin().on_load(_Ctx(registry))
    return registry


class ContinuePreviousTest(unittest.TestCase):
    def setUp(self):
        self._orig_dir = code_exec._CODE_DIR
        self._tmp = tempfile.TemporaryDirectory()
        code_exec._CODE_DIR = Path(self._tmp.name)

    def tearDown(self):
        code_exec._CODE_DIR = self._orig_dir
        self._tmp.cleanup()

    def test_default_creates_new_file(self):
        """Without the flag a brand-new file is produced."""
        registry = _registry()
        result = json.loads(registry.execute(
            "execute_python_code", {"code": "print(1)"}))
        self.assertFalse(result["appended"])
        self.assertNotIn("previous_size", result)
        files = list(code_exec._CODE_DIR.glob("generated_*.py"))
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].read_text(), "print(1)")

    def test_continue_appends_to_latest(self):
        """The most recently modified file grows, with a blank line separator."""
        registry = _registry()
        r1 = json.loads(registry.execute(
            "execute_python_code", {"code": "import os"}))
        self.assertFalse(r1["appended"])
        first = Path(r1["saved_to"])

        r2 = json.loads(registry.execute(
            "execute_python_code",
            {"code": "print(os.getcwd())", "continue_previous": True}))
        self.assertTrue(r2["appended"])
        self.assertEqual(r2["previous_size"], len("import os"))
        self.assertEqual(r2["saved_to"], str(first))

        content = first.read_text()
        self.assertIn("import os", content)
        self.assertIn("print(os.getcwd())", content)
        self.assertIn("\n\n", content)
        # No extra file was created.
        self.assertEqual(len(list(code_exec._CODE_DIR.glob("generated_*.py"))), 1)

    def test_continue_picks_the_latest_by_mtime(self):
        """If several files exist, the newest one wins."""
        registry = _registry()
        r1 = json.loads(registry.execute(
            "execute_python_code", {"code": "a = 1"}))
        # Force a short gap so the second file is strictly newer.
        import time
        time.sleep(0.05)
        r2 = json.loads(registry.execute(
            "execute_python_code", {"code": "b = 2"}))
        latest = Path(r2["saved_to"])

        r3 = json.loads(registry.execute(
            "execute_python_code",
            {"code": "c = 3", "continue_previous": True}))
        self.assertTrue(r3["appended"])
        self.assertEqual(r3["saved_to"], str(latest))
        self.assertIn("c = 3", latest.read_text())

    def test_continue_fallback_when_no_previous(self):
        """An empty directory falls back to creating a new file."""
        registry = _registry()
        result = json.loads(registry.execute(
            "execute_python_code",
            {"code": "print(1)", "continue_previous": True}))
        self.assertFalse(result["appended"])
        self.assertNotIn("previous_size", result)
        files = list(code_exec._CODE_DIR.glob("generated_*.py"))
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].read_text(), "print(1)")

    def test_multiple_appends_stack(self):
        """Several consecutive calls all land in the same file."""
        registry = _registry()
        json.loads(registry.execute(
            "execute_python_code", {"code": "x = 1"}))
        json.loads(registry.execute(
            "execute_python_code",
            {"code": "y = 2", "continue_previous": True}))
        r3 = json.loads(registry.execute(
            "execute_python_code",
            {"code": "z = 3", "continue_previous": True}))
        self.assertTrue(r3["appended"])
        content = Path(r3["saved_to"]).read_text()
        self.assertIn("x = 1", content)
        self.assertIn("y = 2", content)
        self.assertIn("z = 3", content)
        self.assertEqual(len(list(code_exec._CODE_DIR.glob("generated_*.py"))), 1)


class SchemaTest(unittest.TestCase):
    def test_continue_previous_is_an_optional_boolean(self):
        definition = _registry().get("execute_python_code").to_openai_format()
        parameters = definition["function"]["parameters"]
        self.assertEqual(
            parameters["properties"]["continue_previous"]["type"], "boolean")
        self.assertNotIn("continue_previous", parameters["required"])


if __name__ == "__main__":
    unittest.main()
