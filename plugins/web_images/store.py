"""Download, validate and publish web images.

Ported from Miyu's ``web_images/download.rs`` but leaned on Pillow for decode
validation. Two safety rules carried over:

* Image URLs come from search engines, i.e. arbitrary sites, so every hop is
  checked against private/loopback/link-local addresses before it is fetched.
* Dimensions are inspected before decoding, so a file claiming to be
  60000x60000 is rejected before Pillow ever allocates for it.
"""
from __future__ import annotations

import hashlib
import ipaddress
import os
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from typing import List, Optional
from urllib.parse import urljoin, urlsplit

import httpx
from PIL import Image

from .models import DownloadedImage, ImageCandidate, StoredImage
from .providers import image_headers
from .ranking import image_download_probe_limit, select_images

MAX_IMAGE_PIXELS = 16_000_000
MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024

_MIME_BY_FORMAT = {
    "JPEG": "image/jpeg",
    "PNG": "image/png",
    "GIF": "image/gif",
    "WEBP": "image/webp",
    "BMP": "image/bmp",
}

_PUBLISH_LOCK = threading.Lock()


def configured_max_download_bytes(max_download_mb) -> int:
    try:
        value = float(max_download_mb)
    except (TypeError, ValueError):
        value = 0.1
    if value != value:  # NaN
        value = 0.1
    value = min(max(value, 0.1), 50.0)
    return int(value * 1024 * 1024)


# ------------------------------------------------------------------ SSRF guard


def is_safe_remote_url(url: str) -> bool:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return False
    host = parts.hostname
    if not host:
        return False
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            return False
    return True


# -------------------------------------------------------------------- download


def download_image_bytes(
    client: httpx.Client,
    url: str,
    referer: str,
    max_bytes: int,
    timeout: float,
) -> tuple:
    """Fetch one image, following redirects manually so each hop is re-checked."""
    current = url
    for _ in range(9):
        if not is_safe_remote_url(current):
            raise ValueError("blocked unsafe image URL")
        with client.stream(
            "GET",
            current,
            headers=image_headers(referer),
            timeout=timeout,
            follow_redirects=False,
        ) as response:
            if response.is_redirect:
                location = response.headers.get("location")
                if not location:
                    raise ValueError("image redirect has no valid location")
                current = urljoin(current, location)
                continue
            if response.status_code >= 400:
                raise ValueError(f"image download HTTP {response.status_code}")
            length = response.headers.get("content-length")
            if length and length.isdigit() and int(length) > max_bytes:
                raise ValueError("image exceeds size limit")
            body = bytearray()
            for chunk in response.iter_bytes():
                body.extend(chunk)
                if len(body) > max_bytes:
                    raise ValueError("image exceeds size limit")
            if not body:
                raise ValueError("image is empty")
            content_type = response.headers.get("content-type", "")
            return bytes(body), str(response.url), content_type
    raise ValueError("too many image redirects")


def detect_image_mime(data: bytes) -> Optional[str]:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"BM"):
        return "image/bmp"
    return None


def image_dimensions_allowed(width: int, height: int) -> bool:
    return width > 0 and height > 0 and width * height <= MAX_IMAGE_PIXELS


def validate_downloaded_image(
    data: bytes,
    content_type: str,
    final_url: str,
    candidate: ImageCandidate,
) -> Optional[DownloadedImage]:
    mime_type = detect_image_mime(data)
    if mime_type is None:
        return None
    try:
        with Image.open(BytesIO(data)) as image:
            width, height = image.size
            if not image_dimensions_allowed(width, height):
                return None
            image.load()
            image_format = (image.format or "").upper()
    except Exception:
        return None
    if image_format in _MIME_BY_FORMAT:
        mime_type = _MIME_BY_FORMAT[image_format]
    if width > 0 and height > 0:
        candidate.width = width
        candidate.height = height
    return DownloadedImage(
        candidate=candidate,
        data=data,
        mime_type=mime_type,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        used_thumbnail=False,
    )


def download_candidate(
    client: httpx.Client,
    candidate: ImageCandidate,
    max_bytes: int,
    timeout: float,
) -> Optional[DownloadedImage]:
    if candidate.thumbnail_url and candidate.thumbnail_url != candidate.image_url:
        urls = [
            (candidate.image_url, False),
            (candidate.thumbnail_url, True),
        ]
    else:
        urls = [(candidate.image_url, False)]
    for url, used_thumbnail in urls:
        try:
            data, final_url, content_type = download_image_bytes(
                client, url, candidate.page_url, max_bytes, timeout
            )
        except Exception:
            continue
        validated = validate_downloaded_image(data, content_type, final_url, candidate)
        if validated is None:
            continue
        validated.used_thumbnail = used_thumbnail
        return validated
    return None


def dedupe_downloaded(completed: List[tuple]) -> List[DownloadedImage]:
    completed.sort(key=lambda item: item[0])
    seen = set()
    deduped: List[DownloadedImage] = []
    for _, item in completed:
        if item.sha256 in seen:
            continue
        seen.add(item.sha256)
        deduped.append(item)
    return deduped


def publish_image(cache_dir: Path, item: DownloadedImage) -> StoredImage:
    final_path = cache_dir / f"webimg-{item.sha256}{extension_for_mime(item.mime_type)}"
    with _PUBLISH_LOCK:
        valid = final_path.exists() and final_path.stat().st_size == item.size_bytes
        if not valid:
            temp_path = cache_dir / f".webimg-{item.sha256}.tmp-{os.getpid()}-{threading.get_ident()}"
            temp_path.write_bytes(item.data)
            os.replace(temp_path, final_path)
    return StoredImage(
        candidate=item.candidate,
        local_path=final_path,
        mime_type=item.mime_type,
        size_bytes=item.size_bytes,
        sha256=item.sha256,
        used_thumbnail=item.used_thumbnail,
    )


def download_and_store_images(
    client: httpx.Client,
    cache_dir: Path,
    query: str,
    candidates: List[ImageCandidate],
    count: int,
    max_bytes: int,
    timeout: float,
) -> List[StoredImage]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    probe_limit = image_download_probe_limit(count)
    probe = list(enumerate(candidates))[:probe_limit]
    completed: List[tuple] = []
    workers = min(4, max(1, probe_limit))
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {
            executor.submit(
                download_candidate, client, candidate, max_bytes, timeout
            ): index
            for index, candidate in probe
        }
        for future, index in futures.items():
            try:
                item = future.result()
            except Exception:
                continue
            if item is not None:
                completed.append((index, item))
    downloaded = dedupe_downloaded(completed)
    if not downloaded:
        raise ValueError("image search found candidates, but no image could be downloaded")
    selected = select_images(query, downloaded, count)
    return [publish_image(cache_dir, item) for item in selected]


def extension_for_mime(mime_type: str) -> str:
    return {
        "image/png": ".png",
        "image/gif": ".gif",
        "image/webp": ".webp",
        "image/bmp": ".bmp",
    }.get(mime_type, ".jpg")
