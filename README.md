# Chiyuki Agent（猫宫千雪）

带**推理摘要**和**可扩展插件系统**的本地 AI 智能体。默认角色是一只猫娘——猫宫千雪（Nekomiya Chiyuki），角色、模型、工具都可以通过配置自由替换。

终端 CLI、WebUI（React + HeroUI）、QQ 群聊（OneBot v11）三种前端共用一套内核；插件可在运行时启用、禁用与热重载。

## ⚠️ 关于这个项目

**这个项目是作者用 AI「Vibe coding」出来的。** 作者不是程序员，不太会写代码：需求、验收和排错是一点点试出来的，代码基本由 AI 生成，作者负责提要求、跑起来、看哪里不对再让它改。

所以：

- 能跑，也在自己机器上长期用着，但**不保证工程质量**——有些地方是「刚好能工作」，命名、抽象、边界情况未必讲究；
- 出问题欢迎开 issue / PR，作者会尽量跟，但可能没法像专业项目那样快速定位；
- 程序会读写文件、执行命令、访问网络，**请先看懂配置再运行**，不建议在存有重要数据、又没有备份的机器上直接跑。

如果这些你都能接受，欢迎拿去用、改、分享。

## ✨ 功能特性

- **推理过程可视化**：长思考被按段落切分，由独立的「摘要模型」实时总结成 `## Step N` 步骤，边思考边输出。
- **工具调用**：AI 可在对话中调用插件注册的工具，自动循环执行直到产出最终回答。
- **按需加载工具**：参考 Cherry Studio 的 `shouldDefer` / `tool_search`，按 token 预算决定哪些工具的 schema 延迟暴露，模型用 `load_tools` 检索后再加载——省下每轮的固定开销，工具集再大也不至于把上下文撑满。
- **联网检索**：`web_search` 默认以 Exa 语义检索为主（无需浏览器，返回正文高亮与发布日期），配逐条相关性过滤重排，结果不足或限流时再用百度补位并解析真实 URL（百度结果已剔除推广位、聚合卡片，并按 `baidu_blocked_domains` 屏蔽百家号/知道/文库/短视频/文档农场等低质站点）；`fetch_url` 打开网页并转成 Markdown。免费 Exa MCP 批量搜索偶发限流时可在 `web_search` 配置填 `exa_api_key`。可用 `scripts/eval_web_search.py`（数据集 `scripts/web_search_benchmark.json`）实测 Precision@5。
- **插件系统**：八种扩展点（工具、斜杠命令、事件钩子、上下文注入、系统提示注入、CLI 参数、定时回调、执行模式），支持运行时启用 / 禁用 / 重载，不必重启进程。
- **多前端、多工作区**：CLI 与多个 WebUI 会话可并发运行在不同目录（`ContextVar` 隔离）；QQ 默认给每个群、每个私聊一个独立工作区（参考 AstrBot）。
- **可视化管理面板**：仪表盘、会话、工作区、插件、模型、人格、配置档案、记忆、账号，以及系统控制（一键重启 / 停止 / 查看日志）。
- **严格的核心配置编辑器**：`config.json` 的字段、类型、范围和枚举写在 `src/core_config_schema.py` 里，WebUI 按它生成分组表单，保存前后端会再次校验；敏感字段不回传，未识别的键原样保留。
- **在线更新**：管理面板「关于」页自动比对 GitHub release / tag / 最新提交，用 Markdown 显示更新日志；确认后自动 `git pull`、同步依赖并重建 WebUI，完成后自动重启。
- **配置档案**：任意会话都能单独指定人格、插件集、函数工具集、主回复模型与 QQ 回复决策（Planner），下一轮对话自动生效。
- **执行模式**：内置 Build（完整权限）与 Plan（只读规划），插件也能注册自己的模式；本仓库的 `daily_mode` 提供纯角色扮演的「日常」模式。
- **人格级记忆隔离**：每个人格拥有独立的 SQLite / 向量 / 永久记忆目录，再按「平台 + 工作区」分 scope，不同前端、不同目录之间互不召回。
- **国际化**：核心层与所有插件的文案统一走 `src/i18n`，内置 `zh-CN` / `en`，缺条目自动回退。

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
│   modes      执行模式（Build / Plan / 插件自定义）            │
│   workspace  工作区上下文（ContextVar 隔离）                  │
│   i18n       国际化                                            │
│   updater    在线更新检查 / 一键自更新                         │
│   core_config_schema  核心配置的严格代码级 schema              │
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
├── config.json.template    # 主配置模板（模型、角色、语言）
├── pyproject.toml          # 项目元数据与依赖
├── setup.sh                # 一键部署脚本（uv + 拉取并构建 WebUI 前端）
├── src/                    # 核心框架
│   ├── chat.py             # 会话循环
│   ├── models.py           # 模型客户端
│   ├── stream.py           # 流处理 & 渲染
│   ├── summarizer.py       # 思考摘要
│   ├── plugin.py           # 插件系统
│   ├── tools.py            # 工具注册表
│   ├── commands.py         # 命令注册表
│   ├── permissions.py      # 命令权限（admin / public）
│   ├── modes.py            # 执行模式
│   ├── hooks.py            # 事件钩子
│   ├── workspace.py        # 工作区上下文
│   ├── vision.py           # 视觉辅助（图片转文字）
│   └── i18n/               # 核心层文案（zh-CN.json / en.json）
├── plugins/                # 功能插件（每个目录一个独立插件）
│   ├── shell/ code_exec/ file_ops.py fetch_url/ ...   # 内置工具类插件
│   ├── config/             # 各插件配置 & 禁用列表
│   └── i18n/               # 插件文案（plugins/i18n/<插件>/<语言>.json）
├── scripts/
│   └── fetch_webui.sh      # 拉取 WebUI 前端源码（独立仓库）并构建
├── web/                    # （运行时拉取，不在本仓库）WebUI 前端源码
├── data/                   # 运行时数据（工作区、插件数据、记忆）
└── docs/                   # 文档
```

## 🔧 环境要求

- Python ≥ 3.11（`.python-version` 指定 3.13）
- [uv](https://github.com/astral-sh/uv)（推荐，用于依赖管理与部署）
- Node.js ≥ 20 + npm（用来构建 WebUI 前端；`setup.sh` 会自动拉取前端源码并构建。不构建时 WebUI 回退到内置的旧版静态界面）
- 可选：Playwright Chromium（`fetch_url` 及 `web_search` 的浏览器兜底引擎需要；Exa 检索不需要浏览器）

## 🚀 快速开始

### 一键部署

```bash
./setup.sh
```

脚本会安装 `uv`、同步依赖，并在检测到 `npm` 时拉取 WebUI 前端源码（独立仓库）并构建。不想构建前端可以加 `--skip-web`。

### 手动安装

```bash
uv sync                                        # 安装依赖
uv run python -m playwright install chromium   # 可选，网页相关插件需要

bash scripts/fetch_webui.sh                    # 拉取 WebUI 前端源码并构建（需要 Node ≥ 20）
```

前端源码不在本仓库，由 `scripts/fetch_webui.sh` 从 [Chiyuki_Agent-WebUI](https://github.com/GraduateDust800/Chiyuki_Agent-WebUI) 克隆到 `web/`（已有则 `git pull --ff-only`），构建产物输出到 `plugins/web_ui/static/dist/`。想用自己的 fork：`CHIYUKI_WEBUI_REPO=<你的仓库地址> bash scripts/fetch_webui.sh`。改前端时可以在 `web/` 里 `npm run dev` 起 Vite 开发服务器（默认 5173，并把 API / Socket.IO 代理到 8080）。

跑测试：

```bash
uv run python -m unittest discover -s tests -v
```

### 配置

复制 `config.json.template` 为 `config.json`，填入你的模型信息：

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
  "summary_model": { /* 思考摘要用的模型，可选：更便宜 / 更快 */ },
  "vision_model":  { /* 主模型不支持图片时用于图片转文字，可选 */ }
}
```

> `params` 里可以写厂商私有字段（如 DeepSeek 的 `"thinking": {"type": "disabled"}`、Qwen 的 `"enable_thinking": false`）。这些字段不在 openai SDK 的签名里，程序会自动放进请求体的 `extra_body` 原样转发。
>
> `system_prompt`（以及人格页面、配置档案里的人格提示词）支持占位符，发送前自动替换成实际内容：`{CHARACTER_ID}`、`{BOT_NAME}`、`{USER}`、`{MODEL}`、`{MODE}`、`{WORKSPACE}`、`{DISTRO}`、`{DE}`、`{DATE}`、`{TIME}`、`{DATETIME}`、`{WEEKDAY}`、`{TIMEZONE}` 等（也可写成 `{{NAME}}`）；未知的占位符原样保留。
>
> 想让模型「按需深度思考」时启用 `thinking_gate` 插件（需同时打开插件配置的 `enabled` 与 `config.json` 的 `deep_thinking.enabled`）：它用另一个小模型判定当前问题要不要推理，平台拒绝某种写法时会自动换下一组候选参数。

### 运行

```bash
uv run python main.py                                   # 终端交互
uv run python main.py --no-thinking                     # 隐藏思考过程
uv run python main.py --config /path/to/config.json     # 指定配置文件
uv run python main.py --web --port 8080 --host 0.0.0.0  # WebUI（由 web_ui 插件提供）
uv run python main.py --web --no-web-auth               # 关闭登录（仅建议本机 / 可信内网）
```

首次打开 WebUI 会要求**创建管理员账号**（密码至少 6 位）。之后每个账号的会话、工作区、历史与附件下载互相隔离。

## 💬 使用

在 `>>>` 提示符后输入内容即可对话，CLI / WebUI / QQ 共用同一套斜杠命令。常用的几条：

| 命令 | 说明 |
| --- | --- |
| `/help`（`/h`） | 按插件分组列出可用命令；`/help <命令>` 查看单条用法 |
| `/mode` | 切换执行模式（Build / Plan / 插件自定义） |
| `/model` | 子命令：`list`（别名 `ls`/`all`）列出模型、`get_current`（别名 `current`/`now`）查看当前模型、`<模型名>` 切换（热更新，无需重启） |
| `/persona` | 列出并可切换人格库中的人格 |
| `/session` | 当前聊天的多份历史：`list` / `switch` / `new` / `delete` |
| `/history` | 查看当前会话的对话记录（分页） |
| `/status` | 状态报告：消息适配器、运行时、系统资源、用量 |
| `/stop` | 停止当前会话的全部任务（CLI 用 Ctrl+C） |
| `/clear`、`/exit` | 清空历史 / 退出 |

命令分 `admin` 与 `public` 两级权限，插件注册的命令默认只有管理员能用（`/help`、`/mode` 公开）；QQ 端的管理员在 `plugins/config/qq_adapter/config.yaml` 的 `commands.admins` 里配置。

生成过程中也可以继续输入，消息会排队并在当前回合结束后立刻发出；WebUI 的停止按钮是两段式（软终止 / 硬终止）。这些行为，以及日志归档、管理面板、账号系统、记忆分层、配置档案、工具按需加载与富文本回复块的细节，见 **[docs/usage.md](docs/usage.md)**。

## 🧩 插件

核心内置 Shell / Python 执行、文件读写、网页抓取、图片查看、待办、提问、子智能体与插件管理；`plugins/` 下还有一批功能插件：

| 插件 | 一句话 |
| --- | --- |
| `web_ui` | React 聊天界面 + 管理面板 |
| `qq_adapter` | OneBot v11 群聊接入（决策模型、静默、黑白名单、独立工作区） |
| `long_term_memory` | 原子记忆 + 向量检索 + 分层原话档案 |
| `knowledge_base` / `skills` | 知识库与技能包，各带独立管理页 |
| `image_gen` / `web_images` | 文生图 / 图生图（本地路径或 URL 参考图）/ 图片搜索 |
| `tts` / `voice_recognition` | 语音合成（GPT-SoVITS、StepFun 等）与语音转写 |
| `bilibili` | B站搜索、评论、字幕、弹幕与视频 / 音频下载 |
| `file_share` | 文件分享页，以及 QQ 里 HTML 产物的截图投递 |
| `galgame` / `waifu_mode` | 视觉小说式对话界面 / 陪聊模式 |
| `mcp_bridge` / `sub_agents` | MCP 桥接 / 子智能体面板 |
| `thinking_gate` / `context_compactor` | 按需深度思考 / 上下文压缩 |

插件默认全部自动加载，可用 `plugins/config/disabled_plugins.json` 禁用。每个带配置项的插件都在包目录里附带 `config.schema.yaml`，配置在 `plugins/config/<插件>/config.yaml`：首次启动会按 schema 生成一份带注释的默认值，已存在的文件不会被覆盖。

各插件的能力、命令与配置项见 **[docs/plugins.md](docs/plugins.md)**。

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

放进 `plugins/` 即被自动发现（单文件 `.py` 或包目录均可；依赖写进 `requirements.txt` 会自动安装）。可用的扩展点：

1. 工具注册（Tool Registration）
2. 命令注册（Slash Commands）
3. 事件钩子（Hooks）
4. 上下文注入（Context Injection）
5. 系统提示注入（System Injection）
6. CLI 参数（CLI Arguments）
7. 定时回调（Turn Interval Callbacks）
8. 执行模式注册（Modes）

插件可随包附一份 `config.schema.yaml`，主程序在加载前据此生成带注释的默认配置（已存在的文件永不覆盖），也可以手动执行 `uv run python -m src.config_schema` 补全缺失项；WebUI 里还能用 `config_ui:` 段声明专属配置页。完整说明见 **[docs/plugin-development.md](docs/plugin-development.md)**（[English](docs/plugin-development.en.md)）、[配置 Schema](docs/plugin-config-schema.md)、[自定义配置界面](docs/plugin-config-ui.md)。

## 🔗 相关仓库

- **[Chiyuki_Agent-WebUI](https://github.com/GraduateDust800/Chiyuki_Agent-WebUI)** — WebUI 前端源码（React + TS + Vite + HeroUI）。不在本仓库里，由 `scripts/fetch_webui.sh` 自动拉取并构建。

## 📚 文档

| 文档 | 内容 |
| --- | --- |
| [docs/usage.md](docs/usage.md) | 命令细节、排队与停止、管理面板、账号、记忆、配置档案、工具按需加载 |
| [docs/plugins.md](docs/plugins.md) | 各插件的功能、命令与配置 |
| [docs/plugin-development.md](docs/plugin-development.md) | 插件开发指南（[English](docs/plugin-development.en.md)） |
| [docs/plugin-host.md](docs/plugin-host.md) | 远程插件宿主（跨设备） |
| [docs/webui-accounts.md](docs/webui-accounts.md) | WebUI 多账号与登录 |
| [docs/tool-views.md](docs/tool-views.md) | 工具结果可视化渲染器 |
| [docs/custom-styles-scripts.md](docs/custom-styles-scripts.md) | 自定义样式与脚本（[English](docs/custom-styles-scripts.en.md)） |
| [docs/i18n.md](docs/i18n.md) | 国际化与文案提取脚本 |
| [docs/waifu-mode.md](docs/waifu-mode.md) | 陪聊模式（`waifu_mode`） |

## 📝 许可证

[MIT](LICENSE)
