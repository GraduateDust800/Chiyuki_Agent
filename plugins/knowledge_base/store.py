"""知识库存储层：Markdown 文件库 + SQLite 元数据/分块 + 可选语义索引。"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("knowledge_base")

import hashlib
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import textutil
from .textutil import cosine

from src.logger import get_logger

log = get_logger("knowledge_base")

DEFAULT_SNIPPET_CHARS = 320


class KnowledgeStore:
    def __init__(self, files_dir: Path, db_path: Path, semantic_path: Path,
                 config: Dict[str, Any], embedder: Any = None):
        self.files_dir = Path(files_dir)
        self.db_path = Path(db_path)
        self.semantic_path = Path(semantic_path)
        self.config = config or {}
        self.embedder = embedder
        self.debug = bool(config.get("debug"))
        self._lock = threading.RLock()
        self._chunks: List[Dict[str, Any]] = []
        self._semantic: Dict[str, List[float]] = {}
        self._semantic_meta: Dict[str, Any] = {}

        self.files_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        self._load_chunks()
        self._load_semantic()

    # ------------------------------------------------------------------ schema

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS files (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT UNIQUE NOT NULL,
                    title TEXT,
                    size INTEGER,
                    mtime REAL,
                    hash TEXT,
                    indexed_at REAL
                );
                CREATE TABLE IF NOT EXISTS chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_id INTEGER NOT NULL,
                    idx INTEGER NOT NULL,
                    start_line INTEGER,
                    end_line INTEGER,
                    text TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_chunks_file ON chunks(file_id);
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT
                );
                """
            )
            self._conn.commit()

    def _get_meta(self, key: str, default: str = "") -> str:
        row = self._conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def _set_meta(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )
        self._conn.commit()

    # ------------------------------------------------------------- file helpers

    @staticmethod
    def _hash(data: bytes) -> str:
        return hashlib.sha1(data).hexdigest()

    def _safe_name(self, name: str) -> str:
        """清理（相对）路径：保留子目录层级，去掉非法字符与 .. 穿越。"""
        raw = str(name or "").replace("\\", "/").strip()
        parts: List[str] = []
        for part in raw.split("/"):
            part = "".join(c for c in part if c not in '<>:"|?*')
            part = part.strip().strip(".")
            if part:
                parts.append(part)
        return "/".join(parts) or f"kb_{int(time.time())}.md"

    def _unique_name(self, name: str) -> str:
        candidate = self._safe_name(name)
        stem, suffix = os.path.splitext(candidate)
        index = 1
        while (self.files_dir / candidate).exists():
            candidate = f"{stem}_{index}{suffix}"
            index += 1
        return candidate

    def _allowed(self, name: str) -> bool:
        exts = [str(e).lower() for e in (self.config.get("extensions") or [])]
        if not exts:
            return True
        return os.path.splitext(name)[1].lower() in exts

    def _max_bytes(self) -> int:
        try:
            return int(self.config.get("max_file_bytes", 5 * 1024 * 1024) or 0)
        except (TypeError, ValueError):
            return 0

    # ------------------------------------------------------------------ index

    def reindex(self, force: bool = True) -> Dict[str, Any]:
        """先领养 files_dir 里未登记的文件，再重建已有索引（必要时重算语义向量）。"""
        self.sync_from_disk()
        with self._lock:
            files = [dict(r) for r in self._conn.execute("SELECT * FROM files").fetchall()]
            changed = 0
            for record in files:
                path = self.files_dir / record["name"]
                if not path.is_file():
                    self._delete_file_row(record["id"])
                    changed += 1
                    continue
                data = path.read_bytes()
                digest = self._hash(data)
                if force or digest != record.get("hash"):
                    self._index_one(record["id"], record["name"], data.decode("utf-8", "replace"))
                    changed += 1
            self._conn.commit()
            self._load_chunks()
        if self._semantic_enabled():
            self.build_semantic(force=force)
        return {"files": len(self.list_files()), "updated": changed}

    def sync_from_disk(self) -> int:
        """扫描 files_dir（含子目录），把物理存在却未登记的文件登记并索引。

        用于兜底「直接往 files/ 里放文件」的用法：不再要求必须走 import。
        """
        imported = 0
        existing = {f["name"] for f in self.list_files()}
        for path in sorted(self.files_dir.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(self.files_dir).as_posix()
            if any(part.startswith(".") for part in Path(rel).parts):
                continue
            if rel in existing or not self._allowed(rel):
                continue
            try:
                data = path.read_bytes()
            except OSError:
                continue
            result = self.add_bytes(rel, data, overwrite=True)
            if result.get("success"):
                existing.add(result["name"])
                imported += 1
        return imported

    def _index_one(self, file_id: int, name: str, text: str) -> None:
        self._conn.execute("DELETE FROM chunks WHERE file_id=?", (file_id,))
        chunks = textutil.chunk_text(
            text,
            chunk_size=int(self.config.get("chunk_size", 600) or 600),
            overlap=int(self.config.get("chunk_overlap", 80) or 80),
        )
        title = self._extract_title(text) or name
        for i, chunk in enumerate(chunks):
            self._conn.execute(
                "INSERT INTO chunks(file_id, idx, start_line, end_line, text) VALUES(?,?,?,?,?)",
                (file_id, i, chunk["start_line"], chunk["end_line"], chunk["text"]),
            )
        path = self.files_dir / name
        try:
            data = path.read_bytes()
            size = len(data)
            digest = self._hash(data)
            mtime = path.stat().st_mtime
        except OSError:
            size, digest, mtime = 0, "", time.time()
        self._conn.execute(
            "UPDATE files SET title=?, size=?, mtime=?, hash=?, indexed_at=? WHERE id=?",
            (title, size, mtime, digest, time.time(), file_id),
        )

    @staticmethod
    def _extract_title(text: str) -> str:
        for line in (text or "").splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                return stripped.lstrip("#").strip()
            if stripped:
                return stripped[:60]
        return ""

    def _load_chunks(self) -> None:
        rows = self._conn.execute(
            "SELECT c.id, c.file_id, c.idx, c.start_line, c.end_line, c.text, f.name, f.title "
            "FROM chunks c JOIN files f ON f.id = c.file_id ORDER BY c.file_id, c.idx"
        ).fetchall()
        chunks: List[Dict[str, Any]] = []
        for row in rows:
            text = row["text"] or ""
            chunks.append({
                "id": row["id"],
                "file_id": row["file_id"],
                "idx": row["idx"],
                "name": row["name"],
                "title": row["title"] or row["name"],
                "start_line": row["start_line"],
                "end_line": row["end_line"],
                "text": text,
                "tokens": set(textutil.tokenize(text)),
                "name_tokens": set(textutil.tokenize(row["name"] or "")),
            })
        self._chunks = chunks

    # ------------------------------------------------------------------ files

    def list_files(self) -> List[Dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT f.*, (SELECT COUNT(*) FROM chunks c WHERE c.file_id=f.id) AS chunk_count "
            "FROM files f ORDER BY f.name"
        ).fetchall()
        return [dict(r) for r in rows]

    def add_bytes(self, name: str, data: bytes, overwrite: bool = False) -> Dict[str, Any]:
        if not data:
            return {"success": False, "error": _i18n_t("knowledge_base_f47ea9a011", "内容为空")}
        max_bytes = self._max_bytes()
        if max_bytes and len(data) > max_bytes:
            return {"success": False, "error": _i18n_t("knowledge_base_5f1da50a0e", "文件超过大小上限 {0} 字节", (max_bytes))}
        safe = self._safe_name(name)
        if not self._allowed(safe):
            return {"success": False, "error": _i18n_t("knowledge_base_4e1b526a48", "扩展名不被允许")}
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return {"success": False, "error": _i18n_t("knowledge_base_a3b963d1cc", "仅支持 UTF-8 文本")}

        with self._lock:
            target = self.files_dir / safe
            if target.exists() and not overwrite:
                safe = self._unique_name(safe)
                target = self.files_dir / safe
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            row = self._conn.execute("SELECT id FROM files WHERE name=?", (safe,)).fetchone()
            if row:
                self._index_one(row["id"], safe, text)
            else:
                cur = self._conn.execute(
                    "INSERT INTO files(name, title, size, mtime, hash, indexed_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (safe, "", len(data), target.stat().st_mtime, self._hash(data), time.time()),
                )
                self._index_one(cur.lastrowid, safe, text)
            self._conn.commit()
            self._load_chunks()
        if self._semantic_enabled():
            self.build_semantic(force=True)
        return {"success": True, "name": safe, "size": len(data)}

    def add_text(self, name: str, text: str, overwrite: bool = False) -> Dict[str, Any]:
        return self.add_bytes(name, (text or "").encode("utf-8"), overwrite=overwrite)

    def import_path(self, path: str, overwrite: bool = False) -> Dict[str, Any]:
        source = Path(str(path)).expanduser()
        if not source.is_file():
            return {"success": False, "error": _i18n_t("knowledge_base_e5950fd7f2", "文件不存在: {0}", (path))}
        try:
            data = source.read_bytes()
        except Exception as exc:
            return {"success": False, "error": str(exc)}
        return self.add_bytes(source.name, data, overwrite=overwrite)

    def remove(self, name: str) -> Dict[str, Any]:
        safe = self._safe_name(name)
        with self._lock:
            row = self._conn.execute("SELECT id FROM files WHERE name=?", (safe,)).fetchone()
            if not row:
                base = os.path.basename(str(name or ""))
                row = self._conn.execute("SELECT id FROM files WHERE name=?", (base,)).fetchone()
                if row:
                    safe = base
            if not row:
                return {"success": False, "error": _i18n_t("knowledge_base_ffcf0a1eb0", "文件不存在")}
            self._delete_file_row(row["id"])
            self._conn.commit()
            path = self.files_dir / safe
            try:
                if path.is_file():
                    path.unlink()
            except OSError:
                pass
            self._load_chunks()
        if self._semantic_enabled():
            self.build_semantic(force=True)
        return {"success": True, "name": safe}

    def _delete_file_row(self, file_id: int) -> None:
        self._conn.execute("DELETE FROM chunks WHERE file_id=?", (file_id,))
        self._conn.execute("DELETE FROM files WHERE id=?", (file_id,))

    def get_file(self, name: str) -> Optional[Dict[str, Any]]:
        safe = self._safe_name(name)
        row = self._conn.execute("SELECT * FROM files WHERE name=?", (safe,)).fetchone()
        if not row:
            base = os.path.basename(str(name or ""))
            row = self._conn.execute("SELECT * FROM files WHERE name=?", (base,)).fetchone()
        return dict(row) if row else None

    def read_lines(self, name: str, start: int = 1, lines: int = 200) -> Dict[str, Any]:
        record = self.get_file(name)
        if not record:
            return {"success": False, "error": _i18n_t("knowledge_base_ffcf0a1eb0", "文件不存在")}
        path = self.files_dir / record["name"]
        try:
            all_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except Exception as exc:
            return {"success": False, "error": str(exc)}
        start = max(1, int(start or 1))
        lines = max(1, min(int(lines or 200), 2000))
        chunk = all_lines[start - 1:start - 1 + lines]
        return {
            "success": True,
            "name": record["name"],
            "title": record.get("title") or record["name"],
            "start_line": start,
            "end_line": start + len(chunk) - 1,
            "total_lines": len(all_lines),
            "content": "\n".join(chunk),
        }

    # --------------------------------------------------------------- search

    def _semantic_enabled(self) -> bool:
        cfg = self.config.get("embedding", {}) or {}
        return bool(cfg.get("enabled")) and self.embedder is not None and getattr(self.embedder, "configured", False)

    def build_semantic(self, force: bool = False) -> bool:
        if not self._semantic_enabled():
            return False
        self._load_chunks()
        model = str((self.config.get("embedding", {}) or {}).get("provider", "") or "")
        online = (self.config.get("embedding", {}) or {}).get("online", {}) or {}
        model_name = str(online.get("model") or "")
        try:
            import numpy as np  # noqa: F401
        except Exception:
            return False
        try:
            ids = [c["id"] for c in self._chunks]
            existing = self._semantic
            missing = [c for c in self._chunks if force or str(c["id"]) not in existing]
            if missing:
                texts = [c["text"] for c in missing]
                vectors = self.embedder.embed_batch(texts)
                for chunk, vec in zip(missing, vectors):
                    existing[str(chunk["id"])] = list(vec)
            # 清理已删除分块的向量
            valid = {str(i) for i in ids}
            existing = {k: v for k, v in existing.items() if k in valid}
            self._semantic = existing
            self._semantic_meta = {"model": model_name, "provider": model, "count": len(existing)}
            self._save_semantic()
            return True
        except Exception as exc:
            if self.debug:
                log.error(_i18n_t("knowledge_base_81add453f9", "语义索引构建失败: {0}", (exc)))
            return False

    def _save_semantic(self) -> None:
        try:
            import numpy as np
            ids = list(self._semantic.keys())
            vectors = np.array([self._semantic[i] for i in ids], dtype="float32") if ids else np.zeros((0, 0), dtype="float32")
            np.savez_compressed(
                str(self.semantic_path),
                ids=np.array(ids, dtype=object),
                vectors=vectors,
                meta=np.array([json.dumps(self._semantic_meta, ensure_ascii=False)], dtype=object),
            )
        except Exception:
            pass

    def _load_semantic(self) -> None:
        if not self.semantic_path.is_file():
            return
        try:
            import numpy as np
            data = np.load(str(self.semantic_path), allow_pickle=True)
            ids = list(data["ids"])
            vectors = data["vectors"]
            meta = data["meta"]
            self._semantic = {str(i): list(map(float, v)) for i, v in zip(ids, vectors)}
            if len(meta):
                try:
                    self._semantic_meta = json.loads(str(meta[0]))
                except Exception:
                    self._semantic_meta = {}
        except Exception:
            self._semantic = {}
            self._semantic_meta = {}

    def search(self, query: str, top_k: int = 5, min_score: float = 0.0) -> List[Dict[str, Any]]:
        query = (query or "").strip()
        if not query:
            return []
        retrieval_cfg = self.config.get("retrieval", {}) or {}
        with self._lock:
            chunks = list(self._chunks)

        scored: List[Dict[str, Any]] = []
        for chunk in chunks:
            score, hits = textutil.keyword_score(query, chunk["name"], chunk["text"], retrieval_cfg)
            if score > 0:
                scored.append({
                    "score": score,
                    "keyword_score": score,
                    "semantic_score": 0.0,
                    "hits": hits,
                    "name": chunk["name"],
                    "title": chunk["title"],
                    "start_line": chunk["start_line"],
                    "end_line": chunk["end_line"],
                    "text": chunk["text"],
                })

        max_keyword = max((c["score"] for c in scored), default=0.0)
        # 语义只在关键词较弱时才补充
        if self._semantic_enabled() and (max_keyword < 120):
            emb_cfg = self.config.get("embedding", {}) or {}
            min_sim = float(emb_cfg.get("min_similarity", 0.35) or 0.35)
            blend = float(emb_cfg.get("blend", 0.5) or 0.5)
            try:
                query_vec = self.embedder.embed(query)
            except Exception:
                query_vec = []
            if query_vec:
                semantic_scored: List[Dict[str, Any]] = []
                for chunk in chunks:
                    vec = self._semantic.get(str(chunk["id"]))
                    if not vec:
                        continue
                    sim = cosine(query_vec, vec)
                    if sim >= min_sim:
                        semantic_scored.append({
                            "score": sim * 200.0,
                            "keyword_score": 0.0,
                            "semantic_score": sim,
                            "hits": [],
                            "name": chunk["name"],
                            "title": chunk["title"],
                            "start_line": chunk["start_line"],
                            "end_line": chunk["end_line"],
                            "text": chunk["text"],
                        })
                # 合并：同名同块取较优
                merged: Dict[Tuple[str, int], Dict[str, Any]] = {}
                for item in scored + semantic_scored:
                    key = (item["name"], item["start_line"])
                    current = merged.get(key)
                    if current is None:
                        merged[key] = item
                    else:
                        current["semantic_score"] = max(
                            current["semantic_score"], item["semantic_score"])
                        current["keyword_score"] = max(
                            current["keyword_score"], item["keyword_score"])
                        # 两类检索都命中：按 blend 混合归一化后的分数
                        current["score"] = (
                            current["keyword_score"] * (1 - blend)
                            + current["semantic_score"] * 200.0 * blend
                        )
                        current["hits"] = list(dict.fromkeys(current["hits"] + item["hits"]))
                scored = list(merged.values())

        # 同一文件多个块：保留最高分，附带其它块的摘要
        best_by_file: Dict[str, Dict[str, Any]] = {}
        for item in scored:
            current = best_by_file.get(item["name"])
            if current is None or item["score"] > current["score"]:
                if current is not None:
                    item.setdefault("extra", []).extend(current.get("extra", []))
                    if current.get("snippet") and item["start_line"] != current["start_line"]:
                        item.setdefault("extra", []).append(current["snippet"])
                best_by_file[item["name"]] = item
            else:
                current.setdefault("extra", []).append(
                    textutil.extract_snippet(item["text"], item["hits"])
                )

        results = sorted(best_by_file.values(), key=lambda x: x["score"], reverse=True)
        output: List[Dict[str, Any]] = []
        for item in results:
            if item["score"] < min_score:
                continue
            snippet = textutil.extract_snippet(item["text"], item["hits"])
            output.append({
                "file": item["name"],
                "title": item["title"],
                "start_line": item["start_line"],
                "end_line": item["end_line"],
                "score": round(item["score"], 1),
                "keyword_score": round(item["keyword_score"], 1),
                "semantic_score": round(item["semantic_score"], 3),
                "hits": item["hits"],
                "snippet": snippet,
                "extra_snippets": [s for s in item.get("extra", []) if s][:2],
            })
            if len(output) >= max(1, int(top_k or 5)):
                break
        return output

    def find(self, query: str, limit: int = 20) -> List[Dict[str, Any]]:
        """按文件名查找。"""
        q = (query or "").strip().lower()
        tokens = textutil.terms(q) or [q]
        out: List[Dict[str, Any]] = []
        for record in self.list_files():
            name = (record.get("name") or "").lower()
            title = (record.get("title") or "").lower()
            if not q:
                out.append(record)
                continue
            if any(t in name or t in title for t in tokens):
                out.append(record)
        return out[:max(1, limit)]

    def stats(self) -> Dict[str, Any]:
        files = self.list_files()
        chunks = len(self._chunks)
        size = sum(int(f.get("size") or 0) for f in files)
        return {
            "enabled": True,
            "files": len(files),
            "chunks": chunks,
            "total_bytes": size,
            "semantic_enabled": self._semantic_enabled(),
            "semantic_vectors": len(self._semantic),
            "semantic_meta": self._semantic_meta,
            "data_dir": str(self.files_dir.parent),
        }

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass
