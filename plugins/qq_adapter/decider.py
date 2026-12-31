"""LLM-based QQ reply decision.

When enabled, group messages that are not a direct @/wake word are handed to a
separate model. It reads the character persona plus the recent chat history and
returns a JSON verdict: whether to reply, whom to @ / which message to quote,
and a short reply direction fed to the main agent.

``decision.system_prompt`` (and the persona appended to it) may contain
``{placeholder}`` tokens - ``{character_id}``, ``{character_name}``,
``{bot_name}``, ``{model}``, ``{time}`` ... - resolved per call; see
:data:`DECISION_PLACEHOLDERS`.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("qq_adapter")

import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from src.config import ModelConfig
from src.models import SummaryModelClient
from src.logger import get_logger
from src.prompt_placeholders import build_context as _build_placeholder_context

from .tool_catalog import normalize_catalog_config
from .waiting import (budget_text, coerce_wait_seconds, format_wait_seconds,
                      normalize_wait_config)

log = get_logger("qq_adapter.planner")

_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)

# Placeholders honoured in ``decision.system_prompt`` and in the persona text
# appended to it. Spelled ``{name}`` or ``{{name}}``. The core's upper-case
# spellings (``{CHARACTER_ID}``, ``{BOT_NAME}``, ``{MODEL}``, ``{DATE}``,
# ``{TIME}`` ...) work here too - see :data:`src.prompt_placeholders.PLACEHOLDER_NAMES`.
DECISION_PLACEHOLDERS = (
    "character_id",    # persona ``character_id`` (the key the persona store uses)
    "character_name",  # persona display name; falls back to character_id
    "bot_name",        # name the bot goes by in this chat (profile bot_name /
                       # bot.nickname); falls back to character_name
    "model",           # decision model name
    "date", "time", "datetime", "weekday", "timezone",
)

# Unlike the core renderer - upper-case only, because lower-case braces there
# belong to other template layers (i18n, long-term memory, waifu templates) -
# this one accepts both spellings: the decision prompt is never run through
# ``str.format`` or an i18n layer, so a lower-case token cannot collide with
# anything. Unknown tokens are kept verbatim.
_PROMPT_TOKEN_RE = re.compile(
    r"\{\{([A-Za-z][A-Za-z0-9_]*)\}\}|\{([A-Za-z][A-Za-z0-9_]*)\}")


def _lookup_persona_name(character_id: str) -> str:
    """Display name of the persona with this ``character_id`` (``""`` if unknown).

    The core mirrors only ``character_id`` / ``system_prompt`` into
    ``config.json``; the display name lives in the persona store.
    """
    if not character_id:
        return ""
    try:
        from src.personas import find_persona
        persona = find_persona(character_id)
        return str((persona or {}).get("name") or "").strip()
    except Exception:
        return ""


def render_decision_prompt(template: str, context: Dict[str, str]) -> str:
    """Replace known ``{placeholder}`` tokens; unknown ones and tokens whose
    value is empty are kept as written so a misconfigured prompt is visible
    in the debug log instead of silently collapsing to nothing."""
    if not template or "{" not in template:
        return template or ""

    def _sub(match: "re.Match[str]") -> str:
        name = match.group(1) or match.group(2)
        value = context.get(name)
        return value if value else match.group(0)

    return _PROMPT_TOKEN_RE.sub(_sub, template)
# QQ message ids are signed (NapCat emits plenty of negative ids), so accept a
# leading ``-`` here. Requiring plain ``isdigit()`` silently dropped those
# quotes at send time.
_ID_RE = re.compile(r"^-?\d+$")


_ACTIONS = ("reply", "skip", "wait")


@dataclass
class ReplyDecision:
    reply: bool
    source: str = "llm"
    reason: str = ""
    at_user_id: Optional[str] = None
    quote_message_id: Optional[str] = None
    direction: str = ""
    # ``reply`` | ``skip`` | ``wait``. ``wait`` means "do not speak now, give
    # the conversation a chance to continue" and always implies reply=False
    # for everything downstream; the adapter schedules the timer.
    action: str = ""
    wait_seconds: float = 0.0
    # Used only when ``decision.wait.replan`` is false: speak proactively with
    # ``direction`` when the timer fires (true) or stay silent (false).
    reply_after_wait: bool = True

    def __post_init__(self) -> None:
        action = str(self.action or "").strip().lower()
        if action not in _ACTIONS:
            action = "reply" if self.reply else "skip"
        if action == "wait":
            self.reply = False
            try:
                self.wait_seconds = max(0.0, float(self.wait_seconds or 0.0))
            except (TypeError, ValueError):
                self.wait_seconds = 0.0
        self.action = action


def _truthy(value: Any, default: bool = False) -> bool:
    """JSON-friendly boolean: also accepts ``"false"`` / ``"0"`` strings."""
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "no", "off", "null", "none")
    return bool(value)


def _extract_json(text: str) -> Optional[dict]:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    match = _JSON_RE.search(text)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


class ReplyDecider:
    DEFAULT_SYSTEM = (
        _i18n_t("qq_adapter_66028457b7", "你是QQ聊天（群聊/私聊）的回复决策模块，服务于一个角色扮演AI。"
        "你只输出一个 JSON 对象，不要输出任何解释或多余文字。\n"
        "你决定的是「一个真实群成员此刻会怎么接话」，不是「尽量每条都回、每条都@人」。"
        "默认既不@人也不引用：@ 用于打断/点名，引用用于让人看清在接哪句话，"
        "两者都是偶尔才用一次的工具，普通接话什么都不用加。\n"
        "如果系统提示后面附带了「主模型可用工具」清单，那只是随后真正回复的主模型"
        "能调用的能力：你不能调用它们，也不能在 JSON 里写工具调用或编造工具结果，"
        "只能在 direction 里建议该用哪个工具做什么。")
    )

    def __init__(self, client: SummaryModelClient, cfg: Dict[str, Any], persona: str = "",
                 character_id: str = "", character_name: str = "", bot_name: str = ""):
        self.client = client
        self.cfg = cfg or {}
        self.persona = persona or ""
        # Identity facts for ``{character_id}`` / ``{character_name}`` /
        # ``{bot_name}`` in the decision prompt. ``character_name`` is the
        # persona's display name; ``bot_name`` the name the bot actually goes
        # by in this chat (a profile may rename it).
        self.character_id = str(character_id or "").strip()
        self.character_name = str(character_name or "").strip() or self.character_id
        self.bot_name = str(bot_name or "").strip()
        params = self.cfg.get("params") or {}
        self.temperature = float(params.get("temperature", 0.3) or 0.3)
        self.max_tokens = int(params.get("max_tokens", 1024) or 1024)
        self.history_size = int(self.cfg.get("history_size", 30) or 30)
        self.system_prompt = str(self.cfg.get("system_prompt") or "") or self.DEFAULT_SYSTEM
        # Read-only capability catalogue appended to the system prompt. It is
        # rendered per chat from the tool registry; the planner never receives
        # OpenAI tool definitions (a tool-use loop would break the JSON verdict).
        self.tool_catalog_cfg = normalize_catalog_config(self.cfg.get("tool_catalog"))
        # ``action: "wait"`` policy. Off by default in code; config.yaml opts in.
        # The decider only parses/clamps the request — the adapter owns the
        # timer and the re-decision after it fires.
        self.wait_cfg = normalize_wait_config(self.cfg.get("wait"))
        # Master switch for @: quoting still works, but no at segment is ever
        # emitted when this is off.
        self.allow_at = bool(self.cfg.get("allow_at", True))
        # A custom decision.system_prompt replaces the built-in one wholesale.
        # The JSON output format is appended separately (see decide()), so a
        # custom prompt never has to repeat it; but the built-in behavioural
        # defaults (e.g. "usually reply when @'d") are then dropped from the
        # user prompt so the custom prompt stays authoritative.
        self.custom_prompt = bool(str(self.cfg.get("system_prompt") or "").strip())
        self.format_spec = self._build_format_spec()

    def _build_format_spec(self) -> str:
        """JSON output contract, kept independent of any system prompt."""
        if self.wait_cfg.get("enabled"):
            template = _i18n_t("qq_adapter_fmt_action_wait",
                '{"action": "reply|skip|wait", "wait_seconds": 秒数, '
                '"reply_after_wait": true, "at_user_id": "QQ号或null", '
                '"quote_message_id": "消息id或null", '
                '"direction": "回复方向/语气/要点", "reason": "判断理由"}')
        else:
            template = _i18n_t("qq_adapter_fmt_action_now",
                '{"action": "reply|skip", "at_user_id": "QQ号或null", '
                '"quote_message_id": "消息id或null", '
                '"direction": "回复方向/语气/要点", "reason": "判断理由"}')
        header = _i18n_t("qq_adapter_fmt_header",
            "输出格式（必须严格遵守：只输出一个 JSON 对象，不要输出任何解释或多余文字）：")
        return header + "\n" + template

    def placeholder_context(self) -> Dict[str, str]:
        """Current values for every ``{placeholder}`` the decision prompt may use.

        Rebuilt on each call so the clock tokens (``{time}``, ``{date}`` ...)
        are always current - the same policy ``src.chat`` applies to the
        persona prompt. Upper-case keys come from the core renderer; the
        lower-case ones in :data:`DECISION_PLACEHOLDERS` are this module's own.
        """
        model = str(getattr(self.client, "model", "") or "")
        context = dict(_build_placeholder_context(
            character_id=self.character_id,
            bot_name=self.bot_name or self.character_name,
            model=model,
        ))
        context["character_id"] = self.character_id
        context["character_name"] = self.character_name
        context["bot_name"] = self.bot_name or self.character_name
        context["model"] = model
        for name in ("date", "time", "datetime", "weekday", "timezone"):
            context[name] = context.get(name.upper(), "")
        return context

    def _render(self, text: str) -> str:
        return render_decision_prompt(text, self.placeholder_context())

    def decide(self, records: List[Dict[str, Any]], pending: List[Dict[str, Any]],
               chat_label: str = "", note: str = "",
               tool_catalog: str = "") -> Optional[ReplyDecision]:
        system = self._render(self.system_prompt)
        if self.persona:
            # The persona is rendered with the same context so the decider
            # sees the character the way the main model does (``{TIME}`` etc.
            # resolved) rather than the raw template.
            system += _i18n_t("qq_adapter_8510a0a47d", "\n\n【角色设定】\n") + self._render(self.persona)
        catalog = (tool_catalog or "").strip()
        if catalog and self.tool_catalog_cfg.get("enabled"):
            system += "\n\n" + catalog
        # Always pin the JSON contract at the very end of the system prompt,
        # regardless of which system prompt (default or custom) is in use.
        system += "\n\n" + self.format_spec
        user = self._build_user(records, pending, chat_label, note)
        log.debug("planner system prompt:\n%s", system)
        log.debug("planner user prompt:\n%s", user)
        try:
            raw = self.client.summarize(
                system, user, temperature=self.temperature, max_tokens=self.max_tokens,
            )
        except Exception as exc:
            log.exception(_i18n_t("qq_adapter_7070271e6a", "决策模型调用失败: %s"), exc)
            return None

        log.debug("planner raw response:\n%s", raw)

        data = _extract_json(raw)
        if data is None:
            log.warning(_i18n_t("qq_adapter_73e3975bb3", "决策模型返回无法解析: %r"), str(raw)[:200])
            return None

        def _clean(value: Any) -> Optional[str]:
            if value in (None, "", "null", "None", 0):
                return None
            return str(value)

        action = str(data.get("action") or "").strip().lower()
        if action not in _ACTIONS:
            # Legacy verdict (or a model that ignored the ``action`` field):
            # derive it from ``reply`` so old prompts keep working.
            action = "reply" if _truthy(data.get("reply")) else "skip"
        if action == "wait" and not self.wait_cfg.get("enabled"):
            log.info(_i18n_t("qq_adapter_ba4bd7b0ba", "决策模型返回 wait，但 decision.wait.enabled=false，按 skip 处理"))
            action = "skip"
        wait_seconds = 0.0
        reply_after_wait = True
        if action == "wait":
            wait_seconds = coerce_wait_seconds(
                data.get("wait_seconds"), self.wait_cfg)
            reply_after_wait = _truthy(data.get("reply_after_wait"), True)

        decision = ReplyDecision(
            reply=(action == "reply"),
            source="llm",
            reason=str(data.get("reason") or ""),
            at_user_id=_clean(data.get("at_user_id")),
            quote_message_id=_clean(data.get("quote_message_id")),
            direction=str(data.get("direction") or ""),
            action=action,
            wait_seconds=wait_seconds,
            reply_after_wait=reply_after_wait,
        )
        self._sanitize(decision, records, pending)
        log.debug("planner decision: action=%s reply=%s wait=%.0fs at=%s quote=%s"
                  " reason=%s direction=%s",
                  decision.action, decision.reply, decision.wait_seconds,
                  decision.at_user_id, decision.quote_message_id,
                  decision.reason, decision.direction)
        return decision

    def _sanitize(self, decision: ReplyDecision, records: List[Dict[str, Any]],
                  pending: List[Dict[str, Any]]) -> None:
        """Drop @ / quote targets that do not resolve to something real.

        The model sees QQ numbers and message ids in the transcript, so it can
        point at somebody who merely appears in the history (the "at 错人"
        case) or copy an id it hallucinated. Validating against the current
        batch and the records shown to it is cheaper and safer than trusting
        the JSON verbatim.
        """
        if not decision.reply:
            decision.at_user_id = None
            decision.quote_message_id = None
            return

        at = (decision.at_user_id or "").strip()
        if at and not self.allow_at:
            log.info(_i18n_t("qq_adapter_75526fff3c", "planner 已禁用@，丢弃目标 %r"), at)
            at = ""
        if at:
            # Only the senders of the messages actually being judged may be
            # @'d. Picking a QQ number out of earlier chatter means the bot
            # pings an innocent bystander.
            allowed = {
                str(m.get("user_id") or "").strip()
                for m in pending
                if not m.get("system") and m.get("user_id")
            }
            if not at.isdigit() or at not in allowed:
                log.info(_i18n_t("qq_adapter_5c588bf224", "planner 丢弃 @ 目标 %r（本批消息发送者=%s）"), at, sorted(allowed))
                at = ""
        decision.at_user_id = at or None

        quote = (decision.quote_message_id or "").strip()
        if quote:
            known = {
                str(m.get("message_id") or "").strip()
                for m in list(records) + list(pending)
                if m.get("message_id") not in (None, "")
            }
            if not _ID_RE.match(quote) or quote not in known:
                log.info(_i18n_t("qq_adapter_d4990757c2", "planner 丢弃未知引用消息 id %r"), quote)
                quote = ""
        decision.quote_message_id = quote or None

        # Quote already tells everyone who is being answered; adding @ on top
        # of it is pure noise.
        if decision.at_user_id and decision.quote_message_id:
            senders = {
                str(m.get("message_id") or "").strip(): str(m.get("user_id") or "").strip()
                for m in list(records) + list(pending)
            }
            if senders.get(decision.quote_message_id) == decision.at_user_id:
                decision.at_user_id = None

    def _build_user(self, records: List[Dict[str, Any]], pending: List[Dict[str, Any]],
                    chat_label: str, note: str = "") -> str:
        lines: List[str] = []
        lines.append(_i18n_t("qq_adapter_48a0734cf0", "当前会话：{0}", (chat_label or _i18n_t("qq_adapter_8194140095", 'QQ聊天'))))
        if note:
            lines.append(note)
        lines.append("")
        lines.append(_i18n_t("qq_adapter_c6a55231d9", "最近聊天记录（从旧到新，格式：[消息id] 昵称(QQ号): 内容，[你]是机器人自己，[系统]是系统事件）："))

        def _who(rec: Dict[str, Any]) -> str:
            if rec.get("is_self"):
                return _i18n_t("qq_adapter_9995ff12d5", "[你]")
            return f"{rec.get('name')}({rec.get('user_id')})"

        def _line(rec: Dict[str, Any]) -> str:
            head = f"[{rec.get('message_id')}] "
            if rec.get("system"):
                return head + str(rec.get("text"))
            return f"{head}{_who(rec)}: {rec.get('text')}"

        for r in records:
            lines.append(_line(r))
        lines.append("")
        lines.append(_i18n_t("qq_adapter_61d17d914c", "当前需要判断的消息："))
        for m in pending:
            lines.append(_line(m))

        wait_enabled = bool(self.wait_cfg.get("enabled"))
        lines.append("")
        if wait_enabled:
            budget = budget_text(self.wait_cfg)
            limit_note = (
                _i18n_t("qq_adapter_85782ad93a", "同一段对话{0}，超限会按 skip 处理。", (budget))
                if budget else _i18n_t("qq_adapter_8681b83569", "不要一直等下去，拿不准时就 reply 或 skip。"))
            if self.wait_cfg.get("replan", True):
                after_wait = (
                    _i18n_t("qq_adapter_eebe57818a", "超时后你会再判断一次：可以继续 wait，也可以把回复方向写进 "
                    "direction 主动开口，或 action=skip 保持沉默。"))
                after_note = (
                    _i18n_t("qq_adapter_1f9a04b52b", "- 连续 wait 是允许的（比如对方一直没说完），但别用来拖时间：")
                    + limit_note
                    + _i18n_t("qq_adapter_0063ce4ae4", "reply_after_wait 是超时后的默认意向（通常填 true 即可）。"))
            else:
                after_wait = (
                    _i18n_t("qq_adapter_cc073b6df3", "超时后不会重新询问：reply_after_wait=true 会按 direction "
                    "主动发言，false 则保持沉默。"))
                after_note = _i18n_t("qq_adapter_5efe5f48f6", "- 连续 wait 是允许的，但别用来拖时间：") + limit_note
            rules = [
                _i18n_t("qq_adapter_63dd0b12a3", "请判断这一刻要不要以角色身份接话，"
                "并严格按系统提示末尾给出的 JSON 格式输出。\n规则："),
                _i18n_t("qq_adapter_0220b18aba", "- action=reply 表示现在发言；action=skip 表示保持沉默，direction 可为空；"
                "action=wait 表示先等一等。"),
                _i18n_t("qq_adapter_ae7d973ab3", "- action=wait 只在对话明显没说完、对方可能马上继续发消息时使用：先不发言，等 wait_seconds 秒（默认 {0}，范围 {1}~{2}）。等待期间一旦有新消息，等待会被取消并按新消息重新判断，下次仍然可以 wait；", (format_wait_seconds(self.wait_cfg.get("default_seconds"))), (format_wait_seconds(self.wait_cfg.get("min_seconds"))), (format_wait_seconds(self.wait_cfg.get("max_seconds"))))
                + after_wait,
                after_note,
            ]
        else:
            rules = [
                _i18n_t("qq_adapter_b224a7de84", "请判断是否要以角色身份发言，"
                "并严格按系统提示末尾给出的 JSON 格式输出。\n规则："),
                _i18n_t("qq_adapter_4f676cd5d0", "- reply=false 表示保持沉默，则 direction 可为空。"),
            ]
        rules.extend([
            _i18n_t("qq_adapter_156cce6e6e", "- at_user_id 默认为 null。@ 是打断/点名，不是打招呼；只有确实要提醒、"
            "叫住「当前需要判断的消息」的发送者时才填，且必须原样抄他昵称后括号里的 QQ 号。"
            "绝不能 @ 历史记录里的其他人，也不要自己编号码；拿不准就填 null。"),
            _i18n_t("qq_adapter_a222a521bd", "- quote_message_id 默认为 null。只有当回复是在接/反驳某条具体旧消息、"
            "且不引用就看不出在说哪句时才填，并且只能原样抄上面 [消息id] 里的数字"
            "（id 可能是负数）；不要为了引用而引用。"),
            _i18n_t("qq_adapter_2ef8a6e809", "- 同一条回复一般只选 at 或 quote 其中一种，能正常接话就两个都填 null。"),
            _i18n_t("qq_adapter_3b8613b9be", "- direction 用一两句话说明该怎么回，可建议主动抛话题、接梗、吐槽或只做简短回应。"),
        ])
        if not self.custom_prompt:
            # Built-in behavioural default. Dropped when a custom
            # decision.system_prompt is configured, so that prompt (e.g. one
            # demanding strict silence during bystander chatter) stays the
            # final word on when to reply.
            rules.append(_i18n_t("qq_adapter_a39e110af7", "- 优先做自然的聊天参与者，不必每条都回复；私聊或被直接@时通常应当回复。"))
        rules.append(_i18n_t("qq_adapter_b3bb461d4b", "- 只输出 JSON。"))
        lines.append("\n".join(rules))
        return "\n".join(lines)


def build_decider(cfg: Dict[str, Any], app_config: Any, persona: str = "",
                  character_id: str = "", character_name: str = "",
                  bot_name: str = "") -> Optional[ReplyDecider]:
    """Create a ReplyDecider from the qq config, falling back to the main model.

    ``character_id`` / ``character_name`` / ``bot_name`` feed the
    ``{character_id}`` / ``{character_name}`` / ``{bot_name}`` placeholders;
    when omitted they fall back to the globally configured persona.
    """
    if not cfg or not cfg.get("enabled"):
        return None

    api_key = str(cfg.get("api_key") or "")
    base_url = str(cfg.get("base_url") or "")
    model = str(cfg.get("model") or "")
    if app_config is not None and not (api_key and base_url and model):
        main = app_config.main_model
        api_key = api_key or main.api_key
        base_url = base_url or main.base_url
        model = model or main.model

    if not (api_key and base_url and model):
        log.warning(_i18n_t("qq_adapter_affb9a8046", "决策模型配置不完整，已禁用"))
        return None

    params = cfg.get("params") or {}
    model_config = ModelConfig(
        api_key=api_key,
        base_url=base_url.rstrip("/"),
        model=model,
        params={
            "temperature": params.get("temperature", 0.3),
            "max_tokens": params.get("max_tokens", 1024),
        },
    )
    client = SummaryModelClient(model_config)
    timeout = cfg.get("timeout")
    if timeout:
        try:
            client.client.timeout = float(timeout)
        except Exception:
            pass
    if not persona and app_config is not None:
        persona = getattr(app_config.main_model, "system_prompt", "") or ""
    if not character_id and app_config is not None:
        character_id = getattr(app_config.main_model, "character_id", "") or ""
    character_id = str(character_id or "").strip()
    if not character_name:
        character_name = _lookup_persona_name(character_id)
    return ReplyDecider(client, cfg, persona=persona, character_id=character_id,
                        character_name=character_name, bot_name=bot_name)
