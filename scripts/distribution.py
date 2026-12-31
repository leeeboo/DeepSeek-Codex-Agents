"""Local operations for the signed app. No model, account or GitHub credentials."""

import contextlib
import fcntl
import json
import os
import plistlib
import re
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KIT / "scripts"))
import monitor_upgrade as monitor
import upgrade
import upgrade_progress as progress

from deepseek_agents import policy
from deepseek_agents.config import Project
from deepseek_agents.security import private_dir, require

APP_ID = "local.codex.deepseek.monitor"
IMAGE = "DeepSeek-Codex-Agents-arm64.dmg"
DATA = upgrade.DEFAULT
APP = monitor.APP


def call(*cmd, timeout=120):
    return subprocess.run(
        cmd,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=True,
    ).stdout


def version(text):
    require(
        isinstance(text, str) and re.fullmatch(r"[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}", text),
        "invalid version",
    )
    return tuple(map(int, text.split(".")))


def team_for(app):
    output = subprocess.run(
        ["/usr/bin/codesign", "-dv", "--verbose=4", app], capture_output=True, check=True, text=True
    ).stderr
    match = re.search(r"^TeamIdentifier=([A-Z0-9]{10})$", output, re.MULTILINE)
    require(match, "Developer ID required")
    return match[1]


def verify(path, team, identifier):
    require(re.fullmatch("[A-Z0-9]{10}", team) and not path.is_symlink(), "invalid signer")
    requirement = (
        f'anchor apple generic and identifier "{identifier}" and '
        f'certificate leaf[subject.OU] = "{team}" and '
        "certificate leaf[field.1.2.840.113635.100.6.1.13] exists"
    )
    call("/usr/bin/codesign", "--verify", "--deep", "--strict", "-R", "=" + requirement, path)


def app_version(app, team):
    verify(app, team, APP_ID)
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    require(
        info["CFBundleIdentifier"] == APP_ID
        and (app / "Contents/Resources/Kit/Runtime/bin/python").is_file(),
        "invalid app",
    )
    ver = info["CFBundleShortVersionString"]
    version(ver)
    return ver


def current():
    config = Path.home() / ".codex/config.toml"
    servers = tomllib.loads(config.read_text()).get("mcp_servers", {}) if config.exists() else {}
    registered = servers.get("deepseek_agents", {}).get("command") == str(DATA / "venv/bin/python")
    return {
        "registered": registered,
        "policy": policy.read(DATA),
        "git": subprocess.run(
            ["/usr/bin/xcode-select", "-p"], capture_output=True, check=False
        ).returncode
        == 0,
        "projects": [
            dict(id=f.stem, **Project.load(DATA, f.stem).model_dump(mode="json"))
            for f in sorted((DATA / "projects").glob("*.json"))
        ],
    }


def manage_action(action):
    import manage

    require(
        manage.data == DATA and manage.codex == Path.home() / ".codex", "unexpected destination"
    )
    if (DATA / "jobs.sqlite3").exists():
        upgrade.idle(DATA)
    if action == "uninstall":
        require(current()["registered"], "not installed")
        manage.locked_configure(action)
        return
    require(current()["git"], "install Apple command line tools")
    require(not current()["registered"], "already installed")

    def verify_install():
        upgrade.verify_service(DATA, missing_before=True)

    manage.locked_configure(
        "install",
        runtime=KIT / "Runtime" if (KIT / "Runtime").exists() else None,
        verify=verify_install,
    )


def project_action(req):
    args = [DATA / "venv/bin/ds-agents"]
    require(current()["registered"], "not registered")
    if req["action"] == "revoke":
        args += ["revoke", req["id"]]
    else:
        require(req["consent"] is True, "explicit consent required")
        paths = req["paths"]
        require(
            isinstance(paths, list)
            and paths
            and len(paths) <= 32
            and all(type(p) is str and p and not p.startswith("-") for p in paths),
            "invalid paths",
        )
        repo = Path(req["path"])
        require(
            repo.is_absolute() and repo.is_dir() and not repo.is_symlink(), "invalid repository"
        )
        args += ["register", req["id"], str(repo), "--allow", *paths, "--share-with-deepseek"]
        if req["write"] is True:
            args.append("--allow-write")
        if req["tests"] is True:
            args.append("--allow-tests")
        if req.get("apple"):
            target = req["apple"]
            require(
                not target.startswith("-") and req["platform"] in ("macos", "ios-simulator"),
                "unsupported target",
            )
            args.extend(["--apple", target, "--platform", req["platform"]])
            if req.get("scheme"):
                args.extend(["--scheme", req["scheme"]])
            if req.get("bundle"):
                args.extend(["--test-bundle", req["bundle"]])
            if req.get("build") is True:
                args.append("--allow-build")
    require(re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", req["id"]), "invalid project id")
    if (DATA / "jobs.sqlite3").exists():
        upgrade.idle(DATA)
    call(*args)


def latest(repo):
    import httpx

    require(re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*", repo), "owner/repo")
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    with httpx.Client(trust_env=False, timeout=15) as client:
        result = client.get(url).raise_for_status().json()
    tag = result["tag_name"]
    name = tag.removeprefix("v")
    version(name)
    url = f"https://github.com/{repo}/releases/download/{tag}/{IMAGE}"
    require(
        not result.get("draft")
        and not result.get("prerelease")
        and any(a["browser_download_url"] == url for a in result["assets"]),
        "missing asset",
    )
    return name, url


def fetch(url, path):
    import httpx

    with httpx.Client(trust_env=False, timeout=45) as client:
        for _ in range(4):
            target = httpx.URL(url)
            require(
                target.scheme == "https"
                and target.host
                in (
                    "github.com",
                    "release-assets.githubusercontent.com",
                    "objects.githubusercontent.com",
                )
                and not target.userinfo
                and target.port in (443, None),
                "invalid redirect",
            )
            with client.stream("GET", target) as r:
                if r.is_redirect:
                    url = r.headers["location"]
                    continue
                r.raise_for_status()
                with path.open("xb") as out:
                    for chunk in r.iter_bytes():
                        require(out.tell() + len(chunk) <= 250_000_000, "large image")
                        out.write(chunk)
                return
    raise ValueError("redirect limit")


def update(req):
    scope = req["scope"]
    require(scope in ("all", "monitor", "mcp"), "invalid scope")
    team = team_for(APP)
    installed = app_version(APP, team)
    with tempfile.TemporaryDirectory(prefix="ds-image-") as tmp:
        root = Path(tmp)
        image = root / IMAGE
        remote = req.get("repo", "")
        expected = None
        if remote:
            expected, url = latest(remote)
            if not eligible(expected, scope, installed, req.get("automatic", False)):
                return "current"
            fetch(url, image)
        else:
            src = Path(req["image"])
            require(
                src.is_absolute()
                and src.suffix == ".dmg"
                and src.is_file()
                and not src.is_symlink()
                and src.stat().st_size <= 250_000_000,
                "invalid image",
            )
            call("/bin/cp", src, image)
        verify(image, team, APP_ID + ".dmg")
        call(
            "/usr/sbin/spctl",
            "--assess",
            "--type",
            "open",
            "--context",
            "context:primary-signature",
            image,
        )
        mount = root / "volume"
        call(
            "/usr/bin/hdiutil",
            "attach",
            "-readonly",
            "-nobrowse",
            "-noautoopen",
            "-mountpoint",
            mount,
            image,
        )
        try:
            app = mount / APP.name
            ver = app_version(app, team)
            require(expected is None or expected == ver, "release tag mismatch")
            if not eligible(ver, scope, installed, req.get("automatic", False)):
                return "current"
            kit = app / "Contents/Resources/Kit"
            call(
                kit / "Runtime/bin/python",
                "-IB",
                kit / "scripts/distribution.py",
                "deploy",
                scope,
                timeout=360,
            )
            return "updated"
        finally:
            call("/usr/bin/hdiutil", "detach", mount)


def eligible(ver, scope, installed, automatic):
    versions = []
    if scope != "mcp":
        versions.append(version(installed))
    if scope != "monitor":
        require(current()["registered"], "not installed")
        packages = list(
            (DATA / "venv/lib").glob("python*/site-packages/deepseek_codex_agents-*.dist-info")
        )
        require(len(packages) == 1, "unknown MCP version")
        versions.append(
            version(
                packages[0].name.removeprefix("deepseek_codex_agents-").removesuffix(".dist-info")
            )
        )
    return version(ver) >= max(versions) and (not automatic or version(ver) > min(versions))


def deploy(scope):
    # Invoked from the verified read-only image, never from an unsigned download.
    mcp, app = scope != "monitor", scope != "mcp"
    require(scope in ("all", "monitor", "mcp"), "invalid scope")
    source = KIT.parents[2]
    ver = app_version(source, team_for(APP))
    require(eligible(ver, scope, app_version(APP, team_for(APP)), False), "downgrade")
    if mcp:
        upgrade.idle(DATA)
    backup = private_dir(DATA / "backups") / f"upgrade-{time.time_ns()}"
    backup.mkdir(mode=0o700)
    with (
        progress.track(DATA, scope, packaged=True),
        tempfile.TemporaryDirectory(dir=APP.parent if app else None) as tmp,
    ):
        if mcp:
            progress.phase("python")
            call(KIT / "Runtime/bin/ds-agents", "demo")
            progress.detail("✓ MCP demo", 100)
        stage = None
        if app:
            progress.phase("swift")
            stage = Path(tmp) / APP.name
            call("/usr/bin/ditto", source, stage)
            progress.phase("build")
            require(app_version(stage, team_for(APP)) == ver, "copy changed")
        upgrade.deploy(DATA, mcp, app, backup, Path(tmp), release=stage, runtime=KIT / "Runtime")


def main(req):
    action = req["action"]
    if action in ("providers", "activate_provider", "save_provider", "delete_provider"):
        from deepseek_agents.providers import configure

        if action == "providers":
            return configure(DATA, req)
        with (private_dir(DATA) / ".upgrade-lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return configure(DATA, req)
    if action == "status":
        return current()
    if action == "demo":
        return json.loads(call(sys.executable, "-IB", "-m", "deepseek_agents.cli", "demo"))
    with (private_dir(DATA) / ".upgrade-lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if action in ("install", "uninstall"):
            manage_action(action)
        elif action in ("register", "revoke"):
            project_action(req)
        elif action == "policy":
            if (DATA / "jobs.sqlite3").exists():
                upgrade.idle(DATA)
            policy.save(DATA, req["mode"])
        elif action == "update":
            return {"result": update(req)}
        else:
            raise ValueError("unknown operation")
    return current()


if __name__ == "__main__":
    os.umask(0o077)
    os.environ.pop("DEEPSEEK_API_KEY", None)
    if len(sys.argv) == 3 and sys.argv[1] == "deploy":
        deploy(sys.argv[2])
    elif len(sys.argv) == 1:
        with contextlib.redirect_stdout(sys.stderr):
            answer = main(json.load(sys.stdin))
        print(json.dumps(answer))
    else:
        sys.exit(64)
