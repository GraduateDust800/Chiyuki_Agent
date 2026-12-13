#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

skip_web=0
for arg in "$@"; do
    case "$arg" in
        --skip-web) skip_web=1 ;;
        -h|--help)
            cat <<'HELP'
用法: ./setup.sh [--skip-web]

  --skip-web   不拉取、不构建 WebUI 前端（WebUI 会回退到内置旧版界面）
HELP
            exit 0 ;;
        *) echo "未知参数: $arg（-h 查看用法）" >&2; exit 2 ;;
    esac
done

if ! command -v uv >/dev/null 2>&1; then
    echo "安装 uv..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$PATH"
fi

echo "同步 Python 依赖..."
uv sync

echo "安装插件依赖（可选，失败不影响核心功能）..."
if [ -x .venv/bin/python ]; then
    find plugins -maxdepth 2 -name requirements.txt -print0 2>/dev/null \
      | while IFS= read -r -d '' req; do
            echo "  - $req"
            uv pip install --python .venv/bin/python -r "$req" || true
        done
fi

# WebUI 前端源码在独立仓库里，这里拉取到 web/ 再构建到
# plugins/web_ui/static/dist/。失败不阻塞主程序安装。
if [ "$skip_web" = 1 ]; then
    echo "已跳过 WebUI 前端（--skip-web）。"
elif command -v npm >/dev/null 2>&1; then
    echo "拉取并构建 WebUI 前端..."
    if ! bash scripts/fetch_webui.sh; then
        echo "警告: 前端构建失败，WebUI 会回退到内置旧版界面。" >&2
        echo "      排查后可重试: bash scripts/fetch_webui.sh" >&2
    fi
else
    echo "未检测到 npm，跳过 WebUI 前端；WebUI 会使用内置旧版界面。"
    echo "装好 Node.js ≥ 20 后运行: bash scripts/fetch_webui.sh"
fi

echo "完成。"
