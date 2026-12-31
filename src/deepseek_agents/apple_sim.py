"""Run hostless iOS XCTest without booting a device or delegating app launch to the OS."""

import asyncio
import json
import re
import tempfile
from pathlib import Path

from .apple_process import (
    BIN,
    BUILD,
    IOS,
    IOS_TEST,
    SIM_TEST,
    SIMCTL,
    capabilities,
    confined,
    environment,
    prepare,
    process,
)
from .security import require

# Test the actual simulator child, not just the simctl client. Use a private, known
# canary outside the worker root. Never connect to an external network.
GUARD = r"""
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <sys/socket.h>
#include <unistd.h>
#include <stdio.h>
int main(int argc, char **argv) {
    if (argc != 2) return 1;
    if (open(argv[1], O_RDONLY) >= 0 || errno != EPERM) return 2;
    if (open(argv[1], O_WRONLY) >= 0 || errno != EPERM) return 3;
    struct sockaddr_in addr = {0};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(9);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    int s = socket(AF_INET, SOCK_STREAM, 0);
    if (s < 0 || connect(s, (struct sockaddr*)&addr, sizeof(addr)) != -1 || errno != EPERM)
        return 4;
    puts("guard-ok");
    return 0;
}
"""


def select_runtime(data, family="iphone"):
    require(family in ("iphone", "ipad"), "unknown simulator family")
    prefix = "iPad" if family == "ipad" else "iPhone"
    candidates = []
    for item in data["runtimes"]:
        if not item.get("isAvailable") or "arm64" not in item.get("supportedArchitectures", []):
            continue
        rid = item["identifier"]
        if not re.fullmatch(r"com\.apple\.CoreSimulator\.SimRuntime\.iOS-\d+(?:-\d+)+", rid):
            continue
        for device in item["supportedDeviceTypes"]:
            kind = device["identifier"]
            if re.fullmatch(rf"com\.apple\.CoreSimulator\.SimDeviceType\.{prefix}-[\w-]+", kind):
                version = tuple(int(n) for n in rid.split("-")[1:])
                candidates.append((version, rid, kind, Path(item["bundlePath"])))
                break
    require(candidates, "no compatible installed arm64 iOS Simulator runtime")
    _, rid, kind, path = max(candidates)
    path = path.resolve(strict=True)
    require(
        path.suffix == ".simruntime"
        and path.is_relative_to(
            "/private/var/run/com.apple.security.cryptexd/mnt"
            if str(path).startswith("/private/")
            else "/Library/Developer/CoreSimulator"
        ),
        "unrecognized simulator runtime location",
    )
    if str(path).startswith("/private/"):
        mount = Path("/private/var/run/com.apple.security.cryptexd/mnt")
        volume = path.relative_to(mount).parts[0]
        require(volume.startswith("com.apple.iPhoneOS.SimulatorRuntime-"), "invalid runtime mount")
        path = mount / volume
    return rid, kind, path


async def run_ios(root, bundle, timeout, test_args=(), *, family="iphone", controls=False):
    with tempfile.TemporaryDirectory(prefix="control-", dir=root.parent) as tmp:
        return await _run_ios(root, bundle, timeout, test_args, Path(tmp), family, controls)


async def _run_ios(root, bundle, timeout, test_args, control, family, controls):
    require(capabilities()["ios_standalone_tools"], "standalone iOS Simulator tools unavailable")
    # Management commands never touch the working directory of the build. No project code
    # or writable build outputs can influence their cwd, HOME, TMPDIR or command line.
    prepare(control)
    devices = control / "devices"
    devices.mkdir(mode=0o700)
    cli = [SIMCTL, "--set", devices]

    async def manage(*args):
        return await process([*cli, *args], control, environment(control), cap=2**22)

    code, text = await manage("list", "runtimes", "--json")
    require(code == 0, "could not list simulator runtimes")
    runtime, kind, path = select_runtime(json.loads(text), family)
    probe = control / "probe"
    prepare(probe)
    from .native import control_source

    source = "check.m" if controls else "check.c"
    (probe / source).write_text(control_source() if controls else GUARD)
    (control / "canary").touch(mode=0o600)
    code, _ = await confined(
        probe,
        BUILD,
        [
            BIN / "clang",
            "-target",
            "arm64-apple-ios17.0-simulator",
            "-isysroot",
            IOS / "SDKs/iPhoneSimulator.sdk",
            *(
                ["-fobjc-arc", "-fmodules", "-framework", "UIKit", "-framework", "Foundation"]
                if controls
                else []
            ),
            source,
            "-o",
            "check",
        ],
        timeout,
    )
    require(code == 0, "simulator confinement probe could not compile")
    code, udid = await manage("create", "DS isolated tests", kind, runtime)
    udid = udid.strip()
    require(
        code == 0 and re.fullmatch(r"[0-9A-Fa-f-]{36}", udid), "private simulator creation failed"
    )
    try:
        # Keep device logs in this disposable set, not a link to the user's simulator logs.
        logs = devices / udid / "data/Library/Logs"
        require(logs.resolve() == logs, "unexpected simulator data link")
        logs.mkdir(mode=0o700, parents=True, exist_ok=True)

        async def spawn(directory, executable, arg, extra=None, flags=(), initial=False):
            return await confined(
                directory,
                SIM_TEST + ('(allow file-write* (subpath (param "SET")))' if initial else ""),
                [*cli, "spawn", "--standalone", udid, executable, *flags, arg],
                timeout,
                params={
                    "RUNTIME": path,
                    "SET": devices,
                    "SIMCTL": SIMCTL,
                    "XCTEST": executable,
                },
                extra_env=extra,
            )

        code, output = await spawn(probe, probe / "check", control / "canary", initial=True)
        require(code == 0 and "guard-ok" in output, "simulator process isolation unverified")
        if controls:
            # The initial standalone launch may initialize the disposable set.
            # Repeat with the test policy, which has no write grant for the set.
            code, output = await spawn(probe, probe / "check", control / "canary")
            require(code == 0 and "controls-ok" in output, "isolated UIKit action failed")
            if bundle is None:
                return code, kind, runtime
        code, output = await spawn(
            root,
            IOS_TEST,
            bundle,
            {
                "SIMCTL_CHILD_DYLD_FRAMEWORK_PATH": f"{IOS}/Library/Frameworks:{bundle.parent}",
                "SIMCTL_CHILD_DYLD_LIBRARY_PATH": f"{IOS}/usr/lib",
                **({"SIMCTL_CHILD_DS_CONTROL_CANARY": str(control / "canary")} if controls else {}),
                "SIMCTL_CHILD_HOME": str(root / "home"),
                "SIMCTL_CHILD_TMPDIR": str(root / "tmp"),
            },
            flags=test_args,
        )
        return code, output, runtime
    finally:
        async with asyncio.timeout(12):
            code, _ = await manage("delete", udid)
            require(code == 0, "private simulator cleanup failed")
