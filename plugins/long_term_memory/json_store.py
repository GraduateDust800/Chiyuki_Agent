"""用户可手动编辑的 JSON 记忆文件（user_memory.json）。

移植自另一个桌宠的 ``memory/json_store.py``：启动时读取该文件，把每条记忆
以确定性 atom_id 同步进 AtomStore（重启不会重复插入）。用户可直接编辑该文件
注入永久记忆（用户档案、约定、偏好），也可由 AI 工具 ``add_persistent_memory``
写入。

JSON 格式::

    {
      "memories": [
        {"content": "用户喜欢苹果", "type": "preference", "importance": 8, "tags": ["food"]}
      ]
    }
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("long_term_memory")

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from .atom_store import AtomStore
from .models import MemoryAtom, AtomType

from src.logger import get_logger

log = get_logger("long_term_memory")


SOURCE_TAG = "user_json"


def _deterministic_id(content: str) -> str:
    h = hashlib.md5(content.encode("utf-8")).hexdigest()[:16]
    return f"user_json_{h}"


class UserJsonMemory:
    """用户可手动编辑的 JSON 记忆文件管理器。"""

    def __init__(self, json_path: str, debug: bool = False):
        self._path = Path(json_path)
        self.debug = debug

    def load(self) -> List[Dict[str, Any]]:
        if not self._path.exists():
            return []
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError) as exc:
            if self.debug:
                log.error(_i18n_t("long_term_memory_ab1fd644cd", "加载失败: {0}", (exc)))
            return []

        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            items = data.get("memories", [])
        else:
            items = []
        return [m for m in items if isinstance(m, dict) and m.get("content")]

    def save(self, items: List[Dict[str, Any]]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._path, "w", encoding="utf-8") as f:
            json.dump({"memories": items}, f, ensure_ascii=False, indent=2)

    def ensure_exists(self) -> None:
        if self._path.exists():
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._path, "w", encoding="utf-8") as f:
            json.dump({}, f, ensure_ascii=False, indent=2)

    def sync_to_store(self, store: AtomStore) -> int:
        """把 JSON 中的记忆同步进 AtomStore（确定性 id 去重/更新）。"""
        items = self.load()
        if not items:
            return 0

        count = 0
        for item in items:
            content = str(item.get("content", "")).strip()
            if not content:
                continue
            try:
                atom_type = AtomType(item.get("type", "unknown"))
            except ValueError:
                atom_type = AtomType.UNKNOWN

            importance = float(item.get("importance", 7.0))
            importance = max(1.0, min(10.0, importance))

            tags = item.get("tags") or []
            if isinstance(tags, str):
                tags = [t.strip() for t in tags.split(",") if t.strip()]

            atom_id = _deterministic_id(content)
            metadata: Dict[str, Any] = {"source_file": SOURCE_TAG}
            note = item.get("note")
            if note:
                metadata["note"] = str(note)

            atom = MemoryAtom(
                atom_id=atom_id,
                content=content,
                atom_type=atom_type,
                importance=importance,
                source=SOURCE_TAG,
                metadata=metadata,
                ttl=None,
            )
            store.add(atom)
            if tags:
                store.add_tags(atom_id, tags)
            count += 1
        return count

    def add(self, content: str, atom_type: str = "unknown",
            importance: float = 7.0, tags: Optional[List[str]] = None,
            note: str = "") -> Dict[str, Any]:
        items = self.load()
        entry: Dict[str, Any] = {
            "content": content,
            "type": atom_type,
            "importance": importance,
        }
        if tags:
            entry["tags"] = tags
        if note:
            entry["note"] = note
        items.append(entry)
        self.save(items)
        return {"success": True, "count": len(items), "entry": entry}

    def list_all(self) -> List[Dict[str, Any]]:
        return self.load()

    def remove_by_content(self, content: str) -> Dict[str, Any]:
        items = self.load()
        before = len(items)
        items = [m for m in items if m.get("content") != content]
        self.save(items)
        return {"success": True, "removed": before - len(items), "count": len(items)}
