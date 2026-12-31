import asyncio
import json
import sys
from types import SimpleNamespace

import pytest
from test_apple import register
from test_apple import task as native_task
from test_parent import ask
from test_runtime import reply, service, task

from deepseek_agents import apple
from deepseek_agents.apple_cache import BuildCache, build_slot
from deepseek_agents.config import Project, Settings
from deepseek_agents.security import Denied


async def test_wait_any_progress_and_parent(root):
    started, release = asyncio.Event(), asyncio.Event()

    async def post(body):
        if "slow" in body["messages"][1]["content"]:
            if len(body["messages"]) == 2:
                return reply("report_progress", {"stage": "test", "update": "Test run started"})
            started.set()
            await release.wait()
            return reply()
        return ask() if len(body["messages"]) == 2 else reply()

    a, b = service(root, post), service(root, post)
    try:
        slow, fast = a.spawn([task(task="slow"), task(task="quick")], "委派 DS")
        await asyncio.wait_for(started.wait(), 4)
        assert (await a.wait_any([slow], 0))["timed_out"]
        assert (await a.wait_any([slow], 0))["pending"][0]["stage_update"] == "Test run started"
        assert "stage_update" not in b.status(slow)
        r = await a.wait_any([slow, fast], 4)
        assert len(r["ready"]) == 1 and r["ready"][0]["job_id"] == fast
        assert (await b.wait_any([fast]))["ready"][0]["parent_connection_required"]
        q = r["ready"][0]["pending_question"]
        a.parent.answer(fast, q["question_id"], "Round down")
        assert (await a.wait_any([slow, fast]))["ready"][0]["status"] == "succeeded"
        release.set()
        assert (await a.wait_any([slow]))["ready"][0]["status"] == "succeeded"
        assert a.status(slow)["stage"] == "test" and a.status(slow)["reports"] == 1
        assert "Test run started" not in str(a.store.result(slow)) + str(a.store.logs(slow, 0, 50))
        assert "stage_update" not in a.status(slow)
        for ids in ([], [slow, slow], [slow, "unknown"], list(map(str, range(13)))):
            with pytest.raises(Denied):
                await a.wait_any(ids, 0)
    finally:
        release.set()
        await a.close()
        await b.close()


async def test_progress_cannot_unlock_or_inject(root):
    async def post(_):
        return ask()

    s = service(root, post)
    try:
        j = s.spawn([task()], "委派 DS")[0]
        await s.wait(j, 4)
        for bad in [
            {"stage": "test", "update": "xyz"},
            {"stage": "succeeded", "update": "ok"},
            {"stage": "test", "update": "token=abcdefg"},
            {"stage": "test", "update": "x" * 241},
        ]:
            with pytest.raises(Denied):
                s.parent.report(j, json.dumps(bad))
        assert s.status(j)["status"] == "waiting_for_parent" and s.status(j)["reports"] == 0
    finally:
        await s.close()


@pytest.mark.parametrize("value", ["--help", "foo.*", "a/b/c", "../name", "x.Test;rm", "x\ny", ""])
def test_bounded_filter(root, value):
    p = register(root, "swift")
    cfg = Settings.load(root)
    with pytest.raises(Denied):
        native_task("swift", p, run_tests=True, test_filter=value).authorize(p, cfg)
    with pytest.raises(Denied):
        task(test_filter="Math", run_tests=True).authorize(Project.load(root, "demo"), cfg)
    with pytest.raises(Denied):
        native_task("swift", p, test_filter="Math").authorize(p, cfg)


async def test_clean_failure_blocks_success_and_returns_to_worker(root, monkeypatch):
    p = register(root, "swift")
    calls = []

    async def run(ws, *, tests, clean=False):
        calls.append(clean)
        return {
            "exit_code": int(clean),
            "build_mode": "clean",
            "test_filter": None if clean else "Arithmetic",
            "output": "regression",
        }

    monkeypatch.setattr(apple, "run_apple", run)

    async def post(body):
        if len(body["messages"]) == 2:
            return reply("run_tests")
        if len(body["messages"]) > 4:
            assert "regression" in body["messages"][-1]["content"]
        return reply()

    s = service(root, post)
    s.cfg.max_rounds = 3
    try:
        j = s.spawn(
            [
                native_task(
                    "swift",
                    p,
                    mode="write",
                    write_paths=["Sources"],
                    run_tests=True,
                    test_filter="Arithmetic",
                )
            ],
            "委派 DS",
        )[0]
        r = await s.wait(j, 6)
        assert r["status"] == "failed" and "clean verification failed" in r["errors"]
        assert calls == [False, True, True]
        assert r["clean_checks"][-1]["exit_code"] == 1
    finally:
        await s.close()


async def test_build_slots_across_processes_and_cancellation(root):
    ws = SimpleNamespace(root=root, cfg=Settings.load(root))
    ws.cfg.apple_concurrency = 1
    script = """import asyncio
from types import SimpleNamespace
from deepseek_agents.security import home
from deepseek_agents.apple_cache import build_slot
async def main():
    async with build_slot(SimpleNamespace(root=home(),cfg=SimpleNamespace(apple_concurrency=1))):
        print('ready',flush=True)
        await asyncio.sleep(30)
asyncio.run(main())"""
    p = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-c", script, stdout=asyncio.subprocess.PIPE
    )
    try:
        assert await asyncio.wait_for(p.stdout.readline(), 5) == b"ready\n"
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.2), build_slot(ws):
                pytest.fail("concurrency exceeded")
    finally:
        p.kill()
        await p.wait()
    async with asyncio.timeout(2), build_slot(ws):
        pass


@pytest.mark.skipif(sys.platform != "darwin", reason="requires Mac scratch space")
def test_cache_disposable_and_untrusted_links(root):
    cache, other = BuildCache(), BuildCache()
    try:
        with cache.directory() as (first, warm), other.directory() as (second, _):
            assert first != second and not warm
            (first / "source").symlink_to(root)
            (first / "home" / "leftover").touch()
            (first / "dd").mkdir()
            (first / "dd" / "artifact").touch()
        with cache.directory() as (again, warm):
            assert warm and again == first and not (again / "source").exists()
            assert not (again / "home" / "leftover").exists()
            assert (again / "dd" / "artifact").exists()
            (again / "build").symlink_to(root)
        with pytest.raises(Denied, match="linked build"), cache.directory():
            pytest.fail("untrusted cache")
        assert (root / "config.toml").is_file()
    finally:
        cache.close()
        other.close()
    assert not first.exists() and not second.exists()
