"""Tool schemas must be acceptable to strict providers (Gemini).

Gemini validates ``function_declarations[*].parameters`` before generation and
rejects the whole request when an array node has no ``items``::

    * GenerateContentRequest.tools[0].function_declarations[22]
      .parameters.properties[ops].items: missing field.

OpenAI / DeepSeek tolerate that shape, so a toolset that worked everywhere else
starts failing as soon as it is routed through a Gemini endpoint. MCP servers
are the usual source (AgentLoops' ``project_patch`` publishes
``ops: {"type": "array"}``).

Run with::

    python -m unittest tests.test_tool_schema_sanitizer -v
"""
from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.tools import ToolDef, sanitize_tool_schema  # noqa: E402


def _noop(**_kwargs) -> str:
    return ""


class SanitizeToolSchemaTests(unittest.TestCase):
    def test_array_without_items_gets_items(self):
        schema = {"type": "object", "properties": {"ops": {"type": "array"}}}
        out = sanitize_tool_schema(schema)
        self.assertEqual(out["properties"]["ops"], {"type": "array", "items": {}})

    def test_existing_items_are_preserved(self):
        schema = {
            "type": "object",
            "properties": {"tags": {"type": "array", "items": {"type": "string"}}},
        }
        out = sanitize_tool_schema(schema)
        self.assertEqual(out["properties"]["tags"]["items"], {"type": "string"})

    def test_arrays_nested_in_items_and_properties_are_fixed(self):
        schema = {
            "type": "object",
            "properties": {
                "groups": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"members": {"type": "array"}},
                    },
                },
            },
        }
        out = sanitize_tool_schema(schema)
        members = out["properties"]["groups"]["items"]["properties"]["members"]
        self.assertEqual(members, {"type": "array", "items": {}})

    def test_any_of_branches_are_walked(self):
        schema = {
            "type": "object",
            "properties": {
                "value": {
                    "anyOf": [
                        {"type": "array"},
                        {"type": "string"},
                    ]
                }
            },
        }
        out = sanitize_tool_schema(schema)
        self.assertEqual(out["properties"]["value"]["anyOf"][0]["items"], {})

    def test_bare_array_type_is_normalized(self):
        self.assertEqual(sanitize_tool_schema("array"),
                         {"type": "array", "items": {}})

    def test_input_is_not_mutated(self):
        schema = {"type": "object", "properties": {"ops": {"type": "array"}}}
        before = copy.deepcopy(schema)
        sanitize_tool_schema(schema)
        self.assertEqual(schema, before)

    def test_tool_definition_is_sanitized(self):
        tool = ToolDef(
            name="project_patch",
            description="Apply JSON Patch ops",
            parameters={
                "type": "object",
                "properties": {"ops": {"type": "array"}},
                "required": ["ops"],
            },
            handler=_noop,
        )
        definition = tool.to_openai_format()
        self.assertEqual(
            definition["function"]["parameters"]["properties"]["ops"],
            {"type": "array", "items": {}},
        )

    def test_arrays_with_a_falsy_items_dict_still_get_items(self):
        # ``items: {}`` is valid JSON Schema, but empty-ish values are the exact
        # thing some converters drop; keep a dict present at the node.
        out = sanitize_tool_schema({"type": "array", "items": {}})
        self.assertEqual(out, {"type": "array", "items": {}})


if __name__ == "__main__":
    unittest.main()
