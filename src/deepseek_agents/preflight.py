"""Local scope inspection, immutable opt-in text overlays and data format checks."""

import hashlib
import json
import re
import tempfile
import tomllib
from pathlib import Path

from .config import Project, Task
from .security import Denied, atomic, checked, private_bytes, private_dir, require, safe_text
from .worktree import Workspace, git


async def capture(root, cfg, pid, files):
    p = Project.load(root, pid)
    require(
        0 < len(files) <= 32 and len(set(files)) == len(files), "select up to 32 distinct files"
    )
    task = Task(project_id=pid, allowed_paths=files, task="snapshot", use_head=True)
    task.authorize(p, cfg)
    ws = Workspace(root, "capture", p, task, cfg)
    await ws.prepare()
    selected = {}
    for n in files:
        path = checked(p.path, n, p.allowed_paths)
        require(
            n in ws.files and path.stat().st_size <= cfg.max_file_bytes,
            "select tracked text files only",
        )
        selected[n] = safe_text(path.read_bytes().decode())
    body = json.dumps(
        {"grant": p.grant_id(root, pid), "base": ws.base, "files": selected}, sort_keys=True
    ).encode()
    key = hashlib.sha256(body).hexdigest()
    atomic(private_dir(root / "snapshots") / key, body)
    return {"snapshot_id": key, "base_commit": ws.base, "allowed_paths": files}


def load_snapshot(ws):
    key = ws.task.snapshot_id
    ws.task.authorize(ws.project, ws.cfg)
    raw = private_bytes(ws.root / "snapshots" / key)
    require(hashlib.sha256(raw).hexdigest() == key, "snapshot changed")
    data = json.loads(raw)
    require(
        data["grant"] == ws.project.grant_id(ws.root, ws.task.project_id)
        and data["base"] == ws.base,
        "snapshot grant or base changed",
    )
    require(
        set(data["files"]) == set(ws.task.allowed_paths) == set(ws.files), "snapshot scope changed"
    )
    for name, value in data["files"].items():
        require(len(value.encode()) <= ws.cfg.max_file_bytes, "snapshot too large")
        ws.inputs[name] = safe_text(value)


async def local_inputs(ws):
    if not ws.project.build_only:
        return ws
    from copy import copy

    # A temporary build view. No mutation of files exposed through worker tools.
    view = copy(ws)
    view.task = ws.task.model_copy(
        update={"allowed_paths": ws.task.allowed_paths + ws.project.build_only, "use_head": True}
    )
    view.files = {}
    await view.prepare()
    require(view.base == ws.base, "build-only base changed")
    view.files = {
        n: v
        for n, v in view.files.items()
        if any(n == p or n.startswith(p + "/") for p in ws.project.build_only)
    }
    view.files.update(ws.files)
    return view


def reject_constant(_):
    raise ValueError("invalid JSON constant")


def unique(pairs):
    require(len(pairs) == len(dict(pairs)), "duplicate key")
    return dict(pairs)


async def content(ws):
    require(ws.task.run_tests and ws.project.allow_tests, "tests not authorized")
    failed = []
    checks = {}
    require(
        0 < len(ws.files) <= 512 and sum(f[1] for f in ws.files.values()) <= 4 * 1024**2,
        "empty or excessive validation scope",
    )
    for name in sorted(ws.files):
        try:
            value = await ws.read(name)
            if Path(name).name == "__init__.py" and not value:
                checks["package-marker"] = checks.get("package-marker", 0) + 1
                continue
            require(value.strip(), "empty input")
            kind = Path(name).suffix.lower()
            rule = "nonempty-utf8"
            if kind == ".json":
                json.loads(value, parse_constant=reject_constant, object_pairs_hook=unique)
                rule = "json"
            elif kind == ".toml":
                tomllib.loads(value)
                rule = "toml"
            elif kind in (".md", ".markdown"):
                require(re.search(r"(?m)^#{1,6}\s+\S", value), "heading required")
                rule = "markdown-heading"
            checks[rule] = checks.get(rule, 0) + 1
        except (ValueError, RecursionError) as e:
            failed.append(f"{name} {type(e).__name__} line {getattr(e, 'lineno', '?')}")
    return {
        "runner": "content",
        "scope": "format-only",
        "tests_run": len(ws.files),
        "exit_code": int(bool(failed)),
        "checks": checks,
        "output": "\n".join(failed[:10]) or "Format checks passed",
    }


async def scan_project(body, report):
    import asyncio

    from .worktree import GIT_ENV

    proc = await asyncio.create_subprocess_exec(
        "/usr/bin/plutil",
        "-convert",
        "json",
        "-o",
        "-",
        "--",
        "-",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=GIT_ENV,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(body.encode()), 5)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    require(proc.returncode == 0, "unreadable Xcode manifest")
    objects = json.loads(out)["objects"]
    for obj in objects.values():
        if obj.get("isa") != "PBXNativeTarget":
            continue
        name = safe_text(obj["name"])
        configs = objects[obj["buildConfigurationList"]]["buildConfigurations"]
        product = obj.get("productType", "")
        if product.endswith(".ui-testing") or any(
            objects[k].get("buildSettings", {}).get("TEST_HOST")
            or objects[k].get("buildSettings", {}).get("BUNDLE_LOADER")
            not in (None, "", "$(TEST_HOST)", "${TEST_HOST}")
            for k in configs
        ):
            report["hosted_targets"].append(name)
        if product.endswith(".unit-test"):
            report["test_targets"].append(name)
        for key in obj.get("dependencies", []):
            dep = objects.get(objects.get(key, {}).get("target"), {}).get("name")
            if dep:
                report["dependencies"].append(name + " → " + safe_text(dep))
        for key in obj.get("buildPhases", []):
            phase = objects.get(key, {})
            if phase.get("isa") == "PBXResourcesBuildPhase":
                for ref in phase.get("files", []):
                    item = objects.get(objects.get(ref, {}).get("fileRef"), {})
                    if item.get("path"):
                        report["resources"].append(safe_text(item["path"]))


async def preflight(root, cfg, pid, scheme=None, *, pinned=False):
    from .apple import CONFIGS, FORBIDDEN, capabilities, snapshot

    p = Project.load(root, pid)
    task = Task(project_id=pid, allowed_paths=p.allowed_paths, task="inspect", use_head=True)
    ws = Workspace(root, "inspect", p, task, cfg)
    report = {
        "project_id": pid,
        "provider": {
            "name": cfg.profile.name,
            "id": cfg.profile.id,
            "default_model": cfg.default_model,
            "authorized": cfg.profile.allowed(root, pid, p),
            "models": sorted(cfg.prices),
        },
        "validator": p.validator,
        "permissions": {"write": p.allow_write, "build": p.allow_build, "test": p.allow_tests},
        "shareable_paths": p.allowed_paths,
        "local_only": p.build_only,
        "verification_group": p.verification_group,
        "blockers": [],
        "status": "blocked",
        "executed": False,
        "execution_level": "L2" if p.ui_deadline else "L3" if p.validator == "xcuitest" else "L1",
    }
    try:
        await ws.prepare(allow_empty=True)
        report.update(
            base_commit=ws.base,
            tracked=len(ws.files),
            dirty=bool(await git(p.path, "status", "--porcelain", "--untracked-files=normal")),
        )
        if p.apple:
            a = p.apple.select(scheme)
            if a.control_device:
                report.update(
                    control_device=a.control_device,
                    scope="offscreen-control",
                    hosted_ui=False,
                    required_controls=len(a.control_cases),
                )
            view = await local_inputs(ws)
            schemes = sorted(
                Path(n).stem
                for n in view.files
                if "/xcshareddata/xcschemes/" in n and n.endswith(".xcscheme")
            )
            report.update(
                validator="swiftpm" if a.swiftpm else "xcodebuild",
                entry=a.entry,
                scheme=a.scheme,
                shared_schemes=schemes,
                platform=a.platform,
                bundles=a.bundles,
                resources=a.png_resources + a.asset_catalogs,
                dependencies=list(a.cached_packages),
                scripts=[],
                hosted_targets=[],
                test_targets=[],
                targets=[],
            )
            require(
                sum(x[1] for x in view.files.values()) <= 16 * 1024**2, "inspection scope too large"
            )
            for n in view.files:
                if Path(n).suffix.lower() not in CONFIGS and Path(n).name != "Package.swift":
                    continue
                body = await view.read(n)
                if FORBIDDEN.search(body):
                    report["scripts"].append(n)
                if n.endswith(".pbxproj"):
                    await scan_project(body, report)
                if n.endswith("/xcshareddata/xcschemes/" + (a.scheme or "") + ".xcscheme"):
                    report["targets"].extend(
                        re.findall(r'BlueprintName\s*=\s*"([\w .+-]{1,100})"', body)
                    )
                report["dependencies"].extend(
                    re.findall(
                        r'(?:\.package\(\s*path:\s*"|relativePath = "?)([\w./-]{1,140})', body
                    )
                )
            for k in ("targets", "dependencies", "resources", "test_targets", "hosted_targets"):
                report[k] = sorted(set(report[k]))[:100]
            if p.allow_tests and not a.swiftpm:
                require(
                    a.bundles
                    and all(
                        b in report["targets"] and b in report["test_targets"] for b in a.bundles
                    ),
                    "missing registered test target",
                )
                require(
                    not set(a.bundles).intersection(report["hosted_targets"]),
                    "hosted tests are compile-only",
                )
            with tempfile.TemporaryDirectory() as tmp:
                await snapshot(ws, Path(tmp), a)
            require(capabilities()[report["validator"]], "runner unavailable")
            report["status"] = "test_candidate" if p.allow_tests else "build_only"
        else:
            require(not scheme, "scheme requires Xcode")
            require(ws.files, "missing tracked inputs")
            if p.scenario:
                from .scenario import ready

                if p.validator == "xcuitest":
                    from .scenario import inspect_plan
                    from .tart import status

                    report["vm"] = status(root)
                    hosted_plan = await inspect_plan(ws)
                    report["destinations"] = sorted({c.destination for c in hosted_plan.cases})
                    report["cases"] = [c.id for c in hosted_plan.cases]
                plan = await ready(ws)
                if p.ui_deadline:
                    from .supervised import snapshot as reviewed

                    await reviewed(ws, plan, {n: await ws.read(n) for n in sorted(ws.files)})
                    report.update(
                        destinations=sorted({c.destination for c in plan.cases}),
                        gpt_review_required=True,
                        ui_deadline=p.ui_deadline,
                        vm_isolated=False,
                    )
                report.update(
                    cases=[x.id for x in plan.cases],
                    entry=plan.entry,
                    scenario_sha256=p.scenario_sha256,
                )
            if p.allow_tests and p.validator == "python":
                require(any(n.endswith(".py") for n in ws.files), "no Python input")
                from .sandbox import docker

                docker(root)
            report["status"] = (
                ("format_only" if p.validator == "content" else "test_candidate")
                if p.allow_tests
                else "no_execution"
            )
        if report["dirty"] and not pinned:
            report["blockers"].append("dirty checkout requires explicit HEAD or selected snapshot")
            report["status"] = "blocked"
    except (OSError, ValueError, TimeoutError, KeyError, TypeError, AttributeError) as exc:
        report["blockers"].append(str(exc) if isinstance(exc, Denied) else type(exc).__name__)
    return report


async def import_text(root, cfg, directory, files):
    """Copy named files only. Never run hooks, copy Git settings or auto-register a grant."""
    import uuid

    from .security import normal
    from .worktree import canonical

    require(
        directory.is_absolute() and directory.is_dir() and directory.resolve() == directory,
        "expected an absolute directory without symlinks",
    )
    require(
        0 < len(files) <= 32 and len({canonical(n) for n in files}) == len(files),
        "select 1 to 32 distinct files",
    )
    payload = {}
    total = 0
    for name in files:
        src = checked(directory, normal(name), files)
        require(src.stat().st_size <= cfg.max_file_bytes, "file too large")
        raw = src.read_bytes()
        safe_text(raw.decode())
        total += len(raw)
        require(len(raw) <= cfg.max_file_bytes and total <= 16 * 1024**2, "text input too large")
        payload[name] = raw
    path = private_dir(private_dir(root / "imports") / uuid.uuid4().hex)
    await git(path, "init", "--quiet", "--template=", "--initial-branch=main")
    for name, raw in payload.items():
        dest = checked(path, name, files)
        dest.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        atomic(dest, raw)
    await git(path, "add", "-f", "--", *files)
    await git(
        path,
        "-c",
        "user.name=Local",
        "-c",
        "user.email=local@localhost",
        "commit",
        "-q",
        "-m",
        "生成本地文本基线",
    )
    return {"root": str(path), "files": files, "registered": False}
