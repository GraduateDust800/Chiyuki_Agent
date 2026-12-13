#!/usr/bin/env bash
# 拉取（或更新）WebUI 前端源码并构建。
#
# 前端源码在独立仓库里，不随主仓库分发：
#   https://github.com/GraduateDust800/Chiyuki_Agent-WebUI
# 默认克隆到 ./web/，构建产物输出到 ./plugins/web_ui/static/dist/。
#
# 用法:
#   bash scripts/fetch_webui.sh              # 拉取/更新 + 构建
#   bash scripts/fetch_webui.sh --no-pull    # 只用本地已有的 web/ 构建
#   bash scripts/fetch_webui.sh --no-build   # 只拉取，不构建
#   bash scripts/fetch_webui.sh --force      # web/ 存在但不是 git 仓库时，备份后重新克隆
#
# 环境变量:
#   CHIYUKI_WEBUI_REPO    仓库地址（默认官方仓库，可指向自己的 fork）
#   CHIYUKI_WEBUI_BRANCH  分支（默认 main）
set -euo pipefail
cd "$(dirname "$0")/.."

REPO="${CHIYUKI_WEBUI_REPO:-https://github.com/GraduateDust800/Chiyuki_Agent-WebUI.git}"
BRANCH="${CHIYUKI_WEBUI_BRANCH:-main}"
WEB_DIR="web"
DIST_DIR="plugins/web_ui/static/dist"

pull=1
build=1
force=0
for arg in "$@"; do
    case "$arg" in
        --no-pull)  pull=0 ;;
        --no-build) build=0 ;;
        --force)    force=1 ;;
        -h|--help)  sed -n '2,17p' "$0"; exit 0 ;;
        *) echo "未知参数: $arg（-h 查看用法）" >&2; exit 2 ;;
    esac
done

if [ "$pull" = 1 ]; then
    if [ -d "$WEB_DIR/.git" ]; then
        echo "更新前端源码（$WEB_DIR）..."
        # 本地改过前端时 pull 会失败，此时保留本地改动继续构建，比强推/强 reset 安全。
        if ! git -C "$WEB_DIR" pull --ff-only; then
            echo "警告: 更新失败（可能有本地改动或网络问题），继续用现有源码构建。" >&2
        fi
    elif [ -e "$WEB_DIR" ]; then
        if [ "$force" != 1 ]; then
            echo "错误: $WEB_DIR 已存在但不是 git 仓库。" >&2
            echo "      把它挪走，或者加 --force（会先备份成 $WEB_DIR.backup.<时间戳>）。" >&2
            exit 1
        fi
        backup="$WEB_DIR.backup.$(date +%Y%m%d%H%M%S)"
        echo "$WEB_DIR 不是 git 仓库，先备份到 $backup"
        mv "$WEB_DIR" "$backup"
        git clone --depth 1 -b "$BRANCH" "$REPO" "$WEB_DIR"
    else
        echo "拉取前端源码: $REPO ($BRANCH)"
        git clone --depth 1 -b "$BRANCH" "$REPO" "$WEB_DIR"
    fi
fi

if [ "$build" = 0 ]; then
    exit 0
fi

if [ ! -f "$WEB_DIR/package.json" ]; then
    echo "错误: 找不到 $WEB_DIR/package.json，先运行不带 --no-pull 的版本。" >&2
    exit 1
fi

if ! command -v npm >/dev/null 2>&1; then
    echo "错误: 未找到 npm。请安装 Node.js ≥ 20（自带 npm）后重试。" >&2
    echo "      暂不构建也可以：WebUI 会回退到内置的旧版静态界面。" >&2
    exit 1
fi

echo "安装前端依赖..."
mkdir -p "$DIST_DIR"
if ! (cd "$WEB_DIR" && npm ci); then
    echo "npm ci 失败，改用 npm install 重试..." >&2
    (cd "$WEB_DIR" && npm install)
fi

echo "构建前端..."
(cd "$WEB_DIR" && npm run build)

echo "完成: $DIST_DIR/index.html"
