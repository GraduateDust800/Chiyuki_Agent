"""self_learning 存储层（SQLite）。

四张知识表：
- ``profiles``    用户画像
- ``expressions`` 表达风格（某人常用的口头禅 / 语气）
- ``jargon``      群组黑话
- ``dialogues``   few-shot 对话对（用户说什么 -> 助手该怎么回）

另有一张 ``term_stats`` 表持久化黑话统计挖掘器的词频快照（重启后继续挖掘）。

每条知识带 ``status``（pending / approved / rejected）、``weight``（强化 /
时间衰减后的活跃度）与 ``last_active``（最近一次出现/被引用时间）。
审核模式下只注入 approved。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional

_STATUSES = ("pending", "approved", "rejected")
_TABLES = {
    "profile": "profiles",
    "expression": "expressions",
    "jargon": "jargon",
    "dialogue": "dialogues",
}


class LearningStore:
    def __init__(self, db_path: str, debug: bool = False):
        self.db_path = str(db_path)
        self.debug = debug
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    # ---------------------------------------------------------------- schema

    def _init_schema(self) -> None:
        with self._lock:
            try:
                # WAL 允许「检索读」与「学习写」并发，降低锁竞争。
                self._conn.execute("PRAGMA journal_mode=WAL")
            except Exception:
                pass
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS profiles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    subject_name TEXT,
                    field TEXT NOT NULL,
                    value TEXT NOT NULL,
                    dedup TEXT NOT NULL,
                    confidence REAL DEFAULT 0.5,
                    weight REAL DEFAULT 1.0,
                    status TEXT DEFAULT 'approved',
                    source TEXT DEFAULT 'learn',
                    hits INTEGER DEFAULT 0,
                    last_active REAL,
                    created_at REAL,
                    updated_at REAL,
                    UNIQUE(scope, dedup)
                );
                CREATE TABLE IF NOT EXISTS expressions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL,
                    speaker TEXT,
                    text TEXT NOT NULL,
                    style TEXT,
                    tags TEXT,
                    example TEXT,
                    dedup TEXT NOT NULL,
                    count INTEGER DEFAULT 1,
                    confidence REAL DEFAULT 0.5,
                    weight REAL DEFAULT 1.0,
                    status TEXT DEFAULT 'approved',
                    source TEXT DEFAULT 'learn',
                    hits INTEGER DEFAULT 0,
                    last_active REAL,
                    created_at REAL,
                    updated_at REAL,
                    UNIQUE(scope, dedup)
                );
                CREATE TABLE IF NOT EXISTS jargon (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL,
                    term TEXT NOT NULL,
                    meaning TEXT,
                    examples TEXT,
                    dedup TEXT NOT NULL,
                    count INTEGER DEFAULT 1,
                    confidence REAL DEFAULT 0.5,
                    weight REAL DEFAULT 1.0,
                    status TEXT DEFAULT 'approved',
                    source TEXT DEFAULT 'learn',
                    hits INTEGER DEFAULT 0,
                    last_active REAL,
                    created_at REAL,
                    updated_at REAL,
                    UNIQUE(scope, dedup)
                );
                CREATE TABLE IF NOT EXISTS dialogues (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL,
                    speaker TEXT,
                    user_text TEXT NOT NULL,
                    reply_text TEXT NOT NULL,
                    style TEXT,
                    tags TEXT,
                    dedup TEXT NOT NULL,
                    count INTEGER DEFAULT 1,
                    confidence REAL DEFAULT 0.5,
                    weight REAL DEFAULT 1.0,
                    status TEXT DEFAULT 'approved',
                    source TEXT DEFAULT 'learn',
                    hits INTEGER DEFAULT 0,
                    last_active REAL,
                    created_at REAL,
                    updated_at REAL,
                    UNIQUE(scope, dedup)
                );
                CREATE TABLE IF NOT EXISTS term_stats (
                    scope TEXT NOT NULL,
                    term TEXT NOT NULL,
                    count INTEGER DEFAULT 1,
                    users TEXT,
                    first_seen REAL,
                    contexts TEXT,
                    updated_at REAL,
                    PRIMARY KEY(scope, term)
                );
                CREATE INDEX IF NOT EXISTS idx_profiles_scope ON profiles(scope);
                CREATE INDEX IF NOT EXISTS idx_expr_scope ON expressions(scope);
                CREATE INDEX IF NOT EXISTS idx_jargon_scope ON jargon(scope);
                CREATE INDEX IF NOT EXISTS idx_dialogue_scope ON dialogues(scope);
                """
            )
            # 旧库升级：补齐新增列（只加列，不删不改类型）。
            for table in ("profiles", "expressions", "jargon"):
                self._ensure_column(table, "weight", "REAL DEFAULT 1.0")
                self._ensure_column(table, "last_active", "REAL")
            for table in ("expressions", "jargon"):
                self._ensure_column(table, "hits", "INTEGER DEFAULT 0")
                self._ensure_column(table, "count", "INTEGER DEFAULT 1")
            self._conn.commit()

    def _ensure_column(self, table: str, column: str, ddl: str) -> None:
        cols = {row[1] for row in self._conn.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

    @staticmethod
    def _key(*parts: Any) -> str:
        return "\u0001".join(str(p or "").strip().lower() for p in parts)

    # ------------------------------------------------------------------ upsert

    def upsert_profile(self, scope: str, subject: str, subject_name: str,
                       field: str, value: str, confidence: float = 0.5,
                       status: str = "approved", source: str = "learn") -> bool:
        value = (value or "").strip()
        if not value:
            return False
        now = time.time()
        dedup = self._key(field, value)
        status = status if status in _STATUSES else "approved"
        with self._lock:
            row = self._conn.execute(
                "SELECT id, confidence, weight FROM profiles WHERE scope=? AND dedup=?",
                (scope, dedup)).fetchone()
            if row:
                self._conn.execute(
                    "UPDATE profiles SET subject_name=?, confidence=?, weight=MIN(5.0, COALESCE(weight,1.0)+0.5), "
                    "hits=hits+1, last_active=?, updated_at=? WHERE id=?",
                    (subject_name, max(float(row["confidence"] or 0), float(confidence or 0)),
                     now, now, row["id"]))
            else:
                self._conn.execute(
                    "INSERT INTO profiles(scope, subject, subject_name, field, value, "
                    "dedup, confidence, weight, status, source, hits, last_active, "
                    "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (scope, subject, subject_name, field, value, dedup,
                     float(confidence or 0.5), 1.0, status, source, 0, now, now, now))
            self._conn.commit()
        return True

    def upsert_expression(self, scope: str, text: str, style: str = "",
                          speaker: str = "", tags: Optional[list] = None,
                          example: str = "", confidence: float = 0.5,
                          status: str = "approved", source: str = "learn") -> bool:
        text = (text or "").strip()
        if not text:
            return False
        now = time.time()
        dedup = self._key(text)
        status = status if status in _STATUSES else "approved"
        with self._lock:
            row = self._conn.execute(
                "SELECT id, count, confidence, weight FROM expressions WHERE scope=? AND dedup=?",
                (scope, dedup)).fetchone()
            if row:
                self._conn.execute(
                    "UPDATE expressions SET count=count+1, weight=MIN(5.0, COALESCE(weight,1.0)+0.5), "
                    "style=COALESCE(NULLIF(?,''),style), speaker=COALESCE(NULLIF(?,''),speaker), "
                    "tags=COALESCE(NULLIF(?,''),tags), example=COALESCE(NULLIF(?,''),example), "
                    "confidence=?, last_active=?, updated_at=? WHERE id=?",
                    (style, speaker, json.dumps(tags or [], ensure_ascii=False),
                     example, max(float(row["confidence"] or 0), float(confidence or 0)),
                     now, now, row["id"]))
            else:
                self._conn.execute(
                    "INSERT INTO expressions(scope, speaker, text, style, tags, example, "
                    "dedup, count, confidence, weight, status, source, hits, last_active, "
                    "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (scope, speaker, text, style, json.dumps(tags or [], ensure_ascii=False),
                     example, dedup, 1, float(confidence or 0.5), 1.0, status, source,
                     0, now, now, now))
            self._conn.commit()
        return True

    def upsert_jargon(self, scope: str, term: str, meaning: str = "",
                      examples: Optional[list] = None, confidence: float = 0.5,
                      status: str = "approved", source: str = "learn") -> bool:
        term = (term or "").strip()
        if not term:
            return False
        now = time.time()
        dedup = self._key(term)
        status = status if status in _STATUSES else "approved"
        with self._lock:
            row = self._conn.execute(
                "SELECT id, count, confidence, meaning, weight FROM jargon WHERE scope=? AND dedup=?",
                (scope, dedup)).fetchone()
            if row:
                # 已有条目的含义不因新一次空结果而被清空（COALESCE 保留旧值）。
                self._conn.execute(
                    "UPDATE jargon SET count=count+1, weight=MIN(5.0, COALESCE(weight,1.0)+0.5), "
                    "meaning=COALESCE(NULLIF(?,''),meaning), "
                    "examples=COALESCE(NULLIF(?,''),examples), confidence=?, last_active=?, "
                    "updated_at=? WHERE id=?",
                    (meaning, json.dumps(examples or [], ensure_ascii=False),
                     max(float(row["confidence"] or 0), float(confidence or 0)), now, now, row["id"]))
            else:
                self._conn.execute(
                    "INSERT INTO jargon(scope, term, meaning, examples, dedup, count, "
                    "confidence, weight, status, source, hits, last_active, created_at, updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (scope, term, meaning, json.dumps(examples or [], ensure_ascii=False),
                     dedup, 1, float(confidence or 0.5), 1.0, status, source, 0, now, now, now))
            self._conn.commit()
        return True

    def upsert_dialogue(self, scope: str, user_text: str, reply_text: str,
                        speaker: str = "", style: str = "",
                        tags: Optional[list] = None, confidence: float = 0.6,
                        status: str = "approved", source: str = "learn") -> bool:
        user_text = (user_text or "").strip()
        reply_text = (reply_text or "").strip()
        if not user_text or not reply_text:
            return False
        now = time.time()
        dedup = self._key(user_text, reply_text)
        status = status if status in _STATUSES else "approved"
        with self._lock:
            row = self._conn.execute(
                "SELECT id, count, weight FROM dialogues WHERE scope=? AND dedup=?",
                (scope, dedup)).fetchone()
            if row:
                self._conn.execute(
                    "UPDATE dialogues SET count=count+1, weight=MIN(5.0, COALESCE(weight,1.0)+0.5), "
                    "style=COALESCE(NULLIF(?,''),style), speaker=COALESCE(NULLIF(?,''),speaker), "
                    "last_active=?, updated_at=? WHERE id=?",
                    (style, speaker, now, now, row["id"]))
            else:
                self._conn.execute(
                    "INSERT INTO dialogues(scope, speaker, user_text, reply_text, style, tags, "
                    "dedup, count, confidence, weight, status, source, hits, last_active, "
                    "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (scope, speaker, user_text, reply_text, style,
                     json.dumps(tags or [], ensure_ascii=False), dedup, 1,
                     float(confidence or 0.5), 1.0, status, source, 0, now, now, now))
            self._conn.commit()
        return True

    # ------------------------------------------------------------------ query

    def _rows(self, kind: str, where: str = "", params: tuple = (),
              order: str = "weight DESC, updated_at DESC", limit: int = 0) -> List[Dict[str, Any]]:
        table = _TABLES.get(kind)
        if not table:
            return []
        sql = f"SELECT * FROM {table}"
        if where:
            sql += f" WHERE {where}"
        if order:
            sql += f" ORDER BY {order}"
        if limit:
            sql += f" LIMIT {int(limit)}"
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        out: List[Dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            for key in ("tags", "examples"):
                if key in item and isinstance(item[key], str):
                    try:
                        item[key] = json.loads(item[key])
                    except Exception:
                        item[key] = []
            out.append(item)
        return out

    def list_items(self, kind: str, scope: Optional[str] = None,
                   status: Optional[str] = None, query: str = "",
                   limit: int = 200) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if scope:
            clauses.append("scope=?")
            params.append(scope)
        if status:
            clauses.append("status=?")
            params.append(status)
        where = " AND ".join(clauses)
        rows = self._rows(kind, where, tuple(params), limit=limit)
        q = (query or "").strip().lower()
        if q:
            def hay(item: Dict[str, Any]) -> str:
                return " ".join(
                    str(v) for v in item.values() if not isinstance(v, (list, dict))
                ).lower()
            rows = [r for r in rows if q in hay(r)]
        return rows

    def get_item(self, kind: str, item_id: int) -> Optional[Dict[str, Any]]:
        table = _TABLES.get(kind)
        if not table:
            return None
        with self._lock:
            row = self._conn.execute(
                f"SELECT * FROM {table} WHERE id=?", (int(item_id),)).fetchone()
        return dict(row) if row else None

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            def count(table: str, status: Optional[str] = None) -> int:
                if status:
                    row = self._conn.execute(
                        f"SELECT COUNT(*) c FROM {table} WHERE status=?", (status,)).fetchone()
                else:
                    row = self._conn.execute(f"SELECT COUNT(*) c FROM {table}").fetchone()
                return int(row["c"] if row else 0)

            scopes = [r["scope"] for r in self._conn.execute(
                "SELECT DISTINCT scope FROM profiles "
                "UNION SELECT DISTINCT scope FROM expressions "
                "UNION SELECT DISTINCT scope FROM jargon "
                "UNION SELECT DISTINCT scope FROM dialogues").fetchall()]
            terms = self._conn.execute("SELECT COUNT(*) c FROM term_stats").fetchone()
            return {
                "enabled": True,
                "profiles": count("profiles"),
                "expressions": count("expressions"),
                "jargon": count("jargon"),
                "dialogues": count("dialogues"),
                "terms": int(terms["c"] if terms else 0),
                "pending": (
                    count("profiles", "pending") + count("expressions", "pending")
                    + count("jargon", "pending") + count("dialogues", "pending")
                ),
                "scopes": sorted(scopes),
            }

    def set_status(self, kind: str, item_id: int, status: str) -> bool:
        table = _TABLES.get(kind)
        if not table or status not in _STATUSES:
            return False
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE {table} SET status=?, updated_at=? WHERE id=?",
                (status, time.time(), int(item_id)))
            self._conn.commit()
        return cur.rowcount > 0

    def delete(self, kind: str, item_id: int) -> bool:
        table = _TABLES.get(kind)
        if not table:
            return False
        with self._lock:
            cur = self._conn.execute(f"DELETE FROM {table} WHERE id=?", (int(item_id),))
            self._conn.commit()
        return cur.rowcount > 0

    def clear(self, kind: Optional[str] = None, scope: Optional[str] = None) -> int:
        tables = [_TABLES[kind]] if kind in _TABLES else list(_TABLES.values())
        removed = 0
        with self._lock:
            for table in tables:
                if scope:
                    cur = self._conn.execute(f"DELETE FROM {table} WHERE scope=?", (scope,))
                else:
                    cur = self._conn.execute(f"DELETE FROM {table}")
                removed += cur.rowcount
            self._conn.commit()
        return removed

    def touch_many(self, items: List[tuple]) -> None:
        """条目被注入/引用时刷新活跃度（hits+1、last_active=now）。

        刷新 ``last_active`` 会减缓时间衰减，从而实现「常被用到的知识更长寿」
        的隐式强化。整批做一次提交，避免每轮多次写盘。
        """
        if not items:
            return
        now = time.time()
        grouped: Dict[str, List[int]] = {}
        for kind, item_id in items:
            table = _TABLES.get(kind)
            if table:
                grouped.setdefault(table, []).append(int(item_id))
        if not grouped:
            return
        with self._lock:
            for table, ids in grouped.items():
                marks = ",".join("?" for _ in ids)
                self._conn.execute(
                    f"UPDATE {table} SET hits=COALESCE(hits,0)+1, last_active=? "
                    f"WHERE id IN ({marks})", [now, *ids])
            self._conn.commit()

    # ------------------------------------------------------------------ decay

    def apply_decay(self, half_life_days: float, min_weight: float = 0.05,
                    delete_below: float = 0.0) -> Dict[str, Dict[str, int]]:
        """对四张知识表做时间衰减。

        权重按 ``0.5 ** (age / half_life_days)`` 指数衰减，并钳制在
        ``min_weight`` 以上；低于 ``delete_below``（默认 0 表示不删除）才移除。
        衰减后的低权重条目仍在库中可见，只是不再被检索注入。
        """
        now = time.time()
        half_life = max(0.5, float(half_life_days or 30))
        result: Dict[str, Dict[str, int]] = {}
        with self._lock:
            for kind, table in _TABLES.items():
                updated = 0
                deleted = 0
                rows = self._conn.execute(
                    f"SELECT id, weight, last_active, updated_at FROM {table}").fetchall()
                to_delete: List[int] = []
                for row in rows:
                    last = float(row["last_active"] or row["updated_at"] or now)
                    age_days = max(0.0, (now - last) / 86400.0)
                    factor = 0.5 ** (age_days / half_life)
                    old_weight = float(row["weight"] if row["weight"] is not None else 1.0)
                    new_weight = max(float(min_weight), old_weight * factor)
                    if delete_below and new_weight <= float(delete_below) and age_days >= half_life:
                        to_delete.append(int(row["id"]))
                        continue
                    if abs(new_weight - old_weight) > 1e-6:
                        self._conn.execute(
                            f"UPDATE {table} SET weight=? WHERE id=?", (new_weight, row["id"]))
                        updated += 1
                if to_delete and delete_below:
                    marks = ",".join("?" for _ in to_delete)
                    cur = self._conn.execute(f"DELETE FROM {table} WHERE id IN ({marks})", to_delete)
                    deleted += cur.rowcount
                result[kind] = {"updated": updated, "deleted": deleted}
            self._conn.commit()
        return result

    # ------------------------------------------------------------- term stats

    def load_term_stats(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT scope, term, count, users, first_seen, contexts FROM term_stats").fetchall()
        out: List[Dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            for key, default in (("users", {}), ("contexts", [])):
                raw = item.get(key)
                if isinstance(raw, str):
                    try:
                        item[key] = json.loads(raw)
                    except Exception:
                        item[key] = default
            out.append(item)
        return out

    def save_term_stats(self, rows: List[Dict[str, Any]]) -> None:
        if not rows:
            return
        now = time.time()
        with self._lock:
            for row in rows:
                self._conn.execute(
                    "INSERT INTO term_stats(scope, term, count, users, first_seen, contexts, updated_at) "
                    "VALUES(?,?,?,?,?,?,?) "
                    "ON CONFLICT(scope, term) DO UPDATE SET "
                    "count=MAX(term_stats.count, excluded.count), users=excluded.users, "
                    "first_seen=COALESCE(term_stats.first_seen, excluded.first_seen), "
                    "contexts=excluded.contexts, updated_at=excluded.updated_at",
                    (row.get("scope"), row.get("term"), int(row.get("count") or 0),
                     json.dumps(row.get("users") or {}, ensure_ascii=False),
                     row.get("first_seen") or now,
                     json.dumps(row.get("contexts") or [], ensure_ascii=False), now))
            self._conn.commit()

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass
