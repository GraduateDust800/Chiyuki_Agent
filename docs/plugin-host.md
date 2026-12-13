# 远程插件宿主（Remote Plugin Host）

把「吃配置」的插件放到另一台常开机器上运行，主程序仍然在本机跑消息适配器和
WebUI。两边通过 TCP 通信：宿主加载真实插件，主程序把它的工具、命令和钩子注册成
**代理对象**，于是配置档案（Profile）、模式（Mode）、`/help` 分组、WebUI 插件列表
全都不需要改动就能识别它们。

```
设备 A：主程序                                  设备 B：插件宿主
ChatSession / QQ / WebUI                       PluginHostServer
ToolRegistry  ──┐                              PluginManager
CommandRegistry ├── TCP + NDJSON (JSON-RPC) ──▶ ToolRegistry
HookManager    ─┤                              CommandRegistry
RemotePluginManager ── 代理插件（Plugin 实例）    HookManager
```

---

## 1. 快速开始（本机先跑通）

```bash
# 1) 生成宿主配置（token 用环境变量，别写进文件）
cp plugin_host.template.json plugin_host.json
export CHIYUKI_REMOTE_TOKEN="$(python -c 'import secrets;print(secrets.token_urlsafe(32))')"

# 2) 启动宿主（独立进程，可另开终端）
python -m src.remote.host_main --config plugin_host.json

# 3) 主程序 config.json 填写 remote_plugins
#    "token": "${CHIYUKI_REMOTE_TOKEN}" 会被展开
#    hosts[0].host 改 127.0.0.1，port 与宿主一致
python main.py
```

连接成功后：

- `/remote` 查看所有宿主、连接状态、延迟、插件/工具数量；
- `/remote reconnect <id>` 立即重连；
- `/remote reload <id>` 重新拉取插件目录；
- WebUI「管理面板 → 远程插件」有同名面板，每 10 秒静默刷新。

未配置 `remote_plugins` 时行为与之前完全一致；`--no-remote-plugins` 可临时忽略。

---

## 2. 主程序配置（`config.json`）

```json
"remote_plugins": {
  "enabled": true,
  "hosts": [
    {
      "id": "gpu-box",
      "host": "192.168.1.50",
      "port": 8710,
      "token": "${CHIYUKI_REMOTE_TOKEN}",
      "plugins": {"include": ["*"], "exclude": []},
      "namespace": "",
      "connect_timeout": 5,
      "call_timeout": 600,
      "retry_interval": 2,
      "retry_max_interval": 60,
      "tag_descriptions": true,
      "hooks": {"enabled": true, "events": ["..."], "async_events": ["..."], "timeout": 10},
      "artifacts": {"enabled": true, "max_files": 8, "max_bytes": 52428800},
      "tls": {"enabled": false, "ca_file": "", "server_hostname": ""}
    }
  ]
}
```

| 字段 | 说明 |
|---|---|
| `id` | 主机标识，也是面板/命令里用的名字；重复会自动改名 |
| `host` / `port` | 宿主地址 |
| `token` | 共享密钥，支持 `${ENV}` 展开；**缺失则跳过该主机** |
| `plugins.include/exclude` | fnmatch 模式，决定哪些远程插件被代理到本地 |
| `namespace` | 非空时插件名统一加 `<namespace>_` 前缀，避免与本地冲突 |
| `tag_descriptions` | 工具描述加 `[host] ` 前缀，帮模型判断执行位置 |
| `hooks.events` | 允许转发的钩子（见下表），默认全部 |
| `hooks.async_events` | 不等待结果的事件（`message:after` 等） |
| `artifacts` | 媒体产物下载上限 |
| `tls` | 双向/单向 TLS；公网建议用 WireGuard/SSH 隧道而不是裸 TCP |

主机条目非法（端口越界、缺 token）只记日志并跳过，不会阻止主程序启动。

### 命名与冲突

- 远程插件默认沿用原名；与已加载插件重名、或配置了 `namespace` 时变成
  `<namespace 或 host_id>_<name>`。
- 远程工具与本地工具重名时自动加 `_<host_id>` 后缀。
- 远程命令与本地命令（含别名）重名时**整条跳过**并告警，不覆盖本地命令。

因为代理就是普通 `Plugin`，配置档案的 `plugins` 白名单、`tools` 白名单、模式的
`excluded_plugins` / `tools` 都直接生效。

---

## 3. 宿主配置（`plugin_host.json`）

见 `plugin_host.template.json`。要点：

| 字段 | 说明 |
|---|---|
| `listen.host` | 默认 `127.0.0.1`；跨机必须显式改 `0.0.0.0` 并配好防火墙 |
| `listen.token` | **必填**，等价于远程代码执行权限 |
| `config_file` | 宿主自己的 `AppConfig`（视觉/摘要模型）；读不到时用最小占位配置 |
| `plugins_dir` | 插件目录，相对路径按配置文件所在目录解析 |
| `plugins.include/exclude` | 只加载需要的插件，减少启动时间 |
| `plugins.deny_frontend` | 默认拒绝 `qq_adapter` / `web_ui`，避免第二个适配器抢占账号 |
| `workspace_mode` | `host` 用宿主自己的目录；`client` 用主程序传来的工作区（需共享挂载） |
| `workspace_map` | `client` 模式下的前缀映射：`{"/home/u/project": "/mnt/proj"}` |
| `concurrency` | 并发执行上限（1–64） |
| `max_result_bytes` | 单次调用返回文本上限，超出截断并标注 |
| `artifacts.roots` | 允许回传的文件根目录（防目录穿越/符号链接逃逸） |
| `allow_remote_shutdown` | 默认关闭；开启后主程序可要求宿主退出 |

宿主进程与主程序完全独立：主程序重启不影响宿主，宿主重启后主程序会自动重连并
重新注册代理。

---

## 4. 支持的钩子

| 事件 | 载荷 | 返回 | 默认模式 |
|---|---|---|---|
| `message:system_injections` | — | 字符串 / 列表 | 同步 |
| `message:context_injections` | `message`, `platform` | `ContextInjection` / 列表 | 同步 |
| `message:before` | `message` | — | 同步 |
| `message:before_process` | `user_message`, `original_message` | — | 同步 |
| `message:after` | `message`, `answer` | — | 异步 |
| `conversation:before_turn` | `message`, `history`(截断), `turn_count` | — | 异步 |
| `conversation:after_turn` | `message`, `response`, `history`, `turn_count` | — | 异步 |
| `tool:before_exec` | `name`, `arguments` | — | 同步 |
| `tool:after_exec` | `name`, `arguments`, `output` | — | 异步 |
| `session:end` | — | — | 异步 |
| `context:compacted` | `summary`, `removed`, `remaining`, `workspace` | — | 异步 |
| `qq:transcribe` | `media` | 字符串 | 同步 |
| `qq:media` | `media` | — | 异步 |

**不转发**：`qq:before_reply`（载荷是适配器内部数据类，且回复决策必须留在前端）、
`chat:before_loop` / `chat:after_loop` / `app:startup` / `app:shutdown` /
`web:start_server`（进程生命周期或含活动对象）。

钩子返回 `ContextInjection` 时会被反序列化还原；一个插件返回多个注入项时按列表
回传，主程序展平后按顺序注入。远程钩子注册在本地插件之后，注入顺序保持在本地之后。

超时/断线一律视为「无返回值」，只记日志，不阻断对话。

---

## 5. 媒体产物回传

远程插件生成的图片/文件有两种发现方式：

1. **显式**：插件调用 `src.media_delivery.deliver_image()`，宿主把它登记为产物并返回
   一个标记（本地运行时行为不变）；
2. **扫描**：解析工具/命令返回的文本或 JSON，识别 `path` / `file` / `saved_to` /
   `images` 等字段以及文本中的绝对路径。

只有位于 `artifacts.roots` 内、确实存在的普通文件才会被接受，数量/大小受
`max_files` / `max_bytes` 限制。主程序分块（1 MiB）下载到
`data/remote_artifacts/<host_id>/`，然后按前端投递：

- **QQ**：图片走 `send_image`，其它走 `send_file`；`.html/.htm` 会按
  `file_share.html.qq_delivery` 先截图（`screenshot`）/只发文件（`file`）/两者都发（`both`）。
- **WebUI**：走 `/api/remote-artifacts/<host>/<file>`，工具结果变成
  `{remote_artifacts: true, host, files: [{name,url,size,mime,kind}]}`，前端直接出卡片，
  不需要模型复述链接；
- **CLI**：文本里的宿主路径替换成本地路径并列出文件。

文本中的远端路径也会被替换为本地路径，避免模型把宿主路径发给用户。

---

## 6. 哪些插件适合远程

**适合**：图文生成、语音识别、代码执行、浏览器/电脑控制、爬虫、重计算。

**不适合**（建议留本地）：依赖前端对象或会话状态的插件，例如 `qq_adapter`、
`web_ui`、`ask`、`stickers`、`silent_treatment`、`context_compactor`、
`knowledge_base`、`long_term_memory`、`self_learning`、`sub_agents`。

原因：

- `ask_user` 在宿主上固定返回空串（没有可交互终端）；
- 远程插件不能调用只存在于主程序的工具；
- `qq:before_reply` 不转发；
- 远程插件的配置文件仍需在宿主机器上维护。

---

## 7. 安全

- token 等价于「能在宿主上执行任意插件代码」的权限。用环境变量注入，不要提交。
- 默认只监听回环。跨机时：
  ```bash
  # 推荐：WireGuard / SSH 隧道，宿主只监听 127.0.0.1
  ssh -N -L 8710:127.0.0.1:8710 gpu-box
  ```
  或启用 TLS（`tls.cert_file` / `key_file`，客户端 `ca_file` / `server_hostname`）。
- 鉴权失败会延迟 200ms 并记录来源 IP；连接数、握手超时、单帧 32 MiB 都有上限。
- 产物路径做 `realpath` 校验，且只接受 `artifacts.roots` 之内的普通文件。

---

## 8. systemd 示例

```ini
# /etc/systemd/system/chiyuki-plugin-host.service
[Unit]
Description=Chiyuki plugin host
After=network-online.target

[Service]
Type=simple
User=richard
WorkingDirectory=/home/richard/Chiyuki_Agent
Environment=CHIYUKI_REMOTE_TOKEN=changeme
ExecStart=/home/richard/Chiyuki_Agent/.venv/bin/python -m src.remote.host_main --config plugin_host.json
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

---

## 9. 排障

| 现象 | 检查 |
|---|---|
| 主程序日志「连接失败」 | 宿主是否启动、端口/防火墙、token 是否一致 |
| `/remote` 显示已连接但没有插件 | 宿主 `plugins.include` 是否包含该插件；插件是否在宿主上加载失败（面板会显示错误） |
| 工具列表里没有远程工具 | 主机离线时工具会被隐藏；检查 `remote_plugins.hosts[].plugins.exclude` |
| 命令冲突告警 | 远程命令与本地命令/别名重名，整条被跳过；用 `namespace` 解决 |
| WebUI 不显示远程文件 | 产物是否在 `artifacts.roots` 内、是否超过大小上限 |
| 长任务超时 | 提高 `call_timeout`；客户端超时不会终止宿主上的执行 |
