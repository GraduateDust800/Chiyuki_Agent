"""Cheap heuristic ranking and deduplication of image candidates.

Ported from Miyu's ``web_images/ranking.rs``. Only metadata is used (title,
URLs, resolution, provider rank); there is no visual review. Keeping the
scoring cheap matters because the model may ask for a dozen images and we
download a pool larger than the requested count.
"""
from __future__ import annotations

from typing import List

from .models import ImageCandidate, StoredImage

_GENERIC_TERMS = {
    "图片", "照片", "高清", "壁纸",
    "photo", "image", "images", "picture", "wallpaper", "hd", "4k",
}

_ACCESSORY_TERMS = {
    "手机壳", "保护壳", "保护套", "phone case", "模板", "素材", "贴膜",
}

_NOISY_TERMS = {
    "thumb", "thumbnail", "sprite", "placeholder", "banner", "advert", "favicon",
}


def is_cjk(ch: str) -> bool:
    code = ord(ch)
    return 0x3400 <= code <= 0x4DBF or 0x4E00 <= code <= 0x9FFF or 0xF900 <= code <= 0xFAFF


def _split_search_chunks(value: str) -> List[str]:
    """Split on whitespace / ASCII punctuation, keeping CJK runs together."""
    chunks: List[str] = []
    buffer: List[str] = []
    for ch in value:
        is_separator = ch.isspace() or (ord(ch) < 0x80 and not ch.isalnum())
        if is_separator:
            if buffer:
                chunks.append("".join(buffer))
                buffer = []
        else:
            buffer.append(ch)
    if buffer:
        chunks.append("".join(buffer))
    return chunks


def _cjk_chunks(value: str) -> List[str]:
    chunks: List[str] = []
    buffer: List[str] = []
    for ch in value:
        if is_cjk(ch):
            buffer.append(ch)
        elif buffer:
            chunks.append("".join(buffer))
            buffer = []
    if buffer:
        chunks.append("".join(buffer))
    return chunks


def image_query_terms(query: str) -> List[str]:
    terms: List[str] = []
    for term in _split_search_chunks(query):
        lowered = term.strip().lower()
        if len(lowered) >= 2 and lowered not in _GENERIC_TERMS:
            terms.append(lowered)
    for chunk in _cjk_chunks(query):
        if len(chunk) >= 4:
            for index in range(len(chunk) - 1):
                terms.append(chunk[index:index + 2])
    return sorted(set(terms))


def numeric_query_terms(query: str) -> List[str]:
    terms: List[str] = []
    buffer: List[str] = []
    for ch in query:
        if ch.isdigit():
            buffer.append(ch)
        elif buffer:
            terms.append("".join(buffer))
            buffer = []
    if buffer:
        terms.append("".join(buffer))
    return terms


def contains_token(metadata: str, token: str) -> bool:
    buffer: List[str] = []
    values: List[str] = []
    for ch in metadata:
        if ch.isdigit():
            buffer.append(ch)
        elif buffer:
            values.append("".join(buffer))
            buffer = []
    if buffer:
        values.append("".join(buffer))
    return token in values


def compact_search_text(value: str) -> str:
    return "".join(ch.lower() for ch in value if ch.isalnum() or is_cjk(ch))


def score_candidate(query: str, candidate: ImageCandidate) -> float:
    metadata = f"{candidate.title} {candidate.page_url} {candidate.image_url}".lower()
    terms = image_query_terms(query)
    title_matches = 0
    metadata_matches = 0
    for term in terms:
        if term in candidate.title.lower():
            title_matches += 1
        elif term in metadata:
            metadata_matches += 1
    denominator = float(max(len(terms), 1))
    score = title_matches / denominator * 48.0 + metadata_matches / denominator * 20.0

    compact_query = compact_search_text(query)
    compact_title = compact_search_text(candidate.title)
    if len(compact_query) >= 4 and compact_query in compact_title:
        score += 20.0

    for number in numeric_query_terms(query):
        if not contains_token(metadata, number):
            score -= 45.0

    if any(term in metadata for term in _ACCESSORY_TERMS) and not any(
        term in query for term in _ACCESSORY_TERMS
    ):
        score -= 55.0

    score += 28.0 / (1.0 + max(candidate.provider_rank - 1, 0) * 0.22)

    short = min(candidate.width, candidate.height)
    area = candidate.width * candidate.height
    if short >= 900:
        score += 16.0
    elif short >= 600:
        score += 13.0
    elif short >= 300:
        score += 9.0
    elif short >= 100:
        score += 2.0
    else:
        score -= 4.0
    if area >= 1_000_000:
        score += 4.0

    if any(term in metadata for term in _NOISY_TERMS):
        score -= 8.0
    if "avatar" in metadata and "头像" not in query and "avatar" not in query.lower():
        score -= 8.0
    return score


def rank_candidates(query: str, candidates: List[ImageCandidate]) -> None:
    candidates.sort(key=lambda item: score_candidate(query, item), reverse=True)


def dedupe_candidates(candidates: List[ImageCandidate]) -> List[ImageCandidate]:
    seen_images = set()
    seen_pages = set()
    deduped: List[ImageCandidate] = []
    for candidate in candidates:
        image_key = candidate.image_url.split("?", 1)[0].lower()
        page_key = "{}|{}".format(
            candidate.page_url.split("?", 1)[0].lower(),
            compact_search_text(candidate.title),
        )
        if image_key in seen_images or page_key in seen_pages:
            continue
        seen_images.add(image_key)
        seen_pages.add(page_key)
        deduped.append(candidate)
    return deduped


def image_candidate_pool_limit(count: int) -> int:
    return max(count, min(max(count * 4, count + 8), 30))


def image_download_probe_limit(count: int) -> int:
    return max(count, min(max(count * 4, count + 6), 16))


def select_images(query: str, downloaded: List[StoredImage], count: int) -> List[StoredImage]:
    downloaded.sort(
        key=lambda item: score_candidate(query, item.candidate), reverse=True
    )
    del downloaded[count:]
    return downloaded


def candidate_json(candidate: ImageCandidate) -> dict:
    return {
        "title": candidate.title,
        "page_url": candidate.page_url,
        "image_url": candidate.image_url,
        "thumbnail_url": candidate.thumbnail_url,
        "source": candidate.source,
        "provider_rank": candidate.provider_rank,
        "width": candidate.width,
        "height": candidate.height,
        "search_description": candidate.search_description,
    }


def stored_json(item: StoredImage) -> dict:
    return {
        "title": item.candidate.title,
        "page_url": item.candidate.page_url,
        "image_url": item.candidate.image_url,
        "thumbnail_url": item.candidate.thumbnail_url,
        "source": item.candidate.source,
        "local_path": str(item.local_path),
        "mime_type": item.mime_type,
        "width": item.candidate.width,
        "height": item.candidate.height,
        "size_bytes": item.size_bytes,
        "size_human": format_bytes(item.size_bytes),
        "sha256": item.sha256,
        "used_thumbnail": item.used_thumbnail,
        "search_description": item.candidate.search_description,
    }


def format_bytes(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024.0 or unit == "GB":
            if unit == "B":
                return f"{size} B"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} GB"
