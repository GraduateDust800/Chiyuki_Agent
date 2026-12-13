"""``gif_reader`` plugin — let the model actually read animated images.

A vision model that is handed a GIF usually only sees its first frame. This
plugin subscribes to the generic ``image:expand`` hook (emitted by the core for
every image that reaches a model), splits the animation into a handful of
evenly sampled still frames, and prepends a short hint telling the model that
the following pictures are consecutive frames of one animation.

Because the hook lives in the core image pipeline, the behaviour is identical
on QQ, the WebUI, the CLI, tool-provided images, and the "describe it with the
vision model" path used by text-only main models. Static pictures are never
touched.

Config: ``plugins/config/gif_reader/config.yaml``.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("gif_reader")

from typing import Any, Dict, Optional

from src.i18n import get_i18n
from src.logger import get_logger
from src.plugin import Plugin, PluginContext

from .config import load_config
from .decoder import expand

log = get_logger("gif_reader")

_DEFAULT_HINT = (
    _i18n_t("gif_reader_5a1acaea03", "【{kind_label} 动图】这是一段 {kind_label} 动画（不是静态图片）："
    "共 {total_frames} 帧，{duration}，{loop}。"
    "下面按时间顺序给出等间隔抽取的 {frames} 帧，"
    "请把这几帧当作连续的动画画面来理解。")
)

# Used on the text-only path: the frames go to the vision model and only its
# single combined description reaches the chat model.
_DEFAULT_HINT_DESCRIBE = (
    _i18n_t("gif_reader_3a425420e9", "【{kind_label} 动图】这是一段 {kind_label} 动画（不是静态图片）："
    "共 {total_frames} 帧，{duration}，{loop}。"
    "已按时间顺序抽取 {frames} 帧交给视觉模型，下面是整段动画的整体描述。")
)


class GifReaderPlugin(Plugin):
    name = "gif_reader"
    description = _i18n_t("gif_reader_67d1f54303", "动图阅读：把 GIF / APNG / WebP 拆成静态帧并告诉模型这是动图（全局生效）")
    help_icon = "🎞️"
    help_title = _i18n_t("gif_reader_8e3a72e1e3", "动图阅读")

    def __init__(self):
        self._ctx: Optional[PluginContext] = None
        self._cfg: Dict[str, Any] = {}
        self._i18n: Any = None

    # -------------------------------------------------------------- lifecycle

    def on_load(self, ctx: PluginContext):
        self._ctx = ctx
        self._cfg = load_config()
        self._i18n = get_i18n(self._language(), plugin_name=self.name)
        # Registered in on_load (not app:startup) so enabling the plugin at
        # runtime in the WebUI panel takes effect immediately.
        ctx.hook_manager.on("image:expand", self._on_image_expand, owner=self)
        log.info(_i18n_t("gif_reader_e8903a27c8", "GIF reader plugin loaded (动图 → 静态帧)"))

    def on_config_reload(self, ctx: PluginContext):
        self._cfg = load_config()
        self._i18n = get_i18n(self._language(), plugin_name=self.name)
        log.info(_i18n_t("gif_reader_e290646a86", "动图阅读配置已重载"))

    # ------------------------------------------------------------------ hooks

    def _on_image_expand(self, ref: str = "", platform: str = "",
                         purpose: str = "model", **_kwargs: Any
                         ) -> Optional[Dict[str, Any]]:
        if not self._cfg.get("enabled", True):
            return None
        if purpose == "describe" and not self._cfg.get("describe_frames", True):
            return None
        platforms = self._cfg.get("platforms") or []
        if platforms and str(platform or "") not in {str(item) for item in platforms}:
            return None
        try:
            limit = None
            if purpose == "describe":
                limit = self._cfg.get("describe_max_frames")
            result = expand(ref, self._cfg, max_frames=limit, purpose=purpose)
        except Exception:
            log.exception(_i18n_t("gif_reader_7e504b95cf", "动图拆帧失败: %s"), str(ref)[:120])
            return None
        if result is None:
            return None
        log.debug(_i18n_t("gif_reader_0c89be35a0", "动图展开: %s -> %d/%d 帧 (%s, %.1fs)"),
                  str(ref)[:80], result.sampled_frames, result.total_frames,
                  result.kind, result.duration_seconds)
        return {
            "refs": result.refs,
            "text": self._hint(result, purpose),
            "kind": result.kind,
        }

    # ---------------------------------------------------------------- helpers

    def _language(self) -> str:
        configured = str(self._cfg.get("language") or "").strip()
        if configured:
            return configured
        app_config = getattr(self._ctx, "app_config", None) if self._ctx else None
        return str(getattr(app_config, "language", "") or "zh-CN")

    def _t(self, key: str, default: str, **kwargs: Any) -> str:
        try:
            if self._i18n is not None:
                return self._i18n.t(key, default, **kwargs)
        except Exception:  # pragma: no cover - i18n must never break a turn
            pass
        try:
            return default.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            return default

    def _hint(self, result: Any, purpose: str = "model") -> str:
        if result.duration_seconds > 0:
            duration = self._t(
                "gif_duration", _i18n_t("gif_reader_e3f0bfb8f9", "总时长约 {seconds} 秒"),
                seconds=f"{result.duration_seconds:.1f}")
        else:
            duration = self._t("gif_duration_unknown", _i18n_t("gif_reader_7fc817086e", "时长未知"))
        loop_text = self._t(
            "gif_loop_forever" if result.loop_forever else "gif_loop_once",
            _i18n_t("gif_reader_40d9cb2d8e", "循环播放") if result.loop_forever else _i18n_t("gif_reader_69fdff9e91", "只播放一次"),
        )
        fields = {
            "kind_label": result.kind_label,
            "total_frames": result.total_frames,
            "duration": duration,
            "loop": loop_text,
            "frames": result.sampled_frames,
        }
        if purpose == "describe":
            # The frames are NOT attached to this prompt: they went to the
            # vision model, which returns one combined description. Saying
            # "the following frames ..." here would describe pictures the
            # chat model never receives.
            return self._t("gif_hint_describe", _DEFAULT_HINT_DESCRIBE,
                           **fields)
        template = str(self._cfg.get("prompt") or "").strip()
        if not template:
            # The i18n lookup formats the template with the placeholders.
            return self._t("gif_hint", _DEFAULT_HINT, **fields)
        try:
            return template.format(**fields)
        except (KeyError, IndexError, ValueError):
            return template
