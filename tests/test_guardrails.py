import json
from pathlib import Path

import pytest
from test_runtime import reply, service, task
from test_scenarios import register

from deepseek_agents.config import AppleProfile
from deepseek_agents.native import probe, verify_cases
from deepseek_agents.regression import compare, targets
from deepseek_agents.security import Denied
from deepseek_agents.worktree import git


def fail(name, step):
    return {"exit_code": 1, "failed_cases": [name], "failed_steps": {name: step}}


def test_previous_failure_is_not_a_new_regression():
    a = fail("retry", 4)
    assert compare([a, a]) == ([], True)
    assert compare([a, fail("retry", 2)]) == (["retry"], False)
    assert compare([a, fail("retry", 5)]) == ([], False)
    assert compare([a, fail("retry", 2), a]) == ([], True)
    assert compare([a, fail("export", 1)]) == (["export"], False)
    assert targets([a, fail("export", 1), a]) == ["retry", "export"]


@pytest.mark.parametrize("broken", ["missing", "skipped", "duplicate", "failed", "wrong"])
def test_control_case_evidence(broken):
    ok = "Test Case '-[Suite.Check testRetry]' started.\nTest Case '-[Suite.Check testRetry]' passed (0.01 seconds).\n"
    expected = ["Check/testRetry"]
    assert verify_cases("Suite", ok, expected)
    bad = {"duplicate": ok + ok, "missing": "", "wrong": ok.replace("Suite", "Other")}.get(
        broken, ok.replace("passed", broken)
    )
    assert not verify_cases("Suite", bad, expected)


@pytest.mark.parametrize(
    "change",
    [
        {"control_device": "ipad"},
        {"control_cases": []},
        {"control_cases": ["Check/testA", "Check/testA"]},
        {"compile_tests": True},
        {"additional_schemes": {"Second": ["Suite"]}},
    ],
)
def test_invalid_control_profile(change):
    settings = {
        "entry": "Demo.xcodeproj",
        "platform": "macos",
        "scheme": "Demo",
        "test_bundle": "Suite",
        "control_cases": ["Check/testRetry"],
        "control_device": "macos",
    }
    with pytest.raises(ValueError):
        AppleProfile(**(settings | change))


async def test_forbid_native_device_and_fail_closed(monkeypatch):
    with pytest.raises(Denied):
        await probe("booted")

    async def unavailable(timeout):
        raise Denied("blocked")

    monkeypatch.setattr("deepseek_agents.native.mac_probe", unavailable)
    with pytest.raises(Denied, match="blocked"):
        await probe("macos")


@pytest.mark.docker
@pytest.mark.parametrize("kind", ["browser", "browser-empty", "node-cli"])
async def test_reject_regression_restore_repair_same_job(root, kind):
    empty = kind == "browser-empty"
    if empty:
        kind = "browser"
    p = await register(root, kind)
    if kind == "browser":
        path = "app/app.js"
        fixed = ("onclick=()=>{selection='';", "onclick=()=>{")
        expected = ["phone_retry", "tablet_retry"]
    else:
        path = "app/total.js"
        fixed = ("a - b", "a + b")
        expected = ["empty"]
    original = (p.path / path).read_text()

    def patch(pair):
        return reply("apply_patch", {"path": path, "old_text": pair[0], "new_text": pair[1]})

    first = []
    if empty:
        expected = ["empty_retry"]
        first.append(patch((fixed[0], fixed[1] + "if(selection)")))
    elif kind == "browser":
        # Replay the v1.0.0 worker's exact two changes. It fixed retry but lost the first state.
        first = [
            patch(
                (
                    """  selection=(await file.text()).trim();
  $('#state').textContent=first?'Retry import':'Selected: '+selection;""",
                    """  let text='';
  try {
    text=(await file.text()).trim();
  } catch(err) {
    $('#state').textContent=first?'Retry import':'Selected: '+text;
    return;
  }
  selection=text;
  $('#state').textContent='Selected: '+selection;""",
                )
            ),
            patch(fixed),
        ]
    else:
        first.append(patch(fixed))
        first.append(patch(("console.log(values", "console.log(!values.length ? 1 : values")))
    sequence = iter(
        [
            reply("run_tests"),
            *first,
            reply("run_tests"),
            reply("read_file", {"path": path}),
            patch(fixed),
            reply("run_tests"),
            reply(),
        ]
    )
    posts = []

    async def post(body):
        posts.append(body)
        return next(sequence)

    s = service(root, post)
    try:
        j = s.spawn(
            [task(mode="write", allowed_paths=["app"], write_paths=[path], run_tests=True)],
            "委派 DS",
        )[0]
        for _ in range(12):
            r = await s.wait(j, 10)
            if r["status"] in ("failed", "succeeded"):
                break
        assert r["status"] == "succeeded", r["errors"]
        assert r["tests"][-1]["phase"] == "full" and r["tests"][-1]["tests_run"] == (
            4 if kind == "browser" else 3
        )
        reg = next(t for t in r["tests"] if t.get("rolled_back"))
        assert reg["regressions"] == expected
        if empty:
            assert reg["phase"] == "full" and reg["failed_steps"] == {"empty_retry": 4}
            assert r["tests"][-2]["tests_run"] == 3
        elif kind == "browser":
            assert reg["failed_steps"] == dict.fromkeys(expected, 2)
        else:
            assert r["tests"][-2]["tests_run"] == 3
        assert (Path(r["workspace"]) / path).read_text() == original.replace(*fixed)
        assert not await git(p.path, "status", "--porcelain")
        assert "Candidate reverted" in json.dumps(posts[-1])
        assert not any(
            k in json.dumps(posts)
            for k in (
                "receipt_sha256",
                "source_sha256",
                "cases.json",
                "jpg_sha256",
                "Selected: River",
            )
        )
        result = await s.integrations.inspect([j], preview=True)
        assert result["ok"], result
        rejected = root / "evidence" / reg["run_id"] / "rejected.patch"
        assert rejected.is_file()
        if kind == "browser":
            import hashlib

            assert hashlib.sha256(rejected.read_bytes()).hexdigest() == (
                "ec0b65cf35ed1a33fca635933d532f30a8b47fc605b066826b6125b43f44e0db"
                if empty
                else "f905d94ee53bfb133fc2b8a0bf51cb3c0092e4e2c62654531d76a718c082f833"
            )
        if empty:
            key = result["preview_sha256"]
            await s.integrations.apply(key)
            final = await s.integrations.verify(key, 15)
            assert final["verified"] and final["checks"][0]["tests_run"] == 4
        rejected.write_text("tampered")
        assert not (await s.integrations.inspect([j], preview=True))["ok"]
    finally:
        await s.close()
