"""Extract hardcoded Chinese literals and rewrite them as i18n lookups.

Development tool for the "everything goes through i18n" refactor. It never runs
at application time.

Usage::

    python scripts/i18n_extract.py scan                # report candidates
    python scripts/i18n_extract.py apply               # rewrite sources
    python scripts/i18n_extract.py translate [--ns X]  # fill en/zh catalogs
    python scripts/i18n_extract.py report              # remaining hardcoded

The rewrite replaces ``"中文"`` with ``_i18n_t("key", "中文")`` and injects the
binding at the top of the module. Keys are ``<slug>_<hash10>`` (slug from the
module, hash from the Chinese text) so identical strings share one key and keys
stay stable when lines move.

Deliberately left alone:

* docstrings and comments -- not user visible
* strings inside ``re.*`` calls -- patterns must not change with the language
* dict keys, set elements, comparison operands, annotations, match patterns --
  structural values whose translation could break parsing/lookup
* identifiers passed to getattr/os.getenv and friends
* f-strings with dynamic format specs or debug ``=``
* module-level constants of ``src`` -- imported before the language is known
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "data" / "i18n_work"
MANIFEST = WORK / "manifest.json"
EN_CACHE = WORK / "translations_en.json"
EN_META = WORK / "translations_meta.json"
HAN = re.compile(r"[\u4e00-\u9fff]")
# ``# i18n: keep`` opts a statement out of the rewrite: input patterns, protocol
# tokens and other literals that must not follow the UI language.
PRAGMA = "i18n: keep"
PLACEHOLDER = re.compile(r"\{\{|\}\}|\{[0-9A-Za-z_!:.\[\]]*\}|%[sdifr]")

IDENTIFIER_KWARGS = {"name", "id", "key", "aliases", "enum", "type", "file",
                     "path", "cmd", "command", "module", "plugin", "platform"}
IDENTIFIER_CALLS = {"getattr", "setattr", "hasattr", "delattr", "compile",
                    "escape", "os.getenv", "os.environ.get", "environ.get"}
PATH_CALLS = {"open", "Path", "read_text", "write_text", "exists", "mkdir",
              "makedirs", "join", "glob", "rglob", "expanduser", "resolve"}
# String methods whose *arguments* are matched against, or split out of, other
# text. Rewriting those literals would silently change parsing behaviour, so
# they stay hardcoded.
STRING_METHODS = {"startswith", "endswith", "split", "rsplit", "partition",
                  "rpartition", "replace", "find", "rfind", "index", "count",
                  "strip", "lstrip", "rstrip", "removeprefix",
                  "removesuffix", "encode", "decode", "match", "search",
                  "fullmatch", "sub", "subn", "findall", "finditer"}


# --------------------------------------------------------------------- helpers
def namespace_of(path: Path) -> Optional[Tuple[str, Optional[str]]]:
    rel = path.relative_to(ROOT)
    parts = rel.parts
    if parts[0] == "src":
        return "core", None
    if parts[0] == "plugins":
        if len(parts) == 2:
            return path.stem, path.stem
        return parts[1], parts[1]
    if rel.as_posix() == "main.py":
        return "core", "main"
    return None


def catalog_path(namespace: str, language: str) -> Path:
    if namespace == "core":
        return ROOT / "src" / "i18n" / f"{language}.json"
    return ROOT / "plugins" / "i18n" / namespace / f"{language}.json"


def key_for(namespace: str, slug: str, text: str) -> str:
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]
    return f"{slug}_{digest}"


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def source_hash(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")


def iter_files():
    yield ROOT / "main.py"
    for base in (ROOT / "src", ROOT / "plugins"):
        for path in sorted(base.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            if "i18n" in path.relative_to(ROOT).parts:
                continue
            if path.stem.startswith("i18n"):
                continue
            yield path


def line_starts(source: str) -> List[int]:
    starts = [0]
    for line in source.splitlines(keepends=True):
        starts.append(starts[-1] + len(line))
    return starts


def char_offset(starts: List[int], lineno: int, col: int, source: str) -> int:
    """Convert an AST (line, utf-8 byte column) to a character offset."""
    start = starts[lineno - 1]
    line_end = starts[lineno] if lineno < len(starts) else len(source)
    line = source[start:line_end]
    prefix = line.encode("utf-8")[:col]
    try:
        text = prefix.decode("utf-8")
    except UnicodeDecodeError:
        text = prefix.decode("utf-8", "ignore")
    return start + len(text)


# ------------------------------------------------------------------- collector
class Candidate:
    __slots__ = ("node", "text", "kind", "line", "start", "end", "template",
                 "args")

    def __init__(self, node, text, kind, line, start, end, template=None,
                 args=None):
        self.node = node
        self.text = text
        self.kind = kind
        self.line = line
        self.start = start
        self.end = end
        self.template = template
        self.args = args or []


class Collector(ast.NodeVisitor):
    def __init__(self, source: str, tree: ast.AST, namespace: str):
        self.source = source
        self.tree = tree
        self.namespace = namespace
        self.starts = line_starts(source)
        self.stack: List[ast.AST] = []
        self.docstrings = set()
        self.parents: Dict[int, ast.AST] = {}
        self.candidates: List[ast.JoinedStr | ast.Constant] = []
        self.skipped = 0
        self.skipped_items: List[Tuple[str, str, int]] = []
        self.pragma_lines = {
            number for number, line in enumerate(source.splitlines(), 1)
            if PRAGMA in line
        }
        self._collect_docstrings(tree)
        self._collect_parents(tree)

    def _collect_docstrings(self, tree):
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef,
                                 ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
                first = node.body[0]
                if (isinstance(first, ast.Expr)
                        and isinstance(first.value, ast.Constant)
                        and isinstance(first.value.value, str)):
                    self.docstrings.add(id(first.value))

    def _collect_parents(self, tree):
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                self.parents[id(child)] = node

    # ---------------------------------------------------------------- walking
    def visit(self, node):  # type: ignore[override]
        self.stack.append(node)
        try:
            return super().visit(node)
        finally:
            self.stack.pop()

    def visit_Constant(self, node: ast.Constant):
        if not isinstance(node.value, str) or not HAN.search(node.value):
            return
        if id(node) in self.docstrings:
            return
        reason = self._skip_reason(node)
        if reason:
            self.skipped += 1
            self.skipped_items.append((reason, node.value, node.lineno))
            return
        self.candidates.append(node)

    def visit_JoinedStr(self, node: ast.JoinedStr):
        literal = "".join(v.value for v in node.values
                          if isinstance(v, ast.Constant))
        if not HAN.search(literal):
            return
        reason = ("fstring" if self._skip_joined(node)
                  else self._ancestor_skip(node))
        if reason:
            self.skipped += 1
            self.skipped_items.append((reason, literal, node.lineno))
            return
        self.candidates.append(node)

    # ----------------------------------------------------------------- rules
    def _ancestors(self, node):
        chain = []
        current = self.parents.get(id(node))
        while current is not None:
            chain.append(current)
            current = self.parents.get(id(current))
        return chain

    def _skip_reason(self, node) -> Optional[str]:
        parent = self.parents.get(id(node))
        reason = self._ancestor_skip(node)
        if reason:
            return reason
        if isinstance(parent, ast.FormattedValue):
            return "fstring-literal"
        return None

    def _pragma_skip(self, node) -> bool:
        lines = range(node.lineno, (node.end_lineno or node.lineno) + 1)
        if any(line in self.pragma_lines for line in lines):
            return True
        for anc in self._ancestors(node):
            if isinstance(anc, ast.stmt):
                span = range(anc.lineno, (anc.end_lineno or anc.lineno) + 1)
                return any(line in self.pragma_lines for line in span)
        return False

    def _ancestor_skip(self, node) -> Optional[str]:
        if self._pragma_skip(node):
            return "pragma"
        # Direct structural contexts.
        for anc in self._ancestors(node):
            if isinstance(anc, (ast.Compare, ast.Set, ast.MatchValue,
                                ast.MatchClass, ast.MatchMapping, ast.AnnAssign,
                                ast.arg)):
                return type(anc).__name__
            if isinstance(anc, ast.Dict):
                if node in anc.keys:
                    return "dict-key"
                continue
            if isinstance(anc, ast.IfExp):
                continue
            if isinstance(anc, ast.keyword):
                if anc.arg in IDENTIFIER_KWARGS:
                    return f"kw:{anc.arg}"
                continue
            if isinstance(anc, ast.Call):
                name = ast.unparse(anc.func)
                if name in IDENTIFIER_CALLS or name.startswith("re."):
                    return "call:" + name
                if name in PATH_CALLS or name.split(".")[-1] in PATH_CALLS:
                    return "path-call:" + name
                if name.split(".")[-1] in STRING_METHODS:
                    return "str-method:" + name
                if name.endswith(".t") or name in {"tr", "_tr", "t",
                                                  "_i18n_t"}:
                    args = anc.args
                    if len(args) > 1 and args[1] is node:
                        return "i18n-default"
                    if any(k.arg == "default" and k.value is node
                           for k in anc.keywords):
                        return "i18n-default"
                # The first call is the runtime context; stop climbing.
                break
            if isinstance(anc, (ast.FunctionDef, ast.AsyncFunctionDef,
                                ast.Lambda, ast.ClassDef, ast.Module)):
                break
        # Module-level assignment in core freezes the language at import time.
        if self.namespace == "core":
            for anc in self._ancestors(node):
                if isinstance(anc, (ast.Assign, ast.AnnAssign)):
                    targets = anc.targets if isinstance(anc, ast.Assign) else [anc.target]
                    if targets and all(isinstance(t, ast.Name) for t in targets):
                        scope = self.parents.get(id(anc))
                        if isinstance(scope, ast.Module):
                            return "core-module-constant"
                    break
        return None

    def _skip_joined(self, node: ast.JoinedStr) -> bool:
        for value in node.values:
            if not isinstance(value, ast.FormattedValue):
                continue
            if value.format_spec is not None:
                return True
            if value.conversion not in (None, -1, ord("s")):
                return True
            segment = ast.get_source_segment(self.source, value.value) or ""
            if segment.rstrip().endswith("="):
                return True
            if self._expr_is_risky(value.value):
                return True
        return False

    def _expr_is_risky(self, expr) -> bool:
        # Calls with side effects are fine to evaluate once, but skip unpacking
        # and starred expressions which cannot be passed as positional args.
        return isinstance(expr, (ast.Starred,))

    # ------------------------------------------------------------- rendering
    def build(self, node) -> Optional[Candidate]:
        if isinstance(node, ast.Constant):
            segment = ast.get_source_segment(self.source, node)
            if segment is None:
                return None
            start = char_offset(self.starts, node.lineno, node.col_offset, self.source)
            end = char_offset(self.starts, node.end_lineno, node.end_col_offset, self.source)
            return Candidate(node, node.value, "str", node.lineno, start, end,
                             template=node.value)
        # JoinedStr
        parts: List[str] = []
        args: List[str] = []
        arg_index = 0
        for value in node.values:
            if isinstance(value, ast.Constant):
                parts.append(str(value.value).replace("{", "{{").replace("}", "}}"))
            else:
                placeholders = len(re.findall(r"\{", str(value.format_spec) if value.format_spec else ""))
                spec = ""
                if value.format_spec is not None:
                    spec = ":" + ast.get_source_segment(self.source, value.format_spec)
                conv = ""
                if value.conversion == ord("r"):
                    conv = "!r"
                elif value.conversion == ord("a"):
                    conv = "!a"
                parts.append("{" + str(arg_index) + conv + spec + "}")
                segment = ast.get_source_segment(self.source, value.value)
                if segment is None:
                    return None
                args.append(f"({segment})")
                arg_index += 1
        template = "".join(parts)
        start = char_offset(self.starts, node.lineno, node.col_offset, self.source)
        end = char_offset(self.starts, node.end_lineno, node.end_col_offset, self.source)
        return Candidate(node, template, "fstring", node.lineno, start, end,
                         template=template, args=args)


def collect_file(path: Path):
    ns = namespace_of(path)
    if not ns:
        return None
    namespace, slug = ns
    source = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        print(f"!! syntax error {path}: {exc}")
        return None
    collector = Collector(source, tree, namespace)
    collector.visit(tree)
    entries = []
    for node in collector.candidates:
        cand = collector.build(node)
        if cand is None:
            continue
        key = key_for(namespace, slug or path.stem, cand.template)
        entries.append({
            "file": str(path.relative_to(ROOT)),
            "line": cand.line,
            "namespace": namespace,
            "slug": slug or path.stem,
            "key": key,
            "zh": cand.template,
            "kind": cand.kind,
            "args": cand.args,
            "_start": cand.start,
            "_end": cand.end,
        })
    return source, entries, collector


# ----------------------------------------------------------------------- scan
def scan() -> Dict[str, dict]:
    report = {}
    for path in iter_files():
        result = collect_file(path)
        if not result:
            continue
        source, entries, collector = result
        if not entries:
            continue
        report[str(path.relative_to(ROOT))] = {
            "count": len(entries), "skipped": collector.skipped,
            "chars": sum(len(e["zh"]) for e in entries),
        }
    return report


def cmd_scan(args):
    report = scan()
    total = sum(v["count"] for v in report.values())
    chars = sum(v["chars"] for v in report.values())
    for rel, item in sorted(report.items(), key=lambda kv: -kv[1]["count"]):
        print(f"{item['count']:5d}  {rel}  (skipped {item['skipped']})")
    print(f"\ntotal {total} strings, {chars} chars")
    return 0


# ---------------------------------------------------------------------- apply
HEADER = 'from src.i18n import make_t as _i18n_make_t\n_i18n_t = _i18n_make_t({arg})\n'


def header_offset(source: str, tree: ast.Module) -> int:
    starts = line_starts(source)
    insert_line = 0
    body = list(tree.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
            and isinstance(body[0].value.value, str):
        insert_line = body[0].end_lineno
        body = body[1:]
    for stmt in body:
        if isinstance(stmt, ast.ImportFrom) and stmt.module == "__future__":
            insert_line = stmt.end_lineno
        else:
            break
    if insert_line == 0:
        return 0
    return starts[insert_line] if insert_line < len(starts) else len(source)


def apply_file(path: Path):
    result = collect_file(path)
    if not result:
        return 0
    source, entries, _ = result
    if not entries:
        return 0
    text = source
    for entry in sorted(entries, key=lambda e: e["_start"], reverse=True):
        replacement = f'_i18n_t("{entry["key"]}", '
        if entry["kind"] == "str":
            literal = text[entry["_start"]:entry["_end"]]
            replacement += literal + ")"
        else:
            template = json.dumps(entry["zh"], ensure_ascii=False)
            replacement += template
            if entry["args"]:
                replacement += ", " + ", ".join(entry["args"])
            replacement += ")"
        text = text[:entry["_start"]] + replacement + text[entry["_end"]:]
    # Inject the binding after the docstring / __future__ imports. Offsets were
    # computed on the original text; the header goes before all replacements,
    # so compute it from the pre-replacement source and shift nothing.
    namespace = entries[0]["namespace"]
    arg = "None" if namespace == "core" else json.dumps(namespace)
    header = HEADER.format(arg=arg)
    if "_i18n_make_t(" in source:
        # The binding is already there; only the strings were rewritten.
        path.write_text(text, encoding="utf-8")
        return len(entries)
    tree = ast.parse(source)
    pos = header_offset(source, tree)
    if pos == 0:
        text = header + "\n" + text
    else:
        # ``pos`` is an offset in the original source; the replacements all
        # happen after it (they are inside the body), so it is still valid.
        text = text[:pos] + header + text[pos:]
    path.write_text(text, encoding="utf-8")
    return len(entries)


def cmd_apply(args):
    manifest_entries = []
    touched = 0
    total = 0
    for path in iter_files():
        result = collect_file(path)
        if not result:
            continue
        source, entries, _ = result
        if not entries:
            continue
        count = apply_file(path)
        if count:
            touched += 1
            total += count
            manifest_entries.extend(entries)
            print(f"{count:5d}  {path.relative_to(ROOT)}")
    WORK.mkdir(parents=True, exist_ok=True)
    old = read_json(MANIFEST).get("entries", []) if MANIFEST.exists() else []
    existing = {e["key"] + ":" + e["file"] for e in old}
    merged = old + [e for e in manifest_entries
                    if e["key"] + ":" + e["file"] not in existing]
    write_json(MANIFEST, {"entries": merged})
    print(f"\nrewrote {total} strings in {touched} files")
    return 0


# ------------------------------------------------------------------ translate
def placeholder_signature(text: str):
    return sorted(PLACEHOLDER.findall(text)), text.count("\n")


def translate_batch(items: List[dict], model: dict) -> Dict[str, str]:
    import urllib.request

    payload = {str(i): item["zh"] for i, item in enumerate(items)}
    system = (
        "You translate user-facing strings of a Chinese AI-agent application "
        "into natural, concise English. Rules:\n"
        "1. Preserve every placeholder exactly: {0}, {name}, %s, %d, etc. Never "
        "translate or reorder placeholder names.\n"
        "2. Preserve newlines, markdown, backticks, emoji, punctuation style, "
        "and command examples (e.g. /help todo) verbatim.\n"
        "3. Keep filesystem paths, URLs and code identifiers unchanged.\n"
        "4. For error messages keep the technical meaning; for log lines use "
        "lower-case imperative/declarative style.\n"
        "5. Return ONLY a JSON object mapping each input id to its English "
        "translation. No commentary."
    )
    user = json.dumps(payload, ensure_ascii=False)
    body = json.dumps({
        "model": model["model"],
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "temperature": 0.1,
        "max_tokens": 8192,
        "response_format": {"type": "json_object"},
        "thinking": {"type": "disabled"},
    }).encode("utf-8")
    request = urllib.request.Request(
        model["base_url"].rstrip("/") + "/chat/completions", data=body,
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + model["api_key"]})
    with urllib.request.urlopen(request, timeout=180) as response:
        data = json.loads(response.read())
    content = data["choices"][0]["message"]["content"]
    parsed = json.loads(content)
    out = {}
    for i, item in enumerate(items):
        translated = parsed.get(str(i))
        if not isinstance(translated, str) or not translated.strip():
            continue
        if placeholder_signature(translated) != placeholder_signature(item["zh"]):
            continue
        out[item["key"]] = translated
    return out


def cmd_translate(args):
    entries = read_json(MANIFEST).get("entries", [])
    if not entries:
        print("no manifest; run apply first")
        return 2
    cache = read_json(EN_CACHE) if EN_CACHE.exists() else {}
    meta = read_json(EN_META) if EN_META.exists() else {}
    pending = []
    seen = set()
    for entry in entries:
        key = entry["key"]
        if key in seen:
            continue
        # A translation is only reusable while the Chinese source is unchanged.
        if key in cache and meta.get(key) == source_hash(entry["zh"]):
            continue
        seen.add(key)
        pending.append(entry)
    if args.namespace:
        pending = [e for e in pending if e["namespace"] == args.namespace]
    print(f"{len(pending)} strings to translate")
    config = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    model = config["main_model"]
    # Batch by character count so each request stays well under the limit.
    batches, current, size = [], [], 0
    for entry in pending:
        cost = len(entry["zh"]) + 40
        if current and size + cost > args.batch_chars:
            batches.append(current)
            current, size = [], 0
        current.append(entry)
        size += cost
    if current:
        batches.append(current)
    failures: List[dict] = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(translate_batch, batch, model): batch
                   for batch in batches}
        done = 0
        for future, batch in futures.items():
            done += 1
            try:
                result = future.result()
            except Exception as exc:
                print(f"batch {done}/{len(batches)} failed: {exc}")
                failures.extend(batch)
                continue
            cache.update(result)
            for entry in batch:
                if entry["key"] in result:
                    meta[entry["key"]] = source_hash(entry["zh"])
            missing = [e for e in batch if e["key"] not in result]
            failures.extend(missing)
            print(f"batch {done}/{len(batches)}: {len(result)}/{len(batch)} ok")
            if done % 5 == 0:
                write_json(EN_CACHE, cache)
                write_json(EN_META, meta)
    write_json(EN_CACHE, cache)
    write_json(EN_META, meta)
    print(f"translated {len(cache)} total, {len(failures)} pending")
    return 0 if not failures else 1


def cmd_catalogs(args):
    """Write zh-CN and en catalogs from the manifest + translation cache."""
    entries = read_json(MANIFEST).get("entries", [])
    cache = read_json(EN_CACHE) if EN_CACHE.exists() else {}
    meta = read_json(EN_META) if EN_META.exists() else {}
    by_ns: Dict[str, Dict[str, dict]] = {}
    for entry in entries:
        by_ns.setdefault(entry["namespace"], {})[entry["key"]] = entry
    for namespace, mapping in sorted(by_ns.items()):
        zh_path = catalog_path(namespace, "zh-CN")
        en_path = catalog_path(namespace, "en")
        zh = read_json(zh_path) if zh_path.exists() else {}
        en = read_json(en_path) if en_path.exists() else {}
        added_zh = added_en = stale = 0
        for key, entry in mapping.items():
            # Chinese is the source of truth: refresh it when the literal moved.
            if zh.get(key) != entry["zh"]:
                zh[key] = entry["zh"]
                added_zh += 1
            if meta.get(key, source_hash(entry["zh"])) != source_hash(entry["zh"]):
                # The Chinese text changed, so the stored English is stale.
                if en.pop(key, None) is not None:
                    stale += 1
                continue
            if key not in en and key in cache:
                en[key] = cache[key]
                added_en += 1
        missing_en = [k for k in mapping if k not in en]
        write_json(zh_path, dict(sorted(zh.items())))
        write_json(en_path, dict(sorted(en.items())))
        print(f"{namespace:20} +{added_zh:4d} zh  +{added_en:4d} en  "
              f"(missing en: {len(missing_en)}, stale: {stale})")
    return 0


def cmd_manifest(args):
    """Rebuild the manifest from the ``_i18n_t("key", "中文")`` calls in source.

    ``apply`` records entries while it rewrites, which leaves the manifest stale
    as soon as a literal is edited by hand. This pass treats the source as the
    single source of truth, so ``catalogs`` can refresh renamed or reworded
    entries (and flag their translations as stale).
    """
    entries: List[dict] = []
    seen = set()
    for path in iter_files():
        namespace = namespace_of(path)
        if not namespace:
            continue
        ns, slug = namespace
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not (isinstance(func, ast.Name) and func.id == "_i18n_t"):
                continue
            if len(node.args) < 2:
                continue
            key, default = node.args[0], node.args[1]
            if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
                continue
            if not (isinstance(default, ast.Constant)
                    and isinstance(default.value, str)):
                continue
            marker = (key.value, str(path.relative_to(ROOT)))
            if marker in seen:
                continue
            seen.add(marker)
            entries.append({
                "file": str(path.relative_to(ROOT)),
                "line": node.lineno,
                "namespace": ns,
                "slug": slug or path.stem,
                "key": key.value,
                "zh": default.value,
                "kind": "str",
                "args": [],
            })
    write_json(MANIFEST, {"entries": entries})
    print(f"manifest rebuilt: {len(entries)} entries")
    return 0


def cmd_report(args):
    """Audit Chinese literals that bypass i18n, grouped by skip reason.

    Everything the rewriter *deliberately* leaves alone (comparison operands,
    dict keys, regex patterns, identifiers, ...) is counted here so a human can
    confirm each group is harmless. ``--verbose`` also lists the texts, which is
    how you spot a user-visible string hiding inside an f-string expression.
    """
    reasons: Dict[str, int] = {}
    per_ns: Dict[str, int] = {}
    examples: Dict[str, List[Tuple[str, str, int]]] = {}
    for path in iter_files():
        ns = namespace_of(path)
        if not ns:
            continue
        result = collect_file(path)
        if not result:
            continue
        source, entries, collector = result
        leftover = len(collector.skipped_items) + len(entries)
        if leftover:
            per_ns[ns[0]] = per_ns.get(ns[0], 0) + leftover
        for reason, text, line in collector.skipped_items:
            reasons[reason] = reasons.get(reason, 0) + 1
            bucket = examples.setdefault(reason, [])
            if len(bucket) < 12:
                bucket.append((str(path.relative_to(ROOT)), text, line))
    print(json.dumps({"remaining": sum(per_ns.values()),
                      "by_namespace": per_ns,
                      "by_reason": dict(sorted(reasons.items(),
                                               key=lambda kv: -kv[1]))},
                     ensure_ascii=False, indent=1))
    if args.verbose:
        for reason, items in sorted(examples.items()):
            print(f"\n## {reason}")
            for rel, text, line in items:
                print(f"  {rel}:{line}  {text!r}")
    return 0


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["scan", "apply", "manifest",
                                            "translate", "catalogs",
                                            "report"])
    parser.add_argument("--namespace", default=None)
    parser.add_argument("--batch-chars", type=int, default=1800)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv[1:])
    return {
        "scan": cmd_scan,
        "apply": cmd_apply,
        "manifest": cmd_manifest,
        "translate": cmd_translate,
        "catalogs": cmd_catalogs,
        "report": cmd_report,
    }[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
