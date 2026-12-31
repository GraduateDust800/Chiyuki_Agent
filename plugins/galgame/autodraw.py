"""Auto-illustration for the ``galgame`` plugin.

Every visual in the game is produced by the existing ``image_gen`` plugin — no
hand-drawn SVG stand-ins. Two kinds of pictures are generated:

* ``bg``     — a wide visual-novel background for a scene prompt;
* ``sprite`` — a portrait of the heroine for one emotion label.

Generation is expensive (tens of seconds) and rate limited, so:

1. results are cached on disk by a hash of ``kind + prompt`` (see
   :mod:`plugins.galgame.store`) — the same scene never pays twice;
2. requests run in a small background thread pool and are polled by the
   frontend, so the HTTP request that starts a picture returns immediately and
   the dialogue never blocks on the image API.

While a picture is being drawn the frontend shows a soft gradient + progress
hint, never a fake illustration.
"""
from __future__ import annotations

import base64
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, Optional

from src.logger import get_logger

from . import store
from .config import GENERATED_DIR, image_credentials
from .llm import scene_similarity
from .sprite_cutout import DEFAULT_KEY_COLOR

log = get_logger("galgame")

#: Colour names used inside the sprite backdrop prompt. Only a hint for the
#: model — the actual keying reads the hex value from the config.
_KEY_COLOR_NAMES: Dict[str, str] = {  # i18n: keep
    "00b140": "绿色",
    "00a651": "绿色",
    "00ff00": "绿色",
    "00c000": "绿色",
    "ffffff": "白色",
    "000000": "黑色",
    "0066ff": "蓝色",
    "0055ff": "蓝色",
    "ff00ff": "品红色",
}

#: Extra negatives for sprites. A drawn scene behind the heroine is exactly
#: what the frontend cuts away, and bokeh petals survive a key badly.
_SPRITE_NEGATIVE = (  # i18n: keep
    "背景, 场景, 景物, 场景元素, 渐变背景, 光斑, 花瓣, 边框, 相框, 投影, "
    "background, scenery, room, sky, landscape, gradient background, "
    "bokeh, petals, frame, border"
)

#: Extra negatives for a CG. An illustration puts people *into* the frame, so
#: the usual hand/anatomy problems become visible instead of hidden behind the
#: dialogue box — and a CG must never come back as a comic page or a poster.
_CG_NEGATIVE = (  # i18n: keep
    "文字, 字母, 水印, 签名, 台标, logo, 对话框, 分镜, 漫画分格, 边框, 相框, "
    "海报, 二维码, 拼图, 重复人物, 多余人物, 多余手臂, 多余手指, 畸形手部, "
    "肢体错位, 低清晰度, 模糊, 裁切, 过曝, "
    "text, letters, watermark, signature, logo, speech bubble, comic panel, "
    "frame, border, poster, collage, duplicate person, extra limbs, "
    "extra fingers, bad hands, deformed, lowres, blurry, cropped, oversaturated"
)

#: Framing hint appended to a CG prompt (never to a plain background).
_CG_FRAMING = "日系CG插画，完整构图，人物与背景融为一体，光影统一，无文字无水印"  # i18n: keep

#: Per-emotion prompt fragments used for sprite generation.
EMOTION_PROMPTS: Dict[str, str] = {  # i18n: keep
    "normal": "平静温和的表情，微微歪头",
    "smile": "温柔地笑着，眼睛弯起",
    "happy": "开心地眯起眼睛，笑容明亮",
    "shy": "脸红害羞，眼神略微躲闪，耳朵微微抖动",
    "sad": "难过地垂下眼睛，神情失落",
    "surprised": "惊讶地睁大眼睛，嘴巴微张",
    "angry": "鼓着脸生气，眉毛皱起",
    "think": "若有所思，指尖抵着下巴",
    "love": "眼神柔软，带着爱意地注视",
    "question": "疑惑地歪头，眼里带着问号",
    "sigh": "轻轻叹气，肩膀放松下来",
    "sweat": "有点尴尬地流下冷汗，苦笑",
    "awkward": "局促不安，手指绞在一起",
    "speechless": "无言地看着对方，表情呆滞",
    "disgust": "嫌弃地皱起鼻子",
    "shock": "震惊得僵住，瞳孔收缩",
}


class AutoDraw:
    """Background illustration queue with an on-disk cache."""

    #: How many recent backgrounds stay eligible for near-duplicate reuse.
    RECENT_LIMIT = 12

    def __init__(self, config: Dict[str, Any], max_workers: int = 2):
        self._config = config or {}
        self._lock = threading.RLock()
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._recent_bg: list = []  # [(story_scope, prompt, url)] newest first
        self._pool = ThreadPoolExecutor(max_workers=max_workers,
                                        thread_name_prefix="galgame-draw")
        self._client = None
        self._client_error = ""
        self._disabled = not bool((self._config.get("autodraw") or {}).get("enabled", True))
        if not self._disabled:
            self._client = self._build_client()

    # ------------------------------------------------------------------ setup
    def _build_client(self):
        try:
            from plugins.image_gen.client import ImageClient

            creds = image_credentials(self._config)
            if not creds.get("api_key"):
                self._client_error = "未配置图片 API Key（image_gen 插件或 IMAGE_API_KEY）"  # i18n: keep
                log.warning("galgame 自动绘图不可用：%s", self._client_error)  # i18n: keep
                return None
            return ImageClient(
                api_key=creds["api_key"],
                base_url=creds["base_url"],
                model=creds["model"],
                timeout=float(creds.get("timeout") or 180),
            )
        except Exception as exc:  # pragma: no cover - optional dependency
            self._client_error = f"图片客户端初始化失败：{exc}"  # i18n: keep
            log.warning(self._client_error)
            return None

    def reload(self, config: Dict[str, Any]) -> None:
        with self._lock:
            self._config = config or {}
            self._disabled = not bool((self._config.get("autodraw") or {}).get("enabled", True))
            self._client = None if self._disabled else self._build_client()

    @property
    def available(self) -> bool:
        return bool(self._client) and not self._disabled

    def status(self) -> Dict[str, Any]:
        draw = self._config.get("autodraw") or {}
        return {
            "available": self.available,
            "enabled": not self._disabled,
            "error": self._client_error,
            "model": str(draw.get("model") or "") or (
                getattr(self._client, "model", "") if self._client else ""
            ),
            "jobs": self._job_snapshot(),
        }

    # ------------------------------------------------------------------- API
    def request(self, kind: str, prompt: str, scene: str = "",
                character: str = "", scope: str = "",
                reference_prompt: str = "") -> Dict[str, Any]:
        """Ask for a picture, returning immediately.

        ``character`` is the *story's* heroine (never the plugin's global
        default), so a sprite for 未有 cannot inherit 千雪's cat ears.
        ``scope`` (the story id) isolates sprite cache entries per story.
        ``reference_prompt`` marks a sprite as an *expression diff*: when the
        job runs it loads the cached picture of ``reference_prompt`` and sends
        it along as an image-to-image reference, so the diff keeps the same
        face and outfit instead of being re-invented from text alone.

        ``state`` is one of ``done`` (already cached), ``running`` (queued or in
        flight), ``disabled`` or ``failed``.
        """
        prompt = str(prompt or "").strip()
        if not prompt:
            return {"state": "disabled", "reason": "empty prompt"}
        if self._disabled:
            return {"state": "disabled", "reason": "autodraw disabled"}
        if self._client is None:
            return {"state": "failed", "reason": self._client_error or "image client unavailable"}

        kind = str(kind or "").strip().lower()
        if kind.startswith("sprite"):
            kind = "sprite"
        elif kind.startswith("cg"):
            kind = "cg"
        else:
            kind = "bg"
        scope = str(scope or "").strip()
        composed = self._compose(kind, prompt, character)
        # The reference is looked up in the cache by its own composed prompt,
        # so it must go through the same composition as the original request.
        composed_ref = self._compose(kind, reference_prompt, character) \
            if str(reference_prompt or "").strip() else ""
        cache_scope = scope if kind == "sprite" else ""
        cached = store.find_generated(kind, composed, cache_scope)
        if cached:
            if kind == "bg":
                self._remember_bg(scope, composed, cached)
            return {"state": "done", "url": cached, "cached": True}
        if kind == "bg":
            similar = self._similar_bg(scope, composed)
            if similar:
                log.info("galgame 复用近似背景，省下这次作图：%s", composed[:48])  # i18n: keep
                return {"state": "done", "url": similar, "cached": True, "similar": True}

        key = store.prompt_key(kind, composed, cache_scope)
        now = time.time()
        with self._lock:
            job = self._jobs.get(key)
            if job and job.get("state") == "running":
                return {"state": "running", "key": key, "elapsed": round(now - job.get("started", now), 1)}
            if job and job.get("state") == "failed" and now - job.get("finished", 0) < 20:
                return {"state": "failed", "key": key, "reason": job.get("reason", "")}
            self._jobs[key] = {
                "state": "running",
                "kind": kind,
                "scene": str(scene or ""),
                "prompt": prompt[:160],
                "started": now,
                "finished": 0.0,
                "reason": "",
                "url": "",
            }
        self._pool.submit(self._run, key, kind, composed, cache_scope, scope,
                          composed_ref)
        return {"state": "running", "key": key, "elapsed": 0.0}

    def job_status(self, key: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(key)
            return dict(job) if job else None

    def prefetch(self, items: list[Dict[str, str]]) -> None:
        """Warm the cache for a list of ``{"kind", "prompt", "scene"}`` items."""
        for item in items or []:
            try:
                self.request(item.get("kind", "bg"),
                             item.get("prompt", ""),
                             item.get("scene", ""),
                             item.get("character", ""),
                             item.get("scope", ""))
            except Exception:
                continue

    # ------------------------------------------------------------- internals
    def _remember_bg(self, scope: str, prompt: str, url: str) -> None:
        """Keep the newest backgrounds around for near-duplicate reuse."""
        if not prompt or not url:
            return
        scope = str(scope or "")
        with self._lock:
            items = [(s, p, u) for s, p, u in self._recent_bg if not (s == scope and p == prompt)]
            items.insert(0, (scope, prompt, url))
            self._recent_bg = items[: self.RECENT_LIMIT]

    def _similar_bg(self, scope: str, prompt: str) -> str:
        """A recent background from *the same story* close enough to stand in.

        A model describing the same room twice rarely repeats itself word for
        word, yet repainting it costs half a minute of "背景绘制中".
        Backgrounds never cross stories, though: the hallway in 未有's flat is
        not 千雪's engawa. Entries whose file has been trimmed from disk are
        dropped on the way.
        """
        draw = self._config.get("autodraw") or {}
        if not bool(draw.get("reuse_similar", True)):
            return ""
        try:
            ratio = float(draw.get("reuse_ratio") or 0.72)
        except (TypeError, ValueError):
            ratio = 0.72
        scope = str(scope or "")
        with self._lock:
            items = list(self._recent_bg)
        alive: list = []
        found = ""
        for item_scope, old_prompt, url in items:
            name = str(url or "").rsplit("/", 1)[-1]
            if not name or not (GENERATED_DIR / name).is_file():
                continue
            alive.append((item_scope, old_prompt, url))
            if found or item_scope != scope:
                continue
            if scene_similarity(prompt, old_prompt) >= max(0.1, min(0.99, ratio)):
                found = url
        with self._lock:
            self._recent_bg = alive[: self.RECENT_LIMIT]
        return found

    def _compose(self, kind: str, prompt: str, character: str = "") -> str:
        draw = self._config.get("autodraw") or {}
        suffix = str(draw.get("style_suffix") or "").strip()
        if kind == "sprite":
            # ``character`` comes from the story being played. Falling back to
            # the plugin's global character is what used to paint 千雪's cat
            # ears onto 未有's portrait.
            who = str(character or "").strip() or str(
                (self._config.get("character") or {}).get("name") or ""
            )
            # A flat backdrop is what makes the bust usable: the frontend keys
            # it out (see :mod:`plugins.galgame.sprite_cutout`) and stands the
            # character in the corner of the dialogue box — no painted scene
            # behind her and no card frame around her. Asking for the backdrop
            # while *not* keying it would just leave a green rectangle.
            backdrop = _backdrop_phrase(draw) if _cutout_enabled(draw) else ""
            parts = [part for part in (
                who and f"{who}的半身立绘",  # i18n: keep
                prompt,
                backdrop,
                suffix,
            ) if part]
            text = "，".join(parts).replace("，，", "，")
            return text + "，画面中只有角色本人，上半身构图，无文字，无水印"  # i18n: keep
        if kind == "cg":
            # A CG is a finished illustration: give the model the framing hint
            # so it paints one composed picture instead of a wide empty
            # background with two figures dropped into the corner.
            body = "，".join(part for part in (prompt, _CG_FRAMING, suffix) if part)
            return body.replace("，，", "，")
        return f"{prompt}，{suffix}" if suffix else prompt

    def _size_for(self, kind: str) -> str:
        draw = self._config.get("autodraw") or {}
        if kind == "sprite":
            key = "sprite_size"
        elif kind == "cg":
            key = "cg_size"
        else:
            key = "background_size"
        default = {"sprite": "896x1152", "cg": "1344x768"}.get(kind, "1216x832")
        return str(draw.get(key) or default)

    def _run(self, key: str, kind: str, prompt: str,
             cache_scope: str = "", scope: str = "",
             reference_prompt: str = "") -> None:
        draw = self._config.get("autodraw") or {}
        try:
            reference = b""
            if kind == "sprite" and str(reference_prompt or "").strip():
                reference = self._reference_sprite(reference_prompt, cache_scope, draw)
            payload = self._generate(kind, prompt, draw, reference=reference)
            url = self._save(payload, kind, prompt, int(draw.get("max_images") or 0),
                             cache_scope)
            if kind == "bg":
                self._remember_bg(scope, prompt, url)
            with self._lock:
                job = self._jobs.setdefault(key, {})
                job.update(state="done", url=url, finished=time.time(), reason="")
            log.info("galgame 绘图完成: %s -> %s", kind, url)  # i18n: keep
        except Exception as exc:
            reason = str(exc) or type(exc).__name__
            with self._lock:
                job = self._jobs.setdefault(key, {})
                job.update(state="failed", finished=time.time(), reason=reason[:300])
            log.warning("galgame 绘图失败 (%s): %s", kind, reason)  # i18n: keep

    # ------------------------------------------------- diff reference lookup
    def _reference_sprite(self, reference_prompt: str, cache_scope: str,
                          draw: Dict[str, Any]) -> bytes:
        """Bytes of the cached base sprite an expression diff is derived from.

        Diffs are queued alongside the base picture (two draw workers), so the
        reference may not exist yet: in that case the base picture is drawn
        *right here*, synchronously, before the diff proceeds. Whatever
        happens, a diff still renders — worst case it falls back to text-only
        generation inside ``_generate``.
        """
        prompt = str(reference_prompt or "").strip()
        if not prompt:
            return b""
        cached = store.reference_bytes(prompt, cache_scope)
        if cached:
            return cached
        try:
            payload = self._generate("sprite", prompt, draw)
            self._save(payload, "sprite", prompt,
                       int(draw.get("max_images") or 0), cache_scope)
        except Exception as exc:
            log.warning("galgame 表情差分参考图生成失败，回退纯文生图：%s",  # i18n: keep
                        str(exc)[:200])
            return b""
        return store.reference_bytes(prompt, cache_scope) or b""

    def _generate(self, kind: str, prompt: str, draw: Dict[str, Any],
                  reference: bytes = b"") -> Dict[str, Any]:
        """Generate with a graceful fallback.

        Image APIs differ wildly in which sampling knobs they accept
        (seedream rejects ``guidance_scale``, others reject
        ``num_inference_steps``). A rejected optional field must not lose the
        picture, so the request is retried with progressively smaller payloads.
        """
        assert self._client is not None
        model = str(draw.get("model") or "").strip() or None
        size = self._size_for(kind)
        negative = str(draw.get("negative_prompt") or "").strip()
        if kind == "sprite" and _cutout_enabled(draw):
            negative = "，".join(part for part in (negative, _SPRITE_NEGATIVE) if part)
        elif kind == "cg":
            # A CG shows hands, faces and full bodies at illustration scale,
            # so the shared background negatives are not enough.
            negative = "，".join(
                part for part in (negative, _CG_NEGATIVE,
                                  str(draw.get("cg_negative_prompt") or "").strip())
                if part)
        negative = negative or None
        safe_size = {"sprite": "896x1152", "cg": "1344x768"}.get(kind, "1216x832")
        first_attempt = {
            "negative_prompt": negative,
            "image_size": size,
        }
        if _sampling_params_supported(
                model or getattr(self._client, "model", ""),
                getattr(self._client, "base_url", "")):
            first_attempt.update({
                "num_inference_steps": _opt_int(draw.get("num_inference_steps")),
                "guidance_scale": _opt_float(draw.get("guidance_scale")),
            })
        # Seedream / Ark reject these sampling knobs outright. Do not send them
        # even when an old config still contains values: otherwise every single
        # picture wastes a guaranteed 400 round trip before the fallback succeeds.
        attempts = [first_attempt, {"image_size": size}]
        if size != safe_size:
            # Some APIs (MOSS-Image on SiliconFlow, for one) accept only a fixed
            # list of resolutions and reject everything else — including the
            # omission of ``image_size``. Retry once with a known-good size
            # before giving up.
            attempts.append({"image_size": safe_size})
        attempts.append({})
        if reference and kind == "sprite":
            uri = _image_data_uri(reference)
            if uri:
                # Image-to-image attempts first — an expression diff must keep
                # the base sprite's face and outfit. Every variant is retried
                # once more *without* the reference at the end of the chain, so
                # a model that rejects ``image`` still yields a picture.
                attempts = [dict(attempt, image=[uri]) for attempt in attempts[:-1]] + attempts
        last_error: Optional[Exception] = None
        for index, extra in enumerate(attempts):
            try:
                return self._client.generate(prompt, model=model, **extra)
            except Exception as exc:
                last_error = exc
                if index < len(attempts) - 1:
                    log.info("galgame 绘图参数被拒绝，简化后重试（%s）",  # i18n: keep
                             " / ".join(str(exc).splitlines())[:360])
        raise last_error or RuntimeError("绘图失败")  # i18n: keep

    def _save(self, payload: Dict[str, Any], kind: str, prompt: str,
              max_images: int, cache_scope: str = "") -> str:
        url = _first_image_url(payload)
        if not url:
            raise RuntimeError("图片接口没有返回图片地址")  # i18n: keep
        data = _download(url)
        if kind == "sprite":
            # Keep the *uncut* picture: expression diffs are generated
            # image-to-image from this raw chroma-backdrop version, which is
            # a far better reference than a transparent PNG (a model reading
            # transparency usually invents its own backdrop).
            store.save_reference(prompt, data, scope=cache_scope)
            data = self._key_out(data)
        return store.save_generated(kind, prompt, data, max_images=max_images,
                                    scope=cache_scope)

    def _key_out(self, data: bytes) -> bytes:
        """Cut the flat backdrop off a sprite so it can float over the stage.

        Best effort: if the model ignored the flat-backdrop instruction the
        original bytes are kept, and the frontend falls back to a framed card.
        """
        draw = self._config.get("autodraw") or {}
        if not _cutout_enabled(draw):
            return data
        try:
            from .sprite_cutout import cut_out

            keyed = cut_out(data, str(draw.get("sprite_key_color") or DEFAULT_KEY_COLOR))
        except Exception as exc:  # pragma: no cover - keying is optional
            log.warning("galgame 立绘去背失败，保留原图：%s", exc)  # i18n: keep
            return data
        if not keyed:
            log.info("galgame 立绘背景不是纯色，跳过抠图")  # i18n: keep
            return data
        return keyed

    def _job_snapshot(self) -> list[Dict[str, Any]]:
        with self._lock:
            items = []
            for key, job in self._jobs.items():
                items.append({
                    "key": key,
                    "state": job.get("state"),
                    "kind": job.get("kind"),
                    "scene": job.get("scene"),
                    "url": job.get("url"),
                    "reason": job.get("reason"),
                    "elapsed": round(time.time() - float(job.get("started") or time.time()), 1),
                })
            items.sort(key=lambda item: item["elapsed"])
            return items[:12]


def _cutout_enabled(draw: Dict[str, Any]) -> bool:
    return bool(draw.get("sprite_cutout", True))


def _image_data_uri(data: bytes) -> str:
    """Wrap raw image bytes as a ``data:`` URI (Ark rejects bare base64)."""
    if not data:
        return ""
    from .store import _ext_from_bytes
    mime = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}.get(
        _ext_from_bytes(data), "image/png")
    return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")


def _backdrop_phrase(draw: Dict[str, Any]) -> str:
    """The flat chroma backdrop a sprite is painted on.

    The key colour comes from the config so the prompt and
    :mod:`plugins.galgame.sprite_cutout` always agree on what to erase.
    """
    hex_color = str(draw.get("sprite_key_color") or DEFAULT_KEY_COLOR).strip()
    name = _KEY_COLOR_NAMES.get(hex_color.lstrip("#").lower(), "单色")  # i18n: keep
    return (  # i18n: keep
        f"纯{name}（{hex_color}）纯色背景，背景完全均匀、无渐变、无阴影、"
        "无景物、无地面投影"
    )


def _sampling_params_supported(model: Any, base_url: Any = "") -> bool:
    """Whether the endpoint accepts Kolors-style sampling knobs.

    Ark's Seedream API returns HTTP 400 for ``guidance_scale`` (and some
    versions also reject ``num_inference_steps``). Filter them before the
    first request instead of relying on a guaranteed-failing retry.
    """
    model_name = str(model or "").lower()
    endpoint = str(base_url or "").lower()
    return not ("seedream" in model_name or "volces.com" in endpoint
                or "ark.cn-beijing" in endpoint)


def _opt_int(value: Any) -> Optional[int]:
    try:
        number = int(value)
        return number if number > 0 else None
    except (TypeError, ValueError):
        return None


def _opt_float(value: Any) -> Optional[float]:
    try:
        number = float(value)
        return number if number > 0 else None
    except (TypeError, ValueError):
        return None


def _first_image_url(payload: Dict[str, Any]) -> str:
    data = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                for field in ("url", "image_url", "b64_json"):
                    value = str(item.get(field) or "").strip()
                    if value.startswith("http"):
                        return value
    images = payload.get("images") if isinstance(payload, dict) else None
    if isinstance(images, list) and images:
        first = images[0]
        if isinstance(first, str) and first.startswith("http"):
            return first
    return ""


def _download(url: str, timeout: float = 120.0) -> bytes:
    import httpx

    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        resp = client.get(url)
        resp.raise_for_status()
        data = resp.content
    if not data:
        raise RuntimeError("下载到的图片为空")  # i18n: keep
    return data
