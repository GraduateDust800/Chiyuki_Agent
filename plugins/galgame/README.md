# 视觉小说插件 · 缘结绘卷

住在 Agent 里的一整套 Galgame 前端：全屏舞台、对话框、选项分支、九格存档、
好感度、UI 音效与 BGM、用 `image_gen` 现场生成的背景/立绘，以及可自动朗读的
角色语音。

剧本自带三篇（猫宫千雪 / 白羽美优 / 未有），也可以在标题页「物语选择」里切换；
选项除了预设答案，还允许玩家**自己写一句**，由主模型接着把剧情写下去。

和「日常」「陪伴」模式不同，它不是聊天窗口里的一段文本，而是插件自己起一个
HTTP 服务，把 Vue 3 单页应用送到浏览器：可以全屏、可以给平板/手机开，也可以
在 Agent 忙别的事情时自己推进剧情。

---

## 快速开始

```bash
# 1) 构建前端（只需一次；改前端后重新构建）
cd plugins/galgame/frontend
npm install
npm run build          # 产物写入 plugins/galgame/static

# 2) 抓取《蔚蓝档案》音效包（约 20MB，落到 data/，不随仓库分发）
#    启动 Agent 后执行 /galgame fetch-audio，或：
python -m plugins.galgame.audio --fetch

# 3) 正常启动 Agent，然后打开：
#    http://127.0.0.1:8096/
```

端口占用时会自动顺延到下一个空闲端口（日志里会写明实际地址）；
用 `/galgame status` 随时查看当前地址、剧本、音效、绘图与语音状态。

> 音效包是《蔚蓝档案》(Blue Archive) 的原声素材，版权归 NEXON Games / Yostar。
> 仓库**不包含**这些文件，`--fetch` 只把它们下载到你本机的 `data/`（已被
> `.gitignore` 忽略），仅供个人本地游玩。没有音效包时会自动回落到程序合成的
> 提示音，游戏照常可玩。

---

## 剧本

| id | 标题 | 角色 | 默认音色 |
| --- | --- | --- | --- |
| `default` | 猫宫千雪 · 缘结绘卷 | 千雪（猫耳和风少女） | `yuanqishaonv` 元气少女 |
| `miyu` | 白羽美优 · 雨停之前 | 美优（亚麻色长发的同级生） | `qingchunshaonv` 清纯少女 |
| `weiyou` | 未有 · 凌晨一点的编译 | 未有（浅金双马尾、Shorin 造的人工生命） | `linjiameimei` 邻家妹妹 |

三篇各自有起点、选项、自由对话和结局，角色设定与立绘描述都写在剧本自己的
`character` 块里，互不串味。想加新篇，直接把 JSON 丢进 `plugins/galgame/story/`
即可，标题页会自动列出来。

---

## 界面

| 界面 | 说明 |
| --- | --- |
| 加载转场 | 黑幕 + 从底部浮起的猫耳光洞 + 樱花，进度条走完由猫影吞没屏幕 |
| 标题页 | 背景缓慢推近（Ken Burns），竖排落款、菜单、音效/语音/绘图状态 |
| 物语选择 | 列出全部剧本，点一下就换人换故事，不用重启 |
| 游戏页 | 背景交叉淡入、去背立绘站在对话框左下角、打字机对话框、好感度、自动/快进/朗读 |
| 玩家发言 | 选完选项（或自己写一句）后，对话框先显示「你」说的话，点一下才轮到对方回应 |
| 选项 | 编号卡片 + 好感度增减提示，支持 `1`~`9` 键；底部可自己写一句 |
| 自由对话 | `free` 节点交还主模型，带情绪标签，回车发送；可让 AI 出主意 |
| 面板 | 对话记录、九格存档 + 自动存档、设置（含语音克隆）、绘卷回廊 |

快捷键：`空格/回车` 推进，`L` 记录，`S` 存档，`A` 自动，`M` 静音，`Esc` 关闭面板。

---

## 每个剧本各过各的

三部物语共用一个前端，但进度、立绘和背景互不串味：

- **存档按剧本分目录**：`data/plugin_data/galgame/saves/<story_id>/1.json`。
  在千雪这边存到「存档 1」，切到未有那边「存档 1」是空的，两边互不覆盖；
  自动存档同理。旧版本留在 `saves/` 根目录的存档会被认领回它自己的剧本，
  不会混进别人的列表。
- **立绘按剧本取名**：绘制提示词前缀用该剧本 `character.name`（原来误用了
  全局默认角色，所以未有的立绘被画上了猫耳），且立绘缓存以
  `故事 + 表情` 为键，两个剧本就算描述一样也不会共用一张图。
- **立绘不带背景**：提示词只要求「上半身立绘 + 纯色幕布」，生成后由
  `sprite_cutout.py` 把幕布抠成透明 PNG；前端不再套卡片边框，而是把人直接
  摆在对话框左下角（文字自动让位），像《千恋＊万花》那种站位。
- **背景只在同一个剧本内复用**：近似背景去重不再跨剧本借用。

---

## 剧本格式

剧本是纯 JSON，放在 `plugins/galgame/story/<id>.json`：

```json
{
  "id": "default",
  "title": "猫宫千雪 · 缘结绘卷",
  "start": "prologue_1",
  "affection_max": 20,
  "character": {
    "name": "猫宫千雪",
    "display_name": "千雪",
    "address_user": "主人",
    "voice": "yuanqishaonv",
    "sprite_prompt": "银白色及腰长发，毛茸茸的猫耳……（立绘描述）",
    "persona": "给 AI 续写用的性格设定……"
  },
  "nodes": {
    "prologue_1": {
      "type": "line",
      "speaker": "千雪",
      "emotion": "smile",
      "text": "主人，你回来啦。",
      "bg": "bg_room",
      "bg_prompt": "日式宅邸的缘侧走廊，黄昏……（会交给 image_gen 作画）",
      "sfx": "bell",
      "next": "prologue_2"
    },
    "choice_1": {
      "type": "choice",
      "text": "你要怎么回应她？",
      "allow_custom": true,
      "options": [
        { "text": "在她身边坐下", "affection": 3, "next": "sit_1" },
        { "text": "（自由发挥）说点什么", "affection": 2, "dynamic": true }
      ]
    },
    "free_1": { "type": "free", "prompt": "随便聊聊天", "next": "chapter_2_1" },
    "ending": { "type": "end", "text": "—— 第一章 · 完 ——", "next": "prologue_1" }
  }
}
```

- `type`：`line` / `choice` / `free` / `end`（未知类型按 `line` 处理）。
- `emotion`：`normal smile happy shy sad surprised angry think love question
  sigh sweat awkward speechless disgust shock`，同时驱动立绘、情绪音效与语音语气。
- `sfx`：`click hover select confirm page error chime bell start heartbeat
  shock sigh question rain fireworks bgm`。
- `character.voice` 留空时使用配置里的默认音色；`character.persona` 会注入
  AI 续写的系统提示词，写得越像本人，接得越自然。
- 悬空的 `next` 不会让游戏崩掉，只在启动时往日志里写一条校验警告。

---

## 自由选项与 AI 续写

- 任何 `choice` 节点只要带 `allow_custom: true`，面板底部就会出现输入框；
  玩家写下的动作/话语会送到 `/api/branch`，由主模型写下一小段（2~4 句对白 +
  2~4 个新选项），然后原地接回剧情。
- 续写会带上剧本的 `character.persona`、最近 16 条对话、当前好感度、当前背景
  和上一句台词，所以角色不会突然失忆或串戏。
- 模型写出的台词必须是角色说出口的话；动作/神态交给 `emotion` 字段，最多允许
  句末一处括号补充。这样自动朗读不会念出「（点头）」。
- 生成结果会变成真正的 `dyn_*` 节点，写进
  `data/plugin_data/galgame/dynamic/<story>.json`，所以存档、重启、继续游戏都还在。
- 模型不可用 / JSON 解析失败时会退回到一段可继续的兜底剧情，不会卡死在输入框。
- 想清空某个剧本的即兴内容：`/galgame clear-branch`，或删掉对应的 json。

### 先看到自己说的话

不管是点预设选项、点 AI 给的主意，还是自己写一句，选完之后对话框都会先显示
一条「你：……」——就是刚才那句话/那个动作，点一下（或 `空格`）之后才切到对方的
回应。即兴续写在玩家读自己那句话的时候就已经在后台请求了，所以通常点第二下时
新剧情已经到了。续写失败时会把原来的选项放回来，不会让玩家对着空选项发愣。

自由对话面板同理：玩家的气泡立刻出现，对方的最新一句用打字机逐字浮现，读起来
是「你说完 → 她回你」，而不是两句话同时砸下来。

### 背景跟着剧情走

- 续写提示词会要求模型在换地点（走出房间、上屋顶、去便利店）或时间/天气变了
  （黄昏入夜、开始下雨）时给一句新的背景描述；同一个地点则把当前背景原样抄回来。
- 前端会把自己屏幕上的背景（`bg` / `bg_prompt`）一起发给 `/api/branch`，所以即使
  玩家是在 `choice` 节点即兴输入，模型也知道现在站在哪儿。
- 后端用字符二元组相似度判断「是不是同一个地方」：抄回来的描述（哪怕改了几个字）
  会直接沿用当前这张图，不再重新作图；真的换了地方才会生成新背景并淡入。
  两个开关：`branch.scene_change`（总开关）、`branch.scene_reuse_ratio`（相似度门槛）。
- 作图期间旧背景一直留在屏幕上，只在画好后交叉淡入，不是先黑屏再出现；顶部会显示
  「背景绘制中」。这一步确实比文字慢，所以建议保持 `autodraw.reuse_similar: true`：
  模型把同一间屋子换个说法时，直接复用最近一张同地点的图。

### 让 AI 想几个

自由对话和自定义选项中都有一个「让 AI 想几个」按钮（`POST /api/suggest`）：

- 让模型站在**玩家**这边，给出 3 条「此刻可以做的事」（温柔 / 调皮 / 大胆……），
  点一下就直接说出口，等于替玩家写好了自定义动作，再走同一条 `/api/branch` 续写。
- 提示词里带角色设定、当前台词、最近对话、好感度和已有选项，并明确禁止重复；
  生成的每条都限制在 22 字上下，避免把输入框塞满。
- 模型不可用、返回不出 JSON 时会有兜底建议（`branch.suggest.offline`），按钮不会
  变成「点了没反应」。想让角色完全不做即兴就不显示这个按钮，把
  `branch.suggest.enabled` 设为 `false` 即可。

---

## 角色语音（StepFun / tts 插件）

语音默认走**阶跃星辰 StepFun**，完全按开放平台文档实现；没有 Key 时自动回落到
项目里已有的 `tts` 插件（`provider: auto`）。

| 能力 | 接口 | 说明 |
| --- | --- | --- |
| 语音合成 | `POST /v1/audio/speech` | `model` / `input` / `voice` / `response_format` / `sample_rate` / `speed` / `volume` / `instruction` |
| 官方音色 | `GET /v1/audio/system_voices?model=…` | 连同 `voice-name`、描述、推荐场景一起取回 |
| 复刻音色 | `POST /v1/audio/voices` | `model` + `file_id` + `text`，生成可长期使用的音色 ID |
| 复刻试听 | `POST /v1/audio/voices/preview` | 不创建资产，返回 `sample_audio`（base64 WAV） |
| 已复刻列表 | `GET /v1/audio/voices` | 分页查询当前账号下的音色 |
| 文件上传 | `POST /v1/files` | `purpose=storage`，供复刻/试听使用 |

- **自动朗读**：台词出现时按 `emotion` 追加语气指导（害羞、惊讶、叹气……），
  同一句 + 同一个音色只合成一次，缓存在 `data/plugin_data/galgame/tts/`。
- **音色克隆**：设置 → 语音里可以直接录音或上传 5~18 秒的干净人声，先「试听克隆
  效果」，满意再「保存音色」；保存成功后音色 ID 记在
  `data/plugin_data/galgame/voices.json`，并出现在音色下拉框里。
- **按剧本换人**：每个剧本的 `character.voice` 决定用哪个音色；玩家在设置里选的
  音色优先级最高（留空 = 跟随剧本）。
- 界面上的「朗读」开关、音量滑杆、单句 🔴 按钮都可以单独控制；旁白不会朗读。
- StepFun Key 留空时会自动复用 `data/models/models.json` 里 StepFun 预设的 Key；
  Step Plan 用户把 `base_url` 改成 `https://api.stepfun.com/step_plan/v1` 即可。

---

## 自动绘图

- 复用 `plugins/config/image_gen/config.yaml` 的 `api_key / base_url / model`
  （也可在 `autodraw` 块里单独填，支持 `IMAGE_*` 环境变量）。
- 背景与立绘按 `kind + prompt` 的哈希永久缓存，同一幕/同一表情只花一次钱；
  立绘的 prompt 里带剧本自己的角色描述，换故事不会串立绘。
- 立绘只画人、不画背景：`autodraw.sprite_key_color`（默认 `#00b140` 绿幕）
  这个纯色会同时写进提示词和负向提示词，图片落盘前由本地抠图
  （`plugins/galgame/sprite_cutout.py`，Pillow + numpy）转成透明 PNG，并顺手
  吃掉发丝边缘的绿边。模型没照做（画了渐变/光斑背景）时自动放弃抠图、保留
  原图，只记一条日志。
- 背景多一层「近似复用」：最近 12 张背景里如果有 prompt 相似度超过
  `autodraw.reuse_ratio`（默认 0.72）的，直接拿来用，不再排队作图——
  AI 即兴剧情里同一个房间被换几种说法是常态。
- 生成在后台线程里进行，前端轮询任务状态；等待期间保留上一张立绘/渐变占位，
  不会卡住对话框。
- 启动时可在后台预生成前几幕背景与常驻表情（`autodraw.prefetch`）。
- 不同图片接口对采样参数支持不一（例如 seedream 不接受 `guidance_scale`），
  请求被拒时会自动降级参数重试，而不是丢掉这张图。
- 生成图保存在 `data/plugin_data/galgame/generated/`，标题页「绘卷回廊」里可回看。

---

## 配置

WebUI →「配置编辑 → 插件配置 → galgame」就是这个插件专属的设置页：文件末尾的
`config_ui:` 段把它排成六个标签页（服务 / 剧本与角色 / 角色语音 / AI 绘图 /
即兴续写 / 音效与音量），带开关、滑杆、标签列表和 JSON 编辑器，改完点保存即可，
`/galgame status` 或重启后生效。这个段只给 WebUI 看，插件运行时不会读它；删掉会
回退到自动生成的通用表单。

也可以直接编辑 `plugins/config/galgame/config.yaml`（结构见
`config.schema.yaml`，两者保持一致）：

```yaml
enabled: true
server:    { host: 0.0.0.0, port: 8096, open_browser: false }
story:     { default: default, replay_messages: 24 }
character: { name: 猫宫千雪, display_name: 千雪, address_user: 主人,
             sprite_prompt: "银白色及腰长发，猫耳……", voice: yuanqishaonv }
autodraw:  { enabled: true, use_image_gen_config: true,
             prefetch: true, prefetch_backgrounds: 4, prefetch_sprites: [normal] }
audio:     { use_blue_archive: true, bgm_volume: 0.35, sfx_volume: 0.6 }
tts:
  enabled: true
  provider: auto            # auto | stepfun | plugin
  api_key: ""               # 留空复用 models.json 里的 StepFun Key
  base_url: https://api.stepfun.com/v1
  model: stepaudio-3-tts
  clone_model: step-tts-2
  voice: yuanqishaonv
  auto_play: true
  cache_max: 600
branch:
  enabled: true
  max_nodes: 600
  context_messages: 16
  options: 3
  suggest: { enabled: true, count: 3 }   # 「让 AI 想几个」
```

`audio` 里的两个音量只是游戏内滑杆的**初始值**（写在
`data/plugin_data/galgame/settings.json` 里），玩家拖过之后以那边为准；
`audio.use_blue_archive: false` 会忽略已下载的音效包，只用合成提示音。
`tools: false` 只是不把 `open_galgame` 工具交给模型，`/galgame` 命令不受影响。

命令行参数：`--galgame-port`、`--galgame-host`、`--no-galgame`。

---

## 命令与工具

| 命令 | 说明 |
| --- | --- |
| `/galgame` / `/gal` / `/vn` | 显示前端地址 |
| `/galgame open` | 显示地址并尝试打开浏览器 |
| `/galgame status` | 剧本 / 音效 / 绘图 / 语音健康检查 |
| `/galgame voices` | 列出当前可用的官方与复刻音色 |
| `/galgame fetch-audio` | 下载蔚蓝档案音效包 |
| `/galgame clear-branch` | 清除当前剧本里 AI 即兴生成的剧情 |
| `/galgame stop` | 停止前端服务 |

工具 `open_galgame`（`action=open|status`）让模型在对话里直接把游戏地址递给玩家。

---

## 开发

```bash
cd plugins/galgame/frontend
npm run dev      # http://127.0.0.1:5199，/api 与 /assets 代理到 8096
npm run typecheck
npm run build
```

目录：

```
plugins/galgame/
├── __init__.py     插件入口、运行时、命令与工具
├── server.py       FastAPI + 静态资源 + JSON API
├── story.py        剧本加载 / 归一化 / 校验
├── story/          三篇剧本 JSON（default / miyu / weiyou）
├── autodraw.py     后台绘图队列（image_gen）
├── llm.py          free 节点 + AI 续写的提示词与解析
├── tts.py          StepFun 语音合成 / 官方音色 / 复刻 / 试听 / 缓存
├── audio.py        音效表、合成兜底、音效包下载
├── store.py        存档 / 设置 / 即兴剧情 / 生成图缓存
├── frontend/       Vue 3 + TypeScript + Vite 源码
└── static/         构建产物（由后端直接托管）
```

设计上参考了开源项目 [LingChat](https://github.com/SlimeBoyOwO/LingChat) 的交互
思路（加载转场、情绪音效、视觉小说布局），代码与界面均为独立实现，没有拷贝其
源码或静态资源。
