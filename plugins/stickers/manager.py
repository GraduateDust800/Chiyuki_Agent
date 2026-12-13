"""Sticker manager: permanent recognition + review + optional vision description.

Flow for an inbound 表情包 (mirrors MaiBot's emoji system in spirit):

1. **Recognise** — hash the bytes and look it up. A previously seen sticker is
   recognised instantly and its ``times_seen`` is bumped; no model call needed.
2. **Describe** — a new sticker is run through the vision model once to build a
   description + emotion tags, which are stored *permanently* by content hash.
3. **Review** — the vision model audits the sticker (公序良俗 / 非截图 / 文字量).
   Only approved stickers are "据为己有" (``kept``); the rest keep their memory
   but their image bytes are dropped.
4. **Replace** — when the sendable library is full, the model decides whether to
   unregister an old sticker for the newcomer (MaiBot's ``emoji_replace``).
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("stickers")

import json
import queue
import random
import re
import threading
from typing import Any, Dict, List, Optional, Tuple

from . import store
from src.logger import get_logger

log = get_logger("stickers")

_TAG_SPLIT = re.compile(r"[,，、;；|]+")
_FENCE = re.compile(r"^```[a-zA-Z0-9_+-]*\s*|\s*```$")
_EVICT_RE = re.compile(r"(?:取消收藏|取消注册|删除)编号\s*(\d+)|(?:unregister|remove|delete)\s+number\s*(\d+)", re.IGNORECASE)


def _as_emotions(value: Any) -> List[str]:
    if isinstance(value, str):
        return [t.strip() for t in _TAG_SPLIT.split(value) if t.strip()]
    if isinstance(value, (list, tuple)):
        result: List[str] = []
        for item in value:
            if isinstance(item, dict):
                item = item.get("name") or item.get("label") or ""
            text = str(item).strip()
            if text:
                result.append(text)
        return result
    return []


def _extract_json(text: str) -> Optional[Dict[str, Any]]:
    candidate = _FENCE.sub("", text.strip()).strip()
    if not candidate:
        return None
    start, end = candidate.find("{"), candidate.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(candidate[start:end + 1])
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _parse_description(text: str) -> Tuple[str, List[str]]:
    """Parse the vision model reply into ``(description, emotions)``."""
    text = (text or "").strip()
    if not text:
        return "", []

    data = _extract_json(text)
    if data is not None:
        description = str(
            data.get("description") or data.get("desc")
            or data.get("caption") or ""
        ).strip()
        emotions = _as_emotions(
            data.get("emotions") or data.get("tags")
            or data.get("emotion") or []
        )
        if not description and not emotions:
            return text, []
        return description, emotions[:6]

    if "|" in text:
        desc, _, tags = text.partition("|")
        return desc.strip(), _as_emotions(tags)[:6]
    return text, []


def _as_bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value or "").strip().lower()
    if text in ("true", "yes", "y", "1", "是", "通过", "keep", "approve", "approved"):
        return True
    if text in ("false", "no", "n", "0", "否", "不通过", "reject", "rejected"):
        return False
    return None


def _parse_keep(text: str) -> bool:
    """Decide whether a review reply approves keeping the sticker.

    Accepts JSON (``{"keep": true, ...}``) first, then falls back to keyword
    matching. Ambiguous replies default to ``True`` (keep).
    """
    data = _extract_json(text)
    if data is not None:
        for key in ("keep", "ok", "pass", "approved", "accept", "suitable"):
            if key in data:
                parsed = _as_bool(data.get(key))
                if parsed is not None:
                    return parsed
    stripped = (text or "").strip()
    if not stripped:
        return True
    low = stripped.lower()
    # Reply keywords, matched against what the model/user wrote: they must not
    # follow the UI language (hence ``# i18n: keep``).
    if (any(k in stripped for k in ("不通过", "不符合", "不收藏", "不保留", "拒绝"))  # i18n: keep
            or any(k in low for k in ("reject", "not keep", "do not keep"))):
        return False
    if stripped.startswith("否") or "否" == stripped[:1]:
        return False
    if (any(k in stripped for k in ("通过", "可以收藏", "保留", "收藏"))  # i18n: keep
            or any(k in low for k in ("keep", "approve", "yes"))):
        return True
    if stripped.startswith("是"):
        return True
    return True


class StickerManager:
    def __init__(self, cfg: Dict[str, Any], vision: Any = None):
        self._cfg = cfg
        self._vision = vision
        self._queue: "queue.Queue" = queue.Queue()
        self._stop = threading.Event()
        self._worker = threading.Thread(target=self._run, name="sticker-worker", daemon=True)
        self._worker.start()

    def set_vision(self, vision: Any) -> None:
        self._vision = vision

    def reload(self, cfg: Dict[str, Any]) -> None:
        self._cfg = cfg

    # ------------------------------------------------------------------ ingest

    def on_media(self, media: Optional[Dict[str, Any]]) -> None:
        """Hook callback for ``qq:media``. Never blocks: just enqueues."""
        if not isinstance(media, dict):
            return
        if not (self._cfg.get("auto_steal") or {}).get("enabled", True):
            return
        source = str(media.get("chat_key") or media.get("platform") or "qq")
        for ref in media.get("emojis") or []:
            if ref:
                self._queue.put((str(ref), source))

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                item = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                break
            ref, source = item
            try:
                self.steal(ref, source=source, describe=True, auto=True)
            except Exception:
                pass

    def shutdown(self) -> None:
        self._stop.set()
        self._queue.put(None)

    # ------------------------------------------------------------------ steal

    def steal(self, ref: str, *, source: str = "", name: str = "",
              describe: bool = True, auto: bool = False) -> Dict[str, Any]:
        """Ingest one sticker reference.

        ``auto=True`` runs the review gate: only approved stickers are kept.
        ``auto=False`` is an explicit claim (tool / manual upload) and always
        keeps the sticker (capacity permitting).
        """
        cfg = self._cfg.get("auto_steal", {}) or {}
        max_bytes = int(cfg.get("max_bytes", 0) or 0)
        allowed = cfg.get("allowed_ext")
        max_items = int(cfg.get("max_items", 0) or 0)
        log.debug(_i18n_t("stickers_94ffdb8221", "采集表情 ref=%s source=%s auto=%s"), str(ref)[:200], source, auto)
        data, fetched_name = store.fetch_ref(ref, max_bytes=max_bytes)
        log.debug(_i18n_t("stickers_594c265107", "表情下载完成 name=%r bytes=%d"), fetched_name, len(data))

        # Auto path: store as memory-only first, decide later. Manual path:
        # request the keep flag up-front (store enforces capacity itself).
        record, status = store.add_bytes(
            data,
            name=name or fetched_name,
            source=source,
            allowed_ext=allowed,
            max_items=0 if auto else max_items,
            max_bytes=max_bytes,
            keep=not auto,
        )
        if record is None:
            log.debug(_i18n_t("stickers_744ea10a83", "表情入库被拒绝: %s"), status)
            return {"status": status, "record": None}
        log.debug(_i18n_t("stickers_a335fcb190", "表情入库状态=%s id=%s kept=%s"), status, record.get("id"), record.get("kept"))

        # Explicit claim (tool / manual): always keep, whatever the review says.
        if not auto and status == "duplicate":
            store.ensure_file(record, data)
            store.set_kept(record["id"], True)
            record = store.get(record["id"]) or record
            return {"status": status, "record": record, "kept": True}

        # Auto path: a sticker we already keep, banned, or already judged is
        # recognised immediately and needs no model call.
        if auto and (record.get("banned") or record.get("kept") or record.get("reviewed")):
            return {"status": status, "record": record,
                    "kept": bool(record.get("kept") and not record.get("banned"))}

        # Known-but-undecided sticker may have lost its bytes when it was
        # forgotten; restore them so it can be reviewed / kept again.
        if store.local_path(record) is None:
            store.ensure_file(record, data)

        # New sticker (or known-but-undecided): build a permanent description
        # (recognition memory) if we do not already have one.
        if describe and self._should_describe() and not record.get("description"):
            self._describe(record)
            record = store.get(record["id"]) or record

        if not auto:
            store.set_kept(record["id"], True)
            record = store.get(record["id"]) or record
            return {"status": status, "record": record, "kept": True}

        keep, reason = self._review(record)
        store.update(record["id"], reviewed=True, review_reason=reason)
        if not keep:
            self._forget(record["id"])
            record = store.get(record["id"]) or record
            return {"status": "recognized", "record": record, "kept": False, "reason": reason}

        if self._at_capacity(max_items):
            if not self._evict_for(record, max_items):
                self._forget(record["id"])
                record = store.get(record["id"]) or record
                return {"status": "recognized", "record": record, "kept": False,
                        "reason": _i18n_t("stickers_15c74512e3", "库已满且未腾出名额")}
        store.set_kept(record["id"], True)
        record = store.get(record["id"]) or record
        return {"status": "added", "record": record, "kept": True, "reason": reason}

    def recognize(self, ref: str, *, describe: bool = True) -> Dict[str, Any]:
        """Look up (or build) the permanent memory for an image reference."""
        try:
            data, _ = store.fetch_ref(ref, max_bytes=int((self._cfg.get("auto_steal") or {}).get("max_bytes", 0) or 0))
        except Exception as exc:
            return {"known": False, "error": str(exc)}
        digest = store.sha1_id(data)
        record = store.get_by_hash(digest)
        if record is not None:
            store.mark_seen(record["id"])
            record = store.get(record["id"]) or record
            return {"known": True, "record": record, "kept": bool(record.get("kept"))}
        # Unknown: describe it so the bot "recognises" it going forward.
        if describe and self._should_describe():
            added = store.add_bytes(data, source="recognize", keep=False)
            new_record = added[0]
            if new_record is not None:
                self._describe(new_record)
                # Recognition-only: keep the memory, drop the bytes.
                store.forget(new_record["id"], remove_file=True)
                new_record = store.get(new_record["id"]) or new_record
                return {"known": False, "record": new_record, "kept": False}
        return {"known": False, "record": None, "kept": False}

    # ------------------------------------------------------------------ review

    def _review(self, record: Dict[str, Any]) -> Tuple[bool, str]:
        cfg = (self._cfg.get("auto_steal", {}) or {}).get("review", {}) or {}
        if not cfg.get("enabled", True):
            return True, _i18n_t("stickers_76e11aa12b", "审核已关闭")
        if self._vision is None:
            keep = bool(cfg.get("keep_when_no_vision", True))
            return keep, _i18n_t("stickers_191ca7f9eb", "无视觉模型，按配置处理")
        path = store.local_path(record)
        if path is None:
            return bool(cfg.get("keep_when_no_vision", True)), _i18n_t("stickers_c3b3e10ca0", "文件缺失")
        prompt = str(cfg.get("prompt") or "").strip()
        if not prompt:
            return True, ""
        try:
            text = self._vision.describe(str(path), prompt)
        except TypeError:
            text = self._vision.describe(str(path))
        except Exception:
            text = ""
        keep = _parse_keep(text)
        reason = " ".join((text or "").split())[:200]
        log.debug(_i18n_t("stickers_f2633374b9", "表情审核 id=%s keep=%s raw=%r"), record.get("id"), keep, reason)
        return keep, reason

    # ----------------------------------------------------------------- capacity

    def _at_capacity(self, max_items: int) -> bool:
        return bool(max_items) and store.count_kept() >= max_items

    def _evict_for(self, new_record: Dict[str, Any], max_items: int) -> bool:
        cfg = (self._cfg.get("auto_steal", {}) or {}).get("replace", {}) or {}
        if not cfg.get("enabled", True):
            return False
        kept = store.list_kept()
        if not kept:
            return True  # nothing to evict; the store itself is under capacity
        # Sample candidates, biased toward rarely-used stickers.
        limit = int(cfg.get("prompt_max", 20) or 20)
        weights = [1.0 / (int(e.get("use_count", 0)) + 1) for e in kept]
        if len(kept) > limit:
            candidates = random.choices(kept, weights=weights, k=limit)
        else:
            candidates = list(kept)
        lines = []
        for i, emoji in enumerate(candidates, start=1):
            desc = str(emoji.get("description") or emoji.get("name") or _i18n_t("stickers_2070d97c0d", "无描述")).strip()
            lines.append(_i18n_t("stickers_214b9e2690", "{0}. 描述: {1}（已发送 {2} 次）", (i), (desc), (int(emoji.get('use_count', 0)))))
        nickname = str(cfg.get("nickname") or _i18n_t("stickers_df3f9d38d7", "机器人"))
        template = str(cfg.get("prompt") or "").strip()
        if not template:
            return False
        prompt = (template
                  .replace("{nickname}", nickname)
                  .replace("{count}", str(store.count_kept()))
                  .replace("{max}", str(max_items))
                  .replace("{description}", str(new_record.get("description") or _i18n_t("stickers_2070d97c0d", "无描述")))
                  .replace("{emoji_list}", "\n".join(lines)))
        if self._vision is None:
            return False
        try:
            answer = self._vision.complete(prompt, max_tokens=64)
        except Exception:
            return False
        if not answer:
            return False
        decision = " ".join(answer.split())
        if (any(k in decision for k in ("不取消", "不收藏", "不删除", "保留"))  # i18n: keep
                or "do not" in decision.lower()):
            return False
        match = _EVICT_RE.search(decision)
        if not match:
            return False
        number = next((g for g in match.groups() if g), None)
        if number is None:
            return False
        index = int(number) - 1
        if 0 <= index < len(candidates):
            store.forget(candidates[index]["id"])
            return True
        return False

    # ----------------------------------------------------------------- describe

    def _should_describe(self) -> bool:
        return bool(self._vision) and bool((self._cfg.get("vision") or {}).get("enabled", True))

    def _describe(self, record: Dict[str, Any]) -> None:
        path = store.local_path(record)
        if path is None or self._vision is None:
            return
        prompt = str((self._cfg.get("vision") or {}).get("prompt") or "")
        try:
            text = self._vision.describe(str(path), prompt) if prompt else self._vision.describe(str(path))
        except TypeError:
            text = self._vision.describe(str(path))
        except Exception:
            text = ""
        desc, emotions = _parse_description(text)
        log.debug(_i18n_t("stickers_5d7c918168", "表情描述 id=%s desc=%r emotions=%s"),
                  record.get("id"), desc, emotions)
        if desc or emotions:
            store.update(record["id"], description=desc, emotions=emotions)

    def _forget(self, item_id: str) -> None:
        cfg = (self._cfg.get("auto_steal", {}) or {}).get("review", {}) or {}
        # Rejected stickers normally keep their recognition memory (description)
        # but drop the image bytes; that can be turned off.
        if cfg.get("remember_rejected", True):
            store.forget(item_id, remove_file=True)
        else:
            store.delete(item_id)
