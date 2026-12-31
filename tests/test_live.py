"""Paid tests use one fresh sample repo per test, never the user's registered projects."""

import asyncio
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from deepseek_agents.security import atomic
from deepseek_agents.storage import FINAL
from deepseek_agents.worktree import git


@asynccontextmanager
async def client(tmp_path, access):
    base = Path(__file__).resolve().parents[1]
    root = tmp_path / "data"
    root.mkdir(mode=0o700)
    atomic(root / "config.toml", (base / "config.example.toml").read_bytes())
    repo = tmp_path / "sample"
    env = {"DS_AGENTS_HOME": str(root), "PATH": "/usr/bin:/bin", "HOME": os.environ["HOME"]}
    for args in [
        [str(base / "scripts/example.py"), str(repo)],
        [
            "-I",
            "-m",
            "deepseek_agents.cli",
            "register",
            "demo",
            str(repo),
            "--allow",
            *access,
            "--share-with-deepseek",
        ],
    ]:
        await asyncio.to_thread(
            subprocess.run, [sys.executable, *args], env=env, check=True, capture_output=True
        )
    runtime = Path.home() / "Library/Application Support/deepseek-codex-agents/venv/bin"
    assert (runtime / "ds-keychain-host").is_file()
    params = StdioServerParameters(
        command=str(runtime / "python"),
        args=["-I", "-m", "deepseek_agents.server"],
        env=env,
        cwd="/",
    )
    async with asyncio.timeout(180), stdio_client(params) as (r, w), ClientSession(r, w) as session:
        await session.initialize()

        async def call(tool, **args):
            out = await session.call_tool(tool, args)
            assert not out.isError, tool
            return out.structuredContent

        yield call, repo


async def wait(call, j):
    while True:
        result = await call("wait_agent", job_id=j)
        if result["status"] in FINAL:
            print(j, result["usage"])
            assert result["status"] == "succeeded", result["errors"]
            return result


@pytest.mark.live
@pytest.mark.skipif(os.getenv("DS_LIVE_TEST") != "1", reason="explicit paid sample opt-in required")
async def test_live_read(tmp_path):
    async with client(tmp_path, ["sample.txt"]) as (call, repo):
        j = (
            await call(
                "spawn_agent",
                user_request="委派 DS",
                project_id="demo",
                task="Use read_file on sample.txt. Return only the value of Demo label.",
                allowed_paths=["sample.txt"],
                budget=0.10,
            )
        )["job_id"]
        result = await wait(call, j)
        assert (repo / "sample.txt").read_text().split(": ")[1].strip() in result["summary"]
        logs = await call("get_agent_logs", job_id=j)
        assert "tool read_file" in (x["event"] for x in logs["redacted_logs"])


@pytest.mark.live
@pytest.mark.docker
@pytest.mark.skipif(os.getenv("DS_LIVE_BATCH") != "1", reason="explicit paid batch opt-in required")
async def test_live_batch(tmp_path):
    modules = ["alpha", "beta", "gamma"]
    async with client(tmp_path, [*modules, "--allow-write", "--allow-tests"]) as (call, repo):
        tasks = [
            {
                "project_id": "demo",
                "task": f"First call run_tests to reproduce the failing case, then read {m}/calc.py, fix that function with apply_patch and run_tests again. Do not edit tests. Give the two exit codes.",
                "role": "developer",
                "mode": "write",
                "run_tests": True,
                "budget": 0.16,
                "allowed_paths": [m],
                "write_paths": [f"{m}/calc.py"],
            }
            for m in modules
        ]
        jobs = (await call("spawn_agents", tasks=tasks, user_request="请委派 DS"))["job_ids"]
        results = await asyncio.gather(*(wait(call, j) for j in jobs))
        assert len(set(jobs)) == 3 and len({r["workspace"] for r in results}) == 3
        assert max(r["started_at"] for r in results) < min(r["updated_at"] for r in results)
        for m, r in zip(modules, results):
            assert r["changed_files"] == [f"{m}/calc.py"]
            assert r["tests"][0]["exit_code"] == 1 and r["tests"][-1]["exit_code"] == 0
            patch = Path(r["diff_ref"]).read_text()
            assert f"+++ b/{m}/calc.py" in patch
            print(m, [t["exit_code"] for t in r["tests"]])
        await git(repo, "apply", "--check", *(r["diff_ref"] for r in results))
        assert not await git(repo, "status", "--porcelain")
