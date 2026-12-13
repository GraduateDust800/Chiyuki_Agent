# Custom Styles and Scripts

> **English** | [中文](custom-styles-scripts.md)

You can override Chiyuki WebUI's default appearance and behavior by placing custom CSS and JavaScript files in the WebUI's static directory.

> **Note (React + HeroUI WebUI):** the frontend is now a React + TypeScript app
> (source in `web/`, built to `plugins/web_ui/static/dist/`) using
> [HeroUI](https://heroui.com) + Tailwind CSS. The hooks below still work, but
> the DOM is rendered by HeroUI, so the old vanilla-JS selectors
> (`.app`, `.message`, `.sidebar-footer`, …) no longer exist and the legacy
> custom CSS variables are only partially mapped. Theming is now driven by
> HeroUI design tokens such as `--background`, `--surface`, `--foreground`,
> `--muted`, `--accent`, `--border`, `--separator`, `--danger` and `--success`
> (declared on `:root` / `[data-theme="dark"]`). Prefer those tokens when
> writing new overrides.
>
> Some examples in the CSS / JavaScript sections below still use legacy
> selector and variable names. See the [Chinese guide](custom-styles-scripts.md)
> for examples updated for the current React WebUI.

## How It Works

When the WebUI starts, it automatically checks for these two files and injects them into every page load:

- `plugins/web_ui/static/custom-style.css` — Loaded after the compiled HeroUI/Tailwind stylesheet, allowing you to override any CSS rule.
- `plugins/web_ui/static/custom-script.js` — Deferred, so it runs after the React bundle has mounted the app.

## Getting Started

Create the two placeholder files (they already exist, just add your code):

```bash
# Custom styles
plugins/web_ui/static/custom-style.css

# Custom scripts
plugins/web_ui/static/custom-script.js
```

> **Note:** These files are **not** committed to the repository. They are user-created files that live alongside the default static files.

## Custom CSS

Write standard CSS. Because `custom-style.css` loads after the default `style.css`, you can override any selector with higher specificity or simply redeclare the same selectors.

### Examples

**Change the accent color:**

```css
:root {
    --accent: #f59e0b;
    --accent-hover: #fbbf24;
    --accent-glow: rgba(245, 158, 11, 0.4);
}
```

**Custom background:**

```css
.app {
    background: url('/static/your-background.png') no-repeat center center fixed;
    background-size: cover;
}
```

**Hide the sidebar footer:**

```css
.sidebar-footer {
    display: none;
}
```

**Thinner messages:**

```css
.message {
    max-width: 70%;
}
```

### CSS Custom Properties Reference

The following CSS custom properties are available for easy theming:

| Variable | Default (dark) | Purpose |
|---|---|---|
| `--bg-primary` | `#0a0f1c` | Main background |
| `--bg-secondary` | `#111827` | Sidebar background |
| `--bg-tertiary` | `#1a2332` | Input area, cards |
| `--bg-glass` | `rgba(26,35,50,.75)` | Glass surfaces |
| `--bg-glass-hover` | `rgba(30,41,59,.85)` | Glass hover state |
| `--overlay-bg` | `rgba(3,7,18,.6)` | Modal/overlay backdrop |
| `--border-color` | `rgba(99,102,241,.15)` | Default border |
| `--border-color-strong` | `rgba(99,102,241,.3)` | Emphasised border |
| `--accent` | `#6366f1` | Primary accent (buttons, links) |
| `--accent-hover` | `#818cf8` | Accent hover state |
| `--text-primary` | `#e2e8f0` | Main text color |
| `--text-secondary` | `#94a3b8` | Secondary text |
| `--text-muted` | `#64748b` | Muted text |
| `--success` | `#34d399` | Success indicators |
| `--danger` | `#f87171` | Danger/hover delete |
| `--warning` | `#fbbf24` | Thinking indicators |
| `--sidebar-width` | `280px` | Sidebar width |
| `--radius-sm` | `8px` | Small border radius |
| `--radius-md` | `12px` | Medium border radius |
| `--radius-lg` | `16px` | Large border radius |

### Dark / Light Theme

The WebUI supports dark, light and "follow system". The active theme is written
to `<html data-theme="dark|light">`, and every variable above is redefined for
light mode under `html[data-theme="light"]` at the end of `style.css`.

- To customise one theme only, scope your rules, e.g.
  `html[data-theme="light"] .my-thing { ... }`.
- To customise both themes, override the variable in `:root`; to customise just
  the dark values, use `html[data-theme="dark"]`.
- `.modal-overlay` (from `custom-style.css`) reuses `--overlay-bg`, so it adapts
  automatically.

The resolved theme is also broadcast as a DOM event, and helpers are exposed on
`window.chiyukiTheme`:

```javascript
// current preference: 'system' | 'light' | 'dark'
window.chiyukiTheme.get();

// currently applied theme after resolving 'system'
window.chiyukiTheme.resolved();

// change it
window.chiyukiTheme.set('light');

// react to theme changes
window.addEventListener('chiyuki:themechange', function (e) {
    console.log(e.detail.mode, e.detail.theme);
});
```

## Custom JavaScript

The main application logic is in `app.js`, wrapped in an IIFE. Your `custom-script.js` runs after it, so you can:

- Override functions by reassigning variables
- Add new event listeners
- Modify the DOM after the app initializes
- Call the Socket.IO API directly

### Examples

**Auto-expand the sidebar on load:**

```javascript
document.addEventListener('DOMContentLoaded', function() {
    var sidebar = document.getElementById('sidebar');
    if (sidebar) sidebar.classList.remove('collapsed');
});
```

**Add a custom Socket.IO event listener:**

```javascript
// Wait for socket to be available
var socketCheck = setInterval(function() {
    if (typeof io !== 'undefined' && document.querySelector('script[src*="socket.io"]')) {
        clearInterval(socketCheck);
        var socket = io();
        socket.on('connect', function() {
            console.log('Custom script loaded and connected');
        });
    }
}, 100);
```

**Override the notification system:**

```javascript
// Intercept all toasts and log them
var originalShowToast = window.showToast;
// Note: showToast is inside an IIFE, so override via MutationObserver
// or by directly modifying the DOM
```

**Change the typewriter speed:**

```javascript
// TYPEWRITER_SPEED is defined inside app.js's IIFE.
// To override, you can use a MutationObserver on the chat messages
// and modify behavior, or directly edit app.js.
// For this custom file approach, you can add complementary behavior:
document.addEventListener('keydown', function(e) {
    // Ctrl+Enter to send (in addition to Enter)
    if (e.ctrlKey && e.key === 'Enter') {
        var btn = document.getElementById('btnSend');
        if (btn) btn.click();
    }
});
```

### Note on Scope

The main `app.js` uses an IIFE (`(function() { ... })()`), so its internal variables (`socket`, `typewriterTimer`, etc.) are **not** directly accessible from `custom-script.js`. To interact with the app internals, consider:

1. Modifying the DOM directly
2. Listening for custom events (if you've modified `app.js` to dispatch them)
3. Using MutationObserver to react to DOM changes
4. Editing `app.js` directly for deep customizations (not recommended — changes will be lost on update)

## Tips

- Use browser DevTools (F12) to inspect elements and find the selectors you need to override.
- Changes take effect immediately after saving and reloading the page — no server restart required for static file changes.
- If your custom script needs to run before `app.js`, you can rename your file and modify `index.html` directly, but the recommended approach above keeps your changes isolated and update-safe.
