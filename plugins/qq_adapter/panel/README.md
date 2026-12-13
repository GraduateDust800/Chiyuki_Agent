# QQ 控制台前端

`qq_adapter` 面板的源码。插件实际对外提供的是编译产物 `../panel_dist`，由 FastAPI
`StaticFiles` 挂在 `/` 上，所以所有资源路径都必须是相对的（`vite.config.js` 里
`base: './'`）。

## 开发 / 构建

```bash
cd plugins/qq_adapter/panel
npm install
npm run build      # 输出到 ../panel_dist
```

面板 API 由 `plugins/qq_adapter/panel.py` 提供（`/api/chats`、`/api/chat`、
`/api/media`、`/api/decisions`、`/api/tools`、`/api/plugins`、`/api/avatar`）。

## 界面说明

- **桌面端**：左侧导航（会话 / 决策 / 工具 / 插件）+ 会话列表 + 详细视图。
- **手机端**（≤ 900px）：单列布局，导航移到底部；从会话列表点进聊天后，顶部返回
  按钮回到列表；所有媒体与 ID 都能在小屏上点按操作。
- **消息 ID**：每条消息右下角显示可复制的 ID（有 QQ 消息 ID 时优先显示它，否则
  显示记录 ID）。右上角按钮可整体隐藏/显示。
- **引用消息**：显示被引用者、内容预览、缩略图和引用 ID；点击可跳到原消息并高亮
  （原消息不在当前记录里时给出提示）。
- **媒体**：图片 / 表情包 / 语音 / 文件 / 合并转发均可展开或放大查看；`base64://`
  内联图片也能直接渲染，旧的此类记录会在面板加载时转存为本地文件。
