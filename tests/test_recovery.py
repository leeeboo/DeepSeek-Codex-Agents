"""Resume the same job with a new connection. Only the model is simulated."""

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest
from test_parent import QUESTION, ask, pending, terminal
from test_runtime import reply, service, task
from test_workflow import QUOTE, node, plan

from deepseek_agents.security import Denied, atomic
from deepseek_agents.storage import Store

RESUME = "委派 DS 恢复任务"
EDIT = {"path": "alpha/calc.py", "old_text": "a - b", "new_text": "a + b"}


async def suspend(root, *, write=True):
    responses = iter([reply("apply_patch", EDIT), ask()] if write else [ask()])

    async def post(body):
        return next(responses)

    s = service(root, post)
    try:
        j = s.spawn(
            [task(mode="write" if write else "read", task="do not replay original wording")],
            "委派 DS",
        )[0]
        await pending(s, j)
        other = Store(root)
        try:
            other.interrupt(j)
        finally:
            other.close()
        assert (await terminal(s, j))["status"] == "interrupted"
        return j
    finally:
        await s.close()


async def test_resume_after_process_death(root):
    """os._exit bypasses all Python cleanup. The kernel releases the owner flock."""
    code = """
import os, asyncio, sys
from pathlib import Path
sys.path.insert(0, str(Path('tests').resolve()))
from test_recovery import EDIT, ask, task, reply, service, pending
import deepseek_agents.provider as provider
provider.credential=lambda _: ('fake-only','test')
async def main():
    responses=iter([reply("apply_patch",EDIT),ask()])
    async def post(body):
        if len(body["messages"])>2: s.send(j,"discard pending note")
        return next(responses)
    s=service(Path(os.environ["DS_AGENTS_HOME"]),post)
    j=s.spawn([task(mode="write",task="do not replay original wording")],"委派 DS")[0]
    await pending(s,j)
    print(j,flush=True)
    os._exit(17)
asyncio.run(main())
"""
    child = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert child.returncode == 17, child.stderr
    j = child.stdout.strip()
    requests = []

    async def post(body):
        requests.append(body)
        return reply("read_file", {"path": "alpha/calc.py"}) if len(requests) == 1 else reply()

    s = service(root, post)
    try:
        r = s.store.result(j)
        assert r["status"] == "interrupted" and r["interrupted_from"] == "waiting_for_parent"
        assert r["edit_count"] == 1 and r["progress"] == 2 and r["usage"]["requests"] == 2
        info = await s.recovery.inspect(j)
        assert info["eligible"], info
        assert not requests and "workspace" not in info
        assert info["remaining_rounds"] == s.cfg.max_rounds - 2
        key = info["checkpoint_id"]
        for quote in (
            "委派 DS",
            "请翻译委派 DS 恢复任务",
            "不要委派 DS 继续",
            "恢复任务",
            "委派 DS 恢复任务吗",
        ):
            with pytest.raises(Denied):
                await s.recovery.resume(j, quote, key, "check")
        with pytest.raises(Denied):
            await s.recovery.resume(j, RESUME, "0" * 64, "check")
        assert not requests
        await s.recovery.resume(j, RESUME, key, "check current file")
        with pytest.raises(Denied):
            await s.recovery.resume(j, RESUME, key, "duplicate")
        new = await s.wait(j, 8)
        assert new["status"] == "succeeded", new["errors"]
        assert new["resume_count"] == 1 and new["usage"]["requests"] == 4 and new["progress"] == 4
        assert new["remaining_seconds"] < info["remaining_seconds"]
        for k in (
            "job_id",
            "base_commit",
            "workspace",
            "branch",
            "diff_sha256",
            "changed_files",
            "edit_count",
            "model",
        ):
            assert new[k] == r[k]
        text = json.dumps(requests)
        assert len(requests) == 2 and "a + b" in text
        assert (
            "check current file" in text
            and QUESTION not in text
            and "discard pending note" not in text
        )
        assert (
            "do not replay original wording" not in text
            and "a - b" in (root.parent / "git/alpha/calc.py").read_text()
        )
        assert not (await s.recovery.inspect(j))["eligible"]
    finally:
        await s.close()


@pytest.mark.parametrize(
    "mutation",
    [
        "changed",
        "ignored",
        "new_base",
        "replace_grant",
        "patch",
        "policy",
        "time",
        "rounds",
        "legacy",
        "cancel",
        "cleanup",
        "limit",
        "budget",
    ],
)
async def test_recovery_refused(root, mutation):
    j = await suspend(root)
    calls = []

    async def post(body):
        calls.append(body)
        return reply()

    s = service(root, post)
    try:
        r = s.store.result(j)
        key = (await s.recovery.inspect(j))["checkpoint_id"]
        path = Path(r["workspace"])
        if mutation == "changed":
            (path / "alpha/calc.py").write_text("local edit")
        if mutation == "ignored":
            (path / "untracked").write_text("local draft")
        if mutation == "new_base":
            await asyncio.to_thread(
                subprocess.run,
                ["git", "-C", str(root.parent / "git"), "commit", "--allow-empty", "-m", "bump"],
                capture_output=True,
                check=True,
            )
        if mutation == "replace_grant":
            p = root / "projects/demo.json"
            atomic(p, p.read_bytes())
        if mutation == "patch":
            Path(r["diff_ref"]).write_text("different")
        if mutation == "policy":
            p = root / "config.toml"
            atomic(p, p.read_bytes().replace(b"max_rounds = 14", b"max_rounds = 15"))
        if mutation == "time":
            s.store.update(j, remaining_seconds=0)
        if mutation == "rounds":
            s.store.update(j, progress=s.cfg.max_rounds)
        if mutation == "legacy":
            s.store.update(j, resume_version=None)
        if mutation == "cancel":
            assert s.store.cancel(j) == "cancelled"
        if mutation == "cleanup":
            await s.cleanup(j, r["diff_sha256"])
        if mutation == "limit":
            s.store.update(j, resume_count=8)
        if mutation == "budget":
            s.store.db.execute("UPDATE requests SET cost=.2 WHERE job=?", (j,))
        assert not (await s.recovery.inspect(j))["eligible"]
        with pytest.raises((ValueError, OSError)):
            await s.recovery.resume(j, RESUME, key, "check")
        assert not calls
    finally:
        await s.close()


async def test_reserve_ack_and_two_clients(root):
    j = await suspend(root, write=False)
    calls = []

    async def post(body):
        calls.append(body)
        return reply()

    a, b = service(root, post), service(root, post)
    try:
        a.store.db.execute("UPDATE requests SET reserved=.01 WHERE job=?", (j,))
        info = await a.recovery.inspect(j)
        key = info["checkpoint_id"]
        assert info["requires_reserved_ack"]
        for amt in [None, 0, 0.1]:
            with pytest.raises(Denied):
                await a.recovery.resume(j, RESUME, key, "continue", amt)
        results = await asyncio.gather(
            *(x.recovery.resume(j, RESUME, key, "continue", 0.01) for x in (a, b)),
            return_exceptions=True,
        )
        assert sum(isinstance(x, Denied) for x in results) == 1
        r = await a.wait(j, 5)
        assert r["status"] == "succeeded" and r["usage"]["reserved_cny"] == 0.01 and len(calls) == 1
    finally:
        await a.close()
        await b.close()


async def test_resume_rechecks_overlap_and_question_expiry(root):
    j = await suspend(root)

    async def post(body):
        return ask()

    s = service(root, post)
    try:
        key = (await s.recovery.inspect(j))["checkpoint_id"]
        k = s.spawn([task(mode="write")], "委派 DS")[0]
        old = await pending(s, k)
        with pytest.raises(Denied):
            await s.recovery.resume(j, RESUME, key, "check")
        s.store.cancel(k)
        await terminal(s, k)
        await s.recovery.resume(j, RESUME, key, "check")
        await pending(s, j)
        with pytest.raises(Denied):
            s.parent.answer(j, old["question_id"], "no")
        s.store.interrupt(j)
        r = await terminal(s, j)
        assert r["questions_asked"] == 2
        assert (await s.recovery.inspect(j))["checkpoint_id"] != key
        with pytest.raises(Denied):
            await s.recovery.resume(j, RESUME, key, "stale")
    finally:
        await s.close()


async def test_workflow_recovers_in_order_with_new_handoff(root):
    replies = iter([reply("apply_patch", EDIT), ask(), reply(), reply()])

    async def post(body):
        return next(replies)

    s = service(root, post)
    try:
        flow = s.workflows.spawn(
            plan(node("edit", write=True), node("review", "edit", inputs=["edit"])), QUOTE
        )
        a, b = flow["nodes"].values()
        await pending(s, a)
        s.store.interrupt(a)
        assert (await terminal(s, a))["status"] == "interrupted"
        assert (await terminal(s, b))["status"] == "interrupted"
        assert not (await s.recovery.inspect(b))["eligible"]
        key = (await s.recovery.inspect(a))["checkpoint_id"]
        await s.recovery.resume(a, RESUME, key, "review")
        assert (await s.wait(a, 6))["status"] == "succeeded"
        meta = await s.recovery.inspect(b)
        assert (
            meta["eligible"]
            and meta["new_handoff_required"]
            and meta["workflow_budget"]["requests"] == 3
        )
        await s.recovery.resume(b, RESUME, meta["checkpoint_id"], "review")
        assert (await s.wait(b, 6))["status"] == "waiting_for_handoff"
        s.store.interrupt(b)
        await terminal(s, b)
        key = (await s.recovery.inspect(b))["checkpoint_id"]
        await s.recovery.resume(b, RESUME, key, "review")
        assert (await s.wait(b, 6))["status"] == "waiting_for_handoff"
        preview = (await s.integrations.inspect([a], preview=True))["preview_sha256"]
        s.workflows.share(b, preview)
        assert (await s.wait(b, 6))["status"] == "succeeded"
        result = s.workflows.status(flow["workflow_id"])
        assert result["budget"]["requests"] == 4 and result["status"] == "succeeded"
    finally:
        await s.close()


async def test_interrupt_during_billable_call_does_not_repeat_or_apply_it(root):
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def post(body):
        calls.append(body)
        started.set()
        await release.wait()
        return reply("apply_patch", EDIT)

    s = service(root, post)
    try:
        j = s.spawn([task(mode="write")], "委派 DS")[0]
        await asyncio.wait_for(started.wait(), 5)
        assert s.store.result(j)["usage"]["reserved_cny"] > 0
        s.store.interrupt(j)
        release.set()
        r = await terminal(s, j)
        assert r["usage"]["requests"] == 1 and r["usage"]["reserved_cny"] == 0
        assert r["status"] == "interrupted" and not r["changed_files"] and len(calls) == 1
        assert (await s.recovery.inspect(j))["eligible"]
    finally:
        release.set()
        await s.close()


async def test_restart_during_request_needs_explicit_billing_ack(root):
    started = asyncio.Event()

    async def hang(body):
        started.set()
        await asyncio.Event().wait()

    s = service(root, hang)
    j = s.spawn([task()], "委派 DS")[0]
    await asyncio.wait_for(started.wait(), 5)
    await s.close()

    async def post(body):
        return reply()

    s = service(root, post)
    try:
        meta = await s.recovery.inspect(j)
        assert meta["eligible"] and meta["requires_reserved_ack"]
        amount = meta["usage"]["reserved_cny"]
        assert amount > 0
        with pytest.raises(Denied):
            await s.recovery.resume(j, RESUME, meta["checkpoint_id"], "check")
        await s.recovery.resume(j, RESUME, meta["checkpoint_id"], "check", amount)
        r = await s.wait(j, 5)
        assert r["usage"]["requests"] == 2 and r["usage"]["reserved_cny"] == amount
    finally:
        await s.close()


@pytest.mark.parametrize("retest", [False, True])
async def test_previous_passing_tests_cannot_complete_resumed_job(root, monkeypatch, retest):
    async def run(ws):
        return {"exit_code": 0, "tests_run": 1}

    monkeypatch.setattr("deepseek_agents.sandbox.run_tests", run)
    retest_calls = [reply("run_tests")] if retest else []
    replies = iter([reply("run_tests"), ask(), *retest_calls, reply()])

    async def post(body):
        return next(replies)

    s = service(root, post)
    try:
        j = s.spawn([task(run_tests=True, mode="write")], "委派 DS")[0]
        await pending(s, j)
        s.store.interrupt(j)
        await terminal(s, j)
        key = (await s.recovery.inspect(j))["checkpoint_id"]
        await s.recovery.resume(j, RESUME, key, "check")
        r = await s.wait(j, 5)
        assert len(r["tests"]) == 1 + int(retest)
        assert r["status"] == ("succeeded" if retest else "failed")
    finally:
        await s.close()
