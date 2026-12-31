import asyncio
import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from deepseek_agents.config import Project, Task
from deepseek_agents.scheduler import Scheduler
from deepseek_agents.security import Denied, atomic
from deepseek_agents.storage import Store


def task(**kw):
    return Task(**({"project_id": "demo", "task": "inspect", "allowed_paths": ["alpha"]} | kw))


def reply(name=None, args=None, text="done", finish=None):
    msg = {"role": "assistant", "content": text}
    if name:
        msg["tool_calls"] = [
            {
                "type": "function",
                "id": "q1",
                "function": {"name": name, "arguments": json.dumps(args or {})},
            }
        ]
    return httpx.Response(
        200,
        json={
            "model": "deepseek-flash",
            "usage": {"prompt_tokens": 25, "completion_tokens": 10, "prompt_cache_hit_tokens": 5},
            "choices": [
                {"message": msg, "finish_reason": finish or ("tool_calls" if name else "stop")}
            ],
        },
    )


def service(root, post):
    async def handle(req):
        assert req.url.host == "api.deepseek.com"
        assert req.headers["authorization"] == "Bearer fake-only"
        if req.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "deepseek-flash"}]})
        assert req.url.path == "/chat/completions"
        return await post(json.loads(req.content))

    return Scheduler(root, httpx.MockTransport(handle))


async def finish(s, t=None):
    j = s.spawn([t or task()], "委派 DS")[0]
    result = await s.wait(j, 10)
    await s.close()
    return result


async def test_verifies_tool_results_and_cost(root):
    calls = []

    async def post(body):
        calls.append(body)
        if len(calls) == 1:
            return reply("read_file", {"path": "alpha/calc.py"})
        assert "a - b" in body["messages"][-1]["content"]
        return reply(text="OK")

    result = await finish(service(root, post))
    assert result["status"] == "succeeded" and result["summary"] == "OK"
    assert result["usage"] == {
        "requests": 2,
        "input_tokens": 50,
        "output_tokens": 20,
        "cache_hit_tokens": 10,
        "cache_miss_tokens": 40,
        "estimated_cny": pytest.approx(0.0002404),
        "reserved_cny": 0,
    }


@pytest.mark.parametrize("code", [401, 402, 429, 500, 502, 503, 504])
async def test_provider_error_and_retries(root, code):
    calls = []

    async def post(body):
        calls.append(1)
        return httpx.Response(code, text="private fake response")

    s = service(root, post)
    s.cfg.retries = 1
    r = await finish(s)
    assert r["errors"] == [f"provider HTTP {code}"]
    assert len(calls) == (2 if code == 429 else 1)
    assert (r["usage"]["reserved_cny"] > 0) == (code >= 500)
    assert "private fake" not in str(r)


async def test_429_then_ok(root):
    calls = []

    async def post(body):
        calls.append(1)
        return reply() if len(calls) > 1 else httpx.Response(429)

    r = await finish(service(root, post))
    assert r["status"] == "succeeded" and r["usage"]["requests"] == 2


async def test_protocol_failure(root):
    async def post(body):
        return reply(finish="length")

    r = await finish(service(root, post))
    assert r["status"] == "failed" and r["usage"]["output_tokens"] == 10


@pytest.mark.parametrize("kind", ["job", "day", "input", "output", "round"])
async def test_budgets(root, kind):
    calls = []

    async def post(body):
        calls.append(1)
        return reply("list_files")

    s = service(root, post)
    if kind == "day":
        s.cfg.day_cny = 0.0001
    if kind == "input":
        s.cfg.input_tokens = 1
    if kind == "output":
        s.cfg.output_tokens = 10
    if kind == "round":
        s.cfg.max_rounds = 1
    r = await finish(s, task(budget=0.00001 if kind == "job" else 0.2))
    assert r["status"] == "failed" and "limit" in r["errors"][0]
    assert len(calls) == (1 if kind in ("output", "round") else 0)


async def test_global_parallel_and_messages(root):
    started = asyncio.Event()
    release = asyncio.Event()
    concurrent = peak = 0
    prompts = []

    async def post(body):
        nonlocal concurrent, peak
        concurrent += 1
        peak = max(peak, concurrent)
        if concurrent == 3:
            started.set()
        await release.wait()
        concurrent -= 1
        prompts.append(body["messages"])
        return reply()

    a, b = service(root, post), service(root, post)
    ids = a.spawn([task() for _ in range(3)], "请委派 DS")
    await asyncio.wait_for(started.wait(), 4)
    more = b.spawn([task()], "请用 DeepSeek")[0]
    await asyncio.sleep(0.3)
    assert b.store.row(more)["state"] == "queued"
    assert b.store.cancel(more) == "cancelled"
    assert b.send(ids[0], "check names") > 0
    release.set()
    results = await asyncio.gather(*(a.wait(j, 4) for j in ids))
    assert all(r["status"] == "succeeded" for r in results)
    assert (
        peak == 3
        and len(prompts) == 4
        and sum(msg[-1]["content"] == "check names" for msg in prompts) == 1
    )
    assert len(a.store.listing("demo", "cancelled")) == 1
    with pytest.raises(Denied):
        b.send(ids[0], "late")
    await a.close()
    await b.close()


@pytest.mark.parametrize("outcome", ["cancelled", "failed", "interrupted"])
async def test_cancellation_timeout_shutdown(root, outcome):
    stopped = asyncio.Event()
    running = asyncio.Event()

    async def post(body):
        running.set()
        try:
            await asyncio.sleep(60)
        finally:
            stopped.set()

    s = service(root, post)
    if outcome == "failed":
        s.cfg.deadline = 1
    j = s.spawn([task()], "请用 DeepSeek")[0]
    await asyncio.wait_for(running.wait(), 3)
    other = Store(root)
    assert other.row(j)["state"] == "running"
    if outcome == "cancelled":
        assert other.cancel(j) == "cancelling"
    if outcome != "interrupted":
        await s.wait(j, 4)
    await s.close()
    assert stopped.is_set()
    assert other.row(j)["state"] == outcome
    assert other.result(j)["usage"]["reserved_cny"] > 0
    other.close()


def test_crash_recovery(root):
    code = """from deepseek_agents.storage import Store
from deepseek_agents.security import home
from deepseek_agents.config import Task
import os
s=Store(home())
j=s.enqueue(Task(project_id="demo",task="sample",allowed_paths=["alpha"]),"m")
s.claim(j,3)
print(j,flush=True)
os._exit(17)
"""
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, check=False, text=True)
    assert p.returncode == 17
    s = Store(root)
    j = p.stdout.strip()
    assert s.result(j)["status"] == "interrupted" and not s.claim(j, 3)
    s.close()


async def test_restricted_batch_and_project(root):
    s = Scheduler(root)
    for t in (
        task(project_id="no"),
        task(allowed_paths=["outside"]),
        task(mode="write", write_paths=["beta"]),
        task(model="unknown"),
        task(budget=100),
    ):
        with pytest.raises(Denied):
            s.spawn([task(), t], "委派 DS")
    with pytest.raises(Denied):
        s.spawn([task(mode="write"), task(mode="write")], "委派 DS")
    p = Project.load(root, "demo")
    p.allow_write = p.allow_tests = False
    atomic(root / "projects/demo.json", p.model_dump_json().encode())
    for t in (task(mode="write"), task(run_tests=True)):
        with pytest.raises(Denied):
            s.spawn([t], "委派 DS")
    assert not s.store.listing()
    await s.close()


async def test_tool_injection_and_logs(root):
    cases = [
        ("run_shell", {"command": "id"}),
        ("apply_patch", {"path": "alpha/calc.py", "old_text": "a - b", "new_text": "value"}),
        ("read_file", {"path": "../file"}),
        ("read_file", {"path": "alpha/.env"}),
        ("run_tests", {"command": "git push"}),
    ]

    async def post(body):
        if len(body["messages"]) > 2:
            assert body["messages"][-1]["content"].startswith("Refused")
        return reply(*cases.pop(0)) if cases else reply(text="test@example.org")

    s = service(root, post)
    j = s.spawn([task()], "委派 DS")[0]
    r = await s.wait(j, 5)
    assert r["status"] == "succeeded" and r["summary"] == "[redacted]"
    first = s.store.logs(j, 0, 2)
    second = s.store.logs(j, first["next_cursor"], 100)
    assert second["redacted_logs"][0]["n"] > first["next_cursor"]
    assert sum(x["event"] == "tool refused" for x in second["redacted_logs"]) == 5
    assert "git push" not in str(second)
    assert (await s.cleanup(j, None)) == "cleaned"
    await s.close()


async def test_failed_test_required(root):
    async def post(body):
        return reply(text="All tests passed")

    r = await finish(service(root, post), task(run_tests=True))
    assert r["status"] == "failed" and "tests not run" in r["errors"][0]


@pytest.mark.docker
async def test_mock_repair_with_real_container_and_diff(root):
    calls = []

    async def post(body):
        calls.append(1)
        last = body["messages"][-1]["content"]
        match len(calls):
            case 1:
                return reply("run_tests")
            case 2:
                assert json.loads(last)["exit_code"] == 1
                return reply("read_file", {"path": "alpha/calc.py"})
            case 3:
                assert "a - b" in last
                return reply(
                    "apply_patch",
                    {"path": "alpha/calc.py", "old_text": "a - b", "new_text": "a + b"},
                )
            case 4:
                return reply("run_tests")
            case _:
                assert json.loads(last)["exit_code"] == 0
                return reply(text="Fixed")

    s = service(root, post)
    j = s.spawn([task(mode="write", write_paths=["alpha/calc.py"], run_tests=True)], "委派 DS")[0]
    r = await s.wait(j, 14)
    assert r["status"] == "succeeded" and r["changed_files"] == ["alpha/calc.py"], r
    assert [t["exit_code"] for t in r["tests"]] == [1, 0]
    assert Path(r["diff_ref"]).exists()
    assert await s.cleanup(j, r["diff_sha256"]) == "cleaned"
    assert s.store.result(j)["elapsed_seconds"] == r["elapsed_seconds"]
    assert not Path(r["workspace"]).exists() and Path(r["diff_ref"]).exists()
    await s.close()


async def test_limits_reservations_across_connections(root):
    started, release = asyncio.Event(), asyncio.Event()

    async def post(body):
        started.set()
        await release.wait()
        return reply()

    s = service(root, post)
    other = service(root, post)
    s.cfg.day_cny = other.cfg.day_cny = 0.035
    j = s.spawn([task()], "委派 DS")[0]
    await asyncio.wait_for(started.wait(), 4)
    denied = await finish(other)
    assert denied["errors"] == ["daily cost limit"]
    release.set()
    assert (await s.wait(j, 5))["status"] == "succeeded"
    await s.close()


async def test_connection_failure_and_ambiguous_timeout(root):
    async def post(body):
        raise httpx.ReadTimeout("sensitive response details")

    r = await finish(service(root, post))
    assert r["usage"]["reserved_cny"] > 0 and r["usage"]["requests"] == 1
    assert "ReadTimeout" in r["errors"][0] and "sensitive" not in str(r)

    async def fail(body):
        raise httpx.ConnectError("sensitive response details")

    s = service(root, fail)
    s.cfg.retries = 1
    r = await finish(s)
    assert r["usage"]["requests"] == 2 and r["usage"]["reserved_cny"] == 0


async def test_model_discovery_error(root):
    async def handle(req):
        assert req.method == "GET"
        return httpx.Response(401)

    r = await finish(Scheduler(root, httpx.MockTransport(handle)))
    assert r["errors"] == ["models HTTP 401"] and r["usage"]["requests"] == 0
