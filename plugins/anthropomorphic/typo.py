"""Chinese typo injection for a more human chat style.

Adapted from MaiBot's ``src/chat/utils/typo_generator.py``. The original builds
a large pinyin index and substitutes homophones / tone variants weighted by
character frequency. This port keeps that behaviour but:

* only substitutes single characters (no whole-word substitution),
* caps the number of typos per reply,
* protects code, URLs and CQ/XML annotations,
* works without ``pypinyin`` by falling back to a small curated table.

Install ``pypinyin`` in the environment for the richer homophone set.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("anthropomorphic")

import json
import math
import os
import random
import re
import threading
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from src.logger import get_logger

from .config import DATA_DIR

log = get_logger("anthropomorphic.typo")

try:  # optional dependency
    from pypinyin import Style, pinyin
except Exception:  # pragma: no cover - optional
    Style = None  # type: ignore[assignment]
    pinyin = None  # type: ignore[assignment]

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_PROTECTED_RE = re.compile(
    r"(```.*?```|`[^`\n]*`|https?://\S+|www\.\S+|\[CQ:[^\]]*\]|\[[^\]]{0,48}\]"
    r"|【[^】]{0,48}】|@[^\s，。,.!?！？]{1,32}|<[^>]{0,80}>)",
    re.DOTALL,
)
_FENCED_CODE_RE = re.compile(r"```|~~~")

# Small fallback table used when pypinyin is unavailable. Kept intentionally
# conservative: these are common, low-risk confusions in casual Chinese chat.
_CONFUSIONS: Dict[str, Tuple[str, ...]] = {
    "的": ("得", "地"),
    "得": ("的", "地"),
    "地": ("的", "得"),
    "在": ("再",),
    "再": ("在",),
    "做": ("作", "坐"),
    "作": ("做",),
    "他": ("她", "它"),
    "她": ("他",),
    "它": ("他",),
    "那": ("哪",),
    "哪": ("那",),
    "吗": ("嘛", "麻"),
    "嘛": ("吗",),
    "已": ("以",),
    "以": ("已",),
    "因": ("应",),
    "应": ("因",),
    "话": ("画",),
    "画": ("话",),
    "象": ("像",),
    "像": ("象",),
    "只": ("支",),
    "支": ("只",),
    "带": ("戴",),
    "戴": ("带",),
    "度": ("渡",),
    "渡": ("度",),
    "帐": ("账",),
    "账": ("帐",),
    "烦": ("繁",),
    "繁": ("烦",),
    "查": ("察",),
    "察": ("查",),
    "成": ("承",),
    "承": ("成",),
    "分": ("份",),
    "份": ("分",),
    "须": ("需",),
    "需": ("须",),
    "即": ("既",),
    "既": ("即",),
    "备": ("倍",),
    "倍": ("备",),
    "毕": ("必",),
    "必": ("毕",),
    "由": ("尤",),
    "尤": ("由",),
    "至": ("致",),
    "致": ("至",),
}


def _is_cjk(char: str) -> bool:
    return bool(char) and bool(_CJK_RE.match(char))


class ChineseTypoGenerator:
    def __init__(self, cfg: Optional[Dict[str, object]] = None):
        cfg = cfg or {}
        self.error_rate = max(0.0, min(1.0, float(cfg.get("error_rate", 0.01) or 0.0)))
        self.tone_error_rate = max(0.0, min(1.0, float(cfg.get("tone_error_rate", 0.1) or 0.0)))
        self.min_freq = max(0.0, float(cfg.get("min_freq", 9) or 9))
        self.max_freq_diff = max(1.0, float(cfg.get("max_freq_diff", 200) or 200))
        self.max_typos = max(0, int(cfg.get("max_typos", 2) or 2))
        self.max_chars = max(0, int(cfg.get("max_chars", 180) or 180))
        self.skip_code = bool(cfg.get("skip_code", True))
        self.correction_probability = max(
            0.0, min(1.0, float(cfg.get("correction_probability", 0.5) or 0.0))
        )
        self._lock = threading.RLock()
        self._rng = random.Random()
        self._loaded = False
        self._char_freq: Dict[str, float] = {}
        self._pinyin_dict: Dict[str, List[str]] = {}
        self._base_pinyin_map: Dict[str, List[str]] = {}

    # ------------------------------------------------------------- lazy data

    @staticmethod
    def _cache_path() -> Path:
        return DATA_DIR / "char_frequency.json"

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        with self._lock:
            if self._loaded:
                return
            self._char_freq = self._load_char_frequency()
            self._build_pinyin_index()
            self._loaded = True

    def _load_char_frequency(self) -> Dict[str, float]:
        path = self._cache_path()
        try:
            if path.exists():
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return {str(k): float(v) for k, v in data.items()}
        except Exception as exc:
            log.debug(_i18n_t("anthropomorphic_cab7624a2b", "读取字频缓存失败: %s"), exc)

        frequencies: Dict[str, int] = defaultdict(int)
        try:
            import jieba

            dict_path = os.path.join(os.path.dirname(jieba.__file__), "dict.txt")
            with open(dict_path, "r", encoding="utf-8") as fh:
                for line in fh:
                    parts = line.strip().split()
                    if len(parts) < 2:
                        continue
                    word, freq = parts[0], parts[1]
                    try:
                        value = int(freq)
                    except ValueError:
                        continue
                    for char in word:
                        if _is_cjk(char):
                            frequencies[char] += value
        except Exception as exc:
            log.debug(_i18n_t("anthropomorphic_b14d77c72a", "构建字频失败（将只用内置混淆表）: %s"), exc)

        if frequencies:
            maximum = max(frequencies.values()) or 1
            normalized = {
                char: round(value / maximum * 1000.0, 4)
                for char, value in frequencies.items()
            }
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(
                    json.dumps(normalized, ensure_ascii=False),
                    encoding="utf-8",
                )
            except Exception as exc:
                log.debug(_i18n_t("anthropomorphic_3662fee3bb", "写入字频缓存失败: %s"), exc)
            return normalized
        return {}

    def _build_pinyin_index(self) -> None:
        if pinyin is None or Style is None:
            log.debug(_i18n_t("anthropomorphic_f4d6d4e666", "未安装 pypinyin，错别字使用内置混淆表"))
            return
        candidates = [
            char for char, freq in self._char_freq.items()
            if _is_cjk(char) and freq >= self.min_freq
        ]
        if not candidates:
            candidates = [chr(i) for i in range(0x4E00, 0x9FFF)]
        index: Dict[str, List[str]] = defaultdict(list)
        base_map: Dict[str, List[str]] = defaultdict(list)
        for char in candidates:
            try:
                py = pinyin(char, style=Style.TONE3, heteronym=False, errors="ignore")[0][0]
            except Exception:
                continue
            if not py:
                continue
            index[py].append(char)
            base = py[:-1] if py[-1:].isdigit() else py
            base_map[base].append(py)
        self._pinyin_dict = dict(index)
        self._base_pinyin_map = {base: sorted(set(values)) for base, values in base_map.items()}

    # -------------------------------------------------------------- selection

    @staticmethod
    def _base(py: str) -> str:
        return py[:-1] if py and py[-1:].isdigit() else py

    def _frequency(self, char: str) -> float:
        return float(self._char_freq.get(char, 0.0))

    def _replacement_probability(self, original: str, candidate: str) -> float:
        original_freq = self._frequency(original)
        candidate_freq = self._frequency(candidate)
        if candidate_freq > original_freq:
            return 1.0
        diff = original_freq - candidate_freq
        if diff > self.max_freq_diff:
            return 0.0
        return math.exp(-3.0 * diff / self.max_freq_diff)

    def _pick_homophone(self, char: str, py: str) -> Optional[str]:
        candidates: List[str] = []
        if self._pinyin_dict:
            if self._rng.random() < self.tone_error_rate:
                base = self._base(py)
                for other_py in self._base_pinyin_map.get(base, []):
                    if other_py != py:
                        candidates.extend(self._pinyin_dict.get(other_py, []))
            candidates.extend(self._pinyin_dict.get(py, []))

        candidates = [
            c for c in candidates
            if c != char and self._frequency(c) >= self.min_freq
        ]
        if not candidates:
            candidates = list(_CONFUSIONS.get(char, ()))

        if not candidates:
            return None

        weighted: List[Tuple[str, float]] = []
        for candidate in candidates:
            probability = self._replacement_probability(char, candidate)
            if probability > 0:
                weighted.append((candidate, probability))
        if not weighted:
            return None
        total = sum(weight for _, weight in weighted)
        if total <= 0:
            return None
        threshold = self._rng.random() * total
        running = 0.0
        for candidate, weight in weighted:
            running += weight
            if running >= threshold:
                return candidate
        return weighted[-1][0]

    # --------------------------------------------------------------- process

    @staticmethod
    def _char_pinyin(char: str) -> Optional[str]:
        if pinyin is None or Style is None:
            return None
        try:
            return pinyin(char, style=Style.TONE3, heteronym=False, errors="ignore")[0][0]
        except Exception:
            return None

    def _process_plain(self, text: str, budget: int) -> Tuple[str, Optional[str], int]:
        result: List[str] = []
        correction: Optional[str] = None
        typos = 0
        for char in text:
            if typos >= budget or not _is_cjk(char) or self._rng.random() >= self.error_rate:
                result.append(char)
                continue
            py = self._char_pinyin(char)
            replacement = None
            if py:
                replacement = self._pick_homophone(char, py)
            elif char in _CONFUSIONS:
                replacement = self._rng.choice(_CONFUSIONS[char])
            if not replacement:
                result.append(char)
                continue
            result.append(replacement)
            typos += 1
            if correction is None and self._rng.random() < self.correction_probability:
                correction = char
        return "".join(result), correction, typos

    def create_typo_sentence(self, text: str) -> Tuple[str, Optional[str]]:
        """Return ``(possibly_typoed_text, correction_or_None)``."""
        text = str(text or "")
        if not text or not self.error_rate or self.max_typos <= 0:
            return text, None
        if self.max_chars and len(text) > self.max_chars:
            return text, None
        if self.skip_code and _FENCED_CODE_RE.search(text):
            return text, None
        if not _CJK_RE.search(text):
            return text, None

        self._ensure_loaded()
        with self._lock:
            result: List[str] = []
            correction: Optional[str] = None
            typos = 0
            cursor = 0
            for match in _PROTECTED_RE.finditer(text):
                if match.start() > cursor:
                    chunk, found, used = self._process_plain(
                        text[cursor:match.start()], self.max_typos - typos
                    )
                    result.append(chunk)
                    typos += used
                    correction = correction or found
                result.append(match.group(0))
                cursor = match.end()
            if cursor < len(text):
                chunk, found, used = self._process_plain(
                    text[cursor:], self.max_typos - typos
                )
                result.append(chunk)
                typos += used
                correction = correction or found
        processed = "".join(result)
        if typos == 0:
            return text, None
        return processed, correction


def build_typo_generator(cfg: Dict[str, object]) -> ChineseTypoGenerator:
    return ChineseTypoGenerator(cfg)
