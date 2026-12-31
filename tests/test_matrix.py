import asyncio
import subprocess
import sys
from pathlib import Path

import pytest
from test_apple import NATIVE
from test_runtime import reply, service, task

from deepseek_agents.config import AppleProfile, Project, Target
from deepseek_agents.preflight import preflight
from deepseek_agents.security import atomic
from deepseek_agents.worktree import git


@pytest.mark.apple
@NATIVE
async def test_two_platforms(root):
    repo = root.parent / "pair"
    await asyncio.to_thread(
        subprocess.run,
        [sys.executable, str(Path(__file__).parents[1] / "scripts/matrix_example.py"), str(repo)],
        check=True,
    )
    for pid, scheme, platform in [
        ("phone", "Phone", "ios-simulator"),
        ("desktop", "Desktop", "macos"),
    ]:
        project = Project(
            path=repo,
            allowed_paths=["Sources/CoreKit", "Tests/CoreKitTests"],
            build_only=[scheme + ".xcodeproj"],
            verification_group="pair",
            apple=AppleProfile(
                entry=scheme + ".xcodeproj",
                platform=platform,
                scheme=scheme,
                test_bundle="CoreKitTests",
            ),
            allow_build=True,
            allow_write=True,
            allow_tests=True,
            share_with_deepseek=True,
        )
        atomic(root / f"projects/{pid}.json", project.model_dump_json().encode())
    targets = [Target(project_id=x) for x in ("phone", "desktop")]
    for complete in [False, True]:

        async def post(body, complete=complete):
            assert ".xcodeproj" not in str(body["messages"])
            step = len(body["messages"])
            if step == 2 or (step == 4 and complete):
                old, new = ("a + b", "a * b") if step == 2 else ("a - 1", "a + 1")
                return reply(
                    "apply_patch",
                    {"path": "Sources/CoreKit/Math.swift", "old_text": old, "new_text": new},
                )
            if step == 4 + 2 * complete:
                return reply("run_tests")
            return reply()

        s = service(root, post)
        try:
            for t in targets:
                report = await preflight(root, s.cfg, t.project_id)
                assert report["status"] == "test_candidate", report
            ids = s.spawn(
                [
                    task(
                        project_id="phone",
                        allowed_paths=project.allowed_paths,
                        write_paths=["Sources/CoreKit/Math.swift"],
                        mode="write",
                        run_tests=True,
                    )
                ],
                "委派 DS",
            )
            for _ in range(24):
                r = await s.wait(ids[0], 10)
                if r["status"] in ("succeeded", "failed"):
                    break
            assert r["status"] == "succeeded", (r["errors"], r["tests"])
            m = s.integrations
            pre = await m.inspect(ids, preview=True, targets=targets)
            assert pre["ok"], pre
            key = pre["preview_sha256"]
            await m.apply(key)
            for _ in range(24):
                result = await m.verify(key)
                if result["status"] != "verifying":
                    break
            assert result["verified"] == complete, result
            assert result["status"] == ("passed" if complete else "failed")
            checks = result["checks"]
            assert len(checks) == 2 and [c["tests_run"] for c in checks] == [2, 2], checks
            assert checks[0]["exit_code"] == 0 and (checks[1]["exit_code"] == 0) == complete
            assert not await git(repo, "status", "--porcelain")
            print(
                "dual",
                complete,
                [
                    (
                        x["platform"],
                        x["exit_code"],
                        x["tests_run"],
                        x.get("build_seconds"),
                        x.get("test_seconds"),
                    )
                    for x in checks
                ],
            )
        finally:
            await s.close()
