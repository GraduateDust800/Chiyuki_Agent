# 千雪主程序（消息适配器）

本包只包含主程序和消息适配器插件，重插件通过 TCP 连接本机
`192.168.101.165:8710` 的插件宿主（另一个包）。

## 包含的插件

- `qq_adapter`（QQ / OneBot v11）
- `web_ui`（WebUI 与管理面板）
- `stickers`、`file_share`、`silent_treatment`、`context_compactor`、`ask`
  （与前端/会话强耦合，必须留在主程序）
- 根目录核心插件：`admin`、`Basic_Rules`、`daily_mode`、`datetime_info`、`file_ops`

其余插件（图像生成、代码执行、电脑控制、语音识别、长期记忆等）在
`Chiyuki_Agent-plugin-host-20261112.zip` 中，由本机 `192.168.101.165` 上的宿主进程提供。

## 启动

```bash
bash setup.sh          # 首次：安装 uv / Python 依赖 / 插件依赖
bash run-main.sh --web --qq
```

也可以单独启用：

```bash
bash run-main.sh --web          # 只开 WebUI
bash run-main.sh --qq --qq-only # 只开 QQ
```

## 远程插件

`config.json` 已写入：

- 主机 id：`chiyuki-host`
- 地址：`192.168.101.165:8710`
- token：已生成并写入（与宿主包一致，请勿外传）

启动顺序：先启动宿主包，再启动主程序。主程序启动后：

```bash
/remote
/remote reconnect chiyuki-host
/remote reload chiyuki-host
```

宿主离线时主程序照常启动，只是远程工具暂时隐藏。

## 端口与地址

所有带管理页的插件都能在命令行覆盖监听地址（命令行 > 插件 config.yaml > 默认值）：

```bash
bash run-main.sh --web --host 0.0.0.0 --port 8080 \
  --kb-port 8092 --kb-token t0ken \
  --skills-port 8094 --self-learning-port 8093 \
  --file-share-host 0.0.0.0 --file-share-token t0ken \
  --stickers-token t0ken --qq-panel-host 127.0.0.1 --qq-panel-port 6701
```

## 登录与多账号

主 WebUI 首次打开会要求创建管理员账号，之后每个账号只看到自己的会话、工作区与
历史；管理接口只对管理员开放。完整说明见 `docs/webui-accounts.md`。

要点：

- 首次登录前请先确认 `plugins/config/web/config.json` 的 `auth.enabled`。
  想回到旧的单用户模式：`bash run-main.sh --web --no-web-auth`。
- 公网访问必须套 HTTPS 反向代理，并建议设 `auth.cookie_secure: true`；
  反代需透传 `Host`、`X-Forwarded-For` 与 WebSocket 升级头。
- 忘记密码：用另一个管理员在「账号管理」里重置；唯一的管理员也忘了密码时，
  在终端执行
  `uv run python scripts/reset_web_password.py --list` 查看账号，
  再执行 `uv run python scripts/reset_web_password.py --username <账号名>`
  按提示设置新密码（可加 `--password` 一次性指定）。删除 `auth_secret` 只会让
  所有人退出登录，不会重置密码。
- `plugins/config/web/config.json` 里的 `auth.enabled: false` 与 `--no-web-auth`
  等价；命令行优先。账号数据在 `data/plugin_data/Web/`，升级前请一并备份。

## 注意

- 本包内的 `config.json`、`plugins/config/qq_adapter/config.yaml` 含真实
  API Key / OneBot token / 管理员 QQ 号，**不要把压缩包发给别人**。
- 为控制体积，没有打包 `data/plugin_data/Web/uploads`（4.3G）和
  `data/plugin_data/file_share`（3.2G）。已有 Web 会话的图片/附件会显示缺失，
  新产生的文件正常。
- 已打包 WebUI 构建产物，无需 `npm`；如需改前端，请到
  [Chiyuki_Agent-WebUI](https://github.com/GraduateDust800/Chiyuki_Agent-WebUI)
  改完再运行 `bash scripts/fetch_webui.sh` 重新构建。
