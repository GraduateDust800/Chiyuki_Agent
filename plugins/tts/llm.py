"""Optional LLM rewrite: reply -> natural spoken script.

The spoken script is usually in another language than the reply (Japanese by
default), so a small chat model is asked to rewrite it.  With
``text.llm.segments`` enabled the model is additionally asked to return a JSON
array of *semantically* split parts, so each voice message covers whole
sentences instead of an arbitrary length cut.  Credentials fall back to the
summary model when the dedicated fields are left empty.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("tts")

import json
import re
from typing import Any, Dict, List, Optional

import requests

from src.logger import get_logger

from .text import language_name, truncate

log = get_logger("tts")

_FENCE = re.compile(r"^\s*```[a-zA-Z]*\s*|\s*```\s*$")
_QUOTES = "\"'“”「」『』"


def _wants_thinking(llm_cfg: Dict[str, Any]) -> bool:
    """Whether the rewrite may think first (costs seconds before any voice)."""
    value = llm_cfg.get("thinking", False)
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


def rewrite(config: Dict[str, Any], text: str, app_config: Any = None) -> str:
    """Turn ``text`` into a spoken script. Raises :class:`RewriteError`."""
    return "".join(rewrite_segments(config, text, app_config))


def _prepare(config: Dict[str, Any], text: str, app_config: Any = None) -> Dict[str, Any]:
    """Build the request both the blocking and the streaming path send."""
    text_cfg = (config.get("text") or {}) if isinstance(config, dict) else {}
    llm_cfg = text_cfg.get("llm") or {}
    base_url, api_key, model = _credentials(llm_cfg, app_config)

    language = language_name(str(text_cfg.get("target_language") or "ja"))
    max_chars = int(llm_cfg.get("max_chars") or 0)
    want_segments = bool(llm_cfg.get("segments", True))
    max_segments = int(llm_cfg.get("max_segments") or 0)
    audio_cfg = (config.get("audio") or {}) if isinstance(config, dict) else {}
    segment_chars = int(audio_cfg.get("split_chars") or 170)

    prompt = str(llm_cfg.get("prompt") or "").strip()
    if not prompt:
        raise RewriteError(_i18n_t("tts_27b10b2bce", "text.llm.prompt 为空"))
    try:
        prompt = prompt.format(
            language=language,
            max_chars=max_chars or 400,
            text=truncate(text, int(text_cfg.get("max_input_chars") or 3000)),
        )
    except (KeyError, IndexError) as exc:
        raise RewriteError(_i18n_t("tts_65e302f790", "text.llm.prompt 占位符有误: {0}", (exc))) from exc

    if want_segments:
        # Appended instead of baked into ``prompt``: the shipped prompt is
        # user-editable and older configs know nothing about JSON output.
        extra = str(llm_cfg.get("segment_prompt") or "").strip()
        if extra:
            # ``str.format`` would explode on the JSON example's braces.
            extra = (extra.replace("{max_segments}", str(max_segments or 3))
                     .replace("{segment_chars}", str(segment_chars or 170)))
            prompt = prompt + "\n\n" + extra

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
            "want_segments": want_segments}


def rewrite_segments(config: Dict[str, Any], text: str,
                     app_config: Any = None) -> List[str]:
    """Like :func:`rewrite` but returns the parts separately.

    With ``text.llm.segments`` on (the default) the model answers a JSON string
    array and every element becomes one voice message.  A model that ignores
    the instruction and answers plain prose still works: the text is returned
    as a single part and split later by the plugin.
    """
    plan = _prepare(config, text, app_config)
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
        cleaned = _clean(part)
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
            part = truncate(part, max_chars - used)
            if part:
                kept.append(part)
                used += len(part)
        result = kept
    return result


class _JsonArrayScanner:
    """Pull complete strings out of a JSON array while it is still streaming.

    The rewrite model answers ``["第一段。", "第二段。"]``.  Over SSE the first
    element is finished long before the closing bracket, so this scanner keeps
    just enough state (inside a string? escaped?) to hand every element over
    the moment its closing quote arrives.

    Anything that is not the expected shape stays in :attr:`raw`, which lets
    the caller fall back to :func:`parse_segments` when the model answered
    prose instead.
    """

    def __init__(self) -> None:
        self.raw = ""
        self._started = False
        self._in_string = False
        self._escape = False
        self._current: List[str] = []

    def feed(self, chunk: str) -> List[str]:
        parts: List[str] = []
        for char in chunk:
            if not self._started:
                self._started = char == "["
                continue
            if self._in_string:
                if self._escape:
                    self._current.append(char)
                    self._escape = False
                elif char == "\\":
                    self._escape = True
                elif char == '"':
                    self._in_string = False
                    value = "".join(self._current)
                    self._current = []
                    if value.strip():
                        parts.append(value)
                else:
                    self._current.append(char)
            elif char == '"':
                self._in_string = True
                self._current = []
            elif char == "]":
                # Anything after the array is the model chatting; ignore it.
                self._started = False
        self.raw += chunk
        return parts

    def finish(self) -> List[str]:
        """Flush a string the stream cut off mid-way (truncated answer)."""
        if not self._in_string:
            return []
        value = "".join(self._current).strip()
        self._current = []
        self._in_string = False
        return [value] if value else []


def iter_segments(config: Dict[str, Any], text: str, app_config: Any = None,
                  stream: bool = True):
    """Yield spoken-script parts, streaming the JSON array when possible.

    With ``text.llm.stream`` on, the rewrite runs as an SSE request and every
    array element is handed over as soon as the model finishes it, so the
    caller can synthesize part 1 while part 2 is still being written.  A
    gateway that ignores ``stream``, or a model that answers prose, still
    works: the failure falls back to the blocking request and the whole answer
    is parsed exactly like :func:`rewrite_segments` does.
    """
    plan = _prepare(config, text, app_config)
    llm_cfg = plan["llm_cfg"]
    max_chars = plan["max_chars"]
    want_segments = plan["want_segments"]
    if not (stream and want_segments and bool(llm_cfg.get("stream", True))):
        yield from rewrite_segments(config, text, app_config)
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
                cleaned = _clean(part)
                if cleaned and max_chars:
                    cleaned = truncate(cleaned, max_chars - used)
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
        yield from rewrite_segments(config, text, app_config)
        return

    if produced:
        for part in scanner.finish():
            cleaned = _clean(part)
            if cleaned and max_chars:
                cleaned = truncate(cleaned, max_chars - used)
            if not cleaned:
                continue
            yield cleaned
            return
        return

    # Nothing usable arrived as JSON (prose answer, or a gateway that ignored
    # ``stream``): parse the whole answer the way the blocking path does.
    raw = scanner.raw
    parsed = parse_segments(raw) if raw.strip() else None
    pieces = parsed if parsed is not None else [_clean(raw)]
    for piece in pieces:
        cleaned = _clean(piece)
        if cleaned and max_chars:
            cleaned = truncate(cleaned, max_chars - used)
        if not cleaned:
            continue
        used += len(cleaned)
        yield cleaned
        if max_chars and used >= max_chars:
            return


def parse_segments(raw: str) -> Optional[List[str]]:
    """Parse a model answer that should be a JSON array of strings.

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
            parts = [str(item).strip() for item in data
                     if isinstance(item, (str, int, float)) and str(item).strip()]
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
