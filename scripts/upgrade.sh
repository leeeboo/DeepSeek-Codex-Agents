#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
export PATH="${PATH}:/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin"
unset DEEPSEEK_API_KEY UV_PROJECT_ENVIRONMENT VIRTUAL_ENV DS_LIVE_TEST DS_LIVE_BATCH
case "${1:-all}" in
  monitor|-h|--help) exec /usr/bin/python3 -I scripts/upgrade.py "$@" ;;
  all|mcp)
    command -v uv >/dev/null || { echo "请先安装 uv" >&2; exit 1; }
    exec uv run --no-project --python 3.12 python -I scripts/upgrade.py "$@" ;;
  *) echo "用法: ./scripts/upgrade.sh [all|mcp|monitor]" >&2; exit 2 ;;
esac
