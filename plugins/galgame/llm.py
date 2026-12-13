"""Dialogue generation for the ``galgame`` plugin.

The visual novel is a *conversation*: scripted nodes handle the branches, and
``free`` nodes hand the floor to the main language model so the player can type
anything. This module builds that turn and turns the stream back into one
speakable line plus an emotion label.

Nothing here touches a WebUI/QQ session — the game owns its own history, which
is exactly what lets it run while the agent is idle.

Three jobs live here: a free-talk turn (the character answers), an improvised
beat (the model continues the story after a player-authored action), and a set
of *player-side* suggestions ("what could I do here?").
"""
from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any, Dict, List, Optional

from src.logger import get_logger

log = get_logger("galgame")

_EMO_RE = re.compile(r"<emo>\s*([a-zA-Z_]+)\s*</emo>", re.IGNORECASE)
_SPEAKER_RE = re.compile(r"^\s*[^\s:：]{1,12}\s*[:：]\s*")
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
#: Punctuation and filler dropped before comparing two scene descriptions.
_SCENE_NOISE_RE = re.compile(r"[\s\u3000，。、,.!！?？；;：:「」『』（）()【】\[\]~～\-—…·\"'“”]+")
#: Words that describe *art direction* rather than the place itself.
_SCENE_TAIL_RE = re.compile(
    r"(日系|动画|视觉小说|背景|插画|风格|无人物|柔和光晕|细腻色彩|高质量|干净构图|无文字)+$"
)

#: Emotion labels the frontend knows how to render.
EMOTIONS = ["normal", "smile", "happy", "shy", "sad", "surprised", "angry",
            "think", "love", "question", "sigh", "sweat", "awkward",
            "speechless", "shock"]


def build_system_prompt(config: Dict[str, Any], node: Optional[Dict[str, Any]] = None,
                        character: Optional[Dict[str, Any]] = None) -> str:
    merged = dict(config.get("character") or {})
    if character:
        merged.update({key: value for key, value in character.items() if value})
    name = str(merged.get("name") or "千雪")  # i18n: keep
    display = str(merged.get("display_name") or name)
    user = str(merged.get("address_user") or "主人")  # i18n: keep
    persona = str(merged.get("persona") or "").strip()
    emotions = "、".join(EMOTIONS)

    scene = ""
    if node:
        scene = (  # i18n: keep
            f"\n【当前场景】\n"
            f"玩家刚刚听到/看到的台词：{node.get('text') or '（无）'}\n"
            f"剧本要求：{node.get('prompt') or '自然接住玩家的话。'}\n"
        )

    persona_block = f"\n【角色设定】\n{persona}\n" if persona else ""  # i18n: keep

    return (  # i18n: keep
        f"""你正在一部日系视觉小说里扮演「{name}」，与玩家（你称呼对方为「{user}」）面对面。
{persona_block}
写作要求：
- 只写{display}的台词和必要的动作描写，动作放在全角括号里，例如：（尾巴轻轻晃了一下）。
- 一次回复 1~3 句，口语化、有生活气息。
- 不要写旁白、不要写标题、不要解释设定、不要输出 Markdown。
- 认真接住玩家说的话：先回应情绪，再自然推进话题，不要连续追问。
- 保持角色性格，绝对不要替玩家说话或行动。

情绪标注（必须放在回复最后，玩家看不到）：
<emo>标签</emo>，标签只能是：{emotions}。
{scene}"""
    )


_EMOTION_HINTS = (  # i18n: keep
    ("shy", ("脸红", "害羞", "害羞地", "耳朵抖", "才不是", "别、别")),
    ("angry", ("哼", "生气", "讨厌", "笨蛋", "气鼓鼓")),
    ("sad", ("难过", "对不起", "失落", "想哭", "低落")),
    ("surprised", ("诶？", "咦", "真的吗", "惊讶")),
    ("happy", ("嘿嘿", "太好了", "开心", "高兴")),
    ("smile", ("笑", "温柔", "喵~")),
    ("think", ("唔……", "我想想", "大概", "也许")),
)


def guess_emotion(text: str) -> str:
    """Lightweight fallback when the model forgets its ``<emo>`` tag."""
    body = str(text or "")
    for label, hints in _EMOTION_HINTS:
        if any(hint in body for hint in hints):
            return label
    return "normal"


def parse_reply(text: str) -> Dict[str, str]:
    """Split a model reply into ``{text, emotion}``."""
    raw = str(text or "").strip()
    emotion = "normal"
    match = _EMO_RE.search(raw)
    if match:
        label = match.group(1).lower()
        if label in EMOTIONS:
            emotion = label
        raw = (raw[: match.start()] + raw[match.end():]).strip()
    raw = _SPEAKER_RE.sub("", raw, count=1)
    raw = raw.strip().strip("「」").strip()
    if emotion == "normal":
        emotion = guess_emotion(raw)
    return {"text": raw, "emotion": emotion}


def normalize_scene(text: str) -> str:
    """Reduce a background description to the part that describes *the place*."""
    body = _SCENE_NOISE_RE.sub("", str(text or "").strip().lower())
    return _SCENE_TAIL_RE.sub("", body)


def _bigrams(text: str) -> set:
    body = str(text or "")
    if len(body) < 2:
        return {body} if body else set()
    return {body[index:index + 2] for index in range(len(body) - 1)}


def scene_similarity(first: str, second: str) -> float:
    """Jaccard overlap of character bigrams — cheap and language agnostic."""
    left, right = normalize_scene(first), normalize_scene(second)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    a, b = _bigrams(left), _bigrams(right)
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def same_scene(first: str, second: str, ratio: float = 0.72) -> bool:
    """True when two descriptions would produce (nearly) the same picture."""
    return scene_similarity(first, second) >= max(0.1, min(0.99, float(ratio)))


def apply_scene_rules(beat: Dict[str, Any], current_bg: str = "",
                      current_bg_prompt: str = "", enabled: bool = True,
                      ratio: float = 0.72) -> Dict[str, Any]:
    """Decide whether an improvised beat needs a brand-new background.

    The model is asked to echo the current background word-for-word when the
    scene has not moved. Models paraphrase anyway, so a near-duplicate is
    treated as "same place" too: regenerating a hallway because the wording
    changed by two characters would cost half a minute of black screen.

    Returns ``{"scene", "bg", "bg_prompt", "changed"}`` — ``scene`` is empty
    when the beat should keep the picture it already has, and ``bg`` /
    ``bg_prompt`` carry that picture so the new node inherits it.
    """
    scene = str((beat or {}).get("scene") or "").strip()
    base_bg = str(current_bg or "").strip()
    base_prompt = str(current_bg_prompt or "").strip()
    if not enabled:
        scene = ""
    if scene and base_prompt and same_scene(scene, base_prompt, ratio):
        scene = ""
    beat["scene"] = scene
    return {
        "scene": scene,
        "bg": base_bg,
        "bg_prompt": base_prompt,
        "changed": bool(scene),
    }


def build_messages(config: Dict[str, Any], node: Dict[str, Any],
                   history: List[Dict[str, Any]], user_text: str,
                   character: Optional[Dict[str, Any]] = None) -> List[Dict[str, str]]:
    story_cfg = config.get("story") or {}
    limit = max(2, int(story_cfg.get("replay_messages") or 24))
    messages: List[Dict[str, str]] = [
        {"role": "system", "content": build_system_prompt(config, node, character)}
    ]
    for entry in (history or [])[-limit:]:
        role = "assistant" if str(entry.get("role")) == "assistant" else "user"
        text = str(entry.get("text") or "").strip()
        if text:
            messages.append({"role": role, "content": text})
    messages.append({"role": "user", "content": str(user_text or "").strip() or "……"})
    return messages


# --------------------------------------------------------------- AI branching
#: The model is asked for a tiny JSON scene rather than prose, so the game can
#: keep its own node graph (background changes, emotion, options) intact.
def build_branch_messages(config: Dict[str, Any], character: Dict[str, Any],
                          node: Optional[Dict[str, Any]], history: List[Dict[str, Any]],
                          action: str, affection: int,
                          story_meta: Optional[Dict[str, Any]] = None,
                          bg_prompt: str = "") -> List[Dict[str, str]]:
    name = str(character.get("name") or "千雪")  # i18n: keep
    display = str(character.get("display_name") or name)
    user = str(character.get("address_user") or "主人")  # i18n: keep
    persona = str(character.get("persona") or "").strip()
    scene = str((node or {}).get("text") or "").strip()
    # The node itself often has no background (a choice node inherits the frame
    # of the line before it), so the frontend passes what is on screen.
    background = str(bg_prompt or (node or {}).get("bg_prompt") or "").strip()
    title = str((story_meta or {}).get("title") or "")
    branch_cfg = config.get("branch") or {}
    option_count = max(2, min(4, int(branch_cfg.get("options") or 3)))
    context_limit = max(4, int(branch_cfg.get("context_messages") or 16))
    scene_change = bool(branch_cfg.get("scene_change", True))
    if scene_change:
        scene_rule = (  # i18n: keep
            "如果这一步让角色和玩家换了地方（走出房间、上了屋顶、进了厨房或走到街上），"
            "或者时间/天气明显变了（黄昏入夜、开始下雨、天亮了），就写一句新的背景描述："
            "地点、时间、光线，画面里不要出现人物，也不要写文字；"
            "如果还在同一个地点，就把【当前背景】一字不改地复制进 scene，不要改写。"
        )
    else:
        scene_rule = "保持【当前背景】不变，把它的描述原样复制进 scene。"  # i18n: keep

    chat: List[str] = []
    for entry in (history or [])[-context_limit:]:
        who = display if str(entry.get("role")) == "assistant" else user
        text = str(entry.get("text") or "").strip()
        if text:
            chat.append(f"{who}：{text}")
    recent = "\n".join(chat) or "（还没有对话）"  # i18n: keep

    system = (  # i18n: keep
        f"""你是一部日系视觉小说的编剧，角色是「{name}」（{display}）。
{persona}

现在玩家在自由输入里做出了一个举动/说了一句话，你要写下一小段剧情，并给出几个新的选择。

写作规则：
- 每句 lines[].text 都必须是{display}真正说出口的话；动作/神态写进 emotion，最多在句末补一处简短的全角括号，不要整句都是括号里的描写。
- 如果角色设定禁止动作描写（例如明确要求只用台词），那就完全不要写括号。
- 绝对不要替玩家说话、行动或决定，也不要写旁白视角的“你”的动作。
- 2~4 句对白，生活化、有温度，符合角色性格；不要写 Markdown、标题、解释。
- 每个选项必须是玩家可以主动做的事，彼此差异明显（温柔 / 调皮 / 大胆之类），最多 {option_count} 个。
- 好感度变化范围 -2 到 3，必须是整数。
- 背景必须跟着剧情走：{scene_rule}
- 只有当剧情真的走到结局时才把 ending 设为 true，并给出 ending_text。

只输出一个 JSON 对象，不要输出任何其他文字：
{{
  "lines": [{{"text": "对白", "emotion": "normal", "sfx": ""}}],
  "options": [{{"text": "玩家可以做的事", "affection": 2}}],
  "scene": "背景描述；不换场景就原样复制【当前背景】",
  "prompt": "给玩家的选择提示，一句话",
  "ending": false,
  "ending_text": ""
}}
emotion 只能是：{ "、".join(EMOTIONS) }；
sfx 可留空，或从 bell/heartbeat/page/chime/rain 中选一个。"""
    )

    user_msg = (
        f"【作品】{title}\n"  # i18n: keep
        f"【当前好感度】{affection}\n"
        f"【当前背景】{background or '（还没有背景，请给一句）'}\n"
        f"【上一句台词】{scene or '（无）'}\n"
        f"【最近对话】\n{recent}\n\n"
        f"【玩家刚刚做的事】{str(action or '').strip()}\n\n"
        f"请写出{display}的反应，并给出新的选项。"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user_msg},
    ]


# ------------------------------------------------------------- suggestions
#: The player is staring at an empty input box. Rather than guess prose, the
#: model is asked for a handful of *player-side* actions: short, distinct, and
#: in the same JSON shape the frontend already renders as chips.
def build_suggest_messages(config: Dict[str, Any], character: Dict[str, Any],
                           node: Optional[Dict[str, Any]],
                           history: List[Dict[str, Any]], affection: int = 0,
                           story_meta: Optional[Dict[str, Any]] = None,
                           avoid: Optional[List[str]] = None,
                           bg_prompt: str = "") -> List[Dict[str, str]]:
    name = str(character.get("name") or "千雪")  # i18n: keep
    display = str(character.get("display_name") or name)
    user = str(character.get("address_user") or "主人")  # i18n: keep
    persona = str(character.get("persona") or "").strip()
    scene = str((node or {}).get("text") or "").strip()
    background = str(bg_prompt or (node or {}).get("bg_prompt") or "").strip()
    title = str((story_meta or {}).get("title") or "")
    suggest_cfg = (config.get("branch") or {}).get("suggest") or {}
    count = max(2, min(4, int(suggest_cfg.get("count") or 3)))
    context_limit = max(4, int((config.get("branch") or {}).get("context_messages") or 12))

    chat: List[str] = []
    for entry in (history or [])[-context_limit:]:
        who = display if str(entry.get("role")) == "assistant" else user
        text = str(entry.get("text") or "").strip()
        if text:
            chat.append(f"{who}：{text}")
    recent = "\n".join(chat) or "（还没有对话）"  # i18n: keep

    seen: List[str] = []
    for item in avoid or []:
        text = str(item or "").strip()
        if text and text not in seen:
            seen.append(text)
    avoid_block = ("\n".join(f"- {text}" for text in seen[:12])
                   or "（无）")  # i18n: keep

    system = (  # i18n: keep
        f"""你是一部日系视觉小说的编剧，现在轮到玩家做决定，你要帮玩家想几个可以主动做的举动。
角色是「{name}」（{display}），玩家被{display}称呼为「{user}」。
{persona}

写作规则：
- 每一条都必须是玩家（{user}）的动作或对{display}说的话，绝对不要写{display}的反应、台词或心理。
- 每条 8~22 个字，是一个可以直接执行的短句，省略主语；不要加序号、引号、括号说明或句末解释。
- 彼此差异明显：温柔、调皮、大胆、认真之类，让人一眼看出不同路线。
- 贴合当前场景和角色关系，可以自然地引用刚刚聊到的东西；不要凭空跳场景。
- 不要提议暴力、危险、违法或明显出戏（例如关掉游戏、修改设定）的行为。
- 不要重复玩家已经用过或已经出现过的选项。

已有选项（禁止重复）：
{avoid_block}

只输出一个 JSON 对象，不要输出其他文字：
{{"options": [{{"text": "玩家的举动", "tone": "温柔"}}]}}
tone 用两个字的词概括风格，例如 温柔 / 调皮 / 大胆 / 认真。
一共输出 {count} 条。"""
    )

    user_msg = (
        f"【作品】{title}\n"  # i18n: keep
        f"【当前好感度】{affection}\n"
        f"【当前背景】{background or '沿用上一幕'}\n"
        f"【上一句台词】{scene or '（无）'}\n"
        f"【最近对话】\n{recent}\n\n"
        f"请给出 {count} 个玩家此刻可以做的事。"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user_msg},
    ]


def _extract_json(raw: str) -> Optional[Dict[str, Any]]:
    """Pull the first balanced JSON object out of a model reply."""
    body = _FENCE_RE.sub("", str(raw or "").strip())
    start = body.find("{")
    if start < 0:
        return None
    depth = 0
    in_string = False
    escaped = False
    for index in range(start, len(body)):
        char = body[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                try:
                    parsed = json.loads(body[start:index + 1])
                except Exception:
                    return None
                return parsed if isinstance(parsed, dict) else None
    return None


def parse_beat(raw: str) -> Optional[Dict[str, Any]]:
    """Validate a model reply into a safe beat document."""
    data = _extract_json(raw)
    if data is None:
        return None
    lines_in = data.get("lines")
    if not isinstance(lines_in, list):
        lines_in = []
    lines: List[Dict[str, str]] = []
    for item in lines_in:
        if isinstance(item, str):
            item = {"text": item}
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        emotion = str(item.get("emotion") or "normal").lower()
        if emotion not in EMOTIONS:
            emotion = guess_emotion(text)
        sfx = str(item.get("sfx") or "").strip().lower()
        lines.append({"text": text, "emotion": emotion, "sfx": sfx})
        if len(lines) >= 5:
            break
    options: List[Dict[str, Any]] = []
    for item in data.get("options") or []:
        if isinstance(item, str):
            item = {"text": item, "affection": 1}
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        try:
            affection = int(item.get("affection") or 0)
        except (TypeError, ValueError):
            affection = 0
        options.append({"text": text[:80], "affection": max(-2, min(3, affection))})
        if len(options) >= 4:
            break
    if not lines and not options:
        return None
    return {
        "lines": lines,
        "options": options,
        "scene": str(data.get("scene") or "").strip()[:400],
        "prompt": str(data.get("prompt") or "").strip()[:120],
        "ending": bool(data.get("ending")),
        "ending_text": str(data.get("ending_text") or "").strip()[:600],
    }


_OPTION_PREFIX_RE = re.compile(
    r"^\s*(?:[-–—*·•]+|\d{1,2}\s*[.、)）]|[（(]\s*[0-9一二三四五]{1,2}\s*[)）])\s*"
)
_QUOTE_PAIRS = (("“", "”"), ("「", "」"), ("『", "』"), ('"', '"'), ("'", "'"))


def _clean_option_text(text: Any) -> str:
    """Strip the debris models love to wrap around a one-line suggestion."""
    value = str(text or "").strip()
    value = _OPTION_PREFIX_RE.sub("", value).strip()
    for left, right in _QUOTE_PAIRS:
        if (value.startswith(left) and value.endswith(right)
                and len(value) > len(left) + len(right)):
            value = value[len(left):-len(right)].strip()
    return value.replace("\n", " ").strip()


def parse_suggestions(raw: str, limit: int = 3) -> List[Dict[str, str]]:
    """Validate a model reply into ``[{text, tone}]`` — player-side actions."""
    data = _extract_json(raw)
    if data is None:
        return []
    items = data.get("options")
    if isinstance(items, str):
        items = [items]
    if not isinstance(items, list):
        return []
    out: List[Dict[str, str]] = []
    seen = set()
    for item in items:
        if isinstance(item, str):
            item = {"text": item}
        if not isinstance(item, dict):
            continue
        raw_text = item.get("text")
        if not isinstance(raw_text, str):
            continue
        text = _clean_option_text(raw_text)
        if not text or text in seen or len(text) > 60:
            continue
        seen.add(text)
        tone = _clean_option_text(item.get("tone"))[:8]
        out.append({"text": text[:40], "tone": tone})
        if len(out) >= max(1, limit):
            break
    return out


def salvage_suggestions(raw: str, limit: int = 3) -> List[Dict[str, str]]:
    """Last resort: models do drift into plain one-per-line prose."""
    out: List[Dict[str, str]] = []
    seen = set()
    for line in str(raw or "").splitlines():
        text = _clean_option_text(line)
        if not text or text in seen or len(text) > 60:
            continue
        if text.startswith(("```", "{", "}", "[", "]")):
            continue
        # Leftover JSON keys are not player actions.
        if '"options"' in text or '"text"' in text or '"tone"' in text:
            continue
        seen.add(text)
        out.append({"text": text[:40], "tone": ""})
        if len(out) >= max(1, limit):
            break
    return out


def offline_suggestions(config: Optional[Dict[str, Any]] = None,
                        limit: int = 3) -> List[Dict[str, str]]:
    """Playable ideas that need no model, so the button never does nothing."""
    cfg = ((config or {}).get("branch") or {}).get("suggest") or {}
    raw = cfg.get("offline")
    items = ([str(item).strip() for item in raw if str(item).strip()]
             if isinstance(raw, list) else [])
    if len(items) < 2:
        items = [  # i18n: keep
            "轻轻握住她的手",
            "笑着把话题岔开",
            "什么也不说，安静地看着她",
        ]
    return [{"text": _clean_option_text(item)[:40], "tone": ""}
            for item in items[: max(1, limit)] if _clean_option_text(item)]


def beat_to_nodes(beat: Dict[str, Any], character: Dict[str, Any],
                  inherit: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Turn a parsed beat into story nodes the frontend already understands.

    ``inherit`` carries the background the beat is playing against. When the
    beat does not change the scene, the first node copies that background so
    the picture stays put (and a reload restores the same frame).
    """
    speaker = str(character.get("display_name") or character.get("name") or "")
    token = f"{int(time.time() * 1000) % 0xFFFFFF:x}{uuid.uuid4().hex[:6]}"
    lines = beat.get("lines") or []
    if not lines:
        lines = [{"text": "……", "emotion": "think", "sfx": ""}]
    nodes: Dict[str, Dict[str, Any]] = {}
    ids: List[str] = []
    scene = str(beat.get("scene") or "").strip()
    keep_bg = str((inherit or {}).get("bg") or "").strip()
    keep_prompt = str((inherit or {}).get("bg_prompt") or "").strip()
    for index, line in enumerate(lines):
        node_id = f"dyn_{token}_{index}"
        node = {
            "id": node_id,
            "type": "line",
            "speaker": speaker,
            "emotion": line.get("emotion") or "normal",
            "text": str(line.get("text") or ""),
            "next": "",
        }
        if line.get("sfx"):
            node["sfx"] = line["sfx"]
        if index == 0:
            if scene:
                node["bg_prompt"] = scene
                node["bg"] = f"dyn_{token}"
            elif keep_prompt or keep_bg:
                # Same place: inherit instead of drawing the room again.
                if keep_bg:
                    node["bg"] = keep_bg
                if keep_prompt:
                    node["bg_prompt"] = keep_prompt
        nodes[node_id] = node
        ids.append(node_id)
    for index in range(len(ids) - 1):
        nodes[ids[index]]["next"] = ids[index + 1]

    last_id = ids[-1]
    if beat.get("ending"):
        nodes[last_id]["type"] = "end"
        nodes[last_id]["next"] = ""
        if beat.get("ending_text"):
            nodes[last_id]["text"] = str(beat["ending_text"])
        return {"nodes": nodes, "start": ids[0], "dynamic": True}

    options = beat.get("options") or []
    if options:
        choice_id = f"dyn_{token}_choice"
        nodes[choice_id] = {
            "id": choice_id,
            "type": "choice",
            "speaker": speaker,
            "emotion": "normal",
            "text": str(beat.get("prompt") or "接下来，你想怎么做？"),  # i18n: keep
            "next": "",
            "allow_custom": True,
            "custom_hint": "也可以自己写一句，剧情会顺着你的选择继续。",  # i18n: keep
            "options": [
                {
                    "text": str(option.get("text") or ""),
                    "next": "",
                    "affection": int(option.get("affection") or 0),
                    "dynamic": True,
                }
                for option in options
                if str(option.get("text") or "").strip()
            ],
        }
        nodes[last_id]["next"] = choice_id
    else:
        # No options invented: let the player keep improvising on the same beat.
        nodes[last_id]["next"] = last_id
        nodes[last_id]["type"] = "free"
        nodes[last_id]["prompt"] = "继续自然地说下去吧。"  # i18n: keep
        nodes[last_id]["max_turns"] = 3
    return {"nodes": nodes, "start": ids[0], "dynamic": True}


class GalgameLLM:
    """Thin, failure-tolerant wrapper around the shared main model client."""

    def __init__(self, config: Dict[str, Any], main_model_config: Any = None):
        self._config = config or {}
        self._model_config = main_model_config
        self._client = None
        self._error = ""

    def _ensure_client(self):
        if self._client is not None or self._error:
            return self._client
        try:
            from src.models import MainModelClient

            cfg = self._model_config
            if cfg is None:
                try:
                    import os
                    from src.config import AppConfig

                    path = os.getenv("CHIYUKI_CONFIG") or "config.json"
                    cfg = AppConfig.from_file(path).main_model
                except Exception as exc:
                    self._error = f"读取主模型配置失败：{exc}"  # i18n: keep
                    log.warning(self._error)
                    cfg = None
            if cfg is None:
                self._error = "没有可用的主模型配置"  # i18n: keep
                return None
            self._client = MainModelClient(cfg)
        except Exception as exc:  # pragma: no cover - config dependent
            self._error = f"主模型初始化失败：{exc}"  # i18n: keep
            log.warning(self._error)
        return self._client

    @property
    def available(self) -> bool:
        return self._ensure_client() is not None

    def _stream(self, client, messages: List[Dict[str, str]]) -> str:
        """Collect a streamed chat completion into one plain string."""
        chunks: List[str] = []
        for chunk in client.stream_chat(messages=messages):
            if not isinstance(chunk, dict):
                continue
            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            piece = delta.get("content")
            if piece:
                chunks.append(str(piece))
        return "".join(chunks)

    def reply(self, node: Dict[str, Any], history: List[Dict[str, Any]],
              user_text: str,
              character: Optional[Dict[str, Any]] = None) -> Dict[str, str]:
        fallback = str((self._config.get("story") or {}).get("offline_reply")
                       or "（轻轻歪头）……刚才好像走神了一下，能再说一遍吗？")  # i18n: keep
        client = self._ensure_client()
        if client is None:
            return {"text": fallback, "emotion": "think", "offline": True}

        messages = build_messages(self._config, node, history, user_text, character)
        try:
            raw = self._stream(client, messages)
        except Exception as exc:
            log.warning("galgame 自由对话调用失败: %s", exc)  # i18n: keep
            return {"text": fallback, "emotion": "think", "offline": True,
                    "error": str(exc)[:200]}

        parsed = parse_reply(raw)
        if not parsed["text"]:
            parsed = {"text": fallback, "emotion": "think", "offline": True}
        return parsed

    def branch(self, node: Optional[Dict[str, Any]], history: List[Dict[str, Any]],
               action: str, affection: int, character: Dict[str, Any],
               story_meta: Optional[Dict[str, Any]] = None,
               base_bg: str = "", base_bg_prompt: str = "") -> Dict[str, Any]:
        """Improvise the next beat for a player-authored action.

        Returns ``{nodes, start, dynamic, offline?}`` — exactly the shape the
        story store and the frontend already speak. On any failure an offline
        beat is returned so the player is never stuck staring at a dead input.
        """
        branch_cfg = self._config.get("branch") or {}
        current_bg = base_bg or str((node or {}).get("bg") or "")
        current_prompt = base_bg_prompt or str((node or {}).get("bg_prompt") or "")
        client = self._ensure_client()
        if client is None:
            return offline_beat(character, "think",
                                str(branch_cfg.get("offline_text") or ""))
        messages = build_branch_messages(self._config, character, node, history,
                                         action, affection, story_meta,
                                         bg_prompt=current_prompt)
        try:
            raw = self._stream(client, messages)
        except Exception as exc:
            log.warning("galgame 即兴剧情调用失败: %s", exc)  # i18n: keep
            beat = offline_beat(character, "think",
                                str(branch_cfg.get("offline_text") or ""))
            beat["error"] = str(exc)[:200]
            return beat
        parsed = parse_beat(raw)
        if parsed is None:
            beat = offline_beat(character, "think",
                                str(branch_cfg.get("offline_text") or ""))
            beat["offline"] = True
            return beat
        scene_info = apply_scene_rules(
            parsed,
            current_bg=current_bg,
            current_bg_prompt=current_prompt,
            enabled=bool(branch_cfg.get("scene_change", True)),
            ratio=float(branch_cfg.get("scene_reuse_ratio") or 0.72),
        )
        if scene_info["changed"]:
            log.info("galgame 场景切换：%s", scene_info["scene"][:60])  # i18n: keep
        result = beat_to_nodes(parsed, character, inherit=scene_info)
        result["offline"] = False
        result["scene"] = {
            "changed": bool(scene_info["changed"]),
            "bg": scene_info["bg"],
            "bg_prompt": scene_info["scene"] or scene_info["bg_prompt"],
        }
        return result

    def suggest(self, node: Optional[Dict[str, Any]],
                history: List[Dict[str, Any]], affection: int = 0,
                character: Optional[Dict[str, Any]] = None,
                story_meta: Optional[Dict[str, Any]] = None,
                avoid: Optional[List[str]] = None,
                bg_prompt: str = "") -> Dict[str, Any]:
        """Propose a few things the *player* could do next.

        Returns ``{options, offline, error?}`` and never leaves the UI with an
        empty list: an unreachable model still yields playable ideas.
        """
        cfg = (self._config.get("branch") or {}).get("suggest") or {}
        limit = max(2, min(4, int(cfg.get("count") or 3)))
        client = self._ensure_client()
        if client is None:
            return {"options": offline_suggestions(self._config, limit),
                    "offline": True, "error": self._error or "model unavailable"}
        messages = build_suggest_messages(self._config, character or {}, node,
                                          history, affection, story_meta, avoid,
                                          bg_prompt=bg_prompt)
        try:
            raw = self._stream(client, messages)
        except Exception as exc:
            log.warning("galgame 建议选项调用失败: %s", exc)  # i18n: keep
            return {"options": offline_suggestions(self._config, limit),
                    "offline": True, "error": str(exc)[:200]}
        options = parse_suggestions(raw, limit) or salvage_suggestions(raw, limit)
        if not options:
            return {"options": offline_suggestions(self._config, limit),
                    "offline": True}
        return {"options": options, "offline": False}


def offline_beat(character: Dict[str, Any], emotion: str = "think",
                 text: str = "") -> Dict[str, Any]:
    """A playable beat that needs no model: one apologetic line and a retry."""
    line = str(text or "").strip() or "（她轻轻歪了歪头）……唔，刚才那句话，我好像没接住呢。"  # i18n: keep
    beat = {
        "lines": [{"text": line, "emotion": emotion, "sfx": "question"}],
        "options": [
            {"text": "再说一次刚才的话", "affection": 1},  # i18n: keep
            {"text": "换个话题，聊聊别的", "affection": 0},  # i18n: keep
            {"text": "安静地陪她坐一会儿", "affection": 2},  # i18n: keep
        ],
        "prompt": "接下来，你想怎么做？",  # i18n: keep
        "ending": False,
    }
    result = beat_to_nodes(beat, character)
    result["offline"] = True
    return result
