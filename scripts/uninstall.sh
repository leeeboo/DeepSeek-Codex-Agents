#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
DATA="${DS_AGENTS_HOME:-$HOME/Library/Application Support/deepseek-codex-agents}"
if [[ -x "$DATA/venv/bin/python" ]]; then
    "$DATA/venv/bin/python" -I scripts/manage.py uninstall
else
    uv run --no-project --python 3.12 python -I scripts/manage.py uninstall
fi
