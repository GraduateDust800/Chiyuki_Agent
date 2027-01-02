"""Audio conversion helpers (ffmpeg / pilk).

Providers return WAV or MP3; QQ wants SILK (or MP3 the bot can convert) and the
WebUI is happiest with MP3.  Everything here shells out to ``ffmpeg`` / uses
``pilk``'s SILK encoder, and raises a readable error when a dependency is
missing.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("tts")

import os
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Optional

from src.logger import get_logger

log = get_logger("tts")

_SILK_RATES = (8000, 12000, 16000, 24000, 32000, 44100, 48000)


def _ffmpeg() -> str:
    path = shutil.which("ffmpeg")
    if not path:
        raise RuntimeError(_i18n_t("tts_1ddeb83a84", "找不到 ffmpeg，请安装（Arch: pacman -S ffmpeg）"))
    return path


def to_wav(src: Path, dst: Path, rate: int = 24000,
           channels: int = 1) -> Path:
    """Convert any audio file to mono 16-bit PCM WAV."""
    src = Path(src)
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.suffix.lower() == ".wav":
        try:
            with wave.open(str(src), "rb") as handle:
                if (handle.getframerate() == rate
                        and handle.getnchannels() == channels
                        and handle.getsampwidth() == 2):
                    if src != dst:
                        dst.write_bytes(src.read_bytes())
                    return dst
        except Exception:
            pass
    cmd = [
        _ffmpeg(), "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(src), "-ac", str(channels), "-ar", str(int(rate)),
        "-c:a", "pcm_s16le", str(dst),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(_i18n_t("tts_c84797b466", "ffmpeg 转 WAV 失败: {0}", ((proc.stderr or '').strip()[:300])))
    return dst


def to_mp3(src: Path, dst: Path, bitrate: str = "64k") -> Path:
    src = Path(src)
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        _ffmpeg(), "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(src), "-c:a", "libmp3lame", "-b:a", str(bitrate or "64k"),
        str(dst),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(_i18n_t("tts_c7db058252", "ffmpeg 转 MP3 失败: {0}", ((proc.stderr or '').strip()[:300])))
    return dst


def to_silk(src: Path, dst: Path, rate: int = 24000) -> Path:
    """Encode ``src`` into Tencent SILK v3 (QQ's native voice format)."""
    try:
        import pilk
    except Exception as exc:  # pragma: no cover - depends on optional package
        raise RuntimeError(_i18n_t("tts_318015d3ff", "需要 pilk 才能生成 QQ 语音（uv pip install pilk）")) from exc

    src = Path(src)
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    wav_path = src
    rate = int(rate or 24000)
    if rate not in _SILK_RATES:
        rate = 24000
    try:
        with wave.open(str(wav_path), "rb") as handle:
            compatible = (handle.getnchannels() == 1
                          and handle.getsampwidth() == 2
                          and handle.getframerate() == rate)
    except Exception:
        compatible = False
    if not compatible:
        wav_path = Path(tempfile.mktemp(suffix=".wav"))
        to_wav(src, wav_path, rate=rate, channels=1)
    pcm_path = Path(tempfile.mktemp(suffix=".pcm"))
    try:
        with wave.open(str(wav_path), "rb") as handle:
            rate = handle.getframerate()
            frames = handle.readframes(-1)
        pcm_path.write_bytes(frames)
        pcm_rate = rate if rate in _SILK_RATES else 24000
        encoder = pilk.SilkEncoder(pcm_rate=pcm_rate, silk_rate=pcm_rate,
                                   max_rate=min(24000, pcm_rate))
        encoder.encode(str(pcm_path), str(dst), tencent=True)
    finally:
        try:
            pcm_path.unlink()
        except OSError:
            pass
        if wav_path != src:
            try:
                wav_path.unlink()
            except OSError:
                pass
    if not dst.exists() or dst.stat().st_size < 32:
        raise RuntimeError(_i18n_t("tts_e88477e630", "SILK 编码失败（输出为空）"))
    return dst


def duration_seconds(path: Path) -> float:
    """Best-effort duration in seconds."""
    path = Path(path)
    try:
        with wave.open(str(path), "rb") as handle:
            frames = handle.getnframes()
            rate = handle.getframerate() or 1
            size = path.stat().st_size
            expected = frames * handle.getsampwidth() * handle.getnchannels()
            # Streaming WAVs may still report 0xFFFFFFFF frames; trust ffprobe.
            if 0 < frames < 0x7FFFFFFF and expected <= size + 64:
                return frames / float(rate)
    except Exception:
        pass
    probe = shutil.which("ffprobe")
    if probe:
        proc = subprocess.run(
            [probe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(path)],
            capture_output=True, text=True)
        try:
            return float((proc.stdout or "0").strip() or 0)
        except ValueError:
            return 0.0
    return 0.0


def mp3_for(src: Path, out: Path, bitrate: str = "64k") -> Optional[Path]:
    try:
        return to_mp3(src, out, bitrate)
    except Exception as exc:
        log.warning(_i18n_t("tts_759993f89e", "转 MP3 失败: %s"), exc)
        return None


def _leading_silence_ms(pcm: bytes, sampwidth: int, channels: int, rate: int,
                        threshold: int = 300) -> float:
    """Duration of leading silence in ``pcm`` (16-bit little-endian)."""
    if rate <= 0 or channels <= 0 or sampwidth != 2:
        return 0.0
    import array
    samples = array.array("h", pcm)
    frame_size = channels * sampwidth
    limit = min(len(pcm) // frame_size, int(rate * 0.5))
    first = 0
    for index in range(limit):
        start = index * channels
        if any(abs(value) > threshold for value in samples[start:start + channels]):
            first = index
            break
    else:
        first = limit
    return first / float(rate) * 1000.0


def ensure_leading_silence(src: Path, min_ms: int = 120) -> Path:
    """Make sure ``src`` starts with at least ``min_ms`` of silence.

    Doubao Seed-TTS 3.0 (and some others) render speech starting ~1 ms into
    the file with no lead-in.  Audio output pipelines (QQ's voice player,
    browsers swapping ``<audio>.src``, PulseAudio/PipeWire device wake-up)
    take 30~100 ms to spin up and simply drop the first syllable.  Topping the
    clip up to ``min_ms`` (rather than blindly adding) avoids stacking extra
    gaps between segments that already start quietly.
    """
    src = Path(src)
    target_ms = max(0, int(min_ms or 0))
    if target_ms <= 0 or not src.exists():
        return src
    if src.suffix.lower() != ".wav":
        # Non-WAV provider output: normalise to WAV first so padding (and
        # SILK/MP3 conversion afterwards) operates on exact PCM frames.
        wav_dst = src.with_suffix(".wav")
        to_wav(src, wav_dst, rate=24000, channels=1)
        src = wav_dst
    try:
        with wave.open(str(src), "rb") as handle:
            rate = handle.getframerate()
            channels = handle.getnchannels()
            sampwidth = handle.getsampwidth()
            params = handle.getparams()
            frames = handle.readframes(handle.getnframes())
    except Exception:
        # Streamed/odd WAV headers: let ffmpeg rewrite a clean PCM WAV.
        clean = src.with_name(src.stem + "_clean.wav")
        clean = to_wav(src, clean, rate=24000, channels=1)
        clean.replace(src)
        return ensure_leading_silence(src, target_ms)
    have_ms = _leading_silence_ms(frames, sampwidth, channels, rate)
    add_ms = max(0.0, target_ms - have_ms)
    if add_ms < 1.0 or sampwidth != 2:
        return src
    pad_frames = int(rate * add_ms / 1000.0)
    silence = b"\x00" * (pad_frames * channels * sampwidth)
    tmp = src.with_name(f"{src.name}.{os.getpid()}.tmp")
    try:
        with wave.open(str(tmp), "wb") as handle:
            handle.setparams(params)
            handle.writeframes(silence + frames)
        tmp.replace(src)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return src
