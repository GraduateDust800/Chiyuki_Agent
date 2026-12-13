# Plugin Development Guide

> **English** | [中文](plugin-development.md)

Chiyuki has a flexible plugin system that allows you to extend its functionality in eight ways:

- **Tool Registration** — Add new function-calling tools that the AI can invoke
- **Command Registration** — Add slash-commands (e.g. `/mycommand`)
- **Hook Registration** — React to lifecycle events
- **Context Injection** — Inject supplemental content before/after user messages
- **System Injection** — Inject instructions into the system prompt
- **CLI Arguments** — Add your own command-line flags
- **Turn Interval Callbacks** — Execute periodic actions every N turns
- **Mode Registration** — Publish selectable execution modes for the WebUI and `/mode`

## Getting Started

### Plugin Structure

A plugin can be either a single `.py` file or a package directory:

```
plugins/
  my_plugin.py              # Single-file plugin
  my_package/               # Package plugin
    __init__.py
    requirements.txt         # Optional: dependencies
```

### Minimal Plugin

```python
from src.plugin import Plugin, PluginContext

class MyPlugin(Plugin):
    name = "my_plugin"
    description = "Does something useful"

    def on_load(self, ctx: PluginContext):
        # Register tools, commands, hooks, and CLI args here
        pass

    def on_unload(self, ctx: PluginContext):
        # Clean up resources (optional)
        pass
```

## Extension Points

### 1. Tool Registration

Tools are OpenAI function-calling definitions that the AI can invoke during conversation.

```python
from src.tools import ToolDef

def on_load(self, ctx: PluginContext):
    def my_tool_handler(param1: str, param2: int = 42) -> str:
        # Your tool logic here
        return f"Result: {param1}, {param2}"

    ctx.tool_registry.register(ToolDef(
        name="my_tool",
        description="What this tool does",
        parameters={
            "type": "object",
            "properties": {
                "param1": {
                    "type": "string",
                    "description": "Description of param1",
                },
                "param2": {
                    "type": "integer",
                    "description": "Description of param2",
                    "default": 42,
                },
            },
            "required": ["param1"],
        },
        handler=my_tool_handler,
    ))
```

The tool's `handler` receives the arguments as keyword arguments matching the parameter names. It must return a string.

### 2. Command Registration (Slash Commands)

Commands are triggered by the user typing `/command_name` in the chat.

```python
from src.commands import Command

def on_load(self, ctx: PluginContext):
    def my_command_handler(args: list[str]) -> str:
        # args are the words after the command name
        return f"Command executed with: {args}"

    ctx.command_registry.register(Command(
        name="mycommand",
        description="Description shown in /help",
        handler=my_command_handler,
        aliases=["mc", "mycmd"],
    ))
```

#### Help metadata (recommended for every command)

`/help` groups commands **by the plugin that registered them**, using that
plugin's `help_icon` / `help_title` as the group heading. The detailed card
(`/help mycommand`, `/mycommand help`, or an invalid invocation) is laid out by
`src/command_help.py` from a few fields on `Command`:

```python
class MyPlugin(Plugin):
    name = "my_plugin"
    help_icon = "🧪"         # group icon (an emoji, two cells wide)
    help_title = "My plugin" # group heading; empty falls back to the name

    def on_load(self, ctx):
        def handler(args):
            # No arguments / "help" shows the usage card.
            from src.command_help import usage_for_owner
            if not args or args[0].lower() in ("help", "?", "-h"):
                return usage_for_owner(ctx, "mycommand", "Usage: /mycommand <id>")
            ...

        ctx.command_registry.register(Command(
            name="mycommand",
            description="One line, shown in the /help list",
            handler=handler,
            aliases=["mc"],
            usage="<id> [option]",        # argument summary for single-action commands
            subcommands=[                 # multi-action: one row each in /<cmd> help
                ("", "Show status (default)"),
                ("list", "List everything"),
                ("add <content>", "Add an entry"),
            ],
            examples=["/mycommand add hello"],
            note="Defaults, what a mode means, caveats.",
        ), owner=self)
```

Notes:

* `owner=self` is what lets `/help` file the command under this plugin; leaving
  it out also works because registration picks up `CURRENT_OWNER` (set by
  `PluginManager` while the plugin loads).
* In `subcommands`, give only the part *after* the command name (`list`, not
  `/mycommand list`).
* What a bare invocation does is up to the plugin: multi-action commands should
  return `usage_for_owner(...)`, single-action ones may keep performing their
  default action and treat `help` as the usage request.
* `usage_for_owner` goes through `CommandRegistry.usage_for()`, so the card can
  never drift from the metadata you registered — stop hand-writing
  `"Usage: ..."` strings in plugins.
* Two styles exist, and `render_*` / `usage_for_owner` pick one from the
  frontend automatically:
  * **Markdown** (WebUI, CLI): headings + lists + blockquote; the browser paints
    it in the WebUI, Rich paints it in the terminal;
  * **plain text + emoji** (QQ and other text-only frontends): aligned by
    **East-Asian display width** (CJK/emoji count as two cells).
  Plugins only supply metadata; the style is not their concern.
* When you build a plain-text block yourself, end it with `for_platform(text)`:
  on Markdown frontends a space-aligned block is wrapped in a fenced code block
  so the padding is not collapsed.

#### Command permissions

`Command` defaults to `permission="admin"`: **plugin commands are admin-only**.
The CLI and WebUI are always admin; on QQ only the numbers in `commands.admins`
are. A command that strangers (ordinary group members, unknown private chats)
should be able to run must opt in:

```python
ctx.command_registry.register(Command(
    name="whoami",
    description="Show your own info",
    handler=handler,
    permission="public",   # runnable by the public role
), owner=self)
```

The check lives in the registry (`src/permissions.py`):

* `resolve()` returns `COMMAND_DENIED` for an insufficient role, and frontends
  answer "administrator permission required";
* `list_all()` / `get()` are filtered too, so `/help` never lists admin commands
  to a stranger;
* aliases inherit the permission of their command;
* operators can override the table in `config.json` under
  `command_permissions` without touching plugin code.

### 3. Hook Registration

Hooks allow you to react to lifecycle events. Available events:

| Event                        | When it fires                             | Key kwargs                                                                                                                                     |
| ---------------------------- | ----------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| `app:startup`                | After all plugins are loaded              | `config`, `cmd_registry`, `tool_registry`, `args`                                                                                              |
| `app:shutdown`               | Before the process exits                  | —                                                                                                                                              |
| `chat:before_loop`           | Before the CLI chat loop starts           | `session`                                                                                                                                      |
| `chat:after_loop`            | After the CLI chat loop exits             | `session`                                                                                                                                      |
| `conversation:before_turn`   | Start of a conversation turn              | `message`, `history`, `turn_count`                                                                                                             |
| `conversation:after_turn`    | After a turn completes                    | `message`, `response`, `history`, `turn_count`                                                                                                 |
| `message:before`             | Before processing a user message          | `message`                                                                                                                                      |
| `message:context_injections` | Collect context injections                | `message` (returns `ContextInjection` or `None`)                                                                                               |
| `message:system_injections`  | Collect system prompt injections          | — (returns `str` or `None`)                                                                                                                  |
| `message:prompt_injections`  | Collect conversation guidance (modes with `guidance_injections`) | `target` (`system` / `user`), `mode`, `mode_id`, `platform`, `message`; returns `PromptInjection` / `dict` / `str`                    |
| `message:before_process`     | After injection assembly, before LLM call | `user_message` (injected), `original_message`                                                                                                  |
| `message:after`              | After processing a user message           | `message`, `response`                                                                                                                          |
| `session:end`                | When a chat session ends                  | —                                                                                                                                              |
| `web:start_server`           | When `--web` is used                      | `main_client`, `summary_client`, `summarizer`, `cmd_registry`, `tool_registry`, `hook_manager`, `config`, `args`, `host`, `port`, `no_browser` |
| `qq:media`                   | QQ adapter sees inbound media             | `media` (images / emojis / files / records, sender info)                                                                                       |
| `qq:transcribe`              | QQ adapter needs a voice transcript       | `media` (`ref`, `seconds`, chat ids) — return transcript `str` or `None`                                                                       |
| `tool:before_exec`           | Before a tool is executed                 | `name`, `arguments`                                                                                                                            |
| `tool:after_exec`            | After a tool is executed                  | `name`, `arguments`, `output`                                                                                                                  |
| `thinking:start`             | AI reasoning phase begins                 | —                                                                                                                                              |
| `thinking:block`             | A reasoning block is generated            | `step`, `block`, `summary`                                                                                                                     |
| `thinking:summary_chunk`     | Streaming summary text                    | `text`                                                                                                                                         |
| `thinking:end`               | Reasoning phase ends                      | `summaries`                                                                                                                                    |
| `answer:start`               | AI answer generation begins               | —                                                                                                                                              |
| `answer:chunk`               | Streaming answer text                     | `text`                                                                                                                                         |
| `answer:end`                 | Answer generation complete                | `final_answer`                                                                                                                                 |

```python
def on_load(self, ctx: PluginContext):
    def on_message(message):
        print(f"User said: {message}")

    ctx.hook_manager.on('message:before', on_message)
```

### 4. Context Injection

Context injection allows plugins to inject supplemental content into the user's message before it is sent to the AI. This is useful for features like long-term memory (retrieving relevant memories and injecting them), web context, user profile data, etc.

To inject context, subscribe to the `message:context_injections` hook and return a `ContextInjection` object:

```python
from src.plugin import ContextInjection

def on_load(self, ctx: PluginContext):
    def inject_memory(message: str):
        memories = query_relevant_memories(message)
        if memories:
            return ContextInjection(
                tag="memory",
                content=memories,
                position="before",  # "before" or "after"
            )
        return None

    ctx.hook_manager.on('message:context_injections', inject_memory)
```

The user's message sent to the LLM will be structured as:

```xml
<context_injection>
<memory>
[Retrieved memory content here]
</memory>
</context_injection>

User's original message
```

The system prompt automatically includes instructions telling the AI that content inside `<context_injection>` tags is supplemental plugin context, not direct user speech. Each plugin uses its own XML tag (e.g., `<memory>`, `<web_context>`) inside the wrapper.

**Fields of `ContextInjection`**:

- `tag` (str) — Your plugin's XML tag name (e.g., `"memory"`, `"web_context"`)
- `content` (str) — The content to inject
- `position` (str) — `"before"` (prefix, default) or `"after"` (suffix, relative to user message)

All `position="before"` injections are grouped into one `<context_injection>` block before the user message, and all `position="after"` injections go into another block after the user message.

### 5. System Injection

System injection allows plugins to add custom instructions directly into the system prompt. This is useful for plugins that need to provide global behavioral guidelines, custom rules, or persistent context that applies to every conversation turn.

To inject into the system prompt, subscribe to the `message:system_injections` hook and return a string:

```python
def on_load(self, ctx: PluginContext):
    def inject_rules():
        return "Always respond in a cheerful tone."

    ctx.hook_manager.on('message:system_injections', inject_rules)
```

The returned string will be appended directly to the end of the system prompt. Multiple plugins can inject content — each returned string is concatenated with a newline separator.

Unlike context injections, system injections are applied once when the system message is built and apply to the entire conversation, not per-message.

### 6. CLI Arguments

Add custom command-line flags that users can pass when starting Chiyuki.

```python
def on_load(self, ctx: PluginContext):
    ctx.add_cli_argument(
        '--my-flag', action='store_true',
        help='Description of the flag',
    )
    ctx.add_cli_argument(
        '--my-option', type=str, default='default',
        help='Description of the option',
    )
```

Access them at runtime via `ctx.cli_args`:

```python
def on_load(self, ctx: PluginContext):
    def start_web(**kwargs):
        flag_value = ctx.cli_args.my_flag   # Note: dashes become underscores
        option_value = ctx.cli_args.my_option
        print(f"Flag: {flag_value}, Option: {option_value}")

    ctx.hook_manager.on('web:start_server', start_web)
```

### 7. Turn Interval Callbacks

For periodic actions (e.g., saving long-term memory every N turns), use `register_turn_interval()`:

```python
def on_load(self, ctx: PluginContext):
    def save_memory(turn_count: int, history: list):
        # Called every 5 turns
        store_long_term_memory(history)

    ctx.register_turn_interval("memory_backup", interval=5, callback=save_memory)
```

The callback receives `turn_count` (1-based) and `history` (full conversation).

This is useful for plugins that need to:

- Periodically summarize and store conversation context
- Trigger background model calls for memory consolidation
- Sync conversation state to external storage at fixed intervals

Turn interval callbacks are safe — exceptions are caught silently to avoid disrupting the chat loop.

### 8. Mode Registration

A mode is a named set of **function tools + plugins**. Users switch modes from the bottom-left selector in the WebUI composer or with `/mode <name>`. Only two built-in modes exist: `build` (full access) and `plan` (read-only planning). Plugins can publish their own mode during `on_load`:

```python
def on_load(self, ctx: PluginContext):
    ctx.register_mode(
        id="research",                    # lowercase letters, digits, - and _
        name="Research",
        description="Web research without modifying the workspace",
        plugins=["*"],                    # ["*"] = all; [] = none; or explicit names
        excluded_plugins=["shell", "code_exec"],
        tools=["web_search", "fetch_webpage", "read_file", "grep"],
        prompt="Cite a source for every claim. Do not modify files.",
        aliases=["study"],
    )
```

- `plugins` follows the same semantics as configuration profiles; `excluded_plugins` always wins.
- `tools=None` exposes every tool; a list acts as a name allowlist.
- `tool_plugins=None` does not restrict tool sources; a list exposes only tools registered by those plugins (the `tools` name allowlist still applies on top). This is useful for MCP tools, whose names are only known at runtime: keep the whole MCP plugin without hard-coding every tool name.
- `prompt` is appended to the system prompt while the mode is active.
- `persona_only=True` keeps only the character settings and the mode prompt in the system prompt. The default agent framework (identity, environment, workspace, tool guidance, plugin annotation guide and rich reply blocks) is omitted. Useful for roleplay / pure-chat modes.
- `system_injections=False` skips every plugin `message:system_injections` hook, so no plugin can append task instructions to the system prompt. Per-turn `message:context_injections` (memory, time, learned preferences, ...) are unaffected. `guidance_injections=True` opens a separate, narrow channel: plugins may answer `message:prompt_injections` with `PromptInjection(tag, content, target="system"|"user", position="before"|"after", priority=100)` to teach frontend conventions (QQ blank-line splitting / the `---` marker / `<mention>` / `<quote>`) in the system prompt or the user message. A bare string is treated as system guidance. This is how `qq_adapter` explains its segmentation marker to the daily mode without gaining the ability to inject task prompts.
- Combine these options with a chat/search-only `plugins` allowlist and `tool_plugins` to guarantee that no agent task prompt is injected while keeping web search and MCP available. See `plugins/daily_mode/` in this repository: its plugin/tool allowlists live in `plugins/config/daily_mode/config.yaml` (generated from `config.schema.yaml` on first start), so editing them needs no code change.
- Registration is **live**: enabling, reloading or disabling the plugin pushes an updated mode list to every connected WebUI client.
- Modes are removed automatically with the owning plugin; `ctx.unregister_mode("research")` removes one explicitly.
- User-created modes / overrides live in `data/modes/modes.json`; plugin modes are never persisted there.

Filtering works through `src/session_context.py` (`bind_mode`), and tool execution is re-checked at call time, so a hallucinated tool call cannot bypass the active mode.

## Complete Example

Here's a practical plugin that adds a `greet` tool and a `/hello` command:

```python
from src.plugin import Plugin, PluginContext
from src.tools import ToolDef
from src.commands import Command


class GreetingPlugin(Plugin):
    name = "greeting"
    description = "Adds greeting tools and commands"

    def on_load(self, ctx: PluginContext):
        # Register a tool for the AI
        def greet_handler(name: str, greeting: str = "Hello") -> str:
            return f"{greeting}, {name}!"

        ctx.tool_registry.register(ToolDef(
            name="greet",
            description="Greet someone",
            parameters={
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "The name to greet",
                    },
                    "greeting": {
                        "type": "string",
                        "description": "The greeting word",
                        "default": "Hello",
                    },
                },
                "required": ["name"],
            },
            handler=greet_handler,
        ))

        # Register a slash command for users
        def hello_handler(args: list[str]) -> str:
            target = args[0] if args else "world"
            return f"Hello, {target}!"

        ctx.command_registry.register(Command(
            name="hello",
            description="Say hello",
            handler=hello_handler,
            aliases=["hi"],
        ))
```

## Plugin Dependencies

If your plugin needs external Python packages, place a `requirements.txt` inside your plugin directory:

```
# plugins/my_plugin/requirements.txt
requests>=2.28.0
beautifulsoup4>=4.12.0
```

Chiyuki's `PluginManager` will automatically install these via `uv pip install` when the plugin is loaded.

## Per-Session Configuration Profiles

Each session (QQ group / private, WebUI session, CLI) can be bound to a
**configuration profile** that independently selects a persona, a plugin set and
a tool allowlist. Profiles live in `data/config_profiles/profiles.json` and are
resolved through a UMO routing table (`platform:type:session_id`, with `*`
wildcards).

This affects plugins automatically — you do **not** need to change tool or hook
code:

- When a profile's **plugin set** excludes your plugin, its hooks are skipped by
  `HookManager.emit` and its tools are dropped from `ToolRegistry.list_definitions`.
- A profile's **tool allowlist** further filters which of your tools are exposed
  to the model for that session.
- At execution time the active profile/mode travels via a `ContextVar`
  (`src/session_context.py`) and tools are re-checked before they run, so a
  hallucinated call to a tool that was never exposed is rejected.

If your plugin needs to know the active profile (e.g. to read per-session
settings), use:

```python
from src.session_context import get_active_profile

profile = get_active_profile()   # None when nothing is bound (all allowed)
if profile and profile.allows_plugin("my_plugin"):
    ...
```

## Custom WebUI Config Page

A plugin can describe its own settings page with a top-level `config_ui:` block
in its YAML config. The WebUI renders it instead of the auto-generated form;
without it the generic form is used. See
[`plugin-config-ui.md`](plugin-config-ui.md) for the full schema.

```yaml
config_ui:
  title: My Plugin
  icon: 🧩
  sections:
    - title: Connection
      fields:
        - key: url
          type: text
          label: Endpoint
        - key: mode
          type: select
          options: [fast, accurate]
```

`config_ui` is stripped from the structured data the form edits and merged back
verbatim on save, so it never reaches your plugin code.

## Best Practices

1. **Keep handlers simple** — Tool handlers should be fast and not block the event loop.
2. **Use the HookManager for decoupling** — Prefer hooks over direct imports between plugins.
3. **Store persistent data** — Use the `data/plugin_data/` directory (check `PluginContext` for base paths in future updates).
4. **Handle errors gracefully** — Tool handlers should catch exceptions and return error messages as strings.
5. **Name your tools clearly** — Tool names must be unique, descriptive, and use `snake_case`.
