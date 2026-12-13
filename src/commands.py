from __future__ import annotations
from src.i18n import make_t as _i18n_make_t
_i18n_t = _i18n_make_t(None)
from dataclasses import dataclass, field
from typing import Any, Callable, List, Optional, Dict, Set, Tuple, Union

from .ownership import CURRENT_OWNER
from . import permissions, session_context
from .logger import get_logger

log = get_logger("commands")


CommandHandler = Callable[[List[str]], str]

# A command can announce itself *before* its handler runs. Frontends send/print
# this text first, so a slow command (image generation, shell, MCP calls) gives
# the user immediate feedback instead of a silent wait.
#
# It is either a fixed string or a callable receiving the parsed arguments -
# the callable form lets a command stay quiet when the invocation is invalid
# (`/image` with no prompt) and would only produce a usage error anyway.
PendingNotice = Union[str, Callable[[List[str]], Optional[str]]]

# Meta commands that must always be reachable (they are what lists the rest or
# lets the user get back to full access), even when the active profile/mode
# excludes their owning plugin.
_ALWAYS_ALLOWED = frozenset({"help", "mode"})


def _owner_available(owner: Any) -> bool:
    """Whether a command's owning plugin is currently usable.

    Local plugins have no ``available`` attribute (always True); remote proxies
    expose one tied to their host connection.
    """
    if owner is None:
        return True
    available = getattr(owner, "available", None)
    return True if available is None else bool(available)


def _owner_label(owner: Any) -> str:
    """Human-readable owner name for collision warnings."""
    if owner is None:
        return _i18n_t("commands_3db61010d8", "内置命令")
    return str(getattr(owner, "name", "") or type(owner).__name__)


# Status codes returned by :meth:`CommandRegistry.resolve` and
# :meth:`CommandRegistry.execute_detailed`. Frontends need to tell four very
# different situations apart, because they deserve four different replies:
#
# * ``COMMAND_UNKNOWN``  - nothing is registered under that name (a typo, or a
#   plugin that is not installed at all);
# * ``COMMAND_DENIED``   - the command exists, but the caller's role is not
#   privileged enough (a stranger asking for an admin-only command);
# * ``COMMAND_DISABLED`` - the command *is* registered, but the active profile
#   excludes the plugin that owns it, so it exists and still can't run;
# * ``COMMAND_OK``       - the handler ran (it may still have produced no
#   output, which is not an error).
COMMAND_OK = "ok"
COMMAND_UNKNOWN = "unknown"
COMMAND_DENIED = "denied"
COMMAND_DISABLED = "disabled"


@dataclass(frozen=True)
class CommandLine:
    """A parsed ``/command`` line: the name plus everything after it."""

    name: str
    args: List[str]
    raw: str = ""


def parse_command(raw: str, prefix: str = "/") -> Optional[CommandLine]:
    """Split a raw input line into a command name and its arguments.

    Only the first whitespace-delimited token is the command name; the rest is
    always argument data. This is what keeps a command such as::

        /img masterpiece, best quality, 1girl, ...

    from being reported back as a single "unknown command" that swallows the
    whole prompt. Newlines count as ordinary separators too, so a multi-line
    prompt pasted after a command never leaks into the name.

    Returns ``None`` when ``raw`` holds no command at all (empty input, or a
    bare prefix such as ``"/"``).
    """
    if not raw:
        return None
    text = raw.strip()
    if prefix and text.startswith(prefix):
        text = text[len(prefix):].lstrip()
    parts = text.split()
    if not parts:
        return None
    return CommandLine(name=parts[0], args=parts[1:], raw=text)


@dataclass
class Command:
    name: str
    description: str
    handler: CommandHandler
    aliases: List[str] = field(default_factory=list)
    # Optional "this will take a while" notice, emitted by frontends before the
    # handler starts. See :data:`PendingNotice`.
    pending_notice: Optional[PendingNotice] = None
    # --- help metadata (see ``src.command_help``) -------------------------
    # Free-form arguments shown after the name in the usage card, e.g.
    # ``"<QQ号> [silent|cold] [分钟]"``. Only used when ``subcommands`` is empty.
    usage: str = ""
    # ``(syntax, description)`` pairs; ``syntax`` is what follows the command
    # name (``""`` for the bare command). This is what ``/<cmd> help`` prints.
    subcommands: List[Tuple[str, str]] = field(default_factory=list)
    examples: List[str] = field(default_factory=list)
    # Extra prose printed under 说明: caveats, defaults, what a mode means.
    note: str = ""
    # Minimum role allowed to see/run this command (see ``src.permissions``):
    # ``"public"`` or ``"admin"``. Defaults to ``admin`` so a plugin command is
    # privileged unless it explicitly opts in to public access.
    permission: str = "admin"


class CommandRegistry:
    def __init__(self):
        self._commands: Dict[str, Command] = {}
        self._owners: Dict[str, Any] = {}

    def register(self, cmd: Command, owner: Optional[Any] = None):
        if owner is None:
            owner = CURRENT_OWNER.get()
        # If a command with the same name is already registered, drop it first so
        # its stale aliases don't linger in the table. Otherwise the old command
        # stays reachable through its leftover aliases, and list_all() would
        # report two entries that share the same name (e.g. a duplicated /help).
        existing = self._commands.get(cmd.name)
        if existing is not None and existing is not cmd:
            self._warn_collision(cmd.name, existing, owner, kind=_i18n_t("commands_0a77b99236", "命令名"))
            self.unregister(existing.name)
        self._commands[cmd.name] = cmd
        self._owners[cmd.name] = owner
        for alias in cmd.aliases:
            # An alias lives in the same flat table as primary names, so a
            # second plugin claiming it silently repoints the word at itself.
            self._warn_collision(alias, self._commands.get(alias), owner, kind=_i18n_t("commands_ec537c546d", "别名"))
            self._commands[alias] = cmd

    def _warn_collision(self, word: str, existing: Optional[Command],
                        owner: Optional[Any], kind: str = _i18n_t("commands_0a77b99236", "命令名")) -> None:
        """Log when ``word`` is taken by *another* owner's command.

        Last registration still wins — that is what a plugin reload needs — but
        across plugins the overwrite used to be invisible: ``/silent`` ran
        ``silent_treatment``'s ``/cold`` until the QQ adapter registered a
        same-named command, and the only symptom was the wrong feature
        answering. Re-registering under the same owner stays quiet.
        """
        if existing is None:
            return
        taken_owner = self._owners.get(existing.name)
        if taken_owner is owner:
            return
        log.warning(
            _i18n_t("commands_b5caef2ca0", "%s冲突：/%s 已被 %s 的 /%s 占用，本次由 %s 覆盖"),
            kind, word, _owner_label(taken_owner), existing.name,
            _owner_label(owner),
        )

    def unregister(self, name: str) -> None:
        cmd = self._commands.get(name)
        if cmd is None:
            return
        if cmd.name != name:
            # ``name`` is somebody's alias, not a primary name: drop just that
            # word instead of tearing down the command that owns it.
            self._commands.pop(name, None)
            return
        self._commands.pop(cmd.name, None)
        for alias in cmd.aliases:
            # The alias may have been claimed by another command in the
            # meantime; only drop it while it still points back at this one,
            # otherwise unloading a plugin would silently delete a live alias.
            if self._commands.get(alias) is cmd:
                self._commands.pop(alias, None)
        self._owners.pop(cmd.name, None)

    def unregister_owner(self, owner: Any) -> None:
        if owner is None:
            return
        for name, registered_owner in list(self._owners.items()):
            if registered_owner is owner:
                cmd = self._commands.get(name)
                if cmd is not None and cmd.name == name:
                    self._commands.pop(cmd.name, None)
                    for alias in cmd.aliases:
                        if self._commands.get(alias) is cmd:
                            self._commands.pop(alias, None)
                self._owners.pop(name, None)

    def _allowed(self, cmd: Optional[Command]) -> bool:
        """Whether ``cmd`` may be listed/run under the active profile.

        A command whose owning plugin is currently unavailable (a remote
        plugin whose host is offline) is not exposed; calling it directly
        reports "disabled" rather than pretending it never existed.
        """
        if cmd is None:
            return False
        if cmd.name in _ALWAYS_ALLOWED:
            return True
        owner = self._owners.get(cmd.name)
        if not _owner_available(owner):
            return False
        return session_context.plugin_allowed(getattr(owner, "name", None))

    def _permitted(self, cmd: Optional[Command]) -> bool:
        """Whether the caller's role may see/run ``cmd``.

        Checked separately from :meth:`_allowed` on purpose: profile/mode
        filtering answers "does this session have the capability at all", while
        this answers "is this person allowed to use it". A stranger must be told
        *denied*, never *disabled* - the latter leaks which plugins exist.
        """
        return permissions.allows(cmd)

    def peek(self, name: str) -> Optional[Command]:
        """Raw lookup that ignores profile and role filters.

        Used by frontends that must decide *before* executing whether a command
        is known at all - e.g. the QQ adapter, which should let an unknown
        ``/foo`` from a stranger fall through to normal chat instead of
        swallowing it as a permission error.
        """
        return self._commands.get(name)

    def get(self, name: str) -> Optional[Command]:
        cmd = self._commands.get(name)
        if cmd is None:
            return None
        if not self._permitted(cmd):
            return None
        if not self._allowed(cmd):
            return None
        return cmd

    def owner_of(self, name: str) -> Optional[Any]:
        """Plugin object that registered ``name`` (``None`` for core commands).

        Mirrors :meth:`src.tools.ToolRegistry.owner_name`, but returns the
        object itself so the help renderer can read its icon/title. Aliases
        resolve to the owning instance of the canonical command.
        """
        cmd = self._commands.get(name)
        if cmd is None:
            return None
        return self._owners.get(cmd.name)

    def usage_for(self, name: str, i18n: Optional[Any] = None,
                  platform: Optional[str] = None) -> Optional[str]:
        """Pre-rendered usage card for ``name`` (``None`` when unknown).

        Lets plugins answer ``/<cmd> help`` without importing the renderer or
        duplicating the metadata they just registered.
        """
        from .command_help import render_command_usage

        return render_command_usage(self, name, i18n=i18n, platform=platform)

    def resolve(self, name: str) -> Tuple[Optional[Command], str]:
        """Look ``name`` up and say *why* it is unusable, not just that it is.

        Returns ``(command, status)`` where ``status`` is one of
        :data:`COMMAND_OK`, :data:`COMMAND_UNKNOWN`, :data:`COMMAND_DENIED` or
        :data:`COMMAND_DISABLED`.

        Role is checked *before* the profile: telling a stranger that a plugin
        is disabled would leak the plugin layout, and "no permission" is the
        honest answer for them either way.
        """
        cmd = self._commands.get(name)
        if cmd is None:
            return None, COMMAND_UNKNOWN
        if not self._permitted(cmd):
            return None, COMMAND_DENIED
        if not self._allowed(cmd):
            return None, COMMAND_DISABLED
        return cmd, COMMAND_OK

    def notice_for(self, name: str, args: Optional[List[str]] = None) -> Optional[str]:
        """Text to send *before* running ``name``, or ``None``.

        Empty/whitespace-only notices are treated as "no notice", so a config
        value of ``""`` disables the announcement. Nothing is returned for an
        unknown or profile-disabled command: those get their own error reply and
        must not be preceded by a "please wait" message.
        """
        cmd = self.get(name)
        if cmd is None or cmd.pending_notice is None:
            return None
        notice = cmd.pending_notice
        if callable(notice):
            try:
                notice = notice(list(args or []))
            except Exception:
                # A broken notice callable must never stop the command itself.
                return None
        text = str(notice or "").strip()
        return text or None

    def execute(self, name: str, args: List[str]) -> Optional[str]:
        cmd = self.get(name)
        if cmd:
            return cmd.handler(args)
        return None

    def execute_detailed(self, name: str, args: List[str]) -> Tuple[str, Optional[str]]:
        """Like :meth:`execute` but returns ``(status, output)``.

        ``output`` may legitimately be ``None``/empty when the handler ran and
        printed nothing - that is ``COMMAND_OK``, not an unknown command.
        """
        cmd, status = self.resolve(name)
        if cmd is None:
            return status, None
        return COMMAND_OK, cmd.handler(args)

    def list_all(self) -> List[Command]:
        """Every command runnable by the caller in the active context.

        Both filters apply: role (see :mod:`src.permissions`) and profile/mode.
        ``/help`` renders this list, so a public user sees only what they can
        actually run instead of a menu of administrator commands.
        """
        return [cmd for cmd in self.unique_commands()
                if self._permitted(cmd) and self._allowed(cmd)]

    def unique_commands(self) -> List[Command]:
        """Registered commands, one entry per canonical name (no aliases).

        Unlike :meth:`list_all` this ignores role/profile filters, which is
        what the plugin-host catalog needs when advertising a plugin's
        commands to the main process.
        """
        seen: Set[int] = set()
        result: List[Command] = []
        # Snapshot: remote plugin (un)registration happens on other threads.
        for cmd in list(self._commands.values()):
            if id(cmd) in seen:
                continue
            seen.add(id(cmd))
            result.append(cmd)
        return result
