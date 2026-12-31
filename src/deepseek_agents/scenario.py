"""Pinned black-box scenarios. The outer controller never runs project code."""

import asyncio
import base64
import hashlib
import json
import time
import uuid
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from .config import Id, Strict
from .sandbox import IMAGE, docker, process, remove_container
from .security import Denied, atomic, normal, private_bytes, private_dir, require, safe_text, within
from .worktree import git

NODE = "node@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202"
WEB = "mcr.microsoft.com/playwright@sha256:6e51ecafc37cbc4a35e851b5610767561f89e7f0de7d2e91032b74a24f854199"
IMAGES = {"browser": WEB, "node-cli": NODE, "python-cli": IMAGE}
CORE = "lP5efAl+gYWinAxY57w9Nmrx84KG5xTxwNkMp+wygEFVXHLLjSIoVqRqW0DgJlLcTdr4qOKjyiyMb3tLHxJBAg=="


class Step(Strict):
    op: Literal["click", "tap", "fill", "press", "expect", "drag", "file", "drop", "download"]
    selector: str = Field(min_length=1, max_length=180)
    value: str = Field(default="", max_length=4096)
    expected: str = Field(default="", max_length=120)
    content: str = Field(default="", max_length=4096)


class Case(Strict):
    id: Id
    engine: Literal["chromium", "webkit"] = "chromium"
    device: Literal["phone", "tablet", "desktop"] = "desktop"
    zone: str = Field(default="UTC", pattern=r"^[a-zA-Z/_+-]{1,60}$")
    steps: list[Step] = Field(default_factory=list, max_length=24)
    stdin: str = Field(default="", max_length=4096)
    stdout: str | None = Field(default=None, max_length=4096)


class Plan(Strict):
    entry: str
    cases: list[Case] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def check(self):
        require(len({x.id for x in self.cases}) == len(self.cases), "duplicate cases")
        return self


async def load_plan(repo, commit, name, validator, paths, local=()):
    require(
        (validator in IMAGES or validator in ("xcuitest", "supervised-ui"))
        and normal(name).endswith(".json")
        and not within(name, paths),
        "expected a separate scenario JSON",
    )
    row = await git(repo, "ls-tree", "-lz", commit, "--", name)
    require(
        row and row.count(b"\0") == 1 and row.startswith(b"100644 blob "),
        "scenario must be a tracked regular file",
    )
    meta = row.split(b"\t", 1)[0].split()
    require(int(meta[3]) <= 65536, "scenario too large")
    raw = await git(repo, "cat-file", "blob", meta[2].decode())
    if validator == "supervised-ui":
        from .supervised import load

        return await load(repo, commit, raw, paths, local)
    if validator == "xcuitest":
        from .hosted import plan_and_pin

        return await plan_and_pin(repo, commit, raw, paths, local)
    try:
        plan = Plan.model_validate_json(safe_text(raw.decode()))
    except ValueError:
        raise Denied("invalid local scenario") from None
    require(within(normal(plan.entry), paths), "scenario entry outside task")
    require(
        plan.entry.endswith(
            {"browser": (".html",), "node-cli": (".js", ".cjs", ".mjs"), "python-cli": (".py",)}[
                validator
            ]
        ),
        "wrong entry type",
    )
    for case in plan.cases:
        if validator == "browser":
            require(
                case.steps
                and case.steps[-1].op in ("expect", "download")
                and not case.stdin
                and case.stdout is None,
                "browser case needs final assertion",
            )
        else:
            require(not case.steps and case.stdout is not None, "CLI case needs expected stdout")
    return plan, hashlib.sha256(raw).hexdigest()


def core(root):
    path = root / "playwright-core-1.66.1.tgz"
    require(path.is_file() and path.lstat().st_size < 8_000_000, "install pinned browser runner")
    raw = private_bytes(path)
    require(
        base64.b64encode(hashlib.sha512(raw).digest()).decode() == CORE,
        "browser driver checksum changed",
    )
    return raw


async def inspect_plan(ws):
    p = ws.project
    plan, pin = await load_plan(
        ws.repo, ws.base, p.scenario, p.validator, ws.task.allowed_paths, p.build_only
    )
    require(
        pin == p.scenario_sha256 and plan.entry in ws.files, "scenario changed or missing entry"
    )
    return plan


async def ready(ws):
    plan = await inspect_plan(ws)
    if ws.project.validator == "supervised-ui":
        from .supervised import ready as available

        available(ws)
        return plan
    if ws.project.validator == "xcuitest":
        from .tart import checked_pin

        pin = checked_pin(ws.root)
        require(getattr(ws, "ui_pin", pin) == pin, "VM changed between checks")
        ws.ui_pin = pin
        require(
            all(
                n.endswith(".swift") and Path(n).name.casefold() != "package.swift"
                for n in ws.files
            ),
            "UI share scope must be Swift source",
        )
        if ws.task.mode == "write":
            require(all(n in ws.files for n in ws.task.write_paths), "existing Swift files only")
        return plan
    image = IMAGES[ws.project.validator]
    code, _ = await process(
        docker(ws.root) + ["image", "inspect", "--format", "{{.Id}}", image], b"", 8
    )
    require(code == 0, "pinned runner unavailable")
    if image == WEB:
        core(ws.root)
    return plan


def command(ws, run_id, image, limit):
    return docker(ws.root) + [
        "run",
        "--pull",
        "never",
        "--rm",
        "-i",
        "--name",
        "ds-test-" + run_id,
        "--label",
        "ds-agent=" + run_id,
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--pids-limit",
        "128",
        "--cpus",
        "2",
        "--memory",
        "1g",
        "--memory-swap",
        "1g",
        "--log-driver",
        "none",
        "--user",
        "65534:65534",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,nodev,size=192m",
        "--shm-size",
        "128m",
        "--env",
        "HOME=/tmp",
        "--entrypoint",
        "/usr/bin/timeout",
        image,
        "-k",
        "1",
        str(limit),
    ]


# The disposable guard uses the identical image, user and runtime restrictions.
PY_GUARD = r"""
from pathlib import Path
import os,re
status=Path('/proc/self/status').read_text()
assert os.getuid()==65534 and os.getgid()==65534
assert re.search(r'NoNewPrivs:\s+1\b',status) and re.search(r'CapEff:\s+0+\b',status)
assert os.listdir('/sys/class/net')==['lo'] and not os.path.exists('/var/run/docker.sock')
assert os.statvfs('/').f_flag & os.ST_RDONLY
print('isolated')
"""
NODE_GUARD = r"""
const fs=require('node:fs'),assert=require('node:assert');
const status=fs.readFileSync('/proc/self/status','utf8');
assert(process.getuid()===65534 && process.getgid()===65534);
assert(/NoNewPrivs:\s+1\b/.test(status)&&/CapEff:\s+0+\b/.test(status));
assert(fs.readdirSync('/sys/class/net').join()==='lo'&&!fs.existsSync('/var/run/docker.sock'));
assert(fs.readFileSync('/proc/mounts','utf8').split('\n').some(x=>x.split(' ')[1]==='/' && x.split(' ')[3].split(',').includes('ro')));
console.log('isolated');
"""

NODE_MAIN = r"""
const fs=require("node:fs"),path=require("node:path"),d=JSON.parse(fs.readFileSync(0,"utf8"));
process.chdir("/tmp");
for(const [n,v] of Object.entries(d.files)){fs.mkdirSync(path.dirname(n),{recursive:true});fs.writeFileSync(n,v,{flag:"wx"});}
const r=require("node:child_process").spawnSync(process.execPath,[d.entry],{input:d.input,encoding:"utf8",maxBuffer:65536,timeout:8000});
if(r.status!==0||r.error)process.exit(9);
process.stdout.write(r.stdout);
"""
PYTHON_MAIN = r"""
import json,sys,os,subprocess
from pathlib import Path
d=json.load(sys.stdin)
os.chdir('/tmp')
for n,v in d["files"].items():
    p=Path(n)
    p.parent.mkdir(parents=True,exist_ok=True)
    p.write_text(v)
os.execv(sys.executable,[sys.executable,"-IBc","import sys,runpy,io; sys.stdin=io.StringIO(sys.argv[2]); sys.path.insert(0,'/tmp'); sys.argv=sys.argv[1:2];runpy.run_path(sys.argv[0],run_name='__main__')",d["entry"],d["input"]])
"""


async def execute(ws, focus=None):
    from .patches import digest

    p = ws.project
    require(p.allow_tests and ws.task.run_tests, "tests not authorized")
    grant = p.grant_id(ws.root, ws.task.project_id)
    plan = await ready(ws)
    tests = [test for test in plan.cases if focus is None or test.id in focus]
    require(
        tests and (focus is None or set(focus) == {x.id for x in tests}), "invalid focused test"
    )
    require(
        len(ws.files) <= 256 and sum(x[1] for x in ws.files.values()) <= 4 * 1024**2,
        "input too large",
    )
    files = {normal(k): await ws.read(k) for k in sorted(ws.files)}
    run_id = uuid.uuid4().hex
    folder = private_dir(private_dir(ws.root / "evidence") / run_id)
    start = time.monotonic()
    if p.validator == "supervised-ui":
        from .supervised import execute as supervised_run

        rows, image = await supervised_run(ws, plan, tests, files, folder, grant)
    elif p.validator == "xcuitest":
        from .hosted import run

        rows, image = await run(ws, plan, tests, files, folder, grant)
    else:
        rows, image = await container(ws, run_id, folder, plan, tests, files)
    require(grant == p.grant_id(ws.root, ws.task.project_id), "authorization changed")
    failed = [r["id"] for r in rows if not r["passed"]]
    source = digest(json.dumps(files, sort_keys=True).encode())
    result = {
        "runner": p.validator,
        "run_id": run_id,
        "source_sha256": source,
        "scenario_sha256": p.scenario_sha256,
        "isolation_probe": True,
        "tests_run": len(rows),
        "failed_cases": failed,
        "failed_steps": {r["id"]: r["step"] for r in rows if not r["passed"]},
        "exit_code": int(bool(failed)),
        "phase": "focused" if focus else "full",
        "elapsed_seconds": round(time.monotonic() - start, 3),
        "output": "; ".join(
            r["id"] + " step " + str(r["step"]) + " failed" for r in rows if not r["passed"]
        )
        or "All checks passed",
    }
    if p.validator == "supervised-ui":
        result.update(
            execution_level="L2",
            probe_scope="local_test_target",
            supervised=True,
            vm_isolated=False,
            hosted_ui=True,
            cleanup=True,
            destinations=sorted({r["device"] for r in rows}),
        )
    if p.validator == "xcuitest":
        result.update(
            hosted_ui=True, cleanup=True, destinations=sorted({r["device"] for r in rows})
        )
    receipt = {
        "result": result,
        "cases": rows,
        "base_commit": ws.base,
        "job": ws.job_id,
        "project_id": ws.task.project_id,
        "grant": grant,
        "image": image,
        "patch_sha256": getattr(ws, "integration_patch", None),
    }
    if ws.task.mode == "write":
        receipt["patch_sha256"] = (await ws.collect()).get("diff_sha256")
    manifest = json.dumps(receipt).encode()
    atomic(folder / "run.json", manifest)
    result["receipt_sha256"] = digest(manifest)
    return result


async def container(ws, run_id, folder, plan, tests, files):
    from .patches import digest

    p = ws.project
    image = IMAGES[p.validator]
    args = command(ws, run_id, image, ws.cfg.test_timeout)
    rows = []
    try:
        async with asyncio.timeout(ws.cfg.test_timeout + 4):
            probe = (
                ["/usr/local/bin/python", "-IBc", PY_GUARD]
                if image == IMAGE
                else ["/usr/local/bin/node", "-e", NODE_GUARD]
            )
            rc, output = await process(args + probe, b"", 8)
            require(rc == 0 and output.strip() == "isolated", "runner isolation unverified")
            if image == WEB:
                payload = {
                    "files": files,
                    "entry": plan.entry,
                    "cases": [x.model_dump() for x in tests],
                    "core": base64.b64encode(core(ws.root)).decode(),
                }
                script = Path(__file__).with_name("browser.cjs").read_text()
                code, output = await process(
                    args + ["/usr/local/bin/node", "-e", script],
                    json.dumps(payload).encode(),
                    ws.cfg.test_timeout + 3,
                    cap=7 * 1024**2,
                )
                require(code == 0, "isolated browser unavailable")
                try:
                    rows = json.loads(output)
                except ValueError:
                    raise Denied("invalid browser report") from None
                require(
                    isinstance(rows, list) and len(rows) == len(tests), "incomplete browser run"
                )
                for test, row in zip(tests, rows):
                    require(
                        row["id"] == test.id
                        and type(row["passed"]) is bool
                        and type(row["step"]) is int
                        and 0 <= row["step"] <= len(test.steps)
                        and (not row["passed"] or row["step"] == len(test.steps)),
                        "invalid test evidence",
                    )
                    jpeg = base64.b64decode(row.pop("shot"), validate=True)
                    require(
                        jpeg.startswith(b"\xff\xd8") and jpeg.endswith(b"\xff\xd9"),
                        "missing screenshot",
                    )
                    tree = row.pop("tree").encode()
                    for ext, raw in (("jpg", jpeg), ("txt", tree)):
                        atomic(folder / (test.id + "." + ext), raw)
                        row[ext + "_sha256"] = digest(raw)
                    row["device"] = test.device
                    row["engine"] = test.engine
            else:
                runner = (
                    ["/usr/local/bin/node", "-e", NODE_MAIN]
                    if image == NODE
                    else ["/usr/local/bin/python", "-IBc", PYTHON_MAIN]
                )
                for test in tests:
                    payload = {"files": files, "entry": plan.entry, "input": test.stdin}
                    code, out = await process(
                        args + runner, json.dumps(payload).encode(), ws.cfg.test_timeout, cap=65536
                    )
                    require(
                        code not in (124, 125, 126, 127), "isolated CLI unavailable or timed out"
                    )
                    rows.append(
                        {"id": test.id, "passed": code == 0 and out == test.stdout, "step": 1}
                    )
    except (TimeoutError, asyncio.CancelledError):
        await asyncio.shield(remove_container(ws.root, run_id))
        raise
    return rows, image
