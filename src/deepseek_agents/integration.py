"""GPT-only local integration, with immutable review receipts and bounded polling."""

import asyncio
import fcntl
import json
import os
import re
import shutil
import tempfile
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .audit import audit
from .config import Project, Task
from .patches import assemble, current_base, digest, verification_task
from .security import Denied, atomic, normal, private_bytes, private_dir, require, within
from .worktree import Workspace, fingerprint, validate_repo


def encode(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False).encode()


def receipt(plan, nonce):
    return digest(encode([nonce, plan]))


def public(plan):
    return {k: v for k, v in plan.items() if k not in ("grant_id", "fingerprint", "patches")}


def identity(path):
    stat = path.lstat()
    require(
        path.is_dir() and not path.is_symlink() and path.resolve() == path,
        "invalid integration workspace",
    )
    return [stat.st_dev, stat.st_ino]


class Integrations:
    def __init__(self, store, cfg):
        self.store = store
        self.cfg = cfg
        self.root = store.root
        self.area = private_dir(self.root / "integrations")
        self.running = {}

    def path(self, key, suffix=""):
        require(re.fullmatch("[a-f0-9]{64}", key), "invalid integration ID")
        return self.area / (key + suffix)

    @contextmanager
    def lock(self, key):
        require(self.path(key, ".json").is_file(), "unknown preview or integration")
        handle = os.open(self.path(key, ".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(handle)

    def read(self, key):
        record = self.path(key, ".json")
        require(record.is_file(), "unknown preview or integration")
        data = json.loads(private_bytes(record))
        require(receipt(data["plan"], data["nonce"]) == key, "preview identity mismatch")
        patch = self.path(key, ".patch")
        require(
            patch.is_file() and digest(private_bytes(patch)) == data["plan"]["diff_sha256"],
            "combined patch changed",
        )
        return data

    def save(self, key, data, state):
        data["status"] = state
        atomic(self.path(key, ".json"), encode(data))
        if state != "previewed":
            import time

            from .dashboard import CHECK, select

            summary = {
                "status": state,
                "checks": [select(x, CHECK) for x in data.get("checks", [])],
                "grant_id": data["plan"]["grant_id"],
                "project_id": data["plan"]["project_id"],
            }
            self.store.db.executemany(
                "INSERT OR REPLACE INTO integration_status VALUES(?,?,?,?)",
                [(j, key, time.time(), json.dumps(summary)) for j in data["plan"]["job_ids"]],
            )

    def result(self, key, data):
        return {
            **{k: v for k, v in public(data["plan"]).items() if k != "ok"},
            "integration_id": key,
            "status": data["status"],
            "workspace": str(self.path(key)) if data["status"] != "rolled_back" else None,
            "diff_ref": str(self.path(key, ".patch")),
            "checks": data.get("checks", []),
            "error": data.get("error"),
            "verified": data["status"] == "passed",
        }

    @contextmanager
    def scratch(self):
        with tempfile.TemporaryDirectory(dir=self.area, prefix="review-") as tmp:
            yield private_dir(Path(tmp) / "source")

    def check_billing(self, ids):
        require(1 <= len(ids) <= 12, "expected 1 to 12 job IDs")
        for job in ids:
            require(audit(self.store, job)["verified"], "unverified model or pending billing")

    async def inspect(self, ids, *, preview=False, targets=None):
        try:
            with self.scratch() as source:
                plan, patch = await assemble(self.store, self.cfg, ids, source, targets)
                if not plan["ok"] or not preview:
                    return public(plan)
                self.check_billing(ids)
                nonce = uuid.uuid4().hex
                key = receipt(plan, nonce)
                atomic(self.path(key, ".patch"), patch)
                self.save(key, {"plan": plan, "nonce": nonce}, "previewed")
                text = patch.decode()
                return {
                    **public(plan),
                    "preview_sha256": key,
                    "diff_ref": str(self.path(key, ".patch")),
                    "diff_preview": text[:12000],
                    "truncated": len(text) > 12000,
                }
        except (Denied, OSError, UnicodeError, TimeoutError) as exc:
            reason = str(exc) if isinstance(exc, Denied) else "could not verify patch inputs"
            return {
                "ok": False,
                "conflicts": [{"kind": "validation", "reason": reason}],
                "warnings": [],
            }

    async def unchanged(self, key, data):
        path = self.path(key)
        require(
            path.exists()
            and identity(path) == data["identity"]
            and await asyncio.to_thread(fingerprint, path) == data["plan"]["fingerprint"],
            "integration workspace changed; preserved for review",
        )

    async def apply(self, key):
        from .policy import read

        require(read(self.root) != "read-only", "read-only policy blocks integration")
        try:
            with self.lock(key):
                data = self.read(key)
                require(
                    data["status"] != "rolled_back", "already rolled back; request a fresh preview"
                )
                if data["status"] != "previewed":
                    if data["status"] == "passed":
                        await self.authorize(key, data)
                    else:
                        await self.unchanged(key, data)
                    return self.result(key, data)
                self.check_billing(data["plan"]["job_ids"])
                dest = self.path(key)
                require(not dest.exists() and not dest.is_symlink(), "destination already exists")
                with self.scratch() as source:
                    plan, patch = await assemble(
                        self.store,
                        self.cfg,
                        data["plan"]["job_ids"],
                        source,
                        [
                            {k: t[k] for k in ("project_id", "scheme")}
                            for t in data["plan"]["targets"]
                        ]
                        if "targets" in data["plan"]
                        else None,
                    )
                    require(
                        plan == data["plan"] and patch == private_bytes(self.path(key, ".patch")),
                        "reviewed inputs changed; preview again",
                    )
                    data["identity"] = identity(source)
                    source.rename(dest)
                    try:
                        self.save(key, data, "integrated")
                    except BaseException:
                        dest.rename(source)
                        raise
                return self.result(key, data)
        except BlockingIOError:
            raise Denied("integration is busy") from None

    async def authorize(self, key, data):
        plan = data["plan"]
        self.check_billing(plan["job_ids"])
        if "targets" in plan:
            for target in plan["targets"]:
                p, _t = self.target(plan, target)
                await validate_repo(p.path)
                await current_base(p, plan["base_commit"], plan["changed_files"])
            await self.unchanged(key, data)
            return
        pid = plan["project_id"]
        project = Project.load(self.root, pid)
        require(project.grant_id(self.root, pid) == plan["grant_id"], "authorization changed")
        require(not project.verification_group, "grouped verification requires explicit targets")
        task = verification_task(plan)
        task.authorize(project, self.cfg)
        require(task.run_tests or task.run_build, "no execution permission common to all jobs")
        require(project.allow_write, "write permission revoked")
        await validate_repo(project.path)
        await current_base(project, plan["base_commit"], plan["changed_files"])
        await self.unchanged(key, data)
        return project, task

    def target(self, plan, target):
        pid = target["project_id"]
        p = Project.load(self.root, pid)
        require(p.grant_id(self.root, pid) == plan["grant_id"][pid], "authorization changed")
        task = Task(
            project_id=pid,
            task="local verification",
            allowed_paths=p.allowed_paths,
            run_tests=True,
            scheme=target["scheme"],
        )
        task.authorize(p, self.cfg)
        return p, task

    async def snapshot(self, key, data, index=None):
        auth = await self.authorize(key, data)
        p, task = (
            auth if index is None else self.target(data["plan"], data["plan"]["targets"][index])
        )
        ws = Workspace(self.root, key, p, task, self.cfg)
        ws.base = data["plan"]["base_commit"]
        ws.integration_patch = data["plan"]["diff_sha256"]
        ws.path = self.path(key) if index is None else self.path(key) / f"target-{index}"
        for file in ws.path.rglob("*"):
            require(not file.is_symlink(), "linked integration entry")
            if file.is_file():
                name = normal(file.relative_to(ws.path).as_posix())
                st = file.lstat()
                require(
                    within(name, task.allowed_paths)
                    and st.st_nlink == 1
                    and st.st_size <= self.cfg.max_file_bytes,
                    "unexpected integration entry",
                )
                ws.files[name] = (None, st.st_size, False)
        return ws

    async def guarded(self, ws, plan, action):
        """Cancel the sandbox promptly if the user revokes the registration."""
        child = asyncio.create_task(action)
        try:
            while not child.done():
                grants = (
                    plan["grant_id"]
                    if "targets" in plan
                    else {ws.task.project_id: plan["grant_id"]}
                )
                for pid, grant in grants.items():
                    require(
                        Project.load(self.root, pid).grant_id(self.root, pid) == grant,
                        "authorization changed",
                    )
                await asyncio.wait([child], timeout=0.2)
            return await child
        finally:
            if not child.done():
                child.cancel()
            await asyncio.gather(child, return_exceptions=True)

    async def run(self, key, data, ui_review=None):
        from .apple import run_apple
        from .sandbox import run_tests

        state = "interrupted"
        try:
            async with asyncio.timeout(self.cfg.deadline):
                targets = data["plan"].get("targets")
                actions = (
                    [(i, "tests") for i in range(len(targets))]
                    if targets
                    else [(None, "build"), (None, "tests")]
                )
                for index, action in actions:
                    if not data["plan"]["run_" + action]:
                        continue
                    ws = await self.snapshot(key, data, index)
                    if ws.project.ui_deadline:
                        ws.ui_integration_review = ui_review
                    if ws.project.apple:
                        operation = run_apple(ws, tests=action == "tests", clean=True)
                    else:
                        require(action == "tests", "invalid Python action")
                        operation = run_tests(ws)
                    check = await self.guarded(ws, data["plan"], operation)
                    if targets:
                        target = targets[index]
                        check.update(
                            project_id=target["project_id"],
                            platform=target["platform"],
                            input_sha256=target["input_sha256"],
                        )
                        bundles = check.get("bundles", [])
                        if (
                            not check.get("tests_run")
                            or check.get("build_for_testing_only")
                            or [b["name"] for b in bundles] != target["bundles"]
                            or (
                                bundles
                                and sum(b["tests_run"] for b in bundles) != check["tests_run"]
                            )
                            or any(b["exit_code"] or not b["tests_run"] for b in bundles)
                        ):
                            check["exit_code"] = check["exit_code"] or 5
                    data["checks"].append({"action": action, **check})
                    self.save(key, data, "verifying")
                    if check["exit_code"] != 0 and not targets:
                        state = "failed"
                        return
                await self.authorize(key, data)
                require(data["checks"], "no checks ran")
                state = "failed" if any(x["exit_code"] for x in data["checks"]) else "passed"
        except asyncio.CancelledError:
            data["error"] = "verification cancelled or disconnected"
            raise
        except Exception as exc:  # noqa: BLE001
            data["error"] = str(exc) if isinstance(exc, Denied) else type(exc).__name__
            state = "failed"
        finally:
            self.save(key, data, state)

    async def verify(self, key, timeout=10, cancel=False, ui_review=None):
        from .policy import read

        require(cancel or read(self.root) != "read-only", "read-only policy blocks execution")
        # The verification task owns its flock even between MCP polls. Repeated
        # polls cannot start another compiler, including from a second process.
        data = self.read(key)
        require(data["status"] not in ("previewed", "rolled_back"), "integration not active")
        if cancel:
            require(key in self.running, "cancel via the connection running verification")
            self.running[key].cancel()
        elif data["status"] in ("integrated", "verifying") and key not in self.running:
            with ExitStack() as stack:
                try:
                    stack.enter_context(self.lock(key))
                except BlockingIOError:
                    pass
                else:
                    data = self.read(key)
                    if data["status"] == "integrated":
                        auth = await self.authorize(key, data)
                        if auth and auth[0].ui_deadline:
                            require(
                                ui_review == data["plan"]["diff_sha256"],
                                "L2 verification requires reviewed_ui_patch_sha256",
                            )
                        data["checks"] = []
                        self.save(key, data, "verifying")
                        job = asyncio.create_task(self.run(key, data, ui_review))
                        self.running[key] = job
                        ownership = stack.pop_all()

                        def finished(done):
                            self.running.pop(key, None)
                            ownership.close()

                        job.add_done_callback(finished)
                    elif data["status"] == "verifying":
                        data["error"] = "verification process exited; not replayed"
                        self.save(key, data, "interrupted")
        job = self.running.get(key)
        if job:
            await asyncio.wait([job], timeout=min(15, max(0, timeout)))
        data = self.read(key)
        if data["status"] == "passed":
            await self.authorize(key, data)
        require(data["status"] != "rolled_back", "integration not active")
        return self.result(key, data)

    async def rollback(self, key, acknowledge):
        try:
            with self.lock(key):
                data = self.read(key)
                require(
                    acknowledge == data["plan"]["diff_sha256"],
                    "review and acknowledge the combined patch SHA-256",
                )
                if data["status"] == "rolled_back":
                    return self.result(key, data)
                require(data["status"] != "previewed", "integration not active")
                await self.unchanged(key, data)
                path = self.path(key)
                # Move out of the public path before the last check. Never call
                # reset, clean or checkout on either the original or a DS job.
                stash = self.area / ("rollback-" + uuid.uuid4().hex)
                path.rename(stash)
                try:
                    require(
                        identity(stash) == data["identity"]
                        and fingerprint(stash) == data["plan"]["fingerprint"],
                        "workspace changed during rollback",
                    )
                    self.save(key, data, "rolled_back")
                except BaseException:
                    stash.rename(path)
                    raise
                shutil.rmtree(stash)
                return self.result(key, data)
        except BlockingIOError:
            raise Denied("integration is busy; finish or cancel verification first") from None

    async def close(self):
        jobs = list(self.running.values())
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
