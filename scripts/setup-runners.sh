#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
DATA="$HOME/Library/Application Support/deepseek-codex-agents"
if [[ -n "${DS_AGENTS_HOME:-}" ]]; then DATA="$DS_AGENTS_HOME"; fi
[[ "$DATA" = /* && ! -L "$DATA" ]] || exit 1
PY="$DATA/venv/bin/python"
if [[ ! -x "$PY" ]]; then PY=".venv/bin/python"; fi
"$PY" -I - <<'PY'
import base64,hashlib,subprocess
from deepseek_agents.scenario import CORE, IMAGES
from deepseek_agents.security import home,atomic,private_dir,require
from deepseek_agents.sandbox import docker
root=private_dir(home())
for image in IMAGES.values():
    cli=docker(root)
    if subprocess.run(cli+["image","inspect",image],capture_output=True,check=False).returncode:
        subprocess.run(cli+["pull",image],check=True)
path=root/'playwright-core-1.66.1.tgz'
if not path.exists():
    raw=subprocess.check_output(["/usr/bin/curl","-q","--fail","--silent","--show-error","--max-time","120","--max-filesize","8000000","https://registry.npmjs.org/playwright-core/-/playwright-core-1.66.1.tgz"])
    require(base64.b64encode(hashlib.sha512(raw).digest()).decode()==CORE,"unexpected npm package")
    atomic(path,raw)
from deepseek_agents.scenario import core
core(root)
print("Offline scenarios ready")
PY
