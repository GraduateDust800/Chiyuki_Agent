"""Video / audio download and merging.

The play-info endpoint gives back *DASH* streams: the picture and the sound are
separate files (``.m4s``), and a high quality picture stream is only accessible
with a logged-in credential.  This module therefore

* picks the best stream that matches the requested quality / codec,
* downloads the two parts with the ``Referer`` header bilibili's CDN requires
  (without it every request answers 403),
* and muxes them into a normal ``.mp4`` with ffmpeg (``-c copy``, so no
  re-encoding), falling back to a clear error when ffmpeg is missing.

Audio-only downloads skip the merge entirely and land as ``.m4a``.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("bilibili")

import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import httpx

from bilibili_api.video import (
    AudioQuality,
    AudioStreamDownloadURL,
    VideoCodecs,
    VideoDownloadURLDataDetecter,
    VideoQuality,
    VideoStreamDownloadURL,
)

from src.logger import get_logger

from .api import (
    BiliError,
    REFERER,
    USER_AGENT,
    clean_text,
    format_duration,
    load_credential,
    self_bootstrap,
    make_video,
    run,
)
from .config import download_dir, normalize_quality

log = get_logger("bilibili")

_CHUNK = 262144
_ILLEGAL = re.compile(r'[\\/:*?"<>|\r\n\t\x00-\x1f]')

VIDEO_QUALITIES: Dict[str, Any] = {
    "8k": VideoQuality._8K,
    "dolby": VideoQuality.DOLBY,
    "hdr": VideoQuality.HDR,
    "4k": VideoQuality._4K,
    "1080p60": VideoQuality._1080P_60,
    "1080p+": VideoQuality._1080P_PLUS,
    "1080p": VideoQuality._1080P,
    "720p": VideoQuality._720P,
    "480p": VideoQuality._480P,
    "360p": VideoQuality._360P,
}

AUDIO_QUALITIES: Dict[str, Any] = {
    "hires": AudioQuality.HI_RES,
    "dolby": AudioQuality.DOLBY,
    "192k": AudioQuality._192K,
    "132k": AudioQuality._132K,
    "64k": AudioQuality._64K,
}

#: Audio quality order, lowest first (the enum values are *not* monotonic).
_AUDIO_RANK = ["64k", "132k", "192k", "hires", "dolby"]

_CODECS: Dict[str, Any] = {
    "avc": VideoCodecs.AVC,
    "hevc": VideoCodecs.HEV,
    "av1": VideoCodecs.AV1,
}

#: Compatibility-first preference when the caller does not pin a codec.
_CODEC_ORDER = ["avc", "hevc", "av1"]


@dataclass
class MediaPart:
    path: Path
    kind: str
    quality: str = ""
    size: int = 0

    def as_dict(self) -> Dict[str, Any]:
        return {
            "path": str(self.path),
            "kind": self.kind,
            "quality": self.quality,
            "size": _human_size(self.size),
            "bytes": self.size,
        }


def _human_size(size: Any) -> str:
    try:
        value = float(size)
    except (TypeError, ValueError):
        return "0 B"
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return "{0:.1f} {1}".format(value, unit)
        value /= 1024.0
    return "{0:.1f} GB".format(value)


# ------------------------------------------------------------------- selection
def _video_quality_name(quality: Any) -> str:
    for name, enum in VIDEO_QUALITIES.items():
        if enum is quality:
            return name
    return getattr(quality, "name", str(quality))


def _audio_quality_name(quality: Any) -> str:
    for name, enum in AUDIO_QUALITIES.items():
        if enum is quality:
            return name
    return getattr(quality, "name", str(quality))


def _codec_name(stream: Any) -> str:
    codecs = getattr(stream, "video_codecs", None)
    for name, enum in _CODECS.items():
        if enum is codecs:
            return name
    return "unknown"


def select_video_stream(streams: List[Any], quality: str = "best",
                        codec: str = "auto") -> Optional[VideoStreamDownloadURL]:
    """Highest stream within the requested quality, preferring the wanted codec."""
    videos = [s for s in streams if isinstance(s, VideoStreamDownloadURL)]
    if not videos:
        return None
    wanted = VIDEO_QUALITIES.get(quality)
    special = {VideoQuality.HDR, VideoQuality.DOLBY}
    # HDR / Dolby Vision are only ever chosen when explicitly asked for (they
    # are not "higher" in a compatible sense), and an unavailable request falls
    # back to the best ordinary stream instead of failing the whole download --
    # the caller still sees the actual quality of every file in the result.
    if wanted in special:
        pool = [s for s in videos if s.video_quality is wanted]
        if not pool:
            pool = [s for s in videos if s.video_quality not in special] or list(videos)
    elif wanted is None:  # best
        pool = [s for s in videos if s.video_quality not in special] or list(videos)
    else:
        pool = [s for s in videos if s.video_quality not in special
                and s.video_quality.value <= wanted.value]
        if not pool:
            pool = [s for s in videos if s.video_quality not in special]
        if not pool:
            pool = list(videos)
    best_quality = max(s.video_quality.value for s in pool)
    same_quality = [s for s in pool if s.video_quality.value == best_quality]
    preference = [codec] if codec in _CODECS else _CODEC_ORDER
    for name in preference:
        for stream in same_quality:
            if _codec_name(stream) == name:
                return stream
    # Requested codec absent: fall back to the first stream of that quality.
    return same_quality[0]


def select_audio_stream(streams: List[Any],
                         quality: str = "192k") -> Optional[AudioStreamDownloadURL]:
    audios = [s for s in streams if isinstance(s, AudioStreamDownloadURL)]
    if not audios:
        return None
    wanted_rank = _AUDIO_RANK.index(quality) if quality in _AUDIO_RANK else 2
    ranked = [(s, _AUDIO_RANK.index(_audio_quality_name(s.audio_quality))
               if _audio_quality_name(s.audio_quality) in _AUDIO_RANK else 0)
              for s in audios]
    allowed = [item for item in ranked if item[1] <= wanted_rank]
    if not allowed:
        allowed = ranked
    best = max(item[1] for item in allowed)
    for stream, rank_value in allowed:
        if rank_value == best:
            return stream
    return None


# -------------------------------------------------------------------- file io
def safe_name(text: Any, max_length: int = 80) -> str:
    cleaned = _ILLEGAL.sub("_", str(text or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip(" .")
    return cleaned or "bilibili"


def unique_path(directory: Path, stem: str, suffix: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    candidate = directory / (stem + suffix)
    index = 2
    while candidate.exists():
        candidate = directory / ("{0} ({1}){2}".format(stem, index, suffix))
        index += 1
    return candidate


def _total_size(response: httpx.Response, done: int) -> int:
    content_range = response.headers.get("Content-Range", "")
    total = content_range.rpartition("/")[2].strip()
    if total.isdigit():
        return int(total)
    length = response.headers.get("Content-Length", "")
    if str(length).isdigit():
        return done + int(length)
    return 0


def _stream_to_file(url: str, dest: Path, headers: Dict[str, str], timeout: float,
                    progress: Optional[Callable[[int, int], None]] = None) -> int:
    """Stream ``url`` into ``dest``; a leftover ``.part`` file resumes via Range."""
    dst = Path(dest)
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_name(dst.name + ".part")
    resume = part.exists() and part.stat().st_size > 0
    request_headers = dict(headers)
    if resume:
        request_headers["Range"] = "bytes={0}-".format(part.stat().st_size)
    client_timeout = httpx.Timeout(max(timeout, 5.0), connect=15.0, read=max(timeout, 30.0))
    with httpx.Client(timeout=client_timeout, follow_redirects=True) as client:
        with client.stream("GET", url, headers=request_headers) as response:
            if response.status_code >= 400:
                raise BiliError(
                    _i18n_t("bilibili_3b5337a56c", "下载链接返回 HTTP {0}（链接可能已过期或需要登录）。").format(
                        response.status_code))
            done = part.stat().st_size if resume else 0
            if resume and response.status_code == 200:
                # The CDN ignored the range request: start over.
                done = 0
                resume = False
            total = _total_size(response, done)
            mode = "ab" if resume else "wb"
            with open(part, mode) as handle:
                for chunk in response.iter_bytes(_CHUNK):
                    handle.write(chunk)
                    done += len(chunk)
                    if progress is not None:
                        progress(done, total)
    if part.stat().st_size <= 0:
        part.unlink(missing_ok=True)
        raise BiliError(_i18n_t("bilibili_c096a8db3a", "下载到的是空文件，链接可能已失效。"))
    if dst.exists():
        dst.unlink()
    part.replace(dst)
    return dst.stat().st_size


def download_file(url: str, dest: Path, timeout: float = 30.0,
                  retries: int = 3,
                  progress: Optional[Callable[[int, int], None]] = None,
                  headers: Optional[Dict[str, str]] = None) -> int:
    """Download ``url`` with retries; returns the file size in bytes."""
    merged = {"User-Agent": USER_AGENT, "Referer": REFERER,
              "Origin": "https://www.bilibili.com"}
    merged.update(headers or {})
    last_error: Optional[Exception] = None
    for attempt in range(max(1, retries)):
        try:
            return _stream_to_file(url, dest, merged, timeout, progress)
        except Exception as exc:  # network error, expired link, ...
            last_error = exc
            part = Path(str(dest) + ".part")
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
            log.warning("Download attempt %s failed (%s): %s",
                        attempt + 1, type(exc).__name__, exc)
            time.sleep(min(2.0 * (attempt + 1), 6.0))
    raise BiliError(_i18n_t("bilibili_fe37190120", "下载失败: {0}").format(last_error))


def download_stream(stream: Any, dest: Path, timeout: float, retries: int,
                    progress: Optional[Callable[[int, int], None]] = None) -> MediaPart:
    """Download one selected stream, trying the primary and backup URLs."""
    urls = [getattr(stream, "url", "")] + list(getattr(stream, "backup_url", None) or [])
    urls = [u for u in urls if u]
    if not urls:
        raise BiliError(_i18n_t("bilibili_952f4e2dea", "接口没有返回可用的下载地址。"))
    last_error: Optional[Exception] = None
    for url in urls:
        try:
            size = download_file(url, dest, timeout=timeout, retries=retries,
                                 progress=progress)
            kind = "audio" if isinstance(stream, AudioStreamDownloadURL) else "video"
            quality = (_audio_quality_name(stream.audio_quality) if kind == "audio"
                       else _video_quality_name(stream.video_quality))
            return MediaPart(path=Path(dest), kind=kind, quality=quality,
                             size=size)
        except BiliError as exc:
            last_error = exc
    raise BiliError(_i18n_t("bilibili_fe37190120", "下载失败: {0}").format(last_error))


# ---------------------------------------------------------------------- merge
def ffmpeg_binary(settings: Dict[str, Any]) -> Optional[str]:
    configured = str(settings.get("ffmpeg") or "").strip()
    if configured:
        path = Path(os.path.expanduser(configured))
        if path.is_file():
            return str(path)
        found = shutil.which(configured)
        return found
    return shutil.which("ffmpeg")


def merge_streams(video_path: Path, audio_path: Path, output: Path,
                  ffmpeg: str, container: str = "mp4") -> Path:
    """Mux a separated DASH pair into ``output`` using stream copy."""
    command = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(video_path),
        "-i", str(audio_path),
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "copy", "-c:a", "copy",
    ]
    if container == "mp4":
        command += ["-movflags", "+faststart"]
    command.append(str(output))
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=1800)
    except FileNotFoundError:
        raise BiliError(_i18n_t("bilibili_e18686343d", "找不到 ffmpeg，无法合并音视频（可以安装 ffmpeg 或关闭合并）。"))
    except subprocess.TimeoutExpired:
        raise BiliError(_i18n_t("bilibili_465da04071", "ffmpeg 合并超时。"))
    if result.returncode != 0:
        raise BiliError(_i18n_t("bilibili_17b560f5d1", "ffmpeg 合并失败: {0}").format(
            (result.stderr or result.stdout or "").strip()[-300:]))
    try:
        output.stat().st_size
    except OSError:
        raise BiliError(_i18n_t("bilibili_af45129fef", "ffmpeg 没有生成输出文件。"))
    return output


def remux_audio(source: Path, output: Path, ffmpeg: Optional[str],
                stream: Any) -> Path:
    """Turn a downloaded audio stream into a playable ``.m4a`` / ``.flac``."""
    codecs = str(getattr(stream, "codecs", "") or "").lower()
    if ffmpeg and "flac" in codecs:
        command = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
                   "-i", str(source), "-vn", "-c:a", "copy", str(output)]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=900)
            if result.returncode == 0 and output.exists() and output.stat().st_size > 0:
                return output
            log.warning("FLAC remux failed, keeping the raw stream: %s",
                        (result.stderr or "").strip()[-200:])
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass
    if output.suffix.lower() != ".m4a":
        output = output.with_suffix(".m4a")
    source.replace(output)
    return output


def _download_cover(url: str, dest: Path, timeout: float) -> Optional[Path]:
    if not url:
        return None
    try:
        download_file(url, dest, timeout=timeout, retries=1,
                      headers={"Referer": REFERER})
        return dest
    except Exception as exc:
        log.warning("Cover download failed: %s", exc)
        return None


# ----------------------------------------------------------------- main entry
def download_media(target: str, kind: str = "video", page: int = 1,
                   all_pages: bool = False, quality: str = "",
                   codec: str = "", audio_quality: str = "",
                   settings: Optional[Dict[str, Any]] = None,
                   config: Optional[Dict[str, Any]] = None,
                   progress: Optional[Callable[[str], None]] = None) -> Dict[str, Any]:
    """Download one video (or one/``all`` of its pages) as video or audio."""
    settings = dict(settings or {})
    full_config = config or {}
    kind = str(kind or "video").strip().lower()
    if kind not in {"video", "audio"}:
        raise BiliError(_i18n_t("bilibili_52ed7a95ac", "下载类型只能是 video（视频）或 audio（音频）。"))
    quality_key = normalize_quality(quality or settings.get("quality") or "best")
    codec_key = str(codec or settings.get("codec") or "auto").strip().lower()
    if codec_key not in _CODECS and codec_key != "auto":
        codec_key = "auto"
    audio_key = str(audio_quality or settings.get("audio_quality") or "192k").strip().lower()
    if audio_key not in AUDIO_QUALITIES:
        audio_key = "192k"
    timeout = float(settings.get("timeout_seconds", 30) or 30)
    retries = max(1, int(settings.get("retries", 3) or 3))
    out_dir = download_dir(full_config or {"download": settings})

    def report(message: str) -> None:
        if progress is not None:
            try:
                progress(message)
            except Exception:
                pass

    cred = self_bootstrap()
    v, wanted_page = make_video(target, cred)
    info = run(v.get_info())
    pages = info.get("pages") or []
    if not pages:
        raise BiliError(_i18n_t("bilibili_567fb0033f", "这个视频没有可下载的分P信息。"))
    if all_pages:
        indices = list(range(len(pages)))
    else:
        indices = [min(max(int(page or wanted_page or 1), 1), len(pages)) - 1]

    files: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    template = str(settings.get("filename_template") or "{title}")
    ffmpeg = ffmpeg_binary(settings)

    with_cover = bool(settings.get("with_cover", True))
    with_danmaku = bool(settings.get("with_danmaku", False))

    def add_extras(stem: str, cid: Any, page_no: int) -> None:
        """Store the cover image / danmaku XML next to a finished video."""
        if with_cover:
            report(_i18n_t("bilibili_f314c2be7e", "第 {0} P：下载封面").format(page_no))
            cover = _download_cover(info.get("pic", ""),
                                    unique_path(out_dir, stem, ".jpg"), timeout)
            if cover:
                files.append({"path": str(cover), "kind": "cover",
                              "size": _human_size(cover.stat().st_size),
                              "bytes": cover.stat().st_size})
        if with_danmaku:
            report(_i18n_t("bilibili_604523b786", "第 {0} P：保存弹幕").format(page_no))
            try:
                xml = run(v.get_danmaku_xml(cid=cid))
                danmaku_path = unique_path(out_dir, stem, ".danmaku.xml")
                danmaku_path.write_text(str(xml or ""), encoding="utf-8")
                files.append({"path": str(danmaku_path), "kind": "danmaku",
                              "size": _human_size(danmaku_path.stat().st_size),
                              "bytes": danmaku_path.stat().st_size})
            except Exception as exc:
                skipped.append({"page": page_no,
                                "reason": _i18n_t("bilibili_42432c6917", "弹幕保存失败: {0}").format(exc)})

    with tempfile.TemporaryDirectory(prefix="bili_") as tmpdir:
        workspace = Path(tmpdir)
        for index in indices:
            entry = pages[index]
            cid = entry.get("cid")
            if not cid:
                continue
            page_no = index + 1
            part_title = entry.get("part") or info.get("title") or ""
            data = run(v.get_download_url(cid=cid, page_index=index))
            detector = VideoDownloadURLDataDetecter(data)
            if detector.check_flv_mp4_stream():
                streams = detector.detect()
                video_stream = None
                single = streams[0] if streams else None
                if single is None:
                    skipped.append({"page": page_no, "reason": _i18n_t("bilibili_23f0bc9513", "没有可用的视频流。")})
                    continue
                raw = workspace / "single_{0}.m4s".format(page_no)
                report(_i18n_t("bilibili_ae4cca15cb", "第 {0} P：下载视频流（{1}）").format(page_no, part_title))
                part = download_stream(single, raw, timeout, retries,
                                       _byte_progress(report))
                suffix = ".mp4"
                final_name = _final_stem(
                    template, info, part_title, page_no,
                    _video_quality_name(getattr(single, "video_quality", None))
                    if isinstance(single, VideoStreamDownloadURL) else "")
                output = unique_path(out_dir, final_name, suffix)
                part.path.replace(output)
                files.append(_file_record(output, "video", part.quality,
                                          format_duration(entry.get("duration", 0))))
                add_extras(final_name, cid, page_no)
                continue

            streams = detector.detect()
            audio_stream = select_audio_stream(streams, audio_key)
            if kind == "audio":
                if audio_stream is None:
                    skipped.append({"page": page_no, "reason": _i18n_t("bilibili_1abfe2cab2", "没有可用的音频流。")})
                    continue
                report(_i18n_t("bilibili_6f83c18455", "第 {0} P：下载音频流（{1}）").format(page_no, part_title))
                raw = workspace / "audio_{0}.m4s".format(page_no)
                part = download_stream(audio_stream, raw, timeout, retries,
                                       _byte_progress(report))
                if not ffmpeg:
                    skipped.append({"page": page_no,
                                    "reason": _i18n_t("bilibili_83f58ce115", "没有 ffmpeg，直接保存原始音频流。")})
                    output = unique_path(out_dir,
                                         _final_stem(template, info, part_title,
                                                     page_no, part.quality), ".m4a")
                    part.path.replace(output)
                    files.append(_file_record(output, "audio", part.quality,
                                              format_duration(entry.get("duration", 0))))
                    continue
                output = unique_path(out_dir,
                                     _final_stem(template, info, part_title,
                                                 page_no, part.quality),
                                     ".flac" if "flac" in str(getattr(audio_stream, "codecs", "")).lower()
                                     else ".m4a")
                report(_i18n_t("bilibili_099dd614a4", "第 {0} P：转换音频格式").format(page_no))
                final = remux_audio(part.path, output, ffmpeg, audio_stream)
                files.append(_file_record(final, "audio", part.quality,
                                          format_duration(entry.get("duration", 0))))
                continue

            video_stream = select_video_stream(streams, quality_key, codec_key)
            if video_stream is None or audio_stream is None:
                skipped.append({"page": page_no,
                                "reason": _i18n_t("bilibili_a88f790b58", "没有可用的音视频流（可能需要登录才能拿到清晰度）。")})
                continue
            quality_label = _video_quality_name(video_stream.video_quality)
            codec_label = _codec_name(video_stream)
            report(_i18n_t("bilibili_8435217eef", "第 {0} P：下载视频流 {1} {2}（{3}）").format(
                page_no, quality_label, codec_label, part_title))
            raw_video = workspace / "video_{0}.m4s".format(page_no)
            video_part = download_stream(video_stream, raw_video, timeout, retries,
                                          _byte_progress(report))

            if not settings.get("merge", True) or not ffmpeg:
                # No ffmpeg: keep both halves so nothing is lost.
                stem = _final_stem(template, info, part_title, page_no, quality_label)
                video_out = unique_path(out_dir, stem + "_video", ".m4s")
                audio_out = unique_path(out_dir, stem + "_audio", ".m4s")
                video_part.path.replace(video_out)
                report(_i18n_t("bilibili_ed30f61d97", "第 {0} P：下载音频流").format(page_no))
                audio_part = download_stream(audio_stream, workspace / "audio_{0}.m4s".format(page_no),
                                              timeout, retries, _byte_progress(report))
                audio_part.path.replace(audio_out)
                files.append(_file_record(video_out, "video", quality_label,
                                          format_duration(entry.get("duration", 0))))
                files.append(_file_record(audio_out, "audio", audio_part.quality,
                                          format_duration(entry.get("duration", 0))))
                if not ffmpeg:
                    skipped.append({"page": page_no,
                                    "reason": _i18n_t("bilibili_ce8426a851", "没有 ffmpeg，未合并音视频。")})
                add_extras(stem, cid, page_no)
                continue

            report(_i18n_t("bilibili_ed30f61d97", "第 {0} P：下载音频流").format(page_no))
            raw_audio = workspace / "audio_{0}.m4s".format(page_no)
            audio_part = download_stream(audio_stream, raw_audio, timeout, retries,
                                          _byte_progress(report))

            container = "mkv" if "flac" in str(getattr(audio_stream, "codecs", "")).lower() else "mp4"
            stem = _final_stem(template, info, part_title, page_no, quality_label)
            output = unique_path(out_dir, stem, "." + container)
            report(_i18n_t("bilibili_0850be985f", "第 {0} P：合并音视频").format(page_no))
            merged = merge_streams(video_part.path, audio_part.path, output,
                                   ffmpeg, container)
            files.append(_file_record(merged, "video", quality_label,
                                      format_duration(entry.get("duration", 0))))
            add_extras(stem, cid, page_no)

    return {
        "success": bool(files),
        "bvid": info.get("bvid"),
        "aid": info.get("aid"),
        "title": info.get("title"),
        "pages": len(indices),
        "kind": kind,
        "quality": quality_key if kind == "video" else audio_key,
        "codec": codec_key,
        "audio_quality": audio_key,
        "dir": str(out_dir),
        "files": files,
        "skipped": skipped,
    }


def _final_stem(template: str, info: Dict[str, Any], part_title: str,
                page_no: int, quality_label: str = "") -> str:
    values = {
        "title": clean_text(info.get("title")),
        "part": clean_text(part_title),
        "bvid": info.get("bvid", ""),
        "page": page_no,
        "quality": quality_label or "",
    }
    try:
        raw = template.format(**values)
    except (KeyError, IndexError, ValueError):
        raw = values["title"]
    stem = safe_name(raw)
    if page_no > 1 and "{page}" not in template:
        stem = "{0}_P{1}".format(stem, page_no)
    return stem


def _file_record(path: Path, kind: str, quality: str = "",
                 duration: str = "") -> Dict[str, Any]:
    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    return {
        "path": str(path),
        "kind": kind,
        "quality": quality,
        "duration": duration,
        "size": _human_size(size),
        "bytes": size,
    }


def _byte_progress(report: Optional[Callable[[str], None]]) -> Optional[Callable[[int, int], None]]:
    """Throttled MiB counter feeding the live-output stream."""
    if report is None:
        return None
    state = {"last": 0.0}

    def _callback(done: int, total: int) -> None:
        now = time.monotonic()
        if now - state["last"] < 1.0 and done != total:
            return
        state["last"] = now
        if total > 0:
            report(_i18n_t("bilibili_9bbc1eed91", "已下载 {0} / {1} ({2:.0f}%)").format(
                _human_size(done), _human_size(total), done * 100.0 / total))
        else:
            report(_i18n_t("bilibili_7e6d82a496", "已下载 {0}").format(_human_size(done)))

    return _callback
