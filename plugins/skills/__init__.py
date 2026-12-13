"""技能（Skill）插件：Markdown 操作手册 + 草稿/发布工作流。

参考 miyu-agent 的 skill 系统，用纯插件方式实现：

- ``SKILL.md`` + YAML frontmatter（name / description / allowed-tools）；
- 用户技能目录 + 可配置的只读内置技能目录（同名遮蔽）；
- 草稿 -> 预览 -> 发布（原子、拒绝覆盖）的工作流；
- 工具：``load_skill`` / ``manage_skill`` / ``list_skills`` /
  ``install_skill`` / ``uninstall_skill`` / ``set_skill_enabled``；
- 安装：URL（raw SKILL.md / zip / tar.gz）、Git 仓库、本地目录或压缩包，
  带大小/主机白名单/防 zip-slip 校验与安装溯源；
- 系统提示注入已启用技能清单，模型按需 load_skill；
- 自带独立管理页面（默认 http://127.0.0.1:8094）。
"""
from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t("skills")

import json
from typing import Any, Dict, List, Optional

from src.plugin import Plugin, PluginContext
from src.tools import ToolDef
from src.commands import Command

from src.logger import get_logger

log = get_logger("skills")


class SkillsPlugin(Plugin):
    name = "skills"
    description = _i18n_t("skills_1e1eb94e66", "技能系统：SKILL.md 操作手册 + 草稿/发布 + load_skill 工具 + 管理页")
    help_icon = "🧩"
    help_title = _i18n_t("skills_53da139b6a", "技能")

    def __init__(self):
        self._config: Dict[str, Any] = {}
        self._manager = None
        self._server_thread = None
        self._runtime_owner = None

    # ------------------------------------------------------------------ setup

    def on_load(self, ctx: PluginContext):
        ctx.add_cli_argument(
            '--no-skills', action='store_true',
            help='Disable the skills plugin for this run',
        )
        ctx.add_cli_argument(
            '--skills-host', type=str, default=None,
            help='Skills admin page bind host (overrides config server.host)',
        )
        ctx.add_cli_argument(
            '--skills-port', type=int, default=None,
            help='Skills admin page port (overrides config server.port, default 8094)',
        )
        ctx.add_cli_argument(
            '--skills-token', type=str, default=None,
            help='Skills admin page access token (overrides config server.token)',
        )
        ctx.hook_manager.on('app:startup', self._on_startup, owner=self)
        ctx.hook_manager.on('app:shutdown', self._on_shutdown, owner=self)
        self._register_command(ctx)
        self._register_tools(ctx)
        log.info("Skills plugin loaded")

    def _on_startup(self, **kwargs):
        args = kwargs.get('args')
        if getattr(args, 'no_skills', False):
            log.warning("Skills disabled via --no-skills")
            return
        self._start(kwargs)

    def _on_shutdown(self, **kwargs):
        pass

    def on_config_reload(self, ctx: PluginContext):
        self._start({})

    def _start(self, kwargs: dict) -> None:
        from .config import load_config, resolve_paths
        from .manager import SkillManager

        # Remember --skills-host/--skills-port/--skills-token so a config
        # hot-reload keeps honouring the command line.
        cli_args = kwargs.get("args")
        if cli_args is not None:
            self._cli_args = cli_args

        config = load_config()
        self._config = config
        if not config.get("enabled", True):
            log.warning("Skills disabled in config")
            return
        paths = resolve_paths(config)
        self._manager = SkillManager(paths, config)

        runtime_owner = object()
        self._runtime_owner = runtime_owner
        hook_manager = kwargs.get("hook_manager")
        if hook_manager is not None:
            hook_manager.on('message:system_injections', self._system_injection,
                            owner=runtime_owner)

        self._start_server()
        stats = self._manager.stats()
        log.info(f"Skills ready (total: {stats['total']}, drafts: {stats['drafts']})")

    def on_unload(self, ctx: PluginContext):
        pass

    # ---------------------------------------------------------------- hooks

    def _system_injection(self) -> Optional[str]:
        manager = self._manager
        cfg = self._config.get("system_injection", {}) or {}
        if manager is None or not cfg.get("enabled", True):
            return None
        skills = [s for s in manager.list_skills(enabled_only=True) if s.get("valid", True)]
        if not skills:
            return None
        max_skills = int(cfg.get("max_skills", 30) or 0)
        if max_skills:
            skills = skills[:max_skills]
        lines = [str(cfg.get("text") or "").strip(), "", _i18n_t("skills_f8969adddc", "可用技能：")]
        for skill in skills:
            lines.append(f"- {skill['name']}: {skill.get('description') or '（无描述）'}")
        return "\n".join(lines).strip()

    # -------------------------------------------------------------- command

    def _register_command(self, ctx: PluginContext) -> None:
        def usage() -> str:
            from src.command_help import usage_for_owner

            return usage_for_owner(
                ctx, "skills",
                _i18n_t("skills_19812e7feb", "用法: /skills [list|show <id>|enable/disable <id>|"
                "install <source>|remove <id>|drafts|publish <id>|prune|stats]"))

        def skills_command(args):
            manager = self._manager
            sub = (args[0] if args else "").lower()
            if not sub or sub in ("help", "帮助", "?", "-h", "--help"):
                return usage()
            if manager is None:
                return _i18n_t("skills_fc34ffbbb5", "技能系统未启用。")
            rest = args[1:]
            if sub in ("list", "ls"):
                skills = manager.list_skills()
                if not skills:
                    return _i18n_t("skills_58b9958c1c", "还没有任何技能。")
                return "\n".join(
                    f"[{'x' if s['enabled'] else ' '}] {s['id']} — {s.get('description') or ''} "
                    f"({s['source']})"
                    for s in skills)
            if sub in ("show", "load"):
                if not rest:
                    return usage()
                result = manager.load(rest[0])
                if not result.get("success"):
                    return result.get("error", _i18n_t("skills_f6b7a41e56", "加载失败"))
                return (f"# {result['name']}\n{result['description']}\n\n"
                        f"{result['content']}")
            if sub in ("enable", "disable"):
                if not rest:
                    return usage()
                result = manager.set_enabled(rest[0], sub == "enable")
                return _i18n_t("skills_3676ee9a33", "已切换。") if result.get("success") else result.get("error", _i18n_t("skills_3e3c8068bb", "失败"))
            if sub in ("install",):
                if not rest:
                    return usage()
                source = rest[0]
                options: Dict[str, Any] = {}
                if len(rest) > 1:
                    options["skill_id"] = rest[1]
                if len(rest) > 2:
                    options["kind"] = rest[2]
                result = manager.install(source, **options)
                if not result.get("success"):
                    return result.get("error", _i18n_t("skills_31d1bb9bf9", "安装失败"))
                items = result.get("installed") or []
                names = ", ".join(i.get("id", "?") for i in items)
                suffix = _i18n_t("skills_b174db22d2", "（草稿）") if any(i.get("draft") for i in items) else ""
                warn = ("；" + "；".join(result.get("warnings") or [])) if result.get("warnings") else ""
                return _i18n_t("skills_a2585bfa6c", "已安装: {0}{1}{2}", (names), (suffix), (warn))
            if sub in ("remove", "rm", "delete"):
                if not rest:
                    return usage()
                result = manager.remove(rest[0])
                return _i18n_t("skills_d415ff1777", "已删除。") if result.get("success") else result.get("error", _i18n_t("skills_3e3c8068bb", "失败"))
            if sub in ("drafts", "draft"):
                drafts = manager.list_drafts()
                if not drafts:
                    return _i18n_t("skills_a032cc9954", "没有草稿。")
                return "\n".join(f"- {d['id']} — {d.get('description') or ''}" for d in drafts)
            if sub in ("publish",):
                if not rest:
                    return usage()
                result = manager.publish_draft(rest[0])
                return _i18n_t("skills_1cd5062cde", "已发布。") if result.get("success") else result.get("error", _i18n_t("skills_3e3c8068bb", "失败"))
            if sub in ("prune",):
                return _i18n_t("skills_1a4f57d64c", "已清理 {0} 个过期草稿。", (manager.prune_drafts().get('removed', 0)))
            if sub in ("stats", "status"):
                s = manager.stats()
                return (_i18n_t("skills_ae72e49313", "技能：{0} 个（用户 {1} / 内置 {2}），禁用 {3}，草稿 {4}，安装 {5}。", (s['total']), (s['user']), (s['builtin']), (s['disabled']), (s['drafts']), (s.get('installed', 0))))
            return usage()

        ctx.command_registry.register(Command(
            name="skills",
            description=_i18n_t("skills_5a96f99c21", "技能管理"),
            handler=skills_command,
            aliases=["skill"],
            subcommands=[
                ("", _i18n_t("skills_a1b689f72a", "列出全部技能（默认）")),
                ("list", _i18n_t("skills_8bf3cbb888", "列出全部技能")),
                ("show <id>", _i18n_t("skills_fa8552867c", "查看技能内容")),
                ("enable <id>", _i18n_t("skills_16c6fc3d77", "启用技能")),
                ("disable <id>", _i18n_t("skills_2b0437cddb", "禁用技能")),
                ("install <source> [id] [kind]", _i18n_t("skills_68eff5e56f", "从 URL/压缩包/Git/本地目录安装技能")),
                ("remove <id>", _i18n_t("skills_f319a946b4", "删除用户技能")),
                ("drafts", _i18n_t("skills_fabee94b3b", "列出草稿")),
                ("publish <id>", _i18n_t("skills_9117288325", "发布草稿")),
                ("prune", _i18n_t("skills_91987a5153", "清理过期草稿")),
                ("stats", _i18n_t("skills_229d419645", "查看统计")),
            ],
            examples=["/skills show git-rebase", "/skills disable tts"],
        ), owner=self)

    # ---------------------------------------------------------------- tools

    def _register_tools(self, ctx: PluginContext) -> None:
        def dumps(obj: Any) -> str:
            return json.dumps(obj, ensure_ascii=False)

        def load_skill(name: str) -> str:
            manager = self._manager
            if manager is None:
                return dumps({"success": False, "error": _i18n_t("skills_ed6ed05875", "技能系统未启用")})
            return dumps(manager.load(name))

        def list_skills() -> str:
            manager = self._manager
            if manager is None:
                return dumps({"success": False, "error": _i18n_t("skills_ed6ed05875", "技能系统未启用")})
            return dumps({"success": True, "skills": manager.list_skills()})

        def manage_skill(action: str, name: str = "", description: str = "",
                         content: str = "", file: str = "SKILL.md",
                         source: str = "", kind: str = "auto",
                         subdir: str = "", overwrite: bool = False,
                         draft: bool = False) -> str:
            manager = self._manager
            if manager is None:
                return dumps({"success": False, "error": _i18n_t("skills_ed6ed05875", "技能系统未启用")})
            act = (action or "").strip().lower()
            try:
                if act == "list":
                    return dumps({"success": True, "skills": manager.list_skills()})
                if act == "list_drafts":
                    return dumps({"success": True, "drafts": manager.list_drafts()})
                if act == "create":
                    return dumps(manager.create_draft(name, description, content))
                if act == "update":
                    return dumps(manager.update_draft(name))
                if act == "edit":
                    return dumps(manager.edit_draft(name, content, file=file))
                if act == "publish":
                    return dumps(manager.publish_draft(name))
                if act == "show":
                    return dumps(manager.load(name))
                if act == "enable" or act == "disable":
                    return dumps(manager.set_enabled(name, act == "enable"))
                if act == "install":
                    return dumps(manager.install(
                        source, kind=kind, skill_id=name, subdir=subdir,
                        overwrite=overwrite, draft=draft))
                if act == "delete":
                    # 先尝试删草稿，再删已发布用户技能
                    result = manager.delete_draft(name)
                    if result.get("success"):
                        return dumps(result)
                    return dumps(manager.remove(name))
                if act == "prune":
                    return dumps(manager.prune_drafts())
                return dumps({"success": False, "error": _i18n_t("skills_a19044515a", "未知 action: {0}", (action))})
            except Exception as exc:
                return dumps({"success": False, "error": str(exc)})

        def install_skill(source: str, name: str = "", kind: str = "auto",
                          subdir: str = "", overwrite: bool = False,
                          enable: bool = True, draft: bool = False) -> str:
            manager = self._manager
            if manager is None:
                return dumps({"success": False, "error": _i18n_t("skills_ed6ed05875", "技能系统未启用")})
            try:
                return dumps(manager.install(
                    source, kind=kind, skill_id=name, subdir=subdir,
                    overwrite=overwrite, enable=enable, draft=draft))
            except Exception as exc:
                return dumps({"success": False, "error": str(exc)})

        def uninstall_skill(name: str, backup: bool = True) -> str:
            manager = self._manager
            if manager is None:
                return dumps({"success": False, "error": _i18n_t("skills_ed6ed05875", "技能系统未启用")})
            try:
                return dumps(manager.uninstall(name, backup=backup))
            except Exception as exc:
                return dumps({"success": False, "error": str(exc)})

        def set_skill_enabled(name: str, enabled: bool = True) -> str:
            manager = self._manager
            if manager is None:
                return dumps({"success": False, "error": _i18n_t("skills_ed6ed05875", "技能系统未启用")})
            try:
                return dumps(manager.set_enabled(name, bool(enabled)))
            except Exception as exc:
                return dumps({"success": False, "error": str(exc)})

        tools = [
            ToolDef(
                name="load_skill",
                description=(
                    _i18n_t("skills_52af7e4f35", "载入一个技能（Skill）的完整 Markdown 操作手册。当用户请求与某个技能描述"
                    "匹配时，先调用本工具获取步骤，再严格按手册执行。返回内容中的 resources "
                    "列出该技能目录下的附属文件。")
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": _i18n_t("skills_546a9fa7df", "技能 id 或 name")},
                    },
                    "required": ["name"],
                },
                handler=load_skill,
            ),
            ToolDef(
                name="list_skills",
                description=_i18n_t("skills_f28a6ecbaf", "列出当前可用的技能（含描述与启用状态）。"),
                parameters={"type": "object", "properties": {}, "required": []},
                handler=list_skills,
            ),
            ToolDef(
                name="manage_skill",
                description=(
                    _i18n_t("skills_0a5f7226ae", "创建、编辑、发布或管理技能（Skill）。工作流：create 生成草稿 -> edit 修改 "
                    "-> publish 发布；update 从已有技能复制草稿；show 查看正文；"
                    "enable/disable 开关；install 等价于 install_skill；"
                    "list/list_drafts 查看；delete 删除草稿或用户技能；prune 清理过期草稿。")
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["list", "list_drafts", "create", "update",
                                     "edit", "publish", "show", "enable", "disable",
                                     "install", "delete", "prune"],
                            "description": _i18n_t("skills_a1b765a67c", "要执行的操作"),
                        },
                        "name": {"type": "string", "description": _i18n_t("skills_f66b1e7d3f", "技能 id（必填，除 list/prune/install 外）")},
                        "description": {"type": "string", "description": _i18n_t("skills_975267f554", "创建时的技能描述")},
                        "content": {"type": "string", "description": _i18n_t("skills_256bc7c8a8", "create/edit 时写入的正文")},
                        "file": {"type": "string", "description": _i18n_t("skills_55487c26db", "edit 时的相对文件名，默认 SKILL.md")},
                        "source": {"type": "string", "description": _i18n_t("skills_56c638a0f9", "install 时的来源（URL/压缩包/Git/本地路径）")},
                        "kind": {"type": "string", "description": _i18n_t("skills_5fafc6323c", "install 时的来源类型：auto/git/url/zip/tar/dir/md")},
                        "subdir": {"type": "string", "description": _i18n_t("skills_a95d9ec09a", "在来源目录中定位技能的子目录")},
                        "overwrite": {"type": "boolean", "description": _i18n_t("skills_a8eea40b11", "是否覆盖同名技能（先归档）")},
                        "draft": {"type": "boolean", "description": _i18n_t("skills_ed60141af8", "install 时只落草稿，不直接发布")},
                    },
                    "required": ["action"],
                },
                handler=manage_skill,
            ),
            ToolDef(
                name="install_skill",
                description=(
                    _i18n_t("skills_d251cd64b4", "安装一个现成的技能包。来源可以是：raw SKILL.md 的 URL、.zip / .tar.gz 链接、"
                    "Git 仓库地址、本机目录或本地压缩包。会校验路径与大小、自动把 frontmatter 的 "
                    "name 改成目录名，安装后技能立即出现在可用技能列表。若来源含多个技能，默认全部"
                    "安装；用 name 指定其中一个。默认拒绝覆盖同名技能（overwrite=true 会先归档）。")
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "source": {"type": "string", "description": _i18n_t("skills_bbf5594fdd", "技能来源：URL / Git 地址 / 本地路径")},
                        "name": {"type": "string", "description": _i18n_t("skills_359a3479d8", "只安装这个 id 的技能（可选）")},
                        "kind": {
                            "type": "string",
                            "enum": ["auto", "url", "git", "zip", "tar", "dir", "md"],
                            "description": _i18n_t("skills_6977817fd7", "来源类型，默认 auto 自动判断"),
                        },
                        "subdir": {"type": "string", "description": _i18n_t("skills_428b450996", "来源目录内的技能子目录（可选）")},
                        "overwrite": {"type": "boolean", "description": _i18n_t("skills_eb46dc5210", "覆盖同名技能，默认 false")},
                        "enable": {"type": "boolean", "description": _i18n_t("skills_7c93689f32", "安装后是否启用，默认 true")},
                        "draft": {"type": "boolean", "description": _i18n_t("skills_1a8962cde4", "只落草稿，需再 publish")},
                    },
                    "required": ["source"],
                },
                handler=install_skill,
            ),
            ToolDef(
                name="uninstall_skill",
                description=(
                    _i18n_t("skills_d73768b188", "卸载一个用户技能。默认先备份到 state/skill-archive/，"
                    "backup=false 时直接删除；内置技能不能卸载。")
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": _i18n_t("skills_546a9fa7df", "技能 id 或 name")},
                        "backup": {"type": "boolean", "description": _i18n_t("skills_2e582b3c49", "是否先归档，默认 true")},
                    },
                    "required": ["name"],
                },
                handler=uninstall_skill,
            ),
            ToolDef(
                name="set_skill_enabled",
                description=_i18n_t("skills_77bc4978e9", "启用或禁用一个用户技能，等价于写 .disabled 标记。"),
                parameters={
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": _i18n_t("skills_546a9fa7df", "技能 id 或 name")},
                        "enabled": {"type": "boolean", "description": _i18n_t("skills_d496942a23", "true 启用 / false 禁用")},
                    },
                    "required": ["name", "enabled"],
                },
                handler=set_skill_enabled,
            ),
        ]
        for tool in tools:
            ctx.tool_registry.register(tool, owner=self)

    # --------------------------------------------------------------- server

    def _start_server(self) -> None:
        server_cfg = self._config.get("server", {}) or {}
        if not server_cfg.get("enabled", True):
            return
        if self._server_thread is not None and self._server_thread.is_alive():
            return
        try:
            from .server import start_server
        except Exception as exc:
            log.error(_i18n_t("skills_f61f16c42d", "管理服务不可用: {0}", (exc)))
            return
        cli = getattr(self, "_cli_args", None)
        host = str(getattr(cli, "skills_host", None) or server_cfg.get("host", "127.0.0.1"))
        port = int(getattr(cli, "skills_port", None) or server_cfg.get("port", 8094) or 8094)
        token = str(getattr(cli, "skills_token", None) or server_cfg.get("token") or "")
        self._server_thread = start_server(lambda: (self._manager, self._config),
                                           host, port, token)
