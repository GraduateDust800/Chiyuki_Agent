# 插件开发指南

> [English](plugin-development.en.md) | **中文**

Chiyuki 拥有灵活的插件系统，可以通过八种方式扩展功能：

- **工具注册** — 添加 AI 可调用的 function-calling 工具
- **命令注册** — 添加斜杠命令（例如 `/mycommand`）
- **钩子注册** — 响应生命周期事件
- **上下文注入** — 在用户消息前后注入补充内容
- **系统提示注入** — 向系统提示词注入指令
- **CLI 参数** — 添加自定义命令行参数
- **定时回调** — 每隔 N 轮执行周期性操作
- **模式注册** — 发布可在 WebUI / `/mode` 中选择的执行模式

## 快速开始

### 插件结构

插件既可以是单个 `.py` 文件，也可以是包目录：

```
plugins/
  my_plugin.py              # 单文件插件
  my_package/               # 包插件
    __init__.py
    requirements.txt         # 可选：依赖
```

### 最小插件

```python
from src.plugin import Plugin, PluginContext

class MyPlugin(Plugin):
    name = "my_plugin"
    description = "Does something useful"

    def on_load(self, ctx: PluginContext):
        # 在这里注册工具、命令、钩子和 CLI 参数
        pass

    def on_unload(self, ctx: PluginContext):
        # 清理资源（可选）
        pass
```

## 扩展点

### 1. 工具注册

工具是 OpenAI function-calling 格式的定义，AI 可以在对话中调用它们。

```python
from src.tools import ToolDef

def on_load(self, ctx: PluginContext):
    def my_tool_handler(param1: str, param2: int = 42) -> str:
        # 在这里编写工具逻辑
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

工具的 `handler` 会以关键字参数的形式接收与参数名对应的实参，并且必须返回字符串。

#### 可取消的长任务

`/stop` 会停止当前会话的全部任务。工具如果启动了会长时间阻塞的工作（子进程、
等待中的线程等），应通过 `src.interaction` 注册一个取消回调，让停止立即生效：

```python
from src import interaction

proc = subprocess.Popen(command, start_new_session=True)
def killer():
    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)

interaction.on_cancel(killer)   # 返回 False 表示本轮已被取消（此时 killer 已调用）
try:
    ...                          # 等待完成；也可以轮询 interaction.is_cancelled()
finally:
    interaction.off_cancel(killer)
```

回调在请求停止的线程上执行（通常是命令处理线程），必须快速且幂等；每个令牌最多调用一次。
没有注册回调的工具不会被强杀，只会在返回后把结果随本轮一起丢弃。
`interaction.current_cancel()` 可直接拿到本轮令牌做更细的控制。

### 2. 命令注册（斜杠命令）

用户在聊天中输入 `/command_name` 即可触发命令。

```python
from src.commands import Command

def on_load(self, ctx: PluginContext):
    def my_command_handler(args: list[str]) -> str:
        # args 是命令名之后的各个词
        return f"Command executed with: {args}"

    ctx.command_registry.register(Command(
        name="mycommand",
        description="Description shown in /help",
        handler=my_command_handler,
        aliases=["mc", "mycmd"],
    ))
```

#### 帮助元数据（建议每个命令都补）

`/help` 会**按注册它的插件分组**，用插件上的 `help_icon` / `help_title` 作分组标题；
单条命令的详细用法（`/help mycommand`、`/mycommand help`、参数不合法时）由
`src/command_help.py` 统一排版，数据来自 `Command` 上的几个字段：

```python
class MyPlugin(Plugin):
    name = "my_plugin"
    help_icon = "🧪"        # 分组图标（emoji，占两列）
    help_title = "我的插件"  # 分组标题，留空则用插件名

    def on_load(self, ctx):
        def handler(args):
            # 不带参数 / 带 help 时显示用法卡片
            from src.command_help import usage_for_owner
            if not args or args[0].lower() in ("help", "帮助", "?", "-h"):
                return usage_for_owner(ctx, "mycommand", "用法：/mycommand <id>")
            ...

        ctx.command_registry.register(Command(
            name="mycommand",
            description="一句话说明（出现在 /help 列表里）",
            handler=handler,
            aliases=["mc"],
            usage="<id> [选项]",              # 单动作命令的参数概要
            subcommands=[                     # 多动作命令：`/<cmd> help` 逐行列出
                ("", "显示状态（默认）"),
                ("list", "列出全部"),
                ("add <内容>", "添加一条"),
            ],
            examples=["/mycommand add 你好"],
            note="补充说明：默认值、模式含义、注意事项。",
        ), owner=self)
```

要点：

* `owner=self` 让 `/help` 能把它归到本插件分组；注册时若省略，会取
  `CURRENT_OWNER`（插件加载期间由 `PluginManager` 设置），两者都行。
* `subcommands` 的语法部分**不要**写命令名（写 `list`，不是 `/mycommand list`）。
* 无参数时的行为由插件自己决定：多动作命令建议直接返回 `usage_for_owner(...)`，
  单动作命令（如 `/screenshot`）可以继续执行默认动作，只把 `help` 当作用法请求。
* `usage_for_owner` 内部走 `CommandRegistry.usage_for()`，因此和你注册的元数据永远一致，
  不要在插件里再手写 `"用法: ..."` 字符串。
* 输出有两套样式，`render_*` / `usage_for_owner` 会按当前前端自动选择：
  * **Markdown**（WebUI、CLI）：标题 + 列表 + 引用块，WebUI 在浏览器渲染，CLI 用 Rich 渲染；
  * **纯文本 + emoji**（QQ 等只能发文本的前端）：按**东亚字符宽度**对齐（中文/emoji 算两列）。
  插件不需要关心这件事，只要把元数据填好。
* 自己拼纯文本帮助时可以用 `for_platform(text)` 收尾：在 Markdown 前端上，
  用空格对齐的块会被自动包进代码围栏，避免被折叠掉空格。

#### 命令权限

`Command` 默认 `permission="admin"`：**插件命令只有管理员能执行**。CLI/WebUI 天然是管理员，
QQ 端则只有 `commands.admins` 里的 QQ 号是管理员。需要让陌生人（普通群成员、陌生私聊）也能用的
命令，必须显式声明：

```python
ctx.command_registry.register(Command(
    name="whoami",
    description="查看自己的信息",
    handler=handler,
    permission="public",   # 允许 public 角色执行
), owner=self)
```

权限检查在注册表层统一完成（`src/permissions.py`）：

* 权限不足时 `resolve()` 返回 `COMMAND_DENIED`，前端回「需要管理员权限」；
* `list_all()` / `get()` 也按角色过滤，所以 `/help` 不会给陌生人列出管理员命令；
* 别名自动继承所属命令的权限；
* 部署方可以在 `config.json` 的 `command_permissions` 里覆盖，无需改插件代码；
* 插件里读取 `get_active_session()` 之类上下文时不需要关心角色，权限已在外层拦截。

### 3. 钩子注册

钩子用于响应生命周期事件。可用事件如下：

| 事件                         | 触发时机                                  | 主要 kwargs                                                                                                                                     |
| ---------------------------- | ----------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| `app:startup`                | 所有插件加载完成后                        | `config`、`cmd_registry`、`tool_registry`、`args`                                                                                              |
| `app:shutdown`               | 进程退出前                                | —                                                                                                                                              |
| `chat:before_loop`           | CLI 聊天循环开始前                        | `session`                                                                                                                                      |
| `chat:after_loop`            | CLI 聊天循环退出后                        | `session`                                                                                                                                      |
| `conversation:before_turn`   | 一轮对话开始时                            | `message`、`history`、`turn_count`                                                                                                             |
| `conversation:after_turn`    | 一轮对话完成后                            | `message`、`response`、`history`、`turn_count`                                                                                                 |
| `message:before`             | 处理用户消息之前                          | `message`                                                                                                                                      |
| `message:context_injections` | 收集上下文注入                            | `message`（返回 `ContextInjection` 或 `None`）                                                                                                 |
| `message:system_injections`  | 收集系统提示注入                          | —（返回 `str` 或 `None`）                                                                                                                      |
| `message:prompt_injections`  | 收集对话提示（仅开启 `guidance_injections` 的模式） | `target`（`system` / `user`）、`mode`、`mode_id`、`platform`、`message`；返回 `PromptInjection` / `dict` / `str`                     |
| `message:before_process`     | 注入内容组装完成、调用 LLM 之前           | `user_message`（注入后）、`original_message`                                                                                                   |
| `model:before_request`       | 每轮首次调用主模型之前（工具轮之间复用）  | `messages`、`message`（本轮原始用户消息）、`platform`、`session`；返回额外请求体字段（`dict`）或候选列表（`list[dict]`）                        |
| `message:after`              | 处理用户消息之后                          | `message`、`response`                                                                                                                          |
| `session:end`                | 聊天会话结束时                            | —                                                                                                                                              |
| `web:start_server`           | 使用 `--web` 启动时                       | `main_client`、`summary_client`、`summarizer`、`cmd_registry`、`tool_registry`、`hook_manager`、`config`、`args`、`host`、`port`、`no_browser` |
| `qq:media`                   | QQ 适配器收到入站媒体                     | `media`（图片 / 表情 / 文件 / 语音，以及发送者信息）                                                                                           |
| `qq:transcribe`              | QQ 适配器需要语音转写                     | `media`（`ref`、`seconds`、聊天 id）——返回转写文本 `str` 或 `None`                                                                             |
| `qq:before_reply`            | QQ 适配器已读完 planner 决策、即将回复时   | `key`、`pending`（这一批 `InboundMessage`）、`decision`（`ReplyDecision`）、`self_ids`——返回 `dict`（`reply` / `reason` / `direction` / `source` / `at_user_id` / `quote_message_id`）或 `None` |
| `tool:before_exec`           | 工具执行之前                              | `name`、`arguments`                                                                                                                            |
| `tool:after_exec`            | 工具执行之后                              | `name`、`arguments`、`output`                                                                                                                  |
| `thinking:start`             | AI 推理阶段开始                           | —                                                                                                                                              |
| `thinking:block`             | 生成一个推理块                            | `step`、`block`、`summary`                                                                                                                     |
| `thinking:summary_chunk`     | 流式输出摘要文本                          | `text`                                                                                                                                         |
| `thinking:end`               | 推理阶段结束                              | `summaries`                                                                                                                                    |
| `answer:start`               | AI 回答生成开始                           | —                                                                                                                                              |
| `answer:chunk`               | 流式输出回答文本                          | `text`                                                                                                                                         |
| `answer:end`                 | 回答生成完成                              | `final_answer`                                                                                                                                 |

> `qq:before_reply` 是 QQ 适配器里唯一能改判回复决策的地方：返回 `{"reply": False, "reason": "..."}`
> 可以强制不回复（面板决策日志会补一条「插件拦截」），只返回 `{"direction": "..."}` 则保留
> 原决策、只替换给主模型的回复方向。参考实现：`plugins/silent_treatment/`。

`model:before_request` 用来给主模型请求追加请求体字段（例如按需开启思考）。
钩子每一轮只触发一次，工具轮之间复用同一组参数。返回值可以是：

```python
# 单个参数补丁
return {"thinking": {"type": "enabled"}}

# 多种等价写法：先试 params，平台返回 400/422 说字段不支持时自动试下一组
return {
    "params": {"thinking": {"type": "enabled"}, "reasoning_effort": "high"},
    "fallbacks": [{"enable_thinking": True}, {"reasoning_effort": "high"}],
}
```

参数补丁会覆盖 `main_model.params` 里的同名键；值写 `None` 表示从请求体中删除该键。
平台拒绝某个字段时，核心会把报错提到的字段拉黑并重试，不会让整轮对话失败。
参考实现：`plugins/thinking_gate/`。

```python
def on_load(self, ctx: PluginContext):
    def on_message(message):
        print(f"User said: {message}")

    ctx.hook_manager.on('message:before', on_message)
```

> 进程级重启 / 退出可以调用 `src.lifecycle.request_restart(cleanup)` 或
> `request_shutdown(cleanup)`：它用 `os.execv` / `os._exit` 结束进程，PID 不变，
> 但**不会执行 `atexit`**，所以待落盘的状态要放进 `cleanup`。也可以用
> `lifecycle.cleanup_runtime(hooks=..., plugins=..., sessions=...)` 拼出标准清理
> （停止会话任务、触发 `app:shutdown`、卸载插件、停掉远程宿主）。
> WebUI 管理面板的「系统控制」用的就是这套 API。

### 4. 上下文注入

上下文注入允许插件在用户消息发送给 AI 之前，把补充内容插入到消息中。长期记忆（检索相关记忆并注入）、网页上下文、用户画像等场景都可以使用它。

要注入上下文，请订阅 `message:context_injections` 钩子并返回一个 `ContextInjection` 对象：

```python
from src.plugin import ContextInjection

def on_load(self, ctx: PluginContext):
    def inject_memory(message: str):
        memories = query_relevant_memories(message)
        if memories:
            return ContextInjection(
                tag="memory",
                content=memories,
                position="before",  # "before" 或 "after"
            )
        return None

    ctx.hook_manager.on('message:context_injections', inject_memory)
```

发送给 LLM 的用户消息会组织成如下结构：

```xml
<context_injection>
<memory>
[Retrieved memory content here]
</memory>
</context_injection>

User's original message
```

系统提示词会自动包含说明，告诉 AI：`<context_injection>` 标签中的内容是插件提供的补充上下文，而不是用户直接说的话。每个插件在包装层内部使用自己的 XML 标签（例如 `<memory>`、`<web_context>`）。

**`ContextInjection` 的字段**：

- `tag`（str）—— 插件的 XML 标签名（例如 `"memory"`、`"web_context"`）
- `content`（str）—— 要注入的内容
- `position`（str）—— `"before"`（前缀，默认）或 `"after"`（后缀，相对于用户消息）

所有 `position="before"` 的注入会合并到用户消息之前的一个 `<context_injection>` 块中；所有 `position="after"` 的注入会合并到用户消息之后的另一个块中。

### 5. 系统提示注入

系统提示注入允许插件把自定义指令直接加入系统提示词。需要提供全局行为规范、自定义规则或长期生效的上下文时，可以使用它。

要注入系统提示词，请订阅 `message:system_injections` 钩子并返回字符串：

```python
def on_load(self, ctx: PluginContext):
    def inject_rules():
        return "Always respond in a cheerful tone."

    ctx.hook_manager.on('message:system_injections', inject_rules)
```

返回的字符串会直接追加到系统提示词末尾。多个插件都可以注入内容——每个返回的字符串之间用换行符连接。

与上下文注入不同，系统注入在构建系统消息时只应用一次，作用于整个会话，而不是每条消息。

### 6. CLI 参数

添加自定义命令行参数，让用户在启动 Chiyuki 时传入。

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

运行时通过 `ctx.cli_args` 访问：

```python
def on_load(self, ctx: PluginContext):
    def start_web(**kwargs):
        flag_value = ctx.cli_args.my_flag   # 注意：连字符会变成下划线
        option_value = ctx.cli_args.my_option
        print(f"Flag: {flag_value}, Option: {option_value}")

    ctx.hook_manager.on('web:start_server', start_web)
```

### 7. 定时回调

如果需要在固定间隔执行周期性操作（例如每隔 N 轮保存长期记忆），可以使用 `register_turn_interval()`：

```python
def on_load(self, ctx: PluginContext):
    def save_memory(turn_count: int, history: list):
        # 每 5 轮调用一次
        store_long_term_memory(history)

    ctx.register_turn_interval("memory_backup", interval=5, callback=save_memory)
```

回调会收到 `turn_count`（从 1 开始）和 `history`（完整对话历史）。

这适用于以下场景：

- 定期总结并保存对话上下文
- 触发后台模型调用以整理记忆
- 按固定间隔把会话状态同步到外部存储

定时回调是安全的——回调中的异常会被静默捕获，不会中断聊天循环。

### 8. 模式注册

模式（mode）是一组「函数工具 + 插件」的能力集合，用户在 WebUI 对话框左下角或通过 `/mode <名称>` 切换。内置模式只有 `build`（全部权限）和 `plan`（只读规划）。插件可以在 `on_load` 中发布自己的模式：

```python
def on_load(self, ctx: PluginContext):
    ctx.register_mode(
        id="research",                 # 只能包含小写字母、数字、- 和 _
        name="Research",
        description="联网调研，不修改工作区",
        plugins=["*"],                 # ["*"] = 全部；[] = 无；也可写具体插件名
        excluded_plugins=["shell", "code_exec"],
        tools=["web_search", "fetch_webpage", "read_file", "grep"],
        prompt="为每个结论标注来源，不要修改任何文件。",
        aliases=["study"],
    )
```

- `plugins` 语义与配置档案一致；`excluded_plugins` 始终优先排除。
- `tools=None` 表示全部工具；列表表示按名称白名单。
- `tool_plugins=None` 表示不限制工具来源；列表表示只暴露这些插件注册的工具（`tools` 的名称白名单仍会叠加）。MCP 这类工具名在运行时才确定，用它能只保留某个插件的全部工具而不必写死名字。
- `prompt` 会追加到该模式下的系统提示词。
- `persona_only=True` 会让系统提示词只保留「角色设定 + 模式提示词」，不再注入默认的 Agent 框架（身份、环境、工作区、工具说明、插件标注说明与富文本回复块）。适合角色扮演 / 纯聊天模式。
- `system_injections=False` 会跳过所有插件的 `message:system_injections` 钩子，任何插件都无法再往系统提示词里追加任务说明；每轮的 `message:context_injections`（记忆、时间、学到的偏好等）不受影响。
- `guidance_injections=True` 会另外开放 `message:prompt_injections` 钩子：插件可以返回 `PromptInjection(tag, content, target="system"|"user", position="before"|"after", priority=100)`，把**前端约定**（例如 QQ 的空行分段与 `---` 分段标志、`<mention>` / `<quote>` 标签）写进系统提示词或随用户消息附带。普通字符串按系统提示处理；它与 `system_injections` 相互独立，因此纯聊天模式既能拒绝任务提示，又能让模型知道怎么把回复发得更自然。仓库里 `qq_adapter` 就是这样向「日常」模式提供分段说明的。
- 上述两项配合只含聊天 / 搜索插件的 `plugins` 白名单和 `tool_plugins`，就能做到不注入任何 Agent 任务提示，同时保留搜索与 MCP 查证能力。仓库里的 `plugins/daily_mode/` 就是这样一个例子：它的插件 / 工具白名单写在 `plugins/config/daily_mode/config.yaml`（首次启动由 `config.schema.yaml` 自动生成），改列表不需要动代码。
- 模式注册是**实时**的：启用 / 重载 / 禁用插件时，WebUI 的选择器会通过 socket 自动更新。
- 模式随所属插件卸载自动移除，无需手动清理；也可以调用 `ctx.unregister_mode("research")`。
- 用户在管理面板中修改的普通模式保存在 `data/modes/modes.json`；插件模式不会被写入该文件。

工具与钩子的过滤方式与配置档案相同（`src/session_context.py` 的 `bind_mode`），并且工具**执行阶段**也会校验当前模式，模型即使幻觉出一个未暴露的工具也无法执行。

## 完整示例

下面是一个实用插件，它添加了 `greet` 工具和 `/hello` 命令：

```python
from src.plugin import Plugin, PluginContext
from src.tools import ToolDef
from src.commands import Command


class GreetingPlugin(Plugin):
    name = "greeting"
    description = "Adds greeting tools and commands"

    def on_load(self, ctx: PluginContext):
        # 注册供 AI 调用的工具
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

        # 注册供用户使用的斜杠命令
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

## 插件依赖

如果插件需要外部 Python 包，请在插件目录中放置 `requirements.txt`：

```
# plugins/my_plugin/requirements.txt
requests>=2.28.0
beautifulsoup4>=4.12.0
```

插件加载时，Chiyuki 的 `PluginManager` 会自动通过 `uv pip install` 安装这些依赖。

## 每会话配置档案

每个会话（QQ 群 / 私聊、WebUI 会话、CLI）都可以绑定一个**配置档案**，独立选择人格、插件集和工具白名单。档案保存在 `data/config_profiles/profiles.json`，通过 UMO 路由表（`platform:type:session_id`，支持 `*` 通配符）解析。

这会对插件自动生效——你**不需要**修改工具或钩子代码：

- 如果档案的**插件集**排除了你的插件，`HookManager.emit` 会跳过它的钩子，`ToolRegistry.list_definitions` 也会移除它的工具。
- 档案的**工具白名单**会进一步限制该会话向模型暴露哪些工具。
- 执行阶段，当前档案/模式通过 `ContextVar`（`src/session_context.py`）传递；工具执行前也会再次校验，因此模型幻觉调用未暴露的工具会得到错误提示而不是真正执行。

如果插件需要知道当前档案（例如读取按会话区分的设置），可以使用：

```python
from src.session_context import get_active_profile

profile = get_active_profile()   # 没有绑定档案时为 None（全部允许）
if profile and profile.allows_plugin("my_plugin"):
    ...
```

## 自定义 WebUI 配置页

插件可以在自己的 YAML 配置中用顶层 `config_ui:` 段描述专属设置页。WebUI 会渲染这个页面，而不是自动生成的通用表单；没有该段时使用通用表单。完整 schema 见 [`plugin-config-ui.md`](plugin-config-ui.md)。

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

`config_ui` 会从表单编辑的结构化数据中剥离，并在保存时原样合并回去，因此永远不会传到插件代码中。

## 配置 Schema（自动生成默认配置）

在插件包目录放一份 `config.schema.yaml`（或 `config.schema.json` / `schema.yaml`），主程序
启动时若 `plugins/config/<插件>/config.yaml` 不存在，就会按 schema 生成一份带注释的默认
配置；已存在的文件永远不会被覆盖。适合「插件首次加载就应该有一份可编辑的默认值」的场景。

```yaml
title: My Plugin
fields:
  enabled: {type: boolean, default: true, description: 是否启用}
  server:
    type: object
    description: Server settings
    fields:
      port: {type: integer, default: 8080}
```

`config_dir` 可指定配置目录名（默认与插件包同名），`file` 可改成 `config.json`。完整格式与
API 见 [`plugin-config-schema.md`](plugin-config-schema.md)。

**约定：每个有配置项的插件都应该在插件包根目录放一份 schema**（内置插件已全部补齐），这样
新用户删掉 `plugins/config/<插件>/` 后还能自动得到一份完整默认配置。配置根节点是数组时
（例如 MCP 服务器列表），用 `root: array` + `items` + `default: []` 描述。


## 国际化（i18n）

插件里**不要写死中文**：界面文案、命令帮助、工具返回值、日志行和异常信息都要走 i18n，
主程序才能在 `language: en` 时给出整套英文。完整机制见 [`i18n.md`](i18n.md)，插件侧要点：

* 文案放在 `plugins/i18n/<插件名>/zh-CN.json` 与 `en.json`（key → 文案）；
* 模块里建一个绑定，插件名就是命名空间：

  ```python
  from src.i18n import make_t as _i18n_make_t
  _i18n_t = _i18n_make_t("my_plugin")

  _i18n_t("my_plugin_9f13a2c7b1", "已处理 {0} 项", count)
  ```

* 需要按用户语言即时取值时用 `ctx.i18n.t("key", "默认文案")`；
* 新文案可以手写，也可以交给 `python scripts/i18n_extract.py apply` 自动改写成
  `_i18n_t(...)`，再用 `translate` / `catalogs` 生成英文与目录；
* 缺条目会回退到核心目录，最后回退到 `default`（源码里的中文），所以漏翻只会显示中文，
  不会显示 key 也不会崩；
* 比较用的字符串、字典 key、正则和 `startswith/split/replace` 的匹配串**保持原样**，
  翻译它们会改变程序行为。

## 在远程插件宿主上运行

插件可以被放到另一台机器上（`src.remote`），工具/命令/钩子会自动注册回主程序。
绝大多数插件不需要改动，但要注意宿主的边界：

- **工作区**：用 `src.workspace.resolve_path()` / `current_workspace()` 处理路径，
  不要直接 `Path("relative")`，否则会落到宿主进程的 cwd。
- **平台判断**：宿主的 `interaction.current_platform()` 是 `"remote"`（主程序把
  `cli` 映射成 `remote`），不要据此回退到 stdin。
- **交互**：`interaction.ask()` 在宿主上固定返回空串，需要用户确认的工具应留在本地。
- **媒体**：生成图片/文件后调用 `src.media_delivery.deliver_image()` /
  `deliver_file()`；宿主会登记为产物并由主程序下载投递。文件默认必须位于
  `artifacts.roots` 内。
- **钩子**：`qq:before_reply`、`app:startup` 等不转发；依赖前端对象或进程生命周期的
  逻辑应留在本地。
- **依赖主程序状态**：远程插件不能调用只存在于主程序的工具，也不能读取主程序的
  会话对象。

适合远程：绘图、语音识别、代码执行、电脑控制、重计算。
不适合远程：`qq_adapter` / `web_ui` / `ask` / `stickers` / `silent_treatment` /
`context_compactor` / `knowledge_base` / `long_term_memory` 等。

部署与协议细节见 [`plugin-host.md`](plugin-host.md)。

## 最佳实践

1. **保持 handler 简单** — 工具 handler 应当快速执行，不要阻塞事件循环。
2. **使用 HookManager 解耦** — 插件之间优先使用钩子，而不是直接 import。
3. **持久化数据** — 使用 `data/plugin_data/` 目录（后续版本可在 `PluginContext` 中查看基础路径）。
4. **优雅处理错误** — 工具 handler 应捕获异常，并以字符串形式返回错误信息。
5. **清晰命名工具** — 工具名必须唯一、有描述性，并使用 `snake_case`。
6. **文案走 i18n** — 面向用户的文字、日志与异常都不要写死中文，见上文「国际化（i18n）」。
