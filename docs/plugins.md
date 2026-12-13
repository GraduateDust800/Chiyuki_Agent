# 插件

> 本文件是 [README](../README.md) 的插件详解：内置插件、动图阅读、冷处理、QQ 静默与
> 独立工作区、B站工具箱、文件分享页、远程插件宿主。插件开发请看
> [plugin-development.md](plugin-development.md)。

插件默认全部自动加载，也可通过 `plugins/config/disabled_plugins.json` 禁用：

```json
{ "disabled_plugins": ["basic_rules"] }
```

## 内置插件

核心自带的插件只有以下这些：

| 插件 | 说明 |
| --- | --- |
| `shell` | 在工作区目录执行 Shell 命令 |
| `code_exec` | 执行 Python 代码、安装 pip 包 |
| `file_ops` | 文件读写、搜索与编辑 |
| `web_search` | 网页搜索：必应 / 百度 / 搜狗，返回真实 URL（Playwright） |
| `fetch_url` | 抓取网页并转为 Markdown（Playwright） |
| `image_viewer` | 图片查看：把本地图片附加给支持视觉的主模型（仅视觉模型启用） |
| `todo` | 代办事项：工作区级任务清单（`todo_write` / `todo_read` + `/todo` 命令） |
| `ask` | 向用户提问并等待回答（Ask，阻塞式，跨 CLI / Web / QQ） |
| `sub_agents` | 子智能体系统（自定义提示词 + WebUI 面板） |
| `admin` | 插件管理与系统信息 |

## 🔍 网页搜索（`web_search`）与抓取（`fetch_url`）

两个插件共用一套 Playwright 浏览器管理（懒启动、崩溃自动重启、卸载时关闭），
都可以把 `browser_executable_path` 指到系统浏览器（Arch 用户可以填
`/usr/bin/chromium`，省掉 `playwright install`）。

### 搜索为什么不是简单抓个结果页

| 问题 | 处理方式 |
| --- | --- |
| 百度/搜狗结果里的 `href` 是自家跳转（`baidu.com/link?url=…`），模型拿不到真实来源 | 只发 HEAD（不支持时退回 GET），最多跟 3 跳解析成最终 URL；至少也会带上页面显示的站点名 |
| 同一篇文章被不同引擎、不同跳转重复返回 | 去掉 `utm_*` 等跟踪参数后按 URL + 标题去重，单域名默认最多 2 条 |
| 必应/百度被限流时会「正常返回」一屏和查询无关的结果 | 用查询词（ASCII 词 + 中文二元组）核对相关度，低于阈值就判该引擎失败、换下一个 |
| 冷启动时必应可能返回中间跳转页 | 校验搜索框内容是否还是本次查询，不符则重试一次 |
| 一次搜索要等三四个引擎 | 前一个引擎「条数够 + 相关度够强」就提前收工；结果按 `query` 命中词数排序 |
| 反复搜同一个词 | `cache_ttl`（默认 300 秒）内的相同查询直接复用 |

`source` 参数可取 `auto`（默认）、`bing`、`baidu`、`sogou`。`auto` 的顺序由
`engines` 决定，默认 `[bing, baidu, sogou]`——必应结果质量最稳，百度中文覆盖好，
搜狗最容易弹验证码所以只当兜底。

常用配置（`plugins/config/web_search/config.yaml`，WebUI 里也有表单）：

| 键 | 默认 | 说明 |
| --- | --- | --- |
| `engines` | `[bing, baidu, sogou]` | `auto` 的尝试顺序 |
| `default_source` | `auto` | 调用方没有指定引擎时用哪个 |
| `resolve_redirects` | `true` | 关掉会快一点，但结果是跳转地址 |
| `max_per_domain` | `2` | 同一域名最多保留几条 |
| `blocked_domains` | `[]` | 屏蔽指定站点（子域名一并命中），例如 `["csdn.net"]` |
| `cache_ttl` | `300` | 结果缓存秒数，0 表示不缓存 |
| `headless` | `true` | 关掉会弹出可见窗口，方便排查被拦截 |

搜索只返回「标题 + URL + 摘要」。需要正文时把 URL 交给 `fetch_webpage`：
它会执行 JS、去掉 `script/style/nav/footer/header/aside`、转成 Markdown，
并按 `max_fetch_bytes` 限制 PDF 的下载体积。

`fetch_url` 的 `block_images` 默认只拦图片/字体/媒体，**不拦 CSS**——不少站点
靠样式表判断「浏览器是否正常」，拦掉后反而只拿到一段「脚本未运行」的降级文案。

## 🎞️ 动图阅读（`gif_reader`）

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

## 🧊 冷暴力 / 已读不回（`silent_treatment`）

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

## 🤫 静默 / 黑白名单 / 触发概率（QQ 适配器自带命令）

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

## 🗂 每个 QQ 会话独立工作区（参考 AstrBot）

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

## 📺 B站工具箱（`bilibili`）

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

## 📎 文件分享页（`file_share`）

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


## 远程插件宿主（跨设备）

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

详见 [远程插件宿主文档](plugin-host.md)。

## 插件配置页（`config_ui`）

插件可以在自己的 `config.yaml` 里用顶层 `config_ui:` 段声明专属配置页（分组卡片 / 标签页、条件显示、自定义主题与作用域 CSS）。没有声明时仍使用自动生成的通用表单。详见 [plugin-config-ui.md](plugin-config-ui.md)。

没有声明 `config_ui` 时，WebUI 仍会按 `config.schema.yaml` 自动生成通用表单。

## 插件配置 Schema

所有**带配置文件**的内置插件都在插件包目录里附带一份 `config.schema.yaml`（`web_ui` 的配置是
JSON，所以 `file: config.json`）。它有两个作用：

- 首次启动、配置目录被删掉或新装插件时，自动生成一份带注释的默认 `config.yaml`；
- 让「配置编辑 → 插件配置」在没有 `config_ui` 时也有字段说明可看。

生成规则见 [`plugin-config-schema.md`](plugin-config-schema.md)。少数没有任何可调参数的纯工具插件
（`code_exec` / `shell` / `todo` / `sub_agents`）不附带 schema，因为它们没有配置文件可生成。
