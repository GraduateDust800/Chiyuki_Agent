"""Language helpers and translation prompts for the ``galgame`` plugin.

Two languages are supported — Simplified Chinese (``zh``) and Japanese
(``ja``):

* the **interface/text language** decides what the player reads (built-in
  scripts are translated on demand, AI continuations are written in it);
* the **voice language** decides what TTS speaks. When the line on screen is
  not in the voice language, it is *translated* (never rewritten) by the
  galgame text model, with the character's persona in the prompt so pronouns,
  forms of address and speech style fit the role.

Translations are cached on disk by ``target language + character setting +
source text`` so replaying a line (or reloading a save) never pays for the
same LLM call twice.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("galgame")

import hashlib
import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.logger import get_logger

from .config import DATA_DIR, SUPPORTED_LANGUAGES, normalise_language

log = get_logger("galgame")

#: Human readable names used inside prompts.
LANGUAGE_NAMES = {"zh": _i18n_t("galgame_93659150d0", "简体中文"), "ja": _i18n_t("galgame_e78c4299cb", "日语（日本語）")}
#: Short labels for status payloads.
LANGUAGE_LABELS = {"zh": _i18n_t("galgame_7be2d2d20c", "中文"), "ja": _i18n_t("galgame_c12140a0ff", "日本語")}

_KANA_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]")
_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")
_FENCE_RE = re.compile(r"^```(?:json|text)?\s*|\s*```$", re.IGNORECASE)
_PREFIX_RE = re.compile(
    r"^(?:译文|翻译|日文|中文|Japanese|Chinese|Translation)\s*[:：]\s*",
    re.IGNORECASE,
)
_QUOTES = "\"'“”‘’「」『』《》"
_MAX_TEXT = 600
_TRANSLATION_KEYS = ("translation", "text", "译文", "translated")  # i18n: keep

TRANSLATIONS_PATH = DATA_DIR / "translations.json"
_CACHE_LIMIT = 4000
_CACHE_LOCK = threading.RLock()
_CACHE: Optional[Dict[str, Any]] = None


def language_name(value: Any, default: str = "zh") -> str:
    return LANGUAGE_NAMES[normalise_language(value, default)]


def language_label(value: Any, default: str = "zh") -> str:
    return LANGUAGE_LABELS[normalise_language(value, default)]


def detect_language(text: Any) -> str:
    """Guess the language of a line: ``ja``, ``zh`` or ``""`` (unknown).

    Presence of kana is the cheap, reliable marker for Japanese; Japanese text
    without kana (very short lines / names) is indistinguishable from Chinese
    and is treated as Chinese, which only means a name may be sent through the
    translator harmlessly.
    """
    body = str(text or "")
    if _KANA_RE.search(body):
        return "ja"
    if _CJK_RE.search(body):
        return "zh"
    return ""


def needs_translation(text: Any, target: Any) -> bool:
    """True when ``text`` is in a language other than ``target``."""
    body = str(text or "").strip()
    target_lang = normalise_language(target, "ja")
    if not body:
        return False
    source = detect_language(body)
    if not source:
        return False
    return source != target_lang


def language_instruction(value: Any, default: str = "zh") -> str:
    """One-line instruction telling the story model which language to write."""
    lang = normalise_language(value, default)
    if lang == "ja":
        return (_i18n_t("galgame_dbf1b5dbe3", "语言要求：所有对白、旁白、选项与提示文字必须使用自然的日语（日本語），"
                "JSON 的键名与枚举值（如 emotion、music）保持英文不变。"))
    return _i18n_t("galgame_42c95848c3", "语言要求：所有对白、旁白、选项与提示文字必须使用简体中文。")


def _character_identity(character: Optional[Dict[str, Any]]) -> str:
    char = character or {}
    parts = [str(char.get(key) or "").strip()
             for key in ("name", "display_name", "address_user", "persona",
                         "tagline", "voice")]
    return "|".join(parts)


def translation_key(text: Any, target: Any, character: Optional[Dict[str, Any]] = None) -> str:
    raw = f"v1|{normalise_language(target, 'ja')}|{_character_identity(character)}|{str(text or '').strip()}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]


def _load_cache() -> Dict[str, Any]:
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    try:
        if TRANSLATIONS_PATH.is_file():
            data = json.loads(TRANSLATIONS_PATH.read_text(encoding="utf-8"))
            _CACHE = data if isinstance(data, dict) else {}
        else:
            _CACHE = {}
    except Exception:
        _CACHE = {}
    return _CACHE


def cache_get(key: str) -> str:
    with _CACHE_LOCK:
        entry = _load_cache().get(str(key))
    if isinstance(entry, dict):
        return str(entry.get("text") or "")
    return str(entry or "")


def cache_put_many(mapping: Dict[str, str]) -> None:
    """Persist several translations at once (one disk write)."""
    clean = {str(key): {"text": str(value), "at": int(time.time())}
             for key, value in (mapping or {}).items()
             if str(key) and str(value).strip()}
    if not clean:
        return
    with _CACHE_LOCK:
        data = _load_cache()
        data.update(clean)
        if len(data) > _CACHE_LIMIT:
            # Oldest entries by timestamp, falling back to insertion order.
            ordered = sorted(
                data.items(),
                key=lambda item: (item[1] or {}).get("at", 0)
                if isinstance(item[1], dict) else 0,
            )
            for key, _ in ordered[: len(data) - _CACHE_LIMIT]:
                data.pop(key, None)
        try:
            TRANSLATIONS_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = TRANSLATIONS_PATH.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(TRANSLATIONS_PATH)
        except Exception as exc:
            log.warning("写入翻译缓存失败: %s", exc)  # i18n: keep


def cache_put(key: str, value: str) -> None:
    cache_put_many({key: value})


def clear_cache() -> None:
    """Forget every cached translation (used by tests / a manual reset)."""
    global _CACHE
    with _CACHE_LOCK:
        _CACHE = {}
        try:
            if TRANSLATIONS_PATH.is_file():
                TRANSLATIONS_PATH.unlink()
        except OSError:
            pass


def parse_translation(raw: Any) -> str:
    """Clean a model reply down to the translated line itself."""
    body = str(raw or "").strip()
    if not body:
        return ""
    body = _FENCE_RE.sub("", body).strip()
    # A model that answered with JSON despite plain-text instructions.
    if body.startswith("{"):
        try:
            data = json.loads(body)
            if isinstance(data, dict):
                for key in _TRANSLATION_KEYS:
                    value = data.get(key)
                    if isinstance(value, str) and value.strip():
                        body = value.strip()
                        break
        except Exception:
            pass
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    text = " ".join(lines) if len(lines) <= 2 else lines[0]
    text = _PREFIX_RE.sub("", text).strip()
    text = _ZERO_WIDTH_RE.sub("", text).strip()
    if len(text) >= 2 and text[0] in _QUOTES and text[-1] in _QUOTES:
        text = text[1:-1].strip()
    # Never leave markdown markers in a TTS script.
    text = text.replace("**", "").replace("`", "").strip()
    return text[:_MAX_TEXT].strip()


def _persona_block(character: Optional[Dict[str, Any]]) -> str:
    char = character or {}
    persona = str(char.get("persona") or "").strip()
    name = str(char.get("name") or _i18n_t("galgame_31dcdc964f", "千雪")).strip()
    display = str(char.get("display_name") or name).strip()
    user = str(char.get("address_user") or "").strip()
    tagline = str(char.get("tagline") or "").strip()
    parts = [
        _i18n_t("galgame_bf7a48351a", "【角色设定】\n{0}", (persona or _i18n_t("galgame_fallback_persona", "（未提供额外设定，仅按角色名称与称呼来把握语气）"))),
        _i18n_t("galgame_b9856771d6", "【角色信息】名字：{0}；显示名：{1}", (name), (display))
        + (_i18n_t("galgame_aa491f9666", "；对玩家的称呼：{0}", (user)) if user else ""),
    ]
    if tagline:
        parts.append(_i18n_t("galgame_33690e4edc", "【角色简介】{0}", (tagline)))
    return "\n".join(parts)


def _translation_rules(target_lang: str) -> str:
    return (
        _i18n_t("galgame_826df369b5", "翻译要求：\n1. 只做翻译，不改写：忠实保留原意、信息量、语气与情绪；不扩写、不删减、不总结、不解释，也不添加原文没有的动作或心理描写。\n2. 使用{0}的自然口语，适合直接朗读；不要保留括号里的动作说明、说话人名字或旁白。\n3. 人称、称呼、敬称、口癖与说话风格要贴合角色设定（例如她如何称呼玩家、如何自称），让译文听起来就是这位角色在说话。\n4. 只输出译文本身，不要输出引号、原文、注释或任何额外文字。", (language_name(target_lang)))
    )


def build_translate_messages(text: Any, target: Any,
                             character: Optional[Dict[str, Any]] = None,
                             emotion: str = "", delivery: str = "") -> List[Dict[str, str]]:
    """Prompt for translating one line in character voice (no rewriting)."""
    body = str(text or "").strip()
    target_lang = normalise_language(target, "ja")
    source_lang = detect_language(body) or ""
    source_name = language_name(source_lang, "zh") if source_lang else _i18n_t("galgame_4d69dbdf62", "原文")
    system = (
        _i18n_t("galgame_606210438c", "你是视觉小说的台词翻译。你只负责把下面的台词翻译成{0}，不做任何改写或扩写。\n{1}\n【翻译方向】{2} → {3}\n{4}", (language_name(target_lang)), (_persona_block(character)), (source_name), (language_name(target_lang)), (_translation_rules(target_lang)))
    )
    user_lines = []
    if emotion and str(emotion).strip():
        user_lines.append(_i18n_t("galgame_dbfd7e2aa1", "当前情绪：{0}", (str(emotion).strip())))
    if delivery and str(delivery).strip():
        user_lines.append(_i18n_t("galgame_ca60c97ecb", "配音语气：{0}", (str(delivery).strip())))
    user_lines.append(_i18n_t("galgame_1358fe30d6", "原文：{0}", (body)))
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": "\n".join(user_lines)},
    ]


def build_batch_translate_messages(texts: List[str], target: Any,
                                   character: Optional[Dict[str, Any]] = None,
                                   emotion: str = "",
                                   delivery: str = "") -> List[Dict[str, str]]:
    """Prompt for translating several lines at once (order-preserving JSON)."""
    target_lang = normalise_language(target, "ja")
    system = (
        _i18n_t("galgame_3f6645e2c5", "你是视觉小说的台词翻译。下面有几条台词，请逐条翻译成{0}，只做翻译，不做任何改写或扩写。\n{1}\n【翻译方向】→ {2}\n{3}\n输出格式：只输出一个 JSON 对象，不要输出其他文字：\n{{\"translations\": [\"第 1 条译文\", \"第 2 条译文\"]}}\ntranslations 的长度必须与下面台词条数相同，顺序一一对应。", (language_name(target_lang)), (_persona_block(character)), (language_name(target_lang)), (_translation_rules(target_lang)))
    )
    numbered = "\n".join(f"{index + 1}. {str(text or '').strip()}"
                         for index, text in enumerate(texts or []))
    user_lines = []
    if emotion and str(emotion).strip():
        user_lines.append(_i18n_t("galgame_dbfd7e2aa1", "当前情绪：{0}", (str(emotion).strip())))
    if delivery and str(delivery).strip():
        user_lines.append(_i18n_t("galgame_ca60c97ecb", "配音语气：{0}", (str(delivery).strip())))
    user_lines.append(_i18n_t("galgame_4a413c1f36", "台词列表：\n{0}", (numbered)))
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": "\n".join(user_lines)},
    ]


def parse_batch_translation(raw: Any, expected: int) -> List[str]:
    """Parse ``{"translations": [...]}`` (or a bare JSON array) in order."""
    body = str(raw or "").strip()
    if not body:
        return []
    body = _FENCE_RE.sub("", body).strip()
    data: Any = None
    try:
        data = json.loads(body)
    except Exception:
        start = body.find("{")
        end = body.rfind("}")
        if start >= 0 and end > start:
            try:
                data = json.loads(body[start:end + 1])
            except Exception:
                data = None
        if data is None:
            start = body.find("[")
            end = body.rfind("]")
            if start >= 0 and end > start:
                try:
                    data = json.loads(body[start:end + 1])
                except Exception:
                    data = None
    items: Any = None
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        for key in ("translations", "items", "texts", "lines", "译文"):  # i18n: keep
            value = data.get(key)
            if isinstance(value, list):
                items = value
                break
    if not isinstance(items, list):
        return []
    result: List[str] = []
    for item in items[:expected]:
        if isinstance(item, dict):
            item = item.get("text") or item.get("translation") or item.get(_i18n_t("galgame_647e0016fb", "译文")) or ""
        result.append(parse_translation(item))
    return result if len(result) == expected and all(result) else []
