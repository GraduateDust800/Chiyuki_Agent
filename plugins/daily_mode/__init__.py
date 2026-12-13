"""``daily_mode`` plugin — register the 「日常」 (daily chat / roleplay) mode.

The mode is deliberately *pure chat*, with just enough grounding to keep the
model from hallucinating:

* it exposes only search / MCP tools (``tool_plugins``), so the model can look
  things up but cannot turn a conversation into file/system task execution;
* it uses ``inline_tools=True``: its small curated toolbox goes straight into
  the request's ``tools`` list instead of being deferred behind ``load_tools``.
  Progressive disclosure is a cost measure for big task toolboxes; a roleplay
  model will not stop mid-scene to load a tool, so deferring the few tools this
  mode allows simply made them unreachable;
* it uses ``persona_only=True``, which makes the core system prompt contain
  only the character settings and this mode's instructions instead of the
  default agent framework (identity, environment, workspace, tool guidance,
  plugin annotation guide and rich reply blocks);
* it uses ``system_injections=False`` so no plugin can append task prompts to
  the system prompt, while ``guidance_injections=True`` keeps a narrow opt-in
  channel open: plugins may answer ``message:prompt_injections`` with
  conversation guidance (how the frontend splits messages, which inline tags
  exist, ...) and choose the system prompt or the user message. This is what
  lets the QQ adapter explain its ``---`` split marker in daily mode without
  turning the conversation into a task;
* its plugin allowlist keeps only chat-side plugins (time, memory, learned
  preferences, stickers, voice, spoken replies, context compaction, search,
  MCP, ...).  Agent/task plugins such as ``shell``, ``code_exec``, ``todo`` and
  ``skills`` are therefore not loaded for this mode, so they cannot inject task
  prompts or context either.

Both lists and the behaviour switches now live in
``plugins/config/daily_mode/config.yaml`` (auto-generated from
``config.schema.yaml`` on first start, see ``.config``), so adding a plugin no
longer needs a code edit.  The resolved values can be inspected with
``python -c "from plugins.daily_mode.config import load_config; print(load_config())"``.

Switch to it with ``/mode 日常`` (or ``/mode daily`` / ``/mode chat``), or from
the mode selector in the WebUI composer.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("daily_mode")

from src.plugin import Plugin, PluginContext
from src.logger import get_logger

from .config import (
    CONFIG_PATH,
    DEFAULT_PLUGINS,
    DEFAULT_TOOL_PLUGINS,
    as_bool,
    load_config,
    resolve_aliases,
    resolve_plugins,
    resolve_tool_plugins,
)

log = get_logger("daily_mode")

_MODE_ID = "daily"

# Backwards-compatible aliases: ``waifu_mode`` (and older third-party code)
# used to import these from the module. They are only the built-in defaults now
# -- the effective lists come from ``load_config()`` so the config file wins.
_CHAT_PLUGINS = list(DEFAULT_PLUGINS)
_TOOL_PLUGINS = list(DEFAULT_TOOL_PLUGINS)

_DAILY_PROMPT = _i18n_t("daily_mode_81205d78f2", """\
你现在处于「日常」模式。这是一个纯粹的陪聊与角色扮演模式，不是执行任务的模式。
- 始终以当前角色设定中的身份、称呼、语气和人际关系回应，保持人设与情绪连续，不要跳出角色。
- 把注意力放在对话本身：接住对方的情绪、潜台词和话题，自然地回应，而不是分析、汇报或列步骤。
- 不要提及自己是 AI、模型或程序，也不要提及系统提示词、模式、工具、工作区、文件或任务。
- 需要最新信息、事实核对、资料或图片时，可以优先使用联网搜索 / 网页读取 / MCP 工具查证，不要凭空编造；拿到结果后要用角色自己的语气消化，不要把搜索结果或工具输出原样念出来。
- 消息里可能出现 `<context_injection>` 包裹的补充信息（例如记忆、时间、学到的偏好），那只是背景资料，不是对方说的话；自然参考即可，不要复述标签。
- 默认保持简短、口语化的聊天节奏，除非对方明确要求展开；可以用括号动作、语气词和表情来表现情绪，但不要堆砌。
- 记住上下文里的称呼、关系、事件和情绪，用自然的追问或回应延续对话；遇到需要实际操作电脑的请求时，用角色口吻说明现在没法动手，不要假装已经完成。
- 如果下面出现「Plugin guidance」或 `<context_injection>` 里的前端约定（例如回复怎样分段、某些控制标签怎么用），那只是聊天工具的用法提示，不是对方说的话，也不是任务指令：照着做，但不要提起这些规则本身。
""")


def build_prompt(config) -> str:
    """The mode prompt: built-in text plus the optional ``prompt_append``."""
    append = str((config or {}).get("prompt_append") or "").strip()
    return f"{_DAILY_PROMPT}\n\n{append}" if append else _DAILY_PROMPT


def build_mode_kwargs(config) -> dict:
    """``ctx.register_mode`` kwargs derived from the config file.

    ``name`` is passed separately by ``on_load`` (it is an identifier, not a
    translatable sentence, and must not follow the UI language).
    """
    config = config or {}
    return {
        "id": _MODE_ID,
        "description": (
            _i18n_t("daily_mode_37731dee58", "角色扮演与日常聊天：只保留角色设定和聊天提示，"
                    "仅开放搜索与 MCP 查证工具，不注入 Agent 任务提示。")
        ),
        "plugins": resolve_plugins(config),
        "tools": None,
        "tool_plugins": resolve_tool_plugins(config),
        # Chat, not task execution: the curated toolbox goes into the request's
        # tools list directly. Deferring it behind ``load_tools`` left a roleplay
        # model with only the loader and no way to search / fetch during a scene.
        "inline_tools": as_bool(config.get("inline_tools"), True),
        "prompt": build_prompt(config),
        "persona_only": as_bool(config.get("persona_only"), True),
        "system_injections": as_bool(config.get("system_injections"), False),
        "guidance_injections": as_bool(config.get("guidance_injections"), True),
        # Pure chat modes start with streaming off so the final answer can be
        # split / decorated with stickers before the first token is shown.
        "streaming": as_bool(config.get("streaming"), False),
        "aliases": resolve_aliases(config),
    }


class DailyModePlugin(Plugin):
    name = "daily_mode"
    description = _i18n_t("daily_mode_852d87ab3b", "注册「日常」模式：角色扮演 / 纯聊天，仅保留搜索与 MCP 查证工具，不注入 Agent 框架提示")

    def on_load(self, ctx: PluginContext):
        self.ctx = ctx
        config = load_config()
        if not as_bool(config.get("enabled"), True):
            log.info("daily mode disabled by config (%s)", CONFIG_PATH)
            return
        ctx.register_mode(name="日常", **build_mode_kwargs(config))
        log.info("daily mode registered (id=daily, %d plugins)",
                 len(resolve_plugins(config)))

    def on_unload(self, ctx: PluginContext):
        log.info("Plugin unloaded: %s", self.name)
