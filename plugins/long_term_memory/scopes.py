"""长期记忆的作用域：会话 + 平台 + 工作区。

一条记忆的 ``scope`` 决定它在哪些会话里能被召回。旧版只有“会话身份”这一维
（QQ 群 / QQ 私聊 / WebUI 用户 / 全局），因此同一个 WebUI 账号在所有工作区、
所有前端里看到的是同一份记忆。这里把另外两维也编码进 scope 字符串::

    <base>=[@<platform>][:<workspace>]

    base      会话身份：group:1129910544 / person:456 / person:web:Admin / global
    platform  来源前端：web / qq / cli
    workspace 当前工作区目录，写成「目录名-路径哈希」，既稳定又便于肉眼辨认

组合示例::

    group:1129910544@qq:Chiyuki_Agent-1a2b3c4d
    person:web:Admin@web:Chiyuki_Agent-1a2b3c4d
    person:web:Admin@web                 # 只隔离平台
    person:web:Admin@ws=Chiyuki_Agent-1a2b3c4d   # 只隔离工作区
    person:web:Admin                     # 两项都关闭（与旧版字符串完全一致）

因为关闭某一维时对应的后缀会整体消失，所以「全部关闭」得到的就是升级前的
scope，存量记忆可以直接命中（见 ``isolation.legacy``）。
"""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Optional, Tuple

__all__ = [
    "PLATFORMS",
    "compose_scope",
    "normalize_platform",
    "parse_scope",
    "workspace_tag",
]

# 框架能识别的前端。``src.plugin.detect_platform`` 只会返回这三个，但插件也
# 可能在别处（远程宿主等）带上自定义名字，因此未知值做保守透传。
PLATFORMS = ("web", "qq", "cli")

_UNSAFE_RE = re.compile(r"[^0-9A-Za-z._-]+")
_MAX_TAG_CHARS = 40


def normalize_platform(platform: Optional[str]) -> str:
    """Return a scope-safe platform name (lower case, no separators)."""
    value = str(platform or "").strip().lower()
    if not value:
        return "cli"
    cleaned = _UNSAFE_RE.sub("-", value).strip("-")
    return cleaned or "cli"


def workspace_tag(workspace: Optional[str]) -> str:
    """Compact, stable identifier for a workspace directory.

    ``<basename>-<sha1(path)[:8]>``: the first half stays readable in logs and
    in ``archive/<scope>/`` directory names, the hash keeps distinct paths apart
    (two projects both named ``src`` never collide) and keeps the length bounded.
    """
    raw = str(workspace or "").strip()
    if not raw:
        return "default"
    path = os.path.abspath(os.path.expanduser(raw))
    digest = hashlib.sha1(path.encode("utf-8", "surrogatepass")).hexdigest()[:8]
    name = _UNSAFE_RE.sub("-", Path(path).name).strip("-") or "root"
    name = name[:_MAX_TAG_CHARS].strip("-") or "root"
    return f"{name}-{digest}"


def compose_scope(base: str, platform: str = "", workspace: str = "") -> str:
    """Join the base conversation scope with the enabled dimensions."""
    scope = str(base or "").strip() or "global"
    plat = _UNSAFE_RE.sub("", str(platform or "").strip().lower()) or ""
    tag = str(workspace or "").strip() or ""
    if not plat and not tag:
        return scope
    if plat and tag:
        return f"{scope}@{plat}:{tag}"
    if plat:
        return f"{scope}@{plat}"
    return f"{scope}@ws={tag}"


def parse_scope(scope: str) -> Tuple[str, str, str]:
    """Split a scope back into ``(base, platform, workspace_tag)``.

    Used by tests, logging and admin views; unknown suffixes are treated as a
    platform so no information is silently dropped.
    """
    text = str(scope or "").strip()
    if not text:
        return "global", "", ""
    if "@" not in text:
        return text, "", ""
    base, suffix = text.rsplit("@", 1)
    base = base or "global"
    if suffix.startswith("ws="):
        return base, "", suffix[3:]
    if ":" in suffix:
        platform, tag = suffix.split(":", 1)
        return base, platform, tag
    return base, suffix, ""
