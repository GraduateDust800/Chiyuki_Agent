"""``galgame`` plugin — 一部能玩、会画画的日系视觉小说。

和「日常」「陪伴」模式不同，这不是聊天界面里的一段文本，而是插件自己的
一整套前端：全屏舞台、对话框、选项、存档、后台音乐与音效、加载转场，以及
用 ``image_gen`` 现场绘制的背景和立绘。

结构：

* :mod:`plugins.galgame.server`   — 独立端口的 FastAPI + Vue 3 单页前端；
* :mod:`plugins.galgame.story`    — JSON 剧本的加载 / 校验 / 遍历；
* :mod:`plugins.galgame.autodraw` — 背景与立绘的后台生成队列（复用 image_gen
  的凭证，按 prompt 哈希永久缓存）；
* :mod:`plugins.galgame.audio`    — 音效表（蔚蓝档案素材 + 合成兜底）；
* :mod:`plugins.galgame.llm`      — ``free`` 节点的自由对话回合、AI 即兴续写，
  以及「让 AI 想几个」的玩家行动建议。

默认端口 8096，启动 Agent 后访问 ``http://127.0.0.1:8096/`` 即可。也可以
用 ``/galgame`` 命令查看地址、抓取音效包或开关服务。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("galgame")

import json
import threading
from typing import Any, Dict, List, Optional

from src.commands import Command
from src.plugin import Plugin, PluginContext
from src.tools import ToolDef

from . import memory as memory_mod
from src.logger import get_logger

from . import authoring as authoring_mod
from . import store as store_mod
from . import story as story_mod
from .audio import fetch_pack
from .autodraw import EMOTION_PROMPTS, AutoDraw
from .config import (AUDIO_DIR, DATA_DIR, GENERATED_DIR, REPLAYS_DIR, SAVES_DIR,
                     STATIC_DIR, TTS_DIR, load_config, normalise_language)
from .llm import GalgameLLM
from .server import GalgameServer, ensure_frontend_ready
from .store import generated_index, list_saves, load_settings
from .tts import GalgameTTS

log = get_logger("galgame")

_DEFAULT_SPRITE_PROMPT = (  # i18n: keep
    "银白色及腰长发，毛茸茸的猫耳，耳尖一小撮浅灰绒毛，蓝紫色清澈眼睛，"
    "浅色和风小短裙（白底淡蓝紫碎花），层层荷叶边，红色铃铛项圈与金色小铃铛，"
    "头发上别着白色小花与红色流苏发饰，日系动画立绘，干净构图"
)


class GalgameRuntime:
    """Everything the HTTP layer needs, independent of the plugin lifecycle."""

    def __init__(self, config: Dict[str, Any], main_model_config: Any = None):
        for directory in (DATA_DIR, SAVES_DIR, GENERATED_DIR, AUDIO_DIR, TTS_DIR,
                          REPLAYS_DIR):
            try:
                directory.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass
        self.config = config
        self._story_cache: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._persona_cache: Dict[str, str] = {}
        self.autodraw = AutoDraw(config)
        self.llm = GalgameLLM(config, main_model_config)
        self.tts = GalgameTTS(config)
        self.server: Optional[GalgameServer] = None

    # ------------------------------------------------------------------ story
    def story_id(self) -> str:
        return str((self.config.get("story") or {}).get("default") or "default")

    def find_story(self, story_id: str) -> Optional[Dict[str, Any]]:
        """Load one story by id, without falling back to the default."""
        target = str(story_id or "").strip()
        if not target:
            return None
        with self._lock:
            cached = self._story_cache.get(target)
        if cached is not None:
            return cached
        data = story_mod.load_story(target)
        if data is not None:
            self._merge_dynamic(target, data)
            with self._lock:
                self._story_cache[target] = data
        return data

    def _merge_dynamic(self, story_id: str, data: Dict[str, Any]) -> None:
        try:
            improvised = store_mod.load_dynamic(story_id)
        except Exception:
            improvised = {}
        if improvised:
            data.setdefault("nodes", {}).update(improvised)

    def story(self, story_id: str = "") -> Dict[str, Any]:
        target = str(story_id or self.story_id())
        found = self.find_story(target)
        if found is None and not str(story_id or "").strip():
            found = self.find_story("default")
        if found is not None:
            return found
        return {  # i18n: keep
            "id": target, "title": target, "subtitle": "", "start": "",
            "affection_max": 20, "nodes": {}, "warnings": ["剧本为空"],
        }

    def story_node(self, story_id: str, node_id: str) -> Optional[Dict[str, Any]]:
        return (self.story(story_id).get("nodes") or {}).get(node_id)

    def story_list(self) -> List[Dict[str, Any]]:
        return story_mod.list_stories()

    def invalidate(self) -> None:
        with self._lock:
            self._story_cache.clear()

    # -------------------------------------------------------------- character
    def _persona_text(self, story: Dict[str, Any]) -> str:
        raw = story.get("character") or {}
        text = str(raw.get("persona") or "").strip()
        if text:
            return text
        persona_id = str(raw.get("persona_id") or "").strip()
        if not persona_id:
            return ""
        with self._lock:
            cached = self._persona_cache.get(persona_id)
        if cached is not None:
            return cached
        text = ""
        try:
            from src.personas import get_persona

            persona = get_persona(persona_id) or {}
            text = str(persona.get("system_prompt") or "").strip()
            # Character cards carry tool/format instructions that would only
            # confuse a visual-novel prompt; keep the setting, drop the manual.
            cut = text.find("## 核心能力与工具使用")
            if cut > 0:
                text = text[:cut]
            cut = text.find("### 核心能力与工具使用")
            if cut > 0:
                text = text[:cut]
            text = text[:1600].strip()
        except Exception:
            text = ""
        with self._lock:
            self._persona_cache[persona_id] = text
        return text

    def public_character(self, story_id: str = "") -> Dict[str, Any]:
        base = self.config.get("character") or {}
        story = self.story(story_id) if story_id else self.story()
        raw = story.get("character") or {}

        def pick(key: str, fallback: str = "") -> str:
            return str(raw.get(key) or base.get(key) or fallback)

        return {  # i18n: keep
            "name": pick("name", "千雪"),
            "display_name": pick("display_name", pick("name", "千雪")),
            "address_user": pick("address_user", "主人"),
            "emotions": list(base.get("emotions") or list(EMOTION_PROMPTS)),
            "portrait_prompt": pick("sprite_prompt", _DEFAULT_SPRITE_PROMPT),
            "voice": pick("voice", ""),
            "story_id": str(story.get("id") or story_id or ""),
            "persona": self._persona_text(story),
            "tagline": str(raw.get("tagline") or ""),
        }

    #: Emotions that get their own generated sprite diff. Every other emotion
    #: label is mapped onto the nearest of these by the frontend, so artwork
    #: stays bounded while dialogue can still use the full 16-label palette.
    SPRITE_DIFFS = ("normal", "smile", "sad", "surprised")

    def sprite_prompt(self, emotion: str, story_id: str = "") -> str:
        base = self.public_character(story_id)["portrait_prompt"]
        fragment = EMOTION_PROMPTS.get(emotion or "normal") or EMOTION_PROMPTS["normal"]
        # No scene here: :meth:`AutoDraw._compose` appends the flat chroma
        # backdrop that gets keyed out, so the bust never carries a background.
        if emotion and emotion != "normal" and emotion in EMOTION_PROMPTS:
            # A diff is generated image-to-image *from the cached normal
            # sprite*: the wording tells the model what may change (the face)
            # and what must not (hair, outfit, framing).
            return (  # i18n: keep
                f"同一角色的表情差分：{fragment}。"
                f"保持角色的发型、发饰、服装、姿势构图与参考图完全一致，"
                f"{base}，上半身立绘"
            )
        return f"{base}，{fragment}，上半身立绘"  # i18n: keep

    # ------------------------------------------------------------------- draw
    def request_draw(self, kind: str, prompt: str, scene: str = "",
                     story_id: str = "", emotion: str = "") -> Dict[str, Any]:
        target = str(story_id or "").strip() or self.story_id()
        character = str(self.public_character(target).get("name") or "")
        # An expression diff is derived from the cached normal sprite via
        # image-to-image, so a smile really is the same girl smiling.
        reference_prompt = ""
        if (str(kind or "").startswith("sprite") and emotion
                and emotion != "normal"):
            reference_prompt = self.sprite_prompt("normal", target)
        return self.autodraw.request(kind, prompt, scene,
                                     character=character, scope=target,
                                     reference_prompt=reference_prompt)

    def draw_job(self, key: str) -> Optional[Dict[str, Any]]:
        return self.autodraw.job_status(key)

    def autodraw_status(self) -> Dict[str, Any]:
        return self.autodraw.status()

    def prefetch_art(self) -> int:
        """Warm backgrounds/sprites in the background; returns how many queued."""
        draw_cfg = self.config.get("autodraw") or {}
        if not bool(draw_cfg.get("prefetch", True)) or not self.autodraw.available:
            return 0
        target = self.story_id()
        story = self.story(target)
        character = self.public_character(target)
        who = str(character.get("name") or "")
        items: List[Dict[str, str]] = []
        limit = max(0, int(draw_cfg.get("prefetch_backgrounds") or 0))
        seen: Dict[str, str] = {}
        for node in (story.get("nodes") or {}).values():
            prompt = str(node.get("bg_prompt") or "").strip()
            key = str(node.get("bg") or node.get("id") or "")
            if prompt and key and key not in seen:
                seen[key] = prompt
            if len(seen) >= limit:
                break
        for key, prompt in seen.items():
            items.append({"kind": "bg", "prompt": prompt, "scene": key,
                          "character": who, "scope": target})
        emotions = draw_cfg.get("prefetch_sprites") or list(self.SPRITE_DIFFS)
        for emotion in emotions:
            label = str(emotion or "normal")
            items.append({"kind": "sprite",
                          "prompt": self.sprite_prompt(label, target),
                          "scene": f"sprite_{label}",
                          "character": who,
                          "scope": target})
        self.autodraw.prefetch(items)
        return len(items)

    # -------------------------------------------------------------------- LLM
    def llm_available(self) -> bool:
        return self.llm.available

    def llm_status(self) -> Dict[str, Any]:
        return self.llm.status()
    def localize_story(self, story_id: str = "", language: str = "") -> Dict[str, Any]:
        """Return a translated view without mutating the cached source script."""
        target = normalise_language(
            language or (store_mod.load_settings(self.config).get("ui_language")), "zh")
        story = self.story(story_id)
        if target == "zh":
            return story
        character = self.public_character(str(story.get("id") or story_id))
        nodes = story.get("nodes") or {}
        texts: List[str] = []
        for node in nodes.values():
            for key in ("text", "hint", "placeholder", "prompt", "custom_hint",
                        "custom_placeholder"):
                value = str(node.get(key) or "").strip()
                if value:
                    texts.append(value)
            for option in node.get("options") or []:
                value = str(option.get("text") or "").strip()
                if value:
                    texts.append(value)
        translated = self.llm.translate(texts, target, character)
        mapping = dict(zip(texts, translated))
        view = json.loads(json.dumps(story))
        for node in (view.get("nodes") or {}).values():
            for key in ("text", "hint", "placeholder", "prompt", "custom_hint",
                        "custom_placeholder"):
                if node.get(key) in mapping:
                    node[key] = mapping[node[key]]
            for option in node.get("options") or []:
                if option.get("text") in mapping:
                    option["text"] = mapping[option["text"]]
        return view


    def _memory_summary(self, story_id: str,
                        history: Optional[List[Dict[str, Any]]],
                        character: Optional[Dict[str, Any]]) -> str:
        """Rolling story-so-far summary (cheap; one call per few beats)."""
        try:
            char = character or {}
            return memory_mod.summary_for(
                story_id, history or [], self.config,
                lambda old, lines: self.llm.summarize(
                    old, lines, str(char.get("display_name") or "")),
                display=str(char.get("display_name") or ""),
                user=str(char.get("address_user") or ""))
        except Exception as exc:
            log.warning("galgame 前情提要获取失败: %s", exc)  # i18n: keep
            return ""

    def talk(self, node: Dict[str, Any], history: List[Dict[str, Any]],
             text: str, story_id: str = "", language: str = "") -> Dict[str, Any]:
        if not str(text or "").strip():
            return {"text": "（歪头）……主人什么都没说呢。", "emotion": "question"}  # i18n: keep
        character = self.public_character(story_id)
        result = self.llm.reply(node, history, text, character, language=language,
                                memory_summary=self._memory_summary(story_id, history, character))
        result.setdefault("emotion", "normal")
        return result

    # ------------------------------------------------------------- AI branch
    def branch(self, story_id: str, node_id: str, action: str,
               history: List[Dict[str, Any]], affection: int = 0,
               base_bg: str = "", base_bg_prompt: str = "",
               ending_request: bool = False, base_cg: bool = False,
               since_cg: int = 0, language: str = "") -> Dict[str, Any]:
        """Improvise the next beat and remember it in the story graph."""
        target = str(story_id or self.story_id())
        if not bool((self.config.get("branch") or {}).get("enabled", True)):
            return {"ok": False, "error": "AI 续写已在配置中关闭"}  # i18n: keep
        action_text = str(action or "").strip()
        if not action_text:
            return {"ok": False, "error": "没有收到玩家的行动"}  # i18n: keep
        story = self.story(target)
        node = (story.get("nodes") or {}).get(str(node_id or ""))
        character = self.public_character(target)
        meta = {"id": story.get("id"), "title": story.get("title"),
                "subtitle": story.get("subtitle"),
                "ending": story.get("ending") or {}}
        result = self.llm.branch(node, history, action_text, int(affection or 0),
                                 character, meta,
                                 base_bg=base_bg, base_bg_prompt=base_bg_prompt,
                                 ending_request=ending_request,
                                 base_cg=bool(base_cg),
                                 since_cg=int(since_cg or 0), language=language,
                                 memory_summary=self._memory_summary(target, history, character))
        nodes = result.get("nodes") or {}
        if nodes:
            cap = int((self.config.get("branch") or {}).get("max_nodes") or 600)
            store_mod.append_dynamic(target, nodes, cap=cap)
            with self._lock:
                cached = self._story_cache.get(target)
                if cached is not None:
                    cached.setdefault("nodes", {}).update(nodes)
        return result

    def refine(self, story_id: str, node_id: str, text: str,
               history: Optional[List[Dict[str, Any]]] = None,
               affection: int = 0, tone: str = "",
               bg_prompt: str = "", language: str = "") -> Dict[str, Any]:
        """Expand a short chosen option into the player's actual move.

        The refined sentence is what the player's own line shows and what feeds
        the next beat; if the model (or the feature) is unavailable the option
        text comes back unchanged, so the choice always works.
        """
        target = str(story_id or self.story_id())
        raw = str(text or "").strip()
        cfg = (self.config.get("branch") or {}).get("refine") or {}
        if not raw:
            return {"text": "", "offline": False}
        if not bool(cfg.get("enabled", True)):
            return {"text": raw, "offline": False, "disabled": True}
        story = self.story(target)
        node = (story.get("nodes") or {}).get(str(node_id or ""))
        character = self.public_character(target)
        meta = {"id": story.get("id"), "title": story.get("title"),
                "subtitle": story.get("subtitle")}
        return self.llm.refine(raw, node, history or [], int(affection or 0),
                               character, str(tone or ""), meta,
                               bg_prompt=str(bg_prompt or ""), language=language,
                               memory_summary=self._memory_summary(target, history, character))

    def clear_branch(self, story_id: str) -> bool:
        target = str(story_id or self.story_id())
        ok = store_mod.clear_dynamic(target)
        self.invalidate()
        return ok

    # ---------------------------------------------------- player suggestions
    def suggest(self, story_id: str = "", node_id: str = "",
                history: Optional[List[Dict[str, Any]]] = None,
                affection: int = 0,
                avoid: Optional[List[str]] = None,
                bg_prompt: str = "", language: str = "") -> Dict[str, Any]:
        """What could the player do right now? (free input helper)"""
        target = str(story_id or self.story_id())
        cfg = (self.config.get("branch") or {}).get("suggest") or {}
        if not bool(cfg.get("enabled", True)):
            return {"options": [], "offline": True, "disabled": True}
        story = self.story(target)
        node = (story.get("nodes") or {}).get(str(node_id or "")) or {}
        character = self.public_character(target)
        meta = {"id": story.get("id"), "title": story.get("title"),
                "subtitle": story.get("subtitle")}
        return self.llm.suggest(node, history or [], int(affection or 0),
                                character, meta, avoid or [],
                                bg_prompt=str(bg_prompt or ""), language=language,
                                memory_summary=self._memory_summary(target, history, character))

    # -------------------------------------------------------------------- TTS
    def tts_status(self) -> Dict[str, Any]:
        return self.tts.status()

    def tts_voices(self, refresh: bool = False) -> Dict[str, Any]:
        return self.tts.voices(refresh=refresh)

    def speak(self, text: str, emotion: str = "normal", voice: str = "",
              story_id: str = "", instruction: str = "", language: str = "") -> Dict[str, Any]:
        chosen = str(voice or "").strip()
        if not chosen:
            chosen = str(self.public_character(story_id).get("voice") or "")
        target = normalise_language(
            language or (store_mod.load_settings(self.config).get("tts_language")), "ja")
        script = self.llm.translate([str(text or "")], target,
                                   self.public_character(story_id), emotion, instruction)[0]
        return self.tts.speak(script, emotion, chosen, instruction)

    def clone_voice(self, name: str, audio: Any, text: str = "") -> Dict[str, Any]:
        return self.tts.clone_voice(name, audio, text)

    def preview_voice(self, sample_text: str, audio: Any = "", text: str = "",
                      voice: str = "", language: str = "") -> Dict[str, Any]:
        target = normalise_language(
            language or (store_mod.load_settings(self.config).get("tts_language")), "ja")
        sample = self.llm.translate([str(sample_text or "")], target,
                                   self.public_character(story_id))[0]
        return self.tts.preview(sample, audio, text, voice)

    def set_voice(self, voice: str) -> Dict[str, Any]:
        return store_mod.save_settings({"tts_voice": str(voice or "")})

    # ----------------------------------------------------------------- server
    def start_server(self, host: str, port: int) -> bool:
        if self.server is not None:
            return True
        self.server = GalgameServer(self, host=host, port=port)
        return self.server.start()

    def stop_server(self) -> None:
        if self.server is not None:
            self.server.stop()
            self.server = None

    def url(self) -> str:
        return self.server.url if self.server else ""


class GalgamePlugin(Plugin):
    name = "galgame"
    description = _i18n_t("galgame_3d20b2c04a", "日系视觉小说前端：剧本、选项、存档、UI 音效与 AI 自动绘图")
    help_icon = "🎮"
    help_title = _i18n_t("galgame_5784537eaa", "视觉小说")

    def __init__(self):
        self._ctx: Optional[PluginContext] = None
        self._runtime: Optional[GalgameRuntime] = None
        self._started = False

    # ------------------------------------------------------------- lifecycle
    def on_load(self, ctx: PluginContext):
        self._ctx = ctx
        ctx.add_cli_argument("--galgame-port", type=int, default=None,
                             help=_i18n_t("galgame_c534084c00", "视觉小说前端端口（默认读 plugins/config/galgame/config.yaml）"))
        ctx.add_cli_argument("--galgame-host", type=str, default=None,
                             help=_i18n_t("galgame_1618111a10", "视觉小说前端监听地址（默认 0.0.0.0）"))
        ctx.add_cli_argument("--no-galgame", action="store_true",
                             help=_i18n_t("galgame_dc7d861253", "不启动视觉小说前端"))

        ctx.hook_manager.on("app:startup", self._on_startup, owner=self)
        ctx.hook_manager.on("app:shutdown", self._on_shutdown, owner=self)
        log.info(_i18n_t("galgame_0e3481c072", "galgame plugin loaded（视觉小说）"))

    def on_config_reload(self, ctx: PluginContext):
        config = load_config()
        if self._runtime is not None:
            self._runtime.config = config
            self._runtime.autodraw.reload(config)
            self._runtime.tts.reload(config)
            self._runtime.llm.reload(config, self._main_model_config())
            self._runtime._persona_cache.clear()
            self._runtime.invalidate()
        log.info(_i18n_t("galgame_d1f31794c1", "galgame 配置已重新加载"))

    def _on_startup(self, **kwargs):
        config = load_config()
        if not bool(config.get("enabled", True)):
            log.info(_i18n_t("galgame_a68666d3d7", "galgame 已按配置禁用"))
            return
        runtime = GalgameRuntime(config, self._main_model_config())
        self._runtime = runtime
        prepared = ensure_frontend_ready()
        if not prepared["built"]:
            log.warning(_i18n_t("galgame_096731d8dd", "galgame 前端尚未构建：%s（cd plugins/galgame/frontend && npm run build）"),
                        STATIC_DIR)
        else:
            log.info(_i18n_t("galgame_94d58457f7", "galgame 前端资源就绪，音效 %d 种"), len(prepared["audio"]))

        self._register_commands(kwargs.get("tool_registry"),
                                expose_tools=bool(config.get("tools", True)),
                                expose_story_tools=bool(config.get("story_tools", True)))

        if kwargs.get("args") and getattr(kwargs["args"], "no_galgame", False):
            log.info(_i18n_t("galgame_836fbba569", "galgame 前端被 --no-galgame 关闭"))
            return

        server_cfg = config.get("server") or {}
        host = getattr(kwargs.get("args"), "galgame_host", None) or server_cfg.get("host") or "0.0.0.0"
        port = getattr(kwargs.get("args"), "galgame_port", None) or server_cfg.get("port") or 8096
        if runtime.start_server(str(host), int(port)):
            self._started = True
            threading.Thread(target=runtime.prefetch_art, name="galgame-prewarm",
                             daemon=True).start()
            if server_cfg.get("open_browser"):
                self._open_browser(runtime.url())
            log.info(_i18n_t("galgame_6d16798664", "🎮 视觉小说已就绪：%s"), runtime.url())

    def _on_shutdown(self, **kwargs):
        if self._runtime is not None:
            self._runtime.stop_server()
        self._started = False

    # ---------------------------------------------------------------- helpers
    def _main_model_config(self):
        try:
            if self._ctx is not None and self._ctx.app_config is not None:
                return getattr(self._ctx.app_config, "main_model", None)
        except Exception:
            pass
        return None

    def _open_browser(self, url: str) -> None:
        try:
            import webbrowser

            webbrowser.open(url)
        except Exception:
            pass

    @property
    def runtime(self) -> Optional[GalgameRuntime]:
        return self._runtime

    # --------------------------------------------------------------- commands
    def _register_commands(self, tool_registry, expose_tools: bool = True,
                           expose_story_tools: bool = True) -> None:
        ctx = self._ctx
        if ctx is None:
            return

        ctx.command_registry.register(Command(
            name="galgame",
            description=_i18n_t("galgame_e5abb2705c", "打开视觉小说前端 / 查看状态 / 抓取音效包"),
            handler=self._command_galgame,
            aliases=["gal", "vn"],
            usage=_i18n_t("galgame_2a7f3c91d4", "[open|status|voices|fetch-audio|clear-branch|stop]"),
            subcommands=[
                ("", _i18n_t("galgame_be4d4b7e46", "显示前端地址与运行状态")),
                ("open", _i18n_t("galgame_b08bd26244", "显示前端地址（并尝试打开浏览器）")),
                ("status", _i18n_t("galgame_db0bea74fc", "剧本、音效、绘图、语音的健康检查")),
                ("voices", _i18n_t("galgame_8d1b5e0c37", "列出可用音色（官方 / 复刻）")),
                ("clear-branch", _i18n_t("galgame_4c9e2a7b61", "清除当前剧本里 AI 即兴生成的剧情")),
                ("fetch-audio", _i18n_t("galgame_8f62984c29", "下载蔚蓝档案音效包到 data/（约 20MB）")),
                ("stop", _i18n_t("galgame_a718daf0a5", "停止前端服务")),
            ],
            examples=["/galgame", "/galgame fetch-audio"],
            note=_i18n_t("galgame_689ca9a232", "视觉小说是独立页面，默认 http://127.0.0.1:8096/"),
            permission="public",
        ), owner=self)

        if tool_registry is not None and expose_tools:
            tool_registry.register(ToolDef(
                name="open_galgame",
                description=(
                    _i18n_t("galgame_55505f8691", "打开并展示「视觉小说」前端。玩家想玩 Galgame、看剧情、"
                    "和千雪在剧情场景里对话时使用。返回可直接访问的网址。")
                ),
                parameters={"type": "object", "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["open", "status"],
                        "description": _i18n_t("galgame_df321dbe55", "open=给出前端地址；status=返回运行状态"),
                    },
                }},
                handler=self._tool_open,
            ), owner=self)

        if tool_registry is not None and expose_story_tools:
            self._register_story_tools(tool_registry)

    def _register_story_tools(self, tool_registry) -> None:
        """Authoring tools: the model writes, patches, validates and plays
        its own stories. Kept independent of the ``tools`` switch so turning
        off the ``open_galgame`` advertisement does not disable authoring."""
        def register(name, description, properties=None, required=None,
                     handler=None):
            tool_registry.register(ToolDef(
                name=name,
                description=description,
                parameters={"type": "object",
                            "properties": properties or {},
                            "required": required or []},
                handler=handler,
            ), owner=self)

        register(
            "galgame_story_guide",
            _i18n_t("galgame_tool_guide_desc",
                    "获取 Galgame 剧本格式说明与示例（节点类型、字段、结局分支、绘图提示词、音效）。"
                    "写剧本、改剧本前先调用它，避免字段写错。"),
            {"section": {
                "type": "string",
                "enum": ["all", "quickstart", "nodes", "character", "ending",
                         "art", "audio", "template"],
                "description": _i18n_t("galgame_tool_guide_section",
                                       "要查看的章节；all=全部，quickstart=快速上手，nodes=节点字段，"
                                       "character=角色，ending=结局分支，art=绘图提示词，audio=音效，template=完整示例"),
            }},
            handler=self._tool_story_guide,
        )
        register(
            "galgame_list_stories",
            _i18n_t("galgame_tool_list_desc",
                    "列出所有 Galgame 剧本（内置与自定义），包含 id、标题、节点数、是否开启结局、是否当前选中。"),
            handler=self._tool_list_stories,
        )
        register(
            "galgame_read_story",
            _i18n_t("galgame_tool_read_desc",
                    "读取一个 Galgame 剧本。detail=summary 返回元数据、节点概要与校验分析；"
                    "detail=full 返回完整原始 JSON（修改前先读）。"),
            {"story_id": {"type": "string",
                          "description": _i18n_t("galgame_tool_story_id", "剧本 id")},
             "detail": {"type": "string", "enum": ["summary", "full"],
                        "description": _i18n_t("galgame_tool_read_detail",
                                               "summary（默认，概览）或 full（完整 JSON）")}},
            ["story_id"], self._tool_read_story,
        )
        register(
            "galgame_write_story",
            _i18n_t("galgame_tool_write_desc",
                    "创建或覆盖一个自定义 Galgame 剧本：传入完整剧本对象（id、title、subtitle、character、"
                    "ending、nodes 等，格式见 galgame_story_guide）。保存到 "
                    "data/plugin_data/galgame/stories/<id>.json，不会覆盖内置剧本；返回 warnings 与可达性分析。"),
            {"story": {"type": "object",
                       "description": _i18n_t("galgame_tool_write_story",
                                              "完整剧本对象（JSON 对象；字段与示例见 galgame_story_guide）")},
             "story_id": {"type": "string",
                          "description": _i18n_t("galgame_tool_write_id",
                                                 "可选，覆盖 story.id 指定的剧本 id")},
             "overwrite": {"type": "boolean",
                           "description": _i18n_t("galgame_tool_write_overwrite",
                                                  "同名自定义剧本已存在时是否覆盖，默认 true")}},
            ["story"], self._tool_write_story,
        )
        register(
            "galgame_update_story",
            _i18n_t("galgame_tool_update_desc",
                    "修改自定义剧本的元数据（标题、副标题、start、affection_max、character、ending）。"
                    "只传要改的字段；character / ending 按字段合并。内置剧本只读。"),
            {"story_id": {"type": "string",
                          "description": _i18n_t("galgame_tool_story_id", "剧本 id")},
             "title": {"type": "string",
                       "description": _i18n_t("galgame_tool_update_title", "新标题")},
             "subtitle": {"type": "string",
                          "description": _i18n_t("galgame_tool_update_subtitle", "新副标题")},
             "start": {"type": "string",
                       "description": _i18n_t("galgame_tool_update_start", "新的起始节点 id")},
             "affection_max": {"type": "integer",
                               "description": _i18n_t("galgame_tool_update_affection", "好感度上限")},
             "character": {"type": "object",
                           "description": _i18n_t("galgame_tool_update_character",
                                                  "合并进 character 的字段：name / display_name / address_user / tagline / voice / persona / sprite_prompt")},
             "ending": {"type": "object",
                        "description": _i18n_t("galgame_tool_update_ending",
                                               "合并进 ending 的字段：enabled / after_lines / hint / fallback / branches")}},
            ["story_id"], self._tool_update_story,
        )
        register(
            "galgame_add_nodes",
            _i18n_t("galgame_tool_add_nodes_desc",
                    "向自定义剧本新增或覆盖节点。nodes 是 {节点id: 节点对象} 映射；某个节点值传 null 表示删除它。"
                    "适合分批写长剧本或局部改剧情；合并后自动校验并返回 warnings。"),
            {"story_id": {"type": "string",
                          "description": _i18n_t("galgame_tool_story_id", "剧本 id")},
             "nodes": {"type": "object",
                       "description": _i18n_t("galgame_tool_add_nodes_arg",
                                              "节点映射 {节点id: 节点对象}，单个节点结构见 galgame_story_guide 的 nodes 章节；值为 null 删除该节点")}},
            ["story_id", "nodes"], self._tool_add_nodes,
        )
        register(
            "galgame_validate_story",
            _i18n_t("galgame_tool_validate_desc",
                    "校验一个 Galgame 剧本：返回 warnings（断链、缺选项、结局分支问题）、"
                    "不可达节点、死路节点与节点类型统计。"),
            {"story_id": {"type": "string",
                          "description": _i18n_t("galgame_tool_story_id", "剧本 id")}},
            ["story_id"], self._tool_validate_story,
        )
        register(
            "galgame_delete_story",
            _i18n_t("galgame_tool_delete_desc",
                    "删除一个自定义剧本及其即兴续写缓存。内置剧本不可删除。"),
            {"story_id": {"type": "string",
                          "description": _i18n_t("galgame_tool_story_id", "剧本 id")}},
            ["story_id"], self._tool_delete_story,
        )
        register(
            "galgame_play_story",
            _i18n_t("galgame_tool_play_desc",
                    "把指定剧本设为当前剧本并返回游戏地址；玩家打开或刷新游戏页面即可在标题页看到它。"),
            {"story_id": {"type": "string",
                          "description": _i18n_t("galgame_tool_story_id", "剧本 id")}},
            ["story_id"], self._tool_play_story,
        )

    # ----------------------------------------------------------- tool handlers
    def _story_tool_runtime(self):
        runtime = self._runtime
        if runtime is None:
            return None, authoring_mod.dump(authoring_mod.missing_runtime())
        return runtime, ""

    def _tool_story_guide(self, section: str = "all") -> str:
        return authoring_mod.dump(authoring_mod.guide(section))

    def _tool_list_stories(self) -> str:
        runtime, error = self._story_tool_runtime()
        if runtime is None:
            return error
        return authoring_mod.dump(authoring_mod.list_stories(runtime))

    def _tool_read_story(self, story_id: str = "", detail: str = "summary") -> str:
        runtime, error = self._story_tool_runtime()
        if runtime is None:
            return error
        return authoring_mod.dump(authoring_mod.read_story(runtime, story_id, detail))

    def _tool_write_story(self, story: Any = None, story_id: str = "",
                          overwrite: bool = True) -> str:
        runtime, error = self._story_tool_runtime()
        if runtime is None:
            return error
        return authoring_mod.dump(authoring_mod.write_story(
            runtime, story, story_id=story_id, overwrite=bool(overwrite)))

    def _tool_update_story(self, story_id: str = "", **patch: Any) -> str:
        runtime, error = self._story_tool_runtime()
        if runtime is None:
            return error
        return authoring_mod.dump(authoring_mod.update_story(runtime, story_id, patch))

    def _tool_add_nodes(self, story_id: str = "", nodes: Any = None) -> str:
        runtime, error = self._story_tool_runtime()
        if runtime is None:
            return error
        return authoring_mod.dump(authoring_mod.add_nodes(runtime, story_id, nodes))

    def _tool_validate_story(self, story_id: str = "") -> str:
        runtime, error = self._story_tool_runtime()
        if runtime is None:
            return error
        return authoring_mod.dump(authoring_mod.validate_story(runtime, story_id))

    def _tool_delete_story(self, story_id: str = "") -> str:
        runtime, error = self._story_tool_runtime()
        if runtime is None:
            return error
        return authoring_mod.dump(authoring_mod.delete_story(runtime, story_id))

    def _tool_play_story(self, story_id: str = "") -> str:
        runtime, error = self._story_tool_runtime()
        if runtime is None:
            return error
        return authoring_mod.dump(authoring_mod.play_story(runtime, story_id))

    def _command_galgame(self, args: List[str]) -> str:
        sub = (args[0].lower() if args else "").strip()
        runtime = self._runtime
        if sub == "stop":
            if runtime is not None:
                runtime.stop_server()
            self._started = False
            return _i18n_t("galgame_abd41d0626", "🎮 视觉小说前端已停止。")
        if runtime is None:
            return _i18n_t("galgame_6ee3bd1e91", "🎮 视觉小说还没启动喵……检查 plugins/config/galgame/config.yaml 的 enabled。")
        if sub in ("voices", "voice"):
            data = runtime.tts_voices()
            items = data.get("voices") or []
            if not items:
                return _i18n_t("galgame_0f8a2d6c19", "🔇 暂时拿不到音色列表：需要可用的 StepFun Key。")
            status = runtime.tts_status()
            head = _i18n_t("galgame_9e5c1b7d43", "🔊 {0} · {1}，可用音色 {2} 个：\n{3}",
                           (status.get("provider") or ""), (status.get("model") or ""),
                           (len(items)),
                           ("\n".join(f"· {v.get('id')} — {v.get('name') or ''}"
                                      for v in items[:18])))
            return head
        if sub == "clear-branch":
            target = runtime.story_id()
            count = len(store_mod.load_dynamic(target))
            runtime.clear_branch(target)
            return _i18n_t("galgame_6d4b9e2f87", "🧹 已清除「{0}」的 {1} 条即兴剧情。",
                           (target), (count))
        if sub == "fetch-audio":
            results = fetch_pack()
            ok = sum(1 for status in results.values() if status in ("ok", "exists"))
            failed = [name for name, status in results.items() if status.startswith("failed")]
            text = _i18n_t("galgame_63d6d41f53", "🎧 音效包处理完成：{0}/{1} 就绪", (ok), (len(results)))
            if failed:
                text += _i18n_t("galgame_6e497edb55", "，失败 {0} 个（{1}）", (len(failed)), (', '.join(failed[:5])))
            return text
        if sub == "status":
            story = runtime.story()
            audio = ensure_frontend_ready()["audio"]
            draw = runtime.autodraw_status()
            detail = draw.get('error') or _i18n_t("galgame_63595e95b7", '未配置')
            if draw['available']:
                art = _i18n_t("galgame_cff4c4a69c", '可用 · ') + (draw.get('model') or '')
            else:
                art = _i18n_t("galgame_6277fec0e9", '不可用（{0}）', (detail))
            voice = runtime.tts_status()
            text = _i18n_t(
                "galgame_84619d5e63",
                "🎮 前端：{0}\n📖 剧本：{1}（{2} 节点）\n🎧 音效：{3} 种可用\n🎨 绘图：{4}\n💾 存档：{5} 个",
                (runtime.url() or _i18n_t("galgame_5464aca4a1", '未启动')),
                (story.get('title')),
                (len(story.get('nodes') or {})),
                (len([v for v in audio.values() if v])),
                (art),
                (len(list_saves(str(story.get('id') or runtime.story_id())))),
            )
            if voice.get("available"):
                text += "\n" + _i18n_t("galgame_7b3d8f1a25", "🔊 语音：{0} · {1}",
                                        (voice.get("provider") or ""), (voice.get("model") or ""))
            else:
                text += "\n" + _i18n_t("galgame_7b3d8f1a25", "🔊 语音：{0} · {1}",
                                        (voice.get("provider") or ""), (voice.get("error") or _i18n_t("galgame_5f1c8a3d92", "不可用")))
            text_model = runtime.llm_status()
            if text_model.get("available"):
                detail = f"{text_model.get('model') or ''} · {text_model.get('provider') or ''}"
                if text_model.get("warning"):
                    detail += f" · {text_model.get('warning')}"
            else:
                detail = text_model.get("error") or _i18n_t("galgame_5f1c8a3d92", "不可用")
            text += "\n" + _i18n_t("galgame_9f3c2a71b4", "🧠 文本模型：{0}", (detail))
            return text
        url = runtime.url()
        if sub == "open" and url:
            self._open_browser(url)
        return _i18n_t("galgame_b52146c649", "🎮 视觉小说地址：{0}\n在浏览器打开就能开始剧情喵~", (url or _i18n_t("galgame_6886db4e03", '（前端未启动）')))

    def _tool_open(self, action: str = "open") -> str:
        runtime = self._runtime
        if runtime is None:
            return _i18n_t("galgame_bac4876337", "视觉小说前端还没启动，请先检查 plugins/config/galgame/config.yaml。")
        if str(action).lower() == "status":
            story = runtime.story()
            draw = runtime.autodraw_status()
            return (
                _i18n_t("galgame_1bb1f7a953", "地址：{0}\n剧本：{1}（{2} 节点）\n绘图：{3} （{4}）\n存档：{5} 个", (runtime.url()), (story.get('title')), (len(story.get('nodes') or {})), (_i18n_t("galgame_e91365cf9e", '可用') if draw['available'] else _i18n_t("galgame_beff4a1cd1", '不可用')), (draw.get('model') or draw.get('error') or _i18n_t("galgame_63595e95b7", '未配置')), (len(list_saves(str(story.get('id') or runtime.story_id())))))
            )
        return _i18n_t("galgame_a7a1cf653b", "在浏览器打开这个地址就可以玩了：{0}", (runtime.url()))

