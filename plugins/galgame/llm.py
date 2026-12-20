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

An improvised beat is a JSON *mini-scene*, not prose: optional narration, the
cast and their expressions/actions, the spoken lines, a music mood and the
player's next options. Keeping those as separate fields is what lets the game
show a stage action without reading it aloud, or change the BGM without
touching the dialogue. The ``scene`` may also carry a cast, which turns a plain
background into a full CG.

A chosen option is run through :func:`build_refine_messages` first: a menu
entry ("替她拎过那袋鸡蛋") becomes the thing the player actually does, and that
sentence — not the label — is what the next beat reacts to.
"""
from __future__ import annotations

import copy
import json
import re
import time
import uuid
from typing import Any, Dict, List, Optional

from src.logger import get_logger

from .story import select_ending_branch
from .translate import (build_batch_translate_messages, build_translate_messages,
                        cache_get, cache_put_many, language_instruction,
                        needs_translation, normalise_language,
                        parse_batch_translation, parse_translation,
                        translation_key)

log = get_logger("galgame")


def _ui_language(config: Optional[Dict[str, Any]], override: str = "") -> str:
    """Resolve the language generated text should be written in."""
    if str(override or "").strip():
        return normalise_language(override, "zh")
    block = (config or {}).get("language") or {}
    if isinstance(block, dict):
        return normalise_language(block.get("ui"), "zh")
    return "zh"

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

#: Speaker label of an AI-authored narration line. Narration never goes
#: through TTS: the frontend only voices lines spoken by the heroine.
NARRATOR = "旁白"  # i18n: keep

#: Music moods a continuation may pick. ``theme`` is the game's own bed,
#: ``rain``/``festival`` reuse the ambient tracks, ``silence`` fades it out,
#: and an empty string means "keep whatever is playing".
MUSIC_MOODS = ("theme", "rain", "festival", "silence")

#: Sound-effect cues a narration/dialogue line may trigger.
SFX_CUES = frozenset({
    "click", "hover", "select", "confirm", "page", "error", "chime", "bell",
    "start", "heartbeat", "shock", "sigh", "question", "rain", "fireworks",
    "bgm",
})

#: Loose spellings models use for the music field.
_MUSIC_ALIASES = {
    "theme": "theme", "main": "theme", "daily": "theme", "calm": "theme",
    "warm": "theme", "normal": "theme", "peaceful": "theme", "bgm": "theme",
    "ambient": "rain",
    "rain": "rain", "rainy": "rain", "night": "rain", "sad": "rain",
    "melancholy": "rain", "quiet": "rain",
    "festival": "festival", "fireworks": "festival", "festive": "festival",
    "happy": "festival", "upbeat": "festival", "celebration": "festival",
    "silence": "silence", "none": "silence", "stop": "silence",
    "off": "silence", "mute": "silence", "silent": "silence",
}


def normalise_music(value: Any) -> str:
    """Map whatever the model wrote into a music mood, or ``""`` to keep.

    Unknown values fall back to "keep playing", which is always safe: a wrong
    cue would be worse than no cue at all.
    """
    raw = value
    if isinstance(value, dict):
        raw = (value.get("mood") or value.get("name") or value.get("cue")
               or value.get("track") or value.get("bgm") or "")
    if isinstance(raw, bool):
        return "silence" if raw is False else ""
    key = str(raw or "").strip().lower()
    if not key:
        return ""
    if key in MUSIC_MOODS:
        return key
    if key in _MUSIC_ALIASES:
        return _MUSIC_ALIASES[key]
    # Chinese one-word moods the model may slip in.
    if any(word in key for word in ("雨", "夜")):  # i18n: keep
        return "rain"
    if any(word in key for word in ("祭典", "烟花", "热闹")):  # i18n: keep
        return "festival"
    if any(word in key for word in ("安静", "静默", "无声")):  # i18n: keep
        return "silence"
    if any(word in key for word in ("日常", "温柔", "平静")):  # i18n: keep
        return "theme"
    return ""


def build_system_prompt(config: Dict[str, Any], node: Optional[Dict[str, Any]] = None,
                        character: Optional[Dict[str, Any]] = None,
                        language: str = "") -> str:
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
    lang_rule = language_instruction(_ui_language(config, language))

    return (  # i18n: keep
        f"""你正在一部日系视觉小说里扮演「{name}」，与玩家（你称呼对方为「{user}」）面对面。
{persona_block}
写作要求：
- {lang_rule}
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


#: Time-of-day / weather cues. The same room at dusk and at midnight is a
#: different picture, but a model that only tweaks ``午后晴天`` → ``黄昏``
#: would still score as a near-duplicate by bigrams alone. These tags force a
#: redraw when the atmosphere actually changed.
_ATMOSPHERE_GROUPS = (  # i18n: keep
    ("dawn", ("清晨", "早晨", "黎明", "拂晓", "破晓", "朝阳", "晨光", "日出", "朝霞")),
    ("day", ("午后", "正午", "中午", "白天", "白昼", "晴空", "晴天", "晴朗",
             "阳光明媚", "阳光", "晴")),
    ("dusk", ("黄昏", "傍晚", "夕阳", "斜阳", "落日", "晚霞", "暮色", "日落",
              "残阳", "入夜")),
    ("night", ("深夜", "夜晚", "夜里", "夜色", "午夜", "凌晨", "星空", "月光",
               "月夜", "夜幕", "夜间")),
    ("rain", ("下雨", "小雨", "大雨", "细雨", "雨声", "雨中", "雨天", "雨")),
    ("snow", ("下雪", "大雪", "小雪", "雪景", "飘雪", "雪")),
    ("fog", ("薄雾", "雾气", "大雾", "雾")),
    ("cloudy", ("阴天", "多云", "乌云", "阴沉")),
)


def _atmosphere_tags(text: str) -> set:
    body = str(text or "")
    return {tag for tag, words in _ATMOSPHERE_GROUPS
            if any(word in body for word in words)}


def scene_similarity(first: str, second: str) -> float:
    """Jaccard overlap of character bigrams — cheap and language agnostic."""
    left, right = normalize_scene(first), normalize_scene(second)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    # A changed time of day or weather is a new picture even when the place
    # wording is almost identical.
    if _atmosphere_tags(first) != _atmosphere_tags(second):
        return 0.0
    a, b = _bigrams(left), _bigrams(right)
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def same_scene(first: str, second: str, ratio: float = 0.72) -> bool:
    """True when two descriptions would produce (nearly) the same picture."""
    return scene_similarity(first, second) >= max(0.1, min(0.99, float(ratio)))


#: Fragments a CG prompt leaves behind when it gets mistaken for a background.
_CG_ECHO_MARKERS = ("画面中：", "画面中:", "人物与背景融为一体的CG构图",  # i18n: keep
                    "人物与背景融为一体")  # i18n: keep
_LOOK_SUFFIX_RE = re.compile(r"[，,]\s*[^，,]{1,12}的外观\s*[：:]")


def strip_cg_prompt(text: str) -> str:
    """Recover the plain background description from a CG-flavoured prompt.

    A CG prompt names the people painted into the picture (``画面中：千雪…``)
    and carries the heroine's appearance fragment. If such a string ever ends
    up as the *background* prompt, every later scene that echoes it looks like
    another CG — the stage stops painting plain scenes altogether. Backgrounds
    are always people-free, so trimming those fragments is lossless.
    """
    body = str(text or "").strip()
    if not body:
        return ""
    for marker in _CG_ECHO_MARKERS:
        idx = body.find(marker)
        if idx > 0:
            body = body[:idx].rstrip("，,、 ")
        elif idx == 0:
            body = ""
            break
    match = _LOOK_SUFFIX_RE.search(body)
    if match and match.start() > 0:
        body = body[:match.start()].rstrip("，, ")
    return body.strip("，, ")


def apply_scene_rules(beat: Dict[str, Any], current_bg: str = "",
                      current_bg_prompt: str = "", enabled: bool = True,
                      ratio: float = 0.72, current_cg: bool = False) -> Dict[str, Any]:
    """Decide whether an improvised beat needs a brand-new background.

    The model is asked to echo the current background word-for-word when the
    scene has not moved. Models paraphrase anyway, so a near-duplicate is
    treated as "same place" too: regenerating a hallway because the wording
    changed by two characters would cost half a minute of black screen.

    Returns ``{"scene", "bg", "bg_prompt", "cg", "changed"}`` — ``scene`` is
    empty when the beat should keep the picture it already has, and ``bg`` /
    ``bg_prompt`` / ``cg`` carry that picture so the new node inherits it.
    """
    scene = strip_cg_prompt(str((beat or {}).get("scene") or ""))
    base_bg = str(current_bg or "").strip()
    base_prompt = strip_cg_prompt(current_bg_prompt)
    if not enabled:
        scene = ""
    if scene and base_prompt and same_scene(scene, base_prompt, ratio):
        scene = ""
    beat["scene"] = scene
    return {
        "scene": scene,
        "bg": base_bg,
        "bg_prompt": base_prompt,
        "cg": bool(current_cg),
        "changed": bool(scene),
    }


def build_messages(config: Dict[str, Any], node: Dict[str, Any],
                   history: List[Dict[str, Any]], user_text: str,
                   character: Optional[Dict[str, Any]] = None,
                   language: str = "",
                   memory_summary: str = "") -> List[Dict[str, str]]:
    story_cfg = config.get("story") or {}
    limit = max(2, int(story_cfg.get("replay_messages") or 24))
    system = build_system_prompt(config, node, character, language=language)
    # Long-term continuity: the replay window only covers the recent lines;
    # the rolling summary carries everything older than that.
    if str(memory_summary or "").strip():
        system += ("\n\n【前情提要】这是更早剧情的摘要，请保持剧情与它连贯：\n"  # i18n: keep
                   + str(memory_summary).strip())
    messages: List[Dict[str, str]] = [
        {"role": "system", "content": system}
    ]
    for entry in (history or [])[-limit:]:
        role = "assistant" if str(entry.get("role")) == "assistant" else "user"
        text = str(entry.get("text") or "").strip()
        if not text:
            continue
        # Narration was never *said*: mark it so the model does not treat it
        # as one of its own spoken lines.
        if role == "assistant" and str(entry.get("speaker") or "") == NARRATOR:
            text = f"（{NARRATOR}）{text}"  # i18n: keep
        messages.append({"role": role, "content": text})
    messages.append({"role": "user", "content": str(user_text or "").strip() or "……"})
    return messages


# --------------------------------------------------------------- AI branching
#: The model is asked for a tiny JSON scene rather than prose, so the game can
#: keep its own node graph (background changes, emotion, options) intact.
def _ending_rule(node: Optional[Dict[str, Any]],
                 history: List[Dict[str, Any]],
                 story_meta: Optional[Dict[str, Any]],
                 ending_request: bool,
                 affection: int = 0) -> str:
    """Tell the model whether this beat may close the story.

    Three ways an ending can happen:
    * the player pressed "结局" — the model must wrap up, no matter what;
    * a script marked a ``finale`` node (or enough beats have passed) — the
      model may close the story if the scene really reached a natural pause;
    * otherwise the story keeps going and ``ending`` stays false.
    """
    cfg = (story_meta or {}).get("ending") or {}
    if not bool(cfg.get("enabled")):
        return "ending 保持 false，不要结束故事。"  # i18n: keep
    hint = str(cfg.get("hint") or "").strip()
    branch = select_ending_branch(cfg, affection)
    branch_title = str(branch.get("title") or "").strip()
    branch_hint = str(branch.get("hint") or "").strip()
    hint_parts: List[str] = []
    if hint:
        hint_parts.append(hint)
    if branch_hint:
        label = branch_title or str(branch.get("id") or "结局")  # i18n: keep
        hint_parts.append(f"这是「{label}」结局：{branch_hint}")  # i18n: keep
    elif branch_title:
        hint_parts.append(f"这是「{branch_title}」结局，请按这个分支的方向收束。")  # i18n: keep
    hint_block = ("\n  收束时的基调：" + "\n  ".join(hint_parts)) if hint_parts else ""  # i18n: keep
    branch_line = f"\n  本次结局分支：{branch_title}" if branch_title else ""  # i18n: keep
    if ending_request:
        return (  # i18n: keep
            "这是一次「生成结局」：玩家主动要求在这里收束这段故事。\n"
            "  必须把 ending 设为 true，并让 ending_text 成为真正的收尾：2~4 行，"
            "写这一幕最后的画面、动作与余味，不要写「未完待续」，也不要问玩家接下来想做什么。\n"
            "  narration 用来收住场景，lines 只留 0~2 句最后的台词；ending_text 里不要重复 lines 的原话。\n"
            "  options 留空数组——故事已经结束，没有下一步了。"
            + branch_line + hint_block
        )
    beats = sum(1 for entry in (history or [])
                if str(entry.get("role")) == "assistant")
    after = int(cfg.get("after_lines") or 0)
    at_finale = bool((node or {}).get("finale"))
    need = int(cfg.get("affection") or 0)
    if need and int(affection or 0) < need and not at_finale:
        return ("好感度还没到可以收束的程度：ending 保持 false，继续把日常写下去。")  # i18n: keep
    if at_finale or (after and beats >= after):
        return (  # i18n: keep
            "这段剧本支持「AI 收束结局」：如果此刻的对话已经自然到了一个段落"
            "（一个动作做完、一句话说尽、一天到了该收尾的时候），你可以把 ending 设为 true，"
            "并写 2~4 行 ending_text；如果日常还想继续，就保持 false。\n"
            "  不要为了结束而强行结束，也不要在情绪没到的时候突然道别。"
            + branch_line + hint_block
        )
    return "剧情的收束点还没到：ending 保持 false，继续把这段日常写下去。"  # i18n: keep


def build_branch_messages(config: Dict[str, Any], character: Dict[str, Any],
                          node: Optional[Dict[str, Any]], history: List[Dict[str, Any]],
                          action: str, affection: int,
                          story_meta: Optional[Dict[str, Any]] = None,
                          bg_prompt: str = "",
                          ending_request: bool = False,
                          since_cg: int = 0,
                          language: str = "",
                          memory_summary: str = "") -> List[Dict[str, str]]:
    name = str(character.get("name") or "千雪")  # i18n: keep
    display = str(character.get("display_name") or name)
    user = str(character.get("address_user") or "主人")  # i18n: keep
    persona = str(character.get("persona") or "").strip()
    scene = str((node or {}).get("text") or "").strip()
    # The node itself often has no background (a choice node inherits the frame
    # of the line before it), so the frontend passes what is on screen.
    background = strip_cg_prompt(
        bg_prompt or (node or {}).get("bg_prompt") or "")
    title = str((story_meta or {}).get("title") or "")
    branch_cfg = config.get("branch") or {}
    option_count = max(2, min(4, int(branch_cfg.get("options") or 3)))
    context_limit = max(4, int(branch_cfg.get("context_messages") or 16))
    scene_change = bool(branch_cfg.get("scene_change", True))
    if scene_change:
        scene_rule = (  # i18n: keep
            "只要这一幕让角色和玩家移动了地方（走出房间、上了屋顶、进了厨房、走到街上、"
            "进店或离开），或者时间/天气/光线明显变了（从午后到黄昏、入夜、开始下雨、"
            "天亮了），就一定要写一句新的背景描述：地点、时间、光线，不要写文字，"
            "也不要继续照抄【当前背景】；"
            "只有角色完全停在原地、地点和光线都没变时，才把【当前背景】原样复制进 "
            "scene.description，不要改写。\n"
            "  scene 永远只写纯背景：不要写人物、动作或「画面中：…」，人物只写在 characters 或 cg 里。"
            "换背景和画 CG 是两件独立的事：即使这一幕画了 CG，只要该换场景，也必须在 scene 里写新背景。"
        )
    else:
        scene_rule = (  # i18n: keep
            "保持【当前背景】不变，把它的描述原样复制进 scene.description；"
            "scene 永远只写纯背景，不要写人物或「画面中：…」。"
        )

    # Person-free backgrounds are the default: the heroine is already standing
    # on stage as a sprite, so painting her into the background would draw her
    # twice. A *CG* lives in its own slot — it covers the stage but never
    # replaces the background, and it does not have to coincide with a scene
    # change.
    if bool(branch_cfg.get("cg", True)):
        min_gap = max(0, int(branch_cfg.get("cg_min_gap") or 0))
        if min_gap and since_cg < min_gap:
            rhythm = (  # i18n: keep
                "【距离上一张 CG】{n} 幕：间隔太近，这一幕不要画 CG，只写纯背景。"
            ).format(n=int(since_cg))
            # During the cooldown omit the CG schema entirely: models such as
            # DeepSeek-V3 see the field in the example and keep filling it in.
            cg_rule = (  # i18n: keep
                "- 这一幕禁止画 CG：cg 必须写成 false（不要写 cg 对象、字符串或人物列表），"
                "画面只交给纯背景和立绘；背景仍按剧情在 scene 里填写。\n"
                "- " + rhythm
            )
        else:
            if since_cg >= 15:
                rhythm = ("【距离上一张 CG】已经 {n} 幕了：这一次必须给一张 CG。"  # i18n: keep
                          ).format(n=int(since_cg))
            elif since_cg >= 8:
                rhythm = ("【距离上一张 CG】{n} 幕：如果这一幕的情绪到了，就该给一张 CG 了。"  # i18n: keep
                          ).format(n=int(since_cg))
            else:
                rhythm = ("【距离上一张 CG】{n} 幕：节奏上还不必给 CG，"  # i18n: keep
                          "只有真的到了顶点（告白、拥抱、离别）才给。").format(n=int(since_cg))
            gap_rule = (f"两张 CG 至少间隔 {min_gap} 幕；" if min_gap else "")  # i18n: keep
            cg_rule = (  # i18n: keep
                "- 画面默认只有纯背景和立绘：cg 平时写成 false 或省略，"
                "不要因为场景里有角色、有动作或换了衣服就画 CG。\n"
                "- 只有真正到了情绪顶点、需要一张完整插画定格时才写 cg 对象："
                "{\"description\": \"整幅画面的描述\", \"characters\": [{\"name\": \"角色名\", "
                "\"action\": \"画面里正在做什么\", \"position\": \"画面左侧/中景偏右…\"}]}。\n"
                "  值得画的时机很少：告白、拥抱、第一次牵手、离别；普通对话和日常互动不要画 CG。\n"
                "  CG 是一张独立插画：它会盖在舞台最上层，但**不会替换背景**——scene 仍然写这一幕的"
                "纯背景；换场景时把新背景写进 scene，CG 另写在 cg 里，两者可以同时出现；"
                "即使画了 CG，该换背景时也要照常写新的 scene。\n"
                "  同一间屋子里也能插一张 CG；不要把人物或「画面中：…」写进 scene.description。\n"
                "  cg.description 要写完整的画面（人物姿态 + 环境 + 光线 + 构图），不要只写地点；"
                "cg.characters 第一个通常是{display}，可以加入配角。\n"
                f"  节奏：{gap_rule}大约每 8~12 幕一张，不要连续两幕都给 CG；"
                "如果【距离上一张 CG】已经超过 15 幕，这一幕必须给一张。\n"
                "- " + rhythm
            )
    else:
        cg_rule = (  # i18n: keep
            "- 画面里不要出现人物：不写 cg，scene.characters 保持空数组，"
            "scene.description 只写纯背景、不要写「画面中：…」。"
        )
    # ``cg_rule`` is substituted into an f-string, so the heroine's name has to
    # be filled in here rather than by that outer format.
    cg_rule = cg_rule.replace("{display}", display)

    chat: List[str] = []
    for entry in (history or [])[-context_limit:]:
        is_assistant = str(entry.get("role")) == "assistant"
        speaker = str(entry.get("speaker") or "").strip()
        # Narration and NPC lines keep their own name instead of being
        # flattened into the heroine's voice.
        who = (speaker or display) if is_assistant else user
        text = str(entry.get("text") or "").strip()
        if text:
            chat.append(f"{who}：{text}")
    recent = "\n".join(chat) or "（还没有对话）"  # i18n: keep

    ending_rule = _ending_rule(node, history, story_meta, ending_request, affection)
    lang_rule = language_instruction(_ui_language(config, language))

    system = (  # i18n: keep
        f"""你是一部日系视觉小说的编剧兼演出，角色是「{name}」（{display}）。
{persona}

现在玩家在自由输入里做出了一个举动/说了一句话。你要续写接下来的一小段剧情：
既写旁白与环境，也写角色的台词、动作，并为这一幕挑选配乐和几个新的选择。

写作规则：
- {lang_rule}
- narration 是旁白：用第三人称承接玩家刚刚的行动、描写场景气氛或时间变化，1~2 句、60 字以内；不要写角色台词，也不要替玩家做新的决定。可以留空。
- lines[].text 必须是角色真正说出口的话，会被自动朗读；动作、神态、语气一律写进 lines[].action，绝对不要写进 text。
- lines[].action 是可选的：只有这一句真的伴随一个动作/神态时才写，10~30 字、不加括号，例如"把茶杯轻轻推到你面前"。没有动作、或者和前面某一句的动作重复，就留空——不要为了凑格式给每一句都编一个新动作。
- lines[].delivery 是给配音模型的朗读指示，可选：15 字以内说清这一句该怎么念（语气、语速、气息、停顿），例如"压低声线，尾音发颤"、"笑着，语速偏快"。不要写台词内容，也不要写旁白；没有特别要求就留空。
- 如果角色设定禁止动作描写（例如明确要求只用台词），就保持 action 为空。
- 绝对不要替玩家说话、行动或决定；旁白也不要写"你决定……"这类替玩家做主的内容。
- 1~4 句对白，生活化、有温度，符合角色性格；不要写 Markdown、标题、解释。
- characters 是这一幕在场的角色：第一个必须是{display}，可以按剧情需要加入店员、路人等配角；每个角色给出当前 emotion，action 可选（写这个角色此刻总体的姿态，会作为他第一句的补充动作）。玩家本人不要写进 characters。
- 每个选项必须是玩家可以主动做的事，彼此差异明显（温柔 / 调皮 / 大胆之类），最多 {option_count} 个。
- 好感度变化范围 -2 到 3，必须是整数。
- music 只在情绪或场景真的需要换曲子时才改，否则留空字符串：
  theme（日常 / 温柔 / 平静）、rain（雨夜 / 忧郁 / 安静）、
  festival（祭典 / 烟花 / 热闹）、silence（这一幕要静下来）、""（保持现在的配乐）。
- 背景必须跟着剧情走：{scene_rule}
{cg_rule}
- {ending_rule}

只输出一个 JSON 对象，不要输出任何其他文字：
{{
  "narration": "旁白，可为空",
  "characters": [{{"name": "角色名", "emotion": "smile", "action": "此刻的姿态，可为空"}}],
  "lines": [{{"speaker": "角色名", "text": "对白", "emotion": "normal", "action": "可选：这一句的小动作", "delivery": "可选：这一句怎么念", "sfx": ""}}],
  "music": "",
  "options": [{{"text": "玩家可以做的事", "affection": 2}}],
  "scene": {{"description": "背景描述；不换场景就原样复制【当前背景】", "characters": []}},
  "cg": false,
  "prompt": "给玩家的选择提示，一句话",
  "ending": false,
  "ending_text": ""
}}
scene 也可以直接写成一个字符串（等价于只给 description、没有人物）；scene 永远是纯背景，
不要写人物或「画面中：…」。
cg 是独立的一张插画：写成 false 或省略表示这一幕不画 CG；要画时写成
{{"description": "整幅画面的描述", "characters": [{{"name": "角色名", "action": "动作", "position": "位置"}}]}}——
它不需要同时改 scene（背景会原样留在下面）；换场景时也可以同时给出新的 scene 和 cg，
两者会各画一张，背景不会被 CG 替代。
emotion 只能是：{ "、".join(EMOTIONS) }；
sfx 可留空，或从 bell/heartbeat/page/chime/rain 中选一个。"""
    )

    user_msg = (
        f"【作品】{title}\n"  # i18n: keep
        + (f"【前情提要】{str(memory_summary).strip()}\n"  # i18n: keep
           if str(memory_summary or "").strip() else "")
        + f"【当前好感度】{affection}\n"
        f"【当前背景】{background or '（还没有背景，请给一句）'}\n"
        f"【距离上一张 CG】{int(since_cg)} 幕\n"
        f"【上一句台词】{scene or '（无）'}\n"
        f"【最近对话】\n{recent}\n\n"
        f"【玩家刚刚做的事】{str(action or '').strip()}\n\n"
        f"请写出旁白、{display}和在场角色的反应，并给出新的选项。"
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
                           bg_prompt: str = "",
                           language: str = "",
                           memory_summary: str = "") -> List[Dict[str, str]]:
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
        is_assistant = str(entry.get("role")) == "assistant"
        speaker = str(entry.get("speaker") or "").strip()
        who = (speaker or display) if is_assistant else user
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

    lang_rule = language_instruction(_ui_language(config, language))
    system = (  # i18n: keep
        f"""你是一部日系视觉小说的编剧，现在轮到玩家做决定，你要帮玩家想几个可以主动做的举动。
角色是「{name}」（{display}），玩家被{display}称呼为「{user}」。
{persona}

写作规则：
- {lang_rule}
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
        + (f"【前情提要】{str(memory_summary).strip()}\n"  # i18n: keep
           if str(memory_summary or "").strip() else "")
        + f"【当前好感度】{affection}\n"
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


#: Bracket pairs models wrap stage directions in.  # i18n: keep
_WRAPS = (("（", "）"), ("(", ")"), ("【", "】"), ("[", "]"),
          ("「", "」"), ("『", "』"), ('"', '"'), ("'", "'"))

#: Keys a model may use for the text of a ``scene`` object.
_SCENE_TEXT_KEYS = ("description", "desc", "place", "location", "text",
                    "scene", "prompt", "bg", "bg_prompt")
#: Keys a model may use for the cast of a ``scene`` object.
_SCENE_CAST_KEYS = ("characters", "cast", "people", "figures", "subjects")


def clean_scene_characters(value: Any) -> List[Dict[str, str]]:
    """Normalise the ``characters`` list of a ``scene`` object."""
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    out: List[Dict[str, str]] = []
    for item in value:
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict):
            continue
        name = _clean_name(item.get("name") or item.get("speaker") or item.get("who"))
        if not name:
            continue
        action = _clean_action(item.get("action") or item.get("pose")
                               or item.get("doing") or item.get("desc"))
        position = str(item.get("position") or item.get("side")
                       or item.get("place") or item.get("where") or "").strip()[:24]
        out.append({"name": name, "action": action, "position": position})
        if len(out) >= 4:
            break
    return out


def compose_scene_prompt(description: str, characters: Optional[List[Dict[str, str]]] = None) -> str:
    """Turn a background description plus an optional cast into a draw prompt.

    A scene *without* characters is a plain background: the heroine is shown as
    her own sprite on top of it. A scene *with* characters is a full CG — the
    people are painted into the picture and the sprite steps aside, which is
    what makes a key moment read as one illustration instead of a collage.
    """
    body = str(description or "").strip()
    cast = [item for item in (characters or []) if item and item.get("name")]
    if not body or not cast:
        return body
    if "画面中" in body:
        # Already a composed CG (the model echoed the current background):
        # stacking a second cast would just ask for the party twice.
        return body
    parts: List[str] = []
    for item in cast:
        detail = "，".join(part for part in (item.get("action"), item.get("position")) if part)
        parts.append(f"{item['name']}（{detail}）" if detail else str(item["name"]))
    return f"{body}，画面中：{'、'.join(parts)}，人物与背景融为一体的CG构图"  # i18n: keep


def read_scene(data: Dict[str, Any], allow_characters: bool = True) -> Dict[str, Any]:
    """Read ``scene`` whether the model wrote a string or a small object.

    Accepts ``"scene": "商店街的午后"`` (the older shape) and::

        "scene": {
          "description": "商店街的午后，樱花飘落",
          "characters": [
            {"name": "千雪", "action": "回头朝镜头挥手", "position": "中景偏左"}
          ],
          "cg": true
        }

    Returns ``{description, prompt, cg_prompt, characters, cg}``. ``description``
    is always a *plain background* (people and CG fragments stripped);
    ``cg`` / ``cg_prompt`` describe an optional illustration the model asked
    for inside the scene block (the legacy shape). Echoing a CG prompt back
    into ``scene`` no longer turns the background itself into a CG.
    """
    raw = data.get("scene")
    description = ""
    raw_cast: Any = []
    cg = False
    if isinstance(raw, dict):
        for key in _SCENE_TEXT_KEYS:
            value = raw.get(key)
            if isinstance(value, str) and value.strip():
                description = value.strip()
                break
        for key in _SCENE_CAST_KEYS:
            if raw.get(key):
                raw_cast = raw[key]
                break
        cg = bool(raw.get("cg") or raw.get("with_characters")
                  or raw.get("include_characters"))
    elif isinstance(raw, str):
        description = raw.strip()
    elif isinstance(raw, (list, tuple)):
        description = "，".join(str(item).strip() for item in raw if str(item).strip())
    if not description:
        for key in ("bg_prompt", "background"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                description = value.strip()
                break
    description = description[:400]
    characters = clean_scene_characters(raw_cast) if allow_characters else []
    cg = bool((cg or characters) and allow_characters)
    raw_description = description
    plain = strip_cg_prompt(description)
    cg_prompt = ""
    if cg:
        pictured = raw_description if "画面中" in raw_description else plain
        cg_prompt = compose_scene_prompt(pictured, characters)
    return {
        "description": plain or description,
        "prompt": plain or description,
        "cg_prompt": cg_prompt,
        "characters": characters,
        "cg": bool(cg or characters),
    }


#: Keys a model may use for the text of a standalone ``cg`` request.
_CG_TEXT_KEYS = ("description", "desc", "prompt", "scene", "text", "bg_prompt")


def read_cg(data: Dict[str, Any], allow_characters: bool = True) -> Dict[str, Any]:
    """Read the *standalone* CG request of a beat.

    A CG used to be a side effect of ``scene.characters``, which tied it to a
    scene change: an illustration could only appear by also inventing a new
    background. Key moments (a confession, an embrace, catching her hand) happen
    where the player already is, so the model may now ask for a CG on its own::

        "cg": {"description": "同一间屋子里，千雪回头看你，逆光",
               "characters": [{"name": "千雪", "action": "回头", "position": "中景"}]}

    ``true`` / a string / a bare cast list are accepted too. Returns
    ``{requested, description, characters, prompt}``; when it is not requested
    everything is empty and the beat behaves exactly as before.
    """
    raw = data.get("cg")
    if raw is None:
        raw = data.get("cg_scene")
    requested = False
    description = ""
    raw_cast: Any = []
    if isinstance(raw, bool):
        requested = raw
    elif isinstance(raw, str):
        requested = bool(raw.strip())
        description = raw.strip()
    elif isinstance(raw, dict):
        requested = raw.get("enabled") is not False
        for key in _CG_TEXT_KEYS:
            value = raw.get(key)
            if isinstance(value, str) and value.strip():
                description = value.strip()
                break
        for key in _SCENE_CAST_KEYS:
            if raw.get(key):
                raw_cast = raw[key]
                break
    elif isinstance(raw, (list, tuple)):
        raw_cast = list(raw)
        requested = bool(raw_cast)
    if not requested or not allow_characters:
        return {"requested": False, "description": "", "characters": [], "prompt": ""}
    description = description[:400]
    characters = clean_scene_characters(raw_cast)
    return {
        "requested": True,
        "description": description,
        "characters": characters,
        "prompt": compose_scene_prompt(description, characters),
    }


def _strip_wraps(text: str) -> str:
    for left, right in _WRAPS:
        if (text.startswith(left) and text.endswith(right)
                and len(text) > len(left) + len(right)):
            return text[len(left):-len(right)].strip()
    return text


def _clean_action(value: Any) -> str:
    """Normalise a stage action: one line, no *wrapping* brackets, capped."""
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    if not text:
        return ""
    return _strip_wraps(text)[:120]


def _clean_name(value: Any) -> str:
    return str(value or "").replace("\n", " ").strip()[:24]


#: Labels models wrap around the per-line voice direction.
_DELIVERY_LABEL_RE = re.compile(
    r"^(?:配音|朗读|语气|语气指示|delivery|instruction|voice)\s*[:：]\s*",
    re.IGNORECASE,
)


def _clean_delivery(value: Any) -> str:
    """Normalise a per-line TTS direction: one short line, no prose.

    The text is passed to the StepFun ``instruction`` field, so it must stay a
    direction ("压低声线，尾音发颤") and never become a second script.
    """
    if isinstance(value, (list, tuple)):
        value = "，".join(str(item) for item in value if str(item).strip())
    if not isinstance(value, str):
        return ""
    text = _DELIVERY_LABEL_RE.sub("", value.replace("\r", " ").replace("\n", " "))
    return _strip_wraps(text.strip())[:120]


def _fresh_action(action: str, used: set) -> str:
    """Return ``action`` unless this beat has already shown it.

    Stage actions are optional and a beat only has a few real gestures in it.
    When a model repeats the same direction on every line (or the cast entry
    doubles a line's own action) the repeat is dropped, so the dialogue box
    does not read like a metronome.
    """
    text = str(action or "").strip()
    if not text or text in used:
        return ""
    used.add(text)
    return text


def parse_beat(raw: str, allow_characters: bool = True) -> Optional[Dict[str, Any]]:
    """Validate a model reply into a safe beat document.

    A beat is the model's whole *scene continuation*: optional narration, the
    character cast (expression + optional action), the spoken lines, a music
    mood and the player's next options. Every field is optional, so an older
    prompt that only returns ``lines``/``options`` still parses.

    ``scene`` may be a plain string (a background) or an object that also names
    the characters painted into it (a CG). ``action`` is a stage direction and
    ``delivery`` a voice direction; both may be empty, and neither is ever read
    aloud.
    """
    data = _extract_json(raw)
    if data is None:
        return None

    raw_narration = data.get("narration") or data.get("opening") or ""
    narration = raw_narration.strip() if isinstance(raw_narration, str) else ""
    narration = narration.replace("\r", "").replace("\n", " ")
    # Models like to label the narrator even though the field already is one.
    narration = re.sub(r"^(?:旁白|narrator)\s*[:：]\s*", "", narration,
                       flags=re.IGNORECASE).strip()[:600]

    characters: List[Dict[str, str]] = []
    chars_in = data.get("characters") or data.get("cast") or []
    if isinstance(chars_in, dict):
        chars_in = [chars_in]
    if isinstance(chars_in, list):
        for item in chars_in:
            if isinstance(item, str):
                item = {"name": item}
            if not isinstance(item, dict):
                continue
            name = _clean_name(item.get("name") or item.get("speaker"))
            if not name:
                continue
            emotion = str(item.get("emotion") or "").strip().lower()
            if emotion not in EMOTIONS:
                emotion = ""
            characters.append({
                "name": name,
                "emotion": emotion,
                "action": _clean_action(item.get("action")),
            })
            if len(characters) >= 4:
                break
    cast = {item["name"]: item for item in characters}

    lines_in = data.get("lines")
    if not isinstance(lines_in, list):
        lines_in = []
    lines: List[Dict[str, str]] = []
    # Actions are optional and may appear at most once per beat: models that
    # repeat the same gesture on every line are silently de-duplicated.
    used_actions: set = set()
    cast_action_used: set = set()
    for item in lines_in:
        if isinstance(item, str):
            item = {"text": item}
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        speaker = _clean_name(item.get("speaker"))
        # The speaker lives in its own field; drop a duplicated "千雪：" label.
        if speaker:
            text = re.sub(rf"^{re.escape(speaker)}\s*[:：]\s*", "", text,
                          count=1).strip()
            if not text:
                continue
        # ``characters`` describes the same actor one level up; use it to fill
        # in what the line itself left out — but only for that actor's first
        # line, and only once.
        entry = cast.get(speaker) or {}
        emotion = str(item.get("emotion") or "").strip().lower()
        if emotion not in EMOTIONS:
            emotion = str(entry.get("emotion") or "")
        if emotion not in EMOTIONS:
            emotion = guess_emotion(text)
        action = _fresh_action(_clean_action(item.get("action")), used_actions)
        if not action and speaker not in cast_action_used:
            action = _fresh_action(str(entry.get("action") or ""), used_actions)
            if action:
                cast_action_used.add(speaker)
        delivery = _clean_delivery(
            item.get("delivery") or item.get("instruction")
            or item.get("voice_direction") or item.get("tts_directive")
            or item.get("say_as")
        )
        sfx = str(item.get("sfx") or "").strip().lower()
        if sfx not in SFX_CUES:
            sfx = ""
        lines.append({"speaker": speaker, "text": text, "emotion": emotion,
                      "action": action, "delivery": delivery, "sfx": sfx})
        if len(lines) >= 5:
            break

    music = normalise_music(data.get("music") or data.get("bgm") or "")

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
    if not lines and not options and not narration:
        return None
    scene = read_scene(data, allow_characters=allow_characters)
    cg = read_cg(data, allow_characters=allow_characters)
    # The standalone ``cg`` field wins; a legacy scene block that still names
    # characters (or sets cg) becomes an illustration too — but the background
    # itself stays a plain, people-free picture either way.
    cg_from_scene = False
    if cg["requested"]:
        cg_wanted = True
        cg_prompt = cg["prompt"]
        cg_characters = cg["characters"]
    elif scene["cg"]:
        cg_wanted = True
        cg_prompt = scene["cg_prompt"]
        cg_characters = scene["characters"]
        cg_from_scene = True
    else:
        cg_wanted = False
        cg_prompt = ""
        cg_characters = []
    return {
        "narration": narration,
        "characters": characters,
        "lines": lines,
        "music": music,
        "options": options,
        # Backgrounds are always people-free; CG compositions live in cg_*.
        "scene": scene["prompt"],
        "scene_text": scene["description"],
        "scene_characters": scene["characters"],
        "scene_cg": scene["cg"],
        # A CG that does not need the place to change: it gets its own picture
        # (``cg_prompt``) so the background underneath survives.
        "cg_wanted": cg_wanted,
        "cg_prompt": cg_prompt,
        "cg_characters": cg_characters,
        "cg_from_scene": cg_from_scene,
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


def _with_character_look(prompt: str, cast: List[Dict[str, str]],
                         character: Dict[str, Any]) -> str:
    """Add the heroine's appearance to a CG prompt so she is drawn *as her*.

    Backgrounds never need this (the sprite carries her look), but a CG is a
    full illustration: without the appearance fragment the image model would
    invent a stranger standing in the scene.
    """
    body = str(prompt or "").strip()
    look = str((character or {}).get("portrait_prompt") or "").strip()
    if not body or not look:
        return body
    names = {str((character or {}).get("name") or "").strip(),
             str((character or {}).get("display_name") or "").strip()}
    names.discard("")
    cast_names = [str(item.get("name") or "").strip() for item in (cast or [])]
    if not any(name and name in names for name in cast_names):
        return body
    if look[:12] and look[:12] in body:
        return body
    who = str((character or {}).get("display_name") or "").strip() \
        or str((character or {}).get("name") or "").strip()
    return f"{body}，{who}的外观：{look}"  # i18n: keep


def beat_to_nodes(beat: Dict[str, Any], character: Dict[str, Any],
                  inherit: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Turn a parsed beat into story nodes the frontend already understands.

    ``inherit`` carries the background the beat is playing against. When the
    beat does not change the scene, the first node copies that background so
    the picture stays put (and a reload restores the same frame).
    """
    speaker = str(character.get("display_name") or character.get("name") or "")
    token = f"{int(time.time() * 1000) % 0xFFFFFF:x}{uuid.uuid4().hex[:6]}"
    lines = list(beat.get("lines") or [])
    narration = str(beat.get("narration") or "").strip()
    if not lines and not narration:
        lines = [{"text": "……", "emotion": "think", "sfx": ""}]
    # Narration is just another line, but spoken by the narrator and never
    # voiced. It comes first, so the player reads the scene before the reply.
    entries: List[Dict[str, Any]] = []
    if narration:
        entries.append({"text": narration, "speaker": NARRATOR, "emotion": "",
                        "action": "", "sfx": "", "narration": True})
    entries.extend(line for line in lines if isinstance(line, dict))
    if not entries:
        entries = [{"text": "……", "emotion": "think", "sfx": ""}]
    nodes: Dict[str, Dict[str, Any]] = {}
    ids: List[str] = []
    scene = strip_cg_prompt(str(beat.get("scene") or ""))
    keep_bg = str((inherit or {}).get("bg") or "").strip()
    keep_prompt = strip_cg_prompt(str((inherit or {}).get("bg_prompt") or ""))
    music = str(beat.get("music") or "").strip()
    cast = beat.get("characters") or []
    for index, line in enumerate(entries):
        node_id = f"dyn_{token}_{index}"
        is_narration = bool(line.get("narration"))
        who = NARRATOR if is_narration else (
            str(line.get("speaker") or "").strip() or speaker)
        node = {
            "id": node_id,
            "type": "line",
            "speaker": who,
            "emotion": ("" if is_narration
                        else (line.get("emotion") or "normal")),
            "text": str(line.get("text") or ""),
            "next": "",
        }
        action = str(line.get("action") or "").strip()
        if action:
            node["action"] = action
        delivery = str(line.get("delivery") or "").strip()
        if delivery:
            # Voice direction for the TTS model; the frontend passes it only
            # when the provider supports natural-language instructions.
            node["delivery"] = delivery
        if is_narration:
            node["narration"] = True
        if line.get("sfx"):
            node["sfx"] = line["sfx"]
        if isinstance(cast, list) and cast:
            # Every line of the beat knows who is on stage, so the "登场"
            # indicator does not blink out between lines.
            node["cast"] = cast
        if index == 0:
            if scene:
                # A background is always a plain scene: people belong in the
                # separate CG slot, never baked into ``bg_prompt``.
                node["bg_prompt"] = scene
                node["bg"] = f"dyn_{token}"
            elif keep_prompt or keep_bg:
                # Same place: inherit instead of drawing the room again.
                if keep_bg:
                    node["bg"] = keep_bg
                if keep_prompt:
                    node["bg_prompt"] = keep_prompt
                if (inherit or {}).get("cg"):
                    node["cg"] = True
            # An illustration is its own picture on its own slot: the
            # background underneath stays (or is the newly changed scene) and
            # comes back when the CG retires.
            cg_prompt = str(beat.get("cg_prompt") or "").strip()
            fresh_cg = bool(cg_prompt and beat.get("cg_wanted"))
            if fresh_cg:
                node["cg"] = True
                node["cg_prompt"] = cg_prompt
            if fresh_cg:
                # A new picture starts its own run; an inherited one keeps
                # counting so the stage cannot freeze on it forever.
                node["cg_hold"] = 1
            elif node.get("cg"):
                node["cg_hold"] = int((inherit or {}).get("cg_hold") or 0) + 1
            if music:
                node["music"] = music
        nodes[node_id] = node
        ids.append(node_id)
    for index in range(len(ids) - 1):
        nodes[ids[index]]["next"] = ids[index + 1]

    # The whole beat shares one CG state. In particular the trailing choice /
    # free node is the node the player is on when the *next* beat is requested,
    # so it must carry ``cg_hold`` too — otherwise the hold counter resets to 0
    # every beat and a CG never retires from the stage.
    first_cg = bool(nodes[ids[0]].get("cg"))
    first_hold = int(nodes[ids[0]].get("cg_hold") or 0)
    if first_cg:
        for node_id in ids:
            nodes[node_id]["cg"] = True
            if first_hold:
                nodes[node_id]["cg_hold"] = first_hold

    last_id = ids[-1]
    if beat.get("ending"):
        nodes[last_id]["type"] = "end"
        nodes[last_id]["next"] = ""
        if beat.get("ending_branch"):
            nodes[last_id]["ending_branch"] = str(beat["ending_branch"])
        if beat.get("ending_title"):
            nodes[last_id]["ending_title"] = str(beat["ending_title"])
        if beat.get("ending_text"):
            ending_text = str(beat["ending_text"])
            # A narration-only ending would otherwise lose the scene text.
            if nodes[last_id].get("narration") and nodes[last_id].get("text"):
                ending_text = f"{nodes[last_id]['text']}\n\n{ending_text}"
            nodes[last_id]["text"] = ending_text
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
        if isinstance(cast, list) and cast:
            nodes[choice_id]["cast"] = cast
        if first_cg:
            nodes[choice_id]["cg"] = True
            if first_hold:
                nodes[choice_id]["cg_hold"] = first_hold
        nodes[last_id]["next"] = choice_id
    else:
        # No options invented: let the player keep improvising on the same beat.
        nodes[last_id]["next"] = last_id
        nodes[last_id]["type"] = "free"
        nodes[last_id]["prompt"] = "继续自然地说下去吧。"  # i18n: keep
        nodes[last_id]["max_turns"] = 3
    return {"nodes": nodes, "start": ids[0], "dynamic": True}


# --------------------------------------------------------- player action refine
#: Labels a model may wrap around the refined action.
_REFINE_PREFIX_RE = re.compile(r"^(?:玩家|你|player)\s*[：:]\s*", re.IGNORECASE)
#: JSON keys a refined action may arrive under.
_REFINE_KEYS = ("action", "text", "line", "say", "content", "reply", "expanded")


def build_refine_messages(config: Dict[str, Any], character: Dict[str, Any],
                          node: Optional[Dict[str, Any]],
                          history: List[Dict[str, Any]], text: str,
                          affection: int = 0, tone: str = "",
                          bg_prompt: str = "",
                          story_meta: Optional[Dict[str, Any]] = None,
                          language: str = "",
                          memory_summary: str = "") -> List[Dict[str, str]]:
    """Ask the model to turn a one-line option into the player's real move."""
    name = str(character.get("name") or "千雪")  # i18n: keep
    display = str(character.get("display_name") or name)
    user = str(character.get("address_user") or "主人")  # i18n: keep
    persona = str(character.get("persona") or "").strip()
    scene = str((node or {}).get("text") or "").strip()
    background = str(bg_prompt or (node or {}).get("bg_prompt") or "").strip()
    title = str((story_meta or {}).get("title") or "")
    limit = max(4, int((config.get("branch") or {}).get("context_messages") or 12))

    chat: List[str] = []
    for entry in (history or [])[-limit:]:
        is_assistant = str(entry.get("role")) == "assistant"
        who = (str(entry.get("speaker") or "").strip() or display) if is_assistant else user
        body = str(entry.get("text") or "").strip()
        if body:
            chat.append(f"{who}：{body}")
    recent = "\n".join(chat) or "（还没有对话）"  # i18n: keep
    tone_line = (f"\n这条选项被归类为「{tone}」风格，保留这个分寸。"  # i18n: keep
                 if str(tone or "").strip() else "")

    lang_rule = language_instruction(_ui_language(config, language))
    system = (  # i18n: keep
        f"""你在一部日系视觉小说里扮演玩家（{display}称呼你为「{user}」），对面是「{name}」。
{persona}

玩家刚刚从选项里挑了很短的一句：{text}
请把它扩写成玩家*真正做出*的举动或说出口的话，让接下来的表演自然一些。{tone_line}

写作规则：
- {lang_rule}
- 用第一人称「我」，1~2 句、15~60 字，口语化，像真的站在这个场景里。
- 保留原选项的意图和分寸：不要改变方向、不要新增剧情转折、不要替{display}反应或决定。
- 可以补一点小动作、语气、细节（手里的东西、视线、声音大小、动作的力度），但不要写景。
- 如果是在说话，把台词放进「」；如果只是动作，就直接写动作。
- 不要重复选项原文、不要写旁白、不要解释、不要列表、不要 Markdown。

只输出一个 JSON 对象，不要输出其他文字：
{{"action": "扩写后的玩家举动"}}"""
    )

    user_msg = (
        f"【作品】{title or '（未命名）'}\n"  # i18n: keep
        + (f"【前情提要】{str(memory_summary).strip()}\n"  # i18n: keep
           if str(memory_summary or "").strip() else "")
        + f"【当前好感度】{affection}\n"
        f"【当前背景】{background or '沿用上一幕'}\n"
        f"【上一句台词】{scene or '（无）'}\n"
        f"【最近对话】\n{recent}\n\n"
        f"【玩家选的选项】{str(text or '').strip()}\n\n"
        f"请写出玩家此刻真正的举动或这句话。"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user_msg},
    ]


def parse_refine(raw: str) -> str:
    """Pull the refined action out of a model reply (JSON or plain prose)."""
    data = _extract_json(raw)
    text = ""
    if isinstance(data, dict):
        for key in _REFINE_KEYS:
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                text = value.strip()
                break
    if not text:
        # Salvage a model that answered in prose anyway.
        for line in str(raw or "").splitlines():
            candidate = line.strip().strip(",").strip()
            if not candidate or candidate[0] in "{}[]`":
                continue
            if '":' in candidate or candidate.startswith(("action", "text")):
                continue
            text = candidate
            break
    if not text:
        return ""
    text = _REFINE_PREFIX_RE.sub("", text.replace("\r", " ").replace("\n", " "))
    text = _strip_wraps(text.strip())
    return text[:160].strip()


class GalgameLLM:
    """Thin, failure-tolerant wrapper around the shared main model client.

    The text-generation model is configurable through the ``llm`` block:

    * ``provider: follow_main`` — reuse ``config.json``'s ``main_model``;
    * ``provider: preset``      — use a preset id from
      ``data/models/models.json`` (any id the WebUI's model switcher shows);
    * ``provider: custom``      — use ``api_key`` / ``base_url`` / ``model``.

    ``llm.params`` is merged over the resolved model's own params, so a game
    can turn thinking off or lower ``max_tokens`` without editing the shared
    main model. A key mapped to ``null`` is removed instead of overridden.
    """

    def __init__(self, config: Dict[str, Any], main_model_config: Any = None):
        self._config = config or {}
        self._model_config = main_model_config
        self._client = None
        self._error = ""
        self._warning = ""
        self._provider = "follow_main"
        self._preset_id = ""

    def reload(self, config: Optional[Dict[str, Any]] = None,
               main_model_config: Any = None) -> None:
        """Adopt new settings and drop the cached client so they take effect."""
        if config is not None:
            self._config = config
        if main_model_config is not None:
            self._model_config = main_model_config
        self._client = None
        self._error = ""
        self._warning = ""
        self._provider = "follow_main"
        self._preset_id = ""

    def _main_config(self):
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
                return None
        if cfg is None:
            self._error = "没有可用的主模型配置"  # i18n: keep
            return None
        if isinstance(cfg, dict):
            try:
                from src.config import ModelConfig

                cfg = ModelConfig(**cfg)
            except Exception as exc:
                self._error = f"主模型配置无效：{exc}"  # i18n: keep
                log.warning(self._error)
                return None
        return cfg

    def _preset_config(self, preset_id: str):
        """Load one preset from the WebUI model store as a ModelConfig."""
        try:
            from src.model_presets import ModelPresetManager
            from . import config as plugin_config

            manager = ModelPresetManager(store_path=str(plugin_config.MODELS_PATH))
            preset = manager.get(preset_id)
        except Exception as exc:
            self._warning = f"读取模型预设失败：{exc}"  # i18n: keep
            log.warning(self._warning)
            return None
        if preset is None or not str(preset.model or "").strip():
            self._warning = f"找不到模型预设 {preset_id!r}，已回落到主模型"  # i18n: keep
            log.warning(self._warning)
            return None
        from src.config import ModelConfig

        return ModelConfig(
            api_key=str(preset.api_key or ""),
            base_url=str(preset.base_url or "").rstrip("/"),
            model=str(preset.model or "").strip(),
            params=copy.deepcopy(preset.params or {}),
            supports_vision=bool(preset.supports_vision),
            timeout=preset.timeout,
            max_retries=(int(preset.max_retries)
                         if preset.max_retries is not None else 3),
            resume_interrupted_stream=bool(preset.resume_interrupted_stream),
        )

    @staticmethod
    def _apply_overrides(cfg: Any, block: Dict[str, Any]):
        """Merge ``llm.params`` / ``timeout`` / ``max_retries`` onto a copy."""
        cfg = copy.deepcopy(cfg)
        params = copy.deepcopy(dict(getattr(cfg, "params", None) or {}))
        overrides = block.get("params")
        if isinstance(overrides, dict):
            for key, value in overrides.items():
                if value is None:
                    params.pop(key, None)
                else:
                    params[key] = copy.deepcopy(value)
        cfg.params = params

        timeout = block.get("timeout")
        try:
            timeout_num = float(timeout) if timeout not in (None, "") else 0.0
        except (TypeError, ValueError):
            timeout_num = 0.0
        if timeout_num > 0:
            cfg.timeout = timeout_num

        retries = block.get("max_retries")
        if retries not in (None, ""):
            try:
                value = int(retries)
            except (TypeError, ValueError):
                value = -1
            if value >= 0:
                cfg.max_retries = value
        return cfg

    def _resolve_model_config(self):
        block = self._config.get("llm") or {}
        if not isinstance(block, dict):
            block = {}
        provider = str(block.get("provider") or "follow_main").strip().lower()
        if provider in ("", "main", "follow", "default"):
            provider = "follow_main"
        elif provider in ("model", "models"):
            provider = "preset"
        self._preset_id = str(block.get("preset") or "").strip()
        base = None

        if provider == "preset":
            if self._preset_id:
                base = self._preset_config(self._preset_id)
            else:
                self._warning = "没有填模型预设 ID，已回落到主模型"  # i18n: keep
                log.warning(self._warning)
        elif provider == "custom":
            from src.config import ModelConfig

            model = str(block.get("model") or "").strip()
            base_url = str(block.get("base_url") or "").strip().rstrip("/")
            if model and base_url:
                base = ModelConfig(
                    api_key=str(block.get("api_key") or ""),
                    base_url=base_url,
                    model=model,
                    params={},
                )
            else:
                self._warning = "自定义文本模型缺少 model 或 base_url，已回落到主模型"  # i18n: keep
                log.warning(self._warning)
        elif provider != "follow_main":
            self._warning = f"未知的文本模型来源 {provider!r}，已回落到主模型"  # i18n: keep
            log.warning(self._warning)

        if base is None:
            base = self._main_config()
            if base is None:
                self._provider = "follow_main"
                return None
            provider = "follow_main"
        self._provider = provider
        return self._apply_overrides(base, block)

    def _ensure_client(self):
        if self._client is not None or self._error:
            return self._client
        try:
            from src.models import MainModelClient

            cfg = self._resolve_model_config()
            if cfg is None:
                return None
            self._client = MainModelClient(cfg)
        except Exception as exc:  # pragma: no cover - config dependent
            self._error = f"主模型初始化失败：{exc}"  # i18n: keep
            log.warning(self._error)
        return self._client

    def status(self) -> Dict[str, Any]:
        """Describe the text model actually in use (never exposes api_key)."""
        client = self._ensure_client()
        info = {
            "provider": self._provider,
            "preset": self._preset_id,
            "warning": self._warning,
        }
        if client is None:
            return {"available": False,
                    "error": self._error or "没有可用的文本模型", **info}  # i18n: keep
        return {
            "available": True,
            "model": client.model,
            "base_url": client.base_url,
            "params": copy.deepcopy(client.params or {}),
            "timeout": list(client.timeout) if isinstance(client.timeout, (tuple, list))
                       else client.timeout,
            "max_retries": client.max_retries,
            **info,
        }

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

    def translate(self, texts: List[str], target: str,
                 character: Optional[Dict[str, Any]] = None,
                 emotion: str = "", delivery: str = "") -> List[str]:
        """Translate lines for display or speech, preserving order.

        Cache hits are free; misses are sent in small batches. Any failure
        leaves the original text intact rather than breaking the game.
        """
        sources = [str(text or "").strip() for text in (texts or [])]
        target_lang = normalise_language(target, "ja")
        result = list(sources)
        pending: Dict[int, str] = {}
        for index, text in enumerate(sources):
            if not needs_translation(text, target_lang):
                continue
            key = translation_key(text, target_lang, character)
            cached = cache_get(key)
            if cached:
                result[index] = cached
            else:
                pending[index] = key
        indices = list(pending)
        # Small batches keep malformed/truncated responses from losing a
        # whole script's worth of translation work.
        for offset in range(0, len(indices), 24):
            group = indices[offset:offset + 24]
            batch = [sources[index] for index in group]
            translated: List[str] = []
            client = self._ensure_client()
            if client is not None:
                messages = build_batch_translate_messages(
                    batch, target_lang, character, emotion, delivery)
                try:
                    raw = self._stream(client, messages)
                    translated = parse_batch_translation(raw, len(batch))
                except Exception as exc:
                    log.warning("galgame 翻译失败: %s", exc)  # i18n: keep
            cache_put_many({pending[index]: text for index, text in zip(group, translated)})
            for index, text in zip(group, translated):
                result[index] = text
        return result

    def summarize(self, old_summary: str, lines: List[str],
                  display: str = "") -> str:
        """Fold freshly-aged dialogue into the rolling story summary.

        One cheap call every ``branch.memory.update_every`` lines; returns
        "" on any failure so the game simply continues without memory.
        """
        client = self._ensure_client()
        if client is None:
            return ""
        from . import memory as memory_mod
        prompt = memory_mod.summarize_prompt(old_summary, lines, display)
        raw = self._stream(client, [
            {"role": "system",
             "content": "你负责把视觉小说的剧情压缩成一份简短连贯的「前情提要」。"},  # i18n: keep
            {"role": "user", "content": prompt},
        ])
        text = str(raw or "").strip()
        # Some models wrap the answer even when told not to.
        if text.startswith("「") and text.endswith("」"):
            text = text[1:-1].strip()
        return text[:600]

    def reply(self, node: Dict[str, Any], history: List[Dict[str, Any]],
              user_text: str,
              character: Optional[Dict[str, Any]] = None, language: str = "",
              memory_summary: str = "") -> Dict[str, str]:
        fallback = str((self._config.get("story") or {}).get("offline_reply")
                       or "（轻轻歪头）……刚才好像走神了一下，能再说一遍吗？")  # i18n: keep
        client = self._ensure_client()
        if client is None:
            return {"text": fallback, "emotion": "think", "offline": True}

        messages = build_messages(self._config, node, history, user_text,
                                  character, language=language,
                                  memory_summary=memory_summary)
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
               base_bg: str = "", base_bg_prompt: str = "",
               ending_request: bool = False,
               base_cg: bool = False, since_cg: int = 0, language: str = "",
               memory_summary: str = "") -> Dict[str, Any]:
        """Improvise the next beat for a player-authored action.

        Returns ``{nodes, start, dynamic, offline?}`` — exactly the shape the
        story store and the frontend already speak. On any failure an offline
        beat is returned so the player is never stuck staring at a dead input.

        ``base_cg`` tells the beat whether the frame currently on screen is a
        CG (an illustration with people in it). A beat that does not move the
        scene inherits that flag — but only for a few beats: a CG that never
        leaves freezes the stage (and the model stops considering new ones), so
        ``branch.cg_max_hold`` retires it and the sprite comes back.
        """
        branch_cfg = self._config.get("branch") or {}
        current_bg = base_bg or str((node or {}).get("bg") or "")
        current_prompt = strip_cg_prompt(
            base_bg_prompt or str((node or {}).get("bg_prompt") or ""))
        allow_cg = bool(branch_cfg.get("cg", True))
        max_hold = max(0, int(branch_cfg.get("cg_max_hold") or 0))
        hold = int((node or {}).get("cg_hold") or 0)
        keep_cg = bool(base_cg) and allow_cg and hold < max_hold
        client = self._ensure_client()
        if client is None:
            if ending_request:
                return offline_ending(character, story_meta, affection)
            return offline_beat(character, "think",
                                str(branch_cfg.get("offline_text") or ""))
        messages = build_branch_messages(self._config, character, node, history,
                                         action, affection, story_meta,
                                         bg_prompt=current_prompt,
                                         ending_request=ending_request,
                                         since_cg=int(since_cg or 0),
                                         language=language,
                                         memory_summary=memory_summary)
        try:
            raw = self._stream(client, messages)
        except Exception as exc:
            log.warning("galgame 即兴剧情调用失败: %s", exc)  # i18n: keep
            if ending_request:
                beat = offline_ending(character, story_meta, affection)
                beat["error"] = str(exc)[:200]
                return beat
            beat = offline_beat(character, "think",
                                str(branch_cfg.get("offline_text") or ""))
            beat["error"] = str(exc)[:200]
            return beat
        parsed = parse_beat(raw, allow_characters=allow_cg)
        if parsed is None:
            if ending_request:
                beat = offline_ending(character, story_meta, affection)
                beat["offline"] = True
                return beat
            beat = offline_beat(character, "think",
                                str(branch_cfg.get("offline_text") or ""))
            beat["offline"] = True
            return beat
        # A player-requested finale must actually end; models sometimes drift
        # back into "what will you do next" mode.
        if ending_request:
            parsed["ending"] = True
            parsed["options"] = []
        ending_info: Optional[Dict[str, Any]] = None
        if parsed.get("ending"):
            # Pick the branch deterministically from the affection the player
            # has right now, and stamp it on the end node so the ending card
            # can show which ending this is.
            ending_info = select_ending_branch(
                (story_meta or {}).get("ending") or {}, affection)
            parsed["ending_branch"] = str(ending_info.get("id") or "")
            parsed["ending_title"] = str(ending_info.get("title") or "")
        # Presentation switches: a host may want story beats without the model
        # moving the soundtrack or writing narration.
        if not bool(branch_cfg.get("narration", True)):
            parsed["narration"] = ""
        if not bool(branch_cfg.get("music", True)):
            parsed["music"] = ""
        scene_info = apply_scene_rules(
            parsed,
            current_bg=current_bg,
            current_bg_prompt=current_prompt,
            enabled=bool(branch_cfg.get("scene_change", True)),
            ratio=float(branch_cfg.get("scene_reuse_ratio") or 0.72),
            current_cg=keep_cg,
        )
        if not scene_info["changed"]:
            # Keeping the frame means keeping the old picture — a character
            # description that came with an unchanged scene is discarded.
            parsed["scene_cg"] = False
            parsed["scene_characters"] = []
            # A legacy scene block that named characters is an echo of the
            # frame already on screen, not a request for a new illustration.
            if parsed.get("cg_from_scene"):
                parsed["cg_wanted"] = False
                parsed["cg_prompt"] = ""
                parsed["cg_characters"] = []
        # A CG is an independent slot: it never replaces ``bg_prompt``. If the
        # scene also changed, the plain new background is drawn underneath and
        # the CG goes on its own picture — so the next scene is a scene again.
        parsed["cg_wanted"] = bool(parsed.get("cg_wanted")) and allow_cg
        min_gap = max(0, int(branch_cfg.get("cg_min_gap") or 0))
        if (parsed["cg_wanted"] and not ending_request
                and min_gap and int(since_cg or 0) < min_gap):
            log.info("galgame CG 间隔太近（%s < %s 幕），这一幕不画 CG",  # i18n: keep
                     int(since_cg or 0), min_gap)
            parsed["cg_wanted"] = False
            parsed["cg_prompt"] = ""
            parsed["cg_characters"] = []
        if parsed["cg_wanted"]:
            cg_prompt = str(parsed.get("cg_prompt") or "").strip()
            if not cg_prompt:
                # ``"cg": true`` with no description: illustrate where we are.
                cg_prompt = str(scene_info["scene"] or current_prompt or "").strip()
            if cg_prompt:
                # A CG must draw the *story's* heroine, not a look-alike.
                cg_prompt = _with_character_look(
                    cg_prompt, parsed.get("cg_characters") or [], character)
                parsed["cg_prompt"] = cg_prompt
            else:
                parsed["cg_wanted"] = False
        if scene_info["changed"]:
            log.info("galgame 场景切换：%s", scene_info["scene"][:60])  # i18n: keep
        if parsed["cg_wanted"]:
            log.info("galgame 插入一张 CG：%s", parsed["cg_prompt"][:60])  # i18n: keep
        scene_info["cg_hold"] = hold
        result = beat_to_nodes(parsed, character, inherit=scene_info)
        result["offline"] = False
        first_node = result["nodes"].get(result["start"]) or {}
        result["scene"] = {
            "changed": bool(scene_info["changed"]),
            "bg": scene_info["bg"],
            "bg_prompt": scene_info["scene"] or scene_info["bg_prompt"],
            "cg": bool(first_node.get("cg")),
            "cg_new": bool(parsed["cg_wanted"]),
        }
        result["music"] = parsed.get("music") or ""
        result["narration"] = parsed.get("narration") or ""
        result["cast"] = parsed.get("characters") or []
        if ending_info is not None:
            result["ending"] = {
                "id": str(ending_info.get("id") or ""),
                "title": str(ending_info.get("title") or ""),
            }
        return result

    def refine(self, text: str, node: Optional[Dict[str, Any]] = None,
               history: Optional[List[Dict[str, Any]]] = None,
               affection: int = 0, character: Optional[Dict[str, Any]] = None,
               tone: str = "", story_meta: Optional[Dict[str, Any]] = None,
               bg_prompt: str = "", language: str = "",
               memory_summary: str = "") -> Dict[str, Any]:
        """Expand a short chosen option into what the player actually does.

        The result is what the player's own line shows *and* what feeds the
        next beat, so a one-line option stops reading like a menu entry and
        starts reading like a person acting. Never fails hard: an unreachable
        model just returns the option text unchanged.
        """
        raw_text = str(text or "").strip()
        cfg = (self._config.get("branch") or {}).get("refine") or {}
        if not bool(cfg.get("enabled", True)):
            return {"text": raw_text, "offline": False, "disabled": True}
        if not raw_text:
            return {"text": "", "offline": False}
        client = self._ensure_client()
        if client is None:
            return {"text": raw_text, "offline": True}
        messages = build_refine_messages(
            self._config, character or {}, node or {}, history or [],
            raw_text, affection, tone, str(bg_prompt or ""), story_meta,
            language=language, memory_summary=memory_summary,
        )
        try:
            raw = self._stream(client, messages)
        except Exception as exc:
            log.warning("galgame 行动细化调用失败: %s", exc)  # i18n: keep
            return {"text": raw_text, "offline": True, "error": str(exc)[:200]}
        refined = parse_refine(raw)
        if not refined:
            return {"text": raw_text, "offline": True}
        return {"text": refined, "offline": False}

    def suggest(self, node: Optional[Dict[str, Any]],
                history: List[Dict[str, Any]], affection: int = 0,
                character: Optional[Dict[str, Any]] = None,
                story_meta: Optional[Dict[str, Any]] = None,
                avoid: Optional[List[str]] = None,
                bg_prompt: str = "", language: str = "",
                memory_summary: str = "") -> Dict[str, Any]:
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
                                          bg_prompt=bg_prompt,
                                          memory_summary=memory_summary)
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


def offline_ending(character: Dict[str, Any],
                   story_meta: Optional[Dict[str, Any]] = None,
                   affection: int = 0) -> Dict[str, Any]:
    """Close the story without a model, using the branch's fallback text."""
    cfg = (story_meta or {}).get("ending") or {}
    branch = select_ending_branch(cfg, affection)
    text = str(branch.get("fallback") or cfg.get("fallback") or "").strip()  # i18n: keep
    if not text:
        text = "—— 完 ——\n\n故事在这里，轻轻地合上了。"  # i18n: keep
    node_id = "dyn_end_offline"
    node: Dict[str, Any] = {
        "id": node_id,
        "type": "end",
        "speaker": str((character or {}).get("display_name") or ""),
        "emotion": "smile",
        "text": text,
        "next": "",
    }
    if branch.get("id"):
        node["ending_branch"] = str(branch["id"])
    if branch.get("title"):
        node["ending_title"] = str(branch["title"])
    result: Dict[str, Any] = {
        "nodes": {node_id: node},
        "start": node_id,
        "dynamic": True,
        "offline": True,
    }
    if branch.get("id") or branch.get("title"):
        result["ending"] = {"id": str(branch.get("id") or ""),
                            "title": str(branch.get("title") or "")}
    return result
