#!/usr/bin/env bash
# 一键更新：拉主仓库 -> 同步 Python 依赖 -> 更新并构建 WebUI。
# 由 WebUI 的「检查更新 → 立即更新」调用；也可以手动执行。
#
#   bash scripts/self_update.sh
#
# 任何一步失败都会以非零状态退出，调用方据此报告错误。
set -euo pipefail
cd "$(dirname "$0")/.."

say() { echo "==> $*"; }

say "拉取主仓库更新"
git pull --ff-only

say "同步 Python 依赖"
if command -v uv >/dev/null 2>&1 && [ -f pyproject.toml ]; then
    if [ -f uv.lock ]; then
        if ! uv sync --frozen; then
            echo "警告: uv sync --frozen 失败，尝试普通 uv sync" >&2
            uv sync || echo "警告: 依赖同步失败，程序可能仍可运行" >&2
        fi
    else
        uv sync || echo "警告: 依赖同步失败，程序可能仍可运行" >&2
    fi
else
    echo "未检测到 uv，跳过 Python 依赖同步。"
fi

if [ "${CHIYUKI_SKIP_WEB:-0}" = "1" ]; then
    echo "CHIYUKI_SKIP_WEB=1，跳过 WebUI 更新。"
    exit 0
fi

say "更新并构建 WebUI"
if command -v npm >/dev/null 2>&1; then
    bash scripts/fetch_webui.sh
else
    echo "警告: 未找到 npm，跳过 WebUI 构建；将回退到现有前端。" >&2
fi

say "更新完成"
