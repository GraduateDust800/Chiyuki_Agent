from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import copy
import json
import random
import re
import threading
import time
from dataclasses import dataclass

import requests
import urllib3
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from openai import OpenAI

# OpenAI >=3.49 builds on httpx2 (a fork); older versions use httpx. Either
# way the SDK wants a ``Timeout`` object when the connect and read budgets
# differ -- passing only the read timeout makes connect wait that long too.
try:  # pragma: no cover - depends on the installed SDK generation
    from httpx2 import Timeout as _HttpTimeout
except ImportError:  # pragma: no cover
    try:
        from httpx import Timeout as _HttpTimeout
    except ImportError:
        _HttpTimeout = None

from .config import MODEL_OVERRIDE_FIELDS, ModelConfig
from .openai_params import SDK_CREATE_KWARGS, attach_extra_body, split_sdk_params
from .usage import extract_cache_tokens, usage_stats

from src.logger import get_logger

log = get_logger("models")


# Errors that mean "the connection died", not "the request was invalid".
# A single reset (104) must not abort a long agent task.
_CONNECTION_ERRORS = (
    requests.exceptions.ConnectionError,
    requests.exceptions.ChunkedEncodingError,
    requests.exceptions.Timeout,
    urllib3.exceptions.ProtocolError,
)


class StreamInterrupted(Exception):
    """Raised when a streamed reply was cut off and cannot be resumed.

    This is a connection problem (not a bad request), so callers should treat
    it as retryable and surface a friendly message instead of crashing.
    """

# HTTP statuses that are worth retrying (rate limit / transient upstream).
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}

# A provider that does not know a vendor field (``thinking``,
# ``enable_thinking``, ``chat_template_kwargs`` …) answers 400/422 instead of
# ignoring it. The user's thinking policy may try several equivalent shapes,
# so the request is retried with the next shape (or with the field dropped)
# instead of failing the whole turn.
_PARAM_REJECT_STATUS = {400, 422}
_PARAM_REJECT_WORDS = (
    "unknown", "unrecognized", "unsupported", "not support", "not supported",
    "invalid", "unexpected", "extra", "not allowed", "additional",
)
# Fields that are *not* part of the OpenAI chat-completions schema (or are
# optional reasoning controls). Only these may be dropped automatically; a
# malformed ``temperature`` or ``messages`` must still surface as an error.
_THINKING_PARAM_KEYS = {
    "thinking", "enable_thinking", "reasoning_effort", "reasoning",
    "chat_template_kwargs", "thinking_budget", "include_thoughts",
}


def _looks_like_param_rejection(status, detail: str) -> bool:
    """Whether an HTTP error is an endpoint rejecting a request field."""
    try:
        if int(status) not in _PARAM_REJECT_STATUS:
            return False
    except (TypeError, ValueError):
        return False
    low = str(detail or "").lower()
    if not low or not any(word in low for word in _PARAM_REJECT_WORDS):
        return False
    # Avoid treating "invalid API key" / "content policy" as a parameter
    # problem: the message must talk about a request field or a reasoning knob.
    return any(token in low for token in
               ("param", "argument", "field", "thinking", "reasoning"))


def _next_param_retry(status, detail: str, base_payload: dict,
                      candidates: list, index: int,
                      blocked: set):
    """Plan the next request after a field was rejected.

    Returns ``(blocked_keys, candidate_index)`` or ``None`` when the error is
    unrelated and must be raised. Candidates are tried in order; a named
    offending field is remembered and never sent again, so a platform that
    rejects ``thinking`` but accepts ``enable_thinking`` recovers on the second
    request (and a platform that accepts neither ends up with thinking off).
    """
    if not _looks_like_param_rejection(status, detail):
        return None
    low = str(detail or "").lower()
    known = set(base_payload or {})
    for candidate in candidates or []:
        if isinstance(candidate, dict):
            known.update(candidate)
    blockable = {key for key in known
                 if key not in SDK_CREATE_KWARGS or key in _THINKING_PARAM_KEYS}
    blockable -= set(blocked or ())
    if not blockable and index + 1 >= len(candidates or []):
        return None

    mentioned = {key for key in blockable if key.lower() in low}
    next_blocked = set(blocked or ())
    if mentioned:
        next_blocked.update(mentioned)

    if index + 1 < len(candidates or []):
        return next_blocked, index + 1
    if mentioned:
        return next_blocked, index
    # The provider complained generically (for example "unsupported field")
    # without naming it. Drop every remaining vendor field and retry once.
    next_blocked.update(blockable)
    return next_blocked, index


# Subscription gateways (e.g. Volcano Ark ``/api/plan/v3``) pin some sampling
# params per model and say so in the error body:
#   ``temperature` only 0.6 is allowed for this model``
# The pinned value drifts over time, so the request is retried with the value
# the endpoint itself names instead of failing the turn.
_ALLOWED_VALUE_RE = re.compile(
    r"`?([A-Za-z_]\w*)`?\s+only\s+(\d+(?:\.\d+)?)\s+is\s+allowed\s+for\s+this\s+model",
    re.IGNORECASE,
)


def _endpoint_pinned_param(detail: str):
    """``("temperature", 0.6)`` when the endpoint names a pinned value."""
    match = _ALLOWED_VALUE_RE.search(str(detail or ""))
    if match:
        return match.group(1).lower(), float(match.group(2))
    return None


@dataclass
class _StreamState:
    """What one model round has handed to the consumer so far.

    ``stream_chat`` may send several requests for a single round (network
    retry, continuation after the token ceiling, answer-only recovery). The
    state survives them so a retry never replays text the consumer already
    saw, and the decision at the end of each request (answer / continue /
    give up) is made on the whole round instead of one attempt.
    """

    content: str = ""          # visible final text already yielded
    reasoning: bool = False    # reasoning_content was seen
    tool_calls: bool = False   # a tool call started streaming
    finish_reason: str = ""
    usage_prompt: int = 0
    usage_completion: int = 0
    usage_cache_hit: int = 0
    usage_cache_miss: int = 0


def _resolve_timeouts(timeout) -> tuple:
    """Normalise the config value into a ``(connect, read)`` tuple.

    Accepts a scalar (read timeout), a 2-element sequence, or ``None``.
    """
    if isinstance(timeout, (list, tuple)) and len(timeout) == 2:
        return (float(timeout[0]), float(timeout[1]))
    if isinstance(timeout, (int, float)) and timeout > 0:
        return (10.0, float(timeout))
    return (10.0, 300.0)


def _retry_after_seconds(raw) -> float:
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return 0.0


class MainModelClient:
    # Tells :meth:`src.chat.ChatSession._continue_loop` that this client can
    # abort an in-flight request (``cancel_event``). Summary / vision / sub-agent
    # clients deliberately do not set it, so ``/stop`` never touches them.
    supports_cancel = True

    def __init__(self, config: ModelConfig):
        self.api_key = config.api_key
        self.base_url = config.base_url.rstrip('/')
        self.model = config.model
        self.params = config.params or {}
        self.system_prompt = getattr(config, 'system_prompt', None) or '(Default)'
        self.character_id = getattr(config, 'character_id', None) or '(Default)'
        self.supports_vision = bool(getattr(config, 'supports_vision', False))

        self.timeout = _resolve_timeouts(getattr(config, 'timeout', None))
        self.max_retries = max(0, int(getattr(config, 'max_retries', 3) or 0))

        # A single ``MainModelClient`` is shared by every chat session, and the
        # WebUI runs each turn in its own worker thread. ``requests.Session``
        # is *not* thread-safe, so a session per thread is used: sharing one
        # across concurrent streams corrupts the connection pool and shows up
        # as "Connection reset by peer" (errno 104) mid-response.
        self._local = threading.local()
        self.resume_interrupted_stream = bool(
            getattr(config, 'resume_interrupted_stream', True)
        )

    def clone(self, overrides: dict | None = None) -> "MainModelClient":
        """Return a client with this one's settings plus ``overrides``.

        Used by per-profile configuration: a profile may point the main reply
        at another model/provider while inheriting everything it does not set.
        Only :data:`src.config.MODEL_OVERRIDE_FIELDS` are honoured; persona
        fields (character_id / system_prompt) belong to the profile's persona,
        not to the model override.
        """
        values = {
            "api_key": self.api_key,
            "base_url": self.base_url,
            "model": self.model,
            "params": copy.deepcopy(self.params),
            "system_prompt": self.system_prompt,
            "character_id": self.character_id,
            "supports_vision": self.supports_vision,
            "timeout": self.timeout,
            "max_retries": self.max_retries,
            "resume_interrupted_stream": self.resume_interrupted_stream,
        }
        for key, value in (overrides or {}).items():
            if key in MODEL_OVERRIDE_FIELDS and value not in (None, ""):
                values[key] = copy.deepcopy(value)
        return MainModelClient(ModelConfig(**values))

    def _get_session(self) -> requests.Session:
        session = getattr(self._local, 'session', None)
        if session is None:
            session = requests.Session()
            # Retry only *connect* failures at the transport layer (the body is
            # a rewound bytes payload, so POST is safe). Read/stream retries are
            # deliberately left to ``stream_chat`` because it must decide
            # whether a partial reply can be resumed or restarted.
            retry = Retry(
                total=2,
                connect=2,
                read=0,
                status=0,
                backoff_factor=0.5,
                allowed_methods=frozenset(["POST"]),
                raise_on_status=False,
            )
            adapter = HTTPAdapter(pool_connections=4, pool_maxsize=8, max_retries=retry)
            session.mount("http://", adapter)
            session.mount("https://", adapter)
            self._local.session = session
        return session

    def _discard_session(self) -> None:
        """Drop this thread's session so the next request opens a fresh socket.

        After a mid-stream ``ConnectionResetError`` the pooled keep-alive
        connection is dead; reusing it makes every retry fail with the same
        reset, which is how a single transient reset turns into a permanent
        "transmission interrupted" loop.
        """
        session = getattr(self._local, 'session', None)
        if session is not None:
            try:
                session.close()
            except Exception:
                pass
            self._local.session = None

    def _sleep_backoff(self, attempt: int, retry_after=None) -> None:
        delay = _retry_after_seconds(retry_after)
        delay = max(delay, min(2 ** attempt, 8))
        # Jitter avoids a thundering herd of simultaneous retries when many
        # sessions hit the same transient upstream wobble.
        delay += random.uniform(0.0, 0.5)
        time.sleep(delay)

    def _log_retry(self, attempt: int, reason: str) -> None:
        log.warning("stream interrupted (%s); retrying %d/%d ...",
                    reason, attempt + 1, self.max_retries)

    @staticmethod
    def _strip_reasoning(chunk: dict) -> dict:
        """Remove ``reasoning_content`` from a chunk (used when resuming)."""
        try:
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta")
                if isinstance(delta, dict) and delta.get("reasoning_content"):
                    delta = dict(delta)
                    delta.pop("reasoning_content", None)
                    choice["delta"] = delta
        except Exception:
            pass
        return chunk

    def _iter_stream(self, response, cancel_event, state: "_StreamState",
                     suppress_reasoning: bool):
        """Yield one response's SSE chunks, recording what the consumer saw.

        ``state`` is updated in place: visible ``content``, whether reasoning
        or a tool call was seen, ``finish_reason`` and token usage. ``[DONE]``
        records usage and ends the iteration without yielding a chunk.
        """
        for line in response.iter_lines():
            # Stop feeding the consumer as soon as the turn is cancelled.
            # Returning runs the caller's ``finally`` that closes ``response``,
            # so the upstream request is torn down instead of being drained in
            # the background.
            if cancel_event is not None and cancel_event.is_set():
                log.debug(_i18n_t("models_9ef98cc659", "模型流已被取消 (model=%s)"), self.model)
                return
            if not line:
                continue
            line = line.decode('utf-8')
            if not line.startswith('data: '):
                continue
            data = line[6:]
            if data.strip() == '[DONE]':
                usage_stats.record_tokens(
                    self.model, "main", state.usage_prompt, state.usage_completion,
                    state.usage_cache_hit, state.usage_cache_miss)
                return
            chunk = json.loads(data)

            usage = chunk.get("usage")
            if isinstance(usage, dict):
                state.usage_prompt = int(usage.get("prompt_tokens") or 0) or state.usage_prompt
                state.usage_completion = (
                    int(usage.get("completion_tokens") or 0) or state.usage_completion
                )
                cache_hit, cache_miss = extract_cache_tokens(usage, state.usage_prompt)
                if cache_hit or cache_miss:
                    state.usage_cache_hit = cache_hit
                    state.usage_cache_miss = cache_miss

            choices = chunk.get("choices") or []
            if choices:
                choice = choices[0]
                finish = choice.get("finish_reason")
                if finish:
                    state.finish_reason = str(finish)
                delta = choice.get("delta") or {}
                if delta.get("tool_calls"):
                    state.tool_calls = True
                content = delta.get("content")
                if content:
                    state.content += content
                if delta.get("reasoning_content"):
                    state.reasoning = True

            if suppress_reasoning:
                chunk = self._strip_reasoning(chunk)
            yield chunk

        # The body ended without a ``[DONE]`` marker (some gateways simply
        # close the connection): still bill whatever the server reported.
        usage_stats.record_tokens(
            self.model, "main", state.usage_prompt, state.usage_completion,
            state.usage_cache_hit, state.usage_cache_miss)

    @staticmethod
    def _continuation_messages(messages: list, partial: str) -> list:
        """Replay a truncated reply so the model can continue it."""
        return list(messages) + [
            {"role": "assistant", "content": partial},
            {
                "role": "user",
                "content": (
                    "[System note] Your previous reply was cut off by a network "
                    "error. Continue exactly from where it stopped. Do not repeat "
                    "any text already written, do not restart from the beginning, "
                    "and do not add a preamble."
                ),
            },
        ]

    @staticmethod
    def _answer_only_messages(messages: list) -> list:
        """Replay a round that ended without visible text, asking for the answer.

        A reasoning model can spend the whole ``max_tokens`` budget inside
        ``reasoning_content`` and stop there. The reply itself was never
        written, so the request is replayed with a note that asks for it.
        """
        return list(messages) + [
            {
                "role": "user",
                "content": (
                    "[System note] Your previous attempt ended without a visible "
                    "reply: the output budget was spent on internal reasoning (or "
                    "the stream returned nothing). Answer the user's last message "
                    "now, directly and completely. Do not repeat your reasoning "
                    "and do not add a preamble."
                ),
            },
        ]

    def _answer_only_payload(self, payload: dict, messages: list) -> dict:
        """Build the one-shot request that forces a visible answer.

        When the configured params already carry a thinking switch, the retry
        turns thinking off: the endpoint has demonstrably accepted that field,
        and repeating the same thinking-heavy request would simply burn the
        budget a second time. Gateways without the field are left untouched.
        """
        body = dict(payload)
        body["messages"] = self._answer_only_messages(messages)
        thinking = body.get("thinking")
        if isinstance(thinking, dict):
            body["thinking"] = {"type": "disabled"}
        elif isinstance(thinking, bool):
            body["thinking"] = False
        elif isinstance(body.get("enable_thinking"), bool):
            body["enable_thinking"] = False
        else:
            return body
        # ``reasoning_effort`` only makes sense while thinking is on.
        body.pop("reasoning_effort", None)
        return body

    @staticmethod
    def _build_request_payload(base: dict, candidates: list, index: int,
                               blocked: set) -> dict:
        """Merge one param candidate over the base payload.

        A candidate value of ``None`` *removes* the key instead of sending
        ``null``; that is how a policy can turn off a value baked into
        ``main_model.params`` (for example ``reasoning_effort``) without
        touching the user's config file.
        """
        body = {key: value for key, value in base.items()
                if key not in (blocked or ())}
        if candidates:
            candidate = candidates[min(max(0, index), len(candidates) - 1)] or {}
            for key, value in candidate.items():
                if key in (blocked or ()):
                    continue
                if value is None:
                    body.pop(key, None)
                else:
                    body[key] = value
        return body

    def stream_chat(self, messages: list, cancel_event=None,
                    extra_body_fallbacks=None, **extra_body):
        # A stop may have been requested before the request even went out (the
        # user hit ``/stop`` while the previous round's tool call was still
        # finishing): return without spending a token.
        if cancel_event is not None and cancel_event.is_set():
            log.debug(_i18n_t("models_478480df7d", "模型请求前已被取消 (model=%s)"), self.model)
            return
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "text/event-stream",
            "Connection": "keep-alive",
        }
        base_payload = {
            "model": self.model,
            "messages": messages,
            **self.params,
            "stream": True,
        }
        # The first candidate is the caller's preferred shape; the rest are
        # equivalent spellings (``thinking`` / ``enable_thinking`` / …) tried
        # only when the endpoint rejects the previous one.
        param_candidates = []
        if extra_body:
            param_candidates.append(dict(extra_body))
        for candidate in (extra_body_fallbacks or []):
            if isinstance(candidate, dict):
                param_candidates.append(dict(candidate))
        blocked_params: set = set()
        candidate_index = 0
        param_attempts = 0
        # Set once the endpoint pinned a sampling value (``temperature`` only
        # X is allowed) and the request was retried with that exact value.
        pinned_param_applied = False
        payload = self._build_request_payload(
            base_payload, param_candidates, candidate_index, blocked_params)

        url = f"{self.base_url}/chat/completions"
        attempts = self.max_retries + 1
        log.debug(_i18n_t("models_a140d2b553", "模型请求开始: model=%s messages=%d attempts=%d"),
                  self.model, len(messages), attempts)

        # Everything the consumer has already seen during this model round.
        # Kept across requests: ``content`` is *visible final text*, while
        # reasoning / tool-call deltas are tracked separately so a reset during
        # the (long) thinking phase is not mistaken for a partial answer.
        state = _StreamState()
        resume = self.resume_interrupted_stream
        attempt = 0
        # A reply cut by the token ceiling is *extended*, not retried, so those
        # requests have their own small budget: a 0-retry config must still be
        # able to finish a long answer.
        max_continuations = max(1, self.max_retries)
        continuations = 0
        # Set once a round produced no visible text: every request until text
        # (or a tool call) actually arrives keeps asking for the answer alone,
        # so a retry of the recovery request stays a recovery request.
        answer_only = False
        answer_only_tried = False

        while True:
            if cancel_event is not None and cancel_event.is_set():
                return
            # Per-request bookkeeping: a stale ``finish_reason`` or usage value
            # from an earlier request must never make a healthy stream look
            # truncated, nor bill the previous request twice.
            state.finish_reason = ""
            state.usage_prompt = 0
            state.usage_completion = 0
            state.usage_cache_hit = 0
            state.usage_cache_miss = 0

            # When text is already on screen, a fresh request would restart the
            # answer. Instead replay the partial reply and ask the model to
            # continue, so the consumer only receives the missing suffix.
            resuming = bool(state.content) and not state.tool_calls and resume
            # Reasoning already shown (or being continued) must not be replayed.
            suppress_reasoning = resuming or state.reasoning
            request_payload = payload
            if answer_only and not state.content and not state.tool_calls:
                # The previous request produced no visible text at all.
                request_payload = self._answer_only_payload(payload, messages)
                suppress_reasoning = True
            elif resuming:
                request_payload = dict(payload)
                request_payload["messages"] = self._continuation_messages(
                    messages, state.content
                )

            try:
                response = self._get_session().post(
                    url,
                    headers=headers,
                    json=request_payload,
                    stream=True,
                    timeout=self.timeout,
                )
            except _CONNECTION_ERRORS as exc:
                usage_stats.record_request(self.model, "main", ok=False)
                self._discard_session()
                if attempt + 1 < attempts:
                    self._log_retry(attempt, type(exc).__name__)
                    attempt += 1
                    self._sleep_backoff(attempt)
                    continue
                log.error(_i18n_t("models_7e9ccf95cb", "无法连接模型服务 (model=%s): %s: %s"),
                          self.model, type(exc).__name__, exc)
                raise StreamInterrupted(
                    _i18n_t("models_82eddeced1", "无法连接模型服务 ({0}: {1})", (type(exc).__name__), (exc))
                ) from exc

            try:
                status = response.status_code
                if status in _RETRYABLE_STATUS and attempt + 1 < attempts:
                    retry_after = response.headers.get("Retry-After")
                    response.close()
                    usage_stats.record_request(self.model, "main", ok=False)
                    self._log_retry(attempt, f"HTTP {status}")
                    attempt += 1
                    self._sleep_backoff(attempt, retry_after)
                    continue

                if status >= 400:
                    # Surface the API's own error message: status-only HTTPErrors
                    # ("400 Bad Request") hide actionable causes such as
                    # malformed tool messages or unsupported parameters.
                    usage_stats.record_request(self.model, "main", ok=False)
                    detail = ""
                    try:
                        error_payload = response.json()
                        error = error_payload.get("error") or {}
                        if isinstance(error, dict):
                            detail = error.get("message") or ""
                        elif isinstance(error, str):
                            detail = error
                        if not detail and isinstance(error_payload, dict):
                            # Some providers (e.g. SiliconFlow) answer with a
                            # bare {"code": ..., "message": ...} envelope, which
                            # would otherwise surface as "unknown error".
                            detail = (error_payload.get("message")
                                      or error_payload.get("detail")
                                      or error_payload.get("msg") or "")
                    except Exception:
                        detail = ""
                    if not detail:
                        detail = (response.text or "").strip()[:500]
                    # A provider that rejects a vendor field (most often a
                    # thinking switch) should get the next equivalent shape,
                    # not abort the turn. This is independent of the normal
                    # network retry budget.
                    if not pinned_param_applied and param_attempts < 8:
                        pinned = _endpoint_pinned_param(detail)
                        if pinned is not None:
                            pinned_name, pinned_value = pinned
                            pinned_param_applied = True
                            param_attempts += 1
                            payload = self._build_request_payload(
                                base_payload, param_candidates,
                                candidate_index, blocked_params)
                            payload[pinned_name] = pinned_value
                            log.warning(_i18n_t(
                                "models_9d1f2a3c4e",
                                "端点锁定 %s=%s，自动改用该值重试 (model=%s): %s"),
                                pinned_name, pinned_value, self.model, detail)
                            continue
                    if param_attempts < 8:
                        retry = _next_param_retry(
                            status, detail, base_payload,
                            param_candidates, candidate_index, blocked_params)
                        if retry is not None:
                            blocked_params, candidate_index = retry
                            param_attempts += 1
                            payload = self._build_request_payload(
                                base_payload, param_candidates,
                                candidate_index, blocked_params)
                            log.warning(_i18n_t(
                                "models_3c9d0f6a1e",
                                "模型端点拒绝参数，改用下一组请求参数重试 (model=%s, attempt=%d): %s"),
                                self.model, param_attempts, detail)
                            continue
                    log.error(_i18n_t("models_57f2b47a9c", "模型返回 HTTP %s (model=%s): %s"),
                              status, self.model, detail or "unknown error")
                    raise requests.exceptions.HTTPError(
                        f"HTTP {status} for url: {url}: {detail or 'unknown error'}",
                        response=response,
                    )

                usage_stats.record_request(self.model, "main", ok=True)
                try:
                    yield from self._iter_stream(
                        response, cancel_event, state, suppress_reasoning)
                except _CONNECTION_ERRORS as exc:
                    # The pooled socket is dead. Drop it so the retry opens a
                    # fresh connection instead of reusing the half-closed one.
                    self._discard_session()
                    if attempt + 1 >= attempts:
                        log.error(_i18n_t("models_894a449bdd", "回复传输中断且重试次数已用尽 (model=%s): %s: %s"),
                                  self.model, type(exc).__name__, exc)
                        raise StreamInterrupted(
                            _i18n_t("models_5399f9a7a1", "回复传输中断，且重试次数已用尽 ({0}: {1})", (type(exc).__name__), (exc))
                        ) from exc
                    if not state.content:
                        # Nothing *user-visible* has been produced yet. This is
                        # exactly where thinking-mode streams die most often
                        # (mid-reasoning, or while a tool call's arguments are
                        # still streaming and no tool has executed). A clean
                        # restart is completely safe, so never abort here just
                        # because reasoning/tool deltas were already seen.
                        self._log_retry(attempt, type(exc).__name__)
                    elif not state.tool_calls and resume:
                        # Assistant text was already shown: the next attempt
                        # will replay it and continue from the cut-off point.
                        self._log_retry(attempt, _i18n_t("models_7fa62ce9bc", "{0} (续写)", (type(exc).__name__)))
                    else:
                        # Visible text AND a tool call were both mid-flight;
                        # replaying would duplicate/mangle the turn.
                        log.error(_i18n_t("models_a8205a3409", "回复传输中断且无法安全续写 (model=%s): %s"),
                                  self.model, type(exc).__name__)
                        raise StreamInterrupted(
                            _i18n_t("models_f2cb336e93", "回复传输中断，且无法安全续写 ({0}: {1})", (type(exc).__name__), (exc))
                        ) from exc
                    attempt += 1
                    self._sleep_backoff(attempt)
                    continue
            finally:
                response.close()

            if cancel_event is not None and cancel_event.is_set():
                return

            # ---- the stream ended on its own -------------------------------
            truncated = state.finish_reason == "length"
            if state.tool_calls:
                # An empty text next to a tool call is normal: the agent loop
                # takes over from here.
                return
            if state.content:
                if truncated and resume and continuations < max_continuations:
                    # The token ceiling cut a real answer in half. Extend it
                    # instead of silently stopping mid-sentence; the consumer
                    # only receives the suffix because the partial reply is
                    # replayed in the request.
                    continuations += 1
                    log.warning(_i18n_t(
                        "models_1fbb1f4d9c",
                        "回复达到输出上限，续写第 %d 段 (model=%s)"), continuations, self.model)
                    self._sleep_backoff(0)
                    continue
                if truncated:
                    log.warning(_i18n_t(
                        "models_1bae3b7123",
                        "回复达到输出上限且无法自动续写 (model=%s)"), self.model)
                return

            # No visible text: the whole budget went into ``reasoning_content``
            # (some gateways only ever stream that), or the endpoint returned
            # an empty body. Never hand the private reasoning back as the
            # answer; ask once more, with thinking off, for the reply itself.
            if not answer_only_tried:
                answer_only_tried = True
                answer_only = True
                log.warning(_i18n_t(
                    "models_b09032c9ea",
                    "模型未返回正文（finish_reason=%s），关闭思考重试一次 (model=%s)"),
                    state.finish_reason or "unknown", self.model)
                self._sleep_backoff(0)
                continue
            log.error(_i18n_t(
                "models_b0f77dc720",
                "模型没有返回正文内容 (model=%s, finish_reason=%s)"),
                self.model, state.finish_reason or "unknown")
            return


class SummaryModelClient:
    def __init__(self, config: ModelConfig):
        connect, read = _resolve_timeouts(getattr(config, 'timeout', None))
        # Keep connect separate from read. A scalar here is applied to *every*
        # phase by the SDK, so a dead address (e.g. a blackholed IPv6 route)
        # could stall a summary request for the whole 600s read budget before
        # falling back to IPv4. Thinking summaries run inside the reply stream,
        # so that stall is exactly what makes the WebUI look stuck.
        client_timeout = (_HttpTimeout(read, connect=connect)
                          if _HttpTimeout is not None else read)
        self.client = OpenAI(
            api_key=config.api_key,
            base_url=config.base_url,
            timeout=client_timeout,
            max_retries=max(0, int(getattr(config, 'max_retries', 3) or 0)),
        )
        self.model = config.model
        self.params = config.params or {}

    def summarize(self, system_prompt: str, user_prompt: str, temperature=None, max_tokens=None, on_chunk=None):
        kwargs = dict(self.params)
        kwargs.pop('stream', None)
        if temperature is not None:
            kwargs['temperature'] = temperature
        elif 'temperature' not in kwargs:
            kwargs['temperature'] = 0.7
        if max_tokens is not None:
            kwargs['max_tokens'] = max_tokens
        elif 'max_tokens' not in kwargs:
            kwargs['max_tokens'] = 4096

        log.debug(_i18n_t("models_390af57a9b", "摘要模型请求: model=%s max_tokens=%s"), self.model,
                  kwargs.get("max_tokens"))
        # openai SDK 只认固定的关键字参数，thinking / enable_thinking 这类
        # 厂商私有字段必须走 extra_body，否则会在发请求前抛 TypeError。
        sdk_kwargs, extra_body = split_sdk_params(kwargs)
        attach_extra_body(sdk_kwargs, extra_body)
        if extra_body:
            log.debug(_i18n_t("models_bb89bbbf2f", "摘要模型请求: 转发到请求体的字段=%s"), sorted(extra_body))
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                stream=True,
                **sdk_kwargs,
            )
        except Exception:
            usage_stats.record_request(self.model, "summary", ok=False)
            log.exception(_i18n_t("models_bd136a5293", "摘要模型请求失败: %s"), self.model)
            raise
        usage_stats.record_request(self.model, "summary", ok=True)
        result = ""
        usage_prompt = 0
        usage_completion = 0
        usage_cache_hit = 0
        usage_cache_miss = 0
        for chunk in response:
            usage = getattr(chunk, "usage", None)
            if usage is not None:
                usage_prompt = int(getattr(usage, "prompt_tokens", 0) or 0) or usage_prompt
                usage_completion = (
                    int(getattr(usage, "completion_tokens", 0) or 0) or usage_completion
                )
                cache_hit, cache_miss = extract_cache_tokens(usage, usage_prompt)
                if cache_hit or cache_miss:
                    usage_cache_hit = cache_hit
                    usage_cache_miss = cache_miss
            if chunk.choices and chunk.choices[0].delta.content:
                content = chunk.choices[0].delta.content
                result += content
                if on_chunk:
                    on_chunk(content)
        usage_stats.record_tokens(self.model, "summary", usage_prompt,
                                  usage_completion, usage_cache_hit,
                                  usage_cache_miss)
        return result.strip()
