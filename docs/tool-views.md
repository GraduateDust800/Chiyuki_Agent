# 工具结果可视化（Tool Views）

WebUI 里工具调用的返回默认会被 **ToolCallCard** 渲染。为了不把 JSON 直接糊在
聊天记录里，常见的工具结果会交给专门的渲染器画成卡片。

- 入口：`web/src/components/chat/ToolCallCard.tsx`（外壳：图标 / 标题 / 摘要 /
  状态 / 展开收起 / 错误提示 / 参数折叠）
- 注册表：`web/src/components/chat/tools/index.tsx`
- 渲染器：`web/src/components/chat/tools/*.tsx`
- 公共部件：`web/src/components/chat/tools/shared.tsx`（代码块、键值网格、
  气泡标签、`ShowMore`、格式化函数等）

## 已有的渲染器

| 渲染器 | 覆盖工具 | 展示形式 |
| --- | --- | --- |
| `WeatherView` | `amap_weather` | 今日天气大卡 + 未来几天列表 |
| `RouteView` | `amap_direction_*`、`amap_bicycling`、`amap_distance` | 距离/时长概览 + 导航步骤时间线 / 公交分段 |
| `PlaceView` | `amap_geo`、`amap_regeocode`、`amap_ip_location`、`amap_*_search`、`amap_search_detail` | POI 列表、地址卡片、可点跳转的坐标 |
| `TerminalView` | `execute_shell`、`execute_python_code`、`pip_install` | 命令预览 + 终端风格输出（stderr 标红、退出码） |
| `HtmlArtifactView` | `write_file` 写 `.html`，或 shell 打印 `…/artifacts/*.html` | **HTML 产物预览**：沙箱 iframe 直接渲染、预览/源码切换、高度档位、新窗口、下载 |
| `FileView` | `read_file`、`write_file`、`edit_file`、`list_files`、`glob`、`grep` | 带行号高亮代码、diff、文件列表、按文件分组的结果 |
| `SearchResultsView` / `WebPageView` | `web_search`、`fetch_webpage`、`Exa_*` | 结果列表 / Markdown 正文折叠预览 |
| `ImageView` | `search_web_images`、`generate_image` | 图片网格（点击看原图） |
| `SendFileView` | `send_file` | 已发送文件卡片（文件同时自动追加到助手气泡末尾） |
| `MemoryView` | `store_memory`、`search_memories`、`kb_*` 等 | 记忆/知识库条目卡片、类型分布条 |
| `ToolSearchView` | `load_tools`、`search_tools` | 解析纯文本结果：已载入工具标签 + 按 owner 分组的工具名/参数/说明 |
| `SkillView` | `load_skill`、`list_skills`、`manage_skill`、`install_skill`、`uninstall_skill`、`set_skill_enabled` | 技能列表（来源/启用状态）、技能手册 Markdown、附属文件 |
| `SubAgentView` | `create_sub_agent`、`call_sub_agent` | 子智能体信息（名称/模型/id）+ 应答 Markdown |
| `ArchiveView` | `recall_archive`、`search_archive` | 按时间分组的原话转录卡片（说话人 / 正文 / 时间） |
| `TimeView` | `get_current_time` | 时钟卡片（时间 / 日期 / 时区） |
| `ImageInspectView` | `view_image` | 图片元信息（尺寸/大小/MIME）+ 视觉描述 |
| `ImageModelsView` | `list_image_models`、`image_models` | 图片模型列表（状态标签、总数统计） |
| `KbReadView` | `kb_read` | 知识库文件行号范围 + Markdown 内容 |
| `JsonView` | 其余全部 | 可折叠 JSON 树（兜底） |

## 加一个新渲染器

1. 在 `web/src/components/chat/tools/` 新建 `XxxView.tsx`：

   ```tsx
   import type { ReactNode } from 'react';
   import { isRecord, type ToolViewProps } from './shared';

   export function XxxView({ data }: ToolViewProps): ReactNode {
     if (!isRecord(data)) return null;
     return <div className="text-xs">{String(data.foo)}</div>;
   }
   ```

   `ToolViewProps` 提供 `tool`（原始调用）、`data`（输出若能解析为 JSON 就是解析
   结果，否则为 `null`）、`raw`（原始字符串）、`running`。

2. 在 `tools/index.tsx` 里注册：

   ```tsx
   const XXX_VIEW: ToolView = {
     id: 'xxx',
     names: ['my_tool'],            // 精确的工具名
     icon: ICONS.search,            // 复用已有图标或自己加
     title: () => t('tool_view_xxx', '我的工具'),
     summary: ({ data }) => ...,    // 折叠状态下右侧的一句话摘要
     matches: ({ data }) => isRecord(data) && 'foo' in data,  // 纯函数，别调用 hook
     defaultOpen: true,
     render: XxxView,
   };
   ```

   然后加进 `REGISTRY`。同名工具可注册多个渲染器，按数组顺序取第一个
   `matches()` 为真的。

3. 文案用 `t(key, fallback)`，并把 key 补进
   `plugins/i18n/web_ui/zh-CN.json` 与 `en.json`。

## 流式参数预览（Streaming Args Preview）

工具参数是逐 delta 到达的（后端 `tool:args`，见 `src/stream.py`），所以卡片在
`status === 'streaming'` 时渲染的不是结果视图，而是预览视图：

- 注册表：`web/src/components/chat/tools/ArgsPreview.tsx`（和结果视图**分开**：
  结果视图靠 `matches(data)` 判断，预览没有 data 可判断，只能按工具名选）
- 解析：`web/src/lib/partialJson.ts` 的 `partialFields(raw)` 从半截 JSON 里取出
  根级字符串字段（`command` / `code` / `content` / `path` / `query`…），
  返回 `{ value, done }`；`done: false` 表示这个值的收尾引号还没到
- 兜底：没注册的工具走 `QuietStream`，只显示「正在接收参数…」+ 字符数

加一个新预览：

```tsx
// ArgsPreview.tsx
function MyStream({ raw, tool }: StreamPreviewProps): ReactNode {
  const fields = useFields({ raw, tool });          // tool.args 兜底：参数已收齐但工具还在跑
  const value = firstOf(fields, ['query']);
  return (
    <Frame label={t('tool_stream_my', '我的预览')} live={tool.status === 'streaming'}>
      <Line value={value} caret live={tool.status === 'streaming'} />
    </Frame>
  );
}

// 然后加进 PREVIEWS
{ id: 'my', names: ['my_tool'], render: MyStream, summary: (p) => firstOf(fieldsOf(p), ['query']) }
```

要点：

- `Frame` 会自己贴底滚动（用户在框内往上滚就暂停跟随），所以长内容直接往里塞；
  超过 `MAX_CODE`（6000 字符）只预览开头，并在末尾标出剩余字符数。
- 只有 `live`（仍在流式）时才显示光标；参数已收齐、工具执行中的卡片保留同一份
  预览但没有光标。
- 代码块用 `hljs.highlight(..., { ignoreIllegals: true })`——半截语句也能着色；
  `<code>` 上不要加 `.hljs` 类，主题的 token 类名是全局的，加上会把背景/内边距
  也一起带进来。
- 预览只对**展开的卡片**生效（默认只有最新一张自动展开），折叠状态靠
  `summary` 提供一句话。

## 执行中的实时输出（Live Output）

参数预览解决的是「模型在写参数」，这里解决的是「命令/代码在跑」。`execute_shell` 和
`execute_python_code` 带 `live_output: true` 时不再受 `timeout` 限制，stdout/stderr
边产生边推给前端：

- **后端**：共用实现在 `src/live_exec.py`（两个插件都调它，别各抄一份）。
  `communicate_live` 起两个读线程，从 `BufferedReader.read1` 取字节
  （`TextIOWrapper.read(n)` 会等满 n 个字符或 EOF，那不是「实时」），增量解码后按约
  80ms / 1200 字符合并，通过 hook `tool:live_output`（`{call_id, name, text}`）发出。
  实时展示上限 200k 字符，超出时提示一次；**工具结果始终是完整输出**。`/stop` 照旧
  杀掉整个进程组。提示文案由调用方传入（`cap_notice`），共享模块不碰任何插件的 i18n。
- **缓冲陷阱**：代码执行会以 `python -u` 启动子进程。管道不是 tty，CPython 默认块缓冲
  128 字节左右，不加 `-u` 的话实时区要等进程退出才一次性出现——和「没有实时」没区别。
- **调用 id**：工具处理函数拿不到调用 id，所以 `ToolRegistry.execute(...,
  call_id=...)` 会把它放进 `ContextVar`，插件用 `src.tools.current_call_id()`
  读取，事件才能精确落到那张卡上。
- **转发**：`plugins/web_ui/server.py` 注册了 `tool:live_output` 监听（和
  `context:compacted` 一样借线程局部的 `_turn_notify`），改名为 socket 事件
  `tool:output`，并在 `_live_apply` 里拼进 part 的 `output_live`——中途刷新页面也能
  接着看。`tool:result` 到达时丢弃它。
- **前端**：`web/src/components/chat/tools/LiveOutput.tsx`，只在
  `status === 'running'` 且 `liveOutput` 非空时渲染；贴底跟随、用户上滚即暂停、
  `\r` 换行处理、只渲染尾部 12k 字符。事件在 `AppContext` 里同样按 60ms 合并。
  它不认工具名，所以新接实时输出的工具只要发对 `call_id` 就自动有了这块区域。

### 框架级约定：任何工具加 `live_output` 就能实时

不必为每个插件抄一遍 `communicate_live`。工具的 JSON Schema 里只要有布尔属性
`live_output`，模型传 `true` 时 `ToolRegistry.execute` 就会：

1. 用 `live_exec.make_emitter(hooks, name)` 建一个带调用 id 的 emitter，并把它放进
   `src.live_exec` 的 `ContextVar`（`activate_emitter` / `reset_emitter`）；
2. 按需安装 `sys.stdout` / `sys.stderr` 代理：**当前线程**的 `print` 会转发到
   `tool:live_output`，其他线程和未开启实时输出的调用照常输出（代理按每次写入查
   ContextVar，所以并发的多个会话不会串台）；
3. 把 handler 返回的生成器逐块 `emit_live` 后拼成最终字符串结果；
4. 对实时镜像做 200k 字符上限（超长只提示一次），**工具结果不受影响**。

handler 自己也可以直接调用 `live_exec.emit_live(text)` 推送结构化进度，不需要知道
hook 或 WebUI 的存在；CLI / 远程宿主没有监听时这些调用是空操作。若工具只想在 schema
里声明参数、handler 不接收它，注册表会自动把 `live_output` 从实参里剥掉。

前端在 `tool:exec` 拿到参数后就会显示「等待输出…」，第一块内容到达后自动切换成
`tail -f` 视图；最终 `tool:result` 到达时清除实时区，回到正常的结果渲染器。

## HTML 产物预览

技能（例如 `html-artifacts`）会把成果写成一个自包含的 `.html` 文件。这类文件
生成在**服务器磁盘**上，技能脚本的 `xdg-open` 只会在服务器那台机器的浏览器里弹
开，手机或另一台电脑上的 WebUI 用户完全看不到。WebUI 的做法是把它拉回来、在
聊天里直接渲染：

- **工具卡片**：`write_file` 写到 `.html` / `.htm`，或 shell 的 stdout 最后一行是
  一个裸的 `…/artifacts/*.html` 路径时，`HtmlArtifactView` 接管这张卡片（在
  `TerminalView` / `FileView` 之前注册）。`edit_file` 不接管，保留原来的 diff
  视图。卡片提供 `预览 / 源码` 切换、`S / M / L / 大图` 高度、刷新、新窗口打开
  和下载。
- **Markdown 代码块**：回复里 ```html 围栏的代码块右上角会多一个「预览」按钮
  （`Markdown.tsx` 的 `decorateCode`），点开就在下面的 iframe 里渲染。
- **后端接口**：`GET /api/artifacts/html?path=<绝对路径>`
  （`plugins/web_ui/server.py`）。只读 `.html` / `.htm`、上限 8 MB；非管理员
  账号被限制在自己的工作区根目录内（`realpath` 之后再比较，`.` / `..` 与符号
  链接都逃不出去）。
- **沙箱**：iframe 的 `sandbox` 只给 `allow-scripts allow-forms allow-popups
  allow-modals allow-downloads`，**不给** `allow-same-origin`。产物自己的 JS
  照常跑（图表、幻灯片翻页、开关都正常），但拿到的是不透明源，读不到 WebUI 的
  cookie、localStorage 和 DOM。

## 注意事项

- **渲染器必须是真正的 React 组件**：`matches` 是纯函数，`render` 通过
  `createElement` 挂载，所以能在里面用 `useState` 等 hook；不要在 `matches`
  或 `title/summary` 里调用 hook。
- `matches` 要严格，返回 `true` 但组件渲染出 `null` 会得到一张空卡片；不确定
  就返回 `false`，让 `JsonView` 兜底。
- 输出可能不是 JSON（比如 Exa 工具返回 Markdown），这时 `data` 为 `null`，
  需要自己解析 `raw`。
- 数据量大的列表请分页，用 `ShowMore`；长文本用折叠或 `max-h-*` 限制高度。
- 改完前端要重新构建：`cd web && npm run build`（产物落在
  `plugins/web_ui/static/dist/`，后端直接托管）。
