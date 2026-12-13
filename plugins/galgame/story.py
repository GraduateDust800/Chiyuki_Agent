"""Story loading / validation for the ``galgame`` plugin.

A story is a single JSON document under ``plugins/galgame/story/<id>.json``::

    {
      "id": "default",
      "title": "猫宫千雪 · 缘结绘卷",
      "start": "prologue_1",
      "affection_max": 20,
      "nodes": {
        "prologue_1": {"type": "line", "speaker": "千雪", "text": "…",
                       "bg_prompt": "…", "sfx": "bell", "next": "prologue_2"},
        "choice_1":   {"type": "choice", "text": "…", "options": [
                          {"text": "…", "affection": 3, "next": "sit_1"}]},
        "free_1":     {"type": "free", "text": "…", "prompt": "…",
                       "next": "chapter_2_1"},
        "ending":     {"type": "end", "text": "…", "next": "prologue_1"}
      }
    }

Only :func:`load_story` touches the disk; :func:`normalise` is pure so the
server can serve a cached story cheaply. Validation is deliberately soft: a
story with a dangling ``next`` still plays, the frontend just shows the end
card instead of crashing mid-scene.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.logger import get_logger

from .config import STORY_DIR

log = get_logger("galgame")

VALID_TYPES = ("line", "choice", "free", "end")
_ID_RE = re.compile(r"[^a-zA-Z0-9_-]+")


def list_stories() -> List[Dict[str, Any]]:
    """Summaries of every story on disk, newest id list first."""
    out: List[Dict[str, Any]] = []
    if not STORY_DIR.is_dir():
        return out
    for path in sorted(STORY_DIR.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            log.warning("跳过损坏的剧本 %s: %s", path.name, exc)  # i18n: keep
            continue
        out.append({
            "id": str(data.get("id") or path.stem),
            "title": str(data.get("title") or path.stem),
            "subtitle": str(data.get("subtitle") or ""),
            "nodes": len(data.get("nodes") or {}),
            "character": str((data.get("character") or {}).get("name") or ""),
            "tagline": str((data.get("character") or {}).get("tagline") or ""),
        })
    return out


def story_path(story_id: str) -> Optional[Path]:
    safe = _ID_RE.sub("", str(story_id or "").strip())
    if not safe:
        return None
    path = STORY_DIR / f"{safe}.json"
    return path if path.is_file() else None


def load_story(story_id: str) -> Optional[Dict[str, Any]]:
    path = story_path(story_id)
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        log.error("读取剧本失败 %s: %s", path, exc)  # i18n: keep
        return None
    return normalise(data, fallback_id=path.stem)


def normalise(data: Dict[str, Any], fallback_id: str = "default") -> Dict[str, Any]:
    """Fill in defaults and drop nodes that cannot be played."""
    nodes_in = data.get("nodes") or {}
    nodes: Dict[str, Dict[str, Any]] = {}
    if isinstance(nodes_in, dict):
        for raw_id, raw_node in nodes_in.items():
            node_id = str(raw_id or "").strip()
            if not node_id or not isinstance(raw_node, dict):
                continue
            node_type = str(raw_node.get("type") or "line").lower()
            if node_type not in VALID_TYPES:
                node_type = "line"
            node: Dict[str, Any] = {
                "id": node_id,
                "type": node_type,
                "speaker": str(raw_node.get("speaker") or ""),
                "emotion": str(raw_node.get("emotion") or "normal").lower(),
                "text": str(raw_node.get("text") or ""),
                "next": str(raw_node.get("next") or ""),
                "sfx": str(raw_node.get("sfx") or ""),
                "bg": str(raw_node.get("bg") or ""),
                "bg_prompt": str(raw_node.get("bg_prompt") or ""),
                "sprite_prompt": str(raw_node.get("sprite_prompt") or ""),
                "allow_custom": bool(raw_node.get("allow_custom")),
                "custom_hint": str(raw_node.get("custom_hint") or ""),
                "custom_placeholder": str(raw_node.get("custom_placeholder") or ""),
            }
            if node_type == "choice":
                options: List[Dict[str, Any]] = []
                for opt in raw_node.get("options") or []:
                    if not isinstance(opt, dict):
                        continue
                    options.append({
                        "text": str(opt.get("text") or ""),
                        "next": str(opt.get("next") or ""),
                        "affection": _as_int(opt.get("affection")),
                        "sfx": str(opt.get("sfx") or ""),
                        # ``dynamic`` options have no static target: picking one
                        # asks the model to improvise the next beat instead.
                        "dynamic": bool(opt.get("dynamic")),
                    })
                node["options"] = [opt for opt in options if opt["text"]]
            if node_type == "free":
                node["prompt"] = str(raw_node.get("prompt") or "")
                node["hint"] = str(raw_node.get("hint") or "")
                node["placeholder"] = str(raw_node.get("placeholder") or "")
                node["max_turns"] = max(1, _as_int(raw_node.get("max_turns")) or 3)
            nodes[node_id] = node

    start = str(data.get("start") or "").strip()
    if start not in nodes and nodes:
        start = next(iter(nodes))

    raw_character = data.get("character")
    raw_character = raw_character if isinstance(raw_character, dict) else {}
    character = {
        "name": str(raw_character.get("name") or "").strip(),
        "display_name": str(raw_character.get("display_name")
                            or raw_character.get("name") or "").strip(),
        "address_user": str(raw_character.get("address_user") or "").strip(),
        "sprite_prompt": str(raw_character.get("sprite_prompt") or "").strip(),
        "voice": str(raw_character.get("voice") or "").strip(),
        "persona_id": str(raw_character.get("persona_id") or "").strip(),
        "persona": str(raw_character.get("persona") or "").strip(),
        "tagline": str(raw_character.get("tagline") or "").strip(),
    }

    story = {
        "id": str(data.get("id") or fallback_id),
        "title": str(data.get("title") or fallback_id),
        "subtitle": str(data.get("subtitle") or ""),
        "version": _as_int(data.get("version")) or 1,
        "start": start,
        "affection_max": max(1, _as_int(data.get("affection_max")) or 20),
        "character": character,
        "nodes": nodes,
    }
    story["warnings"] = validate(story)
    return story


def validate(story: Dict[str, Any]) -> List[str]:
    """Cheap graph sanity check reported to the console, never fatal."""
    warnings: List[str] = []
    nodes = story.get("nodes") or {}
    if not nodes:
        return ["剧本没有任何节点"]  # i18n: keep
    for node_id, node in nodes.items():
        targets: List[str] = []
        if node.get("next"):
            targets.append(str(node["next"]))
        for opt in node.get("options") or []:
            if opt.get("next"):
                targets.append(str(opt["next"]))
            elif not opt.get("dynamic"):
                warnings.append(f"{node_id} 的选项「{opt.get('text')}」没有目标")  # i18n: keep
        for target in targets:
            if target not in nodes:
                warnings.append(f"{node_id} -> 未知节点 {target}")  # i18n: keep
        if node.get("type") == "choice" and not node.get("options") \
                and not node.get("allow_custom"):
            warnings.append(f"{node_id} 是选项节点但没有可选项")  # i18n: keep
    if story.get("start") not in nodes:
        warnings.append(f"起点 {story.get('start')} 不存在")  # i18n: keep
    return warnings


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
