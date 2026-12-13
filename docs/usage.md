# 使用与运行时行为

> 本文件是 [README](../README.md) 的细节展开，覆盖斜杠命令的全部行为、命令权限、
> 生成中排队与停止、日志、管理面板、WebUI 账号、长期记忆分层、配置档案，
> 以及工具的按需加载（`load_tools`）。想快速上手只需要看 README。

## 斜杠命令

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
| `/mute`（`/静默`）、`/blacklist`、`/whitelist`、`/probability`、`/workspace` | QQ 适配器命令：静默、黑白名单、触发概率、每个群 / 私聊的独立工作区（见 [插件文档](plugins.md) 的「静默 / 黑白名单 / 触发概率」「每个 QQ 会话独立工作区」） |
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
（见 [插件文档](plugins.md) 的「每个 QQ 会话独立工作区」与 `workspace_digest.isolation`）。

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

## ✍️ 生成中继续输入（抢占式排队）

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

## 🔐 命令权限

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

## 🛠️ 管理面板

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
| 配置编辑 | **核心配置**（`config.json`，由代码中的严格 schema 生成，保存前做类型 / 范围 / 枚举校验）、各插件配置文件与自定义样式/脚本；插件可用 `config_ui` 声明专属配置页 |
| 记忆管理 | 原子记忆与永久记忆的检索、新增、删除 |
| 账号管理 | 账号列表、建号、改角色、禁用、重置密码、删除，以及自助注册开关 / 邀请码 / Cookie 有效期（仅管理员） |
| 系统控制 | 进程 PID / 启动时间 / 运行时长、**一键重启**与停止、运行日志尾部（可自动刷新） |
| 关于 | 版本、运行环境、文档链接，以及**检查更新 / 一键更新**（Markdown 更新日志、确认后自动拉取并重建前端） |

聊天页顶栏也放了一个电源图标的**重启**快捷键（带二次确认），不必先进管理面板。

### 核心配置编辑器

「配置编辑 → 核心配置」不是按 YAML 结构自动生成的表单，而是一个**写在代码里的严格 schema**
（`src/core_config_schema.py`）：每个字段的类型、范围、枚举、是否必填、是否敏感都在 Python
里声明，保存时后端会再校验一遍，非法值不会落盘。分组页覆盖：

- 基础：界面语言、思考摘要；
- 主模型 / 摘要模型 / 视觉模型：Key、Base URL、模型名、角色、系统提示词、生成参数、超时、重试；
- 深度思考：开 / 关参数组合；
- 工具与渐进披露：索引样式、预算、延迟策略；
- 远程插件：宿主列表（增删条目，`plugins` / `hooks` / `artifacts` / `tls` 高级块用 JSON 编辑）；
- 命令权限：公开 / 管理员命令列表。

API Key、远程宿主 token 等敏感字段**不会回传到浏览器**：输入框显示「已设置」，留空保存即保持原值。
未在 schema 中声明的顶层键会以警告形式列出，并在保存时**原样保留**，不会被旧版本编辑器悄悄删掉。

### 软件更新

「关于」页会自动检查 GitHub 上的新版本（优先 release，其次 tag，最后比较默认分支的最新提交），
有更新时弹出更新窗口，用 Markdown 渲染发布说明 / 提交列表。点「立即更新」后后端在后台执行：

1. `git pull --ff-only`；
2. `uv sync`（有 `uv` 时）；
3. `bash scripts/fetch_webui.sh`（更新前端源码并重新构建）。

进度与日志会实时显示在窗口里；完成后前端自动请求重启，重启期间由全屏遮罩提示。也可以手动执行
`bash scripts/self_update.sh`。本地有未提交改动、不是 git 仓库或没有 npm 时，更新会失败或跳过前端
构建，并在窗口里给出原因。

### 前缀缓存命中统计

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

> 安全提示：WebUI 自带账号系统（见 [`webui-accounts.md`](webui-accounts.md)），
> 未登录的 HTTP 请求与 Socket.IO 握手都会被拒绝，管理接口只对管理员开放。
> 但**其它插件自带的管理页**（见下表）只校验各自的 token，模型工具也仍以主程序
> 用户身份运行 —— 因此请只在本机或可信内网暴露这些端口，公网部署请套 HTTPS 反向代理。

### 多账号与登录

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

### 各插件管理页的 IP / 端口 / 令牌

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

## 模型热更新与长期记忆

模型设置里修改「主模型」会立即热更新到运行中的客户端；摘要 / 视觉模型与核心配置在重启后生效。人格存储位于 `data/plugin_data/Web/personas.json`，首次使用时会从 `config.json` 自动导入当前角色。

### 记忆按人格隔离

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

### 分层原话档案（日 / 小时 / 分钟）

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

## 🖼️ 富文本回复块（`Quote` / `Product`）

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

## 🗂️ 配置档案（每群 / 每会话独立配置）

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

### 🧠 Planner 看到「主模型能用的工具」，但自己不能调用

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

### ⏳ Planner 的「等待」动作（`action: "wait"`）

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

## 🧰 按需加载工具（延迟暴露 + `load_tools`）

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

## 工具卡片的流式预览与实时输出

工具调用结果不再一律显示原始 JSON：常见工具会渲染成专门的卡片（天气、路线、
地点、终端、文件读写与搜索、网页、图片网格、记忆/知识库），无法识别的工具回退
到可折叠的 JSON 树。想加新的渲染器见 [tool-views.md](tool-views.md)。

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

### 流式渲染的字符上限

WebUI 的额外配置在 `plugins/config/web/config.json`，其中 `streaming_limits` 控制流式预览的字符上限（设为 `0` 表示不限制）：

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

## 日志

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

