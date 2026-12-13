from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("file_ops")

import fnmatch
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, List, Optional

from src.tools import ToolDef
from src.plugin import Plugin, PluginContext
from src.workspace import resolve_path

MAX_READ_LINES = 2000
MAX_LINE_LENGTH = 2000
MAX_GREP_RESULTS = 200
MAX_GREP_LINE_LENGTH = 500

# 默认跳过的目录名：绝大多数是依赖/缓存/构建产物，搜索命中量大且噪声高，
# 容易把整个上下文撑爆。这些目录仅在被显式作为 path 根目录时才会被搜索。
DEFAULT_EXCLUDE_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".idea",
    ".vscode",
    ".cache",
    ".gradle",
    ".next",
    ".nuxt",
    "dist",
    "build",
    "target",
    "site-packages",
}

# 默认跳过的文件名模式：锁文件/压缩产物通常单行极长，命中后会产生超大输出。
DEFAULT_EXCLUDE_FILE_GLOBS = (
    "*.lock",
    "*-lock.json",
    "*-lock.yaml",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "uv.lock",
    "poetry.lock",
    "*.min.js",
    "*.min.css",
    "*.map",
)

_WORKSPACE_NOTE = (
    _i18n_t("file_ops_5e3fc6c91f", " 相对路径按当前会话工作区解析（而非进程启动目录）；省略 path 时默认使用工作区。")
)

_SEARCH_EXCLUDE_NOTE = (
    _i18n_t("file_ops_e8507023c8", " 默认跳过 .git/.venv/node_modules/__pycache__ 等依赖、缓存与构建目录，"
    "以及锁文件、*.min.* 等超大单行产物；如确需搜索可将 path 直接指向该目录。")
)


def _iter_files(base: Path) -> List[Path]:
    """按目录剪枝遍历文件，跳过默认排除目录（含依赖/缓存/构建产物）。"""
    if base.is_file():
        return [base]

    files: List[Path] = []
    for root, dirs, names in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d not in DEFAULT_EXCLUDE_DIRS)
        for name in sorted(names):
            if any(fnmatch.fnmatch(name, pat) for pat in DEFAULT_EXCLUDE_FILE_GLOBS):
                continue
            files.append(Path(root) / name)
    return files


def _resolve(path: Optional[str]) -> str:
    """Resolve a tool-supplied path against the session workspace."""
    return resolve_path(path)


def _is_binary(path: str, sample_size: int = 8192) -> bool:
    """Heuristic: treat a file as binary if it contains null bytes in the first chunk."""
    try:
        with open(path, "rb") as f:
            chunk = f.read(sample_size)
    except Exception:
        return False
    if b"\x00" in chunk:
        return True
    # Also consider it binary if the chunk is not valid UTF-8 and contains
    # a high ratio of non-printable / non-ASCII bytes.
    text_chars = bytearray({7, 8, 9, 10, 12, 13, 27} | set(range(0x20, 0x100)) - {0x7F})
    non_text = sum(1 for b in chunk if b not in text_chars)
    return len(chunk) > 0 and non_text / len(chunk) > 0.30


def _read_file(path: str, offset: int = 1, limit: Optional[int] = None) -> str:
    path = _resolve(path)
    if not os.path.isfile(path):
        return json.dumps({"success": False, "error": _i18n_t("file_ops_e5950fd7f2", "文件不存在: {0}", (path))}, ensure_ascii=False)

    if _is_binary(path):
        return json.dumps({"success": False, "error": _i18n_t("file_ops_1e83d1bf2e", "该文件为二进制文件，无法以文本形式读取")}, ensure_ascii=False)

    try:
        encodings = ["utf-8", "gbk", "latin-1"]
        content = None
        used_encoding = "utf-8"
        for enc in encodings:
            try:
                with open(path, "r", encoding=enc) as f:
                    content = f.read()
                used_encoding = enc
                break
            except UnicodeDecodeError:
                continue

        if content is None:
            return json.dumps({"success": False, "error": _i18n_t("file_ops_94cbc70309", "无法解码文件内容")}, ensure_ascii=False)

        lines = content.split("\n")
        total_lines = len(lines)

        if limit is None:
            limit = MAX_READ_LINES

        start = max(0, offset - 1)
        end = min(start + limit, total_lines)
        selected = lines[start:end]

        output_lines = []
        for i, line in enumerate(selected, start=start + 1):
            if len(line) > MAX_LINE_LENGTH:
                line = line[:MAX_LINE_LENGTH] + "..."
            output_lines.append(f"{i}: {line}")

        result = {
            "success": True,
            "path": path,
            "total_lines": total_lines,
            "lines_returned": f"{start + 1}-{end}",
            "encoding": used_encoding,
            "content": "\n".join(output_lines),
        }
        return json.dumps(result, ensure_ascii=False)

    except Exception as e:
        return json.dumps({"success": False, "error": str(e)}, ensure_ascii=False)


def _write_file(path: str, content: str) -> str:
    try:
        p = Path(_resolve(path))
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(content)
        size = p.stat().st_size
        return json.dumps({"success": True, "path": str(p), "size_bytes": size}, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"success": False, "error": str(e)}, ensure_ascii=False)


def _edit_file(path: str, old_string: str, new_string: str) -> str:
    path = _resolve(path)
    if not os.path.isfile(path):
        return json.dumps({"success": False, "error": _i18n_t("file_ops_e5950fd7f2", "文件不存在: {0}", (path))}, ensure_ascii=False)

    try:
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()

        count = content.count(old_string)
        if count == 0:
            return json.dumps({
                "success": False,
                "error": _i18n_t("file_ops_5fad1cd8f2", "old_string 在文件中未找到，请确认内容是否完全匹配（包括缩进和换行）"),
                "hint": _i18n_t("file_ops_8a6cf9caa1", "可以先用 read_file 查看文件内容再构造要替换的字符串"),
            }, ensure_ascii=False)
        if count > 1:
            return json.dumps({
                "success": False,
                "error": _i18n_t("file_ops_fe0161a19c", "old_string 在文件中匹配到 {0} 处，请提供更多上下文使其唯一", (count)),
                "hint": _i18n_t("file_ops_bcac3a7361", "扩大 old_string，包含前后更多的行以精确定位"),
            }, ensure_ascii=False)

        new_content = content.replace(old_string, new_string, 1)
        with open(path, "w", encoding="utf-8") as f:
            f.write(new_content)

        return json.dumps({"success": True, "path": path, "replaced": True}, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"success": False, "error": str(e)}, ensure_ascii=False)


def _grep(pattern: str, path: str = "", include: str = "") -> str:
    try:
        try:
            regex = re.compile(pattern)
        except re.error as e:
            return json.dumps({"success": False, "error": _i18n_t("file_ops_8c9ba89a05", "正则表达式无效: {0}", (e))}, ensure_ascii=False)

        results: List[str] = []
        base = Path(_resolve(path))

        if not base.exists():
            return json.dumps({"success": False, "error": _i18n_t("file_ops_f26c38061b", "目录不存在: {0}", (path))}, ensure_ascii=False)

        files = _iter_files(base)

        for f in files:
            if not f.is_file():
                continue
            if include and not fnmatch.fnmatch(f.name, include):
                continue
            try:
                with open(f, "r", encoding="utf-8", errors="ignore") as fh:
                    for line_no, line in enumerate(fh, 1):
                        if regex.search(line):
                            rel_path = str(f.relative_to(base)) if base.is_dir() else str(f.name)
                            line = line.rstrip()
                            if len(line) > MAX_GREP_LINE_LENGTH:
                                line = line[:MAX_GREP_LINE_LENGTH] + "..."
                            results.append(f"{rel_path}:{line_no}: {line}")
                            if len(results) >= MAX_GREP_RESULTS:
                                break
            except Exception:
                continue
            if len(results) >= MAX_GREP_RESULTS:
                break

        return json.dumps({
            "success": True,
            "pattern": pattern,
            "match_count": len(results),
            "truncated": len(results) >= MAX_GREP_RESULTS,
            "results": results,
        }, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"success": False, "error": str(e)}, ensure_ascii=False)


def _glob(pattern: str, path: str = "") -> str:
    try:
        base = Path(_resolve(path))
        if not base.exists():
            return json.dumps({"success": False, "error": _i18n_t("file_ops_f26c38061b", "目录不存在: {0}", (path))}, ensure_ascii=False)

        matches = sorted(base.glob(pattern))

        # 跳过位于默认排除目录（依赖/缓存/构建产物）下的匹配项
        filtered = []
        for m in matches:
            try:
                parts = m.relative_to(base).parts
            except ValueError:
                parts = m.parts
            if any(p in DEFAULT_EXCLUDE_DIRS for p in parts):
                continue
            filtered.append(m)
        matches = filtered

        # 区分文件和目录
        files = []
        dirs = []
        for m in matches:
            rel = str(m)
            if m.is_dir():
                dirs.append(rel + os.sep)
            else:
                files.append(rel)

        return json.dumps({
            "success": True,
            "pattern": pattern,
            "base": str(base),
            "count": len(matches),
            "files": files,
            "directories": dirs,
        }, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"success": False, "error": str(e)}, ensure_ascii=False)


def _list_files(path: str = "") -> str:
    try:
        path = _resolve(path)
        entries = sorted(os.listdir(path))
        files = []
        dirs = []
        for e in entries:
            full = os.path.join(path, e)
            if os.path.isdir(full):
                dirs.append(e + os.sep)
            elif os.path.isfile(full):
                st = os.stat(full)
                files.append({"name": e, "size": st.st_size})
            else:
                files.append({"name": e, "size": 0})

        return json.dumps({
            "success": True,
            "path": path,
            "directories": dirs,
            "files": files,
        }, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"success": False, "error": str(e)}, ensure_ascii=False)


class FileOpsPlugin(Plugin):
    name = "file_ops"
    description = _i18n_t("file_ops_010b614fe9", "文件读写、搜索与编辑操作")

    def on_load(self, ctx: PluginContext):
        ctx.tool_registry.register(ToolDef(
            name="read_file",
            description=_i18n_t("file_ops_51848d1003", "读取文件内容，支持指定起始行和行数限制。返回带行号的内容和大文件自动截断。") + _WORKSPACE_NOTE,
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": _i18n_t("file_ops_39856f2712", "要读取的文件路径（绝对路径，或相对当前工作区的相对路径）")},
                    "offset": {"type": "integer", "description": _i18n_t("file_ops_7eb0455770", "起始行号（1-indexed），默认 1")},
                    "limit": {"type": "integer", "description": _i18n_t("file_ops_f4b471d4c9", "最多读取行数，默认 {0}，超出会自动截断", (MAX_READ_LINES))},
                },
                "required": ["path"],
            },
            handler=_read_file,
        ))

        ctx.tool_registry.register(ToolDef(
            name="write_file",
            description=_i18n_t("file_ops_615ebe58b1", "写入内容到指定文件（会覆盖已有内容）。自动创建父目录。") + _WORKSPACE_NOTE,
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": _i18n_t("file_ops_fca74a5c78", "要写入的文件路径（绝对路径，或相对当前工作区的相对路径）")},
                    "content": {"type": "string", "description": _i18n_t("file_ops_a84598dd51", "要写入的完整内容")},
                },
                "required": ["path", "content"],
            },
            handler=_write_file,
        ))

        ctx.tool_registry.register(ToolDef(
            name="edit_file",
            description=_i18n_t("file_ops_cb93cd6e55", "精确字符串替换：在文件中查找 old_string 并替换为 new_string。仅当 old_string 在文件中恰好出现一次时才执行替换，否则报错提示提供更多上下文。") + _WORKSPACE_NOTE,
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": _i18n_t("file_ops_f39e86a6e4", "要编辑的文件路径（绝对路径，或相对当前工作区的相对路径）")},
                    "old_string": {"type": "string", "description": _i18n_t("file_ops_221f827ebd", "要被替换的文本（必须精确匹配，包括缩进和换行）")},
                    "new_string": {"type": "string", "description": _i18n_t("file_ops_3bddd9178d", "替换后的文本")},
                },
                "required": ["path", "old_string", "new_string"],
            },
            handler=_edit_file,
        ))

        ctx.tool_registry.register(ToolDef(
            name="grep",
            description=_i18n_t("file_ops_eae414f2b5", "使用正则表达式在文件中搜索匹配内容。返回匹配的文件路径、行号和行内容。") + _WORKSPACE_NOTE + _SEARCH_EXCLUDE_NOTE,
            parameters={
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": _i18n_t("file_ops_adebe05eee", r"正则表达式搜索模式（如 'class\s+\w+'）")},
                    "path": {"type": "string", "description": _i18n_t("file_ops_9b96b40cf8", "搜索目标目录路径，默认当前工作区，也可指定单个文件或子目录")},
                    "include": {"type": "string", "description": _i18n_t("file_ops_b1dfd23b1a", "文件名过滤模式（如 '*.py', '*.{ts,tsx}'），为空则搜索所有文件")},
                },
                "required": ["pattern"],
            },
            handler=_grep,
        ))

        ctx.tool_registry.register(ToolDef(
            name="glob",
            description=_i18n_t("file_ops_7bd356234e", "使用 glob 模式匹配文件路径，快速查找项目中的文件。") + _WORKSPACE_NOTE + _SEARCH_EXCLUDE_NOTE,
            parameters={
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": _i18n_t("file_ops_d39e0a11a6", "glob 模式（如 '**/*.py', 'src/**/*.ts'）")},
                    "path": {"type": "string", "description": _i18n_t("file_ops_50a74111ef", "搜索起始目录路径，默认当前工作区")},
                },
                "required": ["pattern"],
            },
            handler=_glob,
        ))

        ctx.tool_registry.register(ToolDef(
            name="list_files",
            description=_i18n_t("file_ops_41150e0bdc", "列出指定目录下的文件和子目录（不递归），包含文件大小信息。") + _WORKSPACE_NOTE,
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": _i18n_t("file_ops_ac1aa6bcf3", "目录路径，省略则列出当前工作区根目录")},
                },
            },
            handler=_list_files,
        ))
