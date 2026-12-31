"""Validate immutable job patches in a disposable Git index. Never apply to the checkout."""

import asyncio
import hashlib
import itertools
import re
import shutil

from .config import Project, Task
from .security import (
    atomic,
    checked,
    normal,
    private_bytes,
    private_dir,
    require,
    safe_text,
    within,
)
from .worktree import Workspace, canonical, fingerprint, git

LIMIT = 16 * 1024**2
PUBLIC = re.compile(r"(?m)^[+-]\s*(?:@\w+(?:\([^)]*\))?\s+)*(?:public|open|package)\s+")
META = (
    ".pbxproj",
    ".xcworkspace",
    ".xcodeproj",
    ".xcscheme",
    ".xcconfig",
    ".xcworkspacedata",
    ".xctestplan",
)


def digest(value):
    return hashlib.sha256(value).hexdigest()


def metadata(name):
    parts = canonical(name).split("/")
    return (
        parts[-1] == "package.swift"
        or parts[-1].startswith("package@")
        or any(part.endswith(META) for part in parts)
    )


def overlap(first, second):
    return any(within(x, second) for x in first) or any(within(x, first) for x in second)


def risks(jobs, patches):
    """File and directory collisions block. Module/API hints require GPT review."""
    blocked, warnings = [], []
    modules = {}
    for job, patch in zip(jobs, patches):
        names = job["changed_files"]
        if any(metadata(n) for n in names):
            blocked.append({"kind": "build_metadata", "job_id": job["job_id"]})
        if any(n.endswith(".swift") for n in names) and PUBLIC.search(patch.decode()):
            warnings.append({"kind": "swift_public_api_review", "job_id": job["job_id"]})
        for name in names:
            parts = canonical(name).split("/")
            if name.endswith(".swift"):
                key = (
                    "/".join(parts[:2] if parts[0] in ("sources", "tests") else parts[:1])
                    if len(parts) > 1
                    else "(root)"
                )
                modules.setdefault(key, set()).add(job["job_id"])
    for mod, ids in modules.items():
        if len(ids) > 1:
            warnings.append({"kind": "shared_swift_module", "module": mod, "job_ids": sorted(ids)})
    for a, b in itertools.combinations(jobs, 2):
        pair = [a["job_id"], b["job_id"]]
        left = [canonical(n) for n in a["changed_files"]]
        right = [canonical(n) for n in b["changed_files"]]
        common = sorted(set(left) & set(right))
        if common:
            blocked.append({"kind": "same_file", "paths": common, "job_ids": pair})
        elif overlap(left, right):
            blocked.append({"kind": "file_directory_collision", "job_ids": pair})
        elif overlap(
            [canonical(x) for x in a["write_paths"]], [canonical(x) for x in b["write_paths"]]
        ):
            warnings.append({"kind": "shared_write_scope", "job_ids": pair})
    return blocked, warnings


def load_patch(root, job, project):
    require(
        job["status"] == "succeeded"
        and job["mode"] == "write"
        and job["changed_files"]
        and not job["errors"],
        "only successful write jobs with changes can be integrated",
    )
    if project.scenario:
        from .regression import validate

        validate(root, job, project)
    target = private_dir(root / "results") / (job["job_id"] + ".patch")
    require(
        job["diff_ref"] == str(target) and target.is_file() and target.lstat().st_size <= LIMIT,
        "missing or oversized saved patch",
    )
    patch = private_bytes(target)
    require(digest(patch) == job["diff_sha256"], "saved patch checksum mismatch")
    require(b"GIT binary patch" not in patch and b"\0" not in patch, "binary patch refused")
    safe_text(patch.decode())
    require(1 <= len(job["changed_files"]) <= 50, "unexpected change count")
    for name in job["changed_files"]:
        require(
            within(normal(name), job["write_paths"])
            and within(name, job["allowed_paths"])
            and within(name, project.allowed_paths),
            "patch outside task scope",
        )
        if project.apple:
            require(name.endswith(".swift") or metadata(name), "invalid Apple change")
            require(
                not within(canonical(name), [canonical(p) for p in project.apple.cached_packages]),
                "cached packages are read-only",
            )
    return patch


async def apply_index(repo, job, patch, before, ws):
    # Never let patch headers choose paths for a host filesystem write. Only
    # validated, regular Git blobs are exported after reviewing the index delta.
    command = ("apply", "--cached", "--whitespace=nowarn")
    await git(repo, *command, "--check", "-", stdin=patch)
    await git(repo, *command, "-", stdin=patch)
    fields = (
        await git(
            repo, "diff", "--cached", "--raw", "-z", "--no-abbrev", "--no-renames", before, "--"
        )
    ).split(b"\0")[:-1]
    require(len(fields) == 2 * len(job["changed_files"]), "patch change count mismatch")
    seen = set()
    for header, raw_name in zip(fields[::2], fields[1::2]):
        old, mode, _, oid, kind = header.split()
        name = normal(raw_name.decode())
        require(name in job["changed_files"] and name not in seen, "patch file mismatch")
        seen.add(name)
        require(
            (
                kind == b"M"
                and mode in (b"100644", b"100755")
                and old == b":" + mode
                and name in ws.files
            )
            or (kind == b"A" and mode == b"100644" and name not in ws.files),
            "unsupported mode, deletion or link",
        )
        path = checked(repo, name, job["write_paths"])
        data = await git(repo, "cat-file", "blob", oid.decode())
        require(len(data) <= ws.cfg.max_file_bytes, "integrated file too large")
        safe_text(data.decode())
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic(path, data, 0o700 if mode == b"100755" else 0o600)
        ws.files[name] = (None, len(data), mode == b"100755")
    return (await git(repo, "write-tree")).strip().decode()


def common_scope(jobs):
    scopes = sorted({x for job in jobs for x in job["allowed_paths"]})
    scopes = [x for x in scopes if not within(x, [y for y in scopes if y != x])]
    require(1 <= len(scopes) <= 32, "combined scope exceeds 32 paths")
    return scopes


def verification_task(plan):
    return Task(
        project_id=plan["project_id"],
        task="offline integration verification",
        allowed_paths=plan["allowed_paths"],
        run_tests=plan["run_tests"],
        run_build=plan["run_build"],
        scheme=plan.get("scheme"),
    )


async def current_base(project, base, changed):
    head = (await git(project.path, "rev-parse", "--verify", "HEAD^{commit}")).strip().decode()
    require(base == head, "base commit changed")
    # Unrelated tracked or untracked work stays untouched. Also protect ignored
    # files at new destinations. Never read their contents as verification input.
    local = await git(
        project.path,
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
        "--ignored=matching",
        "--",
        *changed,
    )
    require(not local, "local changes overlap the integration")


async def assemble(store, cfg, ids, repo, targets=None):
    require(1 <= len(ids) <= 12 and len(set(ids)) == len(ids), "expected 1 to 12 unique job IDs")
    jobs = [store.result(j) for j in ids]
    require(
        all(set(job.get("input_jobs", ())) <= set(ids) for job in jobs),
        "missing reviewed upstream patches",
    )
    if targets is not None:
        return await matrix(store, cfg, ids, jobs, repo, targets)
    pid = jobs[0]["project_id"]
    require(all(r["project_id"] == pid for r in jobs), "different projects")
    project = Project.load(store.root, pid)
    grant = project.grant_id(store.root, pid)
    require(
        project.allow_write and all(r.get("grant_id") == grant for r in jobs),
        "authorization changed or pre-0.5 job",
    )
    base = jobs[0]["base_commit"]
    require(base and all(r["base_commit"] == base for r in jobs), "different or missing bases")
    patches = []
    total = 0
    for job in jobs:
        patch = load_patch(store.root, job, project)
        total += len(patch)
        require(total <= LIMIT, "combined patches too large")
        patches.append(patch)
    conflicts, warnings = risks(jobs, patches)
    if conflicts:
        return {"ok": False, "conflicts": conflicts, "warnings": warnings}, None
    names = sorted(n for r in jobs for n in r["changed_files"])
    require(len(names) <= 100, "integration file change limit")
    plan = {
        "job_ids": ids,
        "project_id": pid,
        "grant_id": grant,
        "base_commit": base,
        "changed_files": names,
        "allowed_paths": common_scope(jobs),
        "patches": [r["diff_sha256"] for r in jobs],
        "warnings": warnings,
        "run_tests": all(r["run_tests"] for r in jobs),
        "run_build": all(r["run_build"] for r in jobs),
    }
    if project.apple and not project.apple.swiftpm and (plan["run_tests"] or plan["run_build"]):
        schemes = {r.get("scheme") or project.apple.scheme for r in jobs}
        require(len(schemes) == 1, "different Xcode schemes")
        if project.apple.scheme not in schemes:
            plan["scheme"] = schemes.pop()
    task = verification_task(plan)
    task.authorize(project, cfg)
    # The integration input is a pinned commit. No new worker or write grant.
    ws = Workspace(store.root, "preview", project, task.model_copy(update={"use_head": True}), cfg)
    await ws.prepare(allow_empty=True)
    require(ws.base == base, "base commit changed")
    await current_base(project, base, names)
    combined = await materialize(repo, ws, jobs, patches)
    plan["fingerprint"] = await asyncio.to_thread(fingerprint, repo)
    plan["diff_sha256"] = digest(combined)
    require(project.grant_id(store.root, pid) == grant, "authorization changed")
    await current_base(project, base, names)
    return {"ok": True, "conflicts": [], **plan}, combined


async def materialize(repo, ws, jobs, patches):
    await git(repo, "init", "--quiet", "--template=", "--initial-branch=integration")
    await ws.export(repo)
    await git(repo, "add", "-f", "-A", "--", ".")
    tree = start = (await git(repo, "write-tree")).strip().decode()
    for r, patch in zip(jobs, patches):
        tree = await apply_index(repo, r, patch, tree, ws)
    require(
        sum(x[1] for x in ws.files.values()) <= LIMIT and len(ws.files) <= 5000,
        "integrated snapshot too large",
    )
    combined = await git(
        repo,
        "diff",
        "--cached",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--binary",
        start,
        "--",
    )
    require(combined and len(combined) <= LIMIT, "invalid combined patch")
    safe_text(combined.decode())
    require(not await git(repo, "diff", "--name-only", "--"), "index materialization mismatch")
    # Create a plain, private source snapshot without Git administrative data.
    await asyncio.to_thread(shutil.rmtree, repo / ".git")
    return combined


async def matrix(store, cfg, ids, jobs, repo, targets):
    from .config import Target

    requested = [Target.model_validate(t) for t in targets]
    require(2 <= len(requested) <= 8, "select 2 to 8 verification targets")
    root = store.root
    base = jobs[0]["base_commit"]
    require(
        base and all(j["base_commit"] == base and j["run_tests"] for j in jobs),
        "same base and test permission required",
    )
    profiles = {t.project_id: Project.load(root, t.project_id) for t in requested}
    origin = jobs[0]["project_id"]
    require(all(j["project_id"] in profiles for j in jobs), "missing originating target")
    first = profiles[origin]
    require(
        first.verification_group
        and all(
            p.verification_group == first.verification_group
            and p.repository_key == first.repository_key
            and p.allow_tests
            for p in profiles.values()
        ),
        "separate verification groups, repositories or missing test grants",
    )
    grants = {pid: p.grant_id(root, pid) for pid, p in profiles.items()}
    patches = []
    for j in jobs:
        pid = j["project_id"]
        p = profiles[pid]
        require(p.allow_write and grants[pid] == j.get("grant_id"), "authorization changed")
        require(
            any(
                t.project_id == pid
                and (t.scheme or (p.apple and p.apple.scheme))
                == (j.get("scheme") or (p.apple and p.apple.scheme))
                for t in requested
            ),
            "missing originating scheme",
        )
        patches.append(load_patch(root, j, p))
    combined = b"".join(patches)
    names = sorted(n for j in jobs for n in j["changed_files"])
    require(len(names) <= 100 and len(combined) <= LIMIT, "combined patches too large")
    conflicts, warnings = risks(jobs, patches)
    if conflicts:
        return {"ok": False, "conflicts": conflicts, "warnings": warnings}, None
    outputs = []
    seen = set()
    await current_base(first, base, names)
    for index, t in enumerate(requested):
        pid = t.project_id
        p = profiles[pid]
        profile = p.apple.select(t.scheme) if p.apple else None
        scheme = profile.scheme if profile else t.scheme
        require((pid, scheme) not in seen, "duplicate target")
        seen.add((pid, scheme))
        chosen = []
        for j, patch in zip(jobs, patches):
            touched = j["changed_files"]
            require(
                not any(
                    within(canonical(n), [canonical(x) for x in p.build_only]) for n in touched
                ),
                "change overlaps local-only input",
            )
            allowed = [within(n, p.allowed_paths) for n in touched]
            if not any(allowed):
                continue
            require(all(allowed), "partial patch coverage, split the write task")
            load_patch(root, j, p)
            chosen.append((j, patch))
        require(chosen, "target has no covered changes")
        require(
            all(
                set(j.get("input_jobs", ())) <= {x["job_id"] for x, _ in chosen} for j, _ in chosen
            ),
            "missing upstream target inputs",
        )
        task = Task(
            project_id=pid,
            allowed_paths=p.allowed_paths,
            run_tests=True,
            task="verify locally",
            use_head=True,
            scheme=scheme,
        )
        task.authorize(p, cfg)
        ws = Workspace(root, "matrix", p, task, cfg)
        await ws.prepare(allow_empty=True)
        require(ws.base == base, "base commit changed")
        folder = private_dir(repo / f"target-{index}")
        if p.apple:
            from .preflight import preflight

            check = await preflight(root, cfg, pid, scheme, pinned=True)
            require(check["status"] == "test_candidate", "target preflight blocked")
        delta = await materialize(folder, ws, *zip(*chosen))
        outputs.append(
            {
                "project_id": pid,
                "scheme": scheme,
                "platform": profile.platform if profile else p.validator,
                "job_ids": [j["job_id"] for j, _ in chosen],
                "input_sha256": fingerprint(folder),
                "diff_sha256": digest(delta),
                "allowed_paths": p.allowed_paths,
                "build_only": p.build_only,
                "files": sorted(ws.files),
                "bundles": profile.bundles if profile else [],
            }
        )
    require({n for t in outputs for n in t["files"]} >= set(names), "uncovered files")
    await current_base(first, base, names)
    require(
        all(p.grant_id(root, k) == grants[k] for k, p in profiles.items()), "authorization changed"
    )
    return {
        "ok": True,
        "conflicts": [],
        "warnings": warnings,
        "project_id": origin,
        "job_ids": ids,
        "base_commit": base,
        "changed_files": names,
        "grant_id": grants,
        "targets": outputs,
        "fingerprint": fingerprint(repo),
        "diff_sha256": digest(combined),
        "run_tests": True,
        "run_build": False,
    }, combined
