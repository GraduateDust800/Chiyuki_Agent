# 视觉小说插件 · 缘结绘卷

住在 Agent 里的一整套 Galgame 前端：全屏舞台、对话框、选项分支、九格存档、
好感度、UI 音效与 BGM、用 `image_gen` 现场生成的背景/立绘，以及可自动朗读的
角色语音。

剧本自带四篇（猫宫千雪 ×2 / 白羽美优 / 未有），也可以在标题页「物语选择」里切换；
选项除了预设答案，还允许玩家**自己写一句**，由主模型接着把剧情写下去，甚至由 AI
顺着当下的气氛生成结局。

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
| `chiyuki_sunny` | 猫宫千雪 · 晴日拾光 | 千雪（晴天 · 日常线） | `yuanqishaonv` 元气少女 |
| `miyu` | 白羽美优 · 雨停之前 | 美优（亚麻色长发的同级生） | `qingchunshaonv` 清纯少女 |
| `weiyou` | 未有 · 凌晨一点的编译 | 未有（浅金双马尾、Shorin 造的人工生命） | `linjiameimei` 邻家妹妹 |

四篇各自有起点、选项、自由对话和结局，角色设定与立绘描述都写在剧本自己的
`character` 块里，互不串味。想加新篇，直接把 JSON 丢进 `plugins/galgame/story/`
即可，标题页会自动列出来；也可以让 AI 自己写（见下方「AI 自己写剧本」），它写的
剧本保存在 `data/plugin_data/galgame/stories/<id>.json`，同样会出现在标题页里。

`chiyuki_sunny` 是一条纯日常线：从晴天上午的早饭开始，晒被子、逛商店街、看夕阳，
不制造冲突也不赶进度。它同时开启了 **AI 结局生成**（见下），所以走到哪儿都可能
由模型顺着当下的气氛收束。

---

## 界面

| 界面 | 说明 |
| --- | --- |
| 加载转场 | 黑幕 + 从底部浮起的猫耳光洞 + 樱花，进度条走完由猫影吞没屏幕 |
| 标题页 | 背景缓慢推近（Ken Burns），竖排落款、菜单、音效/语音/绘图状态 |
| 物语选择 | 列出全部剧本，点一下就换人换故事，不用重启 |
| 游戏页 | 背景交叉淡入、柚子社式舞台立绘（表情差分切换 / 左中右站位 / 说话人高亮呼吸）、打字机对话框、好感度、自动/快进/朗读 |
| 玩家发言 | 选完选项（或自己写一句）后，对话框先显示「你」说的话，点一下才轮到对方回应 |
| 选项 | 编号卡片 + 好感度增减提示，支持 `1`~`9` 键；底部可自己写一句 |
| 自由对话 | `free` 节点交还主模型，带情绪标签，回车发送；可让 AI 出主意 |
| 面板 | 对话记录、九格存档 + 自动存档、设置（含语音克隆）、绘卷回廊（立绘 / CG / 背景 / 场景回顾） |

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
  `sprite_cutout.py` 把幕布抠成透明 PNG；人直接站在舞台上，对话框叠在
  立绘下半身前面（柚子社式）。
- **表情差分用图生图派生**：只有 4 套差分（`normal / smile / sad / surprised`，
  `autodraw.prefetch_sprites` 可调）。先画 normal 并把抠图前的原图存成
  `.ref` 边车文件，其余差分以它为参考图走 image-to-image（Ark `image`
  参数），同一张脸只换表情；台词里的 16 种情绪标签由前端
  `diffOf()` 映射到最近的差分，TTS 与气泡仍用原始标签。模型拒绝参考图时
  自动回退纯文生图，参考图不在缓存里会先同步补画一张。
- **站位与明暗**：台词节点可写 `"position": "left|center|right"`（省略沿用
  上一句），说话的人全亮、听的人压暗，旁白 `narration` 与 CG 时立绘退场，
  待机时有轻微呼吸浮动。
- **背景只在同一个剧本内复用**：近似背景去重不再跨剧本借用。

## 存档自带「这一帧」

存档不只记到哪一句，还记着玩家此刻看到的那幅画：

```json
"scene": {
  "bg": "bg_street",            // 场景键，用来判断「还是同一个地方」
  "bgPrompt": "日本小镇的商店街，午后晴天…",   // 画面描述，图没了就按它重画
  "bgUrl": "/assets/generated/pinned/bg_afe3bfc9.png",
  "cg": true,                   // 这一帧是 CG（人物画在图里，立绘退场）
  "cgUrl": "/assets/generated/pinned/cg_51d0ab77.png",   // CG 自己的图
  "cgPrompt": "雨中的站台，千雪回头…",   // 这张 CG 没了就按它重画
  "sinceCg": 3,                 // 距上一张 CG 多少幕（给模型打节奏）
  "sprite": { "smile": "/assets/generated/pinned/sprite_a7c9.png", "...": "…" },
  "spriteActive": "smile",      // 存档那一刻摆着的表情
  "music": "rain"               // 当时的配乐
}
```

- **图片会被「钉住」**：生成图本来是缓存，`autodraw.max_images` 会按时间淘汰旧图。
  所以 `/api/save` 落盘前会把这张存档用到的背景 / CG / 立绘硬链接（不行就复制）
  到 `data/plugin_data/galgame/generated/pinned/`——淘汰逻辑只看顶层文件、不看
  子目录，于是存档自己的图不会被清掉，也不会因为重复保存而翻倍占盘。
- **读档时先点验再上屏**：`/api/save/load` 会清掉已经不存在的图片 URL（保留
  `bgPrompt` / `cg` / 表情名），前端再用 `Image` 逐个探活；死了的图会按原来的
  描述重画一张，而不是给你一块黑屏。
- **旧存档照样能读**：没被钉过的 URL 只要能打开就照原样显示，读一次之后
  下一次自动存档就会把它钉住。

## 走到结局，整段剧情收进「场景回顾」

存档只带最近 200 句，而且会被下一轮覆盖——「再读一遍」之后，刚玩完的那段
故事就没处找了。所以**一个剧本走到结局（剧本自带的结局，或点「结局」手动
收束）时，前端会把这一整轮归档**：

- 存到 `data/plugin_data/galgame/replays/<story_id>/<id>.json`，按剧本分目录；
  内容是完整对话记录（内存里最多保留最近 2000 句）、结局标题与台词、
  好感度 / 幕数 / 用时、每一次转场（场景键、画面描述、当时的背景与 CG）。
- 用到的背景 / CG 和存档一样被「钉住」到 `generated/pinned/`，不会被
  `autodraw.max_images` 淘汰掉。
- 结局那一幕的图如果还在画，画好后会自动补进同一条回顾（同一个 id，覆盖
  而不是多存一份）。读档读到一个停在结局上的存档不会重复归档。
- 关掉浏览器再从存档继续的剧情，归档里带的是存档保留的那部分。

标题页「绘卷回廊」分成四页：**立绘 / CG / 背景**（按文件名前缀
`sprite_` / `cg_` / `bg_` 自动归类）和**场景回顾**。点开一段回顾，可以按
当时的场景逐幕重读：画面切换处插入那一幕的背景或 CG，顶部是这一轮的
「前情提要」；不想要的回顾可以删除。结局画面上的「场景回顾」按钮直接进这一页。

每个剧本默认保留最近 30 段（`replay.max_keep`），`replay.enabled: false`
可以关掉归档。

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
- `action`（可选）：这一句同时发生的小动作/神态，显示在对话框上方，**不会被朗读**。
- `delivery`（可选）：这一句的配音指示（语气 / 语速 / 气息），只在 StepFun
  `stepaudio-2.5-*` / `stepaudio-3-*` 下生效，其他语音服务会忽略；玩家看不到。
- `music`：`theme` / `rain` / `festival` / `silence`，切换 BGM；留空表示沿用上一幕。
- `narration: true`：这一行是第三人称旁白（不更新立绘、不朗读）。
- `cg: true`：这一幕的画面里已经画了人物（一张 CG），舞台上不叠加立绘。
  写 JSON 剧本时可以直接用，AI 即兴生成的 CG 节点也会自动带上这个标记。
- `cg_prompt`（可选）：这张 CG 自己的提示词。用来让 CG 出现在**不换场景**的地方
  ——背景留在下面，插画单独一张图；留空时 CG 用的就是 `bg_prompt`。
- `cg_hold`（可选，AI 续写自动维护）：这张 CG 已经连续停留几幕，到
  `branch.cg_max_hold` 就自动退场。手写剧本一般不用管。
- `finale: true`：标在一段剧情的自然收束点。模型续写到这个节点时，可以选择
  把故事收成一个结局（见下面的「结局生成」）。
- `ending`（剧本级，可选）：开启 AI 结局生成。`enabled` 打开后，剧本里的
  `finale` 节点、或超过 `after_lines` 幕之后，模型可以自己决定收束；`hint`
  是收束时的基调（比如「日常线不要制造冲突」），`fallback` 是模型不可用时
  点「结局」用的兜底文字。
- `character.voice` 留空时使用配置里的默认音色；`character.persona` 会注入
  AI 续写的系统提示词，写得越像本人，接得越自然。
- 悬空的 `next` 不会让游戏崩掉，只在启动时往日志里写一条校验警告。

---

## 文本模型与生成参数

自由对话（`free` 节点）、AI 即兴续写、选项细化与「让 AI 想几个」共用同一个文本模型。
默认跟随 `config.json` 的 `main_model`，也可以在 `plugins/config/galgame/config.yaml`
的 `llm` 块里单独指定（WebUI「插件配置 → galgame → 文本模型」有同样的表单）：

```yaml
llm:
  # follow_main = 跟随主模型（默认）
  # preset      = 使用 data/models/models.json 里的模型预设 id
  # custom      = 使用下面填的 api_key / base_url / model
  provider: follow_main
  preset: ""
  api_key: ""
  base_url: ""
  model: ""
  # 合并到所选模型自带 params 之上；值为 null 的键会被删掉
  params:
    temperature: 0.8
    max_tokens: 4096
    thinking: null            # 去掉主模型继承来的 thinking
    reasoning_effort: null
  timeout: 0                  # 0 = 跟随模型本身
  max_retries: null           # 留空 = 跟随模型本身
```

- `preset` 填的是「模型切换」里的 id（例如 `main` / `summary` / `step-5`）；
  找不到时会写一条 warning 并回落到主模型，不会让游戏离线。
- 与聊天里的 `/model` 切换互不影响：这里选的是固定的。
- `llm.params` 是**覆盖**而不是替换：只写想改的那几个键，其余仍沿用模型自带参数；
  某个键写成 `null` 表示删掉它（例如不想让 galgame 走深度思考）。
- 在 WebUI 里改完点保存即时生效，不需要重启；`/galgame status` 会显示当前实际使用的
  文本模型（名称 · 来源，以及回落 warning）。`/api/bootstrap` 的 `llm` 字段也会带上
  模型名与来源（不包含 API Key）。

---

## 自由选项与 AI 续写

- 任何 `choice` 节点只要带 `allow_custom: true`，面板底部就会出现输入框；
  玩家写下的动作/话语会送到 `/api/branch`，由主模型写下一小段（2~4 句对白 +
  2~4 个新选项），然后原地接回剧情。
- 续写会带上剧本的 `character.persona`、最近 16 条对话、当前好感度、当前背景
  和上一句台词，所以角色不会突然失忆或串戏。
- 模型输出的是一个完整的 JSON「小场景」，而不是一段散文：

  ```json
  {
    "narration": "可选的第三人称旁白，承接玩家的行动与场景变化",
    "characters": [
      { "name": "千雪", "emotion": "smile", "action": "把茶杯推到你面前" }
    ],
    "lines": [
      { "speaker": "千雪", "text": "先暖暖手吧。", "emotion": "smile",
        "action": "指尖擦过杯沿", "delivery": "轻声，尾音发软", "sfx": "page" },
      { "speaker": "千雪", "text": "外面好像更冷了。", "emotion": "think" }
    ],
    "music": "rain",
    "options": [{ "text": "把杯子捧在手心", "affection": 2 }],
    "scene": {
      "description": "背景描述；不换场景就原样复制【当前背景】",
      "characters": []
    },
    "cg": {
      "description": "整幅插画的画面：人物姿态 + 环境 + 光线 + 构图",
      "characters": [
        { "name": "千雪", "action": "回头朝镜头挥手", "position": "中景偏左" }
      ]
    },
    "prompt": "给玩家的提示，一句话",
    "ending": false,
    "ending_text": ""
  }
  ```

  `scene` 也可以直接写成一个字符串（等价于只给 `description`、画面里没有人）。
  `cg` 不画时写 `false` 或直接省略。

  `narration` 会先变成一条「旁白」节点；`characters` 描述在场角色与姿态；
  `lines[].text` 才是会被朗读的台词，动作/神态单独放在 `action` 里，所以自动朗读
  不会念出「（点头）」。`music` 可选 `theme` / `rain` / `festival` / `silence`，
  留空表示保持当前配乐。
- `action` 和 `delivery` 都是**可选**的：
  - `action` 只在那一句真的伴随动作时才写。同一幕里重复的动作会被解析层直接丢掉，
    配角在 `characters` 里的姿态只会补给他的第一句——所以不会出现「每句都换个动作」
    或者「一句话说三遍同一个动作」。
  - `delivery` 是给配音模型的逐句指示（语气 / 语速 / 气息 / 停顿，15 字以内），
    不会被朗读、也不会显示在对话框里。它只会发给**支持自然语言指令的 StepFun
    TTS 模型**（`stepaudio-2.5-*` / `stepaudio-3-*`），由 `tts.line_instruction`
    开关控制；走 `tts` 插件或旧模型时会安静地丢掉。缓存键包含这段指示，所以同一句
    换一种念法会各存一份。
- 旁白和配乐都可以在配置里关掉：`branch.narration`、`branch.music`
  （默认都开启）。关掉旁白后，模型仍会照常写台词与动作。
- **背景 vs CG**：默认只画纯背景，角色由立绘表现（否则会画出两个她）。
  值得一张完整插画时，模型写 `cg`（`description` + `characters`），这张图整幅
  铺满舞台、立绘退场，并提示「这一幕画成了一张 CG」。画 CG 时会自动把剧本里
  该角色的外观描述（`character.sprite_prompt`）拼进提示词，这样画出来的是
  「她」而不是一个路人。`branch.cg: false` 可以彻底禁止人物入画。

  - **CG 不必伴随换场景**。`cg` 是独立的画面请求，有自己的提示词（节点上的
    `cg_prompt`）和自己的缓存文件（`kind = cg`），背景原样留在下面，所以
    「同一间屋子里的告白」也能单独插一张插画，不必为了画图先编一个新地点。
  - 如果模型同时换了场景又要求 CG，会合并成**一张**图（CG 就是新场景），
    不会为一个地方画背景再画一遍插画。
  - **CG 有停留上限**：`branch.cg_max_hold`（默认 3 幕）。到点后立绘自动回来，
    避免一张图卡住整段剧情、也避免模型认为「已经有一张 CG 了」而不再考虑新的。
    `0` 表示只显示这一幕。
  - **节奏由计数器驱动**：每次续写都会把「距离上一张 CG N 幕」同时写进系统提示
    和用户消息，规则是「大约每 8~12 幕一张，超过 15 幕必须给一张」，所以不会再
    出现「局部判断永远觉得不必」的情况。这里的一「幕」按**一次续写**计数
    （不是每一句台词），间隔未到的续写里会直接禁止写 `cg`，不再把 CG 模板摆在
    模型眼前。
  - CG 的作图参数与背景分开：`autodraw.cg_size`（默认 1344x768）与内置的
    CG 负向词（文字 / 水印 / 分镜 / 海报 / 多余手臂等，可用
    `autodraw.cg_negative_prompt` 追加），所以它不会再画成一张「空背景」。
- 生成结果会变成真正的 `dyn_*` 节点，写进
  `data/plugin_data/galgame/dynamic/<story>.json`，所以存档、重启、继续游戏都还在。
- 模型不可用 / JSON 解析失败时会退回到一段可继续的兜底剧情，不会卡死在输入框。
- 想清空某个剧本的即兴内容：`/galgame clear-branch`，或删掉对应的 json。

### 结局生成

写日常线时，很难预先把结局写死；`ending.enabled: true` 的剧本会把收尾交给模型：

```json
"ending": {
  "enabled": true,
  "after_lines": 12,
  "hint": "日常线：收束时不要制造冲突，落在「今天过得很普通、很安心」的余味上。",
  "fallback": "—— 晴日 · 完 ——\n\n很普通的一天，被太阳晒得暖暖的。",
  "branches": [
    {
      "id": "sunny_true",
      "title": "晴日 · 明天也一起",
      "min_affection": 8,
      "hint": "心意相通的好结局：把最想说的话说出口，落在约好明天也一起的暖意上。",
      "fallback": "—— 晴日 · 完 ——\n\n明天，也想再陪你晒一次被子。"
    },
    {
      "id": "sunny_daily",
      "title": "晴日 · 普通的午后",
      "min_affection": 4,
      "max_affection": 7,
      "hint": "安稳的日常结局：并肩坐着看太阳慢慢落下。",
      "fallback": "—— 晴日 · 完 ——\n\n风铃响了一声，明天也想再和你一起晒被子。"
    },
    {
      "id": "sunny_quiet",
      "title": "晴日 · 廊下的余温",
      "min_affection": 0,
      "max_affection": 3,
      "hint": "稍显安静的结局：留一点没来得及说出口的遗憾，但阳光还在。",
      "fallback": "—— 晴日 · 完 ——\n\n很普通的一天，被太阳晒得暖暖的，收进了被子里。"
    }
  ]
}
```

- **多结局分支**：`ending.branches` 可以按当前好感度准备不同的收束方向。每个分支声明
  `min_affection`（必填，包含）与 `max_affection`（可选，包含），以及自己的 `title`、
  `hint`、`fallback`。选择规则：在所有满足
  `min_affection ≤ 好感度 ≤ max_affection` 的分支里取 `min_affection` 最高（范围最具体）
  的那个；一个都没命中时落到 `min_affection` 最低的分支；不写 `branches` 时保持原来的
  单结局行为，顶层的 `hint` / `fallback` 仍然生效。
- 顶层 `hint` 是**共同基调**，分支自己的 `hint` 会追加在后面一起交给模型；模型不可用时
  用所选分支的 `fallback` 收尾（没写就继承顶层 `fallback`）。
- 结局会落在节点的 `ending_branch` / `ending_title` 上，结局卡会显示对应的分支标题；
  静态 `end` 节点也可以直接写这两个字段。
- 自带四篇剧本各有三档分支（好结局 / 日常结局 / 安静结局），门槛按各自可达到的好感度
  设定；`validate` 会检查重复 id、上下限写反以及没有覆盖好感度 0 的分支。
- **玩家主动收束**：顶部工具栏会出现「结局」按钮。点一下变成「确定收束？」，
  再点一下就把当前这一幕送到 `/api/branch`（带 `ending: true`），模型会写
  2~4 行 `ending_text` 并把最后一个节点标成 `end`。这是强制的：就算模型只写了
  台词，后端也会把这次续写收成结局。
- **AI 自己收束**：续写提示词会带上 `hint`。到了 `finale: true` 的节点、或已经
  超过 `after_lines` 幕，模型可以自己把 `ending` 设成 true；情绪没到的时候
  提示词会明确要求它继续写日常，不会突然道别。
- **模型不可用**：点「结局」也不会卡住，会用 `fallback` 立刻收尾。
- `after_lines` 按「已发生的助手回合数」算，`0` 表示只看 `finale` 节点；`affection`
  是非 `finale` 节点上的好感度门槛（`0` = 不限制）。
  没写 `ending` 块的剧本不会出现「结局」按钮，AI 也不会被允许结束故事——所以自己
  写的剧本想用这个功能，记得补上这个块。自带四篇剧本都已开启（`after_lines: 0`，
  即只由玩家的按钮触发，模型不会自己收尾）；「物语选择」里会用一个「结局生成」标签
  标出来。
  顺带一提：存档和「继续」记住的是你上次玩的剧本，`/api/bootstrap` 也按它返回，
  所以进游戏第一眼看到的剧本信息（有没有「结局」按钮）就是对的。

### 先看到自己说的话

不管是点预设选项、点 AI 给的主意，还是自己写一句，选完之后对话框都会先显示
一条「你：……」——就是刚才那句话/那个动作，点一下（或 `空格`）之后才切到对方的
回应。即兴续写在玩家读自己那句话的时候就已经在后台请求了，所以通常点第二下时
新剧情已经到了。续写失败时会把原来的选项放回来，不会让玩家对着空选项发愣。

**选项细化**（`branch.refine.enabled`，默认开启，`POST /api/refine`）：选项本身是
菜单式的短句（「替她拎过那袋鸡蛋」），真正开口时不该只是复读它。玩家点下选项后，模型会先
把这一条扩写成第一人称的举动或台词（「我伸手把那袋鸡蛋接过来，袋子还带着一点
体温。」）：这句话会取代选项显示在「你」的对话框里，也作为**下一步剧情的起因**
发给续写模型——所以角色回应的是你真的做了什么，而不是选项的标签。模型不可用、
或这一条没扩写出东西时，原样使用选项文本，绝不让选择卡住。

- 静态分支（`next` 指向预先写好的节点）也会走一次细化，但它**不阻塞**剧情推进：
  细化回来得及就换上更自然的说法，来不及就继续原本写好的下一句；
  对话记录里同样保存细化后的版本，后续 AI 续写读到的是它。
- 自定义输入的内容就是玩家自己写的，不会被改写。

### 对话框分页与「只看背景」

- **分页**：一句台词如果超过设定行数（设置 → 文字 → 每页行数，默认 2 行），
  会自动切成多页，一页一页显示：第一次点击补完打字，第二次点击翻到下一页，
  最后一页之后才推进剧情。分页用离屏镜像测量真实换行位置，中英混排、换行符都
  按实际排版切，而且优先在句号处断开，不会把逗号留在页尾。右下角显示 `2 / 5`，
  自动/快进也会一页一页走。
- **右键隐藏 UI**：在舞台上右键（或按 `H`、或点右上角「隐藏」）会收起对话框、
  立绘与整个 HUD，只剩背景；再右键、按 `H`、`Esc` 或点右下角的小按钮即可恢复。
  隐藏状态下单击舞台也是恢复界面，而不是默默翻页。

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

## 界面与配音语言

游戏内设置面板可以分别选择 **界面语言** 与 **配音语言**，目前只提供简体中文
（`zh`）和日语（`ja`），默认是中文界面 + 日配。两项互不影响，选择会保存到
`data/plugin_data/galgame/settings.json`，下次打开仍然有效。

- 内置剧本的台词、旁白与选项会按界面语言翻译；AI 续写直接使用界面语言。
- 配音语言与当前台词不同时，先用 `llm` 配置的文本模型翻译，再交给 TTS；
  只翻译、不改写，翻译结果按「目标语言 + 角色设定 + 原文」缓存。
- 翻译调用失败时保留原文，不会让游戏卡住；文本模型不可用时会直接朗读原文。
- 插件配置 `language.ui` / `language.tts` 只提供首次使用的默认值，游戏内选择优先。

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
- **逐句配音指示**：AI 续写可以在每一句里写 `delivery`（语气 / 语速 / 气息），
  它会拼在全局指导与情绪片段之间，交给 StepFun 的 `instruction` 字段。只有
  `stepaudio-2.5-tts` / `stepaudio-3-tts` 支持这个字段：换成别的 TTS 模型或走
  `tts` 插件时，这段指示会被丢弃（不会报错，也不会念出来），`tts.line_instruction`
  可以整体关掉。缓存键包含这段指示，同一句换一种念法会各存一份。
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
  AI 即兴剧情里同一个房间被换几种说法是常态。但如果时间/天气/光线变了
  （例如「黄昏」→「清晨」、「晴天」→「开始下雨」），即使地点用词几乎一样
  也会重新画一张，不会把旧时刻的图拿来复用。
- 生成在后台线程里进行，前端轮询任务状态；等待期间保留上一张立绘/渐变占位，
  不会卡住对话框。
- 启动时可在后台预生成前几幕背景与常驻表情（`autodraw.prefetch`）。
- 不同图片接口对采样参数支持不一（例如 seedream 不接受 `guidance_scale`），
  请求被拒时会自动降级参数重试，而不是丢掉这张图。火山 Ark 的 Seedream 系列
  实际用的是 `size` 而不是 `image_size`（后者会被静默忽略、让模型按提示词自己
  猜比例，CG 很容易变成竖图）；客户端会自动把尺寸参数改发成 `size`。
- 生成图保存在 `data/plugin_data/galgame/generated/`，标题页「绘卷回廊」里按
  立绘 / CG / 背景分页回看。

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
             cg_size: 1344x768,          # CG 自己的尺寸（需在接口允许列表内）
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
  narration: true                        # 允许 AI 写旁白
  music: true                            # 允许 AI 切换配乐
  cg: true                               # 允许 AI 画带人物的 CG
  cg_min_gap: 3                          # 两张 CG 至少间隔几幕（0 = 不限制）
  cg_max_hold: 3                         # 一张 CG 最多停留几幕（0 = 只显示一幕）
  refine: { enabled: true }              # 把点的选项扩写成真正的动作/台词
  suggest: { enabled: true, count: 3 }   # 「让 AI 想几个」
replay:    { enabled: true, max_keep: 30 }   # 结局归档到「场景回顾」，每个剧本保留几段
```

`audio` 里的两个音量只是游戏内滑杆的**初始值**（写在
`data/plugin_data/galgame/settings.json` 里），玩家拖过之后以那边为准；
`audio.use_blue_archive: false` 会忽略已下载的音效包，只用合成提示音。
`tools: false` 只是不把 `open_galgame` 工具交给模型，`/galgame` 命令不受影响。
`story_tools: true/false` 单独控制「剧本创作工具」是否交给模型（默认开启，
和 `tools` 互不影响）。

命令行参数：`--galgame-port`、`--galgame-host`、`--no-galgame`。

---

## AI 自己写剧本

给模型的是一套完整的创作工具：可以写一整篇新剧本、分批追加节点、改元数据与
结局分支、校验断链、删除、并把它设为当前剧本。AI 写的剧本放在
`data/plugin_data/galgame/stories/<id>.json`（在 `data/` 下，更新插件不会动它们），
内置的四篇剧本对工具只读，不会被覆盖或删除。

| 工具 | 作用 |
| --- | --- |
| `galgame_story_guide` | 取剧本格式说明与示例；`section` 可选 `quickstart / nodes / character / ending / art / audio / template` |
| `galgame_list_stories` | 列出内置与自定义剧本、节点数、是否开启结局、当前选中 |
| `galgame_read_story` | `detail=summary` 读元数据与节点概要；`detail=full` 读完整原始 JSON |
| `galgame_write_story` | 用完整剧本对象创建/覆盖自定义剧本（自动校验，返回 warnings 与可达性分析） |
| `galgame_update_story` | 改标题、副标题、start、affection_max、character、ending（按字段合并） |
| `galgame_add_nodes` | 按 `{节点id: 节点对象}` 新增/覆盖节点，值传 `null` 删除节点；适合分批写长剧本 |
| `galgame_validate_story` | 返回 warnings、不可达节点、死路节点、节点类型统计 |
| `galgame_delete_story` | 删除自定义剧本（同时清掉它的即兴续写缓存；存档目录保留） |
| `galgame_play_story` | 把剧本设为当前剧本并返回游戏地址，玩家刷新页面即可在标题页看到 |

典型流程：`galgame_story_guide` → `galgame_write_story`（或分段 `galgame_add_nodes`）
→ `galgame_validate_story` → 修 warnings → `galgame_play_story`。
节点字段、绘图提示词（`bg_prompt` 纯背景、`cg_prompt` 完整插画）、结局分支
（`ending.branches` 按好感度区间选）等细节都写在 `galgame_story_guide` 里。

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
├── story.py        剧本加载 / 归一化 / 校验 / 自定义剧本读写
├── authoring.py    剧本创作工具：指南、写入、节点合并、校验、试玩
├── story/          四篇内置剧本 JSON（default / chiyuki_sunny / miyu / weiyou）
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
