#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
DATA="${DS_AGENTS_HOME:-$HOME/Library/Application Support/deepseek-codex-agents}"
[[ "$DATA" = /* && ! -L "$DATA" ]] || { echo 'Invalid absolute installation directory' >&2; exit 1; }
mkdir -p "$DATA"
command -v uv >/dev/null || { echo 'Install uv first (brew install uv).' >&2; exit 1; }
uv run --no-project --python 3.12 python -I scripts/manage.py "${1:?preview | repair | disable | enable | rollback}"
