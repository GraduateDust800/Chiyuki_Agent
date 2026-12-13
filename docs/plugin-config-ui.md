# 插件自定义配置界面（`config_ui`）

每个插件都可以在**自己的配置文件**里写一个顶层的 `config_ui:` 段，用声明式的方式描述
WebUI 里这个插件专属的配置页面。写了就用你的页面，没写（或写坏了）就自动回退到原来
那套「根据 YAML 结构自动生成」的通用表单。

- 示例插件：`plugins/config/web_search/config.yaml`（分组卡片布局）
- 示例插件：`plugins/config/image_gen/config.yaml`（标签页布局 + 密码字段）
- 示例插件：`plugins/config/qq_adapter/config.yaml`（大而全：条件显示、`json`、`tags`）
- 示例插件：`plugins/config/galgame/config.yaml`（标签页 + 说明块 + 滑杆 + JSON，覆盖整份配置）
- 示例插件：`plugins/config/tts/config.yaml`（服务商链：每个服务商一个条件显示的分组，含克隆相关说明块）
- 渲染代码：`web/src/components/settings/configui/`

> `config_ui` 只是给 WebUI 看的，**插件运行时代码不会读到它**（即使读到了也没有副作用）。
> 表单编辑时后端会把它从数据里剥掉，保存时再把磁盘上的原文合并回去，所以不会因为
> 点了一次「保存」就把它删掉。

---

## 快速开始

在 `plugins/config/<插件名>/config.yaml` 末尾加：

```yaml
config_ui:
  title: 我的插件
  subtitle: 一句话介绍
  icon: 🧩
  fields:
    - key: enabled
      type: switch
      label: 启用插件
    - key: api_key
      type: password
      label: API Key
      help: 留空则读取环境变量
    - key: mode
      type: select
      label: 运行模式
      options:
        - { value: fast, label: 快速 }
        - { value: accurate, label: 精确 }
```

保存文件 → 在 WebUI 的「配置编辑 → 插件配置」里重新点一下该插件（或点「重置」/切换文件）
即可看到新界面。前端不需要重启，`config_ui` 是每次读配置文件时实时解析的。

---

## 页面级选项

| 键 | 类型 | 说明 |
| --- | --- | --- |
| `title` | string | 页面标题（不写则显示插件目录名） |
| `subtitle` | string | 标题下的一行说明 |
| `icon` | string | emoji，或 `https://` / `data:image` 图片地址 |
| `layout` | `sections` \| `tabs` | `sections` 分组卡片竖排（默认）；`tabs` 顶部标签页 |
| `columns` | `1` \| `2` \| `3` | 字段网格列数，默认 2 |
| `sections` | list | 分组列表，见下文 |
| `fields` | list | 只写字段不分组时的简写，等价于一个无标题分组 |
| `show_extra` | bool | 是否把**没有在 schema 里声明**的键放进「其他配置（自动生成）」，默认 `true` |
| `extra_title` | string | 上面那块的标题 |
| `extra_collapsed` | bool | 默认折叠，默认 `true` |
| `theme` | map | 主题变量，见「主题」 |
| `css` | string | 内联自定义 CSS（自动作用域隔离） |
| `css_file` | string | 额外 CSS 文件，相对当前配置文件目录（如 `ui.css`） |

`sections` 里每一项：

| 键 | 类型 | 说明 |
| --- | --- | --- |
| `id` | string | 稳定标识（CSS / 调试用） |
| `title` | string | 分组标题 |
| `icon` | string | emoji / 图片 |
| `description` | string | 分组说明 |
| `collapsed` | bool | 默认折叠，可手动展开 |
| `columns` | `1` \| `2` \| `3` | 覆盖页面的列数 |
| `fields` | list | 字段列表 |

---

## 字段选项

`key` 是配置里的路径，支持点号和数组下标：

```yaml
- key: headless              # 顶层键
- key: connection.mode       # 嵌套键
- key: servers[0].host       # 数组元素
```

| 键 | 类型 | 说明 |
| --- | --- | --- |
| `key` | string | **必填**，配置路径 |
| `type` | string | 控件类型，不写则按当前值的类型推断 |
| `label` | string | 显示名，不写则把 key 人性化 |
| `help` | string | 字段下方的说明 |
| `placeholder` | string | 占位文本 |
| `width` | `full` \| `half` \| `third` | 网格宽度，默认 `half` |
| `default` | any | **仅用于显示**；字段不存在时显示这个值，不会主动写进文件 |
| `nullable` | bool | 清空时存 `null` 而不是 `""` / `0` |
| `readonly` | bool | 只读 |
| `monospace` | bool | 等宽字体 |
| `badge` | string | 标签旁的小胶囊文字 |
| `show_key` | bool | 在标签右侧显示原始 key |
| `visible_if` | string | 满足条件才显示，见「条件」 |
| `disabled_if` | string | 满足条件时禁用 |
| `options` | list / map | `select` / `radio` 的选项 |
| `min` / `max` / `step` | number | 数字 / 滑杆范围 |
| `unit` | string | 数字右侧单位（`ms`、`秒`…） |
| `rows` | number | 文本域初始行数 |
| `items` | list | `type: list` 时每行的子字段定义 |
| `text` | string | `type: static` 的正文 |

### 支持的 `type`

| 类型 | 控件 | 备注 |
| --- | --- | --- |
| `text` | 单行输入 | 默认类型 |
| `textarea` | 自动撑高文本域 | 多行字符串自动推断 |
| `password` | 密码框 | 带「显示 / 隐藏」 |
| `number` | 数字输入 | 支持 `min` / `max` / `step` / `unit` / `nullable` |
| `switch` | 开关 | 布尔值自动推断 |
| `select` | 下拉选择 | `options` 支持数组或 `{值: 显示名}` |
| `radio` | 胶囊单选 | 选项少时比下拉更直观 |
| `slider` | 滑杆 + 数字 | 适合超时、阈值 |
| `tags` | 标签列表 | 字符串数组；回车或逗号新增，退格删除 |
| `list` | 可增删的行 | 有 `items` 时按子字段渲染，否则用通用表单 |
| `json` | JSON 文本域 | 边输入边校验，不合法不会写入 |
| `color` | 取色器 + HEX | 存字符串 |
| `code` | 等宽文本域 | 脚本、正则、多行命令 |
| `static` | 纯展示 | 用 `text` 或 `help` 作为内容 |

选项写法：

```yaml
options:
  - { value: chromium, label: Chromium }
  - { value: firefox, label: Firefox }
# 或者
options:
  auto: 自动
  baidu: 百度
```

---

## 条件显示 / 禁用

`visible_if` / `disabled_if` 支持简单表达式，作用域是整份配置：

```yaml
- key: connection.url
  type: text
  label: WebSocket 地址
  visible_if: 'mode == "forward"'

- key: connection.listen_port
  type: number
  label: 监听端口
  visible_if: 'mode == "reverse"'

- key: heartbeat_interval
  type: number
  disabled_if: '!connection.heartbeat_enabled'
```

支持：

- 比较：`==` `!=` `>` `>=` `<` `<=`
- 组合：`&&`、`||`、前缀 `!`
- 字面量：数字、`true` / `false` / `null`、带引号的字符串
- 只写路径表示「为真」，如 `enabled`、`!proxy`

字段被隐藏 ≠ 被删除：隐藏字段的现有值原样保留在文件里。

---

## 主题与自定义 CSS

`theme` 会映射成页面内的 CSS 变量：

| 键 | CSS 变量 | 作用 |
| --- | --- | --- |
| `accent` | `--cu-accent` | 主色（选中、焦点、滑杆） |
| `accent_fg` | `--cu-accent-fg` | 主色上的文字色 |
| `radius` | `--cu-radius` | 圆角 |
| `font` | `--cu-font` | 字体 |
| `surface` | `--cu-surface` | 卡片背景 |
| `border` | `--cu-border` | 边框 |
| `text` | `--cu-text` | 正文色 |
| `muted` | `--cu-muted` | 次要文字色 |
| `background` | — | 页面背景（内联样式） |
| `max_width` | — | 内容最大宽度 |
| `gap` | `--cu-gap` | 分组间距 |

`css` / `css_file` 里的规则会被**自动加作用域前缀**，不会污染整个 WebUI：

```yaml
config_ui:
  theme:
    accent: "#6366f1"
    radius: "12px"
  css: |
    /* & 代表这个配置页的根元素 */
    & .cu-card { box-shadow: 0 1px 2px rgb(15 23 42 / 0.04); }

    /* 用 data-cu-field 精确命中某个字段 */
    & [data-cu-field="browser_type"] select { font-weight: 600; }

    /* @media 里也会自动加前缀 */
    @media (max-width: 700px) {
      & .cu-card { padding: 12px; }
    }

    /* 字段级的圆角、间距都走变量 */
    & input { border-radius: var(--cu-radius); }
```

- `&` 会被替换成页面根选择器；普通选择器会自动补前缀
- `@media` / `@supports` / `@layer` / `@container` 会递归处理
- `@keyframes` / `@font-face` 原样保留
- `@import` / `@charset` 会被丢弃（避免外部资源不可控）

`css_file` 只能指向 `plugins/config/` 目录内的 `.css` 文件，例如
`plugins/config/web_search/ui.css`；写 `css_file: ui.css` 就相对于该配置文件目录。

> 自定义 CSS 是受信任的本地配置，权限等同于「全局配置 → 自定义样式」。
> 出于安全考虑**不支持自定义 JS**。

---

## 没写到的键去哪了？

默认 `show_extra: true`：schema 没声明的键会出现在底部「其他配置（自动生成）」折叠区，
用通用表单渲染，避免因为漏写一段 schema 就把某个配置项藏起来。

如果某个插件想严格限制可编辑范围，可以关掉：

```yaml
config_ui:
  show_extra: false
```

---

## 保存行为（重要）

- 表单只编辑**除了 `config_ui` 之外**的数据；保存时后端把磁盘上的 `config_ui` 原文合并回去，
  所以不可能因为表单保存而丢失它。
- 想改 `config_ui` 本身：切到「源码」模式改，再切回「表单」即可实时看到新界面。
- YAML 保存使用 ruamel 的往返模式：未改动的节点保持原样（包括注释、引号、列表缩进、
  `{ flow: style }`），一次保存只会修改真正变化的行。
- `config_ui` 写坏了（比如不是对象）不会让页面崩掉：会回退到通用表单并显示错误提示。
  单个字段写错只影响那一个字段。

---

## 排查

| 现象 | 检查 |
| --- | --- |
| 还是显示通用表单 | 文件里是否有顶层 `config_ui:`；YAML 缩进是否正确；左侧插件名旁有没有 `✦` 标记 |
| 页面提示 `config_ui 必须是对象` | `config_ui:` 后面应该是缩进的键值对，不能是列表或字符串 |
| CSS 没生效 | 选择器是否用了 `&` 或能自动加前缀的普通选择器；`css_file` 是否在 `plugins/config` 内 |
| 字段不显示 | `visible_if` 条件、或 `sections[].fields` 缩进 |
| 某个键不见了 | 它被写进了 schema 但类型不对？或者 `show_extra: false` 且没声明 |
