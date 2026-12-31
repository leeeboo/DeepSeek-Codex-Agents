import asyncio
import json
from pathlib import Path

import httpx
import pytest
from test_runtime import reply, service

from deepseek_agents.scheduler import Scheduler
from deepseek_agents.security import Denied, atomic
from deepseek_agents.storage import Store
from deepseek_agents.workflow import Node, Plan

PRO = "deepseek-v4-pro"
FLASH = "deepseek-flash"
QUOTE = "委派 DS，Flash 编程，Pro 只读审核"


def node(name, *deps, inputs=(), scope="alpha", write=False, **kw):
    return Node(
        node_id=name,
        depends_on=list(deps),
        receive_patches_from=list(inputs),
        task=name,
        project_id="demo",
        allowed_paths=[scope],
        mode="write" if write else "read",
        role="coder" if write else "reviewer",
        **kw,
    )


def plan(*tasks, cap=0.4, **kw):
    return Plan(tasks=list(tasks), total_budget=cap, **kw)


def dual(root, fn):
    async def transport(req):
        if req.method == "GET":
            return httpx.Response(200, json={"data": [{"id": x} for x in [FLASH, PRO]]})
        data = json.loads(req.content)
        response = await fn(data)
        if response.status_code == 200:
            return httpx.Response(
                200,
                json={
                    "model": data["model"],
                    **{k: v for k, v in response.json().items() if k != "model"},
                },
            )
        return response

    return Scheduler(root, httpx.MockTransport(transport))


@pytest.mark.parametrize(
    "bad",
    [
        [node("a"), node("a")],
        [node("a", "a")],
        [node("a", "b"), node("b", "c"), node("c", "a")],
        [node("a", "missing")],
        [node("a"), node("b", "a", "a")],
        [node("a"), node("b", "a", inputs=["a"])],
        [node("a", write=True), node("b", inputs=["a"])],
        [node("a", write=True), node("b", write=True)],
        [
            node("a", write=True),
            node("b", "a", write=True, scope="beta", inputs=["a"]),
            node("c", "b", inputs=["b"]),
        ],
    ],
)
async def test_validate_before_dispatch(root, bad):
    s = Scheduler(root)
    try:
        with pytest.raises(Denied):
            s.workflows.spawn(plan(*bad), QUOTE)
        assert not s.store.listing()
        assert not s.store.db.execute("SELECT * FROM workflows").fetchall()
    finally:
        await s.close()


async def test_explicit_models_only(root):
    s = Scheduler(root)
    try:
        for p, q in [
            (plan(node("a")), "请翻译委派 DS"),
            (plan(node("a", model=PRO)), QUOTE),
            (plan(node("a"), allowed_models=[FLASH, PRO]), "委派 DS"),
            (
                plan(
                    node("a"),
                    allowed_models=[PRO],
                    model_routes=[{"role": "reviewer", "model": FLASH}],
                ),
                QUOTE,
            ),
            (
                plan(
                    node("a", model=PRO),
                    allowed_models=[PRO, FLASH],
                    model_routes=[{"role": "reviewer", "model": FLASH}],
                ),
                QUOTE,
            ),
            (plan(node("a"), cap=1), QUOTE),
            (plan(node("a"), allowed_models=["unknown"]), QUOTE),
        ]:
            with pytest.raises(Denied):
                s.workflows.spawn(p, q)
        assert not s.store.listing()
    finally:
        await s.close()


async def test_success_edges_no_output_transfer_and_fan_in(root):
    started = set()
    stop = asyncio.Event()
    both = asyncio.Event()

    async def post(body):
        name = body["messages"][1]["content"].split("Task ")[-1]
        started.add(name)
        if name in ("a", "b"):
            if len(started) == 2:
                both.set()
            await stop.wait()
            return reply(text="PRIVATE_UPSTREAM")
        assert "PRIVATE_UPSTREAM" not in json.dumps(body)
        return reply()

    s = service(root, post)
    try:
        run = s.workflows.spawn(plan(node("review", "a", "b"), node("a"), node("b")), "委派 DS")
        nodes = run["nodes"]
        await asyncio.wait_for(both.wait(), 4)
        assert s.status(nodes["review"])["status"] == "waiting_for_dependencies"
        assert s.store.result(nodes["review"])["usage"]["requests"] == 0
        assert started == {"a", "b"}
        stop.set()
        r = await s.wait(nodes["review"], 6)
        assert r["status"] == "succeeded" and r["started_at"] >= max(
            s.store.result(nodes[x])["updated_at"] for x in ["a", "b"]
        )
        assert s.workflows.status(run["workflow_id"])["budget"]["requests"] == 3
    finally:
        stop.set()
        await s.close()


async def test_failure_skips_only_dependents(root):
    async def post(body):
        if body["messages"][1]["content"].endswith("Task a"):
            return httpx.Response(401)
        return reply()

    s = service(root, post)
    try:
        run = s.workflows.spawn(plan(node("a"), node("b", "a"), node("c", "b"), node("d")), QUOTE)
        r = await asyncio.gather(*(s.wait(j, 5) for j in run["nodes"].values()))
        assert [x["status"] for x in r] == ["failed", "skipped", "skipped", "succeeded"]
        assert [x["usage"]["requests"] for x in r] == [1, 0, 0, 1]
        assert s.workflows.status(run["workflow_id"])["status"] == "failed"
    finally:
        await s.close()


def repair(folder="alpha"):
    old, new = ("a - b", "a + b") if folder == "alpha" else ("a + b", "a * b")
    return reply("apply_patch", {"path": folder + "/calc.py", "old_text": old, "new_text": new})


async def test_gpt_reviewed_overlay_role_routing_and_permissions(root):
    models = []

    async def post(body):
        models.append(body["model"])
        if body["model"] == FLASH:
            return repair() if len(models) == 1 else reply(text="not forwarded")
        assert "not forwarded" not in str(body)
        assert "apply_patch" not in [x["function"]["name"] for x in body["tools"]]
        if len(body["messages"]) == 2:
            return reply("read_file", {"path": "alpha/calc.py"})
        assert "a + b" in body["messages"][-1]["content"]
        return reply()

    a, b = dual(root, post), dual(root, post)
    try:
        p = plan(
            node("a", write=True),
            node("review", "a", scope="alpha/calc.py", inputs=["a"]),
            allowed_models=[FLASH, PRO],
            model_routes=[{"role": "coder", "model": FLASH}, {"role": "reviewer", "model": PRO}],
        )
        run = a.workflows.spawn(p, QUOTE)
        j, k = run["nodes"].values()
        r = await a.wait(k, 5)
        assert r["status"] == "waiting_for_handoff" and not r["usage"]["requests"]
        assert (await a.wait_any([k], 0))["ready"][0]["input_jobs"] == [j]
        assert models == [FLASH] * 2
        key = (await a.integrations.inspect([j], preview=True))["preview_sha256"]
        with pytest.raises(Denied):
            b.workflows.share(k, key)
        with pytest.raises(Denied):
            a.workflows.share(k, "0" * 64)
        a.workflows.share(k, key)
        with pytest.raises(Denied):
            a.workflows.share(k, key)
        result = await a.wait(k, 5)
        assert result["status"] == "succeeded" and not result["changed_files"]
        assert models == [FLASH, FLASH, PRO, PRO]
        assert "a - b" in (Path(a.store.root).parent / "git/alpha/calc.py").read_text()
        assert b.workflows.status(run["workflow_id"])["budget"]["estimated_cny"] == pytest.approx(
            0.0001202 * 2 + 0.0004515 * 2
        )
    finally:
        await a.close()
        await b.close()


@pytest.mark.parametrize("bad", ["scope", "revoke", "timeout", "patch", "head", "cancel"])
async def test_no_unreviewed_egress(root, bad):
    async def post(body):
        return repair() if len(body["messages"]) == 2 else reply()

    s = service(root, post)
    try:
        if bad == "timeout":
            s.cfg.parent_timeout = 1
        r = s.workflows.spawn(
            plan(
                node("a", write=True),
                node("b", "a", inputs=["a"], scope="beta" if bad == "scope" else "alpha"),
            ),
            QUOTE,
        )
        j, k = r["nodes"].values()
        assert (await s.wait(k, 5))["status"] == "waiting_for_handoff"
        key = (await s.integrations.inspect([j], preview=True))["preview_sha256"]
        if bad == "revoke":
            path = root / "projects/demo.json"
            atomic(path, path.read_bytes())
        elif bad == "timeout":
            await asyncio.sleep(1.2)
        elif bad == "cancel":
            s.store.cancel(k)
        elif bad == "patch":
            atomic(Path(s.store.result(j)["diff_ref"]), b"changed")
        elif bad == "head":
            from deepseek_agents.worktree import git

            await git(
                root.parent / "git",
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@localhost",
                "commit",
                "--allow-empty",
                "-m",
                "update",
            )
        if bad in ("patch", "head"):
            s.workflows.share(k, key)
            assert (await s.wait(k, 5))["status"] == "failed"
        else:
            with pytest.raises(Denied):
                s.workflows.share(k, key)
        assert not s.store.result(k)["usage"]["requests"]
    finally:
        await s.close()


async def test_cancellation_across_clients(root):
    event = asyncio.Event()

    async def post(_):
        event.set()
        await asyncio.sleep(30)

    a, b = service(root, post), service(root, post)
    try:
        w = a.workflows.spawn(plan(node("a"), node("b", "a")), QUOTE)
        await asyncio.wait_for(event.wait(), 4)
        b.workflows.cancel(w["workflow_id"])
        for j in w["nodes"].values():
            assert (await a.wait(j, 4))["status"] == "cancelled"
        r = b.workflows.status(w["workflow_id"])
        assert (
            r["budget"]["reserved_cny"] > 0
            and r["budget"]["requests"] == 1
            and r["status"] == "cancelled"
        )
    finally:
        await a.close()
        await b.close()


async def test_shared_atomic_reservation_and_settlement(root):
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def post(_):
        calls.append(1)
        started.set()
        await release.wait()
        return reply()

    s = service(root, post)
    other = Store(root)
    try:
        r = s.workflows.spawn(plan(node("a"), node("b"), cap=0.036), QUOTE)
        await asyncio.wait_for(started.wait(), 4)
        await asyncio.sleep(0.2)
        assert calls == [1]
        use = other.workflow_usage(r["workflow_id"])
        assert 0 < use["reserved_cny"] <= 0.036
        release.set()
        for j in r["nodes"].values():
            assert (await s.wait(j, 4))["status"] == "succeeded"
        use = other.workflow_usage(r["workflow_id"])
        assert use["requests"] == 2 and use["remaining_cny"] == pytest.approx(0.036 - 2 * 0.0001202)
        assert use["reserved_cny"] == 0
    finally:
        release.set()
        await s.close()
        other.close()


async def test_budget_floor_and_ambiguous_billing(root):
    async def post(_):
        raise httpx.ReadTimeout("simulated")

    s = service(root, post)
    try:
        tiny = s.workflows.spawn(plan(node("tiny"), cap=0.001), QUOTE)
        r = await s.wait(tiny["nodes"]["tiny"], 5)
        assert r["errors"] == ["shared workflow cost limit"] and r["usage"]["requests"] == 0
        group = s.workflows.spawn(plan(node("a"), node("b"), cap=0.036), QUOTE)
        states = await asyncio.gather(*(s.wait(j, 5) for j in group["nodes"].values()))
        assert [x["status"] for x in states] == ["failed", "failed"]
        usage = s.store.workflow_usage(group["workflow_id"])
        assert usage["requests"] == 1 and 0 < usage["reserved_cny"] <= 0.036
    finally:
        await s.close()


async def test_role_mode_and_ambiguous_model_quote(root):
    s = Scheduler(root)
    try:
        p = plan(
            node("a", write=True),
            allowed_models=[PRO],
            model_routes=[{"role": "coder", "model": PRO, "mode": "read"}],
        )
        with pytest.raises(Denied, match="mode mismatch"):
            s.workflows.spawn(p, QUOTE)
        with pytest.raises(Denied, match="read-only model authorization"):
            s.workflows.spawn(plan(node("a", write=True, model=PRO), allowed_models=[PRO]), QUOTE)
        with pytest.raises(Denied, match="model authorization"):
            s.workflows.spawn(
                plan(node("a", model=PRO), allowed_models=[PRO]), "委派 DS，在 ChatGPT Pro 里执行"
            )
        assert not s.store.listing()
    finally:
        await s.close()


async def test_writer_receives_readonly_patch_and_exports_own_delta_only(root):
    async def post(body):
        part = body["messages"][1]["content"].split("Task ")[-1]
        n = len(body["messages"])
        if part == "a":
            return repair() if n == 2 else reply()
        if n == 2:
            return reply("read_file", {"path": "alpha/calc.py"})
        if n == 4:
            assert "a + b" in body["messages"][-1]["content"]
            return repair("beta")
        return reply()

    s = service(root, post)
    try:
        writer = node(
            "b", "a", inputs=["a"], scope="beta", write=True, write_paths=["beta/calc.py"]
        )
        writer.allowed_paths = ["alpha", "beta"]
        a, b = s.workflows.spawn(plan(node("a", write=True), writer), QUOTE)["nodes"].values()
        assert (await s.wait(b, 5))["status"] == "waiting_for_handoff"
        pre = await s.integrations.inspect([a], preview=True)
        s.workflows.share(b, pre["preview_sha256"])
        result = await s.wait(b, 5)
        assert result["status"] == "succeeded" and result["changed_files"] == ["beta/calc.py"]
        assert not (await s.integrations.inspect([b]))["ok"]
        assert (await s.integrations.inspect([a, b]))["ok"]
    finally:
        await s.close()
