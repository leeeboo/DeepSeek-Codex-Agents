#!/bin/bash
# Maintainer entry point. No arguments = local rehearsal, never publication.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
unset DEEPSEEK_API_KEY DS_LIVE_TEST DS_LIVE_BATCH DS_UPGRADE_GUI UV_PROJECT_ENVIRONMENT VIRTUAL_ENV
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin"
export GH_PROMPT_DISABLED=1 GIT_TERMINAL_PROMPT=0 GH_HOST=github.com
exec uv run --frozen --python 3.12 python -IB scripts/publish.py "$@"
