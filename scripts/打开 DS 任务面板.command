#!/bin/zsh
set -eu
exec /usr/bin/env -i HOME="$HOME" LANG=en_US.UTF-8 PATH=/usr/bin:/bin \
  "$HOME/Library/Application Support/deepseek-codex-agents/venv/bin/ds-agents" dashboard
