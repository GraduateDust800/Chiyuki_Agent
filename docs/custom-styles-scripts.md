# 自定义样式与脚本

把自定义 CSS 和 JavaScript 文件放进 WebUI 的静态目录，就可以覆盖 Chiyuki WebUI 的默认外观和行为。

> **注意（React + HeroUI WebUI）：** 当前前端是 React + TypeScript 应用
> （源码在 `web/`，构建产物在 `plugins/web_ui/static/dist/`），使用
> [HeroUI](https://heroui.com) + Tailwind CSS。下面的注入机制仍然有效，但 DOM
> 由 React/HeroUI 渲染，旧版 vanilla-JS 的选择器（`.app`、`.message`、
> `.sidebar-footer` 等）已经不存在，旧版自定义 CSS 变量也只有部分映射。
> 现在的主题由 HeroUI 设计令牌驱动，例如 `--background`、`--surface`、
> `--foreground`、`--muted`、`--accent`、`--border`、`--separator`、
> `--danger`、`--success`（定义在 `:root` / `[data-theme="dark"]`）。
> 编写新的覆盖样式时，请优先使用这些令牌。

## 工作原理

WebUI 启动时会自动检查以下两个文件，并在每次页面加载时注入：

- `plugins/web_ui/static/custom-style.css` —— 在编译后的 HeroUI/Tailwind 样式表之后加载，可以覆盖任意 CSS 规则。
- `plugins/web_ui/static/custom-script.js` —— 以 `defer` 方式加载，在 React bundle 挂载应用之后执行。

## 快速开始

创建两个占位文件（它们已经存在，直接写入你的代码即可）：

```bash
# 自定义样式
plugins/web_ui/static/custom-style.css

# 自定义脚本
plugins/web_ui/static/custom-script.js
```

> **注意：** 这两个文件**不会**提交到仓库。它们是用户自己创建的文件，与默认静态文件放在一起。

## 自定义 CSS

写标准 CSS 即可。因为 `custom-style.css` 在默认样式表之后加载，你可以用更高的优先级覆盖任意选择器，或者直接重新声明相同的选择器。

### 示例

**修改强调色：**

```css
:root {
    --accent: #f59e0b;
}

[data-theme="dark"] {
    --accent: #fbbf24;
}
```

**自定义背景：**

```css
body {
    background: url('/static/your-background.png') no-repeat center center fixed;
    background-size: cover;
}
```

**调整卡片表面颜色：**

```css
:root {
    --surface: #ffffff;
    --surface-secondary: #f4f4f5;
}

[data-theme="dark"] {
    --surface: #1b1b1f;
    --surface-secondary: #27272a;
}
```

**修改圆角：**

```css
:root {
    --radius: 1rem;
    --field-radius: 0.75rem;
}
```

> 旧版文档中的 `.app`、`.message`、`.sidebar-footer` 等选择器属于 vanilla-JS
> 界面，React 版已经不再使用。需要针对某个元素写样式时，请先用浏览器
> DevTools 检查当前 DOM 和类名；这些类名可能随版本变化，建议尽量通过主题令牌
> 而不是具体 DOM 结构来做定制。

### CSS 变量参考

React 版 WebUI 使用 HeroUI 设计令牌。下面是最常用的一组：

| 变量 | 用途 |
|---|---|
| `--accent` | 主强调色（按钮、链接、选中态） |
| `--background` | 页面主背景 |
| `--surface` | 卡片、面板表面 |
| `--surface-secondary` | 次级表面 |
| `--default` | 默认控件背景 |
| `--field-background` | 输入框背景 |
| `--border` | 默认边框 |
| `--separator` | 分隔线 |
| `--foreground` | 主文字颜色（HeroUI 令牌） |
| `--muted` | 次要文字颜色（HeroUI 令牌） |
| `--danger` | 危险 / 删除状态（HeroUI 令牌） |
| `--success` | 成功状态（HeroUI 令牌） |
| `--warning` | 警告 / 思考状态（HeroUI 令牌） |
| `--radius` | 组件圆角 |
| `--field-radius` | 输入控件圆角 |

这些令牌的具体值由 HeroUI 主题和 `web/src/index.css` 中的覆盖决定。需要固定颜色时，
在 `:root` 和 `[data-theme="dark"]` 中分别覆盖即可。

### 深色 / 浅色主题

WebUI 支持深色、浅色和「跟随系统」。当前主题会写到
`<html data-theme="dark|light">`，同时在 `<html>` 上切换 `dark` / `light` 类名。

- 只定制某一个主题时，把规则限定在该主题下，例如
  `html[data-theme="light"] .my-thing { ... }`。
- 同时定制两个主题时，在 `:root` 中覆盖变量；只改深色值时，使用
  `html[data-theme="dark"]`。
- `custom-style.css` 中的 `.modal-overlay` 会复用主题变量，因此可以自动适配明暗主题。

主题变化也会通过 DOM 事件广播，并提供 `window.chiyukiTheme` 辅助方法：

```javascript
// 当前偏好：'system' | 'light' | 'dark'
window.chiyukiTheme.get();

// 解析 'system' 之后实际应用的主题
window.chiyukiTheme.resolved();

// 切换主题
window.chiyukiTheme.set('light');

// 监听主题变化
window.addEventListener('chiyuki:themechange', function (e) {
    console.log(e.detail.mode, e.detail.theme);
});
```

## 自定义 JavaScript

当前主应用是一个 React bundle，由 `web/` 构建并输出到
`plugins/web_ui/static/dist/`。只有在构建产物不存在时，服务端才会回退到旧版
`app.js`。`custom-script.js` 以 `defer` 方式加载，会在 bundle 之后执行，因此你可以：

- 添加新的事件监听器
- 在应用初始化后修改 DOM
- 使用 `MutationObserver` 响应 React 渲染出的节点变化
- 直接调用 `fetch` 或自行引入 Socket.IO 客户端访问后端 API

### 示例

**页面加载后执行自定义逻辑：**

```javascript
document.addEventListener('DOMContentLoaded', function () {
    console.log('Chiyuki WebUI 已加载');
});
```

**监听主题变化：**

```javascript
window.addEventListener('chiyuki:themechange', function (e) {
    console.log('主题已切换为', e.detail.theme);
});
```

**等待某个界面元素出现后再处理：**

```javascript
const observer = new MutationObserver(function () {
    const target = document.querySelector('.messages-scroll');
    if (!target) return;
    observer.disconnect();

    // 在这里对目标元素做自定义处理
    console.log('聊天区域已就绪', target);
});

observer.observe(document.body, { childList: true, subtree: true });
```

### 作用域说明

React bundle 的模块内部状态（如 socket 实例、消息状态、打字机计时器）**不会**暴露到
`window` 上，因此不能像旧版 `app.js` 那样直接重新赋值覆盖。与页面交互时，建议：

1. 直接操作 DOM；
2. 监听 DOM 事件或自定义事件（`chiyuki:themechange` 等）；
3. 使用 `MutationObserver` 响应 React 的渲染变化；
4. 需要深度定制时，直接修改 `web/src/` 中的源码并重新构建（这是唯一可维护的方式，直接改 `dist/` 会在下次构建时丢失）。

## 小提示

- 使用浏览器 DevTools（F12）检查元素，找到需要覆盖的选择器。
- 保存静态文件后刷新页面即可生效，不需要重启服务端；如果浏览器缓存了旧文件，请强制刷新（Ctrl/Cmd + Shift + R）。
- 自定义样式和脚本应尽量只依赖稳定的主题令牌与公开事件，避免依赖容易变化的内部类名。
