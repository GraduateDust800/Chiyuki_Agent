# Chiyuki Agent（猫宫千雪）

带**推理摘要**和**可扩展插件系统**的本地 AI 智能体。默认角色是一只猫娘——猫宫千雪（Nekomiya Chiyuki），但角色、模型、工具都可以通过配置自由替换。

## ✨ 功能特性

- **推理过程可视化 + 摘要**：长思考被按段落切分，并用一个独立的「摘要模型」实时总结成 Markdown 步骤（`## Step N`），边思考边输出，终端上用 Rich 渲染。
- **工具调用（Function Calling）**：AI 可在对话中调用插件注册的工具，自动循环执行直到产出最终回答。
- **按需加载工具（延迟暴露 + `load_tools`）**：参考 Cherry Studio 的 `shouldDefer` / `tool_search` 架构——按「工具 schema 的 token 成本 vs 上下文预算」决定哪些工具延迟暴露，只有被延迟的工具才写进系统提示词；模型调用 `load_tools` 检索并**加载**，下一轮该工具自动进入 `tools` 列表。既省 token，又能随手扩展工具集（`config.json` 的 `tools.progressive` 可关闭）。
- **八种插件扩展点**：工具注册、斜杠命令、事件钩子、上下文注入、系统提示注入、CLI 参数、定时回调（每 N 轮）、执行模式注册。
- **可热重载的插件系统**：插件可运行时启用/禁用/重载，不重启进程。
- **多会话与工作区隔离**：每个会话绑定独立的工作区目录，CLI 与多个 WebUI 会话可并发运行在不同目录（基于 `ContextVar`）。QQ 适配器也默认给每个群 / 私聊一个独立目录（参考 AstrBot），互不可见，并可用 `/workspace` 随时切换。
- **多前端**：终端 CLI、现代 WebUI（React + HeroUI + Tailwind）、QQ 群聊（OneBot v11）。
- **可视化管理面板**：WebUI 内置独立 dashboard（布局参考 AstrBot），覆盖仪表盘、会话 / 工作区、插件、模型、人格、配置、记忆与**系统控制（一键重启 / 停止 / 运行日志）**，支持模型与人格热更新。管理面板的「模型切换」与聊天输入框左下角的模型选择器共用同一套模型 / 供应商预设，切换后主回复模型立即热更新，无需重启。
- **每群 / 每会话独立配置（配置档案）**：参考 AstrBot 的独立配置文件机制，可把任意会话（QQ 群 / 私聊 / WebUI 会话 / CLI）路由到一个「配置档案」，独立指定**人格**、**插件集**、**函数工具集**、**主回复模型**与 **QQ 回复决策（Planner）**，改动在该会话下一轮对话自动生效。
- **可切换执行模式（Mode）**：默认提供 **Build**（完整权限）与 **Plan**（只读规划；允许只读 shell 命令、允许把用户上传的压缩包解压到临时目录，但不能修改项目文件），每个模式拥有独立的函数工具 + 插件集合；支持 `/mode <模式>` 与 WebUI 对话框左下角实时切换，插件也可通过 `ctx.register_mode(...)` 注册自己的模式（启用/重载/禁用时前端即时更新）。本仓库的 `daily_mode` 插件注册了 **日常** 模式：纯角色扮演 / 聊天，系统提示词只保留角色设定，不注入 Agent 框架或插件任务提示；只保留联网搜索 / 网页读取 / MCP 等查证工具，隐藏文件、代码、系统操作等任务工具；这些工具会**直接进入请求的 `tools` 列表**（`inline_tools=True`，不做按需加载），模型不必先 `load_tools` 检索一轮。日常模式另开了一个**只读的对话提示通道**（`guidance_injections`）：插件可通过 `message:prompt_injections` 注入前端约定（例如 QQ 的空行分段 / `---` 分段标志 / `<mention>`、`<quote>` 标签用法），可选择写入系统提示词或随用户消息附带，但不能注入任务型提示。
- **人格级长期记忆隔离**：每个人格拥有独立的 SQLite / 向量 / 永久记忆目录（`data/plugin_data/long_term_memory/<人格>/`），运行时按当前配置档案的人格自动切换；未设置人格时落到 `_Default`。人格内部再按「平台 + 工作区」分层（记忆 `scope` = `<会话>@<平台>:<工作区>`），不同前端、不同工作区之间不会互相召回；开关见 `long_term_memory` 配置的 `isolation` 段。
- **可插拔插件**：核心内置 Shell / Python 执行、文件读写、网页抓取、图片查看、待办、提问、子智能体与插件管理。
- **全量国际化**：核心层与**所有插件**（含日志行、异常信息、斜杠命令帮助、工具返回文案）统一走 `src/i18n`，内置 `zh-CN` / `en` 两套文案；插件目录 `plugins/i18n/<插件>/` 可自带翻译，缺条目自动回退到中文原文。`language` 在配置加载前就被读取，所以连启动日志都跟随语言。新增文案由 `scripts/i18n_extract.py` 一条龙处理（提取 → 改写 → 翻译 → 回填 → 审计），细节见 [`docs/i18n.md`](docs/i18n.md)。

## 🏗️ 架构

```
┌──────────────────────────────────────────────────────────────┐
│  main.py                                                      │
│    解析配置 → 加载插件 → 启动 CLI 或 Web 服务                  │
├──────────────────────────────────────────────────────────────┤
│  src/ 核心层                                                  │
│   config     配置加载（main / summary / vision 三个模型）      │
│   models     流式模型客户端（连接重试、超时回退）              │
│   stream     流处理器（切分思考 → 摘要 → 渲染最终回答）        │
│   summarizer 思考摘要器（调用摘要模型）                       │
│   chat       会话循环（历史、斜杠命令、工具调用循环）          │
│   plugin     插件管理器（发现 / 加载 / 重载 / 启停）           │
│   tools      工具注册表（OpenAI function-calling 格式）       │
│   commands   斜杠命令注册表                                    │
│   hooks      事件钩子（生命周期 & 消息钩子）                   │
│   workspace  工作区上下文（ContextVar 隔离）                  │
│   i18n       国际化                                            │
├──────────────────────────────────────────────────────────────┤
│  plugins/ 功能插件（每个都是独立可插拔单元）                  │
└──────────────────────────────────────────────────────────────┘
```

一次对话的流程：

```
用户输入 → 注入上下文(插件) → 组装消息 → 请求主模型(流式)
   → 思考段按 \n\n 切块 → 逐块调用摘要模型 → 终端/前端展示
   → 若产出 tool_calls → 执行工具 → 结果回填 → 继续请求
   → 直到无工具调用 → 返回最终回答
```

## 📁 目录结构

```
Chiyuki_Agent/
├── main.py                 # 入口
├── config.json             # 主配置（模型、角色、语言）
├── pyproject.toml          # 项目元数据与依赖
├── setup.sh                # 一键部署脚本（uv + Playwright）
├── src/                    # 核心框架
│   ├── chat.py             # 会话循环
│   ├── models.py           # 模型客户端
│   ├── stream.py           # 流处理 & 渲染
│   ├── summarizer.py       # 思考摘要
│   ├── plugin.py           # 插件系统
│   ├── tools.py            # 工具注册表
│   ├── commands.py         # 命令注册表
│   ├── permissions.py      # 命令权限（admin / public）
│   ├── modes.py            # 执行模式（Build / Plan / 插件自定义）
│   ├── hooks.py            # 事件钩子
│   ├── workspace.py        # 工作区上下文
│   ├── vision.py           # 视觉辅助（图片转文字）
│   ├── i18n.py             # i18n 实现（查找链 / 占位符 / 语言切换）
│   └── i18n/               # 核心层文案（zh-CN.json / en.json）
├── plugins/                # 功能插件
│   ├── shell/              # [内置] Shell 执行
│   ├── code_exec/          # [内置] Python 执行 & pip
│   ├── file_ops.py         # [内置] 文件读写
│   ├── fetch_url/          # [内置] 网页抓取
│   ├── image_viewer/       # [内置] 图片查看
│   ├── todo/               # [内置] 工作区待办
│   ├── ask/                # [内置] 向用户提问
│   ├── sub_agents/         # [内置] 子智能体
│   ├── admin.py            # [内置] 插件管理
│   ├── config/             # 各插件配置 & 禁用列表
│   └── i18n/               # 插件文案（plugins/i18n/<插件>/<语言>.json）
├── web/                    # WebUI 前端源码（React + TypeScript + Vite + HeroUI）
│   ├── src/components/admin/  # 管理面板（React 版 dashboard，参考 AstrBot）
│   ├── src/components/chat/tools/  # 工具结果可视化渲染器（天气/路线/终端/文件/图片…）
│   ├── src/                # 组件、状态管理、Socket 客户端
│   ├── package.json
│   └── vite.config.ts      # 构建输出到 plugins/web_ui/static/dist
├── data/                   # 运行时数据（代码执行、插件数据）
└── docs/                   # 开发文档
```

## 🔧 环境要求

- Python ≥ 3.11（`.python-version` 指定 3.13）
- [uv](https://github.com/astral-sh/uv)（推荐，用于依赖管理与部署）
- Node.js ≥ 20 + npm（构建 WebUI 前端；不构建时会回退到内置的旧版静态界面）
- 可选：Playwright Chromium（`fetch_url` / `web_search` 插件需要）

## 🚀 快速开始

### 一键部署

```bash
./setup.sh
```

脚本会安装 `uv`、同步依赖、下载 Playwright Chromium，并在检测到 `npm` 时构建 WebUI 前端。

### 手动安装

```bash
uv sync                          # 安装依赖
uv run python -m playwright install chromium   # 可选，网页相关插件需要

# 构建 WebUI 前端（React + HeroUI）
cd web && npm install && npm run build && cd ..
```

前端源码在 `web/`，构建产物输出到 `plugins/web_ui/static/dist/`。开发时可让
`npm run dev` 启动 Vite 开发服务器（默认 5173），并把 API / Socket.IO 代理到
`http://localhost:8080` 上运行的后端。

回归测试（人格记忆隔离、旧库迁移等）：

```bash
uv run python -m unittest discover -s tests -v
```

工具调用结果不再一律显示原始 JSON：常见工具会渲染成专门的卡片（天气、路线、
地点、终端、文件读写与搜索、网页、图片网格、记忆/知识库），无法识别的工具回退
到可折叠的 JSON 树。想加新的渲染器见 `docs/tool-views.md`。

工具卡片默认折叠：一段对话里只有**最新**的工具结果会自动展开，新的工具调用一出现，
上一张卡片自动收起，长工具链不会把最终回答挤出视野。点击卡片标题或右侧箭头仍可
手动展开 / 收起任意一张，手动状态不会被自动折叠覆盖。

模型还在生成工具参数时（`tool:args` 事件），卡片就会把半截参数**按工具类型**渲染
出来，而不是把 JSON 糊上去：

- **命令 / 代码**：`execute_shell` 的命令、`execute_python_code` 的代码、
  `write_file` / `edit_file` 的正文，边收边用 highlight.js 高亮，末尾光标跟着写入
  位置走；长内容自动贴底（像 tail 一个文件），往上滚一下就暂停跟随。
- **有自己形态的工具**：网页搜索显示查询词 + 结果骨架条，`generate_image` 显示提示
  词 + 会流动的占位画布，`todo_write` 显示已收到的条目数，记忆/技能/提问等显示对应
  字段。
- **其余工具**：只有一行「正在接收参数…」，不再倾倒参数 JSON。

半截文本没法真正解析，所以预览走的是宽容扫描器
（`web/src/lib/partialJson.ts`）：跳过整段字符串、只认根级字段，所以 `content`
里出现的 `"path"` 不会被误认成键；被截断的转义序列也不会闪出一个多余的反斜杠。
前端 60ms 合并一次增量，避免每个 fragment 都重排。参数收齐、工具开始执行后，同一份
预览继续显示（命令/代码就在卡片里），直到结果出来才换成结果视图。

命令和代码跑起来之后也有实况：`execute_shell` 和 `execute_python_code` 都多了个可选参数
`live_output`（布尔）。设为 `true` 就**不设超时**，stdout/stderr 边产生边推到卡片的
「实时输出」区（像 `tail -f` 那样贴底滚动、上滚即暂停），进程退出后再把完整输出作为
工具结果返回。装系统、编译、跑长脚本这类本来会被 `timeout` 掐掉、只回一句「命令执行
超时」的命令应当用它；`/stop` 仍然会立刻杀掉整个进程组。实时展示有 200k 字符后端
上限（超出后只提示一次），但工具结果始终是完整内容；前端渲染上限（默认 12k）可在
`plugins/config/web/config.json` 的 `streaming_limits.live_output` 调整，设为 `0` 即不限制。
代码执行那侧会自动以 `python -u` 运行
——管道不是 tty，不加 `-u` 的话 `print` 会被块缓冲，实时区要等到进程退出才一次性出现。

`live_output` 也是**框架级约定**，不只属于这两个工具：任何工具只要在自己的
`parameters` 里声明一个布尔 `live_output`，调用时传 `true`，`ToolRegistry` 就会在
执行期间把该 handler 的 `print` / stderr（以及用 `src.live_exec.emit_live(text)`
主动推送的片段）实时转发到同一张卡片的「实时输出」区；卡片会立刻进入「等待输出…」
状态，第一块内容到达后开始像 `tail -f` 一样滚动。handler 可以不接收这个参数（注册表
会自动剥掉），也可以返回生成器来逐块产出——完整内容仍会拼成最终的字符串结果。没有
WebUI 监听时（CLI / 远程宿主）不会捕获输出，`print` 照常落到终端。

`execute_python_code` 还有一个 `continue_previous`（布尔，默认 `false`）。设为 `true`
时，新代码会**追加**到最近一次生成的脚本末尾（中间自动空两行），而不是新建文件。模型
可以分步构建脚本：先写导入和函数定义，下一轮再追加主逻辑，最终所有代码都在同一个可
运行文件里。如果目录下没有已有文件则自动回退到新建；结果 JSON 会带 `appended: true`
和 `previous_size` 告诉模型这是追加行为。

### 配置

复制并编辑 `config.json`，填入你的模型信息：

```jsonc
{
  "language": "zh-CN",              // 界面语言：zh-CN / en
  "main_model": {                   // 主对话模型（支持流式 + reasoning_content）
    "api_key": "sk-...",
    "base_url": "https://api.deepseek.com/v1",
    "model": "deepseek-v4-pro",
    "supports_vision": false,
    "params": { "temperature": 1, "max_tokens": 8192 },
    "character_id": "猫宫千雪",
    "system_prompt": "...角色设定..."
  },
  "summary_model": {                // 思考摘要模型（可更便宜/更快）
    "api_key": "sk-...",
    "base_url": "https://api.siliconflow.cn/v1",
    "model": "deepseek-ai/DeepSeek-V3",
    "params": { "temperature": 0.2, "max_tokens": 4096 }
  },
  "vision_model": { /* 可选：主模型不支持图片时用于图片转文字 */ }
}
```

> `params` 里可以写厂商私有字段（如 DeepSeek 的 `"thinking": {"type": "disabled"}`、
> Qwen 的 `"enable_thinking": false`）。这些字段不在 openai SDK 的签名里，程序会自动
> 把它们放进请求体的 `extra_body` 原样转发，既不报错也不会被丢弃。
>
> **按需深度思考（可选）**：`plugins/thinking_gate` 会让另一个小模型判定当前问题是否
> 需要推理，并按需注入思考开关。它需要同时打开插件配置的 `enabled` 与 `config.json`
> 的 `deep_thinking.enabled`；思考参数优先读插件配置，其次读核心 `deep_thinking.params`。
> 平台拒绝某个写法（HTTP 400/422）时会自动尝试下一组候选。
>
> 工具默认**按需加载**（`tools.progressive`，见下文「按需加载工具（`load_tools`）」），
> 不再把全部工具的 JSON Schema 一次性发给模型。

WebUI 的额外配置在 `plugins/config/web/config.json`，其中 `streaming_limits` 控制流式预览的字符上限（设为 `0` 表示不限制）：

```jsonc
{
  "streaming_limits": {
    "live_output": 12000,    // 实时命令/代码输出面板（LiveOutput）
    "arg_preview": 6000,     // 工具参数流式预览高亮（ArgsPreview）
    "code_highlight": 80000  //  settled 代码块高亮（CodeBlock）
  }
}
```

### 运行

```bash
# 终端交互模式
uv run python main.py

# 隐藏思考过程显示
uv run python main.py --no-thinking

# 指定配置文件
uv run python main.py --config /path/to/config.json

# 启动 Web 界面（由 web_ui 插件提供）
uv run python main.py --web --port 8080 --host 0.0.0.0

# 关闭登录（只建议在本机 / 完全可信的内网使用）
uv run python main.py --web --no-web-auth
```

首次打开 WebUI 会要求**创建管理员账号**（密码至少 6 位）。之后每个人用自己的账号
登录，会话、工作区、历史与附件下载互相隔离。详见 [`docs/webui-accounts.md`](docs/webui-accounts.md)。

### 日志

每次运行只写一个文件 `logs/latest.log`（启动时清空），正常退出时把这次的日志
打包进 `logs/archive/app_YYYY-MM-DD.zip`：**同一天多次启动的日志都进同一个包**，
包内每个成员（`app_2026-10-24_23-50-12.log`）就是一次运行。归档保留 10 天。

```
logs/
├── latest.log                              # 只有本次运行的内容
└── archive/
    ├── app_2026-10-24.zip                  # 10-24 这一天所有运行的日志
    └── app_2026-10-23.zip
```

`kill -9`、断电之类来不及打包的情况下，残留的 `latest.log` 会在下次启动时先被
归档，不会被直接覆盖掉。旧版本遗留的 `logs/app_YYYY-MM-DD*.log(.zip)` 也会在启动
时自动收进归档包。

```bash
# 关闭文件日志，只输出到终端
uv run python main.py --no-log-file

# 只写指定的这一个文件（同样会在退出时归档到旁边的 archive/）
uv run python main.py --log-file /var/log/chiyuki.log

# 环境变量：改日志目录 / 关闭文件日志 / 不覆盖上次的 latest.log（调试用）
CHIYUKI_LOG_DIR=/var/log/chiyuki uv run python main.py
CHIYUKI_LOG_FILE=0 uv run python main.py
CHIYUKI_LOG_APPEND=1 uv run python main.py
```

> 同一个日志目录不要同时跑多个实例：后启动的实例会把先启动的那个 `latest.log`
> 归档掉，先启动的实例随后写的日志就进不了归档了。

`--debug` 会把 debug 级别（planner 提示词、原始事件等）也写进日志文件。

## 💬 使用

在 `>>>` 提示符后输入内容即可对话。内置斜杠命令：

| 命令 | 说明 |
| --- | --- |
| `/help`（`/h`、`/commands`） | 按插件分组显示可用命令 |
| `/help <命令>` | 查看单条命令的详细用法 |
| `/history`（`/hist`） | 查看当前会话的完整对话记录，分页，QQ / WebUI / CLI 通用 |
| `/model`（`/models`、`/provider`） | 管理员：列出已配置的模型 / 供应商预设；`/model <名称或 ID>` 立即切换全局主回复模型（下一轮生效，无需重启，并写回 `config.json`） |
| `/status`（`/sys`、`/sysinfo`、`/状态`） | 管理员：状态报告（消息适配器 / 运行时 / 系统资源 / 用量 / 远程宿主），结果作为一条文本直接发送、不经过模型；`/status adapters` 等可只看某一区块 |
| `/persona` | 列出人格库；`/persona <名称或ID>` 切换全局人格（与 WebUI「人格管理」共用） |
| `/session` | 管理当前聊天的多份历史：CLI / QQ 支持 `list`（`ls`）、`switch <ID\|名称\|序号>`、`new [名称]`、`delete`（`rm` / `del`）；WebUI 支持 `list` / `id`（查询当前会话 ID）等只读操作 |
| `/stop` | 停止当前会话的全部任务（主模型生成、正在执行的工具、排队消息、阻塞提问；QQ / WebUI；CLI 用 Ctrl+C） |
| `/mute`（`/静默`）、`/blacklist`、`/whitelist`、`/probability`、`/workspace` | QQ 适配器命令：静默、黑白名单、触发概率、每个群 / 私聊的独立工作区（见后文「静默 / 黑白名单 / 触发概率」「每个 QQ 会话独立工作区」） |
| `/clear` | 清除对话历史 |
| `/exit`、`/quit` | 退出程序 |

各插件还会注册自己的命令（如 `todo` 的 `/todo`、`knowledge_base` 的 `/kb`），用 `/help` 查看全部。
`/status` 由 `system_status` 插件提供，默认显示全部区块（`adapters` / `runtime` / `system` / `usage` / `remote`），
可只查一个：`/status adapters`、`/status usage`。QQ 区块会通过 OneBot 的 `get_status` / `get_version_info`
查询实时在线状态、实现名称与版本、收发计数；查询在后台线程缓存，不会拖慢消息收发。
区块开关、字符上限、是否显示本机路径、统计窗口等都在 `plugins/config/system_status/config.yaml`（首次启动自动生成）。
其它前端若想出现在报告里，注册 `system:status:adapters` 钩子并返回 `{name, state, detail}` 即可。
帮助页会按注册它的插件分组（各自带图标与标题）。WebUI 与 CLI 用 **Markdown** 渲染（标题、列表、引用块；
CLI 由 Rich 上色），QQ 等纯文本前端则用**纯文本 + emoji**，命令列按中英文显示宽度对齐。
`/help kb`、`/kb help` 以及参数不合法时都会给出同一张用法卡片（子命令、示例、说明）。
多数多动作命令直接输入 `/kb`、`/todo` 这类无参数形式也会显示该卡片。

`/history` 第 1 页是最新的一页（页码越大越早），默认每页 20 条、QQ 10 条，最多 50 条，可写成
`/history <页码> [每页条数]`。它列出的是**仍在上下文里**的记录：更早的已被核心层裁剪，或被
`context_compactor` 压缩成一条摘要，后者会显示为「已压缩 · 早期 N 条消息的摘要」，不会泄露内部 XML。
`context_compactor` 启用时还可随时用 `/compact` 忽略自动阈值、立即压缩当前会话（会先回一句「正在压缩上下文」，
压缩完 WebUI 弹出压缩卡片，CLI / QQ 直接显示摘要）。压缩前的转录会先做清洗：QQ 的 `<qq_context>` 里
发给**主模型**的「回复建议」「请自然地回复最后这条消息」等指令会被剪掉，只留下聊天记录；摘要提示词也明确
要求第三人称客观总结，禁止续写或扮演角色（否则摘要模型会把指令当成自己的任务，输出一段角色台词）。

`/persona` 与 WebUI 的人格管理共用 `data/plugin_data/Web/personas.json`；切换后会同步写入
`config.json`（`main_model.character_id` / `system_prompt`）并立即更新共享的主模型客户端，
所以**下一轮对话**就以新人格说话了，不用重启。若当前会话的配置档案（见下文「配置档案」）
单独固定了人格，全局切换对它不生效，命令会明确提示去改配置档案。

`/session` 把每个聊天扩展成**多份互不干扰的历史**。CLI 与 QQ 支持完整操作：
`/session list` 列出（`▶` 是当前会话）、`switch <ID|名称|序号>` 切换、`new [名称]` 新开一份、
`delete`（`rm` / `del`）删除。切换前会先把当前对话存回它所属的那份历史，因此不会丢消息；
数据按 UMO 存在 `data/session_topics/<umo>.json`。删除当前会话会丢弃其上下文并自动切到另一份
（没有其他会话时新建一份空的）。QQ 里 `new` / `switch` / `delete` 还会顺带清空适配器自己缓存的
「最近聊天记录」（就是每轮拼进 `<qq_context>` 的那段），否则新会话的第一轮仍会看到、甚至引用切换前的
消息——看起来就像 `new` 没生效。
在 WebUI 里，`/session` 不再直接拒绝，但只提供**只读**视图：`/session list` 列出侧边栏的会话
（`▶` 标记当前），`/session id`（`sid` / `info` / `status` 同义）显示当前会话 ID、名称、消息数、
模式与工作目录；`switch` / `new` / `delete` 仍请在侧边栏操作，避免浏览器标签与服务端历史不同步。

WebUI 侧还有一层「工作区背景」：`context_compactor` 会把**同一作用域**里其它会话的摘要
（`<workspace_sessions>`）拼进系统提示词，让助手知道这个目录里别的会话做过什么。新建会话
**默认不继承**它（否则刚 `+` 出来的空会话会像「记得」上一个对话，甚至接着旧话题说），可在
聊天页顶栏的层叠图标按钮随时开关；工作区的「…」菜单里也有「在此新建会话（继承工作区背景）」。
默认值由 `plugins/config/web/config.json` 的 `session.inherit_workspace_digest` 控制。
作用域 = 平台 + 账号 + 工作区：WebUI 不会看到 QQ 的摘要，不同账号、不同目录之间互不可见
（见后文「每个 QQ 会话独立工作区」与 `workspace_digest.isolation`）。

`/stop` 用来中途叫停：QQ 里管理员直接发 `/stop`，WebUI 生成过程中输入框仍可输入，敲 `/stop` 回车即生效。
`/stop` 是**硬终止**，停止的是**当前会话的全部任务**：主模型的流式生成立即中断；正在执行的工具会被终止——
`execute_shell` 连同它启动的整个进程组一起被杀掉，不用等 60 秒超时；QQ 里尚未开始处理的消息、以及正阻塞的
`ask_user` 提问也会一并释放；支持取消钩子的子代理等长任务同样结束（插件可以调用 `src.interaction.on_cancel()`
注册取消回调）。摘要模型、视觉模型与记忆整理等辅助调用不受影响。被停止的回合不会触发 `message:after`，因此
长期记忆不会把半截对话当成完整一轮存下来，也不会留下可「继续」的断点。主模型的停止生效时机仍是「下一块流数据
到达」；工具则是立即被终止。远程插件宿主上的工具无法被主程序强杀，只能等宿主自己返回。CLI 是同步生成，
命令无法在生成过程中打断，请用 Ctrl+C。

WebUI 输入框右边的**停止按钮**是两段式，而且**保证按下去一定会有结果**：

1. **点一下是软终止**：模型流立刻中断、不再发起新的模型回合；**正在跑的工具先收尾**（最多 `2` 秒，结果直接丢弃，
   不交回模型，所以不会再触发 AI 的下一段回复）。工具在宽限期内结束，这一轮就正常收尾，界面弹出「⏹ 本轮已被用户
   终止」的错误提示，输入框立刻恢复可用。
2. **软终止还没结束前再按一次是硬终止**：跳过宽限期，等同于 `/stop`。注册了取消钩子的工具（如 `execute_shell`
   的整个进程组）立刻被杀，阻塞中的 `ask_user` 与排队消息一并清掉。
3. **工具彻底卡死也能停下来**：宽限期过后工具还没结束，就自动升级成硬终止；再等 `1.5` 秒仍不返回（进程内的阻塞
   调用没法从 Python 杀掉），这一轮会被**脱落（detach）**——会话立刻解锁、停止按钮消失、新消息可以马上发送，
   那个卡住的 worker 留在后台自生自灭，它之后产生的任何输出、回答与历史记录一律丢弃，绝不会触发 AI 回复。
   两个时长可以用环境变量 `CHIYUKI_WEBUI_STOP_GRACE` / `CHIYUKI_WEBUI_STOP_KILL_WAIT` 调整。

按下停止时如果服务端其实已经没有在跑的回合（比如标签页漏收了 `message:complete`，界面还停在「生成中」），
服务端也会回一条「本轮已结束」信号，让停止按钮消失、输入框解锁，不会卡在「点了没反应、消息一直排队」的状态。

### ✍️ 生成中继续输入（抢占式排队）

WebUI 里模型正在生成或执行任务时，输入框**不会锁定**，也不只认 `/stop`：继续打字回车，消息会进入**服务端排队**
（右侧变成「加入排队」按钮，停止按钮仍在）。和以前不同的是，这条消息**不会等这一轮完整跑完**：它会立刻打断
当前回合——主模型的流式生成下一次读到数据就停，之后不再发起新的模型请求，排队消息紧接着就发给模型。唯一的例外是
**正在执行的工具会先跑完**（比如 `execute_shell` 不会因为你的新消息被砍掉，它跑完、结果记下，然后这一轮才结束）。

- 上限默认 **5 条**，可在「设置 → 通用设置 → 排队上限」或 `plugins/config/web/config.json` 的
  `queue.max_pending`（1–20）调整。超出后新消息**不会**入队，会直接提示队列已满。
- 排队消息显示在输入框上方，可以单条 `×` 移除；`/stop`、停止按钮、`/clear`、删除会话、切换工作区都会清空队列。
- 默认**合并发送**：被打断的那一轮停下后，把所有等待中的消息按顺序用空行拼成一条 prompt（`queue.batch: true`），
  模型读起来是一条完整的思路；关掉后改为按顺序一条条各跑一轮。
- 被打断的回合如果已经输出了正文，那段文字会作为这一轮的回答留在历史里（界面上看得到半截）；如果一个字都还没
  输出，就不写入空回答。它不会触发长期记忆的完整一轮记录，也不会变成可「继续」的断点。
- 被打断回合里**已经跑完的工具调用、它们的返回，以及工具前后的说明文字**会被收进模型的上下文，随下一条消息
  一起发给模型——所以新消息能接着上一轮已有的结果往下做，而不是让模型完全不知道刚才执行过什么、白白重来一遍。
  没来得及执行的工具调用会补一条「被新消息打断、未执行」的结果占位，保证请求结构合法；`/clear`（以及清空/切换
  会话、`/compact`）会连同这份上下文一起丢弃。
- 本轮**出错**时队列不会被立刻重放（同一错误会连炸 N 次），消息保留在排队条里，下一次成功的回合结束后再送。
- 排队消息在真正发送前不进历史，因此刷新页面不会丢（服务端保存，重新连上会通过 `session:switched` 同步），
  但也不会被误当成已发送的内容。

QQ 侧同理：回合进行中来了新消息，原本是等这一轮结束再处理，现在会先做一次**本地判定**——被 `@`、命中唤醒词、
私聊，或者回复必要度评分达到阈值的消息，会直接打断运行中的回合（同样只等正在执行的工具跑完）；普通群聊闲聊
不会打断，避免机器人为一条自己根本不会回复的消息把自己正在说的话截断。被抢占的回合会把已经说出的部分发出去，
不会把它当成「空回复」报错。

### 🔐 命令权限

同一条命令在不同前端由不同的人触发，因此命令系统带一层**角色权限**（`src/permissions.py`）：

| 角色 | 谁 | 能执行 |
| --- | --- | --- |
| `admin` | 本机 CLI、WebUI，以及 QQ 配置里 `commands.admins` 列出的 QQ 号 | 全部命令 |
| `public` | QQ 群里的普通成员、陌生私聊 | 仅 `permission="public"` 的命令（默认是 `/help` 与 `/mode`） |

规则：

- `Command` 默认 `permission="admin"`，**插件命令默认只有管理员能用**；需要开放的命令
  必须显式写 `permission="public"`（`/help`、`/mode` 已标记为公开）。
- 权限不足时前端返回的是「需要管理员权限」而不是「未知命令」；`/help` 的列表也按角色过滤，
  所以陌生人只看得到自己真正能用的命令。
- 命令别名继承所属命令的权限，不需要单独配置。

需要不改代码就调整时，在 `config.json` 里加一段（命令名不带 `/`）：

```json
"command_permissions": {
  "public": ["history"],
  "admin": ["mode"]
}
```

`public` 把命令提升为公开，`admin` 把命令收回管理员；同名时 `admin` 优先。

QQ 端还有两个开关（`plugins/config/qq_adapter/config.yaml` 的 `commands`，管理面板可改）：

- `commands.allow_public`（默认 `true`）：设为 `false` 时只有 `admins` 能触发命令，恢复旧行为；
- `commands.admins` 留空表示没有管理员，公开命令仍然可用。

另外，陌生人发的**未注册** `/xxx` 不会被命令系统吞掉，而是当作普通聊天照常进入回复流程；
`/clear` 在 QQ 端始终是管理员命令。

### 🛠️ 管理面板

WebUI 顶栏的「田字格」按钮可进入**独立的管理面板**（布局参考 AstrBot dashboard：左侧分区导航 + 右侧内容区），随时返回聊天。分区包括：

| 分区 | 说明 |
| --- | --- |
| 仪表盘 | 今日请求 / 消息 / Token / **缓存命中率** / 工具调用、调用趋势（可切「缓存命中」）、模型 / 平台 / 工具排行、模型配置与系统信息 |
| 会话管理 | 全部会话表格：搜索、重命名（双击）、清空、删除、打开 |
| 工作区管理 | 工作区列表：新建、重命名、改目录、删除（可选连带删除会话） |
| 插件管理 | 插件启停与热重载，带描述与状态 |
| 模型设置 | 主模型 / 摘要模型 / 视觉模型 的 provider（模型名、Base URL、Key、params、timeout、重试、视觉开关） |
| 模型切换 | 已配置模型 / 供应商预设的列表、增删改与一键切换；切换后**立即热更新主回复模型**，无需重启，也可在聊天里用 `/model` |
| 人格管理 | 多人格（角色名 + 系统提示词）的增删改；激活后写入 `config.json` 并**热更新到所有会话**，无需重启 |
| 配置档案 | 每群 / 每会话独立配置人格、插件集、函数工具集与主回复模型，并用路由表（UMO → 档案）绑定；默认档案即全局 `config.json` |
| 配置编辑 | 全局配置（`config.json` + 自定义样式/脚本）与各插件配置文件，支持表单 / 源码双模式；插件可用 `config_ui` 声明专属配置页 |
| 记忆管理 | 原子记忆与永久记忆的检索、新增、删除 |
| 账号管理 | 账号列表、建号、改角色、禁用、重置密码、删除，以及自助注册开关 / 邀请码 / Cookie 有效期（仅管理员） |
| 系统控制 | 进程 PID / 启动时间 / 运行时长、**一键重启**与停止、运行日志尾部（可自动刷新） |
| 关于 | 版本、运行环境与文档链接 |

聊天页顶栏也放了一个电源图标的**重启**快捷键（带二次确认），不必先进管理面板。

#### 前缀缓存命中统计

系统提示词刻意不含时钟（时间由 `datetime_info` 插件注入用户消息），所以跨轮请求的
前缀可以逐字节一致，DeepSeek / OpenAI 的自动前缀缓存才能真的命中。为了让收益可见，
请求侧会把服务端的缓存计数读出来：

- DeepSeek 官方：`prompt_cache_hit_tokens` / `prompt_cache_miss_tokens`
- OpenAI 与多数网关：`prompt_tokens_details.cached_tokens`（未命中部分按 `prompt_tokens` 反推）
- 两者都没有：记为「未上报」，此时命中率显示 `—`，而不是假的 0%

聚合后的话题总 / 今日 / 模型行 / 趋势序列都带 `cache_hit_tokens`、`cache_miss_tokens`、
`cache_tokens`（= 命中 + 未命中）和 `cache_hit_rate`（0~1，无数据为 `null`）。
缓存 token 是 `prompt_tokens` 的子集，**不会**被重复计入总量。仪表盘的「今日缓存命中」
卡片、模型排行的「缓存 XX%」与趋势图的「缓存命中」视图都来自这里，
`/status` 的系统报告里也会多一段 `缓存命中 XX.X%`。

重启是**原地替换进程**（`os.execv`，参考 AstrBot 的做法）：PID 不变，systemd / tmux / 终端里看到的还是同一个进程，不会出现新旧实例抢 WebUI 或 OneBot 端口；重启前会先停止所有会话任务（工具子进程一并终止）、触发 `app:shutdown` 钩子、卸载插件并 flush 用量统计，然后用原来的启动参数重新拉起自己（自动补 `--no-browser`，避免再弹一个浏览器标签页）。前端在服务恢复后自动带 cache buster 刷新页面；90 秒还没恢复则提示手动检查终端日志。`停止程序` 走同样的清理后 `os._exit`，若由 systemd 之类托管可能被自动拉起。

> 安全提示：WebUI 自带账号系统（见 [`docs/webui-accounts.md`](docs/webui-accounts.md)），
> 未登录的 HTTP 请求与 Socket.IO 握手都会被拒绝，管理接口只对管理员开放。
> 但**其它插件自带的管理页**（见下表）只校验各自的 token，模型工具也仍以主程序
> 用户身份运行 —— 因此请只在本机或可信内网暴露这些端口，公网部署请套 HTTPS 反向代理。

#### 多账号与登录

WebUI 内置一套轻量账号系统（标准库实现，无额外依赖）：

- 第一个注册的账号自动成为**管理员**，并继承升级前已有的会话、工作区与文件。
- 每个账号拥有独立的会话列表、对话历史、工作区列表与默认目录
  （`data/plugin_data/Web/users/<uid>/workspace`），附件下载同样按账号校验。
- 密码用 PBKDF2-SHA256（210k 次迭代 + 每账号随机盐）保存；登录态是 HttpOnly
  签名 Cookie（默认 30 天），改密码 / 禁用账号后旧 Cookie 立即失效。
- 管理员可在「管理面板 → 账号管理」建号、改角色、禁用、重置密码、删除，并设置
  「允许自助注册」「邀请码」「登录有效期」「仅 HTTPS Cookie」。
- 左下角「账号 → 设置」里可以改**自己的头像与昵称**（头像 PNG / JPEG / GIF / WebP，
  ≤2 MB，存 `data/plugin_data/Web/avatars/<uid>.<ext>`，服务端按文件头校验类型）；
  聊天里自己的气泡头像会优先使用账号头像，未上传时回退到 `avatar.user` 配置。
- `auth` 段配置写在 `plugins/config/web/config.json`，**不会**注入到前端页面；
  `auth.enabled: false` 与 `--no-web-auth` 等价（命令行优先）。
- 登录 / 注册按「IP + 用户名」限流：5 分钟内失败 5 次后返回 429，成功登录清零。
- 会话隔离只是 UI 层的数据隔离，不是操作系统沙箱；不信任使用者的部署请用容器或
  独立进程。

记忆仍按 `person:web:<账号名>` 分 scope，因此**账号名唯一**即可让每个人检索到自己的
记忆；同一人格的全局记忆仍会共享，需要彻底分开请给账号绑定不同人格 / 档案。

#### 各插件管理页的 IP / 端口 / 令牌

所有自带管理页的插件都可以在命令行覆盖监听地址，优先级为
**命令行参数 > `plugins/config/<插件>/config.yaml` > 代码默认值**：

| 插件 | 管理页 | 命令行参数 |
|---|---|---|
| `web_ui` | 主界面（登录） | `--host` / `--port` / `--no-web-auth` |
| `knowledge_base` | `:8092` | `--kb-host` / `--kb-port` / `--kb-token` / `--no-kb` |
| `self_learning` | `:8093` | `--self-learning-host` / `--self-learning-port` / `--self-learning-token` / `--no-self-learning` |
| `skills` | `:8094` | `--skills-host` / `--skills-port` / `--skills-token` / `--no-skills` |
| `file_share` | `:8090` | `--file-share-host` / `--file-share-port` / `--file-share-token` / `--no-file-share` |
| `stickers` | `:8091` | `--stickers-host` / `--stickers-port` / `--stickers-token` / `--no-stickers-web` |
| `sub_agents` | `:8081` | `--sub-agents-host` / `--sub-agents-port` / `--no-sub-agents-web` |
| `qq_adapter` | `:6701` | `--qq-panel-host` / `--qq-panel-port` / `--no-qq-panel` |
| `tts` | `:6702`（管理面板）<br>`:6703`（朗读音频） | `--tts-panel-host` / `--tts-panel-port` / `--no-tts-panel`<br>`--tts-media-host` / `--tts-media-port` / `--no-tts-media` |

`tts` 面板除了编排服务商顺序，还能直连 GPT-SoVITS 的 `api_v2.py`：检查连接、切换
GPT / SoVITS 权重、设置参考音频、扫描本机模型目录并试听，全部在浏览器里完成。
同一面板的「音色」页管理 StepFun 音色库：列出官方音色与账号里克隆的音色、试听、
点一下设为聊天用的音色；录音（5~18 秒）或上传 mp3 / wav 后先试听再保存，克隆结果记在
`data/plugin_data/tts/voices.json`。StepFun 的 Key 留空时会依次复用环境变量
`STEPFUN_API_KEY` / `STEP_API_KEY` 与 `data/models/models.json` 里的 StepFun 模型预设。

例如只把主界面开在局域网、其它管理页留在本机：

```bash
uv run python main.py --web --host 0.0.0.0 --port 8080 \
  --kb-token secret123 --skills-token secret456
```


模型设置里修改「主模型」会立即热更新到运行中的客户端；摘要 / 视觉模型与核心配置在重启后生效。人格存储位于 `data/plugin_data/Web/personas.json`，首次使用时会从 `config.json` 自动导入当前角色。

长期记忆按**人格**独立存放：每个角色在 `data/plugin_data/long_term_memory/<人格ID>/` 下拥有自己的 `atoms.db`、`vectors.npy` 与 `user_memory.json`。运行时从当前配置档案的 `persona.character_id` 解析人格，因此 QQ 群 / 私聊 / WebUI 会话切换档案后不会互相召回记忆；没有设置人格 ID 时使用 `_Default`。隔离键就是 `character_id`：同一个 `character_id` 的不同配置档案会共享记忆，若需要完全隔离，请给它们不同的 `character_id`。升级时旧版根目录下的记忆文件会自动迁移到当前全局人格目录（没有则迁移到 `_Default`）。管理员可在「记忆管理」中按人格筛选、新增或删除。若在 `plugins/config/long_term_memory/config.yaml` 显式填写 `persona_id`，则所有会话固定共用该目录（单角色部署的兼容模式）。

写入记忆时统一以**角色本人的第一人称**叙述：「我」只指角色本人，用户一律用其昵称 / 称呼指代，不写成「用户……助手……」的第三方旁白。后台自动整理（`summarizer.system_prompt`）与 `store_memory` / `add_persistent_memory` 工具都带这条视角规则。该 prompt 的**默认值写在代码里**（`plugins/long_term_memory/config.py` 的 `_DEFAULT_SUMMARIZER_PROMPT`），`plugins/config/long_term_memory/config.yaml` **默认不再覆盖**，这样改提示词只需改一处；确实要自定义时，才在配置文件里取消 `summarizer.system_prompt` 的注释并改写（保留其中的 `{persona}`、`{time}` 占位符）。

**第二层隔离（平台 + 工作区）**：人格之外，每条记忆还带一个 `scope`，默认由「会话 + 平台 + 工作区」组成，例如 `person:web:Admin@web:Chiyuki_Agent-main-20261112-1a2b3c4d`、`group:1129910544@qq:Chiyuki_Agent-main-20261112-1a2b3c4d`。因此同一个 WebUI 账号在不同工作区、以及 QQ / WebUI / CLI 之间互不继承记忆；`store_memory` 与后台整理都写进当前会话的 scope，`search_memories`、`recall_archive`、`/memory archive recent` 也只读当前 scope（必要时回退旧格式）。开关在 `plugins/config/long_term_memory/config.yaml`：

```yaml
isolation:
  platform: true    # 前端之间隔离（web / qq / cli）
  workspace: true   # 工作区（目录）之间隔离
  legacy: true      # 升级前的旧格式 scope 是否仍可召回
  share_global: true  # scope=global 的公共记忆是否跨作用域注入
```

关掉对应项即退回「同人格共享」的旧行为。`legacy: true`（默认）保证升级后老记忆不“失踪”；新写入一律是新格式，确认旧记录不再需要后可设为 `false` 获得严格隔离（旧目录/旧原子将不再命中）。

#### 分层原话档案（日 / 小时 / 分钟）

原子库负责「要点卡」，会压缩、会衰减；同目录下另有一层**不压缩的原话档案**，用来在需要时翻到当时的原句：

```
data/plugin_data/long_term_memory/<人格ID>/archive/<scope>/
├── 2026-11-07.md              # 日索引：每个有内容的小时一行
└── 2026-11-07/
    ├── 18.md                  # 18 点的小文件
    └── 19.md                  # 里面按「## 19:18」切分钟节点
```

- 日索引长这样，一眼就能看出哪一段值得翻：`- 19 时 · 217 条 · 8 人 → 19.md`；
- 空分钟**不建节点**，文件里只有真正说过话的那几分钟；
- `scope` 与原子库一致（`group:<群号>` / `person:<QQ号>` / `web:*` / `global`），人格之间也不互通；
- **写入是纯文本追加，不调用任何模型，因此不消耗 token**；回想时先看日索引，再只读命中的那个小时文件；
- 启动时会把 `data/plugin_data/qq_adapter/chats/*.json` 里的历史聊天回灌进档案，按 `mid` 去重，可以反复执行；内部思考（`💭`）和工具调用记录（`🛠`）默认不写入；
- 新增两个工具：`recall_archive`（按日期 + 时间窗精确回想，如「昨天 19:18 那会儿」）与 `search_archive`（按关键词跨天翻原话）；用户说「刚才 / 上次 / 还记得」时会自动带出最近最多 600 字原文，其余时候不动用；
- `/memory archive [stats|recent [小时数]|search <关键词> [天数]|backfill|clean [天数]]` 可以在 CLI / QQ / WebUI 里直接查看与回灌。

配置项在 `plugins/config/long_term_memory/config.yaml` 的 `archive` 段：`enabled`、`backfill_on_startup`、`retention_days`（默认 0 = 永久保留）、`auto_inject`、`inject_max_chars`、`inject_max_hours`、`max_message_chars`、`include_noise`。

插件可以在自己的 `config.yaml` 里用顶层 `config_ui:` 段声明专属配置页（分组卡片 / 标签页、条件显示、自定义主题与作用域 CSS）。没有声明时仍使用自动生成的通用表单。详见 [docs/plugin-config-ui.md](docs/plugin-config-ui.md)。

### 🖼️ 富文本回复块（`Quote` / `Product`）

内置前端都会把回复里的两种**特殊代码块**渲染出来，而不是照原样显示（WebUI 是卡片，CLI 是面板 / 表格，QQ 是纯文本列表）：

**引用来源** —— 回答里用到的搜索结果与用户上传的文件（可混排）：

````
```Quote
search_results:Font configuration - ArchWiki ( https://wiki.archlinux.org/title/Font_configuration )
user_upload:/home/me/project/data/plugin_data/Web/uploads/report_5f0c9a5e0d6f4b0d9a2e6a1c3b7d8e9f.pdf
```
````

**变更文件** —— 本轮改动过的文件与 diff 行数（每行一个文件）：

````
```Product
- src/chat.py (diff:+12, -3)
- web/src/components/chat/Markdown.tsx (diff:+48, -11)
```
````

- 写作要求由 `src/reply_blocks.py` 注入系统提示词，插入位置在「角色设定」**之前**，并明确写着这是**输出格式约定、不属于角色设定**（角色可以决定语气词句，但不能改动围栏语法，否则前端解析不到）。内置前端都会收到：WebUI 会话（`web:*`）用「渲染成卡片」的措辞，CLI（`cli:*`）与 QQ（`qq:*`）用「渲染成紧凑纯文本列表」的措辞；未知前端不注入，免得收到自己显示不了的围栏。
- 相对地，程序启动时注入的 `## Basic Information`（"你是个运行在本机的 AI 助手"之类）只是**默认框架**：与角色设定冲突时（身份、称呼、语气、与用户的关系等）以角色设定为准。
- 解析统一在 `src/reply_blocks.py`（与 `web/src/lib/richblocks.ts` 同一套语义），三端只是画法不同：
  - **WebUI**：`richblocks.ts` + `RichBlocks.tsx` 渲染成卡片，流式输出时半截的块也会实时成卡片，未知行降级为灰色备注，普通代码块不受影响。
  - **CLI**：`src/renderer.py` 用 Rich 画成面板 / 表格——引用来源列出序号、标题、站点与链接，变更文件对齐显示 `+绿 / -红`，流式时半截的块边收边画。
  - **QQ**：发送前由 `render_plain()` 拍平成纯文本（`🔗 引用来源` / `📝 变更文件` + 无序列表），不会把 ```Quote 反引号发出去；拍平先于分段 / 合并转发，所以围栏不会被切成两条消息。
- `user_upload:` 的路径按上传目录的命名规则（`<原名>_<uuid>.<ext>`）还原出 `/api/files/<文件名>` 下载链接与原始文件名；不在上传目录里的路径只会显示成路径卡片，不会外泄任意本地文件。CLI / QQ 里上传文件只显示原始文件名（uuid 路径是噪音），其它本地路径则保留完整路径便于打开。
- 复制 / 导出回复时，这些块会被还原成普通 Markdown 列表（引用变成链接），不会把 ```Quote 原文塞进剪贴板。

### 🗂️ 配置档案（每群 / 每会话独立配置）

借鉴 AstrBot 的「独立配置文件」，每个会话都可以拥有一套**人格 / 插件 / 函数工具 / 主回复模型**配置。会话用 **UMO**（`platform:type:session_id`）标识，例如：

| 会话 | UMO |
| --- | --- |
| QQ 群 | `qq:group:123456` |
| QQ 私聊 | `qq:private:98765` |
| WebUI 会话 | `web:session:ab12cd` |
| 终端 CLI | `cli:local:default` |

**路由表**把 UMO（支持 `*` 通配，越具体越优先）映射到一个**档案**；未命中的会话使用**默认档案**（即全局 `config.json` + 全部插件 / 工具）。示例：

```
qq:group:123456  ->  群A档案
qq:group:*       ->  群默认档案
web:session:*    ->  客服档案
```

一个档案可独立覆盖六样东西（都可缺省，缺省即继承全局）：

- **人格**：`character_id` + `system_prompt`（可从现有人格一键导入）；
- **插件集**：`["*"]`（全部）/ `[]`（无）/ 插件名列表——被排除插件的工具与钩子对该会话不可见；
- **函数工具**：`null`（全部）/ `[]`（无）/ 工具名白名单——在插件集之上进一步限定暴露给模型的工具；
- **主回复模型（Main Model）**：指向另一个回复模型（api_key / base_url / model / params / timeout / max_retries / supports_vision），未填写的字段继承全局 `config.json` 的 `main_model`。人格仍由上一条决定，两者互不影响；UI 里对应「主回复模型」分区。
- **机器人名称（QQ）**：`bot_name`——该会话里机器人自己的显示名。影响 @ 提及机器人时的渲染，以及**引用消息 / 合并转发**中机器人作为发送者时的名字；留空则继承全局 `bot.nickname`（再没有就用平台名片 / 昵称）。唤醒词不受影响。
- **QQ 回复决策（Planner）**：独立启停决策模型、指向另一个决策模型（api_key / base_url / model）、决策历史条数与系统提示词、注入给它的只读工具清单（`tool_catalog`）、等待动作（`wait`），以及触发规则（私聊自动回复、群聊是否必须唤醒、回复必要性阈值、唤醒词）。决策模型默认**不 @ 人、不引用消息**：@ 只允许指向本轮消息的发送者，引用 id 必须出现在它看到的历史里，无效目标会被丢弃（避免 @ 错人）；QQ 消息 id 允许负数（NapCat/Lagrange 常见），引用不会因此失效。觉得群里 @ 得太频繁时，把 `decision.allow_at` 关掉即可只保留引用。/UI 里对应「回复决策（Planner）」分区。

存储位于 `data/config_profiles/profiles.json`（核心拥有，WebUI 与 CLI 共用同一份）。改动在该会话**下一轮对话自动生效**，无需重启——即使 QQ 适配器 / WebUI 已经建好了会话。

会话内的斜杠命令也按档案过滤：`/help` 只列出该会话启用的命令，`/tools`（`/funcs`）只列出启用的函数工具，`/plugins` 只列出启用的插件。`/help` 本身始终可用（便于查看当前档案下有哪些命令）。

> QQ 群若在档案里限制插件集，记得保留 `qq_adapter`，否则群发消息 / 表情等 QQ 工具会被隐藏（最终回复仍会正常发送）。

#### 🧠 Planner 看到「主模型能用的工具」，但自己不能调用

决策模型（planner）始终只输出那份 JSON，**不会拿到 OpenAI 工具定义，也没有工具循环**——否则它返回 `tool_calls` 会让 JSON 解析失败、回退到规则评分。取而代之的是一段**只读清单**：

- 每次决策前，把当前这个 QQ 会话真正可用的函数工具压成一行一个的紧凑清单，追加到 planner 的系统提示词末尾；
- 清单只跟随**当前配置里启用的插件**：插件被禁用后其工具不再注册，下一轮决策即消失；同时叠加会话档案的插件集 / 工具白名单、执行模式的白名单与工具来源、以及远程插件宿主的在线状态，和主模型实际拿到的工具保持一致；
- 每个工具只保留 `名字(参数名): 一句话说明`，可截断描述，并有总个数 / 总字符预算；超出预算的工具在字符还够时只列名字；
- planner 用它在 `direction` 里给建议，例如「先调用 web_search 搜索今天的天气，再简短回答」；真正执行的是主模型。

配置在 `plugins/config/qq_adapter/config.yaml` 的 `decision.tool_catalog`：

```yaml
decision:
  tool_catalog:
    enabled: true          # 关掉即完全恢复原提示词（省 token）
    source: plugins        # plugins = 只列插件工具；all = 也含核心内置工具
    only_enabled_plugins: true
    max_tools: 20
    max_description_chars: 60
    max_chars: 1000
    include_parameters: true
    priority: [web_*, "*search*", view_image, transcribe_*, kb_*, generate_image, sticker_*]
    exclude: []            # 支持通配符，如 ["qq_*", "execute_*"]
```

`priority` 里的工具优先占用详细说明的预算，其余工具排在后面、预算不足时只列名字；`exclude` 可以直接把不相关的工具（例如 `qq_*` 操作类）整体排除。

配置档案里可用 `planner.tool_catalog` 覆盖（例如给特别活跃的群单独关掉）。群聊越活跃、启用的工具越多，planner 的输入 token 越高；`--debug` 日志里的 `planner system prompt` 可以看到实际注入内容与大小。

#### ⏳ Planner 的「等待」动作（`action: "wait"`）

对话明显还没说完时（对方把一句话拆成几条、说着「我跟你说」就停了），立刻回复会打断，直接跳过又会丢掉话头。planner 因此多了一个动作：

```json
{"action": "wait", "wait_seconds": 30, "reply_after_wait": true,
 "direction": "等对方说完后接着问", "reason": "话没说完"}
```

`action` 取 `reply` / `skip` / `wait`；旧的 `{"reply": true/false}` 写法仍然兼容。选了 `wait` 之后：

- **先不发言**，把这一批消息挂起 `wait_seconds` 秒（缺省 30，会被钳制到 `min_seconds`~`max_seconds`，默认 5~120）；
- **新消息立即取消等待**：等待期间只要有人发言，定时器就取消，按新消息重新判断；被挂起的消息仍在「最近聊天记录」里，不会丢上下文。取消之后如果 planner 再次选择 `wait`，这次等待仍算在同一段连续等待里；
- **超时后再判断一次**：planner 会带着「你已经等了 30 秒、期间没有新消息」的提示重新判断。它可以继续 `action=wait`，可以 `action=reply` 主动开口（`direction` 写清要说什么），也可以 `action=skip` 保持沉默；等待后若确认发言，主模型的输入会提示「现在轮到你主动开口」，避免它误以为在回复某条不存在的消息；
- **等待不计入回复概率**（还没说话，不必掷骰子）；`/stop`、`/clear`、`/mute`、删除会话都会取消等待并重置连续等待计数；
- **可以连续等待，但不能过多**：同一段对话最多连续等待 `max_rounds` 轮（默认 3），累计不超过 `max_total_seconds` 秒（默认 180）；最后一轮如果剩余预算不够会被自动缩短，完全没预算则按沉默处理。真正的发言/沉默、`/clear`、`/stop`，或安静 `reset_seconds` 秒（默认 300）之后，计数重置；
- **省一次调用**：`replan: false` 时超时后不再询问 planner，直接按 `reply_after_wait`（true=主动发言 / false=沉默）执行。

配置在 `plugins/config/qq_adapter/config.yaml` 的 `decision.wait`：

```yaml
decision:
  wait:
    enabled: true
    default_seconds: 30   # 模型没给 wait_seconds 时使用
    min_seconds: 5        # 模型给的值会被钳制到这个范围
    max_seconds: 120
    max_rounds: 3         # 同一段对话最多连续等待几轮
    max_total_seconds: 180  # 同一段对话累计等待上限，0 = 不限
    reset_seconds: 300    # 安静这么久后重置计数，0 = 只在发言/清除后重置
    replan: true          # 超时后重新询问 planner；false 则按 reply_after_wait
```

档案级覆盖写在 `profiles.json` 的 `planner.wait`（结构与上面相同，和全局配置深合并）。QQ 面板的决策日志里，等待会记成 `action: "wait"`，`source` 为 `llm-wait`，理由里带「等待 30秒」；因为这一刻确实没有发送，预构建的面板徽章仍会显示成「跳过」，超时后真正发言会另记一条回复。

### 🧰 按需加载工具（延迟暴露 + `load_tools`）

把「所有工具 + 完整 JSON Schema」每个请求都发一遍，是 agent 回合里最贵的一笔固定开销，而大多数工具和当前这句话根本无关。工具系统因此改成 **延迟暴露（deferred exposition）**，结构对齐 Cherry Studio 2.2.2 的 `src/main/ai/tools/adapters/aiSdk/exposition`：

1. **先按 token 预算决定「延迟谁」**（`src/tool_exposition.py`，对应 Cherry 的 `shouldDefer.ts`）：
   - `threshold = context_window × threshold_pct%`，默认 10%（32k 上下文 → 3200 token）；
   - auto 池至少要有 `min_pool_tools` 个工具（默认 5），否则检索一次的往返成本永远收不回来；
   - 延迟节省的 token 还必须超过元工具的固定开销 `meta_overhead_tokens`（默认 500）。
   只有 `auto` 池超过以上门槛时才延迟；`always_defer` / `ToolDef.defer="always"` 的工具无视预算一律延迟，`never_defer` / `always_include` / `ToolDef.defer="never"` 一律内联。**小工具集因此完全内联**，不会为一次检索白付 token。
2. **系统提示词只描述被延迟的工具**（对应 `deferredTools.ts`）：`## Deferred tools` 一段给出检索用法 + 按插件分组的清单（`index_style` 可改成 Cherry 原样的「命名空间 + 数量」或旧的平铺列表）。没有工具被延迟时整段不注入，请求里也就没有 `load_tools`。
   这一段刻意只用 **纯 Markdown**（`**owner** (n tools)` + `- 工具签名`），不用 `<deferred-tools>` / `<groups>` 这类自定义标签：WebUI 等前端会把系统提示词按 Markdown 渲染，而一行以自定义标签开头会进入 HTML block，标签被吞掉、块内所有换行塌成一段，整份清单挤成一行。改成 Markdown 后，原始文本和渲染结果都是分行可读的（`tests/test_tool_discovery.py` 里有回归用例断言没有任何一行以 `<` 开头）。
3. **检索只命中延迟中的工具**（对应 `toolSearch.ts`）：`load_tools({ queries?, namespace?, verbose? })` 按名字 / 描述 / 插件名匹配，结果按插件分组。`queries` 是**字符串列表**：每个元素可以是工具名或一句关键词描述，一次调用可以同时要好几样能力（每个 query 独立打分，取工具的最好成绩）；省略或传空列表就是浏览目录；`verbose: true` 附带完整参数说明。旧的单数 `query`（字符串）仍然兼容，但不再出现在 schema 里。查一个**已经在工具列表里**的工具会直接回答「直接调用即可」，不会假装要重新加载。
4. **搜索即加载**（本项目的保留行为，等价于 Cherry Pi-durable 的 `deferred: true` + `tool_search`）：命中的工具被记到当前会话，**下一次模型请求**就出现在 `tools` 列表里，可以直接调用，不需要 `tool_invoke` 那一层间接调用。
5. **直接用也会记住**：模型若直接调用了一个尚未加载的工具，执行成功后自动加入列表，下一轮继续可用。
6. **会话级 + 可持久化**：每个 QQ 群 / 私聊、WebUI 会话、CLI 会话各自维护已加载工具集合；QQ 与 WebUI 会把集合写进会话文件，**重启后仍然直接可用**（已卸载 / 被档案或模式隐藏的工具会被自动剔除）。`/clear` 清空。工具的可用性仍跟随配置档案的插件集 / 白名单、执行模式、以及远程插件宿主在线状态，和 `/tools` 看到的一致。

配置在 `config.json` 的 `tools.progressive`（`config.json.template` 里有同样的默认值）：

```json
"tools": {
  "progressive": {
    "enabled": true,                    // false = 恢复「所有工具一次性全发」的旧行为
    "always_include": [],               // 常驻工具，例如 ["read_file", "web_search"]
    "max_index_tools": 60,              // 提示词里最多详细列多少个延迟工具（0 = 不限）
    "max_index_description_chars": 80,  // 单条说明截断长度
    "max_index_chars": 4000,            // 整段清单的字符预算（0 = 不限）
    "include_parameters": false,        // 清单里是否带参数类型（更贵）
    "max_search_results": 6,            // 一次 load_tools 最多加载几个
    "max_active_tools": 24,             // 每个会话最多记住多少个已加载工具（LRU）
    "index_style": "groups",            // groups（按插件分组）| namespaces（Cherry 原样）| names（旧平铺）
    "search_schema": false,             // 检索结果默认是否附带完整参数块
    "defer": {
      "strategy": "auto",               // auto（按预算，默认）| all（等价旧行为）| none（全部内联）
      "context_window": 32000,          // 用于计算阈值；填你模型的真实上下文
      "threshold_pct": 10,              // 延迟门槛 = 上下文 × 该比例
      "min_pool_tools": 5,              // auto 池小于这个数量就不延迟
      "meta_overhead_tokens": 500,      // 元工具自身的固定 token 开销
      "min_total_tools": 0,             // 工具总数低于这个值直接全部内联
      "never_defer": [],                // 永不延迟的工具名
      "always_defer": [],               // 无视预算一律延迟的工具名
      "defer_owners": []                // 这些插件名下的工具一律延迟（远程宿主 / 大型 MCP，不看预算）
    }
  }
}
```

- 想回到旧版「除 `load_tools` 外全部藏起来」：把 `defer.strategy` 设为 `"all"`；想彻底关闭：`enabled: false`。
- `context_window` 默认 32000（Cherry 的 fallback）。把它设成模型真实上下文，`auto` 策略才准；DeepSeek 这类 128k 上下文 + 少量工具时通常不会触发延迟，这是预期行为（延迟最终是为了省 token，不是为了藏工具）。
- `always_include` 与 `never_defer` 等价（都是「永远内联」），`always_include` 保留是为了兼容旧配置。
- `enabled: false` 时行为与旧版完全一致（`load_tools` 不再暴露），`/tools`（`/functions`）仍始终列出当前档案 / 模式下全部可用工具，方便排查。
- 日常 / 角色扮演这类 `persona_only` 模式默认也会注入，标题是 `## Internal tools`，并要求「不要向对方提起工具或这份清单」。但纯聊天模式通常不该让模型先做一次工具检索：给模式设 `inline_tools: true`（插件用 `ctx.register_mode(..., inline_tools=True)`，自定义模式写在 `data/modes/modes.json`）即跳过延迟暴露——该模式允许的工具直接进请求的 `tools` 列表，系统提示词里也就不再出现这段清单。日常模式已经这样配置。
- 子智能体（`sub_agents`）有自己的 system prompt、没有索引，因此仍拿完整工具列表，不受延迟暴露影响。
- `config.json` 只在启动时读取；改开关需要重启。插件启停、配置档案 / 模式切换、远程宿主上下线则在**下一轮**自动反映，无需重启。`--debug` 日志里的 `调用主模型: ... tools=N` 可以看到实际暴露的工具数量。

> 代价：需要新工具时多一次 `load_tools` 往返。如果某些工具几乎每轮都要用（例如 `read_file`、`web_search`），把它们放进 `always_include` / `never_defer`，既能直接调用，又不必为其余几十个工具付 schema 费用。

## 🧩 插件

### 内置插件

核心自带的插件只有以下这些：

| 插件 | 说明 |
| --- | --- |
| `shell` | 在工作区目录执行 Shell 命令 |
| `code_exec` | 执行 Python 代码、安装 pip 包 |
| `file_ops` | 文件读写、搜索与编辑 |
| `fetch_url` | 抓取网页并转为 Markdown（Playwright） |
| `image_viewer` | 图片查看：把本地图片附加给支持视觉的主模型（仅视觉模型启用） |
| `todo` | 代办事项：工作区级任务清单（`todo_write` / `todo_read` + `/todo` 命令） |
| `ask` | 向用户提问并等待回答（Ask，阻塞式，跨 CLI / Web / QQ） |
| `sub_agents` | 子智能体系统（自定义提示词 + WebUI 面板） |
| `admin` | 插件管理与系统信息 |

### 🎞️ 动图阅读（`gif_reader`）

主流视觉接口收到 GIF 时通常只取第一帧，模型看到的永远是动画开头。`gif_reader` 订阅核心
的 `image:expand` 钩子，把动画按时间轴等间隔拆成若干静态帧（默认 6 帧、单帧最长边
512px、JPEG），并在这些帧前注入一句提示，明确告诉模型「这是一段动画、下面按时间顺序
给出抽取的帧」。静态图片完全不受影响，原样透传。

- **全局生效**：QQ 图片 / 表情包、WebUI 上传、CLI、工具产生的图片，以及纯文本主模型
  交给视觉模型转述的路径，全部经过同一个钩子。
- **QQ 原生视觉**：主模型支持识图时，适配器也先过 `image:expand` 再把帧交给模型，
  并把「这是动图」的提示拼进当轮 prompt——表情包 GIF 不再只给模型看第一帧
  （`quoted_message.max_images` 限制的是原始图片数，展开的帧不受重复计数）。
- **纯文本主模型**：转述时把抽出的帧**一次性**（同一个请求、多张图）发给视觉模型
  （`describe_max_frames` 默认 4），只要求视觉模型输出**一条整体描述**，不逐帧分述；
  多图请求失败时才退化为只描述首帧，因此主模型不会再读到一串「第 N 帧：…」。
  `prompt` 自定义文案只作用于原生看图路径，转述路径使用内置的「已交给视觉模型」提示。
- **配置**：`plugins/config/gif_reader/config.yaml`（`max_frames` / `max_dim` /
  `jpeg_quality` / `platforms` / `prompt` 等）；`prompt` 留空使用内置中英文文案。
- 插件在 `on_load` 注册钩子，代码改动需重启主程序（WebUI 里启用/禁用插件即时生效）。

### 🧊 冷暴力 / 已读不回（`silent_treatment`）

在 QQ 会话里，角色可以自己决定「暂时不想理某个人」：模型在一次回复中调用
`silent_treatment` 工具（`action=ignore`、`user_id=<QQ号>`），之后适配器就不再回应这个人。
管理员也可以直接用命令管理：

| 命令 | 说明 |
| --- | --- |
| `/cold`（别名 `/silent`、`/冷处理`、`/冷暴力`） | 查看名单 |
| `/cold <QQ号> [silent\|cold] [分钟] [原因]` | 添加 / 覆盖规则（分钟留空=默认 30，`-1`=永久） |
| `/cold stop <QQ号> [global]` | 解除（默认本会话，找不到再退到全局） |
| `/cold clear [all]` | 清空本会话（`all`=全部） |

> `/silent` 是 `/cold` 的别名，作用于**某个人**；想让机器人在**整个聊天**里都不说话，
> 请用 QQ 适配器的 `/mute`（见下一节）。

- `silent`（默认）：完全不回，连 @ 和私聊也不回。
- `cold`：群里的普通闲聊一律不理；被 @ 或私聊时才冷淡地回一两个字。
- 适配器在 `qq:before_reply` 钩子里收到 `reply=false`，面板决策日志会记一条「冷处理：xxx」。
- 冷处理期间模型会收到「你正在无视谁、对方已经发了多少条」的提示，避免它回复别人时又顺手接话。
- 每轮 QQ 对话还会给模型一句轻提示（`prompt` 段可关），否则它可能想不起这个工具的存在。
- 安全阀：默认 30 分钟到期（可配最长时长 / 永久）；`give_in_after > 0` 时被无视满 N 条会
  自动解除，让角色「终于忍不住」回一句冷淡的话。
- 名单持久化在 `data/plugin_data/silent_treatment/targets.json`，配置见
  `plugins/config/silent_treatment/config.yaml`（WebUI 中有专属配置页）。

### 🤫 静默 / 黑白名单 / 触发概率（QQ 适配器自带命令）

QQ 适配器自己注册了这些管理员命令，用来在不改文件、不重启的情况下控制它的行为。
黑白名单与触发概率的修改会**写回** `plugins/config/qq_adapter/config.yaml`（只改对应那一项，
文件里的注释和其它配置原样保留），并立刻作用于运行中的适配器；静默状态则单独存在
`data/plugin_data/qq_adapter/silent.json`；工作区切换存在
`data/plugin_data/qq_adapter/workspaces.json`（见下一节）。

| 命令 | 说明 |
| --- | --- |
| `/mute` | 切换静默：第一次让机器人**完全不再回复**这个 QQ 聊天（包括 @ 和私聊），第二次恢复 |
| `/mute on` / `/mute off` / `/mute status` | 显式的进入 / 退出 / 查看状态 |
| `/blacklist`、`/whitelist` | 不带参数（或 `list`）时列出四个名单 |
| `/blacklist group add <群号>…` | 把群加入黑名单（`remove` / `rm` / `del` 移出） |
| `/blacklist user add <QQ号>…` | 把用户加入黑名单 |
| `/whitelist group add <群号>…`、`/whitelist user add <QQ号>…` | 同上，改的是白名单 |
| `/probability` | 查看全局触发概率、当前会话实际生效值与豁免设置 |
| `/probability 0.4`、`/probability 40%`、`/probability reset` | 设置 / 重置触发概率 |

- **静默按聊天生效**：`/mute` 只影响发送命令的那个群 / 私聊。静默期间消息照常记进面板
  聊天记录、并缓存在 `data/plugin_data/qq_adapter/silent.json`（重启不丢），**命令仍然可用**
  ——否则没法退出来。静默期间完全不调用主模型与 planner（不花 token、不回话），
  进入静默时正在生成的回合也会被中断（同 `/stop`），不会「说完这句再安静」。
- **恢复时自动召回**：`silent.recall_enabled`（默认 `true`）会把静默期间错过的消息整理成
  一条上下文消息追加进会话历史（默认 `system` 角色，与 `context_compactor` 的摘要一致），
  这样模型恢复后知道这段时间发生了什么，而不是直接对着一片空白接着聊。
  条数 / 字符上限见 `silent.max_recall_messages`（默认 100）与 `silent.max_recall_chars`
  （默认 4000，超出只保留最新部分并注明省略了多少条）。关掉它则只是开关静默。
- **和 `/cold` 的区别**：`/cold` 是「针对某个人冷处理」，`/mute` 是「整个聊天不出声」。
- **为什么叫 `/mute` 而不是 `/silent`**：`/silent` 早就被 `silent_treatment` 注册成 `/cold`
  的别名（对某个人冷处理）。命令表里「后注册的赢」，两个功能抢同一个词的结果是
  `/silent` 跑到了冷处理上。整场静默属于适配器级的操作开关（和 `/stop`、`/blacklist`
  一类），所以叫 `/mute`，中文别名 `/静默`。注册表现在遇到跨插件的同名/同别名会打一条
  WARNING（日志里能看到谁覆盖了谁），不会再悄悄失效。
- **黑白名单语义**：黑名单优先于白名单；**白名单为空表示不限制**。命令执行后会提示这一点
  （例如把白名单删空时会警告「现在所有群/用户都会放行」）。
- **触发概率**：`trigger.reply_probability`（0~1，1=不干预）。它在**决策之后**掷骰子，
  所以 planner（决策模型）和回复必要性评分两条路径都受同一个概率约束。直接 @、命中唤醒词、
  私聊默认豁免（`trigger.probability_exempt_direct`，避免随机忽略直接呼叫）；想完全不说话
  请用 `/mute`。命中概率跳过时，QQ 面板的决策日志会记一条「触发概率未命中」并注明原判定来源。
- 配置档案里的 `planner.trigger.reply_probability` 可以单独覆盖某个会话的概率，
  此时 `/probability` 会提示「本聊天不生效」。
- 四条命令都是 **admin** 权限：QQ 里需要在 `commands.admins` 名单内（群聊还受
  `require_at_in_group` 约束）；在 CLI / WebUI 里则天然可用。没有 `--qq` 启动时会回复
  「适配器未启动」。

### 🗂 每个 QQ 会话独立工作区（参考 AstrBot）

QQ 适配器默认让**每个群、每个私聊**都在自己的目录里运行（`workspace.mode: per_chat`）：

```
data/plugin_data/qq_adapter/workspaces/
├── group_1127922516/     # 这个群的工作区
└── private_1299168661/   # 这个私聊的工作区
```

- 两个会话互相看不到对方的文件；`shell` / `code_exec` 的 cwd、文件工具的相对路径都落在
  各自目录里。
- `context_compactor` 的「工作区会话摘要」按**作用域**（平台 + 账号 + 工作区）缓存与注入：
  QQ 群 / 私聊看不到 WebUI 的摘要，WebUI 也看不到 QQ 的；不同账号、不同目录之间互不可见。
  默认隔离开关在 `plugins/config/context_compactor/config.yaml` 的
  `workspace_digest.isolation`（`platform` / `account`，设为 `false` 才退回旧的「同目录共享」）。
  只有用 `/workspace use` 把多个**同平台、同账号**的会话显式指到同一个目录时，它们才会共享
  该目录的摘要。
- 长期记忆也按同样的三维隔离：记忆的 `scope` 是 `<会话>@<平台>:<工作区>`，换到另一个工作区或
  另一个前端后不会召回上一个环境里的记忆（`plugins/config/long_term_memory/config.yaml` 的
  `isolation.platform` / `isolation.workspace`，默认开启；`isolation.legacy` 决定升级前的旧
  格式记忆是否仍可召回）。
- 目录在收到第一条消息时自动创建；映射保存在
  `data/plugin_data/qq_adapter/workspaces.json`，重启后保持。
- 依赖工作区的数据也一并按会话隔离：`/todo` 待办清单（`data/plugin_data/todo/`）
  同样按工作区存放，所以 A 群的待办不会出现在 B 群。
- 在 QQ 面板删除一个聊天只删除聊天记录与会话历史，**不会删工作区目录里的文件**。
- 想恢复旧行为（所有会话共用项目根目录）：把
  `plugins/config/qq_adapter/config.yaml` 的 `workspace.mode` 改成 `shared`
  （`shared_root` 留空即项目根目录）。

管理员命令（默认 admin 权限，`/ws`、`/工作区` 是别名）：

| 命令 | 说明 |
| --- | --- |
| `/workspace` | 查看当前会话的工作区目录、来源（独立目录 / 手动指定 / 共享）、根目录 |
| `/workspace list` | 列出 root 下的所有目录，`*` 标记当前，注明哪些会话在用 |
| `/workspace use <目录名>` | 切到 root 下的某个目录（不存在会自动创建） |
| `/workspace use /abs/path` | 切到任意目录（`workspace.allow_custom: false` 时禁止） |
| `/workspace new <名字>` | 在 root 下新建目录并切过去 |
| `/workspace reset` | 回到本会话的默认独立目录 |
| `/workspace use group:1127922516 <目录>` | 从任意聊天里改**另一个**会话的工作区 |

- 切换**立即生效**：当前会话的 `ChatSession.workspace` 会更新，系统提示词里的工作区路径
  同步重建；历史消息不清空，模型从下一轮开始在新目录里工作。
- **升级提示**：旧版所有 QQ 会话都跑在项目根目录。升级后每条会话会得到一个空的新目录；
  如果某个会话还要用项目根（例如让它继续改这个仓库），在里面发一次
  `/workspace use /home/richard/Chiyuki_Agent-main-20261112` 即可。
- 这不是安全沙箱：工具仍以主程序用户身份运行，模型用绝对路径仍能访问别处。它隔离的是
  「默认落脚点」和摘要缓存；真要防不信任的人，请用独立进程 / 容器。

### 📺 B站工具箱（`bilibili`）

把独立项目 `bilibili-mcp` 的那套能力搬进插件体系（扫码登录、搜索、评论、字幕、弹幕、
热门 / 排行榜、用户、收藏夹、未读消息），并补上 MCP 没做的事：**把视频和音频真正下载到本地**。
下载链路参考 `Bili23-Downloader`：取 playurl → 分别下载 DASH 的画面与声音（CDN 必须带
`Referer`，否则一律 403）→ ffmpeg `-c copy` 无损合并成 mp4；纯音频模式直接落成 m4a。
1080P 及以上需要登录，4K / HDR / 杜比 / 8K 通常还需要大会员。

**登录**：对 AI 说「登录B站」，它会调用 `bili_login` 生成二维码并通过 `send_file` 发给你；
手机扫码确认后再调一次 `bili_login_check` 即可。凭证保存在
`data/plugin_data/bilibili/credential.json`（权限 `0600`），`/bili status` 查看登录状态，
`/bili logout` 退出登录。

| 工具 | 功能 |
| --- | --- |
| `bili_login` / `bili_login_check` | 扫码登录（返回二维码图片、轮询状态、成功后保存凭证） |
| `bili_check_credential` / `bili_logout` | 校验凭证 / 删除本地凭证 |
| `bili_search` | 搜索视频（综合 / 播放量 / 最新 / 弹幕排序） |
| `bili_video_info` / `bili_comments` / `bili_subtitle` / `bili_danmaku` | 视频详情、热门评论、字幕文本、弹幕列表 |
| `bili_download` | 下载视频或音频（见下） |
| `bili_hot_videos` / `bili_hot_buzzwords` / `bili_weekly_hot` / `bili_rank` | 热门、热搜词、每周必看、排行榜 |
| `bili_user_info` / `bili_user_videos` | UP主资料与投稿列表 |
| `bili_favorites` / `bili_favorite_content` / `bili_unread_messages` | 收藏夹与未读消息（需要登录） |
| `bili_crawl` | 批量采集：搜索 + 评论 + 字幕，适合做选题分析 |

**下载**：

```text
bili_download(target, kind="video", page=1, all_pages=false,
              quality="1080p", codec="avc", audio_quality="192k", live_output=false)
```

- `target`：BV号 / av号 / 视频链接 / `b23.tv` 短链；
- `kind`：`video`（mp4）或 `audio`（m4a；请求 `hires` 时存 flac）；
- `quality`：`360p`/`480p`/`720p`/`1080p`/`1080p+`/`1080p60`/`4k`/`hdr`/`dolby`/`8k`/`best`，
  请求的清晰度拿不到时自动退到可用的最高一档；
- `codec`：默认 `avc`（H.264，兼容性最好），也可选 `hevc` / `av1`；
- `all_pages: true` 一次下载全部分P，`live_output: true` 在工具卡片里实时显示进度；
- 默认顺带保存封面（`with_cover`），`with_danmaku: true` 还会存弹幕 XML；
- 文件落在 `data/plugin_data/bilibili/downloads/`（可用 `download.dir` 或环境变量
  `BILIBILI_DOWNLOAD_DIR` 覆盖），下载完自动通过 `send_file` 发给你
  （`download.auto_send` / `auto_send_max_mb` 控制，QQ 直接发文件，WebUI 给下载链接）。

依赖 `bilibili-api-python`（插件加载时自动安装）和系统里的 `ffmpeg`（`ffmpeg -version`
能跑即可）。没有 ffmpeg 时会保留 `_video.m4s` / `_audio.m4s` 两个分片而不是丢弃。
代码在 `plugins/bilibili/`，配置在 `plugins/config/bilibili/config.yaml`。
发布类功能（发动态、投稿、私信）没有搬过来，避免模型误操作。

### 📎 文件分享页（`file_share`）

除 `send_file` 工具外，`file_share` 还托管一个独立的文件服务器（默认 `0.0.0.0:8090`）。
浏览器打开 `http://<主机>:8090/` 就是 Vue 3 文件浏览页，视觉参考 AstrBot 后台：

- 顶部概览：文件总数 / 图片数 / 占用空间，跟随系统深浅色，也可手动切换；
- 工具条：按文件名搜索，按类型筛选（图片 / 文档 / 压缩包 / 音视频 / 代码），
  按时间 / 名称 / 体积排序，网格 / 列表两种视图；
- 文件卡片：图片缩略图、类型图标、大小与相对时间，支持预览、下载、复制链接；
- 预览弹窗：图片、PDF、音视频、常见文本 / 代码直接在页内打开，其它类型提示下载；
- 响应式：手机宽度自动变成两列卡片，筛选标签可横向滚动。

接口：`GET /api/files` 返回文件元数据（**相对 URL**，从 LAN IP / 反向代理访问也不会指向
`127.0.0.1`），`GET /f/{name}` 下载文件，`?inline=1` 只对图片 / 音视频 / PDF 内联展示。
配置了 `server.token` 后，**列表接口与下载都会校验 `?token=`**；页面会显示令牌输入框，
在 `plugins/config/file_share/config.yaml` 的 `server.token` 里查看令牌即可。

**QQ 里的 HTML 产物**：QQ 客户端打不开网页文件，所以 `send_file` 遇到 `.html/.htm` 时会
按 `html.qq_delivery` 处理 —— `both`（默认）先用无头 Chromium 整页截图发图，再把源文件
附上；`screenshot` 只发截图；`file` 只发源文件。截图失败会自动回退成发文件
（截图缓存在 `data/plugin_data/file_share/screenshots/`）。WebUI 与 CLI 不受影响：
WebUI 用内联预览卡片，CLI 仍由技能脚本自己打开浏览器。

`html.auto_send: true` 时更省事：`execute_shell` 之类工具的输出里出现**刚写好**的
`.html` 路径（`html-artifacts` 技能最后一步就会打印它），程序会直接按上面的方式投递，
不用模型再调一次 `send_file`。`html.auto_max_age` 控制「刚写好」的时效（默认 300 秒），
同一份文件 3 分钟内不会重复发送。

前端源码在 `plugins/file_share/web/`，构建产物提交在 `plugins/file_share/static/`，
普通使用无需 Node：

```bash
cd plugins/file_share/web
npm install
npm run build          # 产物输出到 plugins/file_share/static/
npm run dev            # 开发服务器 :5190，代理 /api 与 /f 到 :8090
```

插件默认全部自动加载，也可通过 `plugins/config/disabled_plugins.json` 禁用：

```json
{ "disabled_plugins": ["basic_rules"] }
```

### 远程插件宿主（跨设备）

插件/工具也可以注册到另一台机器上运行：本机只跑主程序与消息适配器，把吃配置的
插件（绘图、语音识别、代码执行、电脑控制……）放到常开设备上，通过 TCP 注册回来。
远程插件会像本地插件一样出现在 `/help`、配置档案、模式和 WebUI 插件列表里。

```bash
cp plugin_host.template.json plugin_host.json      # 在宿主机器上
export CHIYUKI_REMOTE_TOKEN="<随机长字符串>"
python -m src.remote.host_main --config plugin_host.json
```

主程序 `config.json` 里填 `remote_plugins`（`token` 支持 `${ENV}`），重启后用
`/remote` 查看状态、`/remote reconnect <id>` 重连。主机离线时远程工具会自动从模型
工具列表中隐藏，不会阻塞对话。

详见 [远程插件宿主文档](docs/plugin-host.md)。

## 🧑‍💻 插件开发

一个最小插件只需继承 `Plugin` 并实现 `on_load`：

```python
from src.plugin import Plugin, PluginContext
from src.tools import ToolDef

class MyPlugin(Plugin):
    name = "my_plugin"
    description = "我的插件"

    def on_load(self, ctx: PluginContext):
        def greet(name: str) -> str:
            return f"你好，{name}！"

        ctx.tool_registry.register(ToolDef(
            name="greet",
            description="向某人问好",
            parameters={
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
            handler=greet,
        ))
```

将文件放入 `plugins/` 目录即可被自动发现加载（单文件 `.py` 或包目录均可；依赖写进 `requirements.txt` 会自动安装）。

#### 配置文件与 Schema 自动生成

插件可以随包附一份 `config.schema.yaml`（也认 `config.schema.yml` / `config.schema.json`
/ `schema.yaml` / `schema.json`）：

```yaml
title: 我的插件
description: 一句话说明
fields:
  enabled:
    type: boolean
    default: true
    description: 是否启用插件
  server:
    type: object
    description: 管理页监听设置
    fields:
      host: {type: string, default: 0.0.0.0}
      port: {type: integer, default: 8080}
```

主程序在插件发现之前会检查 `plugins/config/<插件>/config.yaml`：不存在就按 schema 生成
一份**带注释**的默认配置（`description` 会变成 YAML 注释，WebUI 表单也拿它当提示）；
**已存在的文件永远不会被覆盖**。也可以手动执行：

```bash
uv run python -m src.config_schema            # 生成缺失的配置
uv run python -m src.config_schema --dry-run  # 只看会生成什么
```

`config_dir` 可覆盖配置目录名（默认与插件包同名，`web_ui` → `web`），`file` 可把目标改成
`config.json`。完整格式见 **[docs/plugin-config-schema.md](docs/plugin-config-schema.md)**。

支持的七种扩展点详见 **[docs/plugin-development.md](docs/plugin-development.md)**：

1. 工具注册（Tool Registration）
2. 命令注册（Slash Commands）
3. 事件钩子（Hooks）
4. 上下文注入（Context Injection）
5. 系统提示注入（System Injection）
6. CLI 参数（CLI Arguments）
7. 定时回调（Turn Interval Callbacks）

## 📚 文档

- [插件开发指南](docs/plugin-development.md)（[English](docs/plugin-development.en.md)）
- [自定义样式与脚本（WebUI）](docs/custom-styles-scripts.md)（[English](docs/custom-styles-scripts.en.md)）
- [WebUI 多账号与登录](docs/webui-accounts.md)
- [插件自定义配置界面（`config_ui`）](docs/plugin-config-ui.md)
- [插件配置 Schema 与自动生成](docs/plugin-config-schema.md)
- [工具结果可视化（Tool Views）](docs/tool-views.md)
- [远程插件宿主（Remote Plugin Host）](docs/plugin-host.md)
- [国际化（i18n）与文案提取脚本](docs/i18n.md)

## 📝 许可证

MIT
