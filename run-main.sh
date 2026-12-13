#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

# WebUI 前端源码不随主仓库分发：缺构建产物时先拉取并构建一次。
# 失败不阻塞启动，server.py 会回退到内置的旧版静态界面。
if [ ! -f plugins/web_ui/static/dist/index.html ]; then
    case " $* " in
        *" --web "*)
            echo "未找到 WebUI 构建产物，正在拉取并构建前端..."
            bash scripts/fetch_webui.sh \
              || echo "前端构建失败，WebUI 将回退到内置旧版界面（可稍后重试 bash scripts/fetch_webui.sh）。" >&2
            ;;
    esac
fi

exec uv run python main.py "$@"
