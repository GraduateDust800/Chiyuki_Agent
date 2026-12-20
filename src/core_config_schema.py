"""Strict, code-defined schema for the core ``config.json``.

Unlike a plugin's ``config_ui`` block (which lives in YAML and only describes
how to *draw* a form), this schema is part of the application code:

* every editable key, its type, range, enum and whether it is secret is
  declared here;
* :func:`validate` walks the submitted document and rejects wrong types,
  out-of-range numbers and malformed lists **before** anything is written;
* unknown top-level keys are reported as warnings and preserved on save, so a
  newer config key is never silently dropped by an older editor.

The WebUI renders the payload from :func:`schema_payload` and posts the whole
object back; the server validates it again and only then touches ``config.json``.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)

import copy
import difflib
from typing import Any, Dict, List, Optional

SECRET_MARK = ""

# Reasoning controls recognised by the request builder. Kept in sync with
# ``src.models._THINKING_PARAM_KEYS``. Endpoints silently ignore fields they do
# not know, so a typo such as ``enabled_thinking`` looks valid in the editor and
# only shows up as "thinking never turns on" at runtime — hence the near-miss
# warning in :func:`_check_param_object`.
THINKING_PARAM_KEYS = (
    "thinking", "enable_thinking", "reasoning_effort", "reasoning",
    "chat_template_kwargs", "thinking_budget", "include_thoughts",
)

_DISABLED_THINKING_TYPES = ("enabled", "auto", "on", "true")


def _f(key: str, label: str, kind: str = "text", **extra: Any) -> Dict[str, Any]:
    field = {"key": key, "label": label, "kind": kind}
    field.update(extra)
    return field


def _model_section(role: str, title: str, description: str,
                   *, persona: bool = False) -> Dict[str, Any]:
    fields = [
        _f("api_key", _i18n_t("corecfg_api_key", "API Key"), "password",
           secret=True, placeholder="sk-...", width="full",
           description=_i18n_t("corecfg_api_key_help", "留空则保持已保存的密钥不变。")),
        _f("base_url", _i18n_t("corecfg_base_url", "接口地址"), "text",
           required=True, placeholder="https://api.example.com/v1", width="full",
           description=_i18n_t("corecfg_base_url_help", "OpenAI 兼容接口的 /v1 地址。")),
        _f("model", _i18n_t("corecfg_model", "模型名"), "text",
           required=True, placeholder="deepseek-chat"),
        _f("supports_vision", _i18n_t("corecfg_supports_vision", "支持视觉"), "boolean"),
        _f("max_retries", _i18n_t("corecfg_max_retries", "最大重试次数"), "integer",
           min=0, max=20, step=1),
        _f("timeout", _i18n_t("corecfg_timeout", "超时（秒）"), "timeout"),
        _f("resume_interrupted_stream", _i18n_t("corecfg_resume", "断流后续写"), "boolean",
           description=_i18n_t("corecfg_resume_help",
                               "流式回复被截断时，带着已输出的内容让模型继续，而不是从头开始。")),
        _f("params", _i18n_t("corecfg_params", "生成参数"), "object", width="full",
           description=_i18n_t("corecfg_params_help",
                               "未列出的服务商专有参数会原样保留。"),
           fields=[
               _f("temperature", _i18n_t("corecfg_temperature", "温度"), "number",
                  min=0, max=2, step=0.05),
               _f("max_tokens", _i18n_t("corecfg_max_tokens", "最大输出 tokens"), "integer",
                  min=1, max=10000000, step=1),
               _f("top_p", _i18n_t("corecfg_top_p", "Top P"), "number",
                  min=0, max=1, step=0.01),
               _f("presence_penalty", _i18n_t("corecfg_presence_penalty", "存在惩罚"), "number",
                  min=-2, max=2, step=0.1),
               _f("frequency_penalty", _i18n_t("corecfg_frequency_penalty", "频率惩罚"), "number",
                  min=-2, max=2, step=0.1),
               _f("reasoning_effort", _i18n_t("corecfg_reasoning_effort", "推理强度"), "select",
                  choices=[{"value": "low", "label": "low"},
                           {"value": "medium", "label": "medium"},
                           {"value": "high", "label": "high"}],
                  allow_empty=True),
               _f("thinking", _i18n_t("corecfg_thinking_params", "thinking 参数"), "json",
                  width="full",
                  description=_i18n_t("corecfg_thinking_params_help",
                                      "服务商特有的 thinking / enable_thinking 结构，原样发送。")),
           ]),
    ]
    if persona:
        fields.insert(4, _f("character_id", _i18n_t("corecfg_character_id", "角色 ID"), "text"))
        fields.append(_f("system_prompt", _i18n_t("corecfg_system_prompt", "系统提示词"), "textarea",
                         rows=10, width="full",
                         description=_i18n_t("corecfg_system_prompt_help",
                                             "支持占位符，发送给模型前会自动替换成实际内容：{CHARACTER_ID} 角色 ID、{BOT_NAME} 机器人名、{USER} 系统用户名、{MODEL} 模型、{MODE} 模式、{WORKSPACE} 工作区、{DISTRO} 发行版、{DE} 桌面环境、{DATE} 日期、{TIME} 时间、{DATETIME} 日期时间、{WEEKDAY} 星期、{TIMEZONE} 时区等（也可写成 {{NAME}}）。未知的占位符原样保留。")))
    return {
        "id": f"{role}_model",
        "prefix": f"{role}_model",
        "title": title,
        "icon": "🤖",
        "description": description,
        "fields": fields,
    }


def build_schema() -> List[Dict[str, Any]]:
    """The section list, translated for the active language."""
    return [
        {
            "id": "basic",
            "title": _i18n_t("corecfg_sec_basic", "基础"),
            "icon": "⚙️",
            "description": _i18n_t("corecfg_sec_basic_desc", "界面语言与思考摘要。"),
            "fields": [
                _f("language", _i18n_t("corecfg_language", "界面语言"), "select",
                   choices=[{"value": "zh-CN", "label": "简体中文"},  # i18n: keep
                            {"value": "en", "label": "English"}]),
                _f("thinking_summarize", _i18n_t("corecfg_thinking_summarize", "思考摘要"), "boolean",
                   description=_i18n_t("corecfg_thinking_summarize_help",
                                       "用摘要模型压缩思考过程后再展示。")),
            ],
        },
        _model_section(
            "main", _i18n_t("corecfg_sec_main", "主模型"),
            _i18n_t("corecfg_sec_main_desc", "负责对话、工具调用与最终回复。"),
            persona=True),
        _model_section(
            "summary", _i18n_t("corecfg_sec_summary", "摘要模型"),
            _i18n_t("corecfg_sec_summary_desc", "压缩历史、思考摘要与上下文。")),
        _model_section(
            "vision", _i18n_t("corecfg_sec_vision", "视觉模型"),
            _i18n_t("corecfg_sec_vision_desc", "图片理解；留空则跟随主模型。")),
        {
            "id": "deep_thinking",
            "title": _i18n_t("corecfg_sec_deep_thinking", "深度思考"),
            "icon": "🧠",
            "description": _i18n_t("corecfg_sec_deep_thinking_desc",
                                   "控制推理模型的开/关参数组合。"),
            "prefix": "deep_thinking",
            "fields": [
                _f("enabled", _i18n_t("corecfg_dt_enabled", "启用深度思考"), "boolean"),
                _f("params", _i18n_t("corecfg_dt_params", "开启参数"), "json", width="full",
                   json_root="array", json_item_kind="object", allow_null=True,
                   known_keys=list(THINKING_PARAM_KEYS),
                   description=_i18n_t("corecfg_dt_params_help",
                                       "按顺序尝试的参数对象数组，例如 [{\"reasoning_effort\": \"high\"}]。"),
                   examples=[
                       {"label": "reasoning_effort",
                        "value": [{"reasoning_effort": "high"}]},
                       {"label": "thinking",
                        "value": [{"thinking": {"type": "enabled"},
                                   "reasoning_effort": "high"},
                                  {"enable_thinking": True}]},
                       {"label": "chat_template_kwargs",
                        "value": [{"chat_template_kwargs": {"enable_thinking": True}}]},
                   ]),
                _f("disable_params", _i18n_t("corecfg_dt_disable_params", "关闭参数"), "json",
                   width="full", json_root="array", json_item_kind="object", allow_null=True,
                   known_keys=list(THINKING_PARAM_KEYS),
                   description=_i18n_t("corecfg_dt_disable_params_help",
                                       "关闭思考时发送的参数对象数组；把某个键设为 null 表示从主模型的参数里删掉它。"),
                   examples=[
                       {"label": "thinking off",
                        "value": [{"thinking": {"type": "disabled"},
                                   "reasoning_effort": None}]},
                       {"label": "enable_thinking",
                        "value": [{"enable_thinking": False},
                                  {"reasoning_effort": None}]},
                   ]),
            ],
        },
        {
            "id": "tools",
            "title": _i18n_t("corecfg_sec_tools", "工具与渐进披露"),
            "icon": "🧰",
            "description": _i18n_t("corecfg_sec_tools_desc",
                                   "决定每轮请求向模型暴露哪些工具。"),
            "prefix": "tools.progressive",
            "fields": [
                _f("enabled", _i18n_t("corecfg_tools_enabled", "启用渐进披露"), "boolean"),
                _f("index_style", _i18n_t("corecfg_index_style", "索引样式"), "select",
                   choices=[{"value": "groups", "label": _i18n_t("corecfg_style_groups", "按来源分组")},
                            {"value": "namespaces", "label": _i18n_t("corecfg_style_namespaces", "只列命名空间")},
                            {"value": "names", "label": _i18n_t("corecfg_style_names", "平铺名称")}]),
                _f("max_index_tools", _i18n_t("corecfg_max_index_tools", "索引工具上限"), "integer",
                   min=0, max=500, step=1),
                _f("max_index_description_chars", _i18n_t("corecfg_index_desc_chars", "索引描述字数"),
                   "integer", min=0, max=500, step=1),
                _f("max_index_chars", _i18n_t("corecfg_index_chars", "索引总字数"), "integer",
                   min=0, max=100000, step=100),
                _f("max_search_results", _i18n_t("corecfg_search_results", "搜索结果数"), "integer",
                   min=1, max=50, step=1),
                _f("max_active_tools", _i18n_t("corecfg_active_tools", "已加载工具上限"), "integer",
                   min=1, max=500, step=1),
                _f("include_parameters", _i18n_t("corecfg_include_parameters", "索引带参数"), "boolean"),
                _f("search_schema", _i18n_t("corecfg_search_schema", "搜索返回完整 schema"), "boolean"),
                _f("always_include", _i18n_t("corecfg_always_include", "始终暴露的工具"), "tags",
                   width="full"),
                _f("defer", _i18n_t("corecfg_defer", "延迟策略"), "object", width="full",
                   description=_i18n_t("corecfg_defer_help", "根据上下文预算决定何时隐藏工具。"),
                   fields=[
                       _f("strategy", _i18n_t("corecfg_defer_strategy", "策略"), "select",
                          choices=[{"value": "auto", "label": "auto"},
                                   {"value": "all", "label": "all"},
                                   {"value": "none", "label": "none"}]),
                       _f("context_window", _i18n_t("corecfg_context_window", "上下文窗口"), "integer",
                          min=0, max=10000000, step=1000),
                       _f("threshold_pct", _i18n_t("corecfg_threshold_pct", "预算占比 (%)"), "number",
                          min=0, max=100, step=1),
                       _f("min_pool_tools", _i18n_t("corecfg_min_pool_tools", "最少延迟工具数"), "integer",
                          min=0, max=500, step=1),
                       _f("meta_overhead_tokens", _i18n_t("corecfg_meta_overhead", "元工具开销 tokens"),
                          "integer", min=0, max=100000, step=50),
                       _f("min_total_tools", _i18n_t("corecfg_min_total_tools", "触发延迟的最少工具数"),
                          "integer", min=0, max=1000, step=1),
                       _f("never_defer", _i18n_t("corecfg_never_defer", "永不延迟"), "tags", width="full"),
                       _f("always_defer", _i18n_t("corecfg_always_defer", "总是延迟"), "tags", width="full"),
                       _f("defer_owners", _i18n_t("corecfg_defer_owners", "延迟的来源"), "tags", width="full"),
                   ]),
            ],
        },
        {
            "id": "remote_plugins",
            "title": _i18n_t("corecfg_sec_remote", "远程插件"),
            "icon": "🌐",
            "description": _i18n_t("corecfg_sec_remote_desc",
                                   "连接其它机器上的插件宿主。"),
            "prefix": "remote_plugins",
            "fields": [
                _f("enabled", _i18n_t("corecfg_remote_enabled", "启用远程插件"), "boolean"),
                _f("hosts", _i18n_t("corecfg_remote_hosts", "宿主列表"), "list", width="full",
                   item_fields=[
                       _f("id", _i18n_t("corecfg_host_id", "标识"), "text", required=True),
                       _f("host", _i18n_t("corecfg_host_host", "主机"), "text", required=True),
                       _f("port", _i18n_t("corecfg_host_port", "端口"), "integer", min=1, max=65535,
                          default=8710),
                       _f("token", _i18n_t("corecfg_host_token", "访问令牌"), "password", secret=True),
                       _f("enabled", _i18n_t("corecfg_host_enabled", "启用"), "boolean", default=True),
                       _f("namespace", _i18n_t("corecfg_host_namespace", "命名空间"), "text"),
                       _f("connect_timeout", _i18n_t("corecfg_host_connect_timeout", "连接超时"), "number",
                          min=0, max=600, step=1, default=5),
                       _f("call_timeout", _i18n_t("corecfg_host_call_timeout", "调用超时"), "number",
                          min=0, max=3600, step=1, default=600),
                       _f("retry_interval", _i18n_t("corecfg_host_retry_interval", "重试间隔"), "number",
                          min=0, max=600, step=1, default=2),
                       _f("retry_max_interval", _i18n_t("corecfg_host_retry_max", "重试上限间隔"), "number",
                          min=0, max=3600, step=1, default=60),
                       _f("tag_descriptions", _i18n_t("corecfg_host_tag_desc", "暴露工具描述"), "boolean",
                          default=True),
                       _f("plugins", _i18n_t("corecfg_host_plugins", "插件过滤"), "json", width="full",
                          description=_i18n_t("corecfg_host_plugins_help",
                                              "{\"include\": [\"*\"], \"exclude\": []}")),
                       _f("hooks", _i18n_t("corecfg_host_hooks", "钩子设置"), "json", width="full"),
                       _f("artifacts", _i18n_t("corecfg_host_artifacts", "产物设置"), "json", width="full"),
                       _f("tls", _i18n_t("corecfg_host_tls", "TLS 设置"), "json", width="full"),
                   ]),
            ],
        },
        {
            "id": "command_permissions",
            "title": _i18n_t("corecfg_sec_permissions", "命令权限"),
            "icon": "🔐",
            "description": _i18n_t("corecfg_sec_permissions_desc",
                                   "覆盖各条斜杠命令的默认权限。"),
            "prefix": "command_permissions",
            "fields": [
                _f("public", _i18n_t("corecfg_perm_public", "所有人可用"), "tags", width="full"),
                _f("admin", _i18n_t("corecfg_perm_admin", "仅管理员"), "tags", width="full"),
            ],
        },
    ]


TOP_LEVEL = ("language", "thinking_summarize", "main_model", "summary_model",
             "vision_model", "deep_thinking", "tools", "remote_plugins",
             "command_permissions")

# An earlier editor rendered the ``deep_thinking`` section without a ``prefix``,
# so these keys were written next to ``main_model`` instead of inside
# ``deep_thinking``. They are moved back on read.
_LEGACY_DEEP_THINKING_KEYS = ("enabled", "params", "disable_params")


def migrate_legacy(data: Any) -> Any:
    """Fold legacy top-level deep-thinking keys into ``deep_thinking``.

    Returns a migrated copy; the input is left untouched. An existing
    ``deep_thinking`` block always wins over the stale top-level copies.
    """
    if not isinstance(data, dict):
        return data
    legacy = {key: data[key] for key in _LEGACY_DEEP_THINKING_KEYS if key in data}
    if not legacy:
        return data
    current = data.get("deep_thinking")
    if isinstance(current, bool):
        current = {"enabled": current}
    elif not isinstance(current, dict):
        current = {}
    merged = copy.deepcopy(current)
    for key, value in legacy.items():
        merged.setdefault(key, value)
    result = copy.deepcopy(data)
    for key in legacy:
        result.pop(key, None)
    result["deep_thinking"] = merged
    return result


def schema_payload() -> Dict[str, Any]:
    return {
        "sections": build_schema(),
        "strict": True,
        "known_top_level": list(TOP_LEVEL),
        "note": _i18n_t("corecfg_note",
                        "此页面由代码中的严格 schema 生成：类型、范围和枚举都会在保存前校验；未识别的顶层键会原样保留。"),
    }


# ------------------------------------------------------------------ utilities

class _Missing:
    pass


_MISSING = _Missing()


def _get(data: Any, path: str) -> Any:
    node = data
    for part in path.split("."):
        if "[" in part:
            name, _, rest = part.partition("[")
            index_text = rest.rstrip("]")
            if not isinstance(node, dict) or name not in node:
                return _MISSING
            node = node[name]
            try:
                node = node[int(index_text)]
            except Exception:
                return _MISSING
            continue
        if not isinstance(node, dict) or part not in node:
            return _MISSING
        node = node[part]
    return node


def _set(data: Dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    node: Any = data
    for index, part in enumerate(parts):
        last = index == len(parts) - 1
        if "[" in part:
            name, _, rest = part.partition("[")
            idx = int(rest.rstrip("]"))
            if not isinstance(node, dict):
                return
            seq = node.get(name)
            if not isinstance(seq, list):
                seq = []
                node[name] = seq
            while len(seq) <= idx:
                seq.append({})
            if last:
                seq[idx] = value
            else:
                node = seq[idx]
            continue
        if not isinstance(node, dict):
            return
        if last:
            node[part] = value
        else:
            nxt = node.get(part)
            if not isinstance(nxt, dict):
                nxt = {}
                node[part] = nxt
            node = nxt


def sanitize(data: Dict[str, Any]) -> Dict[str, Any]:
    """Strip secrets for transport; ``has_secret`` records which were set."""
    result = copy.deepcopy(data if isinstance(data, dict) else {})
    present: Dict[str, bool] = {}

    def walk_fields(fields: List[Dict[str, Any]], prefix: str) -> None:
        for field in fields:
            key = str(field.get("key") or "")
            path = ".".join(part for part in (prefix, key) if part)
            value = _get(result, path)
            if value is _MISSING:
                continue
            if field.get("secret"):
                present[path] = bool(value)
                _set(result, path, SECRET_MARK)
                continue
            if field.get("kind") == "object" and isinstance(value, dict):
                walk_fields(field.get("fields") or [], path)
            elif field.get("kind") == "list" and isinstance(value, list):
                for index, item in enumerate(value):
                    if not isinstance(item, dict):
                        continue
                    for child in field.get("item_fields") or []:
                        child_key = str(child.get("key") or "")
                        path_item = f"{path}[{index}].{child_key}"
                        item_value = _get(result, path_item)
                        if item_value is _MISSING:
                            continue
                        if child.get("secret"):
                            present[path_item] = bool(item_value)
                            _set(result, path_item, SECRET_MARK)

    for section in build_schema():
        walk_fields(section.get("fields") or [], str(section.get("prefix") or ""))
    return {"data": result, "has_secret": present}


def merge_secrets(new_data: Dict[str, Any], old_data: Dict[str, Any]) -> Dict[str, Any]:
    """An empty secret field means "keep the saved value"."""
    result = copy.deepcopy(new_data if isinstance(new_data, dict) else {})
    old = old_data if isinstance(old_data, dict) else {}

    def walk_fields(fields: List[Dict[str, Any]], prefix: str) -> None:
        for field in fields:
            key = str(field.get("key") or "")
            path = ".".join(part for part in (prefix, key) if part)
            if field.get("secret"):
                current = _get(result, path)
                previous = _get(old, path)
                if (current is _MISSING or current in ("", None)) and previous not in (_MISSING, "", None):
                    _set(result, path, previous)
                continue
            if field.get("kind") == "object":
                walk_fields(field.get("fields") or [], path)
            elif field.get("kind") == "list":
                items = _get(result, path)
                old_items = _get(old, path)
                if not isinstance(items, list):
                    continue
                # Remote hosts have a stable ``id``; match by it so removing an
                # earlier row does not copy its token onto the wrong host.
                old_by_id = {}
                if isinstance(old_items, list):
                    for entry in old_items:
                        if isinstance(entry, dict) and entry.get("id"):
                            old_by_id[str(entry.get("id"))] = entry
                for index, item in enumerate(items):
                    if not isinstance(item, dict):
                        continue
                    old_item = None
                    if item.get("id") and str(item.get("id")) in old_by_id:
                        old_item = old_by_id[str(item.get("id"))]
                    elif isinstance(old_items, list) and index < len(old_items) \
                            and isinstance(old_items[index], dict):
                        old_item = old_items[index]
                    for child in field.get("item_fields") or []:
                        child_key = str(child.get("key") or "")
                        if not child.get("secret"):
                            continue
                        path_item = f"{path}[{index}].{child_key}"
                        current = _get(result, path_item)
                        previous = old_item.get(child_key) if isinstance(old_item, dict) else None
                        if (current is _MISSING or current in ("", None)) and previous not in (None, ""):
                            _set(result, path_item, previous)

    for section in build_schema():
        walk_fields(section.get("fields") or [], str(section.get("prefix") or ""))
    return result


# ----------------------------------------------------------------- validation

def _near_miss_key(key: str, known: List[str]) -> Optional[str]:
    """Return the known key ``key`` was probably meant to be, if any."""
    if not known or key in known:
        return None
    folded = {item.casefold(): item for item in known}
    if key.casefold() in folded:
        return folded[key.casefold()]
    matches = difflib.get_close_matches(key.casefold(), list(folded), n=1, cutoff=0.78)
    return folded[matches[0]] if matches else None


def _check_param_object(obj: Dict[str, Any], path: str, known: List[str],
                        warnings: List[Dict[str, str]]) -> None:
    """Warn about parameter objects that parse fine but cannot do anything."""
    for key in obj:
        target = _near_miss_key(str(key), known)
        if target:
            warnings.append({"path": f"{path}.{key}", "message": _i18n_t(
                "corecfg_warn_json_typo",
                "参数键 {0} 可能写错了，是否想写 {1}？服务端会忽略不认识的键。",
                str(key), target)})

    thinking = obj.get("thinking")
    if isinstance(thinking, dict):
        kind = str(thinking.get("type") or "").lower()
        # Only nag when the block is purely Anthropic-shaped; an object that
        # also carries provider-neutral keys is meant for a gateway that
        # translates the field itself.
        only_thinking = set(obj) == {"thinking"}
        if kind in _DISABLED_THINKING_TYPES and only_thinking \
                and "budget_tokens" not in thinking:
            warnings.append({"path": path, "message": _i18n_t(
                "corecfg_warn_thinking_budget",
                "thinking.type={0} 发往原生 Anthropic / Claude 接口时通常还需要 budget_tokens；"
                "其他服务商可忽略此提示。", kind)})

    flag = obj.get("enable_thinking")
    if flag is not None and not isinstance(flag, bool):
        warnings.append({"path": f"{path}.enable_thinking", "message": _i18n_t(
            "corecfg_warn_enable_thinking_type",
            "enable_thinking 通常是布尔值（true / false），当前是 {0}。", type(flag).__name__)})


def _check_json(field: Dict[str, Any], value: Any, path: str, label: str,
                errors: List[Dict[str, str]], warnings: List[Dict[str, str]]) -> None:
    """Validate a ``json`` field: root shape, item shape, near-miss keys."""
    root = str(field.get("json_root") or "")
    if root == "array" and not isinstance(value, list):
        errors.append({"path": path, "message": _i18n_t(
            "corecfg_err_json_array",
            "{0} 必须是数组，每个元素是一个参数对象", label)})
        return
    if root == "object" and not isinstance(value, dict):
        errors.append({"path": path, "message": _i18n_t(
            "corecfg_err_json_object", "{0} 必须是对象", label)})
        return

    known = [str(item) for item in (field.get("known_keys") or [])]
    item_kind = str(field.get("json_item_kind") or "")

    if isinstance(value, list):
        if not value:
            warnings.append({"path": path, "message": _i18n_t(
                "corecfg_warn_json_empty", "{0} 是空数组，不会向请求里加入任何参数。").format(label)})
            return
        for index, item in enumerate(value):
            item_path = f"{path}[{index}]"
            if not isinstance(item, dict):
                if item_kind == "object":
                    errors.append({"path": item_path, "message": _i18n_t(
                        "corecfg_err_json_item", "{0} 的第 {1} 项必须是对象",
                        label, index + 1)})
                continue
            if not item:
                warnings.append({"path": item_path, "message": _i18n_t(
                    "corecfg_warn_json_item_empty",
                    "{0} 的第 {1} 项是空对象，相当于不发送任何参数。", label, index + 1)})
                continue
            _check_param_object(item, item_path, known, warnings)
        return

    if isinstance(value, dict):
        _check_param_object(value, path, known, warnings)


def _check_scalar(field: Dict[str, Any], value: Any, path: str,
                  errors: List[Dict[str, str]],
                  warnings: Optional[List[Dict[str, str]]] = None) -> None:
    kind = str(field.get("kind") or "text")
    label = str(field.get("label") or path)
    warnings = warnings if warnings is not None else []
    if value is None:
        # ``null`` on a JSON field simply means "not configured".
        if kind == "json" or field.get("allow_empty") or field.get("allow_null"):
            return
        errors.append({"path": path, "message": _i18n_t(
            "corecfg_err_null", "{0} 不能为空").format(label)})
        return

    if kind in ("text", "textarea", "password", "select"):
        if not isinstance(value, str):
            errors.append({"path": path, "message": _i18n_t(
                "corecfg_err_string", "{0} 必须是字符串").format(label)})
            return
        if field.get("required") and value == "":
            errors.append({"path": path, "message": _i18n_t(
                "corecfg_err_required", "{0} 为必填项").format(label)})
            return
        choices = [str(item.get("value")) for item in (field.get("choices") or [])
                   if isinstance(item, dict)]
        if choices and value not in choices and not (field.get("allow_empty") and value == ""):
            errors.append({"path": path, "message": _i18n_t(
                "corecfg_err_choice", "{0} 必须是 {1} 之一",
                label, " / ".join(choices))})
        return

    if kind == "json":
        _check_json(field, value, path, label, errors, warnings)
        return

    if kind == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            errors.append({"path": path, "message": _i18n_t(
                "corecfg_err_integer", "{0} 必须是整数").format(label)})
            return
        _check_range(field, float(value), label, path, errors)
        return

    if kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.append({"path": path, "message": _i18n_t(
                "corecfg_err_number", "{0} 必须是数字").format(label)})
            return
        _check_range(field, float(value), label, path, errors)
        return

    if kind == "boolean":
        if not isinstance(value, bool):
            errors.append({"path": path, "message": _i18n_t(
                "corecfg_err_boolean", "{0} 必须是 true / false").format(label)})
        return

    if kind == "tags":
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            errors.append({"path": path, "message": _i18n_t(
                "corecfg_err_tags", "{0} 必须是字符串数组").format(label)})
        return

    if kind == "timeout":
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if value <= 0:
                errors.append({"path": path, "message": _i18n_t(
                    "corecfg_err_timeout", "{0} 必须大于 0").format(label)})
            return
        if isinstance(value, list) and len(value) == 2 and all(
                isinstance(item, (int, float)) and not isinstance(item, bool) and item > 0
                for item in value):
            return
        errors.append({"path": path, "message": _i18n_t(
            "corecfg_err_timeout_shape", "{0} 必须是秒数或 [连接, 读取] 两个正数").format(label)})
        return


def _check_range(field: Dict[str, Any], value: float, label: str, path: str,
                 errors: List[Dict[str, str]]) -> None:
    minimum = field.get("min")
    maximum = field.get("max")
    if isinstance(minimum, (int, float)) and value < minimum:
        errors.append({"path": path, "message": _i18n_t(
            "corecfg_err_min", "{0} 不能小于 {1}", label, minimum)})
    if isinstance(maximum, (int, float)) and value > maximum:
        errors.append({"path": path, "message": _i18n_t(
            "corecfg_err_max", "{0} 不能大于 {1}", label, maximum)})


def _validate_fields(node: Any, fields: List[Dict[str, Any]], error_prefix: str,
                     errors: List[Dict[str, str]],
                     warnings: Optional[List[Dict[str, str]]] = None) -> None:
    if not isinstance(node, dict):
        return
    warnings = warnings if warnings is not None else []
    for field in fields:
        key = str(field.get("key") or "")
        path = ".".join(part for part in (error_prefix, key) if part)
        if key not in node:
            if field.get("required"):
                errors.append({"path": path, "message": _i18n_t(
                    "corecfg_err_required", "{0} 为必填项").format(field.get("label") or path)})
            continue
        value = node.get(key)
        kind = str(field.get("kind") or "text")
        if kind == "object":
            if not isinstance(value, dict):
                errors.append({"path": path, "message": _i18n_t(
                    "corecfg_err_object", "{0} 必须是对象").format(field.get("label") or path)})
                continue
            _validate_fields(value, field.get("fields") or [], path, errors, warnings)
        elif kind == "list":
            if not isinstance(value, list):
                errors.append({"path": path, "message": _i18n_t(
                    "corecfg_err_list", "{0} 必须是列表").format(field.get("label") or path)})
                continue
            for index, item in enumerate(value):
                item_path = f"{path}[{index}]"
                if not isinstance(item, dict):
                    errors.append({"path": item_path, "message": _i18n_t(
                        "corecfg_err_item", "列表项必须是对象")})
                    continue
                _validate_fields(item, field.get("item_fields") or [], item_path, errors, warnings)
        else:
            _check_scalar(field, value, path, errors, warnings)


def validate(data: Any) -> Dict[str, Any]:
    """Validate a whole ``config.json`` document. Returns errors + warnings."""
    errors: List[Dict[str, str]] = []
    warnings: List[Dict[str, str]] = []
    if not isinstance(data, dict):
        return {"ok": False, "errors": [{"path": "", "message": _i18n_t(
            "corecfg_err_root", "config.json 的根节点必须是对象")}],
            "warnings": warnings}

    for key in sorted(set(data) - set(TOP_LEVEL)):
        warnings.append({"path": key, "message": _i18n_t(
            "corecfg_warn_unknown", "未识别的顶层键会被原样保留：{0}", key)})

    for required in ("main_model", "summary_model"):
        if not isinstance(data.get(required), dict):
            errors.append({"path": required, "message": _i18n_t(
                "corecfg_err_required_section", "缺少必需的对象：{0}", required)})

    for section in build_schema():
        base = str(section.get("prefix") or "")
        node = _get(data, base) if base else data
        if node is _MISSING:
            continue
        _validate_fields(node, section.get("fields") or [], base, errors, warnings)

    # Legacy: ``tools`` may be a bare bool. Accept it instead of failing.
    if isinstance(data.get("tools"), bool):
        errors = [error for error in errors if not error["path"].startswith("tools.")]

    return {"ok": not errors, "errors": errors, "warnings": warnings}


def unknown_top_keys(data: Any) -> List[str]:
    if not isinstance(data, dict):
        return []
    return sorted(set(data) - set(TOP_LEVEL))
