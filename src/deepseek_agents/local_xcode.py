"""L2 only. Generate a constrained application and runner, never open project build metadata."""

import asyncio
import ctypes
import fcntl
import json
import os
import plistlib
import re
import stat
import tempfile
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from .apple_cache import build_slot
from .apple_process import process
from .hosted import parse
from .security import Denied, atomic, private_dir, require
from .supervised import GENERATOR, sha

XCODE = "/usr/bin/xcodebuild"
SIM = ("/usr/bin/xcrun", "simctl")
ENV = {
    "USER": "runner",
    "LOGNAME": "runner",
    "HOME": str(Path.home()),
    "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
    "DEVELOPER_DIR": "/Applications/Xcode.app/Contents/Developer",
    "LANG": "en_US.UTF-8",
}
MAC_RIGHTS = {
    "com.apple.security.app-sandbox": True,
    "com.apple.security.temporary-exception.mach-lookup.global-name": [
        "com.apple.testmanagerd",
        "com.apple.dt.testmanagerd.runner",
    ],
}


async def cmd(cwd, *args, limit=30, accepted=(0,)):
    async with asyncio.timeout(limit):
        code, out = await process(args, cwd, ENV)
    require(code in accepted, "L2 command failed: " + Path(args[0]).name)
    return code, out


def idle_seconds():
    api = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    idle = api.CGEventSourceSecondsSinceLastEventType
    idle.argtypes = [ctypes.c_int, ctypes.c_uint32]
    idle.restype = ctypes.c_double
    return min(idle(1, i) for i in (1, 3, 5, 6, 10, 22))


@asynccontextmanager
async def desktop(root):
    path = private_dir(root / "build-slots") / "desktop.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        st = os.fstat(fd)
        require(
            stat.S_ISREG(st.st_mode)
            and st.st_uid == os.getuid()
            and st.st_nlink == 1
            and not st.st_mode & 0o077,
            "unsafe desktop lock",
        )
        async with asyncio.timeout(90):
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    await asyncio.sleep(0.25)
            while idle_seconds() < 3:
                await asyncio.sleep(0.4)
        yield
    finally:
        os.close(fd)


async def guarded_test(cwd, args, mac):
    operation = asyncio.create_task(cmd(cwd, *args, limit=180, accepted=(0, 65)))
    try:
        while not operation.done():
            await asyncio.wait([operation], timeout=0.2)
            if mac and not operation.done() and idle_seconds() < 0.45:
                raise Denied("physical desktop activity; stopped L2 execution")
        return await operation
    finally:
        operation.cancel()
        await asyncio.gather(operation, return_exceptions=True)


async def simulator_type(cwd, dest):
    _, raw = await cmd(cwd, *SIM, "list", "runtimes", "available", "-j")
    choices = []
    for rt in json.loads(raw)["runtimes"]:
        if not re.fullmatch(
            r"com\.apple\.CoreSimulator\.SimRuntime\.iOS-\d+(?:-\d+)+", rt["identifier"]
        ):
            continue
        for device in rt.get("supportedDeviceTypes", []):
            name = device["name"]
            if name.lower().startswith(dest) and re.fullmatch(
                r"com\.apple\.CoreSimulator\.SimDeviceType\.[a-zA-Z0-9-]+", device["identifier"]
            ):
                choices.append(
                    (
                        tuple(map(int, rt["version"].split("."))),
                        name == "iPhone 17" or name == "iPad Pro 11-inch (M5)",
                        rt["identifier"],
                        device["identifier"],
                    )
                )
    require(choices, "no compatible installed simulator")
    return max(choices)[2:]


async def remove_device(cwd, device):
    await cmd(cwd, *SIM, "shutdown", device, accepted=range(256), limit=40)
    await cmd(cwd, *SIM, "delete", device, limit=45)
    _, raw = await cmd(cwd, *SIM, "list", "devices", "-j")
    require(
        all(
            item["udid"] != device
            for items in json.loads(raw)["devices"].values()
            for item in items
        ),
        "L2 simulator not deleted",
    )


@asynccontextmanager
async def destination(cwd, dest, tag):
    if dest == "macos":
        yield None
        return
    runtime, kind = await simulator_type(cwd, dest)
    name = ("iPhone" if dest == "iphone" else "iPad") + " DS-L2-" + tag
    creation = asyncio.create_task(cmd(cwd, *SIM, "create", name, kind, runtime))
    device = None
    try:
        _, raw = await asyncio.shield(creation)
        device = str(uuid.UUID(raw.strip())).upper()
        await cmd(cwd, *SIM, "boot", device, limit=45)
        yield device
    finally:
        if device is None and not creation.cancelled():
            _, raw = await asyncio.shield(creation)
            device = str(uuid.UUID(raw.strip())).upper()
        if device:
            await asyncio.shield(remove_device(cwd, device))


def generate(cwd, mac, data, tag):
    scheme = "Desk" if mac else "Mobile"
    platform = "macOS" if mac else "iOS"
    bundle = "local.ds.l2.x" + tag
    app = {"type": "application", "platform": platform, "sources": ["App", "Shared"]}
    if mac:
        app["settings"] = {
            "ENABLE_APP_SANDBOX": "YES",
            "CODE_SIGN_ENTITLEMENTS": "App.entitlements",
        }
        atomic(cwd / "App.entitlements", plistlib.dumps(MAC_RIGHTS))
    target = scheme + "UITests"
    spec = {
        "name": "Cards",
        "options": {"bundleIdPrefix": bundle, "deploymentTarget": {"macOS": "15.0", "iOS": "18.0"}},
        "settings": {
            "GENERATE_INFOPLIST_FILE": "YES",
            "SWIFT_VERSION": "5.0",
            "INFOPLIST_KEY_UILaunchScreen_Generation": "YES",
            "INFOPLIST_KEY_UIApplicationSceneManifest_Generation": "YES",
        },
        "targets": {
            scheme: app,
            target: {
                "type": "bundle.ui-testing",
                "platform": platform,
                "sources": ["UITests"],
                "dependencies": [{"target": scheme}],
                "settings": {"TEST_TARGET_NAME": scheme},
            },
        },
        "schemes": {scheme: {"build": {"targets": {scheme: "all"}}, "test": {"targets": [target]}}},
    }
    for name, text in data.items():
        path = cwd / name
        require(
            path.resolve().is_relative_to(cwd)
            and name.split("/")[0] in ("App", "Shared", "UITests")
            and not path.exists(),
            "invalid L2 input",
        )
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic(path, text.encode())
    atomic(cwd / "spec.json", json.dumps(spec).encode())
    return scheme, bundle + "." + scheme


async def product(cwd, mac, scheme, identifier, dest):
    await cmd(cwd, GENERATOR, "generate", "--spec", "spec.json")
    await cmd(
        cwd,
        XCODE,
        "-quiet",
        "-project",
        "Cards.xcodeproj",
        "-scheme",
        scheme,
        "-destination",
        dest,
        "-derivedDataPath",
        cwd / "dd",
        "-disableAutomaticPackageResolution",
        "-skipPackageUpdates",
        "-parallel-testing-enabled",
        "NO",
        "-jobs",
        "2",
        "CODE_SIGN_IDENTITY=-",
        "DEVELOPMENT_TEAM=",
        "COMPILER_INDEX_STORE_ENABLE=NO",
        "build-for-testing",
        limit=150,
    )
    products = cwd / "dd/Build/Products"
    (runfile,) = products.glob("*.xctestrun")
    spec = plistlib.loads(runfile.read_bytes())
    folder = "Debug" if mac else "Debug-iphonesimulator"
    suite = scheme + "UITests"
    require(
        set(spec) == {suite, "__xctestrun_metadata__"}
        and spec[suite]["IsUITestBundle"] is True
        and spec[suite]["UITargetAppPath"] == f"__TESTROOT__/{folder}/{scheme}.app"
        and spec[suite]["TestHostPath"] == f"__TESTROOT__/{folder}/{suite}-Runner.app",
        "invalid generated test target",
    )
    app = products / folder / (scheme + ".app")
    info = app / ("Contents/Info.plist" if mac else "Info.plist")
    require(
        app.resolve() == app
        and plistlib.loads(info.read_bytes())["CFBundleIdentifier"] == identifier,
        "unexpected test application",
    )
    if mac:
        # Xcode's debug signing can inject a read-only exception for /. Remove it.
        await cmd(
            cwd,
            "/usr/bin/codesign",
            "--force",
            "--sign",
            "-",
            "--entitlements",
            "App.entitlements",
            app,
        )
        await cmd(cwd, "/usr/bin/codesign", "--verify", "--strict", app)
        _, out = await cmd(cwd, "/usr/bin/codesign", "-d", "--entitlements", "-", "--xml", app)
        xml = out[out.index("<?xml") : out.index("</plist>") + 8]
        require(plistlib.loads(xml.encode()) == MAC_RIGHTS, "unexpected app permissions")
    return runfile


async def evidence(cwd, bundle, folder, cases, probe, code, identifier):
    report = {"exit": code, "request": folder.name, "probe": probe}
    for kind in ("tests", "summary"):
        _, raw = await cmd(
            cwd,
            "/usr/bin/xcrun",
            "xcresulttool",
            "get",
            "test-results",
            kind,
            "--path",
            bundle,
            "--compact",
        )
        report[kind] = json.loads(raw)
    rows = parse(report, cases, probe, folder.name)
    blob = json.dumps(report).encode()
    atomic(folder / (cases[0].id + ".xcresult.json"), blob)
    rows[0]["xcresult.json_sha256"] = sha(blob)
    shots = cwd / "shots"
    await cmd(
        cwd,
        "/usr/bin/xcrun",
        "xcresulttool",
        "export",
        "attachments",
        "--path",
        bundle,
        "--output-path",
        shots,
        "--filter",
        "DS-*.png",
    )
    manifest = json.loads((shots / "manifest.json").read_bytes())
    for case, row in zip(cases, rows):
        row["application"] = identifier
        row["sandbox_verified"] = probe["destination"] == "macos"
        row["temporary_simulator"] = probe["destination"] != "macos"
        matches = [
            a
            for entry in manifest
            if entry.get("testIdentifierURL", "").endswith("/" + case.test)
            for a in entry["attachments"]
            if a["suggestedHumanReadableName"].startswith("DS-")
        ]
        if matches:
            name = matches[-1]["exportedFileName"]
            require(re.fullmatch(r"[\da-fA-F-]{36}\.png", name), "invalid attachment name")
            path = shots / name
            require(
                path.resolve() == path
                and path.is_file()
                and path.stat().st_nlink == 1
                and 0 < path.stat().st_size <= 8 * 1024**2,
                "invalid screenshot",
            )
            raw = path.read_bytes()
            require(raw.startswith(b"\x89PNG\r\n\x1a\n"), "invalid screenshot")
            atomic(folder / (case.id + ".png"), raw)
            row["png_sha256"] = sha(raw)
    return rows


async def group(ws, cases, data, folder, grant):
    dest = cases[0].destination
    mac = dest == "macos"
    tag = uuid.uuid4().hex[:16]
    async with build_slot(ws):
        with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="ds-l2-") as name:
            cwd = Path(name)
            scheme, identifier = generate(cwd, mac, data, tag)
            async with destination(cwd, dest, tag) as device:
                target = (
                    "platform=macOS,arch=arm64" if mac else "platform=iOS Simulator,id=" + device
                )
                _, ver = await cmd(cwd, XCODE, "-version")
                probe = {"destination": dest, "xcode": ver.splitlines()[0], "simulator": device}
                runfile = await product(cwd, mac, scheme, identifier, target)
                bundle = cwd / "ui.xcresult"
                args = [
                    XCODE,
                    "test-without-building",
                    "-xctestrun",
                    runfile,
                    "-destination",
                    target,
                    "-parallel-testing-enabled",
                    "NO",
                    "-collect-test-diagnostics",
                    "never",
                    "-resultBundlePath",
                    bundle,
                    *["-only-testing:" + c.test for c in cases],
                ]
                async with desktop(ws.root) if mac else no_lock():
                    require(
                        ws.project.grant_id(ws.root, ws.task.project_id) == grant,
                        "authorization changed",
                    )
                    code, _ = await guarded_test(cwd, args, mac)
                return await evidence(cwd, bundle, folder, cases, probe, code, identifier)


@asynccontextmanager
async def no_lock():
    yield


async def run(ws, plan, tests, data, folder, grant):
    groups = {}
    for case in tests:
        groups.setdefault(case.destination, []).append(case)
    try:
        async with asyncio.TaskGroup() as pool:
            tasks = [
                pool.create_task(group(ws, cases, data, folder, grant)) for cases in groups.values()
            ]
        return [row for task in tasks for row in task.result()]
    except ExceptionGroup as errors:
        first = errors.exceptions[0]
        reason = str(first) if isinstance(first, Denied) else type(first).__name__
        raise Denied("L2 check stopped: " + reason) from None
