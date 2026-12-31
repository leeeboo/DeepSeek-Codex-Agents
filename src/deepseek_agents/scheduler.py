import asyncio
import json

from .config import Project, Settings
from .integration import Integrations
from .parent import ParentChannel
from .patches import overlap
from .provider import Provider
from .recovery import Recovery, checkpoint, guard, restore, workspace_lock
from .runtime import run
from .security import Denied, explicit, require, safe_text
from .storage import ACTIVE_SQL, FINAL, READY, Store
from .workflow import Workflows, attach, model_consent
from .worktree import Workspace, canonical, cleanup


class Scheduler:
    def __init__(self, root, transport=None):
        self.root = root
        self.cfg = Settings.load(root)
        self.store = Store(root)
        self.recovery = Recovery(self)
        self.parent = ParentChannel(self.store, self.cfg)
        self.integrations = Integrations(self.store, self.cfg)
        self.workflows = Workflows(self)
        self.provider = Provider(root, self.store, self.cfg, transport)
        self.active = {}
        self.controllers = {}
        self.closing = False

    def refresh_provider(self):
        cfg = Settings.load(self.root)
        if not self.cfg.same_registry(cfg):
            require(not any(not job.done() for job in self.active.values()), "tasks still active")
            self.cfg = self.provider.cfg = self.workflows.cfg = cfg
            self.parent = ParentChannel(self.store, cfg)
            self.integrations = Integrations(self.store, cfg)

    async def submit(self, tasks, user_request, *, plan=None):
        from .policy import approve

        self.refresh_provider()
        pinned = self.cfg
        approval = await approve(
            self.root, self.cfg, tasks, user_request, plan.total_budget if plan else None
        )
        require(
            self.cfg is pinned and pinned.same_registry(Settings.load(self.root)),
            "provider changed during approval",
        )
        return self.spawn(tasks, user_request, plan=plan, approval=approval)

    def spawn(self, tasks, user_request, *, plan=None, approval=None):
        from .policy import enforce

        explicit(user_request)
        if approval is None:
            self.refresh_provider()
        require(1 <= len(tasks) <= 12, "expected 1 to 12 tasks")
        projects = [Project.load(self.root, t.project_id) for t in tasks]
        for task in tasks:
            model_consent(task.model or self.cfg.default_model, self.cfg, user_request, task.mode)
        enforce(self.root, tasks, approval)
        self.store.recover()
        with self.store.tx():
            self.capacity(tasks, projects)
            ids = [
                self.store.enqueue(t, t.model or self.cfg.default_model, p, self.cfg)
                for t, p in zip(tasks, projects)
            ]
            if plan:
                attach(self.store, plan, tasks, ids)
        for j, t, p in zip(ids, tasks, projects):
            self.start(j, t, p)
        return ids

    def start(self, j, t, p):
        job = asyncio.create_task(self.worker(j, t, p))
        self.active[j] = job

        def done(future):
            if self.active.get(j) is future:
                self.active.pop(j, None)

        job.add_done_callback(done)

    def capacity(self, tasks, projects):
        """Call only within the transaction that claims the write paths."""
        require(
            self.cfg.same_registry(Settings.load(self.root)), "provider changed before dispatch"
        )
        writes = []
        for t, p in zip(tasks, projects):
            t.authorize(p, self.cfg)
            require(
                self.cfg.profile.allowed(self.root, t.project_id, p),
                "authorize this project for the selected provider in DS Monitor",
            )
            if t.mode == "write":
                paths = [canonical(s) for s in t.write_paths or t.allowed_paths]
                for other, scope in writes:
                    if other == p.repository_key:
                        require(not overlap(paths, scope), "overlapping write scopes")
                writes.append((p.repository_key, paths))
        count = self.store.db.execute(f"SELECT count(*) FROM jobs WHERE {ACTIVE_SQL}").fetchone()[0]
        require(count + len(tasks) <= 64, "queue limit")
        if writes:
            # Hold the same SQLite write transaction through the last enqueue.
            for row in self.store.db.execute(f"SELECT project,data FROM jobs WHERE {ACTIVE_SQL}"):
                data = json.loads(row["data"])
                if data["mode"] != "write":
                    continue
                key = (
                    data.get("repository_key")
                    or Project.load(self.root, row["project"]).repository_key
                )
                scope = [canonical(x) for x in data.get("write_paths") or data["allowed_paths"]]
                for other, paths in writes:
                    if other == key:
                        require(
                            not overlap(paths, scope),
                            "overlapping write scopes with active job",
                        )

    async def execute(self, j, ws):
        s = self.store
        info = s.result(j)
        async with asyncio.timeout(info["remaining_seconds"]) as deadline:
            ws.deadline = deadline
            ws.last_remaining = info["remaining_seconds"]
            await ws.prepare(allow_empty=bool(getattr(ws.task, "receive_patches_from", None)))
            require(
                not info["base_commit"] or info["base_commit"] == ws.base, "base commit changed"
            )
            require(
                info["grant_id"] == ws.project.grant_id(self.root, ws.task.project_id),
                "authorization changed",
            )
            if ws.project.validator in ("xcuitest", "supervised-ui") and ws.task.run_tests:
                from .scenario import ready

                await ready(ws)
            s.update(j, base_commit=ws.base)
            if ws.task.mode == "write":
                if info.get("workspace"):
                    await restore(ws, info)
                else:
                    await ws.materialize()
                    await checkpoint(s, ws, 0)
            guard(s, j)
            if hasattr(ws.task, "node_id"):
                await self.workflows.inputs(ws)
            if ws.project.apple and (ws.task.run_build or ws.task.run_tests):
                from .apple_cache import BuildCache

                ws.build_cache = BuildCache()
            try:
                return await run(
                    s,
                    self.provider,
                    ws,
                    ws.task.model or self.cfg.default_model,
                    self.parent,
                    deadline,
                )
            finally:
                if getattr(ws, "build_cache", None):
                    ws.build_cache.close()

    def clock(self, ws, final=False):
        if not hasattr(ws, "deadline"):
            return
        when = ws.deadline.when()
        info = self.store.result(ws.job_id)
        if when is not None:
            ws.last_remaining = max(0, when - asyncio.get_running_loop().time())
        # Reserve the next interval before carrying on. On an abrupt exit
        # the most recent partial second remains consumed.
        left = max(0, ws.last_remaining - (0 if final else 1))
        update = {"remaining_seconds": round(left, 6)}
        if not final and info["status"] == "waiting_for_parent":
            item = self.parent.pending.get(ws.job_id)
            if item:
                update["parent_wait_seconds"] = round(
                    max(
                        info["parent_wait_seconds"],
                        self.cfg.parent_timeout
                        - max(0, item.expires - asyncio.get_running_loop().time()),
                    ),
                    6,
                )
        self.store.update(ws.job_id, **update)

    async def worker(self, j, t, p):
        s = self.store
        ws = Workspace(self.root, j, p, t, self.cfg)
        state = "failed"
        values = {}
        try:
            if hasattr(t, "node_id") and not await self.workflows.ready(j):
                return
            guard(s, j)
            while not s.claim(j, self.cfg.concurrency):
                guard(s, j)
                if s.row(j)["state"] != "queued" or self.closing:
                    return
                await asyncio.sleep(0.15)
                s.recover()
            require(Project.load(self.root, t.project_id) == p, "project authorization changed")
            child = asyncio.create_task(self.execute(j, ws))
            self.controllers[j] = child
            heartbeat = 0
            while not child.done():
                current = s.result(j)
                if (
                    self.closing
                    or current["status"] == "cancelling"
                    or (
                        current.get("interrupt_requested")
                        and current["status"] in ("waiting_for_parent", "resuming")
                    )
                ):
                    child.cancel()
                    break
                await asyncio.wait([child], timeout=0.15)
                now = asyncio.get_running_loop().time()
                if now >= heartbeat:
                    self.clock(ws)
                    heartbeat = now + 0.7
            values["summary"] = await child
            state = "succeeded"
        except asyncio.CancelledError:
            state = "cancelled" if s.row(j)["state"] == "cancelling" else "interrupted"
        except TimeoutError:
            values["errors"] = ["deadline exceeded"]
        # Contain failures at the worker boundary without persisting exception payloads.
        except Exception as exc:  # noqa: BLE001
            values["errors"] = [str(exc) if isinstance(exc, Denied) else type(exc).__name__]
        finally:
            self.clock(ws, final=True)
            self.controllers.pop(j, None)
            self.parent.notes.pop(j, None)
            if (
                ws.path
                and state != "interrupted"
                and not (s.result(j).get("resume_count") and not getattr(ws, "ready", False))
            ):
                values.update(workspace=str(ws.path), branch=ws.branch)
                try:
                    values.update(await ws.collect())
                except (ValueError, OSError, TimeoutError):
                    state = "failed"
                    values.setdefault("errors", []).append(
                        "could not save diff; inspect retained workspace"
                    )
            with s.tx():
                row = s.row(j)
                current = row["state"]
                if row["owner"] == s.owner and current not in FINAL:
                    if current == "cancelling":
                        state = "cancelled"
                    elif state == "succeeded" and s.result(j).get("interrupt_requested"):
                        state = "interrupted"
                        values.pop("summary", None)
                    if self.closing and current in (
                        "queued",
                        "waiting_for_dependencies",
                        "waiting_for_handoff",
                    ):
                        state = "interrupted"
                    if state == "interrupted":
                        values.update(interrupted_from=current, interrupt_requested=False)
                    s.update(j, state, accepting=False, **values)
                    s.log(j, state)
                if row["owner"] == s.owner:
                    s.db.execute("UPDATE messages SET body='' WHERE job=?", (j,))

    def send(self, j, message):
        require(0 < len(message) <= 3000, "invalid message length")
        return self.store.post(j, safe_text(message))

    async def cleanup(self, j, acknowledge):
        with workspace_lock(self.store, j):
            r = self.store.result(j)
            require(r["status"] in FINAL, "active job")
            if r.get("cleaned"):
                return "already cleaned"
            if r["mode"] == "write":
                require(
                    not r["errors"] or "could not save diff" not in str(r["errors"]),
                    "unsaved workspace",
                )
                await cleanup(self.root, Project.load(self.root, r["project_id"]), r, acknowledge)
            self.store.update(j, cleaned=True, finished_at=r["updated_at"])
            return "cleaned"

    async def wait(self, j, timeout):
        end = asyncio.get_running_loop().time() + min(15, max(0, timeout))
        while self.store.row(j)["state"] not in READY and asyncio.get_running_loop().time() < end:
            await asyncio.sleep(0.1)
        return self.parent.result(j)

    def status(self, j):
        r = self.parent.result(j)
        return {
            k: r[k]
            for k in (
                "job_id",
                "node_id",
                "role",
                "mode",
                "job_budget_cny",
                "workflow_id",
                "model",
                "provider_model",
                "provider_name",
                "provider_id",
                "depends_on",
                "input_jobs",
                "handoff_expires_at",
                "project_id",
                "status",
                "progress",
                "resume_count",
                "interrupt_requested",
                "remaining_seconds",
                "edit_count",
                "usage",
                "updated_at",
                "errors",
                "stage",
                "stage_update",
                "reports",
                "questions_asked",
                "questions_answered",
                "parent_wait_seconds",
                "pending_question",
                "parent_connection_required",
            )
            if k in r
        }

    async def wait_any(self, ids, timeout=10):
        require(1 <= len(ids) <= 12 and len(set(ids)) == len(ids), "expected 1 to 12 unique jobs")
        end = asyncio.get_running_loop().time() + min(15, max(0, timeout))
        self.store.recover()
        while True:
            states = [self.store.row(j)["state"] for j in ids]
            if any(state in READY for state in states) or asyncio.get_running_loop().time() >= end:
                jobs = [self.status(j) for j in ids]
                ready = [r for r in jobs if r["status"] in READY]
                return {
                    "ready": ready,
                    "pending": [r for r in jobs if r not in ready],
                    "timed_out": not ready,
                }
            await asyncio.sleep(0.1)

    async def close(self):
        self.closing = True
        await self.integrations.close()
        await asyncio.gather(*list(self.active.values()), return_exceptions=True)
        self.store.close()
