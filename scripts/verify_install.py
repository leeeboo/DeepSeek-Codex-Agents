"""Exercise first install, MCP handshake, keyless demo and uninstall in a disposable home."""

import json
import os
import subprocess
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def main():
    with tempfile.TemporaryDirectory(prefix="ds-clean-") as folder:
        home = Path(folder).resolve()
        codex = home / ".codex"
        data = home / "Library/Application Support/deepseek-codex-agents"
        env = {
            k: os.environ[k]
            for k in ("PATH", "TMPDIR", "USER", "LOGNAME", "UV_OFFLINE")
            if k in os.environ
        }
        for kind, key in [("cache", "UV_CACHE_DIR"), ("python", "UV_PYTHON_INSTALL_DIR")]:
            env[key] = subprocess.check_output(["uv", kind, "dir"], text=True).strip()
        env.update(
            HOME=str(home),
            CODEX_HOME=str(codex),
            DS_AGENTS_HOME=str(data),
            UV_MANAGED_PYTHON="1",
            UV_NO_CONFIG="1",
        )

        def run(*cmd):
            return subprocess.check_output(cmd, env=env, cwd=home, timeout=180, text=True)

        run(ROOT / "scripts/install.sh")
        config = codex / "config.toml"
        section = tomllib.loads(config.read_text())["mcp_servers"]["deepseek_agents"]
        python = data / "venv/bin/python"
        check(
            section["command"] == str(python) and section["env"] == {"DS_AGENTS_HOME": str(data)},
            "unexpected registration",
        )
        check((codex / "skills/deepseek-delegation/SKILL.md").is_file(), "missing skill")
        check("deepseek-codex-agents managed" in (codex / "AGENTS.md").read_text(), "no rules")
        info = json.loads(
            run(
                python,
                "-I",
                "-c",
                """
import asyncio, json
from deepseek_agents.security import home
from deepseek_agents.doctor import handshake
print(json.dumps(asyncio.run(handshake(home()))))
""",
            )
        )
        check(info["tools"] and info["parent_reply"], "incomplete tool discovery")
        demo = json.loads(run(data / "venv/bin/ds-agents", "demo"))
        check(
            demo["mode"] == "offline"
            and demo["actual_cny"] == 0
            and demo["original_unchanged"]
            and len(demo["integrated"]) == 2,
            "demo failed",
        )
        check(not list((data / "projects").glob("*.json")), "demo left project grants")
        run(ROOT / "scripts/uninstall.sh")
        for file in [config, codex / "AGENTS.md"]:
            check(not file.exists() or not file.read_text().strip(), "registration left behind")
        check(not (codex / "skills/deepseek-delegation").exists(), "skill left behind")
        check((data / "config.toml").exists(), "uninstall deleted user data")
        print("PASS: temporary home, install, handshake, demo, uninstall, data retained")


if __name__ == "__main__":
    main()
