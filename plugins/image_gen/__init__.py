"""``image_gen`` plugin — AI 图片创作（文生图 / 图生图）。

参考 ``MCP_Image_Generation`` 的实现，直接对接 SiliconFlow 兼容的
``/v1/images/generations`` 接口，注册一个 ``generate_image`` 工具：

* 支持文生图（Kolors 等）与图生图（Qwen-Image / Qwen-Image-Edit）。
* 生成的图片会下载到 ``data/plugin_data/image_gen/images/`` 持久化。
* 发送时自动适配前端：QQ 会话直接发图；WebUI 走 ``file_share`` 返回
  Markdown 图片链接；都没有时退回本地路径 / 原始 URL。

凭证优先读配置，其次回退到 ``IMAGE_API_KEY`` / ``IMAGE_BASE_URL`` /
``IMAGE_MODEL`` 环境变量，方便复用已有的 MCP 配置。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("image_gen")

import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.plugin import Plugin, PluginContext
from src.tools import ToolDef
from src.commands import Command

from . import store
from .client import ImageClient, ImageGenError
from .config import load_config

from src.logger import get_logger

log = get_logger("image_gen")


class _NoticeFields(dict):
    """Format mapping that leaves unknown ``{placeholders}`` untouched."""

    def __missing__(self, key: str) -> str:
        return '{' + key + '}'


def _render_notice(template: str, model: str) -> str:
    """Fill ``{model}`` in a notice template; never raises.

    A malformed template (stray brace, bad format spec) falls back to the raw
    text so a typo in the config can't break ``/img``.
    """
    try:
        text = template.format_map(_NoticeFields(model=model or ''))
    except Exception:
        text = template
    return text.strip()


class ImageGenPlugin(Plugin):
    name = "image_gen"
    description = _i18n_t("image_gen_2e3a7a1a54", "AI 图片创作：文生图 / 图生图（SiliconFlow 兼容接口）")
    help_icon = "🎨"
    help_title = _i18n_t("image_gen_8def0d0f71", "绘图")

    def __init__(self):
        self._ctx: Optional[PluginContext] = None
        self._cfg: Dict[str, Any] = {}
        self._client: Optional[ImageClient] = None
        self._models_cache: Optional[List[Dict[str, Any]]] = None
        self._models_cache_at: float = 0.0

    # -------------------------------------------------------------- lifecycle

    def on_load(self, ctx: PluginContext):
        self._ctx = ctx
        ctx.add_cli_argument(
            '--image-model', type=str, default=None,
            help=_i18n_t("image_gen_7a9eadfaa7", '覆盖 image_gen 使用的图片模型名'),
        )
        ctx.add_cli_argument(
            '--no-image-gen', action='store_true',
            help=_i18n_t("image_gen_74c5c52844", '禁用 image_gen 的 generate_image 工具'),
        )
        ctx.hook_manager.on('app:startup', self._on_startup)
        log.info(_i18n_t("image_gen_ec36ab9b9b", "image_gen plugin loaded (AI 图片创作)"))

    def on_config_reload(self, ctx: PluginContext):
        self._cfg = load_config()
        self._client = self._build_client()
        self._models_cache = None
        self._models_cache_at = 0.0
        # 重新注册工具与命令，让热重载也能拿到新增的 list_image_models 等改动。
        if self._cfg.get('enabled', True) and self._cfg.get('tools', True):
            try:
                self._register(ctx.tool_registry)
            except Exception as exc:
                log.error(_i18n_t("image_gen_eec907c539", "重新注册工具失败: {0}", (exc)))
        log.info(_i18n_t("image_gen_26e3becfda", "配置已重载"))

    def _on_startup(self, **kwargs: Any):
        args = kwargs.get('args')
        self._cfg = load_config()
        if not self._cfg.get('enabled', True):
            log.warning(_i18n_t("image_gen_fa0f06c359", "插件已在配置中禁用"))
            return
        model_override = getattr(args, 'image_model', None)
        self._client = self._build_client(model_override=model_override)

        if getattr(args, 'no_image_gen', False) or not self._cfg.get('tools', True):
            return

        tool_registry = kwargs.get('tool_registry') or self._ctx.tool_registry
        self._register(tool_registry)

    # --------------------------------------------------------------- register

    def _register(self, tool_registry: Any) -> None:
        tool_registry.register(ToolDef(
            name="generate_image",
            description=(
                _i18n_t("image_gen_66774270a7", "根据文字提示词创作图片（文生图），或传入 image（本地路径、http(s) 链接或 data URI）"
                "修改已有图片（图生图，需模型支持）。生成的图片始终保存到本地 "
                "data/plugin_data/image_gen/images/；在 QQ 会话中直接发图，在 WebUI "
                "中会返回 Markdown 图片链接，你必须把该 Markdown 原样放进回复里发送给用户。")
            ),
            parameters={"type": "object", "properties": {
                "prompt": {
                    "type": "string",
                    "description": _i18n_t("image_gen_aac1bae404", "描述想要画出的画面或修改要求（图生图时说明怎么改）"),
                },
                "image": {
                    "anyOf": [
                        {"type": "string"},
                        {"type": "array", "items": {"type": "string"}},
                    ],
                    "description": _i18n_t(
                        "image_gen_3c81c2f164",
                        "参考图（图生图，需模型支持）：本地图片路径、http(s) 图片链接或 data URI；"
                        "也可传数组做多图参考。本地路径会自动转成 base64 发送。",
                    ),
                },
                "model": {
                    "type": "string",
                    "description": (
                        _i18n_t("image_gen_a410191571", "可选，覆盖默认模型。图生图需选用支持编辑的模型"
                        "（如 doubao-seedream 系列）。可用 list_image_models 查询支持的模型。")
                    ),
                },
                "negative_prompt": {
                    "type": "string",
                    "description": _i18n_t("image_gen_f44ae0ff55", "负面提示词：画面中不希望出现的元素"),
                },
                "image_size": {
                    "type": "string",
                    "description": (
                        _i18n_t("image_gen_e5882672b1", '分辨率 "宽x高"。Kolors 推荐 1024x1024、960x1280、'
                        "768x1024；Qwen-Image 推荐 1328x1328、1664x928 等")
                    ),
                },
                "batch_size": {
                    "type": "integer",
                    "description": _i18n_t("image_gen_2d554ab2dc", "生成张数（1-4，仅 Kolors）"),
                },
                "seed": {
                    "type": "integer",
                    "description": _i18n_t("image_gen_0d313e8d10", "随机种子，便于复现同一张图（≤ 9999999999）"),
                },
                "num_inference_steps": {
                    "type": "integer",
                    "description": _i18n_t("image_gen_1d8ba24b31", "推理步数（1-100，越高通常越精细）"),
                },
                "guidance_scale": {
                    "type": "number",
                    "description": _i18n_t("image_gen_d68d9ab1b1", "提示词贴合度（≤ 20，仅 Kolors）"),
                },
            }, "required": ["prompt"]},
            handler=self._tool_generate,
        ), owner=self)

        tool_registry.register(ToolDef(
            name="list_image_models",
            description=(
                _i18n_t("image_gen_745679a74e", "查询当前图片接口（{base_url}/models）支持的模型列表，"
                "返回模型 id 及状态。可在调用 generate_image 前用它确认可用的"
                "模型名，再填入 model 参数。")
            ),
            parameters={"type": "object", "properties": {
                "keyword": {
                    "type": "string",
                    "description": (
                        _i18n_t("image_gen_1a2d887d97", "可选，按关键词过滤模型 id/name，例如 seedream、kolors。"
                        "不传则按配置的 models.filter 过滤（默认不过滤）。")
                    ),
                },
                "limit": {
                    "type": "integer",
                    "description": _i18n_t("image_gen_ab67180cc4", "最多返回多少个模型，默认 50。"),
                },
                "refresh": {
                    "type": "boolean",
                    "description": _i18n_t("image_gen_226034027b", "是否忽略缓存强制重新拉取，默认 false。"),
                },
            }},
            handler=self._tool_list_models,
        ), owner=self)

        self._ctx.command_registry.register(Command(
            name="image_models",
            description=_i18n_t("image_gen_d5e21112cf", "列出图片接口支持的模型"),
            handler=self._command_image_models,
            aliases=["imgmodels", "imodels"],
            usage=_i18n_t("image_gen_4b1b3e395d", "[关键词]"),
            examples=["/image_models seedream"],
            permission="admin",
        ), owner=self)

        self._ctx.command_registry.register(Command(
            name="image",
            description=_i18n_t("image_gen_2f640bfd4a", "用文字生成图片"),
            handler=self._command_image,
            aliases=["draw", "img"],
            usage=_i18n_t("image_gen_14a7fb50b1", "<提示词>"),
            examples=[_i18n_t("image_gen_6dab2e52d2", "/image 一只戴着围巾的柴犬，水彩风")],
            note=_i18n_t("image_gen_20b6694043", "生成通常需要几十秒，请耐心等待。"),
            permission="public",
            # Generation takes tens of seconds; frontends announce this first so
            # the user knows the bot is working rather than stuck. Skipped when
            # no prompt was given (that call just returns a usage line).
            pending_notice=self._image_pending_notice,
        ), owner=self)

    # ----------------------------------------------------------------- helpers

    def _build_client(self, model_override: Optional[str] = None) -> ImageClient:
        api = self._cfg.get('api', {}) or {}
        model = model_override or api.get('model') or 'Kwai-Kolors/Kolors'
        return ImageClient(
            api_key=api.get('api_key', ''),
            base_url=api.get('base_url') or 'https://api.siliconflow.cn/v1',
            model=model,
            timeout=float(api.get('timeout', 180) or 180),
        )

    def _ensure_client(self) -> ImageClient:
        if self._client is None:
            if not self._cfg:
                self._cfg = load_config()
            self._client = self._build_client()
        return self._client

    def _find_qq_adapter(self) -> Any:
        pm = getattr(self._ctx, 'plugin_manager', None) if self._ctx else None
        if pm is None:
            return None
        for plugin in pm.plugins:
            if getattr(plugin, 'name', '') == 'qq_adapter':
                return getattr(plugin, '_adapter', None)
        return None

    def _find_file_share(self) -> Any:
        pm = getattr(self._ctx, 'plugin_manager', None) if self._ctx else None
        if pm is None:
            return None
        for plugin in pm.plugins:
            if getattr(plugin, 'name', '') == 'file_share':
                return plugin
        return None

    def _deliver(self, path: Path, source_url: Optional[str]) -> Dict[str, str]:
        """Deliver one saved image; returns ``{kind, text}``."""
        delivery = self._cfg.get('delivery', {}) or {}

        if delivery.get('send_to_qq', True):
            adapter = self._find_qq_adapter()
            if adapter is not None:
                chat = adapter.current_chat()
                if chat is not None:
                    from src.media_delivery import recently_delivered, mark_delivered
                    if recently_delivered(path):
                        return {"kind": "qq", "text": _i18n_t("image_gen_7a8c3e2b1d", "该图片刚才已经发送过了，无需重复发送。")}
                    ok = adapter.send_image(chat, str(path), path.name)
                    if ok:
                        mark_delivered(path)
                    return {
                        "kind": "qq",
                        "text": (
                            _i18n_t("image_gen_9f2e1c4a5b", "图片已直接发送给用户，请勿再次发送。")
                            if ok else _i18n_t("image_gen_e767d34c78", "发送失败")
                        ),
                    }

        file_share = self._find_file_share()
        if file_share is not None:
            try:
                md = file_share.markdown_for(str(path), path.name, as_image=True)
                return {"kind": "markdown", "text": md}
            except Exception as exc:
                log.warning(_i18n_t("image_gen_44b1f6d3ef", "file_share 托管失败，回退: %s"), exc)

        # 图片已经落盘；没有 file_share 时优先返回本地路径，而不是会过期的远程 URL。
        return {"kind": "path", "text": str(path)}

    def _run(self, prompt: str, model: Optional[str] = None,
             **params: Any) -> Dict[str, Any]:
        client = self._ensure_client()
        defaults = self._cfg.get('defaults', {}) or {}
        merged = {k: v for k, v in params.items() if v is not None}
        for key, value in defaults.items():
            merged.setdefault(key, value)

        input_cfg = self._cfg.get('input', {}) or {}
        try:
            max_input_bytes = int(input_cfg.get('max_bytes', 20971520) or 0)
        except (TypeError, ValueError):
            max_input_bytes = 20971520
        data = client.generate(prompt, model=model,
                               max_input_bytes=max_input_bytes, **merged)

        delivery = self._cfg.get('delivery', {}) or {}
        max_bytes = int(delivery.get('max_bytes', 0) or 0)
        timeout = float((self._cfg.get('api', {}) or {}).get('timeout', 180) or 180)

        results: List[Dict[str, Any]] = []
        # SiliconFlow 返回 {"images": [...]}；OpenAI / 火山 Ark 兼容接口返回
        # {"data": [{"url": ...}]}，两种都兼容一下。
        raw_images = data.get('images')
        if raw_images is None:
            raw_images = data.get('data')
        for img in raw_images or []:
            url: Optional[str] = None
            b64: Optional[str] = None
            if isinstance(img, dict):
                url = img.get('url') or None
                b64 = img.get('b64_json') or None
            elif isinstance(img, str):
                if img.startswith(('http://', 'https://')):
                    url = img
                else:
                    b64 = img
            if not url and not b64:
                continue
            try:
                if url:
                    path = store.download(url, timeout=timeout, max_bytes=max_bytes)
                else:
                    path = store.save_base64(b64 or "", max_bytes=max_bytes)
            except Exception as exc:
                results.append({"error": str(exc)})
                continue
            delivered = self._deliver(path, url)
            results.append({
                "path": str(path),
                "url": url,
                "kind": delivered["kind"],
                "text": delivered["text"],
            })

        return {
            "results": results,
            "seed": data.get('seed'),
            "timings": data.get('timings'),
        }

    # ---------------------------------------------------------------- models

    def _fetch_models(self, refresh: bool = False) -> List[Dict[str, Any]]:
        """Return the model list, honouring the ``models.cache_ttl`` cache."""
        models_cfg = self._cfg.get('models', {}) or {}
        try:
            ttl = float(models_cfg.get('cache_ttl', 300) or 0)
        except (TypeError, ValueError):
            ttl = 300.0

        now = time.time()
        if (
            not refresh
            and self._models_cache is not None
            and ttl > 0
            and now - self._models_cache_at < ttl
        ):
            return self._models_cache

        models = self._ensure_client().list_models()
        self._models_cache = models
        self._models_cache_at = now
        return models

    def _filter_models(self, models: List[Dict[str, Any]],
                       keyword: Optional[str] = None) -> List[Dict[str, Any]]:
        models_cfg = self._cfg.get('models', {}) or {}
        keywords = [
            str(k).strip().lower()
            for k in (models_cfg.get('filter') or [])
            if str(k).strip()
        ]
        if keyword and str(keyword).strip():
            keywords.append(str(keyword).strip().lower())
        if not keywords:
            return models

        matched: List[Dict[str, Any]] = []
        for model in models:
            haystack = f"{model.get('id', '')} {model.get('name', '')}".lower()
            if any(k in haystack for k in keywords):
                matched.append(model)
        return matched

    def list_models(self, keyword: Optional[str] = None,
                    limit: int = 50, refresh: bool = False) -> Dict[str, Any]:
        """Public helper: fetch + filter the model list."""
        models = self._fetch_models(refresh=refresh)
        filtered = self._filter_models(models, keyword=keyword)
        try:
            count = int(limit)
        except (TypeError, ValueError):
            count = 50
        if count <= 0:
            count = 50
        return {
            "total": len(models),
            "matched": len(filtered),
            "shown": min(count, len(filtered)),
            "models": [
                {
                    "id": m.get("id") or m.get("name"),
                    "name": m.get("name"),
                    "status": m.get("status"),
                    "domain": m.get("domain"),
                }
                for m in filtered[:count]
            ],
        }

    def _format_models(self, keyword: Optional[str] = None,
                       limit: int = 50, refresh: bool = False) -> str:
        outcome = self.list_models(keyword=keyword, limit=limit, refresh=refresh)
        if outcome["total"] == 0:
            return _i18n_t("image_gen_c224f242b9", "模型列表为空，接口没有返回任何模型。")
        if outcome["matched"] == 0:
            kw = (keyword or "").strip()
            hint = _i18n_t("image_gen_e2492320e9", "关键词「{0}」", (kw)) if kw else _i18n_t("image_gen_bf67bb21e2", "当前过滤条件")
            return (
                _i18n_t("image_gen_6288972bea", "接口共返回 {0} 个模型，但没有匹配 {1} 的。可换关键词，或调用 list_image_models 不带关键词查看全部。", (outcome['total']), (hint))
            )

        lines = [
            _i18n_t("image_gen_9e2fbcb3ae", "接口共返回 {0} 个模型，筛选后 {1} 个，显示前 {2} 个：", (outcome['total']), (outcome['matched']), (outcome['shown']))
        ]
        for model in outcome["models"]:
            mid = model.get("id") or "?"
            status = model.get("status")
            suffix = f"  [{status}]" if status else ""
            lines.append(f"- {mid}{suffix}")
        if outcome["matched"] > outcome["shown"]:
            rest = outcome["matched"] - outcome["shown"]
            lines.append(_i18n_t("image_gen_ca2c6b4b32", "……还有 {0} 个，可用关键词过滤或调大 limit。", (rest)))
        return "\n".join(lines)

    # ------------------------------------------------------------------- tool

    def _tool_generate(self, prompt: str, model: Optional[str] = None,
                       negative_prompt: Optional[str] = None,
                       image_size: Optional[str] = None,
                       batch_size: Optional[int] = None,
                       seed: Optional[int] = None,
                       num_inference_steps: Optional[int] = None,
                       guidance_scale: Optional[float] = None,
                       cfg: Optional[float] = None,
                       image: Any = None,
                       image2: Any = None,
                       image3: Any = None) -> str:
        try:
            outcome = self._run(
                prompt, model=model,
                negative_prompt=negative_prompt,
                image_size=image_size,
                batch_size=batch_size,
                seed=seed,
                num_inference_steps=num_inference_steps,
                guidance_scale=guidance_scale,
                cfg=cfg,
                image=image,
                image2=image2,
                image3=image3,
            )
        except ImageGenError as exc:
            return _i18n_t("image_gen_c888e7f72a", "生成图片失败：{0}", (exc))
        except Exception as exc:
            return _i18n_t("image_gen_c888e7f72a", "生成图片失败：{0}", (exc))

        results = outcome["results"]
        ok = [r for r in results if "error" not in r]
        if not ok:
            detail = results[0]["error"] if results else _i18n_t("image_gen_781bc8b2f3", "接口未返回图片")
            return _i18n_t("image_gen_c888e7f72a", "生成图片失败：{0}", (detail))

        sent = [r for r in ok if r["kind"] == "qq" and r["text"] == "已发送"]
        markdown = [r["text"] for r in ok if r["kind"] in ("markdown", "url")]

        lines: List[str] = []
        if sent and len(sent) == len(ok):
            lines.append(_i18n_t("image_gen_03c21c6597", "已生成 {0} 张图片并通过 QQ 发送给用户。", (len(ok))))
        elif sent:
            lines.append(_i18n_t("image_gen_92bb12f014", "已生成 {0} 张图片，其中 {1} 张已通过 QQ 发送。", (len(ok)), (len(sent))))
        else:
            lines.append(_i18n_t("image_gen_4eeffb399f", "已生成 {0} 张图片。", (len(ok))))

        if markdown:
            lines.append(_i18n_t("image_gen_1771e776a2", "请把下面这些行原样放进你的回复发送给用户："))
            lines.extend(markdown)

        saved_paths = [r["path"] for r in ok if r.get("path")]
        if saved_paths:
            lines.append(_i18n_t("image_gen_aa1d161449", "本地保存路径："))
            lines.extend(f"- {p}" for p in saved_paths)

        if outcome.get("seed") is not None:
            lines.append(f"(seed: {outcome['seed']})")
        for record in results:
            if "error" in record:
                lines.append(_i18n_t("image_gen_b6da6570c9", "有 1 张保存失败：{0}", (record['error'])))
        return "\n".join(lines)

    def _tool_list_models(self, keyword: Optional[str] = None,
                          limit: int = 50,
                          refresh: bool = False) -> str:
        try:
            return self._format_models(
                keyword=keyword, limit=limit, refresh=refresh,
            )
        except ImageGenError as exc:
            return _i18n_t("image_gen_17eb099d75", "获取模型列表失败：{0}", (exc))
        except Exception as exc:
            return _i18n_t("image_gen_17eb099d75", "获取模型列表失败：{0}", (exc))

    # --------------------------------------------------------------- command

    def _image_pending_notice(self, args: List[str]) -> Optional[str]:
        """The "hold on, this takes a while" line sent before generating.

        Returns ``None`` for an empty prompt: that call fails fast with a usage
        hint, so a wait notice would be noise.

        Two configurable lines are joined with a newline:

        ``notice.pending``
            the "please wait" text (empty disables it);
        ``notice.model``
            a ``{model}`` template naming the model doing the work, e.g.
            ``本次将使用模型：{model} 执行任务``. Skipped when empty *or* when
            the effective model name cannot be resolved.

        Both templates accept ``{model}``; unknown placeholders are left as-is
        instead of raising.
        """
        if not " ".join(args).strip():
            return None
        if not self._cfg:
            self._cfg = load_config()
        notice = self._cfg.get('notice', {}) or {}
        model = self._notice_model()
        lines: List[str] = []
        for key in ('pending', 'model'):
            template = str(notice.get(key, '') or '').strip()
            if not template:
                continue
            if key == 'model' and not model:
                # Nothing sensible to name - don't print a blank model slot.
                continue
            rendered = _render_notice(template, model)
            if rendered:
                lines.append(rendered)
        return "\n".join(lines) or None

    def _notice_model(self) -> str:
        """The model name a generation would use right now, or ``""``."""
        try:
            return str(self._ensure_client().model or '').strip()
        except Exception as exc:  # pragma: no cover - defensive
            log.warning(_i18n_t("image_gen_7381e23cdc", "无法解析图片模型名，跳过模型提示: %s"), exc)
            return ""

    def _usage(self, name: str) -> str:
        from src.command_help import usage_for_owner

        return usage_for_owner(self._ctx, name, _i18n_t("image_gen_9060beefd1", "用法：/{0}", (name)))

    def _command_image(self, args: List[str]) -> str:
        prompt = " ".join(args).strip()
        if not prompt:
            return self._usage("image")
        try:
            outcome = self._run(prompt)
        except ImageGenError as exc:
            return _i18n_t("image_gen_c888e7f72a", "生成图片失败：{0}", (exc))
        except Exception as exc:
            return _i18n_t("image_gen_c888e7f72a", "生成图片失败：{0}", (exc))

        results = outcome["results"]
        ok = [r for r in results if "error" not in r]
        if not ok:
            detail = results[0]["error"] if results else _i18n_t("image_gen_781bc8b2f3", "接口未返回图片")
            return _i18n_t("image_gen_c888e7f72a", "生成图片失败：{0}", (detail))

        lines = [_i18n_t("image_gen_220b2152c0", "已生成 {0} 张图片：", (len(ok)))]
        for record in ok:
            if record["kind"] in ("markdown", "url"):
                lines.append(record["text"])
            else:
                lines.append(record["path"])
        if outcome.get("seed") is not None:
            lines.append(f"(seed: {outcome['seed']})")
        return "\n".join(lines)

    def _command_image_models(self, args: List[str]) -> str:
        keyword = " ".join(args).strip() or None
        return self._format_models(keyword=keyword, limit=50)
