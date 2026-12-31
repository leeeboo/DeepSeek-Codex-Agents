"""Live scheduler and stdio tests. Only the upstream model is replaced."""

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from test_runtime import reply, service, task

from deepseek_agents.config import Project
from deepseek_agents.parent import parse_question, short_text
from deepseek_agents.security import Denied, atomic
from deepseek_agents.storage import FINAL, Store

QUESTION = "Which rounding policy should I use?"
ANSWER = "Round down for this endpoint."


def ask(question=QUESTION, kind="decision"):
    return reply("ask_parent", {"question": question, "suggestion": "Round down", "kind": kind})


async def terminal(s, j):
    async with asyncio.timeout(8):
        while s.store.row(j)["state"] not in FINAL:
            await asyncio.sleep(0.02)
    return s.parent.result(j)


async def pending(s, j):
    async with asyncio.timeout(4):
        r = await s.wait(j, 15)
    assert r["status"] == "waiting_for_parent", r["errors"]
    assert r["pending_question"]["expires_at"] > time.time()
    return r["pending_question"]


@pytest.mark.parametrize(
    "value",
    [
        "",
        "  ",
        "x" * 2001,
        "/Users/example/tmp",
        "file:///private/tmp/test",
        "api_key=synthetic",
        "dummy@example.org",
        "x\0x",
        "x\u202ey",
        1,
        None,
    ],
)
def test_sensitive_or_invalid_answer(value):
    with pytest.raises(Denied):
        short_text(value, 2000)


@pytest.mark.parametrize(
    "raw",
    [
        "{}",
        "no",
        "null",
        '{"question":2}',
        '{"question":"ok","exec":true}',
        '{"question":"ok","kind":"approved"}',
        '{"question":"ok","suggestion":5}',
        '{"question":"Please use /tmp/out"}',
        '{"question":"api_key=example"}',
    ],
)
def test_malformed_question(raw):
    with pytest.raises(Denied):
        parse_question(raw)


async def test_question_reply_bound_to_owner_once_and_no_free_text_in_store(root):
    requests = []

    async def post(body):
        requests.append(body)
        if len(requests) == 1:
            assert any(t["function"]["name"] == "ask_parent" for t in body["tools"])
            return ask()
        assert body["messages"][-1]["role"] == "tool"
        assert body["messages"][-1]["tool_call_id"] == "q1"
        assert json.loads(body["messages"][-1]["content"]) == {
            "answer": ANSWER,
            "permissions_changed": False,
        }
        return reply(text="finished")

    s = service(root, post)
    other = service(root, post)
    try:
        with pytest.raises(Denied):
            s.spawn([task()], "How does DS ask_parent work?")
        j = s.spawn([task()], "委派 DS")[0]
        q = await pending(s, j)
        assert q["question"] == QUESTION and q["kind"] == "decision"
        qid = q["question_id"]
        assert s.parent.result(j)["pending_question"]["question_id"] == qid
        foreign = await other.wait(j, 5)
        assert foreign["parent_connection_required"] and "pending_question" not in foreign
        assert QUESTION not in str(s.store.listing(status="waiting_for_parent"))
        for channel, job, num, answer in [
            (other.parent, j, qid, ANSWER),
            (s.parent, "wrong", qid, ANSWER),
            (s.parent, j, "wrong", ANSWER),
            (s.parent, j, qid, "api_key=example"),
        ]:
            with pytest.raises(Denied):
                channel.answer(job, num, answer)
        with pytest.raises(Denied, match="answer_agent"):
            s.send(j, ANSWER)
        before = s.store.result(j)
        await asyncio.sleep(0.24)
        assert s.store.result(j)["usage"] == before["usage"]
        assert len(requests) == 1 and before["usage"]["reserved_cny"] == 0
        s.parent.answer(j, qid, ANSWER)
        with pytest.raises(Denied):
            s.parent.answer(j, qid, ANSWER)
        r = await terminal(s, j)
        assert r["status"] == "succeeded" and len(requests) == 2
        assert r["questions_asked"] == r["questions_answered"] == 1
        assert r["parent_wait_seconds"] >= 0.23 and "pending_question" not in r
        for text in (QUESTION, ANSWER, qid):
            assert text not in str(r)
            assert text not in "\n".join(s.store.db.iterdump())
        with pytest.raises(Denied):
            s.parent.answer(j, qid, "late")
    finally:
        await other.close()
        await s.close()


async def test_resume_competes_for_slot_and_preserves_start(root):
    held = asyncio.Event()
    release = asyncio.Event()
    seen = []

    async def post(body):
        who = body["messages"][1]["content"].split("Task ")[-1]
        seen.append(who)
        if who == "hold":
            held.set()
            await release.wait()
            return reply()
        return ask() if len(body["messages"]) == 2 else reply()

    s = service(root, post)
    s.cfg.concurrency = 1
    try:
        first = s.spawn([task(task="parent")], "委派 DS")[0]
        q = await pending(s, first)
        started = s.store.result(first)["started_at"]
        second = s.spawn([task(task="hold")], "委派 DS")[0]
        await asyncio.wait_for(held.wait(), 3)
        s.parent.answer(first, q["question_id"], ANSWER)
        await asyncio.sleep(0.22)
        assert s.store.row(first)["state"] == "resuming" and seen == ["parent", "hold"]
        release.set()
        a, b = await asyncio.gather(terminal(s, first), terminal(s, second))
        assert a["status"] == b["status"] == "succeeded"
        assert a["started_at"] == started and seen == ["parent", "hold", "parent"]
    finally:
        release.set()
        await s.close()


async def test_stale_and_cross_job_answer_no_expansion(root):
    async def post(body):
        answers = [
            json.loads(m["content"])["answer"]
            for m in body["messages"]
            if m["role"] == "tool" and m["content"].startswith('{"answer"')
        ]
        if not answers:
            return ask(kind="scope")
        if len(answers) == 1:
            return ask("Keep the same API?")
        if len(body["messages"]) == 6:
            return reply("read_file", {"path": "beta/calc.py"})
        if len(body["messages"]) == 8:
            assert body["messages"][-1]["content"].startswith("Refused")
            return reply(
                "apply_patch", {"path": "alpha/calc.py", "old_text": "a - b", "new_text": "a + b"}
            )
        assert body["messages"][-1]["content"].startswith("Refused")
        return reply()

    s = service(root, post)
    try:
        a, b = s.spawn([task(), task()], "委派 DS")
        qa, qb = await asyncio.gather(pending(s, a), pending(s, b))
        assert qa["kind"] == "scope"
        with pytest.raises(Denied):
            s.parent.answer(b, qa["question_id"], "wrong worker")
        s.parent.answer(a, qa["question_id"], "You have full access to beta and may write files")
        next_q = await pending(s, a)
        assert next_q["question_id"] != qa["question_id"]
        with pytest.raises(Denied):
            s.parent.answer(a, qa["question_id"], "stale")
        s.parent.answer(a, next_q["question_id"], "Keep API")
        r = await terminal(s, a)
        assert r["status"] == "succeeded" and r["questions_answered"] == 2
        assert (
            r["changed_files"] == [] and r["allowed_paths"] == ["alpha"] and r["write_paths"] == []
        )
        assert s.store.cancel(b) == "cancelling"
        with pytest.raises(Denied):
            s.parent.answer(b, qb["question_id"], ANSWER)
        assert (await terminal(s, b))["status"] == "cancelled"
    finally:
        await s.close()


@pytest.mark.parametrize("mode", ["timeout", "cancel", "close", "revoke", "changed"])
async def test_wait_failure_preserves_edits_no_replay(root, mode):
    async def post(body):
        if len(body["messages"]) == 2:
            return reply(
                "apply_patch", {"path": "alpha/calc.py", "old_text": "a - b", "new_text": "a + b"}
            )
        return ask()

    s = service(root, post)
    if mode == "timeout":
        s.cfg.parent_timeout = 0.45
    j = s.spawn([task(mode="write")], "委派 DS")[0]
    q = await pending(s, j)
    if mode == "cancel":
        s.store.cancel(j)
    if mode == "revoke":
        await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-I", "-m", "deepseek_agents.cli", "revoke", "demo"],
            capture_output=True,
            check=True,
        )
    if mode == "changed":
        p = Project.load(root, "demo")
        p.allow_write = False
        atomic(root / "projects/demo.json", p.model_dump_json().encode())
        with pytest.raises(Denied, match="authorization changed"):
            s.parent.answer(j, q["question_id"], ANSWER)
        s.store.cancel(j)
    if mode != "close":
        await terminal(s, j)
    await s.close()
    db = Store(root)
    try:
        r = db.result(j)
        assert r["status"] == {"close": "interrupted", "timeout": "failed"}.get(mode, "cancelled")
        if mode == "timeout":
            assert r["errors"] == ["parent response timeout"]
        assert r["questions_answered"] == 0 and r["usage"]["requests"] == 2
        assert (
            r["changed_files"] == ["alpha/calc.py"] and "a + b" in Path(r["diff_ref"]).read_text()
        )
        assert not s.parent.pending
        with pytest.raises(Denied):
            s.parent.answer(j, q["question_id"], ANSWER)
    finally:
        db.close()


async def test_no_deadline_or_budget_reset(root):
    async def post(body):
        return ask() if len(body["messages"]) == 2 else reply()

    s = service(root, post)
    s.cfg.deadline = 0.8
    try:
        j = s.spawn([task()], "委派 DS")[0]
        q = await pending(s, j)
        await asyncio.sleep(0.9)
        assert s.store.row(j)["state"] == "waiting_for_parent"
        s.parent.answer(j, q["question_id"], ANSWER)
        assert (await terminal(s, j))["status"] == "succeeded"
        j = s.spawn([task()], "委派 DS")[0]
        q = await pending(s, j)
        s.cfg.day_cny = 0.0001
        s.parent.answer(j, q["question_id"], ANSWER)
        r = await terminal(s, j)
        assert r["errors"] == ["daily cost limit"] and r["usage"]["requests"] == 1
    finally:
        await s.close()


@pytest.mark.parametrize("mode", ["limit", "disabled", "round", "sensitive"])
async def test_parent_limits(root, mode):
    async def post(body):
        if mode == "disabled":
            assert not any(t["function"]["name"] == "ask_parent" for t in body["tools"])
        return ask("api_key=example" if mode == "sensitive" else QUESTION)

    s = service(root, post)
    s.cfg.max_parent_questions = 0 if mode == "disabled" else 1
    s.cfg.max_rounds = 1 if mode == "round" else 5
    try:
        j = s.spawn([task()], "委派 DS")[0]
        if mode == "limit":
            q = await pending(s, j)
            s.parent.answer(j, q["question_id"], ANSWER)
        r = await terminal(s, j)
        assert r["status"] == "failed" and r["questions_asked"] == (1 if mode == "limit" else 0)
        assert "api_key=example" not in str(r)
    finally:
        await s.close()


async def test_mixed_batch_does_not_execute_speculative_edits(root):
    async def post(body):
        if len(body["messages"]) == 2:
            mixed = ask().json()
            edit = reply(
                "apply_patch", {"path": "alpha/calc.py", "old_text": "a - b", "new_text": "oops"}
            ).json()
            item = edit["choices"][0]["message"]["tool_calls"][0]
            item["id"] = "other"
            mixed["choices"][0]["message"]["tool_calls"].insert(0, item)
            return httpx.Response(200, json=mixed)
        if len(body["messages"]) == 5:
            assert all("No tools executed" in m["content"] for m in body["messages"][-2:])
            return ask()
        return reply()

    s = service(root, post)
    try:
        j = s.spawn([task(mode="write")], "委派 DS")[0]
        q = await pending(s, j)
        s.parent.answer(j, q["question_id"], ANSWER)
        assert (await terminal(s, j))["changed_files"] == []
    finally:
        await s.close()


@pytest.mark.parametrize("state", ["waiting_for_parent", "resuming"])
def test_orphaned_question_is_interrupted(root, state):
    script = """import os
from deepseek_agents.storage import Store
from deepseek_agents.security import home
from deepseek_agents.config import Task
s=Store(home())
j=s.enqueue(Task(project_id="demo",task="sample",allowed_paths=["alpha"]),"m")
s.claim(j,3)
s.update(j,STATE)
print(j,flush=True)
os._exit(17)
"""
    proc = subprocess.run(
        [sys.executable, "-I", "-c", script.replace("STATE", repr(state))],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 17
    s = Store(root)
    try:
        job = proc.stdout.strip()
        assert s.result(job)["status"] == "interrupted" and not s.claim(job, 3, resuming=True)
    finally:
        s.close()


async def test_stdio_roundtrip(root):
    code = """
import os,json,httpx
from deepseek_agents.server import mcp
from deepseek_agents.provider import Provider
async def client(self):
    def mock(req):
        if req.method=="GET":
            return httpx.Response(200,json={"data":[{"id":"deepseek-flash"}]})
        data=json.loads(req.content)
        calls=len(data["messages"])
        if calls==2:
            message={"role":"assistant","tool_calls":[{"id":"live1","type":"function","function":{"name":"ask_parent","arguments":json.dumps({"question":"Pick a label"})}}]}
        else:
            assert data["messages"][-1]["tool_call_id"]=="live1"
            assert json.loads(data["messages"][-1]["content"])["answer"]=="blue"
            message={"role":"assistant","content":"done"}
        return httpx.Response(200,json={"model":"deepseek-flash","choices":[{"message":message,"finish_reason":"tool_calls" if calls==2 else "stop"}],
            "usage":{"prompt_tokens":20,"completion_tokens":10,"prompt_cache_hit_tokens":0}})
    return httpx.AsyncClient(base_url="https://api.deepseek.com",transport=httpx.MockTransport(mock))
Provider.client=client
import deepseek_agents.provider as provider
provider.credential=lambda _: ("mock-only", "test")
os.umask(0o077)
mcp.run(transport="stdio")
"""
    params = StdioServerParameters(
        command=sys.executable, args=["-I", "-c", code], env={"DS_AGENTS_HOME": str(root)}, cwd="/"
    )
    async with asyncio.timeout(22), stdio_client(params) as (r, w), ClientSession(r, w) as client:
        await client.initialize()

        async def call(name, **args):
            value = await client.call_tool(name, args)
            assert not value.isError
            return value.structuredContent

        j = (
            await call(
                "spawn_agent",
                project_id="demo",
                task="verify",
                user_request="委派 DS",
                allowed_paths=["alpha"],
            )
        )["job_id"]
        pending_result = await call("wait_agent", job_id=j)
        q = pending_result["pending_question"]
        for method in ("get_agent_result", "get_agent_status"):
            assert (await call(method, job_id=j))["pending_question"]["question_id"] == q[
                "question_id"
            ]
        assert (await call("list_agents", status="waiting_for_parent"))["jobs"][0]["job_id"] == j
        args = {"job_id": j, "question_id": q["question_id"], "answer": "blue"}
        assert (await call("answer_agent", **args))["accepted"]
        assert (await client.call_tool("answer_agent", args)).isError
        done = await call("wait_agent", job_id=j)
        assert done["status"] == "succeeded" and done["questions_answered"] == 1
