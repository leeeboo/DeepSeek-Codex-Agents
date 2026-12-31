"""Pinned XCUITest scenarios. Only the supervisor can select a disposable VM."""

import asyncio
import hashlib
import json
import re
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from . import tart
from .apple import CONFIGS, FORBIDDEN, SOURCES
from .apple_cache import build_slot
from .config import Id, Strict
from .security import Denied, atomic, normal, require, safe_text, within
from .worktree import canonical, git


class Case(Strict):
    id: Id
    destination: Literal["macos", "iphone", "ipad"]
    scheme: str = Field(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_ .+-]{0,79}$")
    test: str = Field(
        pattern=r"^[a-zA-Z_][a-zA-Z0-9_]{0,79}/[a-zA-Z_][a-zA-Z0-9_]{0,79}/test[a-zA-Z0-9_]{1,100}$"
    )


class Plan(Strict):
    entry: str
    project: str
    cases: list[Case] = Field(min_length=1, max_length=24)

    @model_validator(mode="after")
    def validate_plan(self):
        require(
            normal(self.project).endswith((".xcodeproj", ".xcworkspace"))
            and normal(self.entry).endswith(".swift"),
            "invalid UI project",
        )
        require(
            len({canonical(c.id) for c in self.cases}) == len(self.cases)
            and len({(c.destination, c.scheme, c.test) for c in self.cases}) == len(self.cases),
            "duplicate hosted case",
        )
        require(len({(c.destination, c.scheme) for c in self.cases}) <= 4, "too many VM groups")
        return self


async def plan_and_pin(repo, commit, raw, paths, local):
    try:
        plan = Plan.model_validate_json(safe_text(raw.decode()))
    except ValueError:
        raise Denied("invalid hosted scenario") from None
    require(
        local and within(plan.entry, paths) and within(plan.project, local),
        "UI project and tests must use local-only inputs",
    )
    tree = await git(repo, "ls-tree", "-rlz", commit, "--", *local)
    files = {}
    for row in tree.split(b"\0"):
        if not row:
            continue
        meta, name = row.split(b"\t", 1)
        mode, kind, _oid, size = meta.split()
        key = normal(name.decode())
        require(
            mode == b"100644"
            and kind == b"blob"
            and within(key, local)
            and int(size) <= 1048576
            and Path(key).suffix.lower() in SOURCES,
            "unsupported local UI input",
        )
        files[key] = int(size)
    require(
        len(files) <= 512
        and sum(files.values()) <= 16 * 1024**2
        and len(set(map(canonical, files))) == len(files),
        "invalid local UI inputs",
    )
    main = "project.pbxproj" if plan.project.endswith(".xcodeproj") else "contents.xcworkspacedata"
    require(plan.project + "/" + main in files, "missing UI project")
    for case in plan.cases:
        require(
            plan.project + "/xcshareddata/xcschemes/" + case.scheme + ".xcscheme" in files,
            "missing shared UI scheme",
        )
    return plan, hashlib.sha256(raw + b"\0" + tree).hexdigest()


async def inputs(ws, files):
    from .preflight import local_inputs

    view = await local_inputs(ws)
    data = dict(files)
    tree = await git(
        ws.repo, "ls-tree", "-rz", "--name-only", ws.base, "--", *ws.project.build_only
    )
    for name in tree.decode().split("\0"):
        if name:
            require(name in view.files and name not in data, "missing or aliased local UI input")
            body = await view.read(name)
            if Path(name).suffix.lower() in CONFIGS or Path(name).name == "Package.swift":
                require(not FORBIDDEN.search(body), "unsupported build action or package")
            data[name] = body
    require(len(set(map(canonical, data))) == len(data), "ambiguous UI input")
    return data


def check_probe(probe, destination):
    require(
        isinstance(probe, dict)
        and probe.get("destination") == destination
        and all(
            probe.get(k) is True
            for k in ("virtual_mac", "private_console", "no_route", "no_shares")
        )
        and re.fullmatch(r"Xcode [0-9.]+", probe.get("xcode", "")),
        "guest isolation unverified",
    )
    device = probe["simulator"]
    require(
        device is None
        if destination == "macos"
        else isinstance(device, str) and re.fullmatch(r"[0-9a-fA-F-]{36}", device),
        "unverified guest device",
    )


async def probe_vm(root, destination, *, timeout=180):
    report = tart.status(root)
    if not report["configured"]:
        return report
    try:
        async with asyncio.timeout(timeout), tart.clone(root, report["baseline"]) as name:
            probe = await tart.guest(root / "hosted", name, destination)
            check_probe(probe, destination)
        report.update(isolation_probe=True, cleanup=True, xcode=probe["xcode"])
    except (OSError, TimeoutError, ValueError, KeyError, TypeError) as exc:
        report.update(blocker=str(exc) if isinstance(exc, Denied) else "guest probe unavailable")
    return report


def parse(report, tests, probe, request):
    """Verify exact UI bundle, destination, methods, outcomes and command exit status."""
    require(report["probe"] == probe and report["request"] == request, "unbound guest report")
    suite = report["tests"]
    summary = report["summary"]
    (device,) = suite["devices"]
    (config,) = summary["devicesAndConfigurations"]
    require(config["device"] == device, "inconsistent destination")
    dest = probe["destination"]
    if dest == "macos":
        require(device["platform"] == "macOS", "wrong Mac destination")
    else:
        require(
            device["platform"] in ("iOS", "iOS Simulator")
            and device["deviceId"] == probe["simulator"]
            and device["deviceName"].lower().startswith(dest),
            "wrong simulator",
        )
    expected = {case.test: case for case in tests}
    found = {}

    def visit(node, bundle=None):
        kind = node["nodeType"]
        require(
            kind not in ("Unit test bundle", "Repetition", "Test Case Run"), "unexpected test kind"
        )
        if kind == "UI test bundle":
            bundle = node["name"]
        if kind == "Test Case":
            name = str(bundle) + "/" + node["nodeIdentifier"].removesuffix("()")
            require(
                name in expected and name not in found and node["result"] in ("Passed", "Failed"),
                "unexpected, duplicate or skipped test",
            )
            passed = node["result"] == "Passed"
            errors = [x for x in node.get("children", []) if x["nodeType"] == "Failure Message"]
            step = 0
            if not passed:
                markers = [
                    m for x in errors for m in re.findall(r"\bDS_STEP_([1-9]\d{0,2})\b", x["name"])
                ]
                require(
                    len(markers) == len(errors) == 1, "unclassified UI failure; inspect environment"
                )
                step = int(markers[0])
            else:
                require(not errors, "unexpected failure")
            found[name] = {
                "id": expected[name].id,
                "passed": passed,
                "step": step,
                "device": dest,
                "engine": "xcuitest",
                "xcode": probe["xcode"],
            }
        for child in node.get("children", []):
            visit(child, bundle)

    for node in suite["testNodes"]:
        visit(node)
    failed = sum(not row["passed"] for row in found.values())
    require(
        found.keys() == expected.keys()
        and summary["totalTestCount"] == len(tests)
        and summary["expectedFailures"] == summary["skippedTests"] == 0
        and summary["failedTests"] == failed
        and summary["passedTests"] == len(tests) - failed
        and summary["result"] == ("Failed" if failed else "Passed")
        and report["exit"] == (65 if failed else 0),
        "incomplete or inconsistent UI results",
    )
    return [found[t.test] for t in tests]


async def run(ws, plan, tests, files, folder, grant):
    pin = ws.ui_pin
    data = await inputs(ws, files)
    groups = {}
    for case in tests:
        groups.setdefault((case.destination, case.scheme), []).append(case)
    rows = []
    async with build_slot(ws):
        for (dest, scheme), cases in groups.items():
            async with asyncio.timeout(ws.cfg.apple_timeout), tart.clone(ws.root, pin) as name:
                base = ws.root / "hosted"
                probe = await tart.guest(base, name, dest)
                check_probe(probe, dest)
                require(grant == ws.project.grant_id(ws.root, ws.task.project_id), "grant changed")
                body = json.dumps(
                    {
                        "project": plan.project,
                        "scheme": scheme,
                        "files": data,
                        "tests": [t.test for t in cases],
                        "nonce": folder.name,
                    }
                ).encode()
                report = await tart.guest(base, name, dest, body)
                try:
                    result = parse(report, cases, probe, hashlib.sha256(body).hexdigest())
                except (KeyError, ValueError, TypeError, AttributeError, RecursionError):
                    raise Denied(
                        "missing, unclassified or inconsistent XCUITest evidence"
                    ) from None
                raw = json.dumps(report).encode()
                atomic(folder / (cases[0].id + ".xcresult.json"), raw)
                result[0]["xcresult.json_sha256"] = hashlib.sha256(raw).hexdigest()
                rows.extend(result)
    return rows, "tart:" + pin
