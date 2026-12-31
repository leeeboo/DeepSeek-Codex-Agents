"""Use real scoped Git patches, disposable indexes and independent sandbox checks."""

import asyncio
import hashlib
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from test_apple import NATIVE, synthetic
from test_apple import task as apple_task
from test_runtime import reply, service, task

from deepseek_agents import sandbox
from deepseek_agents.config import Project
from deepseek_agents.patches import risks
from deepseek_agents.security import Denied, atomic
from deepseek_agents.worktree import git


async def worker(body):
    prompt = body["messages"][1]["content"]
    module = prompt.split("Task ")[-1]
    old, new = {
        "alpha": ("a - b", "a + b"),
        "beta": ("a + b", "a * b"),
        "gamma": ("b - a", "a - b"),
    }[module]
    n = len(body["messages"])
    if n == 2:
        return reply("apply_patch", {"path": f"{module}/calc.py", "old_text": old, "new_text": new})
    if "Tests required True" in prompt and n == 4:
        return reply("run_tests")
    return reply()


async def batch(s, modules=("alpha", "beta", "gamma"), tests=False):
    ids = s.spawn(
        [
            task(
                task=name,
                mode="write",
                allowed_paths=[name],
                write_paths=[name + "/calc.py"],
                run_tests=tests,
            )
            for name in modules
        ],
        "委派 DS",
    )
    results = await asyncio.gather(*(s.wait(j, 15) for j in ids))
    assert all(r["status"] == "succeeded" for r in results), [
        (r["errors"], r["tests"]) for r in results
    ]
    return ids


async def integrated(manager, ids):
    checks = await manager.inspect(ids)
    assert checks["ok"] and not checks["conflicts"], checks
    pre = await manager.inspect(ids, preview=True)
    assert pre["ok"] and pre["diff_sha256"] == checks["diff_sha256"]
    key = pre["preview_sha256"]
    r = await manager.apply(key)
    assert r["status"] == "integrated" and r["integration_id"] == key and not r["verified"]
    assert await manager.apply(key) == r
    return r


@pytest.mark.docker
async def test_real_parallel_python_preview_verify_rollback(root):
    s = service(root, worker)
    m = s.integrations
    try:
        ids = await batch(s, tests=True)
        repo = Project.load(root, "demo").path
        original = await git(repo, "rev-parse", "HEAD")
        (repo / "sample.txt").write_text("user edit")
        await git(repo, "add", "sample.txt")
        (repo / "sample.txt").write_text("unstaged edit")
        (repo / "local").write_text("not tracked")
        before = await git(repo, "status", "--porcelain")
        usage = s.store.db.execute("SELECT count(*) FROM requests").fetchone()[0]
        r = await integrated(m, ids)
        key, path = r["integration_id"], Path(r["workspace"])
        assert not (path / "sample.txt").exists() and not (path / ".git").exists()
        assert (path / "alpha/calc.py").read_text().endswith("a + b\n")
        assert len(r["changed_files"]) == 3
        await git(repo, "apply", "--check", r["diff_ref"])
        verified = await m.verify(key)
        assert verified["status"] == "passed" and verified["checks"][0]["tests_run"] == 3
        assert await m.verify(key) == verified
        with pytest.raises(Denied, match="acknowledge"):
            await m.rollback(key, "wrong")
        rolled = await m.rollback(key, r["diff_sha256"])
        assert rolled["status"] == "rolled_back" and not path.exists()
        assert await m.rollback(key, r["diff_sha256"]) == rolled
        with pytest.raises(Denied):
            await m.apply(key)
        assert Path(r["diff_ref"]).exists()
        assert await git(repo, "status", "--porcelain") == before
        assert await git(repo, "rev-parse", "HEAD") == original
        assert (repo / "sample.txt").read_text() == "unstaged edit"
        assert (repo / "local").read_text() == "not tracked"
        for j in ids:
            assert Path(s.store.result(j)["workspace"]).exists()
            assert Path(s.store.result(j)["diff_ref"]).exists()
        assert s.store.db.execute("SELECT count(*) FROM requests").fetchone()[0] == usage
    finally:
        await s.close()


async def test_cross_connection_scope_reservations_and_same_file(root):
    a, b = service(root, worker), service(root, worker)
    try:
        atomic(root / "projects/alias.json", (root / "projects/demo.json").read_bytes())

        def write(pid, area):
            return task(task="alpha", mode="write", project_id=pid, write_paths=[area])

        first = a.spawn([write("demo", "alpha/calc.py")], "委派 DS")[0]
        for alias in ("alpha", "alpha/CALC.py", "alpha/calc.py/child"):
            with pytest.raises(Denied, match="overlapping"):
                b.spawn([task(), write("alias", alias)], "委派 DS")
        assert len(b.store.listing()) == 1
        assert (await a.wait(first, 5))["status"] == "succeeded"
        second = (await batch(b, ["alpha"]))[0]
        for preview in (False, True):
            result = await a.integrations.inspect([first, second], preview=preview)
            assert not result["ok"] and result["conflicts"][0]["kind"] == "same_file"
            assert "preview_sha256" not in result
        assert not list(a.integrations.area.iterdir())
    finally:
        await a.close()
        await b.close()


@pytest.mark.parametrize(
    "violation", ["tamper", "dirty", "regrant", "base", "preview", "link", "scope", "mode"]
)
async def test_fail_closed_after_review(root, violation):
    s = service(root, worker)
    try:
        repo = Project.load(root, "demo").path
        ids = await batch(s, ["alpha"])
        job = s.store.result(ids[0])
        saved = Path(job["diff_ref"])
        m = s.integrations
        pre = await m.inspect(ids, preview=True)
        assert pre["ok"], pre
        key = pre["preview_sha256"]
        if violation == "tamper":
            atomic(saved, saved.read_bytes() + b"\n")
        elif violation == "dirty":
            (repo / "alpha/calc.py").write_text("unsaved")
        elif violation == "regrant":
            p = root / "projects/demo.json"
            atomic(p, p.read_bytes())
        elif violation == "base":
            await git(
                repo,
                "-c",
                "user.name=Sample",
                "-c",
                "user.email=example@localhost",
                "commit",
                "--allow-empty",
                "-m",
                "update",
            )
        elif violation == "preview":
            atomic(Path(pre["diff_ref"]), b"changed")
        elif violation == "link":
            saved.unlink()
            saved.symlink_to(repo / "sample.txt")
        elif violation == "scope":
            s.store.update(ids[0], write_paths=["beta"])
        elif violation == "mode":
            patch = saved.read_bytes().replace(
                b"\nindex ", b"\nold mode 100644\nnew mode 100755\nindex "
            )
            atomic(saved, patch)
            s.store.update(ids[0], diff_sha256=hashlib.sha256(patch).hexdigest())
        with pytest.raises(Denied):
            await m.apply(key)
        assert not m.path(key).exists()
        if violation != "preview":
            assert not (await m.inspect(ids))["ok"]
    finally:
        await s.close()


@pytest.mark.parametrize("kind", ["edit", "ignored", "symlink", "external"])
async def test_never_discard_local_work(root, kind):
    s = service(root, worker)
    try:
        r = await integrated(s.integrations, await batch(s, ["alpha"]))
        key, path = r["integration_id"], Path(r["workspace"])
        with pytest.raises(Denied, match="execution permission"):
            await s.integrations.verify(key)
        if kind == "edit":
            (path / "alpha/calc.py").write_text("other")
        if kind == "ignored":
            (path / ".hidden").touch()
        if kind == "symlink":
            (path / "link").symlink_to(root)
        if kind == "external":
            path.rename(path.with_suffix(".old"))
            path.symlink_to(Project.load(root, "demo").path)
        with pytest.raises(Denied):
            await s.integrations.rollback(key, r["diff_sha256"])
        assert path.exists()
    finally:
        await s.close()


def test_swift_and_xcode_risk_boundaries():
    def record(name):
        return {"job_id": name, "changed_files": [name], "write_paths": [name]}

    blocked, warnings = risks(
        [record("Sources/Kit/A.swift"), record("Sources/Kit/B.swift")], [b"+public func sum()", b""]
    )
    assert not blocked and {x["kind"] for x in warnings} == {
        "shared_swift_module",
        "swift_public_api_review",
    }
    for name in (
        "A.xcodeproj/project.pbxproj",
        "Package.swift",
        "App/Build.xcconfig",
        "App/Example.xcscheme",
    ):
        assert risks([record(name)], [b""])[0][0]["kind"] == "build_metadata"
    for alias in ("Sources/Kit/é.swift", "Sources/Kit/e\u0301.SWIFT/child"):
        assert risks([record(alias), record("sources/kit/e\u0301.swift")], [b"", b""])[0]


async def test_verify_disjoint_single_successes_can_fail_as_group(root, monkeypatch):
    launched, release = asyncio.Event(), asyncio.Event()
    attempts = []

    async def runner(ws):
        if len(ws.task.allowed_paths) == 1:
            return {"exit_code": 0, "tests_run": 1}
        attempts.append(ws.job_id)
        launched.set()
        await release.wait()
        return {"exit_code": 1, "tests_run": 2}

    monkeypatch.setattr(sandbox, "run_tests", runner)
    s, b = service(root, worker), service(root, worker)
    try:
        r = await integrated(s.integrations, await batch(s, ["alpha", "beta"], tests=True))
        key = r["integration_id"]
        assert (await s.integrations.verify(key, 0))["status"] == "verifying"
        await asyncio.wait_for(launched.wait(), 5)
        assert (await b.integrations.verify(key, 0))["status"] == "verifying"
        with pytest.raises(Denied, match="busy"):
            await b.integrations.rollback(key, r["diff_sha256"])
        release.set()
        result = await s.integrations.verify(key)
        assert result["status"] == "failed" and not result["verified"] and len(attempts) == 1
        assert await b.integrations.verify(key) == result
    finally:
        release.set()
        await s.close()
        await b.close()


@pytest.mark.apple
@NATIVE
@pytest.mark.parametrize("kind", ["swift", "mac", "ios"])
async def test_real_native_multi_agent_clean_integration(root, kind):
    # The model is replaced. Both workers must independently pass native tests
    # on this green base, then pass a new unfiltered run together.
    p = await synthetic(root, kind)
    a = ("Sources/" if kind == "swift" else "") + "MathKit/Math.swift"
    b = ("Tests/" if kind == "swift" else "") + "MathKitTests/MathTests.swift"
    wrong, right, func, expected = {
        "swift": ("a - b", "a + b", "sumPair", 7),
        "mac": ("b - a", "a - b", "subtract", 1),
        "ios": ("a + b", "a * b", "multiply", 12),
    }[kind]
    source = p.path / a
    source.write_text(source.read_text().replace(wrong, right))
    await git(p.path, "add", a)
    await git(
        p.path,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=example@localhost",
        "commit",
        "-m",
        "修正基线",
    )

    async def post(body):
        if len(body["messages"]) == 2:
            if f"Write scope ['{a}']" in body["messages"][1]["content"]:
                path, old, new = a, right, "(" + right + ")"
            else:
                path, old, new = (
                    b,
                    "func testZero()",
                    f"func testExtra() {{ XCTAssertEqual({func}(4, 3), {expected}) }}\n    func testZero()",
                )
            return reply("apply_patch", {"path": path, "old_text": old, "new_text": new})
        return reply("run_tests") if len(body["messages"]) == 4 else reply()

    s = service(root, post)
    try:
        ids = s.spawn(
            [
                apple_task(kind, p, mode="write", run_tests=True, write_paths=[name])
                for name in (a, b)
            ],
            "委派 DS",
        )
        remaining = ids[:]
        async with asyncio.timeout(240):
            while remaining:
                r = await s.wait_any(remaining, 10)
                for done in r["ready"]:
                    assert done["status"] == "succeeded", s.store.result(done["job_id"])["tests"]
                    remaining.remove(done["job_id"])
            r = await integrated(s.integrations, ids)
            key = r["integration_id"]
            response = await s.integrations.verify(key, 0)
            while response["status"] == "verifying":
                response = await s.integrations.verify(key, 10)
            assert response["verified"] and len(response["checks"]) == 1, response
            check = response["checks"][0]
            assert (
                check["build_mode"] == "clean"
                and check["tests_run"] == 3
                and check["exit_code"] == 0
            )
            assert await git(p.path, "status", "--porcelain") == b""
            assert "testExtra" not in (p.path / b).read_text()
            await s.integrations.rollback(key, r["diff_sha256"])
            print(kind, "2 workers", check["tests_run"], check["elapsed_seconds"])
    finally:
        await s.close()


async def test_stdio_integration_end_to_end(root):
    s = service(root, worker)
    try:
        ids = await batch(s, ["alpha", "gamma"])
    finally:
        await s.close()
    params = StdioServerParameters(
        command=sys.executable,
        args=["-I", "-m", "deepseek_agents.server"],
        env={"DS_AGENTS_HOME": str(root)},
        cwd="/",
    )
    async with stdio_client(params) as (r, w), ClientSession(r, w) as client:
        await client.initialize()

        async def call(tool, **args):
            out = await client.call_tool(tool, args)
            assert not out.isError
            return out.structuredContent

        assert len((await call("wait_any", job_ids=ids))["ready"]) == 2
        assert (await call("check_conflicts", job_ids=ids))["ok"]
        pre = await call("preview_integration", job_ids=ids)
        key = pre["preview_sha256"]
        assert (await call("integrate_patches", preview_sha256=key))["status"] == "integrated"
        # Neither job had permission to execute tests.
        assert (await client.call_tool("verify_integration", {"integration_id": key})).isError
        assert (
            await call(
                "rollback_integration",
                integration_id=key,
                acknowledge_diff_sha256=pre["diff_sha256"],
            )
        )["status"] == "rolled_back"
        assert (await client.call_tool("integrate_patches", {"preview_sha256": "../x"})).isError


async def test_no_auto_delegation_or_legacy_approval(root):
    s = service(root, worker)
    try:
        with pytest.raises(Denied):
            s.spawn([task(mode="write")], "不要委派 DS")
        ids = await batch(s, ["alpha"])
        s.store.update(ids[0], grant_id=None)
        for group in [ids, ids * 2, [], ["unknown"]]:
            r = await s.integrations.inspect(group)
            assert not r["ok"] and r["conflicts"]
        assert not list(s.integrations.area.iterdir())
    finally:
        await s.close()


@pytest.mark.parametrize("action", ["revoke", "cancel", "close"])
async def test_stop_live_verification(root, monkeypatch, action):
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def runner(ws):
        if len(ws.task.allowed_paths) == 1:
            return {"exit_code": 0, "tests_run": 1}
        started.set()
        try:
            await asyncio.sleep(20)
        finally:
            stopped.set()

    monkeypatch.setattr(sandbox, "run_tests", runner)
    s = service(root, worker)
    try:
        m = s.integrations
        r = await integrated(m, await batch(s, ["alpha", "beta"], tests=True))
        key = r["integration_id"]
        await m.verify(key, 0)
        await asyncio.wait_for(started.wait(), 4)
        if action == "revoke":
            (root / "projects/demo.json").unlink()
        if action == "cancel":
            await m.verify(key, cancel=True)
        if action == "close":
            await m.close()
        await asyncio.wait_for(stopped.wait(), 3)
        result = await m.verify(key, 2)
        assert result["status"] in {"interrupted", "failed"} and not result["verified"]
        assert (await m.rollback(key, r["diff_sha256"]))["status"] == "rolled_back"
    finally:
        await s.close()


async def test_new_file_does_not_grant_other_paths(root):
    async def post(body):
        return (
            reply("apply_patch", {"path": "alpha/new.py", "old_text": "", "new_text": "x=1\n"})
            if len(body["messages"]) == 2
            else reply()
        )

    s = service(root, post)
    try:
        j = s.spawn([task(allowed_paths=["alpha/new.py"], mode="write")], "委派 DS")[0]
        assert (await s.wait(j, 5))["status"] == "succeeded"
        r = await integrated(s.integrations, [j])
        source = Path(r["workspace"])
        assert [f.relative_to(source).as_posix() for f in source.rglob("*") if f.is_file()] == [
            "alpha/new.py"
        ]
        assert (source / "alpha/new.py").read_text() == "x=1\n"
    finally:
        await s.close()


@pytest.mark.docker
async def test_python_all_skipped_cannot_pass(root):
    async def post(body):
        if len(body["messages"]) == 2:
            return reply(
                "apply_patch",
                {
                    "path": "alpha/test_calc.py",
                    "old_text": "class ArithmeticTest",
                    "new_text": "@unittest.skip('skip')\nclass ArithmeticTest",
                },
            )
        return reply("run_tests") if len(body["messages"]) == 4 else reply()

    s = service(root, post)
    try:
        j = s.spawn([task(mode="write", run_tests=True)], "委派 DS")[0]
        result = await s.wait(j, 12)
        assert result["status"] == "failed" and result["tests"][0]["exit_code"] == 5
        assert not (await s.integrations.inspect([j]))["ok"]
    finally:
        await s.close()


@pytest.mark.docker
async def test_actual_negative_interaction_in_isolated_container(root):
    """Both modules pass alone. Together the new compatibility check fails."""

    async def post(body):
        request = body["messages"][1]["content"]
        if "Task alpha" in request and len(body["messages"]) == 4:
            return reply(
                "apply_patch",
                {
                    "path": "alpha/test_compat.py",
                    "old_text": "",
                    "new_text": "import unittest, importlib.util\nclass Check(unittest.TestCase):\n    def test_solo(self):\n        self.assertIsNone(importlib.util.find_spec('beta'))\n",
                },
            )
        if "Task alpha" in request and len(body["messages"]) == 6:
            return reply("run_tests")
        return await worker(body)

    s = service(root, post)
    try:
        ids = s.spawn(
            [
                task(task=x, allowed_paths=[x], mode="write", run_tests=True)
                for x in ["alpha", "beta"]
            ],
            "委派 DS",
        )
        for j in ids:
            assert (await s.wait(j, 12))["status"] == "succeeded"
        r = await integrated(s.integrations, ids)
        result = await s.integrations.verify(r["integration_id"])
        assert result["status"] == "failed" and not result["verified"]
        check = result["checks"][0]
        assert (
            check["tests_run"] == 3 and check["exit_code"] == 1 and "test_solo" in check["output"]
        )
        await s.integrations.rollback(r["integration_id"], r["diff_sha256"])
    finally:
        await s.close()


async def test_pending_receipt_blocks_integration_even_after_preview(root):
    s = service(root, worker)
    try:
        ids = await batch(s, ("alpha",))
        preview = await s.integrations.inspect(ids, preview=True)
        key = preview["preview_sha256"]
        s.store.db.execute("UPDATE requests SET reserved=0.01 WHERE job=?", (ids[0],))
        blocked = await s.integrations.inspect(ids, preview=True)
        assert not blocked["ok"] and "pending billing" in blocked["conflicts"][0]["reason"]
        with pytest.raises(Denied, match="pending billing"):
            await s.integrations.apply(key)
        assert not s.integrations.path(key).exists()
    finally:
        await s.close()
