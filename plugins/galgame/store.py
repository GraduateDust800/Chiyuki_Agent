"""Persistence helpers for the galgame plugin.

Three small stores, all under ``data/plugin_data/galgame/``:

* **saves** — one JSON document per slot (``auto``, ``1``..``9``) *per story*,
  under ``saves/<story_id>/``, holding the story cursor, dialogue history,
  affection and the current scene. Two heroines never share ``slot 1``.
* **generated images** — auto-illustrations kept on disk and addressed by a
  stable content hash, so the same scene prompt never pays for a second
  generation.
* **settings** — the player's client-side preferences, persisted server-side so
  they survive a browser cache wipe (the frontend mirrors them in
  ``localStorage`` for offline starts).
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.logger import get_logger

from .config import GENERATED_DIR, REPLAYS_DIR, SAVES_DIR, DATA_DIR, DYNAMIC_DIR

log = get_logger("galgame")

_SLOT_RE = re.compile(r"^[a-z0-9_-]{1,24}$")
_STORY_RE = re.compile(r"^[a-zA-Z0-9_-]{1,48}$")
_LOCK = threading.RLock()

SETTINGS_PATH = DATA_DIR / "settings.json"
VOICES_PATH = DATA_DIR / "voices.json"

DEFAULT_SETTINGS: Dict[str, Any] = {
    "bgm_volume": 0.35,
    "sfx_volume": 0.6,
    "text_speed": 36,          # chars per second; 0 = instant
    # Long lines are shown page by page; this is how many lines one page holds.
    "text_page_lines": 2,
    "auto_play": False,
    "auto_delay": 1.6,         # seconds after a line finishes
    "autodraw": True,
    "show_affection": True,
    "fullscreen_hint": True,
    # Voice
    "tts_auto": True,
    "tts_volume": 0.9,
    "tts_voice": "",           # empty = the story character's own voice
    # Language: galgame offers only Chinese (zh) and Japanese (ja).
    # ``ui_language`` is what the player reads; ``tts_language`` is what the
    # character voice speaks. Default: Chinese text + Japanese voice.
    "ui_language": "zh",
    "tts_language": "ja",
    "story": "",               # last story picked on the title screen
}

#: Settings that only accept one of the two supported language codes.
_LANGUAGE_SETTINGS = ("ui_language", "tts_language")


# ------------------------------------------------------------ save pictures
#
# A save points at the picture that was on screen. Those files live in the
# image cache, which is *not* permanent: ``autodraw.max_images`` trims the
# oldest ones, and a wiped ``generated/`` folder takes everything with it.
# Every save therefore pins the pictures it mentions into
# ``generated/pinned/`` — a subfolder, which the trimmer (files only) and the
# gallery listing both skip — and records those URLs instead.
_PIN_DIR = "pinned"
_GENERATED_PREFIX = "/assets/generated/"


def _generated_name(url: str) -> str:
    """``/assets/generated/pinned/a.png`` -> ``pinned/a.png`` ("" if foreign)."""
    text = str(url or "").strip()
    if not text.startswith(_GENERATED_PREFIX):
        return ""
    return text[len(_GENERATED_PREFIX):].strip("/")


def _is_pinned(name: str) -> bool:
    return name.startswith(f"{_PIN_DIR}/")


def asset_exists(url: str) -> bool:
    """True when a ``/assets/generated/...`` URL still has its file."""
    name = _generated_name(url)
    if not name:
        return False
    try:
        return (GENERATED_DIR / name).is_file()
    except Exception:
        return False


def pin_generated(url: str) -> str:
    """Keep a generated picture for a save slot and return its stable URL.

    Hardlinks when possible, so keeping a hundred saves does not multiply the
    cache on disk. Returns "" when the picture is already gone.
    """
    name = _generated_name(url)
    if not name:
        return str(url or "")
    source = GENERATED_DIR / name
    if _is_pinned(name):
        return url if asset_exists(url) else ""
    if not source.is_file():
        return ""
    target = GENERATED_DIR / _PIN_DIR / source.name
    with _LOCK:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.is_file() or target.stat().st_size != source.stat().st_size:
                tmp = target.with_name(target.name + ".tmp")
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass
                try:
                    tmp.hardlink_to(source)
                except Exception:
                    tmp.write_bytes(source.read_bytes())
                tmp.replace(target)
        except Exception as exc:
            log.warning("固定存档图片失败 %s: %s", source.name, exc)  # i18n: keep
            return url
    return f"{_GENERATED_PREFIX}{_PIN_DIR}/{source.name}"


def pin_scene_assets(state: Dict[str, Any]) -> Dict[str, Any]:
    """A save's copy of its scene, with every picture replaced by a pinned URL.

    The picture fields are *moved*, never dropped: a background that is still
    being drawn keeps its prompt (``bgPrompt``) so loading can redraw it.
    """
    record = dict(state or {})
    scene = record.get("scene")
    if not isinstance(scene, dict):
        return record
    scene = dict(scene)
    for key in ("bgUrl", "cgUrl"):
        if key in scene:
            scene[key] = pin_generated(str(scene.get(key) or ""))
    sprites = scene.get("sprite")
    if isinstance(sprites, dict):
        pinned: Dict[str, str] = {}
        for label, url in sprites.items():
            value = pin_generated(str(url or ""))
            if value:
                pinned[str(label)] = value
        scene["sprite"] = pinned
    record["scene"] = scene
    return record


def live_scene(state: Dict[str, Any]) -> Dict[str, Any]:
    """Load-time view: drop picture URLs whose files no longer exist.

    Everything else (``bgPrompt`` / ``cg`` / ``music`` / the sprite labels) is
    kept, so the frontend can redraw a missing frame instead of showing black.
    """
    record = dict(state or {})
    scene = record.get("scene")
    if not isinstance(scene, dict):
        return record
    scene = dict(scene)
    for key in ("bgUrl", "cgUrl"):
        if key in scene:
            url = str(scene.get(key) or "")
            scene[key] = url if url and asset_exists(url) else ""
    sprites = scene.get("sprite")
    if isinstance(sprites, dict):
        scene["sprite"] = {str(label): str(url) for label, url in sprites.items()
                           if url and asset_exists(str(url))}
    # Older saves could store a CG composition in ``bgPrompt`` (that is what
    # made every later scene keep turning into a CG). Restore the plain scene
    # underneath: move the old picture into the CG slot and redraw the
    # background from the trimmed description.
    from .llm import strip_cg_prompt

    original_prompt = str(scene.get("bgPrompt") or "")
    cleaned = strip_cg_prompt(original_prompt)
    if cleaned != original_prompt:
        scene["bgPrompt"] = cleaned
        old_bg_url = str(scene.get("bgUrl") or "")
        if original_prompt and not scene.get("cgPrompt"):
            scene["cgPrompt"] = original_prompt
            if old_bg_url:
                scene["cgUrl"] = old_bg_url
            scene["cg"] = True
        scene["bgUrl"] = ""
    record["scene"] = scene
    return record


# --------------------------------------------------------------------- saves
def _story_scope(story_id: str) -> str:
    """Normalise a story id for use as a directory name ("" = legacy root)."""
    safe = str(story_id or "").strip().lower()
    return safe if _STORY_RE.match(safe) else ""


def saves_dir(story_id: str = "") -> Path:
    """Each story owns its own save slots.

    Sharing ``slot 1`` between 千雪 and 未有 made "继续" jump into another
    heroine's story, so slots live under ``saves/<story_id>/``.
    """
    scope = _story_scope(story_id)
    return SAVES_DIR / scope if scope else SAVES_DIR


def _slot_path(slot: str, story_id: str = "") -> Optional[Path]:
    slot = str(slot or "").strip().lower()
    if not _SLOT_RE.match(slot):
        return None
    return saves_dir(story_id) / f"{slot}.json"


def _legacy_slot_path(slot: str) -> Optional[Path]:
    """Pre-isolation slots lived directly in ``saves/``."""
    slot = str(slot or "").strip().lower()
    if not _SLOT_RE.match(slot):
        return None
    return SAVES_DIR / f"{slot}.json"


def _read_save_file(path: Path) -> Optional[Dict[str, Any]]:
    try:
        with _LOCK:
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def list_saves(story_id: str = "") -> List[Dict[str, Any]]:
    """Save slots, scoped to one story (all stories when ``story_id`` is "")."""
    scope = _story_scope(story_id)
    root = saves_dir(scope)
    if not root.exists():
        return []
    paths = sorted(root.rglob("*.json")) if not scope else sorted(root.glob("*.json"))
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for path in paths:
        if path.name.endswith(".tmp"):
            continue
        data = _read_save_file(path)
        if not isinstance(data, dict):
            continue
        record_story = _story_scope(data.get("story_id") or "")
        if scope and record_story != scope:
            continue
        key = (path.stem, record_story)
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "slot": path.stem,
            "story_id": record_story,
            "updated_at": data.get("updated_at", ""),
            "node_id": data.get("node_id", ""),
            "line": data.get("line", 0),
            "affection": data.get("affection", 0),
            "preview": _preview(data),
            "scene": data.get("scene", {}),
        })
    # Legacy root-level slots still belong to their recorded story.
    if scope:
        for path in sorted(SAVES_DIR.glob("*.json")):
            data = _read_save_file(path)
            if not isinstance(data, dict):
                continue
            if _story_scope(data.get("story_id") or "") != scope:
                continue
            if (path.stem, scope) in seen:
                continue
            seen.add((path.stem, scope))
            out.append({
                "slot": path.stem,
                "story_id": scope,
                "updated_at": data.get("updated_at", ""),
                "node_id": data.get("node_id", ""),
                "line": data.get("line", 0),
                "affection": data.get("affection", 0),
                "preview": _preview(data),
                "scene": data.get("scene", {}),
                "legacy": True,
            })
    out.sort(key=lambda item: item.get("updated_at", ""), reverse=True)
    return out


def _preview(data: Dict[str, Any]) -> str:
    history = data.get("history") or []
    for entry in reversed(history):
        text = str(entry.get("text") or "").strip()
        if text:
            return text[:80]
    return ""


def load_save(slot: str, story_id: str = "") -> Optional[Dict[str, Any]]:
    scope = _story_scope(story_id)
    path = _slot_path(slot, scope)
    if path is not None and path.is_file():
        return _read_save_file(path)
    if not scope:
        return None
    # Slots written before saves were namespaced: adopt them into the story
    # folder, but only when the recorded story actually matches.
    legacy = _legacy_slot_path(slot)
    if legacy is None or not legacy.is_file():
        return None
    data = _read_save_file(legacy)
    if not isinstance(data, dict):
        return None
    if _story_scope(data.get("story_id") or "") != scope:
        return None
    if write_save(slot, data, scope):
        try:
            with _LOCK:
                legacy.unlink()
        except Exception:
            pass
    return data


def write_save(slot: str, payload: Dict[str, Any], story_id: str = "") -> bool:
    record = dict(payload or {})
    scope = _story_scope(story_id or record.get("story_id") or "")
    path = _slot_path(slot, scope)
    if path is None:
        return False
    record["slot"] = path.stem
    record["story_id"] = scope or str(record.get("story_id") or "")
    record["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    record.setdefault("version", 1)
    try:
        with _LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            tmp.replace(path)
        return True
    except Exception as exc:
        log.error("写入存档失败 %s: %s", slot, exc)  # i18n: keep
        return False


def delete_save(slot: str, story_id: str = "") -> bool:
    scope = _story_scope(story_id)
    path = _slot_path(slot, scope)
    removed = False
    for candidate in (path, _legacy_slot_path(slot) if scope else None):
        if candidate is None or not candidate.is_file():
            continue
        data = _read_save_file(candidate)
        if scope and isinstance(data, dict):
            if _story_scope(data.get("story_id") or "") != scope:
                continue
        try:
            with _LOCK:
                candidate.unlink()
            removed = True
        except Exception:
            pass
    return removed


# --------------------------------------------------------------- settings
def load_settings(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Player preferences, seeded from the plugin config's ``audio`` block.

    The in-game panel writes ``settings.json``; the YAML only supplies the
    *initial* slider positions, so a value the player has moved always wins.
    """
    data = dict(DEFAULT_SETTINGS)
    audio = (config or {}).get("audio")
    if isinstance(audio, dict) and audio:
        for key in ("bgm_volume", "sfx_volume"):
            if key not in audio:
                continue
            try:
                value = float(audio[key])
            except (TypeError, ValueError):
                continue
            data[key] = max(0.0, min(1.0, value))
    language = (config or {}).get("language")
    if isinstance(language, dict) and language:
        from .config import normalise_language

        data["ui_language"] = normalise_language(language.get("ui"), "zh")
        data["tts_language"] = normalise_language(language.get("tts"), "ja")
    try:
        if SETTINGS_PATH.is_file():
            stored = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            if isinstance(stored, dict):
                for key, value in stored.items():
                    if key in _LANGUAGE_SETTINGS:
                        from .config import normalise_language

                        default = DEFAULT_SETTINGS[key]
                        data[key] = normalise_language(value, default)
                    else:
                        data[key] = value
    except Exception:
        pass
    return data


def save_settings(patch: Dict[str, Any]) -> Dict[str, Any]:
    data = load_settings()
    for key, value in (patch or {}).items():
        if key in DEFAULT_SETTINGS:
            if key in _LANGUAGE_SETTINGS:
                from .config import normalise_language

                data[key] = normalise_language(value, DEFAULT_SETTINGS[key])
            else:
                data[key] = value
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        SETTINGS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
    except Exception as exc:
        log.warning("保存设置失败: %s", exc)  # i18n: keep
    return data


# ------------------------------------------------------- generated images
def prompt_key(kind: str, prompt: str, scope: str = "") -> str:
    """Stable cache id. ``scope`` isolates sprites between stories."""
    raw = f"{scope}|{kind}|{prompt}" if scope else f"{kind}:{prompt}"
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]
    return f"{kind}_{digest}"


def generated_url(filename: str) -> str:
    return f"/assets/generated/{filename}"


def find_generated(kind: str, prompt: str, scope: str = "") -> Optional[str]:
    """Return the URL of a previously generated image for this prompt."""
    stem = prompt_key(kind, prompt, scope)
    for ext in (".png", ".jpg", ".jpeg", ".webp"):
        path = GENERATED_DIR / f"{stem}{ext}"
        if path.is_file():
            return generated_url(path.name)
    return None


def generated_bytes(kind: str, prompt: str, scope: str = "") -> Optional[bytes]:
    """Return the raw bytes of a cached image, or ``None`` when trimmed/absent."""
    stem = prompt_key(kind, prompt, scope)
    for ext in (".png", ".jpg", ".jpeg", ".webp"):
        path = GENERATED_DIR / f"{stem}{ext}"
        if path.is_file():
            try:
                return path.read_bytes()
            except OSError:
                return None
    return None


def save_reference(prompt: str, data: bytes, scope: str = "") -> None:
    """Sidecar that keeps a sprite's *uncut* bytes for image-to-image diffs.

    Written next to the keyed PNG the gallery serves; ``.ref`` is not a
    recognised image extension, so gallery listings and ``max_images`` trims
    (which remove it together with its picture) never show it.
    """
    stem = prompt_key("sprite", prompt, scope)
    GENERATED_DIR.mkdir(parents=True, exist_ok=True)
    path = GENERATED_DIR / f"{stem}.ref"
    try:
        with _LOCK:
            path.write_bytes(data)
    except OSError:
        pass


def reference_bytes(prompt: str, scope: str = "") -> Optional[bytes]:
    """The uncut reference for an expression diff (falls back to the cut PNG)."""
    stem = prompt_key("sprite", prompt, scope)
    path = GENERATED_DIR / f"{stem}.ref"
    if path.is_file():
        try:
            return path.read_bytes()
        except OSError:
            pass
    return generated_bytes("sprite", prompt, scope)


def save_generated(kind: str, prompt: str, data: bytes,
                   max_images: int = 0, scope: str = "") -> str:
    stem = prompt_key(kind, prompt, scope)
    ext = _ext_from_bytes(data)
    GENERATED_DIR.mkdir(parents=True, exist_ok=True)
    path = GENERATED_DIR / f"{stem}{ext}"
    with _LOCK:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        if max_images and max_images > 0:
            _trim_generated(max_images)
    return generated_url(path.name)


def _ext_from_bytes(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return ".png"


def _trim_generated(max_images: int) -> None:
    files = sorted(
        (p for p in GENERATED_DIR.iterdir()
         if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")),
        key=lambda p: p.stat().st_mtime,
    )
    for path in files[: max(0, len(files) - max_images)]:
        try:
            path.unlink()
            # A sprite's uncut i2i reference must not outlive its picture.
            sidecar = path.with_suffix(".ref")
            if sidecar.is_file():
                sidecar.unlink()
        except Exception:
            pass


def _image_kind(name: str) -> str:
    """``cg_ab12…`` / ``sprite_…`` / ``bg_…`` — the prefix ``prompt_key`` writes."""
    stem = str(name or "").lower()
    if stem.startswith("sprite_"):
        return "sprite"
    if stem.startswith("cg_"):
        return "cg"
    return "bg"


def generated_index() -> List[Dict[str, Any]]:
    """Every cached illustration, newest first, with its ``kind`` for the gallery tabs."""
    out: List[Dict[str, Any]] = []
    if not GENERATED_DIR.exists():
        return out
    for path in GENERATED_DIR.iterdir():
        if not path.is_file():
            continue
        if path.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        out.append({
            "name": path.name,
            "kind": _image_kind(path.name),
            "url": generated_url(path.name),
            "size": stat.st_size,
            "mtime": stat.st_mtime,
        })
    out.sort(key=lambda item: item["mtime"], reverse=True)
    return out


# ------------------------------------------------------------ finished runs
#
# A playthrough that reached an ending is archived as one document under
# ``replays/<story_id>/<id>.json``: the whole dialogue log, the ending and
# every scene change with its picture (pinned like a save's, so the image
# trimmer cannot take it away). Saves only carry the tail of the log and the
# next run overwrites them — this is the copy that survives "再读一遍".
_REPLAY_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,48}$")


def replays_dir(story_id: str = "") -> Path:
    scope = _story_scope(story_id)
    return REPLAYS_DIR / scope if scope else REPLAYS_DIR


def _replay_path(story_id: str, replay_id: str) -> Optional[Path]:
    if not _REPLAY_ID_RE.match(str(replay_id or "")):
        return None
    scope = _story_scope(story_id)
    if not scope:
        return None
    return replays_dir(scope) / f"{replay_id}.json"


def _live_replay(data: Dict[str, Any]) -> Dict[str, Any]:
    """Drop picture URLs whose files are gone; the text is all that must stay."""
    scenes = data.get("scenes")
    if isinstance(scenes, list):
        for scene in scenes:
            if not isinstance(scene, dict):
                continue
            for key in ("bgUrl", "cgUrl"):
                url = str(scene.get(key) or "")
                scene[key] = url if url and asset_exists(url) else ""
    return data


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def replay_summary(data: Dict[str, Any]) -> Dict[str, Any]:
    history = data.get("history")
    lines = len(history) if isinstance(history, list) else 0
    cover = ""
    for scene in reversed(data.get("scenes") or []):
        if not isinstance(scene, dict):
            continue
        cover = str(scene.get("cgUrl") or scene.get("bgUrl") or "")
        if cover:
            break
    try:
        created = float(data.get("created_at") or 0)
    except (TypeError, ValueError):
        created = 0.0
    return {
        "id": str(data.get("id") or ""),
        "story_id": str(data.get("story_id") or ""),
        "story_title": str(data.get("story_title") or ""),
        "character": str(data.get("character") or ""),
        "ended_at": str(data.get("ended_at") or ""),
        "ending_title": str(data.get("ending_title") or ""),
        "ending_branch": str(data.get("ending_branch") or ""),
        "preview": str(data.get("ending_text") or "").strip()[:80] or _preview(data),
        "affection": _int(data.get("affection")),
        "line": _int(data.get("line")),
        "elapsed": _int(data.get("elapsed")),
        "lines": lines,
        "cover": cover,
        "created_at": created or None,
    }


def save_replay(story_id: str, run: Dict[str, Any],
                max_keep: int = 30) -> Dict[str, Any]:
    """Archive one finished run; returns its summary (``{}`` when refused).

    ``run["id"]`` is honoured when valid, so re-sending the same run (a late
    illustration arriving after the ending) updates it instead of doubling.
    """
    record = dict(run or {})
    scope = _story_scope(story_id or record.get("story_id"))
    history = record.get("history")
    history = [entry for entry in history if isinstance(entry, dict)] \
        if isinstance(history, list) else []
    if not scope or not history:
        return {}
    record["history"] = history
    scenes = record.get("scenes")
    record["scenes"] = [scene for scene in scenes if isinstance(scene, dict)] \
        if isinstance(scenes, list) else []
    # The run owns its pictures: pin them out of the trimmer's way.
    for scene in record["scenes"]:
        for key in ("bgUrl", "cgUrl"):
            if scene.get(key):
                scene[key] = pin_generated(str(scene[key]))
    replay_id = str(record.get("id") or "")
    if not _REPLAY_ID_RE.match(replay_id):
        replay_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    record["id"] = replay_id
    record["story_id"] = scope
    record.setdefault("ended_at", time.strftime("%Y-%m-%dT%H:%M:%S%z"))
    # When the archive was written (epoch): orders runs that ended in the
    # same second, and whose ids need not sort.
    record["created_at"] = time.time()
    for key, limit in (("story_title", 120), ("character", 60), ("ending_title", 120),
                       ("ending_branch", 60), ("ending_text", 4000), ("summary", 4000)):
        record[key] = str(record.get(key) or "")[:limit]
    record["version"] = 1
    path = replays_dir(scope) / f"{replay_id}.json"
    try:
        with _LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
            _trim_replays(path.parent, max_keep)
    except Exception as exc:
        log.warning("写入场景回顾失败 %s: %s", replay_id, exc)  # i18n: keep
        return {}
    return replay_summary(record)


def _trim_replays(root: Path, max_keep: int) -> None:
    """Keep the newest ``max_keep`` runs (by file time); ids need not sort."""
    try:
        keep = max(1, int(max_keep or 0))
        paths = sorted(root.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in paths[keep:]:
            path.unlink()
    except Exception:
        pass


def list_replays(story_id: str = "") -> List[Dict[str, Any]]:
    """Archived runs of one story, newest first."""
    root = replays_dir(story_id)
    if not root.is_dir():
        return []
    out: List[Dict[str, Any]] = []
    for path in root.glob("*.json"):
        data = _read_save_file(path)
        if isinstance(data, dict):
            out.append(replay_summary(data))
    out.sort(key=lambda item: (str(item.get("ended_at") or ""), item.get("created_at") or 0),
             reverse=True)
    return out


def load_replay(story_id: str, replay_id: str) -> Optional[Dict[str, Any]]:
    path = _replay_path(story_id, replay_id)
    if path is None or not path.is_file():
        return None
    data = _read_save_file(path)
    return _live_replay(data) if isinstance(data, dict) else None


def delete_replay(story_id: str, replay_id: str) -> bool:
    path = _replay_path(story_id, replay_id)
    if path is None or not path.is_file():
        return False
    try:
        with _LOCK:
            path.unlink()
        return True
    except Exception:
        return False


# ------------------------------------------------------- improvised branches
def _dynamic_path(story_id: str) -> Optional[Path]:
    safe = str(story_id or "").strip()
    if not _STORY_RE.match(safe):
        return None
    return DYNAMIC_DIR / f"{safe}.json"


def load_dynamic(story_id: str) -> Dict[str, Dict[str, Any]]:
    """AI-improvised nodes for one story, persisted so saves survive a restart."""
    path = _dynamic_path(story_id)
    if path is None or not path.is_file():
        return {}
    try:
        with _LOCK:
            data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        log.warning("读取即兴剧情失败 %s: %s", story_id, exc)  # i18n: keep
        return {}
    nodes = data.get("nodes") if isinstance(data, dict) else None
    if not isinstance(nodes, dict):
        return {}
    return {str(k): v for k, v in nodes.items() if isinstance(v, dict)}


def append_dynamic(story_id: str, nodes: Dict[str, Dict[str, Any]],
                   cap: int = 600) -> int:
    """Merge freshly generated nodes into the story's improvisation store."""
    path = _dynamic_path(story_id)
    if path is None or not nodes:
        return 0
    with _LOCK:
        existing = load_dynamic(story_id)
        existing.update(nodes)
        # Keep the newest ``cap`` nodes; insertion order is preserved by dicts,
        # so trimming from the front drops the oldest improvisations.
        if cap and len(existing) > cap:
            for key in list(existing)[: len(existing) - cap]:
                existing.pop(key, None)
        try:
            DYNAMIC_DIR.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"nodes": existing}, ensure_ascii=False),
                           encoding="utf-8")
            tmp.replace(path)
        except Exception as exc:
            log.warning("写入即兴剧情失败 %s: %s", story_id, exc)  # i18n: keep
            return 0
        return len(nodes)


def clear_dynamic(story_id: str) -> bool:
    path = _dynamic_path(story_id)
    if path is None or not path.is_file():
        return False
    try:
        with _LOCK:
            path.unlink()
        return True
    except Exception:
        return False


# ------------------------------------------------------------ cloned voices
def load_voices() -> List[Dict[str, Any]]:
    """Locally remembered voice clones (id + friendly name)."""
    try:
        if VOICES_PATH.is_file():
            data = json.loads(VOICES_PATH.read_text(encoding="utf-8"))
            items = data.get("voices") if isinstance(data, dict) else None
            if isinstance(items, list):
                return [item for item in items if isinstance(item, dict)]
    except Exception:
        pass
    return []


def save_voice(entry: Dict[str, Any]) -> List[Dict[str, Any]]:
    with _LOCK:
        voices = load_voices()
        voice_id = str(entry.get("id") or "").strip()
        if not voice_id:
            return voices
        record = {
            "id": voice_id,
            "name": str(entry.get("name") or voice_id).strip(),
            "model": str(entry.get("model") or ""),
            "created_at": str(entry.get("created_at") or time.strftime("%Y-%m-%dT%H:%M:%S")),
        }
        voices = [item for item in voices if str(item.get("id")) != voice_id]
        voices.insert(0, record)
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            tmp = VOICES_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps({"voices": voices}, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            tmp.replace(VOICES_PATH)
        except Exception as exc:
            log.warning("保存音色列表失败: %s", exc)  # i18n: keep
        return voices


def delete_voice(voice_id: str) -> List[Dict[str, Any]]:
    with _LOCK:
        voices = [item for item in load_voices()
                  if str(item.get("id")) != str(voice_id)]
        try:
            tmp = VOICES_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps({"voices": voices}, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            tmp.replace(VOICES_PATH)
        except Exception:
            pass
        return voices

