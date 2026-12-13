"""Configuration loading for the QQ adapter plugin.

Mirrors the convention used by other Chiyuki plugins: defaults live in code,
an optional YAML file at ``plugins/config/qq_adapter/config.yaml`` overrides
them. The loader deep-merges so a user only needs to specify the keys they
care about.
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("qq_adapter")

import copy
from pathlib import Path
from typing import Any, Dict, List, Optional

from src.logger import get_logger

from .i18n import tr

log = get_logger("qq_adapter")

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_PATH = _PROJECT_ROOT / "plugins" / "config" / "qq_adapter" / "config.yaml"

# Canonical (zh-CN) templates. When the merged config still carries one of
# these, ``load_config`` swaps in the active language's translation; a user
# supplied template is always left untouched.
_DEFAULT_THINKING_TEMPLATE = _i18n_t("qq_adapter_fe0041af28", "💭 思考 {step}\n{content}")
_DEFAULT_TOOL_CALL_TEMPLATE = _i18n_t("qq_adapter_6d36af5cf1", "🔧 正在调用：{name}")

DEFAULT_CONFIG: Dict[str, Any] = {
    "connection": {
        # "forward": Chiyuki dials out to NapCat/LLOneBot (OneBot v11 client).
        # "reverse": Chiyuki listens and the bot framework connects to us.
        "mode": "forward",
        # auto | napcat | llonebot | generic
        # auto probes get_version_info after connecting and applies the right
        # field spellings (notably LLOneBot's subType / mface handling).
        "implementation": "auto",
        "url": "ws://127.0.0.1:3001",
        "access_token": "",
        "listen_host": "0.0.0.0",
        "listen_port": 6700,
        "listen_path": "/onebot/v11/ws",
        "reconnect_delay": 5.0,
        "action_timeout": 20.0,
        "heartbeat_interval": 30.0,
    },
    "bot": {
        # Empty means "learn it from the first get_login_info / event".
        "self_ids": [],
        "nickname": "千雪",
    },
    "access": {
        # Empty whitelist means "allow everyone".
        "group_whitelist": [],
        "group_blacklist": [],
        "user_whitelist": [],
        "user_blacklist": [],
        "private_enabled": True,
        "group_enabled": True,
    },
    # Allow the QQ admin(s) to drive the command system (/help, /plugins, ...)
    # from group or private chats, and let everyone else use commands that are
    # marked public (/help, /mode). ``admins`` gates the privileged commands.
    "commands": {
        "enabled": True,
        # QQ numbers allowed to run *every* command. Empty = nobody is an
        # admin; public commands still work (see ``allow_public``).
        "admins": [],
        # Leading prefix a message must start with to be treated as a command.
        "prefix": "/",
        "allow_group": True,
        "allow_private": True,
        # When true non-admins may trigger commands whose permission is
        # "public" (/help, /mode). An unknown /foo from them falls through to
        # normal chat. Set false to restore "admins only" behaviour.
        "allow_public": True,
        # When true a group command must also @ the bot; a command-shaped
        # message without the @ is ignored instead of being answered as chat.
        "require_at_in_group": False,
        # Mirror command executions into the panel decision log.
        "log_decisions": True,
    },
    "trigger": {
        # When false, private messages are ignored entirely.
        "respond_to_private": True,
        # A group message wakes the bot when the text mentions the bot (by
        # nickname or wake word) or when the sender @s the bot.
        "wake_words": ["千雪", "chiyuki"],
        # When true a group message *must* @ the bot or use a wake word.
        "require_trigger_in_group": False,
        "reply_necessity": {
            "enabled": True,
            "threshold": 80,
            "default_frequency": 1.0,
        },
        # 触发概率闸门（/probability 命令修改的就是它）。决策真正执行前再掷一次
        # 骰子：planner（决策模型）和规则评分两条路径都会被它过滤，1.0 表示不干预。
        "reply_probability": 1.0,
        # 直接对机器人说话（@ / 命中唤醒词 / 私聊）是否豁免上面的概率。
        # 默认豁免：随机沉默一条 @ 消息最容易让人觉得「机器人坏了」。
        "probability_exempt_direct": True,
        # Collect consecutive messages for this long before deciding to reply.
        "debounce_seconds": 1.5,
        "max_pending_messages": 20,
        "history_context_size": 20,
    },
    # 系统事件（OneBot notice）注入：戳一戳、禁言、撤回、入退群、管理员变动等。
    # 开启后这些事件会作为「系统消息」写入最近聊天记录，供模型在后续回复时感知。
    "notice": {
        "enabled": True,
        # 各事件类型开关，键名见下方注释，设为 false 即完全忽略该事件。
        "types": {
            "poke": True,            # 戳一戳
            "group_ban": True,       # 群禁言 / 解除禁言
            "group_recall": True,    # 群消息撤回
            "friend_recall": True,   # 私聊消息撤回
            "group_admin": True,     # 群管理员变动
            "group_increase": True,  # 群成员增加
            "group_decrease": True,  # 群成员减少
            "group_card": True,      # 群名片更新
            "group_upload": True,    # 群文件上传
            "friend_add": True,      # 好友添加
            "honor": True,           # 群荣誉变更
            "lucky_king": True,      # 红包运气王
            "offline_file": True,    # 离线文件
            # LLOneBot extensions.
            "group_dismiss": True,   # 群解散
            "essence": True,         # 精华消息变更
            "title": True,           # 群头衔变更
            "profile_like": True,    # 名片点赞
            # Reactions can be noisy in busy groups; opt-in.
            "group_msg_emoji_like": False,
        },
        # 哪些事件要主动触发一次 AI 回复；未列出的事件只注入上下文、不主动发言。
        "trigger_reply": {
            "poke": True,
        },
        # 是否跟踪机器人自身的禁言状态：被禁言时暂停在该群发言，
        # 并把「当前被禁言」写进模型上下文。
        "track_mute": True,
    },
    # LLM-based reply decision (the "planner"). When enabled it is the primary
    # gate: every eligible message - including direct @s / wake words and
    # private chats - is handed to this model, which reads the chat history plus
    # the character persona and returns a JSON verdict (whether to reply, whom
    # to @/quote, and a reply direction). It may choose to stay silent. Leave
    # the model fields empty to reuse the main model from config.json.
    "decision": {
        "enabled": False,
        "api_key": "",
        "base_url": "",
        "model": "",
        "params": {"temperature": 0.3, "max_tokens": 1024},
        "history_size": 30,
        "timeout": 30.0,
        "system_prompt": "",
        # When false the planner may still quote, but every @ target is
        # dropped. Useful when the model keeps @-ing people in busy groups.
        "allow_at": True,
        # Read-only tool catalogue appended to the planner's system prompt.
        # It lets the planner suggest "call web_search first" in ``direction``
        # without ever being able to call a tool itself (a tool-use loop would
        # break its JSON verdict). The list follows the plugins enabled in the
        # current configuration plus the chat's profile/mode.
        "tool_catalog": {
            "enabled": False,
            "source": "plugins",
            "only_enabled_plugins": True,
            "max_tools": 20,
            "max_description_chars": 60,
            "max_chars": 1000,
            "include_parameters": True,
            "priority": [],
            "exclude": [],
        },
        # Planner ``action: "wait"``: when the model thinks the conversation is
        # not finished (a sentence split across messages, somebody typing),
        # it can hold the batch for a while instead of speaking or dropping
        # the thread. A new inbound message cancels the wait immediately; when
        # the timer fires the planner is asked once more (``replan``) and may
        # wait again, start the conversation itself or stay silent.
        # Consecutive waits survive the cancellation, but are bounded by
        # ``max_rounds`` and ``max_total_seconds``; a real reply/skip,
        # /clear, /stop or ``reset_seconds`` of quiet starts a fresh streak.
        # ``enabled`` is false in code so existing deployments keep the old
        # prompt; config.yaml opts in.
        "wait": {
            "enabled": False,
            "default_seconds": 30.0,
            "min_seconds": 5.0,
            "max_seconds": 120.0,
            "max_rounds": 3,
            "max_total_seconds": 180.0,
            "reset_seconds": 300.0,
            "replan": True,
        },
    },
    "reply": {
        "split_length": 1200,
        "min_interval": 0.8,
        "quote_reply": True,
        # 消息分段：把一条回复按「空行」分成多条消息发送。
        "segmentation": {
            # 总开关。关闭后整条回复只发一条消息，
            # 仅按 split_length 做超长兜底切分。
            "enabled": True,
            # 一次回复最多拆成几条消息，超出的相邻段落会被合并。
            "max_segments": 3,
            # 显式分段标志：模型在回复里单独写一行该标志时，按标志切成多条
            # 消息，标志本身不会发送。优先级最高（不走智能分段 / 合并转发，
            # 也不受上面的 max_segments 合并）。
            "marker": {
                "enabled": True,
                "text": "[SPLIT]",
                # 安全上限：超过后剩余段落合并进最后一条（0 = 不限制）。
                "max_segments": 0,
                # 是否在 qq_context 里告诉主模型可以这样断句。
                "prompt_hint": True,
            },
            # 智能分段：交给单独的模型决定要不要分段并返回 JSON，代码解析后
            # 直接发送。未启用、未配置或调用/校验失败时自动回退到规则分段。
            "smart": {
                "enabled": False,
                # 三者留空则复用 config.json 的主模型；填全则使用独立模型。
                "api_key": "",
                "base_url": "",
                "model": "",
                "params": {"temperature": 0.3, "max_tokens": 1024},
                "timeout": 30.0,
                # 自定义系统提示词；留空使用内置提示词。
                "system_prompt": "",
                # 回复短于该长度时跳过智能分段，直接用规则分段（0 = 不跳过）。
                "min_length": 0,
            },
        },
        # 主模型内联 @ / 引用指令：正文里写
        #   <mention qq="123"/>  → 在这里 @ 那个人（可多次、任意位置）
        #   <quote qq="123"/>    → 引用那个人最近一条消息
        #   <quote id="456"/>    → 引用指定消息 id
        # 一旦出现就替换 planner 给出的 @ / 引用目标；标签本身不会发送。
        "inline_directives": {
            "enabled": True,
            "allow_mention": True,
            "allow_quote": True,
            # @全体成员 风险高，默认关闭（需要时改 true）。
            "allow_at_all": False,
            # 是否在 qq_context 提示词里告诉主模型这套语法；
            # 关闭后仍会解析模型自己写出的标签（例如人设提示词里教过）。
            "prompt_hint": True,
        },
        # 长回复自动折叠为「合并转发」消息：回复的纯文本字符数超过 threshold
        # 时，不再拆成多条普通消息（避免刷屏），而是整体打包成一条合并转发。
        # 思路参考 AstrBot 的 platform_settings.forward_threshold：只折叠、不切割；
        # 这里额外支持按 node_max_length 把一个超长回复拆成多个「转发节点」，
        # 观感更像一条聊天记录。目前仅 QQ（OneBot v11 / NapCat / Lagrange）支持。
        "forward": {
            # 总开关。关闭后仍按 segmentation / split_length 的老逻辑发送。
            "enabled": True,
            # 触发阈值（纯文本字符数）。回复超过该长度就折叠成转发消息；
            # 设为 0 等同于关闭折叠。默认 1500，与 AstrBot 一致。
            "threshold": 1500,
            # 单个转发节点的最大字符数：超长回复会按此拆成多个节点。
            # 设为 0 表示整个回复塞进一个节点。
            "node_max_length": 800,
            # 转发节点显示的昵称，留空则用上面 bot.nickname。
            "nickname": "",
        },
    },
    # 引用消息 / 合并转发解析：收到含 reply 段的消息时，用 get_msg 拉取被引用
    # 消息；直接收到「合并转发（聊天记录）」时，用 get_forward_msg 展开。两者的
    # 图片、文件与嵌套转发内容都会一并注入模型上下文。
    "quoted_message": {
        "enabled": True,
        # 组件 / 合并转发递归深度与抓取上限（防止恶意的深链/循环转发）。
        # max_forward_depth 是「聊天记录套聊天记录」的最大层数，超过即不再加载。
        "max_component_depth": 4,
        "max_forward_depth": 5,
        "max_forward_fetch": 16,
        # 单条消息（含合并转发内容）最多注入的图片 / 文件数量与文本长度。
        # 超出的图片不再送入视觉模型；默认各 5 个。
        "max_images": 5,
        "max_files": 5,
        "max_text_chars": 2000,
        # 合并转发（聊天记录）里的图片 / 表情包最多本地化缓存多少张。
        # 这些本地副本供 QQ 面板显示用；QQ 的图片链接带 rkey，过期后
        # 聊天记录里的图片就会变成空白，所以入站时会异步各存一份。
        # 0 表示不限制。
        "max_forward_media": 40,
        # 是否把仅带 file id 的图片解析成可访问 URL（get_image 等）
        "resolve_images": True,
        # 是否下载引用文件到本地，方便模型用文件工具读取
        "download_files": True,
        # 单文件下载大小上限（字节），0 表示不限制
        "max_file_size": 20971520,
    },
    # 静默模式（/mute）：让机器人在某个聊天里完全不说话，第二次 /mute 恢复。
    # 静默期间消息照常记录下来，恢复时可以自动召回给模型，避免它对这段空白
    # 一无所知。
    "silent": {
        # 恢复时是否把静默期间的消息注入会话上下文（/mute 的「自动召回」）。
        "recall_enabled": True,
        # 注入消息的角色：system（以系统提示形式插入）| user（当作一条用户消息）
        "recall_role": "system",
        # 静默期间最多缓存多少条消息（超出后丢弃最旧的）。
        "max_recall_messages": 100,
        # 召回正文的字符上限（超出后只保留最新的部分，并在开头注明省略条数）。
        "max_recall_chars": 4000,
    },
    # 每个 QQ 会话（群 / 私聊）的工作区目录。
    # 默认 per_chat：workspace.root 下每个会话一个独立目录
    # （group_<群号> / private_<QQ号>），彼此看不到对方的文件。context_compactor
    # 的工作区摘要按工作区路径缓存，所以各会话的摘要天然互不影响；只有用
    # /workspace use 把两个会话指到同一个目录时，它们才会共享摘要。
    "workspace": {
        # per_chat = 每个会话一个目录（推荐）；shared = 全部会话共用 shared_root
        "mode": "per_chat",
        # per_chat 模式的根目录。留空 = data/plugin_data/qq_adapter/workspaces
        "root": "",
        # shared 模式使用的目录。留空 = 项目根目录（旧行为）
        "shared_root": "",
        # 是否允许 /workspace use 指向 root 之外的目录
        "allow_custom": True,
        # 目录不存在时是否自动创建；关闭后需要自己 mkdir
        "create": True,
    },
    # 通过 OneBot 接口查询真实运行状态（get_status / get_version_info）。
    # 供 /status（system_status 插件）与 QQ 面板状态显示使用；查询在后台线程
    # 进行并缓存，绝不会阻塞收消息 / 发消息。
    "status": {
        # 是否调用 OneBot API 查询在线状态与实现版本。关闭后只报告连接层状态。
        "enabled": True,
        # 单次 OneBot 查询的超时（秒）；超时只影响状态栏，不影响聊天。
        "timeout": 3,
        # 缓存时间（秒）：同一时间段内的多次查询复用结果，避免刷面板时反复请求。
        "cache_seconds": 30,
    },
    "persona": {
        # How nicknames are rendered when injecting context: nickname | card | qq
        "name_style": "card",
    },
    # @ 提及渲染：把消息里的 @QQ号 转换成可读文本，方便模型分辨谁被点名。
    "mentions": {
        # 总开关。关闭后 @ 仍退化为 @QQ号（旧行为）。
        "enabled": True,
        # 名称缺失时是否调用 get_group_member_info 查询被@者的群名片 / 昵称。
        "fetch_names": True,
        # QQ号 -> 人格ID 映射。命中时渲染为 @名称/人格ID(QQ号)；
        # 未命中则渲染为 @名称(QQ号)。键值都写字符串即可。
        "member_personas": {},
        # 名称取用顺序：card（群名片优先）| nickname（昵称优先）。
        "name_style": "card",
    },
    "tools": {
        "enabled": True,
    },
    # 出站图片 / 文件如何交给 OneBot 实现端。
    # 本地文件路径（file://）只有在机器人与千雪同一文件系统时才有效；
    # 连接远程 NapCat / SnowLuma 时会在对方机器上解析路径并报 ENOENT。
    "media": {
        # auto   - 机器人本机用 file://，远程自动转 base64://（默认）
        # path   - 始终用 file:// 绝对路径（机器人与千雪同机）
        # base64 - 始终内联 base64（兼容远程实现）
        "mode": "auto",
        # 单个文件转 base64 的大小上限（MiB），0 表示不限制。
        "max_base64_mb": 0,
    },
    # 中间过程消息（对齐 WebUI 的思考面板与工具调用提示）。
    # 默认关闭：只发送最终回复。两项开关彼此独立。
    "intermediate": {
        # 是否发送模型在调用工具前/后产生的中间回复文本（对齐 WebUI 流式正文）
        "show_intermediate_reply": False,
        # 是否把模型的思考/过程摘要作为消息发送到 QQ（对齐 WebUI 思考面板）
        "show_thinking": False,
        # 思考消息模板，可用占位符 {step}（步骤序号）与 {content}（思考内容）
        "thinking_template": _DEFAULT_THINKING_TEMPLATE,
        # 是否在调用工具时发送提示（显示正在调用的工具名，对齐 WebUI 工具卡片）
        "show_tool_calls": False,
        # 工具调用提示模板，可用占位符 {name}（工具名）与 {arguments}（参数）
        "tool_call_template": _DEFAULT_TOOL_CALL_TEMPLATE,
    },
    # WebUI（QQ 控制台）面板相关设置。
    "panel": {
        # 是否在会话列表中显示群 / 用户头像（经后端代理，带磁盘缓存）。
        "avatars": True,
        # 自定义头像地址模板。留空则使用 QQ 官方 qlogo CDN。
        # 可用占位符：{kind}（group/user）、{id}、{size}。
        "avatar_url_template": "",
    },
    "debug": {
        "log_events": False,
    },
}


def deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    """Recursively merge ``override`` into a copy of ``base``."""
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def load_config(path: Optional[Path] = None) -> Dict[str, Any]:
    """Load the adapter config, merged over the in-code defaults."""
    cfg_path = Path(path) if path else _CONFIG_PATH
    user_cfg: Dict[str, Any] = {}
    if cfg_path.exists():
        try:
            import yaml
            with open(cfg_path, "r", encoding="utf-8") as fh:
                user_cfg = yaml.safe_load(fh) or {}
        except Exception as exc:  # pragma: no cover - config is best effort
            log.error(_i18n_t("qq_adapter_3e6c7bdd6b", "读取配置失败 {0}: {1}", (cfg_path), (exc)))
            user_cfg = {}
    if not isinstance(user_cfg, dict):
        user_cfg = {}
    config = deep_merge(DEFAULT_CONFIG, user_cfg)

    # Intermediate-message templates: localise the built-in defaults without
    # ever overriding a template the user actually wrote.
    intermediate = config.setdefault("intermediate", {})
    thinking = str(intermediate.get("thinking_template") or "").strip()
    if not thinking or thinking == _DEFAULT_THINKING_TEMPLATE:
        intermediate["thinking_template"] = tr(
            "qq_thinking_template", _DEFAULT_THINKING_TEMPLATE)
    tool_call = str(intermediate.get("tool_call_template") or "").strip()
    if not tool_call or tool_call == _DEFAULT_TOOL_CALL_TEMPLATE:
        intermediate["tool_call_template"] = tr(
            "qq_tool_call_template", _DEFAULT_TOOL_CALL_TEMPLATE)
    return config


def as_list(value: Any) -> List[str]:
    """Normalise a config value into a list of stripped strings."""
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    result: List[str] = []
    for item in value:
        if item is None:
            continue
        text = str(item).strip()
        if text:
            result.append(text)
    return result
