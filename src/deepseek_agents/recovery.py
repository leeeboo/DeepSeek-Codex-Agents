"""Explicit, same-ID continuation. Never journal prompts or replay a tool call."""

import asyncio
import fcntl
import hashlib
import json
import os
import re
import time
from contextlib import contextmanager

from .config import Project, Settings, Task
from .parent import short_text
from .security import Denied, checked, explicit, require, within
from .storage import today
from .workflow import Node, model_consent
from .worktree import Workspace, canonical, fingerprint, git, verify_workspace


def policy_hash(cfg):
    return hashlib.sha256(
        cfg.model_dump_json(
            warnings=False, exclude={"model_aliases"} if not cfg.model_aliases else None
        ).encode()
        + (b"" if cfg.profile.official else cfg.profile.account.encode())
    ).hexdigest()


@contextmanager
def workspace_lock(store, job):
    store.row(job)
    require(re.fullmatch("[0-9a-f]{32}", job), "invalid job ID")
    with (store.lockdir / ("cleanup-" + job)).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Denied("workspace is busy") from None
        yield


def guard(store, j):
    row = store.row(j)
    if row["state"] == "cancelling" or json.loads(row["data"]).get("interrupt_requested"):
        raise asyncio.CancelledError


async def checkpoint(store, ws, edits):
    """Persist only after an atomic file edit and a verified Git diff."""
    if ws.task.mode != "write":
        return
    record = await ws.collect()
    require("workspace_fingerprint" in record, "no workspace checkpoint")
    if not record["changed_files"]:
        record.update(diff_ref=None, diff_sha256=None)
    store.update(ws.job_id, edit_count=edits, **record)


async def restore(ws, record):
    require(record.get("workspace_fingerprint"), "missing workspace checkpoint")
    expected = ws.root / "worktrees" / ws.job_id
    require(
        expected.resolve() == expected
        and expected.is_dir()
        and await asyncio.to_thread(fingerprint, expected) == record["workspace_fingerprint"],
        "retained workspace changed",
    )
    path, _, base, _ = await verify_workspace(ws.root, ws.project, record)
    require(base == ws.base, "workspace base changed")
    require(
        await asyncio.to_thread(fingerprint, path) == record["workspace_fingerprint"],
        "workspace changed during verification",
    )
    tracked = (await git(path, "ls-files", "-z")).split(b"\0")[:-1]
    ws.tracked = {canonical(os.fsdecode(n)) for n in tracked}
    ws.changed = set(record["changed_files"])
    for name in list(ws.files):
        if not checked(path, name, ws.task.allowed_paths).exists():
            del ws.files[name]  # withheld binary and sensitive files were never exported
    for name in ws.changed:
        require(within(name, record["write_paths"]), "change outside the original write grant")
        entry = checked(path, name, ws.task.allowed_paths)
        require(
            entry.is_file() and entry.stat().st_size <= ws.cfg.max_file_bytes,
            "invalid recovered file",
        )
        ws.files[name] = (None, entry.stat().st_size, bool(entry.stat().st_mode & 0o111))
    ws.path = path
    ws.branch = record["branch"]
    for name in ws.changed:
        await ws.read(name)
    ws.ready = True


def task_from(record, goal):
    fields = (
        "project_id",
        "role",
        "mode",
        "model",
        "allowed_paths",
        "run_build",
        "run_tests",
        "test_filter",
        "scheme",
        "use_head",
    )
    values = {k: record[k] for k in fields}
    values.update(
        snapshot_id=record.get("snapshot_id"),
        task=goal,
        write_paths=record["write_paths"] or None,
        budget=record["job_budget_cny"],
    )
    if record.get("workflow_id"):
        return Node(
            **values,
            node_id=record["node_id"],
            depends_on=record["depends_on"],
            receive_patches_from=record.get("input_nodes", []),
        )
    return Task(**values)


class Recovery:
    def __init__(self, scheduler):
        self.scheduler = scheduler
        self.store = scheduler.store

    async def preview(self, j, goal="inspect only"):
        s = self.store
        s.recover()
        self.scheduler.refresh_provider()
        cfg = self.scheduler.cfg
        r = s.result(j)
        require(
            r["status"] == "interrupted" and not r.get("cleaned"),
            "not an interrupted, retained job",
        )
        require(r.get("resume_version") == 1, "no v0.8 checkpoint; review retained outputs locally")
        require(
            r["policy_id"] == policy_hash(cfg) == policy_hash(Settings.load(s.root)),
            "execution policy changed",
        )
        require(
            r["remaining_seconds"] > 0 and r["progress"] < cfg.max_rounds,
            "original time or round allowance exhausted",
        )
        require(r["resume_count"] < 8, "resume limit reached")
        t = task_from(r, goal)
        p = Project.load(s.root, t.project_id)
        t.authorize(p, cfg)
        require(r["grant_id"] == p.grant_id(s.root, t.project_id), "authorization changed")
        if p.scenario:
            from .regression import compare

            regressions, stop = compare(r["tests"])
            require(
                not stop and (not regressions or r["tests"][-1].get("rolled_back")),
                "repair limit or incomplete rollback",
            )
        if r.get("workflow_id"):
            nodes = s.members(r["workflow_id"])
            require(
                nodes[t.node_id] == j and [nodes[n] for n in t.depends_on] == r["dependency_jobs"],
                "workflow membership changed",
            )
            require(
                all(s.row(k)["state"] == "succeeded" for k in r["dependency_jobs"]),
                "resume upstream dependencies first",
            )
        ws = Workspace(s.root, j, p, t, cfg)
        await ws.prepare(allow_empty=bool(r.get("input_jobs")))
        require(not r["base_commit"] or r["base_commit"] == ws.base, "base commit changed")
        for dep in r.get("dependency_jobs", []):
            ancestor = s.result(dep)
            if ancestor["project_id"] == t.project_id:
                require(ancestor["base_commit"] == ws.base, "dependency base changed")
        if r["mode"] == "write":
            if r.get("workspace"):
                await restore(ws, r)
            else:
                path = s.root / "worktrees" / j
                require(
                    not r["progress"] and not path.exists() and not path.is_symlink(),
                    "incomplete workspace checkpoint",
                )
        usage = r["usage"]
        require(
            usage["estimated_cny"] + usage["reserved_cny"] < t.budget,
            "original job budget exhausted",
        )
        require(
            usage["input_tokens"] < cfg.input_tokens and usage["output_tokens"] < cfg.output_tokens,
            "token limit exhausted",
        )
        if r.get("workflow_id"):
            require(
                s.workflow_usage(r["workflow_id"])["remaining_cny"] > 0,
                "shared workflow budget exhausted",
            )
        day_used = s.db.execute(
            "SELECT coalesce(sum(reserved+cost),0) FROM requests WHERE day=?", (today(),)
        ).fetchone()[0]
        require(day_used < cfg.day_cny, "daily budget exhausted")
        if t.run_tests or t.run_build:
            require(
                len(r["tests"]) + len(r["builds"]) + int(t.run_tests) + int(t.run_build) <= 8,
                "insufficient checks remaining",
            )
        # Snapshot ID binds the current attempt, base, evidence, and any ambiguous charges.
        token = hashlib.sha256(json.dumps([r, ws.base], sort_keys=True).encode()).hexdigest()
        summary = {
            k: r[k]
            for k in (
                "job_id",
                "project_id",
                "mode",
                "model",
                "role",
                "allowed_paths",
                "write_paths",
                "job_budget_cny",
                "progress",
                "usage",
                "run_tests",
                "run_build",
                "remaining_seconds",
                "changed_files",
                "resume_count",
                "edit_count",
                "interrupted_from",
                "workflow_id",
                "node_id",
                "scheme",
                "diff_sha256",
            )
            if k in r
        }
        if r.get("workflow_id"):
            summary["workflow_budget"] = s.workflow_usage(r["workflow_id"])
        return (
            {
                **summary,
                "checkpoint_id": token,
                "base_commit": ws.base,
                "requires_reserved_ack": bool(usage["reserved_cny"]),
                "remaining_rounds": cfg.max_rounds - r["progress"],
                "daily_remaining_cny": round(cfg.day_cny - day_used, 9),
                "new_handoff_required": bool(r.get("input_jobs")),
                "fresh_checks_required": bool(t.run_tests or t.run_build),
            },
            t,
            p,
            r,
        )

    async def inspect(self, j):
        try:
            with workspace_lock(self.store, j):
                info, *_ = await self.preview(j)
                return {"eligible": True, **info}
        except (OSError, ValueError, KeyError, TimeoutError) as exc:
            return {
                "job_id": j,
                "eligible": False,
                "reason": str(exc)
                if isinstance(exc, Denied)
                else "checkpoint or repository unavailable",
            }

    async def resume(self, j, quote, checkpoint_id, continuation, acknowledge_reserved_cny=None):
        explicit(quote)
        require(
            re.search(r"恢复|继续|续跑|接续|resume\b|continue\b", quote, re.IGNORECASE),
            "quote the user's explicit DS resume request",
        )
        goal = short_text(continuation, 2000)
        s = self.store
        with workspace_lock(s, j):
            info, t, p, r = await self.preview(j, goal)
            model_consent(t.model, self.scheduler.cfg, quote, t.mode)
            require(info["checkpoint_id"] == checkpoint_id, "stale recovery preview")
            held = r["usage"]["reserved_cny"]
            require(
                not held
                or (
                    type(acknowledge_reserved_cny) in (int, float)
                    and acknowledge_reserved_cny == held
                ),
                "acknowledge unresolved reserved CNY before continuing",
            )
            require(
                j not in self.scheduler.active or self.scheduler.active[j].done(),
                "worker is still exiting",
            )
            from .policy import approve, enforce

            approval = await approve(s.root, self.scheduler.cfg, [t], quote, resume=True)
            enforce(s.root, [t], approval)
            with s.tx():
                require(s.result(j) == r, "job changed during recovery")
                require(p.grant_id(s.root, t.project_id) == r["grant_id"], "authorization changed")
                require(policy_hash(self.scheduler.cfg) == r["policy_id"], "provider changed")
                self.scheduler.capacity([t], [p])
                require(
                    all(s.row(k)["state"] == "succeeded" for k in r.get("dependency_jobs", [])),
                    "dependency state changed",
                )
                state = "waiting_for_dependencies" if r.get("input_jobs") else "queued"
                s.db.execute("UPDATE jobs SET owner=? WHERE id=?", (s.owner, j))
                s.update(
                    j,
                    state,
                    base_commit=info["base_commit"],
                    resume_count=r["resume_count"] + 1,
                    interrupt_requested=False,
                    errors=[],
                    accepting=True,
                    handoff_sha256=None,
                    handoff_expires_at=None,
                    last_resumed_at=time.time(),
                )
                s.log(j, "recovery approved")
            self.scheduler.start(j, t, p)
            return self.scheduler.status(j)
