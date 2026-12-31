"""Keep the first immutable reproduction as the reference for both repair rounds."""

import json
from pathlib import Path

from .evidence import review
from .patches import digest
from .security import atomic, checked, private_bytes, require, within
from .worktree import git

STOP = "repeated failure or repair limit"


def failed_steps(test):
    # Older runs did not record step numbers. Treat unknown steps conservatively.
    return {case: test.get("failed_steps", {}).get(case) for case in test["failed_cases"]}


def targets(history):
    return list(dict.fromkeys(case for t in history for case in t["failed_cases"]))


def compare(history):
    """Return the new regressions, plus whether another attempt is forbidden."""
    if not history or not history[-1]["exit_code"]:
        return [], False
    failures = [failed_steps(t) for t in history if t["exit_code"]]
    if len(failures) < 2:
        return [], False
    first, current = failures[0], failures[-1]
    repeated = any(
        name in old and (step is None or old[name] is None or old[name] == step)
        for old in failures[:-1]
        for name, step in current.items()
    )
    worse = [
        name
        for name, step in current.items()
        if name not in first
        or (step is not None and first[name] is not None and step < first[name])
    ]
    return worse, repeated or len(failures) >= 3


async def discard(ws, test, checkpoint):
    """Restore only exact, tracked, private worktree edits. Never reset a repository."""
    require(
        ws.task.mode == "write" and ws.path == ws.root / "worktrees" / ws.job_id,
        "unsafe repair workspace",
    )
    require(
        ws.path.resolve() == ws.path and ws.changed and not ws.inputs.keys() & ws.changed,
        "invalid repair inputs",
    )
    record = await ws.collect()
    receipt = review(ws.root, test["run_id"])
    require(
        receipt["job"] == ws.job_id
        and receipt["base_commit"] == ws.base
        and receipt["receipt_sha256"] == test["receipt_sha256"]
        and receipt["patch_sha256"] == record.get("diff_sha256") == checkpoint.get("diff_sha256")
        and record["workspace_fingerprint"] == checkpoint["workspace_fingerprint"]
        and record.get("changed_files"),
        "unverified regression candidate",
    )
    patch = private_bytes(Path(record["diff_ref"]))
    require(digest(patch) == receipt["patch_sha256"], "candidate patch changed")
    files = {name: await ws.read(name) for name in sorted(ws.files)}
    require(
        digest(json.dumps(files, sort_keys=True).encode()) == test["source_sha256"],
        "candidate source changed",
    )
    restore = []
    for name in record["changed_files"]:
        require(
            name in ws.changed and within(name, ws.task.allowed_paths), "unexpected candidate file"
        )
        path = checked(ws.path, name, ws.task.write_paths)
        before = await git(ws.repo, "cat-file", "blob", ws.base + ":" + name)
        require(
            path.is_file()
            and path.lstat().st_nlink == 1
            and path.read_bytes() == files[name].encode(),
            "candidate file changed",
        )
        restore.append((name, path, before))
    atomic(ws.root / "evidence" / test["run_id"] / "rejected.patch", patch)
    for name, path, before in restore:
        require(path.read_bytes() == files[name].encode(), "concurrent candidate edit")
        executable = ws.files[name][2]
        atomic(path, before, 0o700 if executable else 0o600)
        ws.files[name] = (None, len(before), executable)
    require(not (await ws.collect())["changed_files"], "rollback verification failed")
    ws.changed.clear()


def validate(root, job, project):
    """Re-check every local receipt before accepting a candidate for integration."""
    history = job["tests"]
    require(
        len(history) >= 3 and history[0]["phase"] == "full" and history[0]["exit_code"] == 1,
        "missing scenario reproduction",
    )
    final = history[-1]
    require(
        final["phase"] == "full"
        and not final["exit_code"]
        and not final["failed_cases"]
        and final["tests_run"] == history[0]["tests_run"] > 0,
        "missing full regression",
    )
    for idx, t in enumerate(history):
        item = review(root, t["run_id"])
        require(
            item["receipt_sha256"] == t["receipt_sha256"]
            and item["job"] == job["job_id"]
            and item["base_commit"] == job["base_commit"]
            and item["project_id"] == job["project_id"]
            and item["result"]["scenario_sha256"] == project.scenario_sha256
            and item["result"]["isolation_probe"]
            and all(t.get(k) == v for k, v in item["result"].items()),
            "scenario evidence mismatch",
        )
        if project.validator == "supervised-ui":
            require(
                item["image"].startswith("l2-xcode-v1:")
                and t.get("execution_level") == "L2"
                and t["cleanup"]
                and t["supervised"]
                and not t["vm_isolated"],
                "unreviewed UI results",
            )
        if project.validator == "xcuitest":
            from .tart import checked_pin

            require(item["image"] == "tart:" + checked_pin(root), "different VM baseline")
        if t.get("rolled_back"):
            rejected = root / "evidence" / t["run_id"] / "rejected.patch"
            require(
                rejected.is_file() and digest(private_bytes(rejected)) == item["patch_sha256"],
                "missing rejected candidate",
            )
        if idx == 0:
            require(not item["patch_sha256"], "modified scenario baseline")
            expected = {case["id"] for case in item["cases"]}
        else:
            require(not compare(history[:idx])[1], "repair limit exceeded")
        cases = {case["id"] for case in item["cases"]}
        require(
            cases == (expected if t["phase"] == "full" else set(targets(history[:idx]))),
            "scenario coverage changed",
        )
        if idx >= len(history) - 2:
            require(
                not t["exit_code"]
                and item["patch_sha256"] == job["diff_sha256"]
                and t["source_sha256"] == final["source_sha256"],
                "final candidate changed",
            )
    require(
        any(
            t["phase"] == "focused"
            and t["source_sha256"] == final["source_sha256"]
            and not t["exit_code"]
            for t in history
        ),
        "focused verification missing",
    )
