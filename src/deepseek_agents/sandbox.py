"""Only a named, immutable, networkless test runner. No host mounts or arbitrary argv."""

import asyncio
import json
import os
import re
import signal
from pathlib import Path

from .security import Denied, private_dir, redact, require

IMAGE = "python@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76"
RUNNER = """import json,os,sys,unittest
from pathlib import Path
os.chdir('/tmp')
for name,text in json.load(sys.stdin).items():
    p=Path(name)
    if p.is_absolute() or '..' in p.parts: sys.exit(3)
    p.parent.mkdir(parents=True,exist_ok=True)
    p.write_text(text,encoding='utf-8')
sys.path.insert(0,'/tmp')
suite=unittest.defaultTestLoader.discover('.',pattern='test*.py')
if not suite.countTestCases():
    print('No Python unittest tests discovered',flush=True)
    sys.exit(5)
res=unittest.TextTestRunner(verbosity=2).run(suite)
# Docker multiplexes stdout and stderr independently. Keep the count on
# unittest's stream so that concurrent runs cannot split a status line.
print("DS_EXECUTED",max(0,res.testsRun-len(res.skipped)),file=sys.stderr,flush=True)
sys.exit(0 if res.wasSuccessful() else 1)
"""


def docker(root):
    exe = next(
        (
            p
            for p in (
                "/usr/local/bin/docker",
                "/opt/homebrew/bin/docker",
                "/usr/bin/docker",
                str(Path.home() / ".orbstack/bin/docker"),
            )
            if os.access(p, os.X_OK)
        ),
        None,
    )
    sock = next(
        (
            p
            for p in (
                Path.home() / ".docker/run/docker.sock",
                Path.home() / ".orbstack/run/docker.sock",
                Path("/var/run/docker.sock"),
            )
            if p.is_socket()
        ),
        None,
    )
    require(exe and sock, "local Docker socket unavailable; tests disabled")
    return [
        exe,
        "--config",
        str(private_dir(root / "docker-empty")),
        "--host",
        "unix://" + str(sock),
    ]


ENV = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": "/var/empty", "LANG": "C"}


async def process(cmd, payload, limit, *, cap=16384):
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        env=ENV,
        cwd="/",
        start_new_session=True,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    output = bytearray()

    async def send():
        try:
            proc.stdin.write(payload)
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            proc.stdin.close()

    async def read():
        while chunk := await proc.stdout.read(8192):
            output.extend(chunk)
            if len(output) > cap:
                require(cap == 16384, "runner output exceeds limit")
                del output[:-cap]

    try:
        async with asyncio.timeout(limit):
            await asyncio.gather(send(), read())
            await proc.wait()
        return proc.returncode, output.decode("utf-8", errors="replace")
    finally:
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await proc.communicate()


async def run_tests(ws):
    require(ws.project.allow_tests and ws.task.run_tests, "tests not authorized")
    if ws.project.scenario:
        from .scenario import execute

        return await execute(ws)
    if ws.project.validator == "content":
        from .preflight import content

        return await content(ws)
    files = {}
    total = 0
    for name, (_, size, _) in ws.files.items():
        if not name.endswith(".py"):
            continue
        total += size
        require(total <= 4 * 1024**2 and len(files) < 256, "test snapshot too large")
        files[name] = await ws.read(name)
    require(files, "no Python files in scope")
    cli = docker(ws.root)
    name = "ds-test-" + ws.job_id
    timeout = ws.cfg.test_timeout
    args = [
        "run",
        "--pull",
        "never",
        "--rm",
        "-i",
        "--name",
        name,
        "--label",
        "ds-agent=" + ws.job_id,
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        "32",
        "--cpus",
        "1",
        "--memory",
        "256m",
        "--memory-swap",
        "256m",
        "--log-driver",
        "none",
        "--user",
        "65534:65534",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,nodev,size=32m",
        "--entrypoint",
        "/usr/bin/timeout",
        IMAGE,
        "-k",
        "2",
        str(timeout),
        "/usr/local/bin/python",
        "-IBc",
        RUNNER,
    ]
    try:
        code, output = await process(cli + args, json.dumps(files).encode(), timeout + 5)
    except (asyncio.CancelledError, TimeoutError):
        await asyncio.shield(remove_container(ws.root, ws.job_id))
        raise
    if code in (125, 126, 127):
        raise Denied(
            f"test container failed to start ({code}); verify local Docker and pinned image"
        )
    counts = re.findall(r"(?m)^DS_EXECUTED (\d{1,9})$", output)
    tests_run = int(counts[-1]) if counts else 0
    if code == 0 and not tests_run:
        code = 5
        output += "\nNo executed tests detected"
    return {
        "command": "python -IB (unittest discover -s . -p test*.py)",
        "tests_run": tests_run,
        "image": IMAGE,
        "exit_code": code,
        "timed_out": code == 124,
        "output": redact(output)[-4000:],
    }


async def remove_container(root, j):
    cli = docker(root)
    code, ids = await process(
        cli
        + [
            "ps",
            "-aq",
            "--no-trunc",
            "--filter",
            "label=ds-agent=" + j,
            "--filter",
            "name=^/ds-test-" + j + "$",
        ],
        b"",
        5,
    )
    if code == 0 and len(ids.strip()) == 64 and all(c in "0123456789abcdef" for c in ids.strip()):
        await process(cli + ["rm", "-f", ids.strip()], b"", 5)
