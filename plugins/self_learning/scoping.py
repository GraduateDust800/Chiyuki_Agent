"""从（可能被前端标注过的）消息里推导会话 scope 与清理后的正文。"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("self_learning")

import re
from typing import Tuple

_GROUP_RE = re.compile(r"QQ 群「(.+?)」\((\d+)\)")
_PRIVATE_RE = re.compile(r"QQ 用户「(.+?)」\((\d+)\)")
_WEB_USER_RE = re.compile(r"<web_user>(.*?)</web_user>", re.IGNORECASE | re.DOTALL)
# 匹配 ``昵称(QQ号):`` 或 ``[昵称(QQ号)]:`` 形式的发言行
_TRIGGER_RE = re.compile(r"^\[?([^\[\]()\n]+?)\s*\((\d+)\)\]?\s*[:：]\s*", re.MULTILINE)
_RESPOND_MARKER = _i18n_t("self_learning_8ef0b9267e", "当前需要你回应的消息:")
# ``[系统]`` / ``[System]`` 之类的非人类发言，不能当作说话人
_NON_HUMAN = {"系统", "system", "机器人", "bot"}


def _group_name(message: str) -> str:
    group = _GROUP_RE.search(message or "")
    return group.group(1) if group else ""


def _current_speaker(message: str) -> str:
    """从「当前需要你回应的消息」区块里取出最后一位真实说话人昵称。

    群聊里 person 绝不能用群名：那会把所有人的发言都糊成同一张脸。
    取不到就返回空串（宁可未知，也不要污染）。
    """
    text = message or ""
    if _RESPOND_MARKER in text:
        text = text.split(_RESPOND_MARKER, 1)[1]
    # 只保留到下一个分隔线为止，避免把「最近聊天记录」里的人也算进来
    text = re.split(r"\n\s*---\s*\n", text, maxsplit=1)[0]
    names = []
    for name, _uid in _TRIGGER_RE.findall(text):
        name = name.strip()
        if name and name.lower() not in _NON_HUMAN:
            names.append(name)
    return names[-1] if names else ""


def extract_scope(message: str) -> Tuple[str, str]:
    """返回 (scope, person)。

    - QQ 群：``group:<gid>``，person 为当前发言人的显示名（取不到则为空串，绝不用群名）
    - QQ 私聊：``person:<uid>``，person 为对方昵称
    - WebUI：``person:web:<name>``
    - 其它：``global``
    """
    text = message or ""
    group = _GROUP_RE.search(text)
    if group:
        return f"group:{group.group(2)}", _current_speaker(text)
    private = _PRIVATE_RE.search(text)
    if private:
        return f"person:{private.group(2)}", private.group(1)
    web = _WEB_USER_RE.search(text)
    if web:
        name = web.group(1).strip()
        if name:
            return f"person:web:{name}", name
    triggers = _TRIGGER_RE.findall(text)
    if triggers:
        return "global", triggers[-1][0].strip()
    return "global", ""


def extract_source(message: str) -> str:
    """返回用于「说话人归属校验」的来源标签（群聊返回群名，其它返回空串）。

    提取结果里凡是把「群名」当成说话人名的条目，都要靠它过滤掉。
    """
    return _group_name(message)


def clean_message(message: str) -> str:
    """去掉前端注入的包装，返回核心用户文本。"""
    text = message or ""
    marker = _i18n_t("self_learning_8ef0b9267e", "当前需要你回应的消息:")
    if marker in text:
        text = text.split(marker, 1)[1].split("---", 1)[0]
    text = re.sub(r"</?qq_context>", " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"^\s*---\s*$", " ", text, flags=re.MULTILINE)
    text = re.sub(r"^(?:你正在|当前时间:|最近聊天记录:|（无）)", " ",
                  text, flags=re.MULTILINE)
    return re.sub(r"[ \t]+", " ", text).strip()


def is_command(text: str) -> bool:
    return (clean_message(text) or "").lstrip().startswith("/")
