#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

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

echo "完成。"
