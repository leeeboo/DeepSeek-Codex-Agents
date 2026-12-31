"""Scoped DAG scheduling. Edges grant ordering, never data or authority."""

import asyncio
import json
import re
import time
import uuid
from graphlib import CycleError, TopologicalSorter
from typing import Literal

from pydantic import Field

from .config import Id, Money, Project, Strict, Task
from .patches import assemble
from .security import Denied, checked, explicit, require, safe_text, within
from .storage import FINAL


class Node(Task):
    node_id: Id
    depends_on: list[Id] = Field(default_factory=list, max_length=11)
    receive_patches_from: list[Id] = Field(default_factory=list, max_length=11)


class Route(Strict):
    role: Id
    model: str = Field(min_length=1, max_length=160)
    mode: Literal["read", "write"] | None = None


class Plan(Strict):
    tasks: list[Node] = Field(min_length=1, max_length=12)
    total_budget: Money
    allowed_models: list[str] = Field(default_factory=list, max_length=8)
    model_routes: list[Route] = Field(default_factory=list, max_length=12)

    def resolve(self, cfg, quote):
        explicit(quote)
        require(self.total_budget <= cfg.day_cny, "workflow budget exceeds daily cap")
        allowed = self.allowed_models or [cfg.default_model]
        require(
            len(allowed) == len(set(allowed)) and set(allowed) <= cfg.prices.keys(),
            "duplicate or unpriced workflow model",
        )
        for model in allowed:
            model_consent(model, cfg, quote)
        routes = {x.role: x.model for x in self.model_routes}
        modes = {x.role: x.mode for x in self.model_routes if x.mode is not None}
        require(
            len(routes) == len(self.model_routes)
            and set(routes.values()) <= set(allowed)
            and set(routes) <= {x.role for x in self.tasks},
            "invalid or unused role mapping",
        )
        nodes = {n.node_id: n for n in self.tasks}
        require(len(nodes) == len(self.tasks), "duplicate node ID")
        resolved = []
        for node in self.tasks:
            require(node.mode == modes.get(node.role, node.mode), "workflow role mode mismatch")
            deps = node.depends_on
            sources = node.receive_patches_from
            require(not node.snapshot_id or not sources, "selected snapshot cannot receive patches")
            require(
                len(set(deps)) == len(deps) and set(deps) <= nodes.keys(),
                "unknown or duplicate dependency",
            )
            require(
                len(set(sources)) == len(sources) and set(sources) <= set(deps),
                "inputs must be direct dependencies",
            )
            for name in sources:
                parent = nodes[name]
                require(
                    parent.project_id == node.project_id and parent.mode == "write",
                    "patch inputs require same-project writers",
                )
                require(
                    set(parent.receive_patches_from) <= set(sources),
                    "include transitive patch inputs",
                )
            model = node.model or routes.get(node.role, cfg.default_model)
            require(
                model in allowed and model == routes.get(node.role, model),
                "model outside workflow policy or role",
            )
            resolved.append(node.model_copy(update={"model": model}))
        try:
            tuple(TopologicalSorter({n.node_id: n.depends_on for n in self.tasks}).static_order())
        except CycleError:
            raise Denied("cyclic workflow") from None
        return resolved


def model_consent(model, cfg, quote, mode=None):
    """Non-default routing also needs a matching model name in the delegation."""
    label = {"deepseek-flash": "flash", "deepseek-v4-pro": "pro"}.get(model, model)
    quote = re.sub(r"(?:ChatGPT|GPT|MacBook|iPhone)\s+Pro\b", "", quote, flags=re.IGNORECASE)
    if mode == "write":
        require(
            not re.search(
                r"(?<![a-z0-9])"
                + re.escape(label)
                + r"(?![a-z0-9])\s*(?:仅限?|只做|负责|做|用于)?\s*(?:只读|read[- ]?only)",
                quote,
                re.IGNORECASE,
            ),
            "read-only model authorization",
        )
    if model == cfg.default_model:
        return
    require(
        re.search(r"(?<![a-z0-9])" + re.escape(label) + r"(?![a-z0-9])", quote, re.IGNORECASE),
        "quote explicit user model authorization",
    )


def attach(store, plan, tasks, ids):
    wid = uuid.uuid4().hex
    names = {t.node_id: j for t, j in zip(tasks, ids)}
    store.db.execute(
        "INSERT INTO workflows VALUES(?,?,?)", (wid, plan.total_budget, json.dumps(names))
    )
    for t, j in zip(tasks, ids):
        deps = [names[name] for name in t.depends_on]
        sources = [names[name] for name in t.receive_patches_from]
        store.db.execute("INSERT INTO workflow_jobs VALUES(?,?)", (wid, j))
        store.update(
            j,
            "waiting_for_dependencies" if deps else "queued",
            workflow_id=wid,
            node_id=t.node_id,
            depends_on=t.depends_on,
            dependency_jobs=deps,
            input_jobs=sources,
            input_nodes=t.receive_patches_from,
            job_budget_cny=t.budget or store.result(j).get("job_budget_cny"),
        )
    return wid


class Workflows:
    def __init__(self, scheduler):
        self.scheduler = scheduler
        self.s = scheduler.store
        self.cfg = scheduler.cfg
        self.deadlines = {}

    def spawn(self, plan, quote):
        self.scheduler.refresh_provider()
        tasks = plan.resolve(self.cfg, quote)
        ids = self.scheduler.spawn(tasks, quote, plan=plan)
        return self.status(self.s.result(ids[0])["workflow_id"])

    def status(self, wid):
        self.s.recover()
        names = self.s.members(wid)
        jobs = [self.scheduler.status(j) for j in names.values()]
        states = {j["status"] for j in jobs}
        if states <= set(FINAL):
            state = (
                "succeeded"
                if states == {"succeeded"}
                else next(
                    x for x in ("failed", "interrupted", "cancelled", "skipped") if x in states
                )
            )
        else:
            state = "running"
        return {
            "workflow_id": wid,
            "status": state,
            "nodes": names,
            "jobs": jobs,
            "budget": self.s.workflow_usage(wid),
        }

    def cancel(self, wid):
        with self.s.tx():
            for j in self.s.members(wid).values():
                self.s.cancel_locked(j)
        return self.status(wid)

    def update_ready(self, j):
        with self.s.tx():
            row = self.s.row(j)
            data = json.loads(row["data"])
            if row["state"] != "waiting_for_dependencies":
                return
            parents = [self.s.row(k) for k in data["dependency_jobs"]]
            if any(p["state"] in ("failed", "cancelled", "skipped") for p in parents):
                self.s.update(j, "skipped", accepting=False, errors=["dependency did not succeed"])
                self.s.log(j, "skipped")
            elif any(p["state"] == "interrupted" for p in parents):
                self.s.update(
                    j,
                    "interrupted",
                    accepting=False,
                    interrupted_from="waiting_for_dependencies",
                    errors=["dependency interrupted; explicit resume required"],
                )
                self.s.log(j, "interrupted")
            elif all(p["state"] == "succeeded" for p in parents):
                if data["input_jobs"]:
                    self.deadlines[j] = asyncio.get_running_loop().time() + self.cfg.parent_timeout
                    self.s.update(
                        j,
                        "waiting_for_handoff",
                        handoff_expires_at=time.time() + self.cfg.parent_timeout,
                    )
                    self.s.log(j, "waiting for handoff")
                else:
                    self.s.update(j, "queued")
                    self.s.log(j, "dependencies satisfied")

    async def ready(self, j):
        try:
            while not self.scheduler.closing:
                row = self.s.row(j)
                if row["owner"] != self.s.owner:
                    return False
                state = row["state"]
                if self.s.result(j).get("interrupt_requested"):
                    raise asyncio.CancelledError
                if state == "waiting_for_dependencies":
                    self.update_ready(j)
                elif state == "waiting_for_handoff":
                    require(
                        asyncio.get_running_loop().time() < self.deadlines[j], "handoff timeout"
                    )
                else:
                    return state == "queued"
                await asyncio.sleep(0.1)
            return False
        finally:
            self.deadlines.pop(j, None)

    def share(self, j, preview):
        # Only the original GPT connection can release a reviewed input.
        with self.s.tx():
            row = self.s.row(j)
            require(
                row["state"] == "waiting_for_handoff"
                and row["owner"] == self.s.owner
                and j in self.deadlines
                and asyncio.get_running_loop().time() < self.deadlines[j],
                "not awaiting handoff on this connection",
            )
            d = json.loads(row["data"])
            plan = self.scheduler.integrations.read(preview)
            require(plan["status"] != "rolled_back", "rolled back preview")
            info = plan["plan"]
            require("targets" not in info, "local verification only")
            p = Project.load(self.s.root, row["project"])
            require(
                info["project_id"] == row["project"]
                and info["grant_id"] == d["grant_id"] == p.grant_id(self.s.root, row["project"])
                and set(info["job_ids"]) == set(d["input_jobs"]),
                "wrong handoff inputs or authorization",
            )
            require(
                all(within(x, d["allowed_paths"]) for x in info["changed_files"]),
                "handoff outside recipient scope",
            )
            self.s.update(j, "queued", handoff_sha256=preview)
            self.s.log(j, "handoff approved")
        return self.scheduler.status(j)

    async def inputs(self, ws):
        record = self.s.result(ws.job_id)
        require(
            record["grant_id"] == ws.project.grant_id(self.s.root, ws.task.project_id),
            "workflow authorization changed",
        )
        for job in record["dependency_jobs"]:
            upstream = self.s.result(job)
            if upstream["project_id"] == ws.task.project_id:
                require(upstream["base_commit"] == ws.base, "dependency base changed")
        if not record["input_jobs"]:
            return
        m = self.scheduler.integrations
        preview = record["handoff_sha256"]
        expected = m.read(preview)["plan"]
        with m.scratch() as path:
            plan, _ = await assemble(self.s, self.cfg, expected["job_ids"], path)
            require(
                plan == expected and ws.base == plan.get("base_commit"), "reviewed input changed"
            )
            for name in plan["changed_files"]:
                f = checked(path, name, ws.task.allowed_paths)
                require(
                    f.is_file() and f.stat().st_size <= ws.cfg.max_file_bytes,
                    "invalid handoff file",
                )
                ws.inputs[name] = safe_text(f.read_bytes().decode("utf-8"))
                ws.files[name] = (None, f.stat().st_size, False)
            require(
                len(ws.files) <= 5000 and sum(f[1] for f in ws.files.values()) <= 16 * 1024**2,
                "combined input too large",
            )
        self.s.log(ws.job_id, "reviewed files loaded")
