"""Story authoring helpers for the ``galgame`` plugin.

The chat model reaches this module through the ``galgame_*`` tools registered
by :mod:`plugins.galgame`.  A story it writes is stored under
``data/plugin_data/galgame/stories/<id>.json`` (custom stories, git-ignored)
rather than inside the packaged ``plugins/galgame/story/`` directory, so:

* updating the plugin never touches what the model wrote;
* bundled scripts are read-only for the tools — an authoring call cannot
  accidentally overwrite (or delete) one.

Everything here returns plain dicts; the tool layer serialises them with
``json.dumps(..., ensure_ascii=False)``.  Validation is deliberately *soft*
(same as :mod:`plugins.galgame.story`): a saved story always plays, warnings
tell the model what to fix next.
"""
from __future__ import annotations

import copy
import json
import re
from typing import Any, Dict, List, Optional

from src.logger import get_logger

from . import store as store_mod
from . import story as story_mod
from .autodraw import EMOTION_PROMPTS

log = get_logger("galgame")

_VALID_ID = re.compile(r"^[a-zA-Z0-9_-]{1,48}$")
_NODE_ID = re.compile(r"^[a-zA-Z0-9_.-]{1,64}$")
_FENCE_RE = re.compile(r"^```[a-zA-Z0-9_-]*\s*\n?|\n?\s*```$")

_USABLE_SFX = [
    "click", "hover", "select", "confirm", "page", "error", "chime", "bell",
    "start", "heartbeat", "shock", "sigh", "question", "rain", "fireworks",
    "bgm",
]
_USABLE_MUSIC = ["theme", "rain", "festival", "silence"]

# Tool result messages (kept in one pragma-marked table: they are consumed by
# the model, not rendered in the WebUI language switch).
_MSG: Dict[str, str] = {  # i18n: keep
    "no_runtime": "视觉小说插件还没启动（检查 plugins/config/galgame/config.yaml 的 enabled），暂时不能操作剧本。",
    "invalid_id": "剧本 id 只能包含字母、数字、下划线、连字符，长度 1~48：{id!r}",
    "not_found": "剧本 {id} 不存在。先用 galgame_list_stories 查看已有 id。",
    "builtin_readonly": "内置剧本 {id} 只读，不能修改或删除。可以用 galgame_read_story 参考它，再给新剧本起一个不同的 id。",
    "bad_payload": "{field} 必须是 JSON 对象（或能被解析为对象的 JSON 字符串）。",
    "bad_nodes": "nodes 必须是 {节点id: 节点对象} 形式的对象，或带有 id 字段的节点数组。",
    "node_problems": "以下节点有问题，剧本未保存：",
    "bad_section": "没有名为 {section} 的章节。可用章节：{sections}",
    "exists_no_overwrite": "自定义剧本 {id} 已存在；确认要覆盖请传 overwrite=true。",
    "saved": "已{action}自定义剧本「{title}」（{id}），共 {count} 个节点。玩家刷新或重新打开游戏页面后可在标题页选到它。",
    "created_action": "创建",
    "updated_action": "保存",
    "auto_start": "start 原本为空或指向不存在的节点，已设为 {start}。",
    "nodes_added": "剧本 {id} 已更新：新增/覆盖 {added} 个节点，删除 {removed} 个节点，现在共 {total} 个节点。",
    "nodes_removed_start": "原来的起点节点被删除了，start 已改到 {start}。",
    "deleted": "已删除自定义剧本 {id}（即兴剧情缓存也一并清除；该剧本的存档目录保留未动）。",
    "played": "已把「{title}」（{id}）设为当前剧本。打开或刷新 {url} 即可在标题页看到并开始游玩。",
    "no_url": "（前端尚未启动）",
    "no_ending_block": "未开启 AI 结局生成：需要 story.ending.enabled=true。",
    "invalid_story": "剧本内容不是有效的 JSON 对象或解析失败。",
    "patch_empty": "patch 里没有任何可更新的字段。",
    "warnings_tip": "warnings 为空表示剧本图是完整的；修复 warnings 后再让玩家试玩。",
    "tested_hint": "建议之后调用 galgame_validate_story 确认没有无法到达的节点和缺失的 next。",
}

# The authoring reference returned by ``galgame_story_guide``.  This is prompt
# material for the model, so it stays Chinese and is not part of the UI i18n.
_GUIDE: Dict[str, str] = {  # i18n: keep
    "quickstart": (
        "写一个 Galgame 剧本的流程：\n"
        "1. 先调用 galgame_story_guide(section='template') 看完整示例，再按需看其他章节。\n"
        "2. galgame_list_stories 查看已有剧本（builtin=true 的是内置只读剧本，可参考不可改）。\n"
        "3. galgame_write_story 写入完整剧本（story 对象），或 galgame_update_story 改元数据。\n"
        "4. 也可以先写元数据和 nodes，再用 galgame_add_nodes 分批追加/修改节点（值传 null 即删除该节点）。\n"
        "5. galgame_validate_story 检查警告、不可达节点与断链，修完 warnings。\n"
        "6. galgame_play_story 把它设为当前剧本，玩家刷新游戏页面就能在标题页看到。\n"
        "规则：\n"
        "- 剧本 id 只能用字母、数字、下划线、连字符（1~48 字符），不能与内置剧本同名（default/miyu/weiyou/chiyuki_sunny）。\n"
        "- 节点按 next 串成图；每个 line/free/choice 都要有可走的去向，分支最终要能到达 end 节点或留空 next 结束。\n"
        "- 节点 type 只能是 line / choice / free / end。\n"
        "- 文本请写成第一人称视觉小说的样子：line 是一句台词或旁白，choice 给 2~4 个选项，free 让玩家自由输入。\n"
        "- 故事默认是中文；界面/配音语言切换由插件自动翻译，不用自己写双语。"
    ),
    "nodes": (
        "节点类型与字段（所有节点共有的字段：type、speaker、emotion、text、next、sfx、music）：\n"
        "\n"
        "line —— 一句台词或旁白\n"
        "  speaker: 说话人（角色名；旁白用「旁白」并设 narration=true）\n"
        "  text: 台词/旁白内容\n"
        "  emotion: normal/smile/happy/shy/sad/surprised/angry/think/love/question/sigh/sweat/awkward/speechless/disgust/shock\n"
        "    （只有 default/配置里的常驻表情会单独画立绘；其他表情会回落到相似表情或 normal）\n"
        "  action: 可选的动作描写（配合立绘演出，如「把茶杯往你手边推了推」）\n"
        "  delivery: 可选的配音语气提示（例如「轻声、带一点笑意」）\n"
        "  narration: true 表示这是旁白（不显示说话人、不配音）\n"
        "  bg: 可选，场景图片缓存 key（同一场景多句用同一个 key，避免重复画）；不填则按 bg_prompt 自动哈希\n"
        "  bg_prompt: 场景背景的描述（必须是纯背景、无人物，见 art 章节）\n"
        "  cg: true 表示这一幕展示一张 CG 插画（立绘隐藏），cg_prompt 是 CG 画面描述；\n"
        "      仅在高潮或关键画面用，不要连续多幕都用\n"
        "  sprite_prompt: 可选，覆盖该幕立绘的外观描述（一般不用写）\n"
        "  finale: true 表示这是可让 AI 自然收束的节点（通常放在章节结尾）\n"
        "  next: 下一节点 id\n"
        "\n"
        "choice —— 分支选项\n"
        "  text: 选项提示语（玩家看到的问题）\n"
        "  options: 数组，每项 {text, next, affection?, dynamic?}\n"
        "    text 是选项按钮文字；affection 是选后好感度增减（整数，可负）；\n"
        "    next 是目标节点；dynamic=true 表示没有固定目标、由 AI 即兴续写\n"
        "  allow_custom: true 允许玩家自由输入自己的行动（配合 custom_hint / custom_placeholder）\n"
        "  custom_hint / custom_placeholder: 自定义输入框的提示\n"
        "\n"
        "free —— 自由对话节点\n"
        "  text: 场景引导语；prompt: 给模型的场景说明；hint: 给玩家的提示；\n"
        "  placeholder: 输入框占位符；max_turns: 可自由对话几轮（默认 3）；next: 之后进入的节点\n"
        "\n"
        "end —— 结局/结束卡\n"
        "  text: 结束卡文字；可以省略 next（重新开始或由标题页重新进入）\n"
        "  可选的 ending_branch / ending_title 用于标注这个静态 end 属于哪个结局分支\n"
        "\n"
        "字段语义补充：\n"
        "- start 是入口节点 id；affection_max 是好感度上限（默认 20）。\n"
        "- 一个节点可以有多个入边（汇合），不必写成树。\n"
        "- 不想写死的收束，就设置 ending.enabled=true（见 ending 章节）。"
    ),
    "character": (
        "角色（story.character 覆盖插件默认角色）：\n"
        "- name: 角色全名，如「猫宫千雪」\n"
        "- display_name: 对话框显示名，如「千雪」\n"
        "- address_user: 对玩家的称呼，如「主人」\n"
        "- tagline: 标题页的一句话简介\n"
        "- voice: 配音音色 id（留空用插件配置的默认音色/音色下拉框）\n"
        "- persona: 角色设定/口吻说明（写给模型看的，第二人称视角的 AI 续写会用到它）\n"
        "- sprite_prompt: 立绘外观的固定描述（发色、发型、眼睛、服装、配饰等；不要写背景）\n"
        "  - 不写 sprite_prompt 时使用插件的默认外观；写自己角色时建议填全。\n"
        "  - persona 建议 100~400 字：性格、说话方式（口癖）、和玩家的关系、日常偏好。"
    ),
    "ending": (
        "AI 结局生成（story.ending）：\n"
        "{enabled: true, after_lines: 12, hint: '整体收束基调', fallback: '模型不可用时的结语',\n"
        " branches: [\n"
        "   {id: 'good', title: '好结局标题', min_affection: 8, hint: '这个分支怎么收束', fallback: '离线结语'},\n"
        "   {id: 'normal', title: '普通结局', min_affection: 4, max_affection: 7, hint: '…', fallback: '…'},\n"
        "   {id: 'quiet', title: '安静结局', min_affection: 0, max_affection: 3, hint: '…', fallback: '…'}\n"
        " ]}\n"
        "- enabled=true 时游戏顶栏会出现「结局」按钮，玩家可随时触发；after_lines 幕之后模型也可能自然收束。\n"
        "- branches 按好感度区间挑选：满足 min_affection ≤ 好感度 ≤ max_affection 的分支里选 min_affection 最高的；\n"
        "  没有任何分支命中时回落到 min_affection 最低的分支。\n"
        "- 分支必须至少有一个 min_affection: 0 的分支（覆盖最低好感度）。\n"
        "- hint 写收束方向与情绪（给模型看）；fallback 写离线时显示的完整结局文字。\n"
        "- 不写 branches 或 ending.enabled=false：不会出现「结局」按钮，模型也不会自行收束。"
    ),
    "art": (
        "自动绘图提示词：\n"
        "- 背景 bg_prompt：只描述「环境」，绝对不要写人物或人物动作；\n"
        "  例：「日式宅邸的起居室，晴朗的上午，阳光透过纸门照进来，木地板与矮茶几，窗外是庭院，日系视觉小说背景，无人物」。\n"
        "- 同一场景只在第一次出现的节点写 bg_prompt 并给一个短 bg key（如 bg_living_room），\n"
        "  后续同场景节点只写 next 或复制 bg key，不用每句都换背景。\n"
        "- 换地点/时间/天气/光线变化时再写新的 bg_prompt；情绪极值时用 cg:true + cg_prompt。\n"
        "- CG 的 cg_prompt：写完整插画画面（人物 + 场景 + 光线 + 构图），会与角色 sprite_prompt 一起喂给画师；\n"
        "  只在告白、拥抱、雨中回眸、离别、多人同框等关键一幕使用，一般 8~12 幕一张，不要连续使用。\n"
        "- 所有绘图提示词都用中文写；图片由插件后台生成，首次出现时会有少量加载等待。"
    ),
    "audio": (
        "音效与配乐：\n"
        "- sfx 可用值：" + ", ".join(_USABLE_SFX) + "\n"
        "- music 可用值：" + ", ".join(_USABLE_MUSIC) + "（留空表示保持当前 BGM；silence 停掉 BGM）\n"
        "- emotion 可用值：" + ", ".join(sorted(EMOTION_PROMPTS)) + "\n"
        "- position 可选值：left、center、right（立绘站位；连续同一位置可省略，"
        "单人独处一幕用 center，有方位感时用 left 或 right）。\n"
        "- speaker 写「旁白」并设 narration:true 时不会配音，也没有立绘表情。"
    ),
    "template": json.dumps({  # i18n: keep
        "id": "my_story",
        "title": "我的故事 · 标题",
        "subtitle": "标题页的一句话副标题",
        "version": 1,
        "start": "p1",
        "affection_max": 16,
        "character": {
            "name": "猫宫千雪",
            "display_name": "千雪",
            "address_user": "主人",
            "voice": "",
            "tagline": "与你一起度过的某个下午",
            "persona": "猫宫千雪，温柔又有点俏皮的猫娘，称呼玩家为「主人」，句尾常带「喵~」。",
            "sprite_prompt": "银白色及腰长发，毛茸茸的猫耳，蓝紫色眼睛，浅色和风小短裙，红色铃铛项圈，日系动画立绘，干净构图",
        },
        "ending": {
            "enabled": True,
            "after_lines": 10,
            "hint": "温柔、日常的收束基调，不制造冲突。",
            "fallback": "—— 完 ——\n\n这个下午，就这样安静地过去了。",
            "branches": [
                {"id": "good", "title": "好结局", "min_affection": 6,
                 "hint": "心意相通，把想说的话说出口", "fallback": "—— 完 ——\n\n明天，也想再和你一起。"},
                {"id": "normal", "title": "普通结局", "min_affection": 0, "max_affection": 5,
                 "hint": "平稳的日常收尾，留有余味", "fallback": "—— 完 ——\n\n今天过得很安心。"},
            ],
        },
        "nodes": {
            "p1": {
                "type": "line", "speaker": "千雪", "emotion": "smile",
                "text": "主人，你终于来啦喵~",
                "action": "从廊下站起来小跑过来",
                "bg": "bg_veranda", 
                "bg_prompt": "日式宅邸的缘侧，晴朗的午后，木地板被阳光晒暖，庭院里有风铃与绿植，日系视觉小说背景，无人物",
                "sfx": "bell", "music": "theme", "next": "p2",
            },
            "p2": {
                "type": "line", "speaker": "旁白", "narration": True, "emotion": "",
                "text": "风铃轻轻响了一声，阳光落在她的发梢上。", "next": "c1",
            },
            "c1": {
                "type": "choice", "text": "这个下午，想做什么呢？",
                "allow_custom": True,
                "custom_hint": "也可以做点别的，千雪会顺着你的话继续。",
                "custom_placeholder": "写下你想做的事……",
                "options": [
                    {"text": "陪她坐在廊下晒太阳", "affection": 2, "next": "good_1"},
                    {"text": "问她在看什么书", "affection": 1, "next": "end_flow"},
                ],
            },
            "good_1": {
                "type": "line", "speaker": "千雪", "emotion": "shy",
                "text": "……主人坐在这里的话，我会有点静不下心呢。",
                "cg": True,
                "cg_prompt": "缘侧午后，银白长发的猫耳少女与主人并肩坐在木地板上，阳光斜洒，风铃轻晃，日系CG插画，完整构图",
                "sfx": "heartbeat", "next": "end_flow",
            },
            "end_flow": {
                "type": "line", "speaker": "千雪", "emotion": "smile",
                "text": "那今天就这样慢慢过吧，主人。",
                "next": "end1",
            },
            "end1": {"type": "end", "text": "—— 完 ——\n\n一个很普通的晴朗下午。"},
        },
    }, ensure_ascii=False, indent=2),
}


# --------------------------------------------------------------------- helpers
def dump(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False)


def missing_runtime() -> Dict[str, Any]:
    """Uniform error when the plugin runtime has not started yet."""
    return {"ok": False, "error": _MSG["no_runtime"]}


def _parse_json(value: Any) -> Any:
    """Accept a dict/list or a JSON string (with optional code fences)."""
    if isinstance(value, (dict, list)):
        return value
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    text = _FENCE_RE.sub("", text).strip()
    try:
        return json.loads(text)
    except Exception:
        return None


def _as_dict(value: Any) -> Optional[Dict[str, Any]]:
    parsed = _parse_json(value)
    if isinstance(parsed, dict) and "nodes" not in parsed \
            and isinstance(parsed.get("story"), dict):
        return parsed["story"]
    return parsed if isinstance(parsed, dict) else None


def _coerce_sections(data: Dict[str, Any]) -> Dict[str, Any]:
    """Parse ``character`` / ``ending`` when a model sent them as JSON text."""
    for key in ("character", "ending"):
        value = data.get(key)
        if isinstance(value, str):
            parsed = _parse_json(value)
            if isinstance(parsed, dict):
                data[key] = parsed
    return data


def _node_problems(nodes: Dict[str, Any]) -> List[str]:
    problems: List[str] = []
    for node_id, node in nodes.items():
        nid = str(node_id or "").strip()
        if not nid or not _NODE_ID.match(nid):
            problems.append(f"节点 id 不合法：{node_id!r}")  # i18n: keep
            continue
        if not isinstance(node, dict):
            problems.append(f"节点 {nid} 必须是对象")  # i18n: keep
            continue
        ntype = str(node.get("type") or "line").lower()
        if ntype not in story_mod.VALID_TYPES:
            problems.append(f"节点 {nid} 的 type={ntype!r} 无效（只能是 line/choice/free/end）")  # i18n: keep
    return problems


def _normalise_nodes_arg(nodes: Any) -> Optional[Dict[str, Any]]:
    parsed = _parse_json(nodes)
    if parsed is None:
        return None
    if isinstance(parsed, dict) and set(parsed.keys()) == {"nodes"} \
            and isinstance(parsed.get("nodes"), (dict, list)):
        parsed = parsed["nodes"]
    if isinstance(parsed, dict) and "type" in parsed and "id" in parsed:
        # A single node object was passed instead of a map.
        parsed = {str(parsed.get("id")): {k: v for k, v in parsed.items()
                                         if k != "id"}}
    if isinstance(parsed, dict):
        return {str(k): v for k, v in parsed.items()}
    if isinstance(parsed, list):
        out: Dict[str, Any] = {}
        for item in parsed:
            if not isinstance(item, dict) or not str(item.get("id") or "").strip():
                return None
            node = {k: v for k, v in item.items() if k != "id"}
            out[str(item.get("id"))] = node
        return out
    return None


def analyse_story(story: Dict[str, Any]) -> Dict[str, Any]:
    """Graph statistics + reachability so the author can spot broken flows."""
    nodes = story.get("nodes") or {}
    by_type: Dict[str, int] = {}
    for node in nodes.values():
        ntype = str(node.get("type") or "line")
        by_type[ntype] = by_type.get(ntype, 0) + 1
    start = str(story.get("start") or "")
    reachable = set()
    if start in nodes:
        stack = [start]
        while stack:
            nid = stack.pop()
            if nid in reachable or nid not in nodes:
                continue
            reachable.add(nid)
            node = nodes[nid]
            targets = [node.get("next")]
            for opt in node.get("options") or []:
                if isinstance(opt, dict) and opt.get("next"):
                    targets.append(opt.get("next"))
            for target in targets:
                target = str(target or "")
                if target and target not in reachable:
                    stack.append(target)
    unreachable = sorted(nid for nid in nodes if nid not in reachable)
    dead_ends = sorted(
        nid for nid, node in nodes.items()
        if node.get("type") in ("line", "free")
        and not node.get("next") and not node.get("finale")
    )
    ending = story.get("ending") or {}
    branches = ending.get("branches") if isinstance(ending, dict) else []
    return {  # i18n: keep
        "node_types": by_type,
        "reachable": len(reachable),
        "unreachable": unreachable,
        "dead_ends": dead_ends,
        "ending_enabled": bool(ending.get("enabled")),
        "ending_branches": len(branches) if isinstance(branches, list) else 0,
        "chars": sum(len(str(n.get("text") or "")) for n in nodes.values()),
    }


def _validate_pair(doc: Dict[str, Any], fallback_id: str) -> Dict[str, Any]:
    normalised = story_mod.normalise(doc, fallback_id=fallback_id)
    return {
        "warnings": normalised.get("warnings") or [],
        "analysis": analyse_story(normalised),
        "node_count": len(normalised.get("nodes") or {}),
        "title": normalised.get("title") or fallback_id,
        "start": normalised.get("start") or "",
    }


# ---------------------------------------------------------------------- guide
def guide(section: str = "all") -> Dict[str, Any]:
    key = str(section or "all").strip().lower()
    if key in ("", "all", "full"):
        return {"ok": True, "sections": list(_GUIDE), "guide": _GUIDE}
    if key not in _GUIDE:
        return {"ok": False,  # i18n: keep
                "error": _MSG["bad_section"].format(section=key,
                                                    sections=", ".join(_GUIDE))}
    return {"ok": True, "section": key, "guide": _GUIDE[key]}


# -------------------------------------------------------------------- listing
def list_stories(runtime) -> Dict[str, Any]:
    settings = store_mod.load_settings(getattr(runtime, "config", None))
    active = str(settings.get("story") or "").strip() or runtime.story_id()
    items: List[Dict[str, Any]] = []
    for entry in story_mod.list_stories():
        item = dict(entry)
        item["active"] = entry.get("id") == active
        item["builtin"] = bool(entry.get("builtin"))
        items.append(item)
    return {
        "ok": True,
        "active": active,
        "stories": items,
        "custom_story_dir": "data/plugin_data/galgame/stories/",
        "bundled_story_dir": "plugins/galgame/story/",
    }


def read_story(runtime, story_id: str, detail: str = "summary") -> Dict[str, Any]:
    target = str(story_id or "").strip()
    if not target:
        return {"ok": False, "error": _MSG["invalid_id"].format(id=target)}
    raw = story_mod.load_raw_story(target)
    path = story_mod.story_path(target)
    if raw is None or path is None:
        return {"ok": False, "error": _MSG["not_found"].format(id=target)}
    detail = str(detail or "summary").strip().lower()
    if detail in ("full", "raw", "json"):
        return {
            "ok": True,
            "story_id": target,
            "builtin": story_mod.is_builtin_story(target),
            "story": raw,
        }
    normalised = story_mod.normalise(raw, fallback_id=path.stem)
    nodes = normalised.get("nodes") or {}
    summary_nodes = []
    for nid, node in nodes.items():
        entry: Dict[str, Any] = {  # i18n: keep
            "id": nid,
            "type": node.get("type"),
            "speaker": node.get("speaker") or "",
            "text": str(node.get("text") or "")[:160],
            "next": node.get("next") or "",
            "emotion": node.get("emotion") or "",
            "cg": bool(node.get("cg")),
            "bg": node.get("bg") or "",
        }
        if node.get("type") == "choice":
            entry["options"] = [
                {"text": opt.get("text"), "next": opt.get("next"),
                 "affection": opt.get("affection", 0),
                 "dynamic": bool(opt.get("dynamic"))}
                for opt in node.get("options") or []
            ]
            entry["allow_custom"] = bool(node.get("allow_custom"))
        if node.get("type") == "free":
            entry["max_turns"] = node.get("max_turns")
        summary_nodes.append(entry)
    return {
        "ok": True,
        "story_id": target,
        "builtin": story_mod.is_builtin_story(target),
        "title": normalised.get("title"),
        "subtitle": normalised.get("subtitle"),
        "start": normalised.get("start"),
        "affection_max": normalised.get("affection_max"),
        "character": normalised.get("character"),
        "ending": normalised.get("ending"),
        "node_count": len(nodes),
        "nodes": summary_nodes,
        "warnings": normalised.get("warnings") or [],
        "analysis": analyse_story(normalised),
        "dynamic_nodes": len(store_mod.load_dynamic(target)),
        "hint": _MSG["warnings_tip"],
    }


# --------------------------------------------------------------------- writing
def write_story(runtime, story: Any, story_id: str = "",
                overwrite: bool = True) -> Dict[str, Any]:
    data = _as_dict(story)
    if data is None:
        return {"ok": False, "error": _MSG["invalid_story"]}
    target = str(story_id or data.get("id") or "").strip()
    if not _VALID_ID.match(target):
        return {"ok": False, "error": _MSG["invalid_id"].format(id=target)}
    if story_mod.is_builtin_story(target):
        return {"ok": False, "error": _MSG["builtin_readonly"].format(id=target)}
    exists = story_mod.story_path(target) is not None
    if exists and not overwrite:
        return {"ok": False, "error": _MSG["exists_no_overwrite"].format(id=target)}
    nodes = data.get("nodes")
    if nodes is None:
        nodes = {}
    if not isinstance(nodes, dict):
        return {"ok": False, "error": _MSG["bad_nodes"]}
    problems = _node_problems(nodes)
    if problems:
        return {"ok": False, "error": _MSG["node_problems"],
                "problems": problems}
    doc = copy.deepcopy(_coerce_sections(data))
    doc["id"] = target
    doc.pop("warnings", None)
    doc["nodes"] = {str(k).strip(): v for k, v in nodes.items()}
    if not str(doc.get("title") or "").strip():
        doc["title"] = target
    auto_start = ""
    start = str(doc.get("start") or "").strip()
    if doc["nodes"] and (not start or start not in doc["nodes"]):
        doc["start"] = next(iter(doc["nodes"]))
        auto_start = doc["start"]
    saved = story_mod.save_story(target, doc)
    if not saved.get("ok"):
        return saved
    try:
        runtime.invalidate()
    except Exception:
        pass
    info = _validate_pair(doc, target)
    payload: Dict[str, Any] = {
        "ok": True,
        "story_id": target,
        "created": not exists,
        "path": saved.get("path"),
        "node_count": info["node_count"],
        "start": info["start"],
        "warnings": info["warnings"],
        "analysis": info["analysis"],
        "message": _MSG["saved"].format(
            action=_MSG["created_action"] if not exists else _MSG["updated_action"],
            title=info["title"], id=target, count=info["node_count"]),
        "hint": _MSG["tested_hint"],
    }
    if auto_start:
        payload["auto_start"] = _MSG["auto_start"].format(start=auto_start)
    return payload


def update_story(runtime, story_id: str, patch: Any) -> Dict[str, Any]:
    target = str(story_id or "").strip()
    if not _VALID_ID.match(target):
        return {"ok": False, "error": _MSG["invalid_id"].format(id=target)}
    if story_mod.is_builtin_story(target):
        return {"ok": False, "error": _MSG["builtin_readonly"].format(id=target)}
    data = _as_dict(patch)
    if data is None:
        return {"ok": False, "error": _MSG["bad_payload"].format(field="patch")}
    _coerce_sections(data)
    doc = story_mod.load_raw_story(target)
    if doc is None:
        return {"ok": False, "error": _MSG["not_found"].format(id=target)}
    changed = False
    for key in ("title", "subtitle", "version", "start", "affection_max"):
        if key in data:
            doc[key] = data[key]
            changed = True
    for key in ("character", "ending"):
        if isinstance(data.get(key), dict):
            section = doc.setdefault(key, {})
            if not isinstance(section, dict):
                section = {}
                doc[key] = section
            for field, value in data[key].items():
                if value is None:
                    section.pop(field, None)
                else:
                    section[field] = value
            changed = True
    if "nodes" in data and isinstance(data.get("nodes"), dict) \
            and "id" in data and "nodes" in data and not any(
                k in data for k in ("title", "subtitle", "start", "ending")):
        # Handed a whole story to update_story: route nodes through the node
        # merge path instead of silently ignoring them.
        result = add_nodes(runtime, target, data["nodes"])
        if result.get("ok"):
            result["message"] = _MSG["nodes_added"].format(
                id=target, added=result.get("added", 0),
                removed=result.get("removed", 0), total=result.get("node_count", 0))
        return result
    if not changed:
        return {"ok": False, "error": _MSG["patch_empty"]}
    saved = story_mod.save_story(target, doc)
    if not saved.get("ok"):
        return saved
    try:
        runtime.invalidate()
    except Exception:
        pass
    info = _validate_pair(doc, target)
    return {
        "ok": True,
        "story_id": target,
        "node_count": info["node_count"],
        "start": info["start"],
        "warnings": info["warnings"],
        "analysis": info["analysis"],
        "message": _MSG["saved"].format(
            action=_MSG["updated_action"], title=info["title"],
            id=target, count=info["node_count"]),
    }


def add_nodes(runtime, story_id: str, nodes: Any) -> Dict[str, Any]:
    target = str(story_id or "").strip()
    if not _VALID_ID.match(target):
        return {"ok": False, "error": _MSG["invalid_id"].format(id=target)}
    if story_mod.is_builtin_story(target):
        return {"ok": False, "error": _MSG["builtin_readonly"].format(id=target)}
    doc = story_mod.load_raw_story(target)
    if doc is None:
        return {"ok": False, "error": _MSG["not_found"].format(id=target)}
    incoming = _normalise_nodes_arg(nodes)
    if incoming is None:
        return {"ok": False, "error": _MSG["bad_nodes"]}
    problems = _node_problems({k: v for k, v in incoming.items() if v is not None})
    if problems:
        return {"ok": False, "error": _MSG["node_problems"], "problems": problems}
    existing = doc.get("nodes")
    if not isinstance(existing, dict):
        existing = {}
    merged = dict(existing)
    added = 0
    removed = 0
    removed_ids: List[str] = []
    first_added = ""
    for nid, node in incoming.items():
        key = str(nid).strip()
        if node is None:
            if key in merged:
                merged.pop(key, None)
                removed += 1
                removed_ids.append(key)
            continue
        merged[key] = node
        added += 1
        if not first_added:
            first_added = key
    doc["nodes"] = merged
    notes: List[str] = []
    start = str(doc.get("start") or "").strip()
    if merged and (not start or start not in merged):
        if start and start in removed_ids and first_added:
            doc["start"] = first_added
        else:
            doc["start"] = first_added or next(iter(merged))
        notes.append(_MSG["nodes_removed_start"].format(start=doc["start"]))
    saved = story_mod.save_story(target, doc)
    if not saved.get("ok"):
        return saved
    try:
        runtime.invalidate()
    except Exception:
        pass
    info = _validate_pair(doc, target)
    payload: Dict[str, Any] = {
        "ok": True,
        "story_id": target,
        "added": added,
        "removed": removed,
        "node_count": info["node_count"],
        "start": info["start"],
        "warnings": info["warnings"],
        "analysis": info["analysis"],
        "message": _MSG["nodes_added"].format(
            id=target, added=added, removed=removed, total=info["node_count"]),
        "hint": _MSG["tested_hint"],
    }
    if notes:
        payload["notes"] = notes
    return payload


def validate_story(runtime, story_id: str) -> Dict[str, Any]:
    target = str(story_id or "").strip()
    if not _VALID_ID.match(target):
        return {"ok": False, "error": _MSG["invalid_id"].format(id=target)}
    raw = story_mod.load_raw_story(target)
    if raw is None:
        return {"ok": False, "error": _MSG["not_found"].format(id=target)}
    info = _validate_pair(raw, target)
    return {
        "ok": True,
        "story_id": target,
        "builtin": story_mod.is_builtin_story(target),
        "title": info["title"],
        "start": info["start"],
        "node_count": info["node_count"],
        "warnings": info["warnings"],
        "analysis": info["analysis"],
        "hint": _MSG["warnings_tip"],
    }


def delete_story(runtime, story_id: str) -> Dict[str, Any]:
    target = str(story_id or "").strip()
    if not _VALID_ID.match(target):
        return {"ok": False, "error": _MSG["invalid_id"].format(id=target)}
    if story_mod.is_builtin_story(target):
        return {"ok": False, "error": _MSG["builtin_readonly"].format(id=target)}
    result = story_mod.delete_story(target)
    if not result.get("ok"):
        return result
    try:
        store_mod.clear_dynamic(target)
    except Exception:
        pass
    try:
        runtime.invalidate()
    except Exception:
        pass
    return {"ok": True, "story_id": target,
            "message": _MSG["deleted"].format(id=target)}


def play_story(runtime, story_id: str) -> Dict[str, Any]:
    target = str(story_id or "").strip()
    if not _VALID_ID.match(target):
        return {"ok": False, "error": _MSG["invalid_id"].format(id=target)}
    raw = story_mod.load_raw_story(target)
    if raw is None:
        return {"ok": False, "error": _MSG["not_found"].format(id=target)}
    normalised = story_mod.normalise(raw, fallback_id=target)
    warnings = normalised.get("warnings") or []
    if not normalised.get("nodes"):
        return {"ok": False, "error": _MSG["not_found"].format(id=target)}
    store_mod.save_settings({"story": target})
    # Keep the in-process default in step with the saved preference so API
    # calls that omit story_id also resolve to the story just selected.
    try:
        story_cfg = runtime.config.setdefault("story", {})
        if isinstance(story_cfg, dict):
            story_cfg["default"] = target
    except Exception:
        pass
    try:
        runtime.invalidate()
    except Exception:
        pass
    url = runtime.url() if hasattr(runtime, "url") else ""
    return {
        "ok": True,
        "story_id": target,
        "title": normalised.get("title") or target,
        "warnings": warnings,
        "url": url,
        "message": _MSG["played"].format(
            title=normalised.get("title") or target, id=target,
            url=url or _MSG["no_url"]),
    }
