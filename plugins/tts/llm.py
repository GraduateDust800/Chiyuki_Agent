"""Optional LLM rewrite: reply -> natural spoken script.

The spoken script is usually in another language than the reply (Japanese by
default), so a small chat model is asked to rewrite it.  With
``text.llm.segments`` enabled the model is additionally asked to return a JSON
array of *semantically* split parts, so each voice message covers whole
sentences instead of an arbitrary length cut.  With ``text.llm.direction``
enabled the parts are ``{"text", "direction"}`` objects instead: the model
also says *how* each part should be read, and that direction is handed to the
speech provider as its instruction.  Credentials fall back to the summary
model when the dedicated fields are left empty.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("tts")

import json
import re
from typing import Any, Dict, List, Optional

import requests

from src.logger import get_logger
from src.prompt_placeholders import build_context, render_prompt

from .text import Segment, direction_of, language_name, truncate

log = get_logger("tts")

_FENCE = re.compile(r"^\s*```[a-zA-Z]*\s*|\s*```\s*$")
_QUOTES = "\"'“”「」『』"


def _wants_thinking(llm_cfg: Dict[str, Any]) -> bool:
    """Whether the rewrite may think first (costs seconds before any voice)."""
    value = llm_cfg.get("thinking", False)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "enabled")
    return bool(value)


def _wants_direction(llm_cfg: Dict[str, Any]) -> bool:
    """Whether the rewrite should give every part an acting direction.

    On: the model answers ``[{"text": ..., "direction": ...}]`` instead of a
    plain string array (``text.llm.direction_prompt`` replaces
    ``segment_prompt``), and each part's direction is handed to the speech
    provider as its instruction.  Only meaningful with ``segments`` on.
    """
    value = llm_cfg.get("direction", False)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "enabled")
    return bool(value)


# A 400 that talks about ``thinking`` means the endpoint does not understand the
# field (OpenAI proper, several OpenAI-compatible gateways).  Retried once
# without it instead of failing the whole rewrite.
_REJECT_WORDS = ("unknown", "unrecognized", "unsupported", "not support",
                 "invalid", "unexpected", "extra", "not allowed", "additional")


def _thinking_rejected(status: Any, body: str, payload: Dict[str, Any]) -> bool:
    if "thinking" not in payload:
        return False
    try:
        if int(status) != 400:
            return False
    except (TypeError, ValueError):
        return False
    low = str(body or "").lower()
    return "thinking" in low and any(word in low for word in _REJECT_WORDS)


class RewriteError(RuntimeError):
    pass


def _model_field(app_config: Any, name: str, field: str) -> str:
    model = getattr(app_config, name, None) if app_config is not None else None
    return str(getattr(model, field, "") or "") if model is not None else ""


def _credentials(llm_cfg: Dict[str, Any], app_config: Any) -> tuple:
    base_url = str(llm_cfg.get("base_url") or "").strip() \
        or _model_field(app_config, "summary_model", "base_url")
    api_key = str(llm_cfg.get("api_key") or "").strip() \
        or _model_field(app_config, "summary_model", "api_key")
    model = str(llm_cfg.get("model") or "").strip() \
        or _model_field(app_config, "summary_model", "model")
    if not base_url or not model:
        raise RewriteError(_i18n_t("tts_cb8785f9c8", "没有可用的改写模型（请填写 text.llm 或配置摘要模型）"))
    return base_url, api_key, model


def rewrite(config: Dict[str, Any], text: str, app_config: Any = None,
            persona: Any = None) -> str:
    """Turn ``text`` into a spoken script. Raises :class:`RewriteError`."""
    return "".join(rewrite_segments(config, text, app_config, persona=persona))


def _persona_enabled(llm_cfg: Dict[str, Any]) -> bool:
    value = llm_cfg.get("include_persona", True)
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "no", "off", "disabled")
    return bool(value)


def _prepare(config: Dict[str, Any], text: str, app_config: Any = None,
             persona: Any = None) -> Dict[str, Any]:
    """Build the request both the blocking and the streaming path send."""
    text_cfg = (config.get("text") or {}) if isinstance(config, dict) else {}
    llm_cfg = text_cfg.get("llm") or {}
    base_url, api_key, model = _credentials(llm_cfg, app_config)

    language = language_name(str(text_cfg.get("target_language") or "ja"))
    max_chars = int(llm_cfg.get("max_chars") or 0)
    want_segments = bool(llm_cfg.get("segments", True))
    want_direction = want_segments and _wants_direction(llm_cfg)
    max_segments = int(llm_cfg.get("max_segments") or 0)
    audio_cfg = (config.get("audio") or {}) if isinstance(config, dict) else {}
    segment_chars = int(audio_cfg.get("split_chars") or 170)

    persona_info = persona if isinstance(persona, dict) else {}
    persona_text = (str(persona_info.get("system_prompt") or "")
                    if isinstance(persona, dict) else str(persona or "")).strip()
    character_id = str(persona_info.get("character_id") or "").strip() \
        if isinstance(persona, dict) else ""
    if not _persona_enabled(llm_cfg):
        persona_text = ""
        character_id = ""

    ph_context = persona_info.get("context")
    if not isinstance(ph_context, dict) or not ph_context:
        ph_context = build_context(character_id=character_id, bot_name=character_id)

    raw_prompt = str(llm_cfg.get("prompt") or "").strip()
    if not raw_prompt:
        raise RewriteError(_i18n_t("tts_27b10b2bce", "text.llm.prompt 为空"))
    # Two separate prompts instead of one with an optional clause: the string
    # array path keeps its exact wording (and every user's custom prompt),
    # while the direction path asks for the object shape in its own words.
    raw_segment_prompt = (str(llm_cfg.get(
        "direction_prompt" if want_direction else "segment_prompt") or "").strip()
        if want_segments else "")
    values = {
        "language": language,
        "max_chars": max_chars or 400,
        "text": truncate(text, int(text_cfg.get("max_input_chars") or 3000)),
        "persona": persona_text,
        "character_id": character_id,
    }
    # Upper-case persona placeholders (``{CHARACTER_ID}``, ``{TIME}`` ...) and
    # ``{{...}}`` spellings are expanded first; lower-case TTS placeholders go
    # through ``str.format`` so replacement text is never re-parsed for braces.
    prompt = render_prompt(raw_prompt, ph_context)
    try:
        prompt = prompt.format(**values)
    except (KeyError, IndexError) as exc:
        raise RewriteError(_i18n_t("tts_65e302f790", "text.llm.prompt 占位符有误: {0}", (exc))) from exc

    extra = ""
    if raw_segment_prompt:
        # ``str.format`` would explode on the JSON example's braces; a single
        # regex pass also avoids re-expanding tokens inside persona text.
        seg_values = dict(values, max_segments=str(max_segments or 3),
                          segment_chars=str(segment_chars or 170))
        extra = render_prompt(raw_segment_prompt, ph_context)
        extra = re.sub(
            r"\{(max_segments|segment_chars|language|max_chars|persona|character_id|text)\}",
            lambda match: seg_values[match.group(1)], extra)
        prompt = prompt + "\n\n" + extra

    # Out of the box (and for existing custom prompts without ``{persona}``)
    # attach the active persona explicitly. If the user placed ``{persona}``
    # themselves, respect that exact position instead of duplicating it.
    if persona_text and "{persona}" not in raw_prompt \
            and not ("{persona}" in raw_segment_prompt and extra):
        persona_block = (
            "角色设定（用于贴合角色的说话风格、语气与情绪，不要在朗读稿中复述设定本身）：\n"
            + persona_text
        )
        prompt = persona_block + "\n\n" + prompt

    payload: Dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": float(llm_cfg.get("temperature") or 0.3),
        "stream": False,
        # Reasoning models answer nothing for seconds while they think, and the
        # caller cannot speak a single word before the visible text starts.
        # Disabled by default; ``_post_*`` drop the field for gateways that do
        # not know it.
        "thinking": {"type": "enabled" if _wants_thinking(llm_cfg) else "disabled"},
    }
    if max_chars:
        # Room for the JSON punctuation and quotes on top of the script.
        payload["max_tokens"] = max(64, min(4096, max_chars * 3 + 128))
    return {"base_url": str(base_url), "api_key": api_key, "payload": payload,
            "llm_cfg": llm_cfg, "max_chars": max_chars,
            "want_segments": want_segments, "want_direction": want_direction}


def _clean_part(part: Any) -> str:
    """``_clean`` that keeps a :class:`Segment`'s direction."""
    cleaned = _clean(part)
    if cleaned and isinstance(part, Segment):
        return Segment(cleaned, part.direction)
    return cleaned


def _cap_part(part: str, limit: int) -> str:
    """``truncate`` that keeps a :class:`Segment`'s direction."""
    if limit <= 0:
        return part
    cut = truncate(part, limit)
    return Segment(cut, part.direction) if isinstance(part, Segment) else cut


def rewrite_segments(config: Dict[str, Any], text: str,
                     app_config: Any = None, persona: Any = None) -> List[str]:
    """Like :func:`rewrite` but returns the parts separately.

    With ``text.llm.segments`` on (the default) the model answers a JSON
    array and every element becomes one voice message.  With
    ``text.llm.direction`` on the elements are ``{"text", "direction"}``
    objects and the returned parts are :class:`Segment` strings carrying
    that direction.  A model that ignores the instruction and answers plain
    prose still works: the text is returned as a single part and split later
    by the plugin.
    """
    plan = _prepare(config, text, app_config, persona=persona)
    llm_cfg = plan["llm_cfg"]
    max_chars = plan["max_chars"]
    want_segments = plan["want_segments"]
    content = _request(plan["base_url"], plan["api_key"], plan["payload"], llm_cfg)

    if not want_segments:
        cleaned = _clean(content)
        return [cleaned] if cleaned else []
    parts = parse_segments(content)
    if parts is None:
        # Prose instead of JSON: keep it, the plugin splits by sentence.
        cleaned = _clean(content)
        return [cleaned] if cleaned else []
    result = []
    for part in parts:
        cleaned = _clean_part(part)
        if cleaned:
            result.append(cleaned)
    if max_chars and sum(len(part) for part in result) > max_chars:
        # Same hard cap the single-string version applied, so a runaway model
        # cannot bill an unbounded script.
        kept: List[str] = []
        used = 0
        for part in result:
            if used >= max_chars:
                break
            part = _cap_part(part, max_chars - used)
            if part:
                kept.append(part)
                used += len(part)
        result = kept
    return result


class _JsonArrayScanner:
    """Pull complete elements out of a JSON array while it is still streaming.

    The rewrite model answers ``["第一段。", "第二段。"]`` or, with
    ``text.llm.direction`` on, ``[{"text": "第一段。", "direction": "开心地"},
    ...]``.  Over SSE the first element is finished long before the closing
    bracket, so this scanner keeps just enough state (inside a string?
    escaped? inside an object? which key?) to hand every element over the
    moment it is complete.

    Plain strings come back as ``str``; objects as :class:`Segment` strings
    carrying the ``direction``.  A model that answers the object shape while
    the plugin asked for strings (or the other way round) is therefore
    understood either way.

    Anything that is not the expected shape stays in :attr:`raw`, which lets
    the caller fall back to :func:`parse_segments` when the model answered
    prose instead.
    """

    # Keys the model may use instead of the canonical ``text`` / ``direction``.
    _TEXT_KEYS = ("text", "content", "line", "speech", "script", "sentence")
    _DIRECTION_KEYS = ("direction", "emotion", "tone", "instruction", "style",
                       "mood", "feeling", "act")

    def __init__(self) -> None:
        self.raw = ""
        self._started = False
        self._in_string = False
        self._escape = False
        self._current: List[str] = []
        self._out: List[str] = []
        # Object state (``{"text": ..., "direction": ...}`` elements).
        self._depth = 0
        self._key = ""
        self._await_value = False
        self._obj: Dict[str, str] = {}

    @staticmethod
    def _decode(raw_chars: List[str]) -> str:
        literal = '"' + "".join(raw_chars) + '"'
        try:
            value = json.loads(literal)
            return value if isinstance(value, str) else str(value)
        except Exception:
            # Incomplete escape at the tail of a cut-off stream: keep the
            # characters as-is rather than dropping the whole segment.
            return "".join(raw_chars)

    @classmethod
    def _from_object(cls, obj: Dict[str, Any]) -> Optional[str]:
        """``{"text", "direction"}`` -> :class:`Segment` (``None`` without text)."""
        text = ""
        for key in cls._TEXT_KEYS:
            if str(obj.get(key) or "").strip():
                text = str(obj[key]).strip()
                break
        if not text:
            return None
        direction = ""
        for key in cls._DIRECTION_KEYS:
            if str(obj.get(key) or "").strip():
                direction = str(obj[key]).strip()
                break
        return Segment(text, direction)

    def _string_done(self, value: str) -> None:
        if self._depth != 1:
            # A plain array element (or a string inside a nested object we do
            # not interpret): the whole string is the segment.
            if self._depth == 0 and value.strip():
                self._out.append(value)
            return
        if self._await_value:
            self._await_value = False
            self._obj[self._key] = value
        else:
            self._key = value.strip().lower()
            self._await_value = True

    def _object_done(self) -> None:
        part = self._from_object(self._obj)
        if part is not None:
            self._out.append(part)
        self._obj = {}
        self._key = ""
        self._await_value = False

    def feed(self, chunk: str) -> List[str]:
        self._out = []
        for char in chunk:
            if not self._started:
                self._started = char == "["
                continue
            if self._in_string:
                self._current.append(char)
                if self._escape:
                    self._escape = False
                elif char == "\\":
                    self._escape = True
                elif char == '"':
                    # Last char is the closing quote, not part of the string.
                    self._current.pop()
                    self._in_string = False
                    value = self._decode(self._current)
                    self._current = []
                    self._string_done(value)
            elif char == '"':
                self._in_string = True
                self._current = []
            elif char == "{":
                self._depth += 1
                if self._depth == 1:
                    self._obj = {}
                    self._key = ""
                    self._await_value = False
            elif char == "}":
                if self._depth == 1:
                    self._object_done()
                if self._depth > 0:
                    self._depth -= 1
            elif self._depth == 1 and char in ",;":
                # Ends a non-string value (number / true / null) or a pair.
                self._await_value = False
            elif char == "]":
                # Anything after the array is the model chatting; ignore it.
                self._started = False
        self.raw += chunk
        return self._out

    def finish(self) -> List[str]:
        """Flush an element the stream cut off mid-way (truncated answer)."""
        parts: List[str] = []
        if self._in_string:
            value = self._decode(self._current).strip()
            self._current = []
            self._in_string = False
            if self._depth == 1:
                if self._await_value:
                    self._obj[self._key] = value
                # A key cut in half carries nothing; emit what the object has.
                part = self._from_object(self._obj)
                if part is not None:
                    parts.append(part)
                self._obj = {}
            elif value:
                parts.append(value)
            return parts
        if self._depth == 1:
            part = self._from_object(self._obj)
            if part is not None:
                parts.append(part)
            self._obj = {}
        return parts


def iter_segments(config: Dict[str, Any], text: str, app_config: Any = None,
                  stream: bool = True, persona: Any = None):
    """Yield spoken-script parts, streaming the JSON array when possible.

    With ``text.llm.stream`` on, the rewrite runs as an SSE request and every
    array element is handed over as soon as the model finishes it, so the
    caller can synthesize part 1 while part 2 is still being written.  A
    gateway that ignores ``stream``, or a model that answers prose, still
    works: the failure falls back to the blocking request and the whole answer
    is parsed exactly like :func:`rewrite_segments` does.
    """
    plan = _prepare(config, text, app_config, persona=persona)
    llm_cfg = plan["llm_cfg"]
    max_chars = plan["max_chars"]
    want_segments = plan["want_segments"]
    if not (stream and want_segments and bool(llm_cfg.get("stream", True))):
        yield from rewrite_segments(config, text, app_config, persona=persona)
        return

    payload = dict(plan["payload"])
    payload["stream"] = True
    scanner = _JsonArrayScanner()
    used = 0
    produced = False
    try:
        for delta in _stream_request(plan["base_url"], plan["api_key"],
                                     payload, llm_cfg):
            for part in scanner.feed(delta):
                cleaned = _clean_part(part)
                if cleaned and max_chars:
                    cleaned = _cap_part(cleaned, max_chars - used)
                if not cleaned:
                    continue
                used += len(cleaned)
                produced = True
                yield cleaned
                if max_chars and used >= max_chars:
                    return
    except Exception as exc:
        if produced:
            # The caller already has usable parts: keep them, drop the tail.
            log.warning(_i18n_t("tts_6a5f1d2c47",
                                "流式改写中断（已保留前面的分片）: %s"), exc)
            return
        log.warning(_i18n_t("tts_2d9e6f8b31",
                            "流式改写不可用，改用普通请求: %s"), exc)
        yield from rewrite_segments(config, text, app_config, persona=persona)
        return

    # Flush an element the stream cut off mid-way.  Also runs when nothing
    # was produced yet: a stream that died inside the *first* element still
    # has usable text, and without this the raw JSON would be read as prose.
    finished = False
    for part in scanner.finish():
        cleaned = _clean_part(part)
        if cleaned and max_chars:
            cleaned = _cap_part(cleaned, max_chars - used)
        if not cleaned:
            continue
        used += len(cleaned)
        finished = True
        yield cleaned
        if max_chars and used >= max_chars:
            return
    if produced or finished:
        return

    # Nothing usable arrived as JSON (prose answer, or a gateway that ignored
    # ``stream``): parse the whole answer the way the blocking path does.
    raw = scanner.raw
    parsed = parse_segments(raw) if raw.strip() else None
    pieces = parsed if parsed is not None else [_clean(raw)]
    for piece in pieces:
        cleaned = _clean_part(piece)
        if cleaned and max_chars:
            cleaned = _cap_part(cleaned, max_chars - used)
        if not cleaned:
            continue
        used += len(cleaned)
        yield cleaned
        if max_chars and used >= max_chars:
            return


def parse_segments(raw: str) -> Optional[List[str]]:
    """Parse a model answer that should be a JSON array of parts.

    Elements may be plain strings (``["一。", "二。"]``) or objects with a
    ``text`` and a ``direction`` (what ``text.llm.direction_prompt`` asks
    for); objects come back as :class:`Segment` strings carrying the
    direction, strings as they are.  Either shape is accepted regardless of
    what the plugin asked for, so a model that drifts still reads correctly.

    Returns ``None`` when the answer is not JSON at all (plain prose), so the
    caller can fall back to reading/splitting it directly.
    """
    value = str(raw or "").strip()
    if not value:
        return None
    value = _FENCE.sub("", value).strip()
    candidates: List[str] = []
    start, end = value.find("["), value.rfind("]")
    if start != -1 and end > start:
        candidates.append(value[start:end + 1])
    start, end = value.find("{"), value.rfind("}")
    if start != -1 and end > start:
        candidates.append(value[start:end + 1])
    candidates.append(value)
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except Exception:
            continue
        if isinstance(data, dict):
            for key in ("segments", "parts", "lines", "texts", "items"):
                if isinstance(data.get(key), list):
                    data = data[key]
                    break
        if isinstance(data, list):
            parts: List[str] = []
            for item in data:
                if isinstance(item, dict):
                    part = _JsonArrayScanner._from_object(item)
                    if part is not None:
                        parts.append(part)
                elif isinstance(item, (str, int, float)) and str(item).strip():
                    parts.append(str(item).strip())
            if parts:
                return parts
    return None


def _post(url: str, headers: Dict[str, str], payload: Dict[str, Any],
          llm_cfg: Dict[str, Any], stream: bool = False):
    """POST the completion, dropping an unsupported ``thinking`` field once.

    The field is what keeps a reasoning model from burning seconds before the
    first spoken word, but it is not part of the OpenAI schema: a gateway may
    answer 400 instead of ignoring it.  One retry without it keeps the rewrite
    working there too.
    """
    timeout = float(llm_cfg.get("timeout") or 90)

    def send(body: Dict[str, Any]):
        try:
            if stream:
                return requests.post(url, headers=headers, json=body,
                                     timeout=timeout, stream=True)
            return requests.post(url, headers=headers, json=body, timeout=timeout)
        except Exception as exc:
            raise RewriteError(_i18n_t("tts_6fc52e5c56", "改写请求失败: {0}", (exc))) from exc

    resp = send(payload)
    if _thinking_rejected(getattr(resp, "status_code", 0),
                          getattr(resp, "text", ""), payload):
        log.info(_i18n_t("tts_9d3c1a7e52",
                         "改写端点不接受 thinking 字段，去掉后重试"))
        try:
            resp.close()
        except Exception:
            pass
        return send({key: value for key, value in payload.items()
                     if key != "thinking"})
    return resp


def _request(base_url: str, api_key: str, payload: Dict[str, Any],
             llm_cfg: Dict[str, Any]) -> str:
    url = str(base_url).rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    resp = _post(url, headers, payload, llm_cfg)
    if resp.status_code >= 400:
        raise RewriteError(_i18n_t("tts_81bb3888e2", "改写失败 HTTP {0}: {1}", (resp.status_code), (resp.text[:300])))
    try:
        data = resp.json()
        content = str(((data.get("choices") or [{}])[0].get("message") or {})
                      .get("content") or "")
    except Exception as exc:
        raise RewriteError(_i18n_t("tts_9c8920017c", "改写返回无法解析: {0}", (exc))) from exc
    if not content.strip():
        raise RewriteError(_i18n_t("tts_4eab5d792a", "改写结果为空"))
    return content


def _stream_request(base_url: str, api_key: str, payload: Dict[str, Any],
                    llm_cfg: Dict[str, Any]):
    """Yield content deltas from a ``stream: true`` chat completion."""
    url = str(base_url).rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    resp = _post(url, headers, payload, llm_cfg, stream=True)
    if resp.status_code >= 400:
        raise RewriteError(_i18n_t("tts_81bb3888e2", "改写失败 HTTP {0}: {1}", (resp.status_code), (resp.text[:300])))
    # SSE is UTF-8 by spec, but OpenAI-compatible gateways frequently send
    # `Content-Type: text/event-stream` without `charset`.  requests then
    # defaults text/* to ISO-8859-1, and `iter_lines(decode_unicode=True)` turns
    # Japanese/Chinese UTF-8 into mojibake ("ã\x81\x94...") that TTS reads aloud.
    resp.encoding = "utf-8"
    plain: List[str] = []
    saw_event = False
    try:
        for line in resp.iter_lines(decode_unicode=True):
            text = str(line or "").strip()
            if not text:
                continue
            if not text.startswith("data:"):
                plain.append(text)
                continue
            saw_event = True
            data = text[5:].strip()
            if data in ("[DONE]", "DONE"):
                break
            try:
                event = json.loads(data)
            except Exception:
                continue
            choices = event.get("choices") or []
            if not choices:
                continue
            content = (choices[0].get("delta") or {}).get("content")
            if content:
                yield str(content)
    finally:
        try:
            resp.close()
        except Exception:
            pass
    if not saw_event and plain:
        # A gateway that ignored ``stream``: one whole JSON completion.
        raw = "\n".join(plain)
        try:
            data = json.loads(raw)
            raw = str(((data.get("choices") or [{}])[0].get("message") or {})
                      .get("content") or "")
        except Exception:
            pass
        if raw.strip():
            yield raw


def _clean(text: str) -> str:
    value = str(text or "").strip()
    value = _FENCE.sub("", value)
    value = value.strip().strip(_QUOTES).strip()
    value = re.sub(r"[ \t\u3000]+", " ", value)
    value = re.sub(r"\n{2,}", "\n", value)
    return value.strip()
