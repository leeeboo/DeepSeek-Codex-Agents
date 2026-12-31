"""Fixed Apple toolchain, minimal environment and mandatory macOS sandbox."""

import asyncio
import contextlib
import os
import platform
import signal
import sys
import time
from pathlib import Path

from .security import require

DEV = Path("/Applications/Xcode.app/Contents/Developer")
BIN = DEV / "Toolchains/XcodeDefault.xctoolchain/usr/bin"
IOS = DEV / "Platforms/iPhoneSimulator.platform/Developer"
SIMCTL = Path(
    "/Library/Developer/PrivateFrameworks/CoreSimulator.framework/Versions/A/Resources/bin/simctl"
)
XCTEST = DEV / "Platforms/MacOSX.platform/Developer/Library/Xcode/Agents/xctest"
IOS_TEST = IOS / "Library/Xcode/Agents/xctest"
SHIM = Path(__file__).with_name("_apple_limit.py")

# No network, keychain, Apple Events, arbitrary Mach services, project root or developer home.
# Keep rules constant. All variable paths are separate sandbox-exec -D parameters.
BASE = """
(version 1)
(deny default)
(import "dyld-support.sb")
(allow file-read* file-map-executable
  (subpath "/System/Library") (subpath "/System/Cryptexes") (subpath "/usr/lib")
  (subpath "/usr/bin") (subpath "/usr/share") (subpath "/Applications/Xcode.app")
  (subpath "/Library/Developer") (subpath "/Library/Apple/System/Library")
  (subpath (param "ROOT")))
(allow file-read-metadata
  (path-ancestors (param "ROOT")) (path-ancestors "/Applications/Xcode.app")
  (path-ancestors "/Library/Developer") (literal "/") (literal "/private")
  (literal "/tmp") (literal "/var") (literal "/etc") (subpath "/usr")
  (subpath "/Library/Preferences") (subpath "/private/etc") (subpath "/System")
  (literal "/private/var/db/xcode_select_link") (literal "/private/var")
  (literal "/private/var/db") (subpath "/dev"))
(allow file-read* (literal "/dev/null") (literal "/dev/zero") (literal "/dev/urandom")
  (literal "/dev/random") (subpath "/dev/fd") (literal "/private/etc/localtime")
  (literal "/private/etc/hosts") (literal "/private/etc/paths")
  (literal "/Library/Preferences/com.apple.dt.Xcode.plist"))
(allow file-write* (subpath (param "ROOT")) (literal "/dev/null"))
(allow sysctl-read)
(allow signal (target self))
"""
BUILD = (
    BASE
    + """
(allow process-fork)
(allow process-exec* (subpath "/Applications/Xcode.app")
  (literal "/usr/bin/xcrun") (literal "/usr/bin/swiftc") (literal "/usr/bin/clang")
  (literal "/usr/bin/xcodebuild") (literal "/usr/bin/touch") (literal "/bin/mkdir")
  (literal "/bin/cp") (literal "/usr/bin/ditto") (literal "/usr/bin/xattr")
  (literal "/System/Library/Frameworks/CoreServices.framework/Versions/A/Frameworks/LaunchServices.framework/Versions/A/Support/lsregister"))
"""
)
# xcrun uses /bin/sh for SDK lookup. SwiftPM compiles executable manifests and test binaries.
PACKAGE = (
    BUILD
    + """
(allow process-exec* (literal "/bin/sh") (literal "/bin/bash") (subpath (param "ROOT")))
"""
)
MAC_TEST = (
    BASE
    + """
(allow process-exec* (literal (param "XCTEST")))
"""
)
SIM_TEST = (
    BASE
    + """
(allow process-fork)
(allow process-exec* (literal (param "SIMCTL")) (literal (param "XCTEST")))
(allow file-read* file-map-executable (subpath (param "RUNTIME")) (subpath (param "SET")))
(allow file-read-metadata (path-ancestors (param "RUNTIME")) (path-ancestors (param "SET")))
(allow mach-lookup (global-name "com.apple.CoreSimulator.CoreSimulatorService")
  (global-name "com.apple.CoreSimulator.simdiskimaged")
  (global-name "com.apple.CoreSimulator.SimLaunchHost-arm64"))
"""
)


def capabilities():
    def available(path):
        return path.is_file() and os.access(path, os.X_OK)

    sandbox = sys.platform == "darwin" and available(Path("/usr/bin/sandbox-exec"))
    return {
        "sandbox_exec": sandbox,
        "swiftpm": sandbox and available(BIN / "swift-test") and available(BIN / "swift-build"),
        "xcodebuild": sandbox and available(DEV / "usr/bin/xcodebuild"),
        "macos_xctest": sandbox and available(XCTEST),
        "ios_standalone_tools": sandbox
        and platform.machine() == "arm64"
        and available(SIMCTL)
        and available(IOS_TEST)
        and available(BIN / "clang"),
    }


def environment(root):
    return {
        "HOME": str(root / "home"),
        "CFFIXED_USER_HOME": str(root / "home"),
        "USER": "runner",
        "LOGNAME": "runner",
        "TMPDIR": str(root / "tmp"),
        "DEVELOPER_DIR": str(DEV),
        "PATH": f"{BIN}:{DEV}/usr/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "LC_ALL": "en_US.UTF-8",
        "CLANG_MODULE_CACHE_PATH": str(root / "cache"),
        "SWIFT_MODULECACHE_PATH": str(root / "cache"),
    }


def prepare(root):
    for name in ("home", "tmp", "cache"):
        (root / name).mkdir(mode=0o700, parents=True)


def check_space(root, max_bytes=2 * 1024**3, max_entries=100000):
    """Sample allocated blocks without following symlinks. This is not a filesystem quota."""
    total = count = 0
    for _, folders, names, fd in os.fwalk(root, follow_symlinks=False):
        count += len(names) + len(folders)
        require(count <= max_entries, "Apple scratch file limit")
        for name in names:
            with contextlib.suppress(FileNotFoundError):
                total += os.stat(name, dir_fd=fd, follow_symlinks=False).st_blocks * 512
                require(total <= max_bytes, "Apple scratch size limit")


def stop_descendants(pid):
    """Swift and Xcode can place compiler services in new process groups on macOS."""
    import ctypes

    children = ctypes.CDLL("/usr/lib/libproc.dylib").proc_listchildpids
    children.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
    children.restype = ctypes.c_int
    pending = [pid]
    seen = set()
    while pending:
        parent = pending.pop()
        buf = (ctypes.c_int * 1024)()
        n = children(parent, buf, ctypes.sizeof(buf))
        for child in buf[: max(0, n)]:
            if child > 1 and child not in seen and child != os.getpid():
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.kill(child, signal.SIGSTOP)
                    seen.add(child)
                    pending.append(child)
    for child in seen:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(child, signal.SIGKILL)


async def process(args, cwd, env, *, cap=16 * 1024**2, monitor=None):
    """Drain bounded output and kill the whole command group on cancellation or timeout."""
    proc = await asyncio.create_subprocess_exec(
        *args,
        cwd=cwd,
        env=env,
        start_new_session=True,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    buf = bytearray()
    try:
        check_at = time.monotonic() + 1
        while True:
            if monitor and time.monotonic() >= check_at:
                await asyncio.to_thread(check_space, monitor)
                check_at = time.monotonic() + 1
            try:
                part = await asyncio.wait_for(proc.stdout.read(16384), 1)
            except TimeoutError:
                continue
            if not part:
                break
            buf.extend(part)
            if len(buf) > cap:
                require(False, "Apple log size limit exceeded")
        code = await proc.wait()
        return code, buf.decode("utf-8", errors="replace")
    finally:
        if proc.returncode is None and sys.platform == "darwin":
            with contextlib.suppress(OSError, AttributeError, ProcessLookupError):
                os.kill(proc.pid, signal.SIGSTOP)
                stop_descendants(proc.pid)
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        if proc.returncode is None:
            await proc.communicate()


async def confined(root, profile, args, timeout, *, cwd=None, params=None, extra_env=None):
    require(
        sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").is_file(),
        "macOS sandbox unavailable",
    )
    options = []
    for key, value in {"ROOT": root, **(params or {})}.items():
        options.extend(["-D", f"{key}={value}"])
    return await process(
        [
            sys.executable,
            "-I",
            "-S",
            SHIM,
            str(timeout),
            "xcodebuild" if args[0] == DEV / "usr/bin/xcodebuild" else "restricted",
            *options,
            "-p",
            profile,
            *args,
        ],
        cwd or root,
        environment(root) | (extra_env or {}),
        monitor=root,
    )
