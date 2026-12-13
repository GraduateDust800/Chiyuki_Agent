# WebUI 多账号与登录

WebUI 从「谁都能打开就是管理员」改成带账号的单实例多用户界面。本文说明它的行为、
数据布局、配置项与部署注意事项。

> 一句话：**登录态是 HttpOnly Cookie，会话按账号隔离，管理接口只给管理员，
> 但它不是操作系统级沙箱。**

---

## 1. 快速开始

```bash
# 启动（默认 0.0.0.0:8080）
uv run python main.py --web

# 换地址 / 端口
uv run python main.py --web --host 127.0.0.1 --port 9000

# 完全关闭账号系统（回到单用户）
uv run python main.py --web --no-web-auth
```

首次打开页面会进入「创建管理员账号」（用户名 2–32 位字母/数字/`_`/`.`/`-`，
密码至少 6 位）。创建成功后：

- 该账号是 `admin`，可以进入管理面板；
- 升级前 `data/plugin_data/Web/sessions/` 里的会话会被**认领**到该账号下
  （原目录清空、写入 `users/<uid>/`），并留下 `.legacy_claimed` 标记；
- 浏览器拿到 `chiyuki_auth` Cookie（默认 30 天）。

之后其他人可以自行注册（若允许），或者由管理员在「管理面板 → 账号管理」创建。

`auth.enabled: false` 与 `--no-web-auth` 等价，两者都回到「无登录的单用户模式」；
同时存在时以命令行为准。想验证当前生效的值，打开 `/api/auth/status`，
`enabled` 字段就是运行时的真实开关。

> 首次创建账号**不校验邀请码**，因为这是本机的初始化步骤。请先在本机完成管理员
> 创建，再对外开放端口；否则任何先到的人都能抢到管理员。

---

## 2. 数据布局

```
data/plugin_data/Web/
├── accounts.json            # 账号（0600）：uid / 用户名 / 角色 / 密码哈希 / pwd_ver
├── auth_secret              # Cookie 签名密钥（0600，首次自动生成）
├── avatars/<uid>.<ext>      # 个人头像（PNG / JPEG / GIF / WebP，≤2 MB，0644）
├── uploads_owners.json      # 附件 id -> 账号 uid
├── users/<uid>/
│   ├── index.json           # 该账号的会话索引
│   ├── sessions/<sid>.json  # 会话与历史
│   ├── workspaces.json      # 该账号的工作区列表
│   ├── workspace/           # 普通账号的默认工作目录
│   └── .legacy_claimed      # 已认领旧数据的标记
├── sessions/ ...            # 旧数据（认领后清空；--no-web-auth 仍用这里）
└── workspaces.json
```

`accounts.json` 与 `auth_secret` 都是 `0600`，账号密码只以 PBKDF2 哈希形式存在。
删除账号会连同 `users/<uid>/` 整个目录一起清掉。

`auth_secret` 存的是 **64 位十六进制文本**（256 bit 密钥）。老版本若留下的是原始
二进制密钥也能继续用：读取时会统一 `strip` 后作为 HMAC key，签发与校验走同一份
文件，不会因为首尾空白字节而随机掉登录态。

升级 / 回退的行为：

| 场景 | 结果 |
|---|---|
| 旧版直接升级 | 首次启动进入「创建管理员」，创建后旧会话自动认领 |
| 升级后又想回单用户 | `--no-web-auth`（或 `auth.enabled: false`）。注意旧会话已被**移入** `users/<uid>/`，单用户模式看到的是空的 `sessions/`；数据没丢，切回账号模式即可看到 |
| 从单用户切回账号 | 管理员仍是原账号，`users/<uid>/` 下的数据不受影响 |
| 换机器迁移 | 复制整个 `data/plugin_data/Web/`；`auth_secret` 必须一起复制，否则全员下线 |

---

## 3. 配置项

`plugins/config/web/config.json`：

```jsonc
{
  "auth": {
    "enabled": true,             // false = 等价于 --no-web-auth
    "allow_registration": true,  // 允许自助注册（已有账号之后）
    "registration_code": "",     // 非空时注册需要邀请码
    "cookie_days": 30,           // 登录有效期（1-365 天）
    "cookie_secure": false       // 只在 HTTPS 下发送 Cookie
  }
}
```

该段**不会**注入到前端（`window.CHIYUKI_CONFIG` 已剔除 `auth`），邀请码不会泄露。
修改后可立即在「账号管理」保存，无需重启；`--no-web-auth` 优先于配置文件。

---

## 4. 角色与权限

| 能力 | 管理员 | 普通账号 |
|---|---|---|
| 聊天、会话、工作区、上传 / 下载 | ✅（自己的） | ✅（自己的） |
| `/api/admin/*`、`/api/memory/*`、`/api/remote-artifacts/*` | ✅ | ❌ 403 |
| 插件 / 模型 / 人格 / 档案 / 模式 / 配置文件 | ✅ | ❌ 403 |
| 全局设置（思考显示、排队、WebUI 用户名） | ✅ | ❌ 403 |
| 账号管理、注册策略 | ✅ | ❌ 403 |
| 重启 / 停止程序 | ✅ | ❌（前端隐藏按钮，接口也拒绝） |
| 目录选择器 `/api/fs/dirs` | 全盘 | 仅自己的 `workspace/` |

约束：不能删除自己；不能删除 / 降级 / 禁用**最后一个管理员**。

登录与注册按 `(客户端 IP, 用户名)` 计数：5 分钟内失败 5 次后，后续请求直接返回
**HTTP 429**（`code: too_many_attempts`），成功登录清零。客户端 IP 取
`X-Forwarded-For` 的第一段，所以反代透传该头才能正确限流。

### 个人设置（头像 / 昵称）

左下角「账号」菜单里的 **设置** 打开个人资料对话框，只作用于当前登录账号：

| 元素 | 行为 |
|---|---|
| 头像 | 上传 PNG / JPEG / GIF / WebP，服务端**嗅探文件头**（不信 `Content-Type`），上限 2 MB；保存在 `data/plugin_data/Web/avatars/<uid>.<ext>` |
| 昵称 | 写入 `display_name`，留空自动回退到用户名；登录用户名不变 |
| 修改密码 | 仍保留菜单里的独立入口 |

聊天里的「你」气泡头像会优先使用账号头像；没上传过的账号仍使用
`plugins/config/web/config.json` 的 `avatar.user`（全局配置，管理员可改）。

接口（都需要登录，`/api/auth/me*` 虽然属于公开前缀，但处理器自己校验 Cookie）：

| 方法 | 路径 | 说明 |
|---|---|---|
| `PATCH` | `/api/auth/me` | `{"display_name": "..."}`，改自己的昵称 |
| `POST` | `/api/auth/me/avatar` | `multipart/form-data` 字段 `file`；返回更新后的账号 |
| `DELETE` | `/api/auth/me/avatar` | 移除头像（同时删文件） |
| `GET` | `/api/avatars/<uid>` | 已登录用户可读；`Cache-Control: private` + `ETag`，URL 带 `?v=<avatar_updated_at>` 做缓存刷新 |

头像文件名只接受 `<uid>.<ext>` 形式，`accounts.json` 被篡改也无法读到 `avatars/`
目录之外的文件；删除账号时头像一并清理。账号系统关闭（`--no-web-auth`）时没有
uid，前端隐藏「设置」入口。

---

## 5. 隔离了什么，没有隔离什么

**隔离（服务端强制）：**

- `GET /api/sessions`、Socket `state:init` / `sessions:updated` 只返回本账号的会话；
- 按 id 访问别人的会话（history / clear / rename / delete / switch / send / abort /
  continue / set_mode / ask_answer）返回 404 或被忽略；
- 工作区列表、工作区增删改、`/api/fs/dirs` 都按账号过滤；
- 附件下载 `/api/files/<id>` 校验归属（升级前的旧附件仅管理员可读）；
- 广播按账号房间（`user:<uid>`）发送，别的账号收不到你的事件。
- `context_compactor` 的「工作区背景」摘要按**账号 + 平台 + 工作区**隔离：即使两个账号把
  工作区指到同一目录，也不会互相进入 `<workspace_sessions>`（`workspace_digest.isolation`
  可关闭账号隔离，默认开启）。

**没有隔离：**

- 模型工具（`shell`、`file_ops` 等）仍以**主程序用户**身份运行，能读到服务器上的
  任何文件 —— 这是能力设计，不是漏洞；不要用它做多租户隔离。
- 同一人格的「全局记忆」仍会被同人格的所有账号共享；账号名只用于
  `person:web:<username>` 这个 scope。（开启 `long_term_memory` 的
  `isolation.platform` / `isolation.workspace` 后，普通记忆按
  「会话 + 平台 + 工作区」隔离，但显式的 `scope=global` 公共记忆、
  以及 `isolation.legacy` 打开时的旧格式记录仍可能被跨账号召回。）
- 管理员的模型 / 插件配置对所有人生效。
- 其它插件自带的管理页（`:8081`、`:8090`–`:8095`、`:6701`–`:6703`）**不校验**这套账号
  Cookie，只看各自的 token —— 请分别用 `--*-token` 保护，或只绑 `127.0.0.1`。

要真正隔离互不信任的用户，请用容器 / 独立进程 / 独立实例分别跑。

---

## 6. 反向代理与 HTTPS

公网部署必须套 HTTPS，并建议同时打开 `auth.cookie_secure`：

```nginx
server {
    listen 443 ssl;
    server_name chiyuki.example.com;

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        # Socket.IO / WebSocket 升级
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_read_timeout 3600s;
    }
}
```

要点：

- **必须**透传 `Host` 和 `X-Forwarded-For`：写接口会校验 `Origin` 与 `Host` 是否一致
  （CSRF 防护），登录限流也按 `X-Forwarded-For` 的第一个地址计数。
- 开启 `cookie_secure: true` 后，纯 HTTP 访问将拿不到 Cookie（这是预期行为）。
- 反向代理只有一个上游时无需额外配置 CORS —— Socket.IO 已改成同源模式。

---

## 7. 运维小抄

```bash
# 重置某个账号的密码
#  · 有另一个管理员：登录后「账号管理 → 重置密码」
#  · 没有：在终端执行（会提示输入新密码）
uv run python scripts/reset_web_password.py --list
uv run python scripts/reset_web_password.py --username admin

# 让所有人重新登录（轮换签名密钥）
rm data/plugin_data/Web/auth_secret   # 重启后自动重建，所有旧 Cookie 失效

# 回到单用户模式（旧会话在 users/<uid>/ 里，不会被读）
uv run python main.py --web --no-web-auth

# 备份 / 迁移（auth_secret 必须一起复制，否则所有人要重新登录）
cp -a data/plugin_data/Web ~/web-backup-$(date +%F)
```

Cookie 令牌格式：`v1.<uid>.<iat>.<pwd_ver>.<hmac-sha256>`。改密码会让 `pwd_ver`
自增，因此旧 Cookie 立即失效；签名校验用 `auth_secret`，轮换它等于强制全员下线。
`auth_secret` 是 64 位十六进制文本，`0600`。

---

## 8. 自检清单

升级或部署后按顺序过一遍：

```bash
# 1) 账号系统是否开启
curl -s localhost:8080/api/auth/status | python -m json.tool

# 2) 未登录访问受保护接口 -> 401
curl -s -o /dev/null -w '%{http_code}\n' localhost:8080/api/sessions

# 3) 单元 + 集成测试（27 条，约 5 秒）
uv run python -m unittest tests.test_web_accounts tests.test_web_auth_api

# 4) 语法检查
uv run python -m compileall -q src plugins scripts main.py

# 5) 前端类型检查（需要 web/ 下的 node_modules）
cd web && npx tsc --noEmit
```

手工项：两个浏览器分别登录 A / B 账号，确认会话列表、历史、工作区互不可见；
普通账号打开「管理面板」入口应看不到，直接请求 `/api/admin/overview` 返回 403；
退出登录后 `/api/sessions` 回到 401。

---

## 9. 相关代码

| 文件 | 职责 |
|---|---|
| `src/web_accounts.py` | 账号存储、PBKDF2、Cookie 令牌、角色与限流、头像文件 |
| `plugins/web_ui/auth.py` | HTTP / Socket.IO 侧的鉴权封装 |
| `plugins/web_ui/server.py` | 鉴权中间件、`/api/auth/*`、`/api/avatars/<uid>`、按账号过滤与广播 |
| `plugins/web_ui/session_manager.py` | 会话 / 工作区按 owner 分区，认领旧数据 |
| `plugins/web_ui/storage.py` | `users/<uid>/` 路径与越权校验 |
| `web/src/store/AuthContext.tsx` | 前端登录态（loading / setup / anonymous / authenticated）与个人资料动作 |
| `web/src/components/auth/LoginPage.tsx` | 登录 / 注册 / 创建管理员 |
| `web/src/components/auth/AccountMenu.tsx` | 左下角账号菜单（设置 / 修改密码 / 退出） |
| `web/src/components/auth/ProfileModal.tsx` | 个人设置对话框（头像、昵称） |
| `web/src/components/admin/AccountsSection.tsx` | 管理面板账号管理 |

测试覆盖：密码哈希与盐、令牌签发 / 过期 / 篡改 / 改密失效、最后一个管理员保护、
路径穿越、限流 429、`auth.enabled` 开关、真实 ASGI 下的跨账号隔离，以及头像
上传 / 替换 / 删除 / 类型与大小校验、昵称修改（`tests.test_web_profile_api`）。

```bash
uv run python -m unittest tests.test_web_accounts tests.test_web_auth_api tests.test_web_profile_api -v
```
