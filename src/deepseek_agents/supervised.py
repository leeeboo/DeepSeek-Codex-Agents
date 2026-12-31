"""L2 review protocol. The worker can request a check but cannot authorize one."""

import hashlib
import json
import re
import sys
from pathlib import Path

from .hosted import Plan, inputs
from .security import normal, require, safe_text, within
from .worktree import canonical, git

LEVEL = "supervised-ui"
RUNNER = "l2-xcode-v1"
GENERATOR = Path("/opt/homebrew/bin/xcodegen")
ROOTS = {"App", "UITests"}
EXT = {".swift", ".h", ".m", ".mm", ".cpp", ".c"}
# A conservative lint for the editable layer, not a substitute for human/GPT review.
RISK = re.compile(
    r"\b(?:Process|NSTask|FileManager|URLSession|URLRequest|NSWorkspace|NSAppleScript|"
    r"CGEvent|AXUIElement\w*|SecItem\w*|UserDefaults|NSPasteboard|UIPasteboard|"
    r"system|exec\w*|posix_spawn\w*|dlopen|dlsym|fopen|getenv|socket|connect|"
    r"unsafeBitCast|Darwin|Glibc|Network|Security|IOKit|_silgen_name)\b|"
    r"#(?:externalMacro|sourceLocation)|@_|\b(?:https?|file)://"
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


async def load(repo, commit, raw, paths, local):
    plan = Plan.model_validate_json(safe_text(raw.decode()))
    require(
        plan.project == "Cards.xcodeproj"
        and paths == ["Shared"]
        and set(local) == ROOTS
        and len(local) == 2
        and within(plan.entry, paths),
        "L2 requires Shared, local App and UITests, and the generated Cards.xcodeproj",
    )
    for case in plan.cases:
        expected = "Desk" if case.destination == "macos" else "Mobile"
        require(
            case.scheme == expected and case.test.startswith(expected + "UITests/"),
            "only the generated UI targets are allowed",
        )
    tree = await git(repo, "ls-tree", "-rlz", commit, "--", "App", "UITests", "Shared")
    names = set()
    total = 0
    for row in tree.split(b"\0"):
        if not row:
            continue
        meta, name = row.split(b"\t", 1)
        mode, kind, _, size = meta.split()
        name = normal(name.decode())
        require(
            mode == b"100644"
            and kind == b"blob"
            and Path(name).suffix in EXT
            and all(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", part) for part in name.split("/"))
            and canonical(name) not in names
            and int(size) <= 131072
            and (not name.startswith("Shared/") or name.endswith(".swift")),
            "unsafe L2 source entry",
        )
        names.add(canonical(name))
        total += int(size)
    require(
        len(names) <= 256
        and total <= 1024**2
        and all(any(n.startswith(k + "/") for n in names) for k in ("app", "shared", "uitests")),
        "missing or excessive L2 inputs",
    )
    return plan, sha(raw + b"\0" + tree)


def lint(files):
    for n, txt in files.items():
        require(
            Path(n).suffix in EXT and Path(n).name.casefold() != "package.swift",
            "metadata cannot be executed",
        )
        if n.startswith("Shared/"):
            require(
                not RISK.search(txt)
                and all(
                    i in {"Swift", "Foundation", "SwiftUI", "Combine", "AppKit", "UIKit"}
                    for i in re.findall(r"\bimport\s+(\w+)", txt)
                ),
                "L2 source requires a separate security review",
            )


def ready(ws):
    require(
        sys.platform == "darwin"
        and GENERATOR.is_file()
        and Path("/Applications/Xcode.app/Contents/Developer/usr/bin/xcodebuild").is_file(),
        "L2 needs Xcode and XcodeGen",
    )
    if ws.task.mode == "write":
        require(all(n in ws.files for n in ws.task.write_paths), "existing Swift files only")


async def snapshot(ws, plan, files):
    data = await inputs(ws, files)
    lint(data)
    grant = ws.project.grant_id(ws.root, ws.task.project_id)
    binding = {
        "job": ws.job_id,
        "commit": ws.base,
        "grant": grant,
        "plan": plan.model_dump(),
        "sources": {n: sha(t.encode()) for n, t in data.items()},
    }
    return data, sha(json.dumps(binding, sort_keys=True).encode())


async def request(ws, parent, deadline, history):
    from .scenario import ready as inspect

    plan = await inspect(ws)
    shared = {n: await ws.read(n) for n in sorted(ws.files)}
    data, key = await snapshot(ws, plan, shared)
    require(key != getattr(ws, "revision_key", None), "unchanged candidate after review")
    ws.ui_review = {"review_sha256": key, "files": data, "plan": plan.model_dump()}
    try:
        prompt = {
            "kind": "ui_review",
            "question": "Review the pinned L2 inputs before authorizing this test request.",
            "review_sha256": key,
            "destinations": sorted({c.destination for c in plan.cases}),
            "previous_runs": [r["run_id"] for r in history],
            "scope": "focused then full" if history else "full",
            "can_revise": bool(
                history
                and history[-1]["exit_code"]
                and ws.changed
                and not getattr(ws, "revision_key", None)
            ),
        }
        answer = json.loads(await parent.ask(ws, prompt, deadline))
        if prompt["can_revise"] and answer["answer"] == "revise-ui " + key:
            ws.revision_key = key
            return False
        require(answer["answer"] == "approve-ui " + key, "L2 execution declined")
        ws.ui_approved = key
        return True
    finally:
        ws.ui_review = None


def inspect_review(parent, job_id, question_id):
    item = parent.pending.get(job_id)
    require(
        item
        and item.question_id == question_id
        and not item.reply.done()
        and item.prompt["kind"] == "ui_review",
        "no matching L2 review",
    )
    parent.authorized(item.ws)
    detail = item.ws.ui_review
    require(detail and detail["review_sha256"] == item.prompt["review_sha256"], "stale L2 review")
    item.ws.ui_seen = detail["review_sha256"]
    return detail


async def execute(ws, plan, tests, files, folder, grant):
    from .local_xcode import run

    data, key = await snapshot(ws, plan, files)
    if getattr(ws, "integration_patch", None):
        require(
            getattr(ws, "ui_integration_review", None) == ws.integration_patch,
            "L2 integration requires exact reviewed patch",
        )
    else:
        require(getattr(ws, "ui_approved", None) == key, "missing or stale GPT approval")
    require(ws.project.grant_id(ws.root, ws.task.project_id) == grant, "L2 grant changed")
    rows = await run(ws, plan, tests, data, folder, grant)
    return rows, RUNNER + ":" + key
