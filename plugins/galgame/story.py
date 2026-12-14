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
        "finale_1":   {"type": "free", "text": "…", "finale": true},
        "ending":     {"type": "end", "text": "…", "next": "prologue_1"}
      },
      "ending": {
        "enabled": true, "after_lines": 12, "hint": "收束基调",
        "branches": [
          {"id": "good", "title": "好结局", "min_affection": 8,
           "hint": "这个分支的收束方向", "fallback": "模型不可用时用的文字"}
        ]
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
            # Whether the HUD offers 「结局」 for this script: players should be
            # able to tell before starting, instead of wondering why the
            # button is missing once they are inside.
            "ending": bool((data.get("ending") or {}).get("enabled")),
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
                "action": str(raw_node.get("action") or ""),
                # Optional per-line voice direction (StepFun 2.5/3 TTS only).
                "delivery": str(raw_node.get("delivery") or ""),
                "music": str(raw_node.get("music") or ""),
                "narration": bool(raw_node.get("narration")),
                # A CG node's picture already contains people, so the stage
                # hides the sprite while it is on screen. ``cg_prompt`` is the
                # illustration's own prompt: it lets a CG happen where the
                # scene did not change (the background stays underneath).
                "cg": bool(raw_node.get("cg")),
                "cg_prompt": str(raw_node.get("cg_prompt") or ""),
                # A finale node is a natural place for the model to close the
                # story; everything before it keeps the daily life going.
                "finale": bool(raw_node.get("finale")),
                "allow_custom": bool(raw_node.get("allow_custom")),
                "custom_hint": str(raw_node.get("custom_hint") or ""),
                "custom_placeholder": str(raw_node.get("custom_placeholder") or ""),
                # Which ending branch this end node belongs to (shown on the
                # ending card; AI endings are stamped by the backend).
                "ending_branch": str(raw_node.get("ending_branch") or ""),
                "ending_title": str(raw_node.get("ending_title") or ""),
            }
            cast = raw_node.get("cast")
            if isinstance(cast, list):
                node["cast"] = [item for item in cast if isinstance(item, dict)]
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

    # AI-generated finale: a story opts in by declaring an ``ending`` block.
    # The model is only invited to close the story at a ``finale`` node, after
    # ``after_lines`` beats, or when the player explicitly asks for one.
    raw_ending = data.get("ending")
    raw_ending = raw_ending if isinstance(raw_ending, dict) else {}
    ending = {
        "enabled": bool(raw_ending.get("enabled")),
        "after_lines": max(0, _as_int(raw_ending.get("after_lines"))),
        "affection": max(0, _as_int(raw_ending.get("affection"))),
        "hint": str(raw_ending.get("hint") or "").strip(),
        "fallback": str(raw_ending.get("fallback") or "").strip(),
        "branches": _normalise_branches(raw_ending),
    }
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
        "ending": ending,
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
    ending = story.get("ending") or {}
    branches = ending.get("branches") if isinstance(ending, dict) else None
    if isinstance(branches, list) and branches:
        seen_ids = set()
        for branch in branches:
            if not isinstance(branch, dict):
                continue
            bid = str(branch.get("id") or "")
            if bid and bid in seen_ids:
                warnings.append(f"结局分支 id 重复：{bid}")  # i18n: keep
            if bid:
                seen_ids.add(bid)
            hi = branch.get("max_affection")
            if hi is not None and _as_int(hi) < _as_int(branch.get("min_affection")):
                warnings.append(f"结局分支 {bid or '?'} 的 max_affection 小于 min_affection")  # i18n: keep
        if not any(_as_int(branch.get("min_affection")) <= 0 for branch in branches
                   if isinstance(branch, dict)):
            warnings.append("结局分支没有覆盖好感度 0 的情况")  # i18n: keep
    return warnings


def _normalise_branches(raw_ending: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Normalise the optional ``ending.branches`` list.

    Each branch picks the ending text/tone for one affection range. Missing
    hints/fallbacks inherit the top-level ones, so a story can define only the
    differences. Unknown/invalid entries are skipped rather than fatal.
    """
    raw = raw_ending.get("branches")
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    seen = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        bid = str(item.get("id") or f"branch_{index + 1}").strip()
        if bid in seen:
            suffix = index + 1
            while f"{bid}_{suffix}" in seen:
                suffix += 1
            bid = f"{bid}_{suffix}"
        seen.add(bid)
        raw_hi = item.get("max_affection")
        hi = _as_int(raw_hi) if raw_hi not in (None, "") else None
        out.append({
            "id": bid,
            "title": str(item.get("title") or "").strip(),
            "min_affection": max(0, _as_int(item.get("min_affection"))),
            "max_affection": hi,
            "hint": str(item.get("hint") or "").strip(),
            "fallback": str(item.get("fallback") or raw_ending.get("fallback") or "").strip(),
        })
    return out


def select_ending_branch(ending: Optional[Dict[str, Any]],
                         affection: int = 0) -> Dict[str, Any]:
    """Pick the ending branch for the player's current affection.

    Eligible branches (``min_affection <= affection <= max_affection``) compete;
    the one with the highest lower bound wins, so higher affection unlocks the
    more specific "true/good" branch. With no branches configured this returns
    a synthetic default carrying the top-level ``hint`` / ``fallback`` (the old
    single-ending behaviour).
    """
    cfg = ending if isinstance(ending, dict) else {}
    branches = _normalise_branches(cfg) if cfg.get("branches") else []
    if not branches:
        return {
            "id": "",
            "title": "",
            "min_affection": 0,
            "max_affection": None,
            "hint": str(cfg.get("hint") or "").strip(),
            "fallback": str(cfg.get("fallback") or "").strip(),
        }
    score = int(affection or 0)

    def _hi(branch: Dict[str, Any]) -> Optional[int]:
        raw = branch.get("max_affection")
        if raw in (None, ""):
            return None
        return _as_int(raw)

    def _matches(branch: Dict[str, Any]) -> bool:
        lo = max(0, _as_int(branch.get("min_affection")))
        hi = _hi(branch)
        return lo <= score and (hi is None or score <= hi)

    eligible = [branch for branch in branches if _matches(branch)]
    if not eligible:
        # Outside every declared range: fall back to the lowest branch rather
        # than producing no ending at all.
        lowest = min(max(0, _as_int(b.get("min_affection"))) for b in branches)
        eligible = [b for b in branches
                    if max(0, _as_int(b.get("min_affection"))) == lowest]
    # Highest lower bound wins; on ties prefer the narrower upper bound.
    chosen = min(
        enumerate(eligible),
        key=lambda pair: (
            -max(0, _as_int(pair[1].get("min_affection"))),
            _hi(pair[1]) if _hi(pair[1]) is not None else 10 ** 9,
            pair[0],
        ),
    )[1]
    return {
        "id": str(chosen.get("id") or ""),
        "title": str(chosen.get("title") or "").strip(),
        "min_affection": max(0, _as_int(chosen.get("min_affection"))),
        "max_affection": _hi(chosen),
        "hint": str(chosen.get("hint") or "").strip(),
        "fallback": str(chosen.get("fallback") or cfg.get("fallback") or "").strip(),
    }


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
