"""Owner-only manifests for local interaction runs and external Apple observations."""

import asyncio
import hashlib
import json
import re
import tempfile
import time
import uuid
from pathlib import Path

from .apple_process import BASE, DEV, confined, prepare
from .config import Project, Task
from .security import atomic, private_bytes, private_dir, require, safe_text
from .worktree import Workspace, fingerprint, git


def location(root, key):
    require(re.fullmatch("[0-9a-f]{32}", key), "invalid run identifier")
    folder = root / "evidence" / key
    require(folder.resolve() == folder and folder.is_dir(), "unknown run")
    return folder


def review(root, key):
    folder = location(root, key)
    raw = private_bytes(folder / "run.json")
    manifest = json.loads(raw)
    result = manifest["result"]
    pid = manifest["project_id"]
    require(
        result["run_id"] == key
        and manifest["grant"] == Project.load(root, pid).grant_id(root, pid),
        "authorization changed",
    )
    rejected = folder / "rejected.patch"
    if rejected.exists() or rejected.is_symlink():
        require(
            hashlib.sha256(private_bytes(rejected)).hexdigest() == manifest["patch_sha256"],
            "rejected candidate changed",
        )
    for case in manifest["cases"]:
        require(re.fullmatch("[a-zA-Z0-9_-]{1,64}", case["id"]), "invalid case")
        for ext in ("jpg", "txt", "png", "xcresult.json"):
            if ext + "_sha256" in case:
                blob = private_bytes(folder / (case["id"] + "." + ext))
                require(
                    hashlib.sha256(blob).hexdigest() == case[ext + "_sha256"],
                    "local evidence changed",
                )
    return {
        **{k: v for k, v in manifest.items() if k != "grant"},
        "receipt_sha256": hashlib.sha256(raw).hexdigest(),
    }


async def stage(root, cfg, pid, target, destination, integration=None):
    from .apple import snapshot
    from .integration import Integrations
    from .storage import Store

    p = Project.load(root, pid)
    require(p.apple and not p.apple.swiftpm and p.allow_build, "Xcode profile required")
    require(re.fullmatch(r"[\w .+-]{1,100}", target), "invalid test target")
    require(
        (destination == "macos" and p.apple.platform == "macos")
        or (destination in ("iphone", "ipad") and p.apple.platform == "ios-simulator"),
        "wrong platform",
    )
    grant = p.grant_id(root, pid)
    key = uuid.uuid4().hex
    folder = private_dir(private_dir(root / "evidence") / key)
    source = private_dir(folder / "source")
    patch = None
    if integration:
        store = Store(root)
        try:
            m = Integrations(store, cfg)
            data = m.read(integration)
            require(data["status"] in ("integrated", "failed", "passed"), "integration unavailable")
            plan = data["plan"]
            index = None
            if "targets" in plan:
                options = [i for i, t in enumerate(plan["targets"]) if t["project_id"] == pid]
                require(len(options) == 1, "select a unique project")
                index = options[0]
            ws = await m.snapshot(integration, data, index)
            require(ws.task.project_id == pid, "wrong integration")
            patch = plan["diff_sha256"]
            await snapshot(ws, source, p.apple.select(ws.task.scheme))
            await m.authorize(integration, data)
        finally:
            store.close()
    else:
        task = Task(
            project_id=pid, allowed_paths=p.allowed_paths, task="stage local build", run_build=True
        )
        task.authorize(p, cfg)
        ws = Workspace(root, key, p, task, cfg)
        await ws.prepare()
        await snapshot(ws, source, p.apple)
    # Xcode creates an empty SwiftPM configuration tree on first open. Include
    # those directories before measuring the input, never exempt later edits.
    for workspace in source.rglob("*.xcworkspace"):
        for part in ("xcshareddata", "swiftpm", "configuration"):
            workspace = workspace / part
            workspace.mkdir(mode=0o700, exist_ok=True)
    require(grant == p.grant_id(root, pid), "authorization changed")
    info = {
        "run_id": key,
        "project_id": pid,
        "grant": grant,
        "base_commit": ws.base,
        "patch_sha256": patch,
        "integration_id": integration,
        "source_sha256": fingerprint(source),
        "target": target,
        "destination": destination,
        "scheme": ws.task.scheme or p.apple.scheme,
        "issued": time.time(),
    }
    atomic(folder / "binding.json", json.dumps(info).encode())
    return {
        **{k: v for k, v in info.items() if k != "grant"},
        "source": str(source),
        "result_path": str(folder / (key + ".xcresult")),
        "automatic_execution": False,
    }


def copy_bundle(path, dest):
    require(
        path.is_absolute()
        and path.resolve() == path
        and path.is_dir()
        and path.suffix == ".xcresult",
        "use an absolute, unlinked xcresult directory",
    )
    h = hashlib.sha256()
    total = 0
    dest.mkdir(mode=0o700)
    for i, src in enumerate(sorted(path.rglob("*"))):
        require(i < 30000 and not src.is_symlink() and src.resolve() == src, "invalid bundle entry")
        rel = src.relative_to(path)
        if src.is_dir():
            continue
        st = src.lstat()
        total += st.st_size
        require(
            src.is_file() and st.st_nlink == 1 and total <= 512 * 1024**2,
            "unsafe or excessive bundle",
        )
        out = dest / rel
        out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with src.open("rb") as inp, out.open("xb") as stream:
            h.update(str(rel).encode() + b"\0" + str(st.st_size).encode() + b"\0")
            while chunk := inp.read(1024**2):
                h.update(chunk)
                stream.write(chunk)
            require(stream.tell() == st.st_size, "bundle changed")
    require((dest / "Info.plist").is_file(), "incomplete xcresult")
    return h.hexdigest()


def nodes(tree):
    if isinstance(tree, dict):
        yield tree
        for value in tree.values():
            yield from nodes(value)
    elif isinstance(tree, list):
        for item in tree:
            yield from nodes(item)


def summary(meta, tests):
    all_nodes = list(nodes(tests.get("testNodes", [])))
    targets = sorted({x["name"] for x in all_nodes if "bundle" in x.get("nodeType", "").lower()})
    devices = [
        {k: device.get(k) for k in ("modelName", "platform", "osVersion")}
        for device in tests["devices"]
    ]
    failures = [
        x["nodeIdentifier"]
        for x in all_nodes
        if x.get("nodeType") == "Test Case" and x.get("result") == "Failed"
    ]
    cases = [x["nodeIdentifier"] for x in all_nodes if x.get("nodeType") == "Test Case"]
    result = {
        "targets": targets,
        "devices": devices,
        "tests_run": meta["passedTests"] + meta["failedTests"],
        "passed": meta["passedTests"],
        "failed": meta["failedTests"],
        "skipped": meta["skippedTests"],
        "failed_cases": failures,
        "cases": cases,
        "result": meta["result"],
        "scheme": meta.get("title", "").removeprefix("Test - "),
        "start": meta["startTime"],
        "finish": meta["finishTime"],
        "attachments": [],
    }
    safe_text(json.dumps(result))
    return result


def matches(record, report, now):
    wanted = record["destination"]
    if len(report["devices"]) != 1:
        return False
    device = report["devices"][0]
    platform = device["platform"] or ""
    model = (device["modelName"] or "").lower()
    platform_ok = (
        platform == "macOS"
        if wanted == "macos"
        else platform == "iOS Simulator" and model.startswith(wanted)
    )
    return bool(
        platform_ok
        and record["issued"] <= report["start"] <= report["finish"] <= now + 2
        and now - record["issued"] <= 86400
        and report["scheme"] == record["scheme"]
        and report["targets"] == [record["target"]]
        and len(report["cases"]) == report["tests_run"] > 0
        and not report["skipped"]
    )


async def import_result(root, path, key=None, attest=False):
    tool = DEV / "usr/bin/xcresulttool"
    require(tool.is_file(), "xcresulttool unavailable")
    with tempfile.TemporaryDirectory(prefix="ds-xc-") as tmp:
        area = Path(tmp).resolve()
        prepare(area)
        bundle = area / "report.xcresult"
        digest = await asyncio.to_thread(copy_bundle, path, bundle)

        async def get(verb, *args):
            async with asyncio.timeout(20):
                code, out = await confined(
                    area,
                    BASE + '(allow process-exec* (literal (param "TOOL")))',
                    [tool, "get", "test-results", verb, "--path", bundle, "--compact", *args],
                    20,
                    params={"TOOL": tool},
                )
            require(code == 0, "xcresulttool failed in isolation")
            return json.loads(out)

        meta = await get("summary")
        tests = await get("tests")
        report = summary(meta, tests)
        report.update(bundle_sha256=digest, classification="reference", verified=False)
        identifiers = list(dict.fromkeys(report["failed_cases"] + report["cases"]))
        report["attachment_index_complete"] = len(identifiers) <= 40
        for identifier in identifiers[:40]:
            try:
                activities = await get("activities", "--test-id", identifier)
            except (ValueError, TimeoutError):
                report["attachment_index_complete"] = False
                continue
            for node in nodes(activities):
                for attach in node.get("attachments", []):
                    report["attachments"].append(
                        {
                            "test": identifier,
                            "index": len(report["attachments"]),
                            "has_payload": bool(attach.get("payloadId")),
                            "id": hashlib.sha256(str(attach.get("uuid", "")).encode()).hexdigest()[
                                :16
                            ],
                        }
                    )
        if key:
            folder = location(root, key)
            record = json.loads(private_bytes(folder / "binding.json"))
            pid = record["project_id"]
            p = Project.load(root, pid)
            ok = (
                attest
                and key == record["run_id"]
                and path == folder / (key + ".xcresult")
                and matches(record, report, time.time())
                and record["grant"] == p.grant_id(root, pid)
                and fingerprint(folder / "source") == record["source_sha256"]
                and (await git(p.path, "rev-parse", "HEAD")).decode().strip()
                == record["base_commit"]
            )
            if ok and record.get("integration_id"):
                from .config import Settings
                from .integration import Integrations
                from .storage import Store

                db = Store(root)
                try:
                    m = Integrations(db, Settings.load(root))
                    data = m.read(record["integration_id"])
                    await m.authorize(record["integration_id"], data)
                    ok = data["plan"]["diff_sha256"] == record["patch_sha256"]
                finally:
                    db.close()
            if ok:
                report.update(
                    classification="locally_attested",
                    run_id=key,
                    source_sha256=record["source_sha256"],
                    base_commit=record["base_commit"],
                    patch_sha256=record["patch_sha256"],
                )
                report["verified"] = (
                    report["result"] == "Passed"
                    and report["failed"] == 0
                    and report["tests_run"] == report["passed"] == meta["totalTestCount"]
                    and not report["failed_cases"]
                )
                dest = folder / "observation.json"
                if dest.exists():
                    require(json.loads(private_bytes(dest)) == report, "run already recorded")
                else:
                    atomic(dest, json.dumps(report).encode())
        return report


def release_report(path, commit, build, group):
    require(
        re.fullmatch("[a-f0-9]{40}|[a-f0-9]{64}", commit) and build and group,
        "provide full commit, build and group",
    )
    require(
        path.is_file() and not path.is_symlink() and path.stat().st_size <= 1024**2,
        "invalid local records",
    )
    records = json.loads(path.read_text())
    require(isinstance(records, list) and len(records) <= 500, "expected local records")
    result = {
        k: "unverified" for k in ("local", "simulator", "device", "xcode_cloud", "testflight")
    }
    for item in records:
        kind = item["kind"]
        require(
            kind in result and item["status"] in ("passed", "failed", "pending", "distributed"),
            "invalid record",
        )
        if (item.get("commit"), item.get("build")) != (commit, build) or (
            kind == "testflight" and item.get("group") != group
        ):
            continue
        require(
            result[kind] == "unverified"
            and (
                (kind == "testflight" and item["status"] != "passed")
                or (kind != "testflight" and item["status"] != "distributed")
            ),
            "ambiguous or incompatible status",
        )
        result[kind] = item["status"]
    return {
        "source": "local supplied records",
        "commit": commit,
        "build": build,
        "group": group,
        "channels": result,
        "online_verified": False,
    }
