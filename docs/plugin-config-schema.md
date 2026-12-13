# 插件配置 Schema 与自动生成

插件可以把默认配置「写在代码旁边」：在插件包目录里放一份 schema，主程序在启动时
（插件发现之前）就会为缺少配置文件的插件生成 `plugins/config/<插件>/config.yaml`。

- **只补缺，不覆盖**：目标文件已存在就原样保留，用户编辑永远优先。
- **生成物是普通配置**：带注释的 YAML（或 JSON），和手写配置完全等价，可以随意修改、
  删除（删除后下次启动会按 schema 再生成一份）。
- 生成发生在 `plugin_manager.discover("plugins")` 之前，所以新插件第一次加载就能读到
  自己的默认配置。

## 文件名与位置

schema 必须放在**插件包目录**里（单文件 `.py` 插件不支持），按以下顺序查找第一个存在的：

```
config.schema.yaml
config.schema.yml
config.schema.json
schema.yaml
schema.yml
schema.json
```

配置目录默认与插件包同名；`web_ui` 这类包名和配置目录不一致的，内置了别名
（`web_ui` → `web`）。也可以在 schema 里用 `config_dir` 显式指定。

## Schema 格式

```yaml
# 可选：生成文件头里的标题
title: 语音识别
description: |
  语音转文字（ASR）。
  第二行说明会一并写进注释。

# 可选：配置目录名（plugins/config/<config_dir>/），默认与插件包同名
config_dir: voice_recognition
# 可选：目标文件名，默认 config.yaml；以 .json 结尾时生成 JSON
file: config.yaml

fields:
  enabled:
    type: boolean
    default: true
    description: 是否启用插件

  asr:
    type: object
    description: 语音识别参数
    fields:
      language:
        type: string
        default: zh
        description: 识别语言
      temperature:
        type: number
        default: 0.1
      model:
        type: string
        default: ""

  search_dirs:
    type: array
    items: {type: string}
    default: []

  system_prompt:
    type: string
    default: |
      第一行提示词
      第二行提示词
```

也支持「裸值」简写：`fields: {enabled: true, port: 8080}`，标量本身就是默认值。

### 字段说明

| 键 | 说明 |
| --- | --- |
| `type` | `boolean` / `integer` / `number` / `string` / `array` / `object`。省略时按 `default` 推断。 |
| `default` | 生成时写入的值。省略则按类型取零值：`false` / `0` / `0.0` / `""` / `[]` / `{}`。 |
| `description` | 生成成该字段上方的 YAML 注释（别名 `doc` / `comment` / `help`）。多行会逐行加 `#`。 |
| `fields` | `type: object` 的子字段（与顶层 `fields` 同构）。 |
| `items` | `type: array` 的元素类型（目前生成标量列表）。 |

### 根节点是数组

有些配置本身就是一个列表（例如 MCP 服务器列表）。用 `root: array` 声明，`default` 写完整
的默认数组；此时 `fields` 不参与根节点生成，`items` 只用于说明元素结构：

```yaml
file: config.json
root: array
default: []
items:
  type: object
  fields:
    name: {type: string}
    url: {type: string}
```

`default` 必须是 list，否则生成时会报错。根数组目前只生成 JSON 配置（YAML 也能渲染，但
目标文件一般选 `.json`）。

顶层还可以放 `config_ui`，它会原样追加到生成文件末尾（只用于 WebUI 表单呈现，不会传给
插件）。格式见 [plugin-config-ui.md](plugin-config-ui.md)。

## 生成规则

- 字符串：能安全地不加引号就原样写入；`"true"`、`0.0.0.0` 这类会加双引号；多行字符串用
  `|` / `|-` 块标量（保证 `yaml.safe_load` 能读回原值）。
- 列表：短列表写成 `[a, b]`，长的写成 `- ` 分块列表。
- 对象：按 `fields` 展开成嵌套映射。
- 文件头会写明来源 schema，以及「可以直接修改、已存在的文件不会被覆盖」。

## 手动执行

```bash
# 生成所有缺失的插件配置（已存在的跳过）
uv run python -m src.config_schema

# 只报告，不写盘
uv run python -m src.config_schema --dry-run

# 非默认目录
uv run python -m src.config_schema --plugins ./plugins --config-root ./plugins/config
```

输出每个新建文件的来源 schema；解析失败（schema 根节点不是对象、目标路径跑到
`plugins/config` 之外等）会以非零退出码报错，但不影响其它插件。

## Python API

```python
from src.config_schema import ensure_plugin_configs, render_config, load_schema

for report in ensure_plugin_configs():
    print(report["plugin"], report["status"], report["target"])

schema = load_schema("plugins/voice_recognition/config.schema.yaml")
print(render_config(schema, "voice_recognition"))
```

`status` 取值：`created`（本次生成）、`exists`（已存在，未动）、`no-schema`（插件没带
schema）、`error`（schema 或路径有问题，`error` 字段带原因）。
