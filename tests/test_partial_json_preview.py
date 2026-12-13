"""The streaming argument scanner must survive a half-written JSON payload.

``web/src/lib/partialJson.ts`` is what turns the tool-argument stream into the
live preview fields (command, code, content, path…). Its whole point is to read
text that is *not* valid JSON, so the interesting cases are the broken ones: a
string whose closing quote has not arrived, an escape sequence cut in half, a
``"path"`` quoted inside a ``content`` value.

The scanner is TypeScript, so this test drives it through Node's builtin type
stripping (Node >= 23) and skips on machines without a capable ``node``.
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "web" / "src" / "lib" / "partialJson.ts"

HARNESS = r"""
import { partialFields } from '%(module)s';

const failures = [];
const fields = (raw) =>
  Object.fromEntries([...partialFields(raw)].map(([key, hit]) => [key, hit.value]));

function check(label, raw, want) {
  const got = fields(raw);
  if (JSON.stringify(got) !== JSON.stringify(want)) {
    failures.push(`${label}: ${JSON.stringify(got)} != ${JSON.stringify(want)}`);
  }
}

check('unterminated command', '{"command": "ls -la', { command: 'ls -la' });
check('escapes decoded', '{"path": "/tmp/a.py", "content": "def f():\\n  return \\"x\\"',
  { path: '/tmp/a.py', content: 'def f():\n  return "x"' });
check('quoted key inside a value', '{"content": "he said \\"command\\": \\"ls\\""',
  { content: 'he said "command": "ls"' });
check('bare brace', '{', {});
check('partial key', '{"que', {});
check('empty value', '{"query": ""', { query: '' });
check('nested fields ignored',
  '{"command": "echo hi", "timeout": 30, "extra": {"path": "/nope"}}', { command: 'echo hi' });
check('path being typed', '{"path": "/a/b.ts', { path: '/a/b.ts' });
check('cut escape has no stray backslash', '{"command":"a\\', { command: 'a' });
check('empty payload', '', {});

// Done flag: false while the closing quote is still on the wire.
const open = partialFields('{"a": "b').get('a');
const closed = partialFields('{"a": "b"}').get('a');
if (!open || open.done !== false) failures.push('open string should not be done');
if (!closed || closed.done !== true) failures.push('closed string should be done');

// A real payload fed one character at a time: the field may only ever grow.
const full = JSON.stringify({ path: '/tmp/x.py', content: 'print("hi")\n# done' });
let last = '';
for (let i = 1; i <= full.length; i += 1) {
  const value = partialFields(full.slice(0, i)).get('content')?.value ?? '';
  if (!value.startsWith(last)) {
    failures.push(`growth broke at ${i}: ${JSON.stringify(last)} -> ${JSON.stringify(value)}`);
    break;
  }
  last = value;
}
if (last !== 'print("hi")\n# done') failures.push('final content wrong');

if (failures.length) {
  console.error(failures.join('\n'));
  process.exit(1);
}
console.log('ALL PASS');
"""


@unittest.skipUnless(shutil.which("node"), "node is required for the TS scanner test")
class PartialJsonTest(unittest.TestCase):
    def test_incomplete_payloads(self):
        self.assertTrue(MODULE.exists(), f"missing {MODULE}")
        with tempfile.TemporaryDirectory() as tmp:
            harness = Path(tmp) / "harness.mjs"
            harness.write_text(
                HARNESS % {"module": MODULE.as_uri()}, encoding="utf-8"
            )
            result = subprocess.run(
                ["node", str(harness)], capture_output=True, text=True, timeout=120
            )
        if result.returncode != 0 and "Unknown file extension" in result.stderr:
            self.skipTest("node cannot strip TypeScript types (needs node >= 23)")
        self.assertEqual(
            result.returncode, 0, f"node failed:\n{result.stdout}\n{result.stderr}"
        )
        self.assertIn("ALL PASS", result.stdout)


if __name__ == "__main__":
    unittest.main()
