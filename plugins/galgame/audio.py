"""Sound effects for the ``galgame`` plugin.

The plugin used to ship only procedurally synthesised cues. Those are kept as
an *offline fallback*, but the primary palette is now a real sound library:

* ``data/plugin_data/galgame/audio/ba/`` — the Blue Archive UI/emotion set
  (对话 / 喜悦 / 害羞 / …) that LingChat ships as its default pack. The files
  are **not** part of this repository: they are downloaded on demand by
  ``python -m plugins.galgame.audio --fetch`` and stay under ``data/``, which
  is git-ignored, because the recordings are copyrighted by NEXON Games /
  Yostar and only meant for personal local play.
* ``data/plugin_data/galgame/audio/synth/`` — numpy-generated fallbacks so the
  game still has feedback on a machine with no sound pack at all.

A *cue* maps a semantic name used by the story frontend (``click``, ``page``,
``heartbeat``, ``bell`` …) onto one of those files plus playback hints
(volume / trim / loop). ``audio_manifest()`` hands the whole thing to the
frontend, which never hardcodes a filename.

``ensure_audio()`` is idempotent and cheap after the first run.
"""
from __future__ import annotations

import argparse
import json
import math
import struct
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .config import AUDIO_DIR

SR = 22050

BA_DIR = AUDIO_DIR / "ba"
SYNTH_DIR = AUDIO_DIR / "synth"
MANIFEST_PATH = AUDIO_DIR / "manifest.json"


# ---------------------------------------------------------------------------
# Cue table — semantic name -> Blue Archive file + playback hints
# ---------------------------------------------------------------------------
# ``max_ms`` trims a long emotion clip into a short UI blip (a 1.7 s dialogue
# line makes a terrible click), ``loop`` marks beds, ``volume`` is a per-cue
# trim on top of the user's sfx/bgm slider.
BA_CUES: Dict[str, Dict[str, object]] = {
    # --- UI ---------------------------------------------------------------
    "click":     {"file": "dialog.wav",       "volume": 0.45, "max_ms": 220},
    "hover":     {"file": "notice.wav",       "volume": 0.22, "max_ms": 140},
    "select":    {"file": "joy.wav",          "volume": 0.55},
    "confirm":   {"file": "happy.wav",        "volume": 0.55},
    "page":      {"file": "transition.wav",   "volume": 0.5},
    "error":     {"file": "troubled.wav",     "volume": 0.5},
    "chime":     {"file": "achievement_common.wav", "volume": 0.35},
    "bell":      {"file": "achievement_rare.wav",   "volume": 0.32},
    "start":     {"file": "achievement_rare.wav",   "volume": 0.4},
    # --- story beats ------------------------------------------------------
    "heartbeat": {"file": "shy.wav",          "volume": 0.5},
    "shock":     {"file": "shock.wav",        "volume": 0.5},
    "sigh":      {"file": "sigh.wav",         "volume": 0.4},
    "question":  {"file": "question.wav",     "volume": 0.4},
    # --- beds -------------------------------------------------------------
    "rain":      {"file": "night_ambient.mp3", "volume": 0.5, "loop": True},
    "fireworks": {"file": "fireworks.mp3",     "volume": 0.5},
    "bgm":       {"file": "credit.mp3",        "volume": 0.35, "loop": True},
}

#: Emotion label -> cue that voices it. The fontend uses this when a line
#: changes the sprite's expression, so the "voice" matches the face.
EMOTION_CUES: Dict[str, str] = {
    "normal": "dialog",
    "smile": "joy",
    "happy": "happy",
    "shy": "shy",
    "sad": "sad",
    "surprised": "surprise",
    "angry": "angry",
    "think": "think",
    "love": "love",
    "question": "question",
    "sigh": "sigh",
    "sweat": "sweat",
    "awkward": "awkward",
    "speechless": "speechless",
    "disgust": "disgust",
    "shock": "shock",
}

#: Emotion label -> emotion clip file (used for names not in ``BA_CUES``).
EMOTION_FILES: Dict[str, str] = {
    "normal": "dialog.wav",
    "smile": "joy.wav",
    "happy": "happy.wav",
    "shy": "shy.wav",
    "sad": "sad.wav",
    "surprised": "surprise.wav",
    "angry": "angry.wav",
    "think": "think.wav",
    "love": "love.wav",
    "question": "question.wav",
    "sigh": "sigh.wav",
    "sweat": "sweat.wav",
    "awkward": "awkward.wav",
    "speechless": "speechless.wav",
    "disgust": "disgust.wav",
    "shock": "shock.wav",
    "notice": "notice.wav",
    "chat": "chat.wav",
}


# ---------------------------------------------------------------------------
# Fallback synthesis
# ---------------------------------------------------------------------------
def _silence(seconds: float) -> "np.ndarray":  # type: ignore[name-defined]
    import numpy as np

    return np.zeros(int(SR * seconds), dtype=np.float32)


def _env(n: int, attack: float, decay: float) -> "np.ndarray":  # type: ignore[name-defined]
    """Attack / exponential-decay envelope, in samples."""
    import numpy as np

    idx = np.arange(n, dtype=np.float32)
    a = max(1, int(attack * SR))
    d = max(1, int(decay * SR))
    env = np.ones(n, dtype=np.float32)
    if a > 0:
        env[: min(a, n)] = np.linspace(0.0, 1.0, min(a, n), dtype=np.float32)
    if d > 0:
        tail = np.linspace(0.0, 1.0, min(d, n), dtype=np.float32)
        env[-len(tail):] *= np.exp(-4.5 * tail)
    return env


def _tone(freq: float, seconds: float, amp: float = 0.5,
          wave: str = "sine", attack: float = 0.005,
          decay: float = 0.25) -> "np.ndarray":  # type: ignore[name-defined]
    import numpy as np

    n = max(1, int(SR * seconds))
    t = np.arange(n, dtype=np.float32) / SR
    if wave == "square":
        sig = np.sign(np.sin(2 * math.pi * freq * t))
    elif wave == "triangle":
        sig = 2 * np.abs(2 * ((freq * t) % 1.0) - 1.0) - 1.0
    else:
        sig = np.sin(2 * math.pi * freq * t)
    return (sig * _env(n, attack, decay) * amp).astype(np.float32)


def _mix(*parts: "np.ndarray") -> "np.ndarray":  # type: ignore[name-defined]
    import numpy as np

    if not parts:
        return _silence(0.01)
    n = max(len(p) for p in parts)
    out = np.zeros(n, dtype=np.float32)
    for p in parts:
        out[: len(p)] += p
    peak = float(np.max(np.abs(out)) or 1.0)
    if peak > 0.98:
        out = out / peak * 0.98
    return out


def _pad(out: "np.ndarray", seconds: float) -> "np.ndarray":  # type: ignore[name-defined]
    import numpy as np

    target = int(SR * seconds)
    if len(out) >= target:
        return out[:target]
    return np.concatenate([out, np.zeros(target - len(out), dtype=np.float32)])


def _noise(seconds: float, amp: float = 0.3) -> "np.ndarray":  # type: ignore[name-defined]
    import numpy as np

    rng = np.random.default_rng(7)
    n = int(SR * seconds)
    return (rng.standard_normal(n).astype(np.float32) * amp)


def _lowpass(x: "np.ndarray", alpha: float = 0.08) -> "np.ndarray":  # type: ignore[name-defined]
    """One-pole low-pass, cheap and good enough for noise-based cues."""
    import numpy as np

    out = np.empty_like(x)
    acc = 0.0
    for i in range(len(x)):
        acc += alpha * (float(x[i]) - acc)
        out[i] = acc
    return out


def _cue_click() -> "np.ndarray":  # type: ignore[name-defined]
    return _mix(_tone(1320, 0.055, 0.45, decay=0.05),
                _tone(1980, 0.035, 0.18, decay=0.035))


def _cue_hover() -> "np.ndarray":  # type: ignore[name-defined]
    return _mix(_tone(880, 0.045, 0.2, decay=0.04))


def _cue_select() -> "np.ndarray":  # type: ignore[name-defined]
    a = _tone(988, 0.12, 0.35, attack=0.004, decay=0.12)
    b = _pad(_silence(0.055), 0.12) + _pad(_tone(1319, 0.14, 0.35, decay=0.14), 0.2)
    return _mix(_pad(a, 0.2), b)


def _cue_page() -> "np.ndarray":  # type: ignore[name-defined]
    import numpy as np

    n = _lowpass(_noise(0.16, 0.28), 0.22)
    env = np.exp(-np.linspace(0, 5, len(n), dtype=np.float32))
    return (n * env * 0.7).astype(np.float32)


def _cue_heartbeat() -> "np.ndarray":  # type: ignore[name-defined]
    first = _tone(58, 0.16, 0.6, attack=0.004, decay=0.13)
    second = _pad(_silence(0.16), 0.16) + _tone(52, 0.2, 0.5, attack=0.004, decay=0.16)
    return _mix(_pad(first, 0.42), second)


def _cue_chime() -> "np.ndarray":  # type: ignore[name-defined]
    return _mix(_tone(1568, 0.7, 0.3, decay=0.7),
                _tone(2093, 0.55, 0.18, decay=0.55),
                _tone(3136, 0.35, 0.08, decay=0.35))


def _cue_bell() -> "np.ndarray":  # type: ignore[name-defined]
    return _mix(_tone(1046, 0.9, 0.32, decay=0.9),
                _tone(1046 * 2.76, 0.5, 0.09, decay=0.5),
                _tone(1568, 0.7, 0.12, decay=0.7))


def _cue_error() -> "np.ndarray":  # type: ignore[name-defined]
    return _mix(_tone(220, 0.14, 0.3, wave="square", decay=0.12),
                _pad(_silence(0.16), 0.16) + _tone(185, 0.2, 0.3, wave="square",
                                                  decay=0.18))


def _cue_start() -> "np.ndarray":  # type: ignore[name-defined]
    notes = [523.25, 659.25, 783.99, 1046.5]
    parts = []
    for i, f in enumerate(notes):
        parts.append(_pad(_silence(0.11 * i), 0.11 * i + 0.8)
                     + _tone(f, 0.8, 0.28, attack=0.01, decay=0.8))
    return _mix(*parts)


def _cue_rain() -> "np.ndarray":  # type: ignore[name-defined]
    """Soft rain bed, 4 s, seeded so it is identical between runs."""
    n = _lowpass(_noise(4.0, 0.3), 0.05)
    return (n * 0.22).astype(np.float32)


def _cue_bgm() -> "np.ndarray":  # type: ignore[name-defined]
    """A 24 s seamless loop: slow pad + sparse koto-like plucks."""
    import numpy as np

    bar = 4.0
    bars = 6
    total = int(SR * bar * bars)
    out = np.zeros(total, dtype=np.float32)

    def add(sig: "np.ndarray", at: float, gain: float = 1.0) -> None:
        start = int(at * SR) % total
        idx = (np.arange(len(sig)) + start) % total
        np.add.at(out, idx, sig * gain)

    for i, (freq, gain) in enumerate([(110.0, 0.10), (164.81, 0.07), (220.0, 0.05)]):
        t = np.arange(total, dtype=np.float32) / SR
        lfo = 0.6 + 0.4 * np.sin(2 * math.pi * t / (bar * 2) + i)
        out += (np.sin(2 * math.pi * freq * t) * lfo * gain).astype(np.float32)

    melody: List[tuple] = [
        (0, 0.0, 440.00), (0, 1.5, 523.25), (0, 2.5, 659.25),
        (1, 0.5, 587.33), (1, 2.0, 523.25), (1, 3.0, 440.00),
        (2, 0.0, 392.00), (2, 1.5, 440.00), (2, 3.0, 523.25),
        (3, 0.5, 659.25), (3, 2.0, 587.33), (3, 3.0, 523.25),
        (4, 0.0, 440.00), (4, 1.5, 392.00), (4, 2.5, 349.23),
        (5, 0.5, 392.00), (5, 2.0, 440.00), (5, 3.0, 523.25),
    ]
    for b, beat, freq in melody:
        pluck = _mix(_tone(freq, 1.4, 0.16, attack=0.006, decay=1.3),
                     _tone(freq * 2, 0.9, 0.05, decay=0.9))
        add(pluck, b * bar + beat * (bar / 4), 1.0)

    for b in (0, 2, 4):
        chime = _mix(_tone(2093, 1.6, 0.035, decay=1.5),
                     _tone(2637, 1.2, 0.02, decay=1.2))
        add(chime, b * bar + bar * 0.75, 0.22)

    peak = float(np.max(np.abs(out)) or 1.0)
    out = out / peak * 0.7
    fade = int(0.4 * SR)
    ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
    out[:fade] = out[:fade] * ramp + out[-fade:] * (1.0 - ramp)
    out = out[:-fade] if fade < total else out
    return out.astype(np.float32)


_SYNTH: Dict[str, object] = {
    "click": _cue_click,
    "hover": _cue_hover,
    "select": _cue_select,
    "confirm": _cue_select,
    "page": _cue_page,
    "heartbeat": _cue_heartbeat,
    "chime": _cue_chime,
    "bell": _cue_bell,
    "error": _cue_error,
    "start": _cue_start,
    "rain": _cue_rain,
    "bgm": _cue_bgm,
    "shock": _cue_page,
    "sigh": _cue_error,
    "question": _cue_hover,
    "fireworks": _cue_chime,
}

#: Emotion clips that also exist as synthesis fallbacks.
_SYNTH_EMOTIONS = ("shy", "joy", "sad", "angry", "surprise", "think", "happy",
                   "love", "awkward", "speechless", "sweat", "disgust", "dialog")


def _write_wav(path: Path, samples: "np.ndarray") -> None:  # type: ignore[name-defined]
    import numpy as np

    data = np.clip(samples, -1.0, 1.0)
    pcm = (data * 32767.0).astype("<i2").tobytes()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "wb") as fh:
        fh.write(b"RIFF")
        fh.write(struct.pack("<I", 36 + len(pcm)))
        fh.write(b"WAVEfmt ")
        fh.write(struct.pack("<IHHIIHH", 16, 1, 1, SR, SR * 2, 2, 16))
        fh.write(b"data")
        fh.write(struct.pack("<I", len(pcm)))
        fh.write(pcm)
    tmp.replace(path)


# ---------------------------------------------------------------------------
# Public helpers
# ---------------------------------------------------------------------------
def available_files() -> Dict[str, Path]:
    """Every sound file that can actually be served, keyed by filename."""
    out: Dict[str, Path] = {}
    for directory in (BA_DIR, SYNTH_DIR):
        if not directory.is_dir():
            continue
        for path in directory.iterdir():
            if path.is_file() and path.suffix.lower() in (".wav", ".mp3", ".ogg", ".m4a"):
                out.setdefault(path.name, path)
    return out


def _ba_present(filename: str) -> bool:
    path = BA_DIR / filename
    return path.is_file() and path.stat().st_size > 1024


def ensure_synth(name: str) -> Optional[Path]:
    """Generate one synthesis fallback; returns ``None`` when unsupported."""
    factory = _SYNTH.get(name)
    if factory is None:
        return None
    path = SYNTH_DIR / f"{name}.wav"
    if path.is_file() and path.stat().st_size > 44:
        return path
    try:
        _write_wav(path, factory())  # type: ignore[operator]
    except Exception:
        return None
    return path


def ensure_audio(names: Optional[List[str]] = None,
                 allow_ba: bool = True) -> Dict[str, str]:
    """Make sure every cue can be played.

    A cue with a Blue Archive file is left alone. Everything else gets its
    synthesis fallback generated. Returns ``{cue: relative_path}`` where the
    path is relative to :data:`AUDIO_DIR` (``ba/…`` or ``synth/…``).

    ``allow_ba=False`` (``audio.use_blue_archive: false``) ignores the sound
    pack even when it has been downloaded, so a player who prefers the
    synthesised cues never pays for the unpacking scan.
    """
    resolved: Dict[str, str] = {}
    for cue in (names or list(BA_CUES) + list(EMOTION_FILES)):
        entry = BA_CUES.get(cue)
        if allow_ba and entry and _ba_present(str(entry["file"])):
            resolved[cue] = f"ba/{entry['file']}"
            continue
        emotion_file = EMOTION_FILES.get(cue)
        if allow_ba and emotion_file and _ba_present(emotion_file):
            resolved[cue] = f"ba/{emotion_file}"
            continue
        synth = ensure_synth(cue)
        if synth is not None:
            resolved[cue] = f"synth/{synth.name}"
            continue
        resolved[cue] = ""
    return resolved


def cue_url(cue: str, allow_ba: bool = True) -> str:
    """URL path of one cue, ready for the frontend (``/assets/audio/…``)."""
    entry = BA_CUES.get(cue)
    if allow_ba and entry and _ba_present(str(entry["file"])):
        rel = f"ba/{entry['file']}"
    else:
        emotion_file = EMOTION_FILES.get(cue)
        if allow_ba and emotion_file and _ba_present(emotion_file):
            rel = f"ba/{emotion_file}"
        else:
            synth = ensure_synth(cue)
            rel = f"synth/{synth.name}" if synth else ""
    return f"/assets/audio/{rel}" if rel else ""


def _audio_flags(config: Optional[Dict[str, Any]]) -> Dict[str, bool]:
    """Read the presentation switches of the plugin config's ``audio`` block."""
    block = (config or {}).get("audio") or {}
    block = block if isinstance(block, dict) else {}
    return {
        "enabled": bool(block.get("enabled", True)),
        "use_blue_archive": bool(block.get("use_blue_archive", True)),
    }


def audio_manifest(config: Optional[Dict[str, Any]] = None) -> Dict[str, object]:
    """Everything the frontend needs, without exposing local paths.

    ``config`` is the plugin config dict, so ``audio.use_blue_archive: false``
    really falls back to the synthesised cues instead of the pack.
    """
    allow_ba = _audio_flags(config)["use_blue_archive"]
    cues: Dict[str, Dict[str, object]] = {}
    for cue, entry in BA_CUES.items():
        url = cue_url(cue, allow_ba)
        if not url:
            continue
        cues[cue] = {
            "url": url,
            "volume": float(entry.get("volume", 1.0)),
            "maxMs": int(entry.get("max_ms", 0) or 0),
            "loop": bool(entry.get("loop", False)),
        }
    emotions: Dict[str, Dict[str, object]] = {}
    for label, filename in EMOTION_FILES.items():
        if allow_ba and _ba_present(filename):
            emotions[label] = {
                "url": f"/assets/audio/ba/{filename}",
                "cue": EMOTION_CUES.get(label, ""),
            }
    pack = _read_pack_manifest() if allow_ba else None
    return {
        "mode": "blue_archive" if any(
            isinstance(item, dict) for item in (pack or {}).get("items", [])
        ) else "synth",
        "pack": pack,
        "cues": cues,
        "emotions": emotions,
    }


def _read_pack_manifest() -> Dict[str, object]:
    if not MANIFEST_PATH.is_file():
        return {}
    try:
        data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def all_cues() -> List[str]:
    return sorted(set(BA_CUES) | set(EMOTION_FILES))


# ---------------------------------------------------------------------------
# CLI: fetch the copyrighted pack on demand
# ---------------------------------------------------------------------------
_LINGCHAT_BASE = "https://media.githubusercontent.com/media/SlimeBoyOwO/LingChat/main/"
_FETCH_FILES = {  # i18n: keep
    "dialog.wav": "public/audio_effects/对话.wav",
    "joy.wav": "public/audio_effects/喜悦.wav",
    "shy.wav": "public/audio_effects/害羞.wav",
    "sad.wav": "public/audio_effects/伤心.wav",
    "angry.wav": "public/audio_effects/生气.wav",
    "surprise.wav": "public/audio_effects/惊讶.wav",
    "notice.wav": "public/audio_effects/察觉.wav",
    "think.wav": "public/audio_effects/思考.wav",
    "sigh.wav": "public/audio_effects/叹气.wav",
    "awkward.wav": "public/audio_effects/尴尬.wav",
    "speechless.wav": "public/audio_effects/无语.wav",
    "sweat.wav": "public/audio_effects/流汗.wav",
    "disgust.wav": "public/audio_effects/厌恶.wav",
    "troubled.wav": "public/audio_effects/困扰.wav",
    "love.wav": "public/audio_effects/喜爱.wav",
    "happy.wav": "public/audio_effects/愉快.wav",
    "question.wav": "public/audio_effects/疑问.wav",
    "chat.wav": "public/audio_effects/聊天.wav",
    "shock.wav": "public/audio_effects/震惊.wav",
    "transition.wav": "public/audio_effects/转场.wav",
    "achievement_common.wav": "public/audio_effects/achievement_common.wav",
    "achievement_rare.wav": "public/audio_effects/achievement_rare.wav",
    "volume_test.wav": "public/audio_effects/角色音量测试.wav",
    "credit.mp3": "public/audio/credit.mp3",
    "fireworks.mp3": "public/audio/fireworks.mp3",
    "night_ambient.mp3": "data/game_data/musics/夜晚音效.mp3",
}


def fetch_pack(force: bool = False) -> Dict[str, str]:
    """Download the Blue Archive pack into ``data/`` (not the repo).

    Returns ``{filename: status}`` where status is ``ok`` / ``exists`` /
    ``failed: …``. Network failures never raise: the synthesis fallback keeps
    the game playable.
    """
    import urllib.parse
    import urllib.request

    BA_DIR.mkdir(parents=True, exist_ok=True)
    results: Dict[str, str] = {}
    for name, remote in _FETCH_FILES.items():
        target = BA_DIR / name
        if target.is_file() and target.stat().st_size > 1024 and not force:
            results[name] = "exists"
            continue
        url = _LINGCHAT_BASE + urllib.parse.quote(remote)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "ChiyukiAgent/1.0"})
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = resp.read()
            if len(data) < 1024:
                results[name] = "failed: response too small"
                continue
            partial = target.with_suffix(target.suffix + ".part")
            partial.write_bytes(data)
            partial.replace(target)
            results[name] = "ok"
        except Exception as exc:  # pragma: no cover - network dependent
            results[name] = f"failed: {type(exc).__name__}"
    return results


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="galgame audio helper")
    parser.add_argument("--fetch", action="store_true",
                        help="download the Blue Archive sound pack into data/")
    parser.add_argument("--force", action="store_true",
                        help="re-download files that already exist")
    parser.add_argument("--status", action="store_true",
                        help="print which cues resolve to which file")
    args = parser.parse_args(argv)

    if args.fetch:
        for name, status in fetch_pack(force=args.force).items():
            print(f"{name:26} {status}")
    if args.status or not args.fetch:
        for cue, path in sorted(ensure_audio().items()):
            print(f"{cue:12} {path or '(missing)'}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
