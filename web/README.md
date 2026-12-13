# Chiyuki WebUI 前端

React + TypeScript + Vite + HeroUI 实现的 WebUI，构建产物输出到
`../plugins/web_ui/static/dist/`，由 `plugins/web_ui/server.py` 在 `/` 提供。

## 构建

```bash
npm ci
npm run build      # tsc --noEmit && vite build
```

- `npm ci` 依赖 `package-lock.json` 里已锁定的 tarball 地址（华为云镜像）。
  npm ≥ 12 默认禁止拉取这类 remote tarball，因此本目录的 `.npmrc` 里写了
  `allow-remote=all`；删掉它会导致 `EALLOWREMOTE` 报错。
- 构建会清空并重建 `plugins/web_ui/static/dist/`，后端读取 `index.html`
  是每次请求实时读的，重新构建后刷新页面即可生效，无需重启主程序。

## 开发

```bash
npm run dev        # http://localhost:5173，API / Socket.IO 代理到 :8080
```

## 工具结果卡片的折叠规则

实现分布在三处：

- `src/components/chat/ChatView.tsx`：从最新消息往回扫，找出对话里最后一张
  工具卡片（`todo_*` 由 `TodoCard` 自己管理状态，不参与），作为 `latestToolId`
  传给助手消息。
- `src/components/chat/AssistantMessage.tsx`：只把 `autoOpen` 传给命中的那张卡片。
- `src/components/chat/ToolCallCard.tsx`：`manualOpen`（点击后的手动状态）优先，
  否则 `autoOpen` 的卡片按渲染器偏好展开（错误永远展开），其余一律折叠。

结果：只有最新的工具结果自动展开，新的工具调用出现时上一张自动收起；任意卡片都
可以手动展开 / 收起，且手动状态不会被后续自动折叠覆盖。

## 工具历史的折叠

助手回复还在流式生成时，当前步骤之前的中间回复气泡和工具卡片就会收进一行
摘要，默认是折叠状态，后续工具调用继续累加进去：

```
+ 3 条消息, 8 次阅读调用
```

点击摘要即可展开全部内容，再点一次收起。计数只统计被隐藏的部分：`条消息`
是中间回答 / 表情气泡数，工具调用按名称归类（命令、编辑、阅读、搜索），
混合时统一叫「工具」。没有数量阈值：只要当前步骤之前已经有中间内容，就
默认全部折叠，最终只保留最终回复（或当前正在运行的步骤）。

折叠不会等整轮结束：当前正在生成的回答或正在运行的工具卡始终留在折叠区
之外，并且尾部的 React Fragment 使用固定 key，新增折叠内容不会重挂载流式
气泡，所以打字机、自动滚动都不受影响。

## 多气泡回复

模型可以在一条回复里用独占一行的 `[SPLIT]` 作为断点，前端会把它拆成多条
助手气泡，标记本身不会显示。WebUI 插件会把这条约定注入到日常 / 陪伴模式的
对话指导里，让模型知道可以使用它；Build / Plan 等任务模式不会收到这类提示。
流式输出时会实时拆分，跨 chunk 到达的标记同样能识别；历史记录里的标记在
重新加载时也会被同样拆分。匹配对大小写、空格和全角括号宽容（`[ split ]` /
`【SPLIT】` 都可以）。

日常 / 陪伴模式默认关闭流式传输（输入框右侧的波形按钮可手动开启，开启时
会提示分段和表情钩子可能失效）。模型写出的 `[Sticker:关键词]` 会解析成独立
的表情气泡，图片由 `/api/stickers/inline` 从表情包库读取；关键词匹配不到时
该气泡直接省略，不会显示破损图片。切换回日常 / 陪伴模式会自动再次关闭流式
传输。

非流式只暂缓最终正文，思考块和工具进度仍会显示；完成时最终正文合并进同一个
助手气泡。思考摘要也改成等完整 reasoning 收完后一次性交给摘要模型，不再按
段落边流边摘要。
