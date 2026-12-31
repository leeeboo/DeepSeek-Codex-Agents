"""Optional local marketplace for one Mac. Requires the installed runtime. Never copy credentials."""

import json
import os
import shutil
import sys
import tomllib
from pathlib import Path


def save(path, obj):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: python scripts/package_plugin.py NEW_OUTPUT_DIRECTORY")
    os.umask(0o077)
    repo = Path(__file__).resolve().parents[1]
    data = Path(
        os.environ.get(
            "DS_AGENTS_HOME", Path.home() / "Library/Application Support/deepseek-codex-agents"
        )
    ).absolute()
    python = data / "venv/bin/python"
    if not python.is_file():
        raise SystemExit("Install the runtime first")
    dest = Path(sys.argv[1]).absolute()
    dest.mkdir(mode=0o700, parents=True, exist_ok=False)
    name = "deepseek-codex-agents"
    plugin = dest / "plugins" / name
    save(
        dest / ".agents/plugins/marketplace.json",
        {
            "name": "local-deepseek",
            "interface": {"displayName": "Local DeepSeek"},
            "plugins": [{"name": name, "source": {"source": "local", "path": "./plugins/" + name}}],
        },
    )
    save(
        plugin / ".codex-plugin/plugin.json",
        {
            "mcpServers": "./.mcp.json",
            "skills": "./skills/",
            "name": name,
            "version": tomllib.loads((repo / "pyproject.toml").read_text())["project"]["version"],
            "description": "Explicitly delegated local DeepSeek workers",
        },
    )
    save(
        plugin / ".mcp.json",
        {
            "mcpServers": {
                "deepseek_agents": {
                    "command": str(python),
                    "args": ["-I", "-m", "deepseek_agents.server"],
                    "env": {"DS_AGENTS_HOME": str(data)},
                }
            },
        },
    )
    for f in ("SKILL.md", "agents/openai.yaml"):
        rel = Path("skills/deepseek-delegation") / f
        (plugin / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(repo / rel, plugin / rel)
    print(dest)


if __name__ == "__main__":
    main()
