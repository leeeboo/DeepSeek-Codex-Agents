"""Manage only our two delimited blocks and listed skill files, preserving user bytes."""

import fcntl
import hashlib
import json
import os
import shlex
import stat
import subprocess
import sys
import time
import tomllib
from contextlib import nullcontext
from pathlib import Path

os.environ.pop("DEEPSEEK_API_KEY", None)
repo = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo / "src"))
sys.path.insert(0, str(repo / "scripts"))
from deepseek_agents.security import atomic, home, private_dir, require

data = private_dir(home())
codex = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).absolute()
codex.mkdir(mode=0o700, parents=True, exist_ok=True)
skill = codex / "skills/deepseek-delegation"
python = data / "venv/bin/python"
block = f"""[mcp_servers.deepseek_agents]
command = {json.dumps(str(python), ensure_ascii=False)}
args = ["-I", "-m", "deepseek_agents.server"]
startup_timeout_sec = 20
tool_timeout_sec = 60
[mcp_servers.deepseek_agents.env]
DS_AGENTS_HOME = {json.dumps(str(data), ensure_ascii=False)}"""
marker = "deepseek-codex-agents managed v1"


def snapshot(path):
    require(not path.is_symlink(), "refusing symlink")
    if not path.exists():
        return None
    require(path.is_file() and path.stat().st_nlink == 1, "not a regular independent file")
    return path.read_bytes()


def plan(name, body, comment, install):
    path = codex / name
    before = snapshot(path) or b""
    start = ("\n" + comment.format("BEGIN " + marker) + "\n").encode()
    stop = ("\n" + comment.format("END " + marker) + "\n").encode()
    require(before.count(start) == before.count(stop) <= 1, "invalid managed markers")
    if start in before:
        pre, _, rest = before.partition(start)
        inside, end, post = rest.partition(stop)
        require(end and marker.encode() not in inside, "malformed block")
        if name == "config.toml":
            prior = tomllib.loads(inside.decode())
            require(
                list(prior) == ["mcp_servers"]
                and list(prior["mcp_servers"]) == ["deepseek_agents"]
                and prior["mcp_servers"]["deepseek_agents"].get("command") == str(python),
                "different installation or unrelated configuration in managed block",
            )
    else:
        require(marker.encode() not in before, "unexpected partial marker")
        pre, post = before, b""
    plain = pre + post
    if name == "config.toml":
        parsed = tomllib.loads(plain.decode())
        require(
            "deepseek_agents" not in parsed.get("mcp_servers", {}), "unmanaged server name conflict"
        )
    after = pre + (start + body.strip().encode() + stop if install else b"") + post
    if name == "config.toml":
        test = tomllib.loads(after.decode())
        if install:
            require(
                test["mcp_servers"].pop("deepseek_agents")
                == tomllib.loads(body)["mcp_servers"]["deepseek_agents"],
                "server config mismatch",
            )
            if "mcp_servers" not in parsed and not test["mcp_servers"]:
                del test["mcp_servers"]
        require(parsed == test, "unrelated config changed")
    return path, after


def digest_of(value):
    return hashlib.sha256(value).hexdigest() if value is not None else None


def smoke(runtime, fresh):
    cmd = """from deepseek_agents.config import Settings
from deepseek_agents.security import home
from deepseek_agents.doctor import handshake
from deepseek_agents.usage import usage
import asyncio
Settings.load(home())
assert usage([1,2,3],dict(prompt_tokens=3,completion_tokens=2))[3]==0.000012
asyncio.run(handshake(home()))
"""
    subprocess.run(
        [str(runtime / "bin/python"), "-I", "-c", cmd],
        cwd="/",
        check=True,
        timeout=50,
        env={**os.environ, "DS_AGENTS_HOME": str(fresh)},
    )


def configure(action, *, runtime=None, guard=None, verify=None, recovery=nullcontext):
    require(
        action in ("install", "repair", "preview", "disable", "enable", "rollback", "uninstall"),
        "unknown maintenance operation",
    )
    install = action != "uninstall"
    existing = (
        tomllib.loads((snapshot(codex / "config.toml") or b"").decode())
        .get("mcp_servers", {})
        .get("deepseek_agents", {})
    )
    disabled = action == "disable" or (
        action != "enable" and existing.get("enabled", True) is False
    )
    desired = (
        block.replace("startup_timeout_sec", "enabled = false\nstartup_timeout_sec")
        if disabled
        else block
    )
    if action in ("enable", "disable"):
        require(existing and (data / "venv/bin/python").is_file(), "installation missing")

    files = dict(
        [
            plan("config.toml", desired, "# {}", install),
            plan(
                "AGENTS.md",
                (repo / "AGENTS.example.md")
                .read_text()
                .replace("~/.codex/skills/deepseek-delegation", str(skill))
                .replace(
                    "`ds-agents dashboard --pair`",
                    f"`DS_AGENTS_HOME={shlex.quote(str(data))} {shlex.quote(str(data / 'venv/bin/ds-agents'))} dashboard --pair`",
                ),
                "<!-- {} -->",
                install,
            ),
        ]
    )
    tag = skill / ".ds-managed"
    require(
        not skill.is_symlink() and not (skill / "agents").is_symlink(), "symlink in managed skill"
    )
    require(not skill.exists() or tag.is_file(), "unmanaged skill conflict")
    names = ("SKILL.md", "agents/openai.yaml")
    digest = {}
    if tag.exists():
        old = json.loads(snapshot(tag) or b"{}")
        for name, sha in old.items():
            require(
                name in names and hashlib.sha256(snapshot(skill / name) or b"").hexdigest() == sha,
                "local skill edits detected; preserve them first",
            )
    for name in names:
        body = (repo / "skills/deepseek-delegation" / name).read_bytes()
        digest[name] = hashlib.sha256(body).hexdigest()
        files[skill / name] = body if install else None
    files[tag] = json.dumps(digest).encode() if install else None
    if action in ("disable", "enable"):
        files = {codex / "config.toml": files[codex / "config.toml"]}
    originals = {p: snapshot(p) for p in files}
    pointer = data / ".previous-runtime"
    venv = data / "venv"
    require(not venv.is_symlink(), "symlinked runtime")
    if action == "preview":
        print(
            json.dumps(
                {
                    "changed": [
                        str(p.relative_to(codex)) for p in files if originals[p] != files[p]
                    ],
                    "runtime": "isolated rebuild",
                    "disabled": disabled,
                    "preserve": ["projects", "jobs", "config.toml"],
                }
            )
        )
        return
    if action == "rollback":
        meta = json.loads(snapshot(pointer) or b"{}")
        require(str(meta.get("backup", "")).isdigit() and venv.is_dir(), "no rollback available")
        prior = private_dir(data / "backups") / meta["backup"]
        require(
            not prior.is_symlink()
            and not (prior / "runtime").is_symlink()
            and (prior / "runtime").is_dir(),
            "backup unavailable",
        )
        for path in files:
            name = str(path.relative_to(codex))
            require(
                meta["after"][name] == digest_of(originals[path]),
                "local edits after upgrade, preserve them first",
            )
            files[path] = snapshot(prior / name)
            require(meta["before"][name] == digest_of(files[path]), "backup changed")

    modes = {p: stat.S_IMODE(p.stat().st_mode) if p.exists() else 0o600 for p in files}
    backup = private_dir(private_dir(data / "backups") / str(time.time_ns()))
    if verify:
        print("MCP 备份", backup, flush=True)
    for path, before in originals.items():
        if before is not None:
            target = backup / path.relative_to(codex)
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            atomic(target, before)
    switching = action in ("repair", "install", "rollback")
    if switching:
        cfg = data / "config.toml"
        if snapshot(cfg) is None:
            atomic(cfg, (repo / "config.example.toml").read_bytes())
        venv = data / "venv"
        owned = data / ".runtime"
        require(
            not venv.is_symlink() and (not venv.exists() or owned.is_file() or tag.is_file()),
            "unknown venv in data directory",
        )
        atomic(owned, b"deepseek-codex-agents\n")
        candidate = prior / "runtime" if action == "rollback" else backup / "candidate"
        if action != "rollback" and runtime is not None:
            import shutil

            shutil.copytree(runtime, candidate)
        elif action != "rollback":
            subprocess.run(
                ["uv", "venv", "--relocatable", "--python", "3.12", str(candidate)], check=True
            )
            subprocess.run(
                [
                    "uv",
                    "sync",
                    "--frozen",
                    "--no-dev",
                    "--no-editable",
                    "--reinstall-package",
                    "deepseek-codex-agents",
                    "--python",
                    "3.12",
                ],
                cwd=repo,
                check=True,
                env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(candidate)},
            )
            if sys.platform == "darwin":
                from build_host import build

                build(candidate, data)
        fresh = private_dir(backup / "smoke")
        atomic(fresh / "config.toml", snapshot(cfg))
        smoke(candidate, fresh)
    moved = switched = False
    touched = []

    def put(path, body):
        if body is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            atomic(path, body, modes[path])

    try:
        if switching:
            if guard:
                guard()
            if venv.exists():
                venv.rename(backup / "runtime")
                moved = True
            candidate.rename(venv)
            switched = True
            smoke(venv, fresh)
            subprocess.run(
                [str(venv / "bin/ds-agents"), "--help"],
                check=True,
                stdout=subprocess.DEVNULL,
                timeout=15,
            )
        for path, after in files.items():
            require(snapshot(path) == originals[path], "concurrent modification; see backup")
            if originals[path] == after or (not after and originals[path] is None):
                continue
            put(path, after)
            touched.append(path)
        if verify:
            verify()
        if moved:
            manifest = {
                "backup": backup.name,
                "before": {str(p.relative_to(codex)): digest_of(v) for p, v in originals.items()},
                "after": {str(p.relative_to(codex)): digest_of(v) for p, v in files.items()},
            }
            atomic(pointer, json.dumps(manifest).encode())
    except BaseException:
        with recovery() if moved else nullcontext():
            if switched:
                venv.rename(candidate)
            if moved:
                (backup / "runtime").rename(venv)
            for path in reversed(touched):
                if snapshot(path) == files[path]:
                    put(path, originals[path])
            if verify and moved:
                require(
                    all(snapshot(p) == before for p, before in originals.items()),
                    "rollback: concurrent changes preserved; inspect backup",
                )
                smoke(venv, fresh)
                print("MCP 已回滚，原运行环境握手通过", flush=True)
        raise
    if not install:
        for d in [skill / "agents", skill]:
            try:
                d.rmdir()
            except OSError:
                pass
    print(action, "Backup", backup)
    print("CLI", data / "venv/bin/ds-agents")


def locked_configure(action, **options):
    with (data / ".installer-lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        configure(action, **options)


if __name__ == "__main__":
    locked_configure(sys.argv[1])
