"""Shared data structures for the ``web_images`` plugin."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass
class ImageCandidate:
    """One search result before it has been downloaded."""

    title: str
    page_url: str
    image_url: str
    thumbnail_url: str
    source: str
    width: int = 0
    height: int = 0
    search_description: str = ""
    provider_rank: int = 0


@dataclass
class DownloadedImage:
    """A candidate whose bytes were fetched and validated, not yet published."""

    candidate: ImageCandidate
    data: bytes
    mime_type: str
    size_bytes: int
    sha256: str
    used_thumbnail: bool = False


@dataclass
class StoredImage:
    """A downloaded image published to its final path on disk."""

    candidate: ImageCandidate
    local_path: Path
    mime_type: str
    size_bytes: int
    sha256: str
    used_thumbnail: bool = False
