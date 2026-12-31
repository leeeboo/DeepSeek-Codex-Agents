"""Build the redistributable, non-editable Apple Silicon runtime from the frozen lock."""

import argparse
import os
import platform
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(*args, **opts):
    subprocess.run(args, check=True, **opts)


def build(kit, identity):
    if platform.machine() != "arm64" or sys.version_info[:2] != (3, 12):
        raise RuntimeError("requires managed arm64 Python 3.12")
    base = Path(sys.base_prefix)
    runtime = kit / "Runtime"
    bin = runtime / "bin"
    bin.mkdir(parents=True)
    lib = runtime / "lib"
    library = lib / "libpython3.12.dylib"
    std = lib / "python3.12"
    shutil.copytree(
        base / "lib/python3.12",
        std,
        ignore=shutil.ignore_patterns(
            "__pycache__",
            "site-packages",
            "*.pyc",
            "config-3.12-darwin",
            "_tkinter*.so",
            "ensurepip",
            "idlelib",
            "tkinter",
        ),
    )
    shutil.copy2(base / "lib" / library.name, library)
    run("install_name_tool", "-id", "@loader_path/../lib/" + library.name, library)
    shutil.copy2(base / "bin/python3.12", bin / "python")
    host = bin / "ds-keychain-host"
    run(
        "xcrun",
        "clang",
        "-Os",
        "-Wall",
        "-Werror",
        "-DPORTABLE",
        "-I",
        sysconfig.get_path("include"),
        ROOT / "scripts/keychain_host.c",
        library,
        "-framework",
        "Security",
        "-framework",
        "CoreFoundation",
        "-o",
        host,
    )
    with tempfile.TemporaryDirectory() as work:
        env = {**os.environ, "UV_PROJECT_ENVIRONMENT": work + "/deps"}
        env.pop("VIRTUAL_ENV", None)
        run(
            "uv",
            "sync",
            "--frozen",
            "--no-dev",
            "--no-editable",
            "--python",
            "3.12",
            env=env,
            cwd=ROOT,
        )
        shutil.copytree(
            Path(work) / "deps/lib/python3.12/site-packages",
            std / "site-packages",
            ignore=shutil.ignore_patterns(
                "*.pyc",
                "__pycache__",
                "direct_url.json",
                "uv_cache.json",
                "_virtualenv.*",
                ".lock",
                ".gitignore",
            ),
        )
    launcher = bin / "ds-agents"
    launcher.write_text('#!/bin/sh\nexec "${0%/*}/python" -IB -m deepseek_agents.cli "$@"\n')
    launcher.chmod(0o755)
    for name in (
        "config.example.toml",
        "AGENTS.example.md",
        "LICENSE",
        "THIRD_PARTY.md",
        "skills/deepseek-delegation/SKILL.md",
        "skills/deepseek-delegation/agents/openai.yaml",
        "scripts/manage.py",
        "scripts/upgrade.py",
        "scripts/upgrade_progress.py",
        "scripts/monitor_upgrade.py",
        "scripts/distribution.py",
        "scripts/example.py",
    ):
        dest = kit / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, dest)
    for config in std.glob("_sysconfigdata*.py"):
        config.write_text(config.read_text().replace(str(base), "/usr/local"))
    for f in kit.rglob("*"):
        if f.is_symlink():
            raise RuntimeError("unexpected link")
        if f.is_file() and os.fsencode(Path.home()) + b"/" in f.read_bytes():
            raise RuntimeError("local path in " + str(f.relative_to(kit)))
    for f in [*sorted(lib.rglob("*.so")), library, bin / "python", host]:
        args = [
            "codesign",
            "-f",
            "--options",
            "runtime",
            "--sign",
            identity,
            "--timestamp" if identity != "-" else "--timestamp=none",
        ]
        if f == host:
            args.extend(["--identifier", "local.codex.deepseek.keychain-host"])
        run(*args, f)
    run(bin / "python", "-IB", "-c", "import _ssl,sqlite3,pydantic_core,deepseek_agents.cli")
    run(launcher, "demo")


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("kit", type=Path)
    cli.add_argument("--sign", default="-")
    args = cli.parse_args()
    build(args.kit, args.sign)
