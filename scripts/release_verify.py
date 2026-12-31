"""Read-only GitHub checks and an isolated old-client upgrade. Never target /Applications."""

import hashlib
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import distribution as dist
import monitor_upgrade as monitor
from upgrade import check

REPO = "leeeboo/DeepSeek-Codex-Agents"
KIT = Path("Contents/Resources/Kit")
IMAGE = dist.IMAGE


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def checksum(image):
    return f"{digest(image)}  {IMAGE}\n".encode()


def assess(app, team, version):
    check(dist.app_version(app, team) == version, "App 版本不符")
    dist.call("xcrun", "stapler", "validate", app)
    dist.call("spctl", "--assess", "--type", "execute", app)
    return monitor.signature(app)


@contextmanager
def mounted(image, team, version):
    dist.verify(image, team, dist.APP_ID + ".dmg")
    dist.call("xcrun", "stapler", "validate", image)
    dist.call("spctl", "-a", "-t", "open", "--context", "context:primary-signature", image)
    with tempfile.TemporaryDirectory() as tmp:
        mount = Path(tmp) / "volume"
        dist.call(
            "hdiutil",
            "attach",
            "-readonly",
            "-nobrowse",
            "-noautoopen",
            "-mountpoint",
            mount,
            image,
        )
        try:
            check(os.readlink(mount / "Applications") == "/Applications", "安装链接不符")
            app = mount / monitor.APP.name
            assess(app, team, version)
            yield app
        finally:
            dist.call("hdiutil", "detach", mount)


def inspect_bundle(app, entries, team, version):
    check(dist.app_version(app, team) == version, "构建版本不符")
    check(
        (app / "Contents/Info.plist").read_bytes() == entries["monitor/Info.plist"][1],
        "构建号或清单不符",
    )
    helper = app / "Contents/Helpers/DSUpdater.app/Contents/Info.plist"
    check("DSUpgradeSource" not in plistlib.loads(helper.read_bytes()), "包含开发环境更新源")
    kit = app / KIT
    package = kit / "Runtime/lib/python3.12/site-packages"
    for name, (_, data) in entries.items():
        if name.startswith("src/deepseek_agents/") and name.endswith(".py"):
            check((package / name[4:]).read_bytes() == data, f"运行时源码不符 {name}")
    for name in (
        "LICENSE",
        "THIRD_PARTY.md",
        "AGENTS.example.md",
        "config.example.toml",
        "skills/deepseek-delegation/SKILL.md",
        "scripts/distribution.py",
    ):
        check((kit / name).read_bytes() == entries[name][1], f"安装资源不符 {name}")
    for path in monitor.signature(app):
        check(
            not set(path.parts).intersection(
                {
                    ".git",
                    ".env",
                    "local-history",
                    "jobs.sqlite3",
                    "config.toml",
                    "backups",
                    "direct_url.json",
                }
            ),
            "包含私有文件",
        )
        data = (app / path).read_bytes()
        check(os.fsencode(Path.home()) + b"/" not in data, "包含本机路径")
        if path.parts[:3] == KIT.parts and "Runtime" not in path.parts:
            name = str(path.relative_to(KIT))
            check(name in entries and entries[name][1] == data, f"非预期资源 {name}")


def probe(old, target, expected_hash):
    # Run with the previous signed runtime. Intercept only the final deploy subprocess.
    # Never start/stop a desktop process, change preferences or use the live service.
    kit = old / KIT
    check(
        dist.KIT == kit and old.parent == Path.cwd() and old.name == monitor.APP.name,
        "需要临时旧版副本",
    )
    dist.APP = old
    original = dist.call
    before = monitor.signature(old)
    backup = old.parent / "backup.app"
    count = 0

    def isolated(*cmd, **kwargs):
        nonlocal count
        if Path(cmd[0]).name in {"codesign", "spctl", "hdiutil", "xcrun"}:
            return original(*cmd, **kwargs)
        check(
            len(cmd) == 5
            and cmd[1] == "-IB"
            and cmd[3] == "deploy"
            and Path(cmd[2]).name == "distribution.py",
            "旧版升级器使用了未知部署方式",
        )
        check(cmd[4] == "monitor" and not count, "意外安装请求")
        source = Path(cmd[2]).parents[4]
        check(source.name == old.name and source != old, "无效的挂载源")
        check(digest(source.parent.parent / IMAGE) == expected_hash, "升级器下载摘要不符")
        expected = assess(source, dist.team_for(old), target)
        original("ditto", source, backup)
        check(monitor.signature(backup) == expected, "升级副本不一致")
        monitor.swap(old, backup)
        check(
            monitor.signature(old) == expected and monitor.signature(backup) == before,
            "替换或旧版备份校验失败",
        )
        count += 1
        return b""

    dist.call = isolated
    request = {"scope": "monitor", "repo": REPO, "automatic": True}
    check(dist.update(request) == "updated" and count == 1, "旧版未升级")
    check(dist.update(request) == "current" and count == 1, "重复更新")


def verify_online(version, image, previous, previous_version):
    team = dist.team_for(monitor.APP)
    check(dist.version(previous_version) < dist.version(version), "旧版不低于目标版本")
    latest, url = dist.latest(REPO)
    check(latest == version, "匿名 Latest 版本不符")
    with tempfile.TemporaryDirectory(prefix="ds-public-check-") as tmp:
        root = Path(tmp).resolve()
        downloaded = root / IMAGE
        sums = root / "SHA256SUMS"
        dist.fetch(url, downloaded)
        dist.fetch(url.rsplit("/", 1)[0] + "/SHA256SUMS", sums)
        check(
            sums.read_bytes()
            == checksum(downloaded)
            == checksum(image)
            == (image.parent / "SHA256SUMS").read_bytes(),
            "线上与本地 SHA-256 不符",
        )
        with mounted(downloaded, team, version) as app:
            check(monitor.signature(app) == monitor.signature(monitor.APP), "已安装 App 不符")
        old = root / monitor.APP.name
        with mounted(previous, team, previous_version) as app:
            shutil.copytree(app, old)
        assess(old, team, previous_version)
        # -I ignores PYTHONPATH. Load the updater from this signed, isolated old bundle.
        code = (
            "import sys,runpy,pathlib; sys.path.insert(0,sys.argv[1]); import distribution; "
            "runpy.run_path(sys.argv[2])['probe'](pathlib.Path.cwd()/sys.argv[3],*sys.argv[4:])"
        )
        subprocess.run(
            [
                old / KIT / "Runtime/bin/python",
                "-IB",
                "-c",
                code,
                old / KIT / "scripts",
                Path(__file__).resolve(),
                old.name,
                version,
                digest(image),
            ],
            cwd=root,
            env={"HOME": tmp, "PATH": "/usr/bin:/bin:/usr/sbin", "TMPDIR": tmp},
            check=True,
            timeout=420,
        )
        print("匿名下载、SHA-256、公证、Gatekeeper、已安装 App、隔离旧版升级及重复检查通过")


if __name__ == "__main__":
    raise SystemExit("Use scripts/release.sh")
