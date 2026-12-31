"""Local Tart only. No image pulls, network stack, shared folders or host guest commands."""

import asyncio
import hashlib
import json
import os
import platform
import signal
import socket
import stat
import subprocess
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from .security import Denied, atomic, private_bytes, private_dir, require

GOLD = "ds-golden"
BIN = "tart.app/Contents/MacOS/tart"
FLAGS = ("--no-graphics", "--no-clipboard", "--no-audio", "--no-usb-accessories")
PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


def environment(base):
    return {
        "PATH": PATH,
        "HOME": str(base),
        "TART_HOME": str(base / "store"),
        "LANG": "en_US.UTF-8",
        "CI": "1",
        "TART_NO_AUTO_PRUNE": "1",
    }


def fingerprint(base):
    machine = base / "store/vms" / GOLD
    require(
        base.resolve() == base and machine.resolve() == machine and machine.is_dir(),
        "dedicated macOS baseline missing",
    )
    require(
        {p.name for p in machine.iterdir()}
        <= {"config.json", "nvram.bin", "disk.img", "manifest.json", ".explicitly-pulled"},
        "unexpected baseline files or running VM",
    )
    data = {}
    for p in [base / BIN, machine / "config.json", machine / "nvram.bin", machine / "disk.img"]:
        s = p.lstat()
        require(
            p.resolve() == p
            and stat.S_ISREG(s.st_mode)
            and s.st_uid == os.getuid()
            and s.st_nlink == 1
            and not s.st_mode & 0o022
            and s.st_size > 0,
            "unsafe Tart installation or baseline",
        )
        data[p.name] = [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]
        if p.name != "disk.img":
            require(s.st_size < 128 * 1024**2, "oversized VM metadata")
            data[p.name].append(hashlib.sha256(p.read_bytes()).hexdigest())
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def verify_binary(base):
    for cmd in [
        ["/usr/bin/codesign", "--verify", "--strict", "--deep", base / "tart.app"],
        [base / BIN, "--version"],
        [base / BIN, "run", "--help"],
    ]:
        p = subprocess.run(
            cmd,
            check=False,
            env=environment(base),
            cwd=base,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=12,
        )
        require(p.returncode == 0, "Tart signature or command check failed")
        if cmd[-1] == "--version":
            require(b"2.43.0" in p.stdout, "expected Tart 2.43.0")
        if cmd[-1] == "--help":
            require(
                all(f.encode() in p.stdout for f in (*FLAGS, "--net-fd")),
                "missing VM isolation flags",
            )


def seal(root):
    """Local administrator action, never available to the model or MCP."""
    base = private_dir(root / "hosted")
    pin = fingerprint(base)
    verify_binary(base)
    atomic(base / "baseline.pin", pin.encode())
    return status(root)


def status(root):
    report = {
        "backend": "tart",
        "configured": False,
        "host_fallback": False,
        "executed": False,
        "isolation_probe": False,
        "hosted_ui": False,
    }
    try:
        base = root / "hosted"
        require((base / "baseline.pin").is_file(), "dedicated macOS baseline not sealed")
        require(
            platform.system() == "Darwin" and platform.machine() == "arm64",
            "Apple silicon required",
        )
        private_dir(base)
        pin = private_bytes(base / "baseline.pin").decode()
        require(pin == fingerprint(base), "baseline changed")
        report.update(configured=True, baseline=pin)
    except (OSError, ValueError) as exc:
        report["blocker"] = str(exc) if isinstance(exc, Denied) else "invalid baseline"
    return report


def checked_pin(root):
    report = status(root)
    require(report["configured"], report.get("blocker", "VM unavailable"))
    return report["baseline"]


async def terminate(proc):
    if proc.returncode is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if proc.stdout:
        while await proc.stdout.read(65536):
            pass
    await proc.wait()


async def start(base, *args, fds=(), pipe=False):
    return await asyncio.create_subprocess_exec(
        base / BIN,
        *args,
        cwd=base,
        env=environment(base),
        start_new_session=True,
        pass_fds=fds,
        stderr=asyncio.subprocess.DEVNULL,
        stdin=asyncio.subprocess.PIPE if pipe else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE if pipe else asyncio.subprocess.DEVNULL,
    )


async def call(base, *args, body=b"", timeout=20):
    p = await start(base, *args, pipe=True)

    async def send():
        try:
            p.stdin.write(body)
            await p.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            p.stdin.close()

    task = asyncio.create_task(send())
    try:
        async with asyncio.timeout(timeout):
            buf = bytearray()
            while chunk := await p.stdout.read(65536):
                buf.extend(chunk)
                require(len(buf) <= 4 * 1024**2, "VM report too large")
            return await p.wait(), bytes(buf)
    finally:
        task.cancel()
        await terminate(p)
        await asyncio.gather(task, return_exceptions=True)


async def dispose(base, name, vm):
    if vm is not None:
        await terminate(vm)
    directory = base / "store/vms" / name
    if directory.exists():
        require(directory.resolve() == directory and directory.is_dir(), "unsafe clone directory")
        rc, _ = await call(base, "delete", name)
        require(rc == 0 and not directory.exists(), "disposable VM cleanup failed")


@asynccontextmanager
async def clone(root, pin):
    base = root / "hosted"
    require(checked_pin(root) == pin, "VM baseline changed")
    await asyncio.to_thread(verify_binary, base)
    name = "ds-ui-" + uuid.uuid4().hex
    require(not os.path.lexists(base / "store/vms" / name), "VM collision")
    vm = None
    # The peer is deliberately never connected to a network or read by the host.
    sink, nic = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
    with sink, nic:
        try:
            rc, _ = await call(base, "clone", GOLD, name, timeout=60)
            require(rc == 0 and checked_pin(root) == pin, "VM clone failed or baseline changed")
            vm = await start(
                base, "run", *FLAGS, f"--net-fd={nic.fileno()}", name, fds=(nic.fileno(),)
            )
            nic.close()
            async with asyncio.timeout(100):
                while True:
                    require(vm.returncode is None, "VM exited before login")
                    try:
                        rc, raw = await call(base, "exec", name, "/usr/bin/id", "-u", timeout=5)
                        if rc == 0 and raw.strip().isdigit():
                            break
                    except TimeoutError:
                        pass
                    await asyncio.sleep(1)
            yield name
        finally:
            await asyncio.shield(dispose(base, name, vm))
    require(checked_pin(root) == pin, "baseline changed during test")


async def guest(base, name, destination, body=None):
    script = Path(__file__).with_name("ui_guest.py").read_text()
    rc, out = await call(
        base,
        "exec",
        *(["-i"] if body else []),
        name,
        "/usr/bin/python3",
        "-I",
        "-c",
        script,
        destination,
        "test" if body else "probe",
        body=body or b"",
        timeout=600 if body else 35,
    )
    require(rc == 0, "guest isolation, console, Xcode or test execution unavailable")
    try:
        return json.loads(out)
    except (ValueError, RecursionError):
        raise Denied("unreadable VM report") from None
