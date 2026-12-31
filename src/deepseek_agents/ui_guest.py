"""Fixed Tart guest program. Never execute project code before verifying guest identity."""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path


def check(condition):
    if not condition:
        raise SystemExit(77)


def query(*args):
    return subprocess.check_output(args, stdin=subprocess.DEVNULL, timeout=25).decode().strip()


def guard(destination):
    check(destination in ("macos", "iphone", "ipad"))
    check(query("/usr/sbin/sysctl", "-n", "hw.model").startswith("VirtualMac"))
    check(os.getuid() != 0 and os.stat("/dev/console").st_uid == os.getuid())
    check(not re.search(r"virtiofs|smbfs|nfs[ ,)]|webdav", query("/sbin/mount"), re.IGNORECASE))
    check(not re.search(r"^default\s", query("/usr/sbin/netstat", "-rn"), re.MULTILINE))
    version = query("/usr/bin/xcodebuild", "-version").splitlines()[0]
    check(re.fullmatch(r"Xcode [0-9.]+", version))
    udid = None
    if destination != "macos":
        devices = json.loads(
            query("/usr/bin/xcrun", "simctl", "list", "devices", "available", "-j")
        )
        options = [
            (tuple(map(int, k.split(".iOS-")[-1].split("-"))), d["udid"])
            for k, items in devices["devices"].items()
            if ".iOS-" in k
            for d in items
            if d.get("isAvailable")
            and d["state"] == "Shutdown"
            and d["name"].lower().startswith(destination)
        ]
        check(options)
        udid = max(options)[1]
        check(re.fullmatch(r"[A-Fa-f0-9-]{36}", udid))
    return {
        "destination": destination,
        "xcode": version,
        "simulator": udid,
        "virtual_mac": True,
        "private_console": True,
        "no_route": True,
        "no_shares": True,
    }


def command(spec, device, bundle):
    dest = "platform=macOS,arch=arm64" if device is None else "platform=iOS Simulator,id=" + device
    project = spec["project"]
    return [
        "/usr/bin/xcodebuild",
        "-workspace" if project.endswith(".xcworkspace") else "-project",
        project,
        "-scheme",
        spec["scheme"],
        "-configuration",
        "Debug",
        "-destination",
        dest,
        "-derivedDataPath",
        str(bundle.parent / "dd"),
        "-resultBundlePath",
        str(bundle),
        "-parallel-testing-enabled",
        "NO",
        "-disableAutomaticPackageResolution",
        "-skipPackageUpdates",
        "-disablePackageRepositoryCache",
        "-jobs",
        "2",
        *["-only-testing:" + name for name in spec["tests"]],
        "DEVELOPMENT_TEAM=",
        "CODE_SIGN_IDENTITY=-",
        "COMPILER_INDEX_STORE_ENABLE=NO",
        "test",
    ]


def run(directory, probe, body):
    spec = json.loads(body)
    source = directory / "source"
    source.mkdir()
    for name, text in spec["files"].items():
        path = source / name
        check(path.resolve().is_relative_to(source.resolve()) and not path.exists())
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x") as dest:
            dest.write(text)
    bundle = directory / "run.xcresult"
    rc = subprocess.run(
        command(spec, probe["simulator"], bundle),
        check=False,
        cwd=source,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=540,
    ).returncode
    check(rc in (0, 65) and bundle.is_dir() and not bundle.is_symlink())
    result = {"probe": probe, "request": hashlib.sha256(body).hexdigest(), "exit": rc}
    for kind in ("tests", "summary"):
        result[kind] = json.loads(
            query(
                "/usr/bin/xcrun",
                "xcresulttool",
                "get",
                "test-results",
                kind,
                "--path",
                str(bundle),
                "--compact",
            )
        )
    return result


def main():
    probe = guard(sys.argv[1])
    if sys.argv[2] == "probe":
        print(json.dumps(probe))
        return
    check(sys.argv[2] == "test")
    with tempfile.TemporaryDirectory(dir="/private/tmp") as folder:
        print(json.dumps(run(Path(folder), probe, sys.stdin.buffer.read())))


if __name__ == "__main__":
    main()
