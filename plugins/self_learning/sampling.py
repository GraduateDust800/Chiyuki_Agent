"""自学习样本质量过滤。

参考 AstrBot self_learning 的 ``sample_filter``：在把消息交给模型提取之前，
先廉价地剔除命令、框架/日志输出、帮助菜单、纯表情与低信息量灌水，避免把
噪声当成「用户画像 / 表达风格」学进去。

设计目标：
- 纯字符串运算，无网络、无 LLM，单条成本可忽略；
- 宽容优先：拿不准就放行，宁可多学一条也别错过有效信息。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("self_learning")

import re
from typing import Any, Dict, Optional

# 显式命令前缀：/help、!cmd、#tag、.x
_COMMAND_PREFIXES = ("/", "!", "#", ".")
_COMMAND_LIKE = re.compile(r"^[/!#.][A-Za-z\u4e00-\u9fff][\w-]*(?:\s+.*)?$")
_HELP_LINE = re.compile(r"^/[\w-]+\s+[-—:：]\s+", re.MULTILINE)
_BARE_COMMANDS = {
    "help", "new", "reset", "clear", "history", "persona", "plugin",
    "model", "tools", "exit", "quit", "status", "start", "stop",
}

# 框架 / 运行时输出特征
_SYSTEM_PATTERNS = (
    re.compile(r"^(Traceback \(most recent call last\)|Exception|Error|TimeoutError)\b", re.I),
    re.compile(r"\b(requests\.exceptions|ConnectionResetError|HTTPError|timeout)\b", re.I),
    re.compile(r"^(INFO|DEBUG|WARN(?:ING)?|ERROR|CRITICAL|FATAL)\b"),
    re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}"),
    re.compile(r"^(调用超时|请求超时|发生错误|模型调用失败|服务不可用)"),
)

# 纯表情 / 图片 / @ / 链接等无信息内容
_MEDIA_TOKEN = re.compile(r"\[(?:图片|表情|语音|视频|文件|链接|动画表情|CQ:[^\]]+)\]", re.I)
_URL = re.compile(r"https?://\S+", re.I)
_MENTION = re.compile(r"@\S+")
_EMOJI = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\u2b00-\u2bff\ufe0f]"
)
_PUNCT_OR_SPACE = re.compile(r"[\s\W_]+", re.UNICODE)
_NUMERIC = re.compile(r"^[\d\s:：.\-]+$")
_REPEAT_CHAR = re.compile(r"^(.)\1+$")

# 高频低信息口语，去掉它们后若没剩什么就视为灌水
_FILLER_WORDS = {
    "哈哈", "哈哈哈", "哈哈哈哈", "呵呵", "嘻嘻", "嘿嘿", "emmm", "emm", "呃", "嗯",
    "哦", "噢", "啊", "哈", "呀", "吧", "呢", "吗", "嘛", "哇", "诶", "噫", "哎",
    "ok", "okay", "好的", "好", "行", "可以", "收到", "在吗", "在么", "在不在",
    "谢谢", "感谢", "多谢", "晚安", "早安", "早安", "早", "晚上好", "下午好", "中午好",
    "你好", "您好", "hi", "hello", "thanks", "thank you", "thx", "test", "测试",
    "????", "？？？？", "。。。", "。。。", "....", "...",
}


def _strip_noise(text: str) -> str:
    """去掉媒体占位、@、URL、表情，留下可能承载信息的正文。"""
    text = _MEDIA_TOKEN.sub(" ", text)
    text = _URL.sub(" ", text)
    text = _MENTION.sub(" ", text)
    text = _EMOJI.sub(" ", text)
    return text.strip()


def _info_ratio(text: str) -> float:
    """去掉标点空白后的有效字符占比。"""
    if not text:
        return 0.0
    useful = _PUNCT_OR_SPACE.sub("", text)
    return len(useful) / max(len(text), 1)


def _looks_like_help(text: str) -> bool:
    if len(_HELP_LINE.findall(text)) >= 2:
        return True
    # 例如「/learn 查看状态」这种命令指引
    # Help hints are matched against the text, never rendered.
    if text.count("/") >= 2 and any(
            k in text for k in ("命令", "指令", "菜单", "帮助", "用法")):  # i18n: keep
        return True
    if text.count("/") >= 2 and any(
            k in text.lower() for k in ("command", "usage", "help", "menu")):
        return True
    return False


def _looks_like_command(text: str) -> bool:
    first = text.split(maxsplit=1)[0] if text.split() else text
    if first[:1] in _COMMAND_PREFIXES and len(first) > 1:
        if _COMMAND_LIKE.match(text):
            return True
        return first[1:].lower() in _BARE_COMMANDS
    return text.lower() in _BARE_COMMANDS


def _looks_like_system(text: str) -> bool:
    return any(p.search(text) for p in _SYSTEM_PATTERNS)


def _is_filler(text: str) -> bool:
    stripped = _PUNCT_OR_SPACE.sub("", text).lower()
    if not stripped:
        return True
    if _NUMERIC.match(text):
        return True
    if _REPEAT_CHAR.match(stripped):
        return True
    # 去掉常见灌水词后看是否还有内容；要求剩余至少 2 个字符
    remainder = stripped
    for word in _FILLER_WORDS:
        remainder = remainder.replace(word, "")
    return len(remainder) < 2


def is_learnable(text: Any, config: Optional[Dict[str, Any]] = None,
                 is_bot: bool = False) -> bool:
    """判断一条消息是否值得进入学习样本。

    ``is_bot=True`` 时采用更严格的标准（AI 自己说的话不应作为用户画像来源，
    但表达风格与对话对由调用方单独处理）。
    """
    cfg = (config or {}).get("collect", {}) if isinstance(config, dict) else {}
    raw = "" if text is None else str(text)
    if not raw.strip():
        return False

    min_chars = int(cfg.get("min_message_chars", 2) or 0)
    max_chars = int(cfg.get("max_message_chars", 2000) or 0)
    if len(raw.strip()) < max(1, min_chars):
        return False

    cleaned = _strip_noise(raw)
    if not cleaned:
        return False
    if max_chars and len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars]

    if _looks_like_command(cleaned):
        return False
    if _looks_like_help(cleaned):
        return False
    if _looks_like_system(cleaned):
        return False
    if is_bot and _looks_like_system(cleaned):
        return False

    # 纯标点 / 表情 / 数字：说明几乎没有自然语言
    if not _PUNCT_OR_SPACE.sub("", cleaned):
        return False
    if _info_ratio(cleaned) < 0.2:
        return False
    if _is_filler(cleaned):
        return False

    # 单字符重复（如 啊啊啊啊、wwww）不算有效信息
    compact = _PUNCT_OR_SPACE.sub("", cleaned)
    if len(compact) >= 2 and len(set(compact)) == 1:
        return False

    # 判断用的信息阈值：默认至少 5 个有效字符，可在 collect.min_info_chars 调整
    min_info = int(cfg.get("min_info_chars", 0) or 0)
    if min_info and len(compact) < min_info:
        return False

    return True


def filter_learnable(messages, config: Optional[Dict[str, Any]] = None,
                     is_bot: bool = False):
    """按顺序过滤消息对象列表（dict 或对象，取 ``message`` 字段）。"""
    out = []
    for item in messages or []:
        text = item.get("message") if isinstance(item, dict) else getattr(item, "message", "")
        if is_learnable(text, config, is_bot=is_bot):
            out.append(item)
    return out
