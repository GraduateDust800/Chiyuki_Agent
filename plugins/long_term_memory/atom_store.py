"""SQLite 记忆原子存储（含 FTS5 全文索引 + numpy 向量）。

移植自另一个桌宠的 ``memory/atom_store.py``：
- ``atoms`` 表保存记忆原子，``atom_tags`` 保存标签，``atoms_fts`` 提供 BM25 关键词检索；
- 向量以 ``vectors.npy`` 单独持久化（结构数组：id + vector）。

额外保留了 Chiyuki 的 ``scope`` / ``person`` 字段，用于多会话（QQ 群/私聊）
记忆隔离；检索时可按允许的 scope 过滤。
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from .models import MemoryAtom, AtomType, AtomStatus


_SCHEMA = """
CREATE TABLE IF NOT EXISTS atoms (
    atom_id TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    atom_type TEXT NOT NULL DEFAULT 'unknown',
    importance REAL NOT NULL DEFAULT 5.0,
    decay_type TEXT NOT NULL DEFAULT 'linear',
    status TEXT NOT NULL DEFAULT 'active',
    created_at REAL NOT NULL,
    accessed_at REAL NOT NULL,
    ttl REAL,
    source TEXT DEFAULT '',
    scope TEXT DEFAULT 'global',
    person TEXT DEFAULT '',
    metadata TEXT DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS atom_tags (
    atom_id TEXT NOT NULL,
    tag TEXT NOT NULL,
    PRIMARY KEY (atom_id, tag),
    FOREIGN KEY (atom_id) REFERENCES atoms(atom_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_atoms_type ON atoms(atom_type);
CREATE INDEX IF NOT EXISTS idx_atoms_status ON atoms(status);
CREATE INDEX IF NOT EXISTS idx_atoms_created ON atoms(created_at);
CREATE INDEX IF NOT EXISTS idx_atoms_importance ON atoms(importance);
CREATE INDEX IF NOT EXISTS idx_atoms_accessed ON atoms(accessed_at);
CREATE INDEX IF NOT EXISTS idx_atoms_scope ON atoms(scope);
"""


def _parse_json(text: Optional[str], default: Any) -> Any:
    if not text:
        return default
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return default


class AtomStore:
    def __init__(self, db_path: str, vector_path: str, debug: bool = False,
                 load_vectors: bool = True):
        # ``load_vectors=False`` is for read-only admin views. Do not mutate
        # such a store: saving would rewrite vectors.npy from the empty cache.
        self._db_path = Path(db_path)
        self._vector_path = Path(vector_path)
        self.debug = debug
        self._vectors: Dict[str, np.ndarray] = {}
        self._scope_cache: Dict[str, Tuple[str, str]] = {}
        self._conn: Optional[sqlite3.Connection] = None
        self._init_db()
        if load_vectors:
            self._load_vectors()
        self._load_scopes()

    # ------------------------------------------------------------------ setup

    def _init_db(self) -> None:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(_SCHEMA)

        # 兼容旧库：若缺少 scope/person 列则补上
        cols = {row["name"] for row in self._conn.execute("PRAGMA table_info(atoms)")}
        if "scope" not in cols:
            self._conn.execute("ALTER TABLE atoms ADD COLUMN scope TEXT DEFAULT 'global'")
        if "person" not in cols:
            self._conn.execute("ALTER TABLE atoms ADD COLUMN person TEXT DEFAULT ''")
        self._conn.commit()

        fts_exists = self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='atoms_fts'"
        ).fetchone()
        if not fts_exists:
            self._conn.executescript("""
                CREATE VIRTUAL TABLE IF NOT EXISTS atoms_fts USING fts5(
                    content, atom_type,
                    content=atoms, content_rowid=rowid,
                    tokenize='unicode61'
                );

                CREATE TRIGGER IF NOT EXISTS atoms_ai AFTER INSERT ON atoms BEGIN
                    INSERT INTO atoms_fts(rowid, content, atom_type)
                    VALUES (new.rowid, new.content, new.atom_type);
                END;

                CREATE TRIGGER IF NOT EXISTS atoms_ad AFTER DELETE ON atoms BEGIN
                    INSERT INTO atoms_fts(atoms_fts, rowid, content, atom_type)
                    VALUES ('delete', old.rowid, old.content, old.atom_type);
                END;

                CREATE TRIGGER IF NOT EXISTS atoms_au AFTER UPDATE ON atoms BEGIN
                    INSERT INTO atoms_fts(atoms_fts, rowid, content, atom_type)
                    VALUES ('delete', old.rowid, old.content, old.atom_type);
                    INSERT INTO atoms_fts(rowid, content, atom_type)
                    VALUES (new.rowid, new.content, new.atom_type);
                END;
            """)
            self._rebuild_fts_if_empty()

    def _rebuild_fts_if_empty(self) -> None:
        count = self._conn.execute("SELECT COUNT(*) FROM atoms_fts").fetchone()[0]
        if count == 0:
            total = self._conn.execute("SELECT COUNT(*) FROM atoms").fetchone()[0]
            if total > 0:
                self._conn.execute("INSERT INTO atoms_fts(atoms_fts) VALUES('rebuild')")
                self._conn.commit()

    def _load_vectors(self) -> None:
        if not self._vector_path.exists():
            return
        try:
            data = np.load(str(self._vector_path), allow_pickle=False)
            if isinstance(data, np.ndarray) and data.dtype.names:
                ids = data["id"]
                vecs = data["vector"]
                for i in range(len(ids)):
                    self._vectors[str(ids[i])] = vecs[i]
        except Exception:
            self._vectors = {}

    def _save_vectors(self) -> None:
        if not self._vectors:
            try:
                if self._vector_path.exists():
                    os.remove(str(self._vector_path))
            except OSError:
                pass
            return
        ids = list(self._vectors.keys())
        vecs = np.array([self._vectors[i] for i in ids], dtype=np.float32)
        dt = np.dtype([("id", "U64"), ("vector", np.float32, (vecs.shape[1],))])
        arr = np.empty(len(ids), dtype=dt)
        arr["id"] = ids
        arr["vector"] = vecs
        self._vector_path.parent.mkdir(parents=True, exist_ok=True)
        np.save(str(self._vector_path), arr)

    def _load_scopes(self) -> None:
        try:
            rows = self._conn.execute("SELECT atom_id, scope, person FROM atoms").fetchall()
            self._scope_cache = {
                row["atom_id"]: (row["scope"] or "global", row["person"] or "")
                for row in rows
            }
        except Exception:
            self._scope_cache = {}

    # ------------------------------------------------------------------ writes

    def add(self, atom: MemoryAtom) -> str:
        atom_id = atom.atom_id or str(uuid.uuid4())
        now = time.time()
        self._conn.execute(
            """INSERT OR REPLACE INTO atoms
               (atom_id, content, atom_type, importance, decay_type, status,
                created_at, accessed_at, ttl, source, scope, person, metadata)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (atom_id, atom.content, atom.atom_type.value, atom.importance,
             atom.decay_type.value, atom.status.value,
             atom.created_at or now, atom.accessed_at or now,
             atom.ttl, atom.source, atom.scope or "global", atom.person or "",
             json.dumps(atom.metadata, ensure_ascii=False)),
        )
        self._conn.commit()
        self._scope_cache[atom_id] = (atom.scope or "global", atom.person or "")
        if atom.embedding is not None:
            self._vectors[atom_id] = np.array(atom.embedding, dtype=np.float32)
            self._save_vectors()
        return atom_id

    def add_tags(self, atom_id: str, tags: Sequence[str]) -> None:
        for tag in tags:
            tag = str(tag).strip()
            if not tag:
                continue
            self._conn.execute(
                "INSERT OR IGNORE INTO atom_tags (atom_id, tag) VALUES (?,?)",
                (atom_id, tag),
            )
        self._conn.commit()

    def get_tags(self, atom_id: str) -> List[str]:
        rows = self._conn.execute(
            "SELECT tag FROM atom_tags WHERE atom_id=? ORDER BY tag", (atom_id,)
        ).fetchall()
        return [row["tag"] for row in rows]

    def get(self, atom_id: str) -> Optional[MemoryAtom]:
        row = self._conn.execute(
            "SELECT * FROM atoms WHERE atom_id=?", (atom_id,)
        ).fetchone()
        if not row:
            return None
        atom = self._row_to_atom(row)
        embedding = self._vectors.get(atom_id)
        if embedding is not None:
            atom.embedding = embedding.tolist()
        atom.metadata = dict(atom.metadata)
        tags = self.get_tags(atom_id)
        if tags:
            atom.metadata["tags"] = tags
        return atom

    def update(self, atom: MemoryAtom) -> bool:
        self._conn.execute(
            """UPDATE atoms SET content=?, atom_type=?, importance=?,
               decay_type=?, status=?, accessed_at=?, ttl=?, source=?, scope=?,
               person=?, metadata=?
               WHERE atom_id=?""",
            (atom.content, atom.atom_type.value, atom.importance,
             atom.decay_type.value, atom.status.value,
             atom.accessed_at or time.time(),
             atom.ttl, atom.source, atom.scope or "global", atom.person or "",
             json.dumps(atom.metadata, ensure_ascii=False),
             atom.atom_id),
        )
        self._conn.commit()
        self._scope_cache[atom.atom_id] = (atom.scope or "global", atom.person or "")
        if atom.embedding is not None:
            self._vectors[atom.atom_id] = np.array(atom.embedding, dtype=np.float32)
            self._save_vectors()
        return True

    def update_status(self, atom_id: str, status: AtomStatus) -> None:
        self._conn.execute(
            "UPDATE atoms SET status=? WHERE atom_id=?", (status.value, atom_id)
        )
        self._conn.commit()

    def touch(self, atom_id: str, when: Optional[float] = None) -> None:
        self._conn.execute(
            "UPDATE atoms SET accessed_at=? WHERE atom_id=?",
            (when or time.time(), atom_id),
        )
        self._conn.commit()

    def delete(self, atom_id: str) -> bool:
        self._conn.execute("DELETE FROM atoms WHERE atom_id=?", (atom_id,))
        self._conn.commit()
        self._vectors.pop(atom_id, None)
        self._scope_cache.pop(atom_id, None)
        self._save_vectors()
        return True

    def clear(self) -> None:
        self._conn.execute("DELETE FROM atoms")
        try:
            self._conn.execute("DELETE FROM atoms_fts")
        except Exception:
            pass
        self._conn.commit()
        self._vectors.clear()
        self._scope_cache.clear()
        if self._vector_path.exists():
            try:
                os.remove(str(self._vector_path))
            except OSError:
                pass

    # ------------------------------------------------------------------ reads

    def count(self, status: Optional[AtomStatus] = None) -> int:
        if status:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM atoms WHERE status=?", (status.value,)
            ).fetchone()
        else:
            row = self._conn.execute("SELECT COUNT(*) FROM atoms").fetchone()
        return row[0] if row else 0

    def list_by_status(self, status: AtomStatus, limit: int = 100,
                       offset: int = 0) -> List[MemoryAtom]:
        rows = self._conn.execute(
            "SELECT * FROM atoms WHERE status=? ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (status.value, limit, offset),
        ).fetchall()
        return [self._row_to_atom(r) for r in rows]

    def get_all(self) -> List[MemoryAtom]:
        rows = self._conn.execute(
            "SELECT * FROM atoms WHERE status != 'forgotten' ORDER BY created_at DESC"
        ).fetchall()
        return [self._row_to_atom(r) for r in rows]

    def get_expired_atoms(self) -> List[MemoryAtom]:
        now = time.time()
        rows = self._conn.execute(
            """SELECT * FROM atoms
               WHERE ttl IS NOT NULL
                 AND (created_at + ttl) < ?
                 AND status != 'forgotten'""",
            (now,),
        ).fetchall()
        return [self._row_to_atom(r) for r in rows]

    # ---------------------------------------------------------------- search

    def _scope_allowed(self, atom_id: str, allowed_scopes: Optional[Sequence[str]]) -> bool:
        if allowed_scopes is None:
            return True
        scope = self._scope_cache.get(atom_id, ("global", ""))[0]
        return scope in allowed_scopes

    def _to_fts_query(self, query: str) -> str:
        words = self._tokenize_query(query)
        if words:
            return " OR ".join(words)
        q = query.strip()
        return q if len(q) >= 2 else ""

    def _tokenize_query(self, query: str) -> List[str]:
        try:
            import jieba
            words = jieba.lcut(query)
            return [w.strip() for w in words if len(w.strip()) >= 2]
        except ImportError:
            pass
        return [q.strip() for q in query.split() if len(q.strip()) >= 2]

    def search_bm25(self, query: str, top_k: int = 10,
                    allowed_scopes: Optional[Sequence[str]] = None
                    ) -> List[Tuple[MemoryAtom, float]]:
        try:
            fts_query = self._to_fts_query(query)
            if not fts_query:
                return self.search_keyword(query, top_k=top_k,
                                           allowed_scopes=allowed_scopes)
            rows = self._conn.execute(
                """SELECT a.*, rank FROM atoms_fts
                   JOIN atoms a ON atoms_fts.rowid = a.rowid
                   WHERE atoms_fts MATCH ? AND a.status != 'forgotten'
                   ORDER BY rank
                   LIMIT ?""",
                (fts_query, max(top_k * 3, top_k)),
            ).fetchall()
            results: List[Tuple[MemoryAtom, float]] = []
            for row in rows:
                atom = self._row_to_atom(row)
                if not self._scope_allowed(atom.atom_id, allowed_scopes):
                    continue
                rank = row["rank"] if "rank" in row.keys() else 0
                score = 1.0 / (1.0 + abs(rank))
                results.append((atom, score))
                if len(results) >= top_k:
                    break
            if not results:
                return self.search_keyword(query, top_k=top_k,
                                           allowed_scopes=allowed_scopes)
            return results
        except sqlite3.OperationalError:
            return self.search_keyword(query, top_k=top_k,
                                       allowed_scopes=allowed_scopes)

    def search_keyword(self, query: str, top_k: int = 10,
                       allowed_scopes: Optional[Sequence[str]] = None
                       ) -> List[Tuple[MemoryAtom, float]]:
        terms = self._tokenize_query(query)
        if not terms:
            return []

        def _query(joiner: str, limit: int):
            like_clauses = f" {joiner} ".join(
                "a.content LIKE ?" for _ in terms)
            params = [f"%{t}%" for t in terms]
            return self._conn.execute(
                f"""SELECT a.* FROM atoms a
                    WHERE a.status != 'forgotten' AND ({like_clauses})
                    ORDER BY a.importance DESC, a.created_at DESC
                    LIMIT ?""",
                (*params, max(limit, top_k)),
            ).fetchall()

        results: List[Tuple[MemoryAtom, float]] = []
        for row in _query("AND", top_k * 3):
            atom = self._row_to_atom(row)
            if not self._scope_allowed(atom.atom_id, allowed_scopes):
                continue
            results.append((atom, 0.5))
            if len(results) >= top_k:
                return results

        # Multi-keyword queries often describe one memory in several words
        # ("蓝色 草莓"), while the atom contains them in a phrase. An AND-only
        # fallback misses those; retry with OR and rank by how many terms hit.
        if results:
            return results
        scored: List[Tuple[int, MemoryAtom]] = []
        for row in _query("OR", max(top_k * 10, 50)):
            atom = self._row_to_atom(row)
            if not self._scope_allowed(atom.atom_id, allowed_scopes):
                continue
            hay = (atom.content or "").lower()
            hits = sum(1 for term in terms if term.lower() in hay)
            if hits:
                scored.append((hits, atom))
        scored.sort(
            key=lambda item: (item[0], item[1].importance, item[1].created_at),
            reverse=True,
        )
        return [
            (atom, 0.4 + 0.1 * hits)
            for hits, atom in scored[:top_k]
        ]

    def search_vector(self, query_vec: Sequence[float], top_k: int = 10,
                      min_score: float = 0.2,
                      allowed_scopes: Optional[Sequence[str]] = None
                      ) -> List[Tuple[MemoryAtom, float]]:
        if not self._vectors:
            return []
        ids = list(self._vectors.keys())
        if not ids:
            return []
        mat = np.array([self._vectors[i] for i in ids], dtype=np.float32)
        q = np.asarray(query_vec, dtype=np.float32)
        norms = np.linalg.norm(mat, axis=1) * np.linalg.norm(q) + 1e-8
        sims = np.dot(mat, q) / norms

        order = np.argsort(sims)[::-1]
        results: List[Tuple[MemoryAtom, float]] = []
        for idx in order:
            score = float(sims[idx])
            if score <= min_score:
                break
            atom_id = ids[int(idx)]
            if not self._scope_allowed(atom_id, allowed_scopes):
                continue
            atom = self.get(atom_id)
            if atom and atom.status != AtomStatus.FORGOTTEN:
                results.append((atom, score))
            if len(results) >= top_k:
                break
        return results

    # ------------------------------------------------------------------ close

    def close(self) -> None:
        if self._conn:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    def _row_to_atom(self, row: sqlite3.Row) -> MemoryAtom:
        keys = row.keys()
        return MemoryAtom(
            atom_id=row["atom_id"],
            content=row["content"],
            atom_type=AtomType(row["atom_type"]),
            importance=row["importance"],
            decay_type=row["decay_type"],
            status=AtomStatus(row["status"]),
            created_at=row["created_at"],
            accessed_at=row["accessed_at"],
            ttl=row["ttl"],
            source=row["source"] or "",
            metadata=_parse_json(row["metadata"], {}),
            scope=(row["scope"] if "scope" in keys else "global") or "global",
            person=(row["person"] if "person" in keys else "") or "",
        )
