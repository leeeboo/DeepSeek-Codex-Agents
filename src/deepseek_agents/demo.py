"""CLI-only rehearsal. No supplied prompts, real projects, credentials or network."""

import asyncio
import json
import tempfile
from pathlib import Path

import httpx

from .config import Project, Task
from .provider import Provider
from .scheduler import Scheduler
from .security import atomic, private_dir, require
from .worktree import git

CONFIG = b"""
default_model = "offline"
concurrency = 2
day_cny = 1
job_cny = 0.2
max_rounds = 6
input_tokens = 100000
output_tokens = 10000
response_tokens = 1024
deadline = 60
parent_timeout = 15
http_timeout = 5
retries = 0
max_file_bytes = 8192
test_timeout = 5
pricing_date = "simulation"
[prices]
offline = [1, 1, 1]
"""
FIXES = {"sum": ("a - b", "a + b"), "product": ("a + b", "a * b")}


class Rehearsal(Provider):
    async def headers(self):
        return {}

    async def client(self):
        return httpx.AsyncClient(
            base_url="https://offline.invalid", trust_env=False, transport=httpx.MockTransport(play)
        )


def play(request):
    require("authorization" not in request.headers, "unexpected credentials")
    if request.url.path == "/models":
        return httpx.Response(200, json={"data": [{"id": "offline"}]})
    messages = json.loads(request.content)["messages"]
    name = messages[1]["content"].rsplit("Task ", 1)[-1]
    old, new = FIXES[name]
    path = name + ".py"
    steps = [("read_file", {"path": path})]
    if name == "sum":
        steps.append(("ask_parent", {"question": "Should sum add both arguments?"}))
    steps.append(("apply_patch", {"path": path, "old_text": old, "new_text": new}))
    index = (len(messages) - 2) // 2
    msg = {"role": "assistant", "content": "Offline rehearsal"}
    if index < len(steps):
        tool, args = steps[index]
        msg["tool_calls"] = [
            {
                "type": "function",
                "id": f"call{index}",
                "function": {"name": tool, "arguments": json.dumps(args)},
            }
        ]
    return httpx.Response(
        200,
        json={
            "model": "offline",
            "usage": {"prompt_tokens": 20, "completion_tokens": 10},
            "choices": [
                {"message": msg, "finish_reason": "tool_calls" if index < len(steps) else "stop"}
            ],
        },
    )


def source(expr):
    return f"def calculate(a, b):\n    return {expr}\n"


async def rehearse():
    with tempfile.TemporaryDirectory(prefix="ds-rehearsal-") as directory:
        base = Path(directory).resolve()
        repo = private_dir(base / "fixture")
        root = private_dir(base / "state")
        await git(repo, "init", "--template=", "-b", "main")
        for name, (old, _) in FIXES.items():
            (repo / f"{name}.py").write_text(source(old))
        await git(repo, "add", "--", "sum.py", "product.py")
        await git(
            repo,
            "-c",
            "user.name=Example",
            "-c",
            "user.email=example@localhost",
            "commit",
            "-m",
            "Offline fixture",
        )
        atomic(root / "config.toml", CONFIG)
        paths = [f"{name}.py" for name in FIXES]
        fixture = Project(
            path=repo, allowed_paths=paths, allow_write=True, share_with_deepseek=True
        )
        atomic(private_dir(root / "projects") / "demo.json", fixture.model_dump_json().encode())
        # Fail closed even if the scheduler gains another provider path.
        service = Scheduler(root, httpx.MockTransport(play))
        service.provider = Rehearsal(root, service.store, service.cfg)
        try:
            tasks = [
                Task(
                    project_id="demo",
                    task=name,
                    mode="write",
                    allowed_paths=[path],
                    write_paths=[path],
                )
                for name, path in zip(FIXES, paths)
            ]
            # A fixed test fixture, never a user authorization or an MCP tool.
            jobs = service.spawn(tasks, "委派 DS")
            question = (await service.wait(jobs[0], 15))["pending_question"]
            service.parent.answer(jobs[0], question["question_id"], "Yes, add both arguments.")
            results = await asyncio.gather(*(service.wait(j, 15) for j in jobs))
            require(all(r["status"] == "succeeded" for r in results), "fixture did not finish")
            manager = service.integrations
            check = await manager.inspect(jobs)
            require(check["ok"] and not check["conflicts"], "unexpected conflict")
            preview = await manager.inspect(jobs, preview=True)
            require(
                preview["ok"] and preview["diff_sha256"] == check["diff_sha256"], "preview changed"
            )
            result = await manager.apply(preview["preview_sha256"])
            combined = Path(result["workspace"])
            for name, (old, new) in FIXES.items():
                path = f"{name}.py"
                require((repo / path).read_text() == source(old), "original modified")
                require((combined / path).read_text() == source(new), "unexpected integration")
            return {
                "mode": "offline",
                "simulated": ["model", "parent reply", "token usage"],
                "jobs": [r["status"] for r in results],
                "questions_answered": 1,
                "conflicts": [],
                "integrated": sorted(result["changed_files"]),
                "original_unchanged": True,
                "actual_cny": 0,
            }
        finally:
            await service.close()
