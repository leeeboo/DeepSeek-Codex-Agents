import asyncio
import json
import os
import sys
from pathlib import Path

import pytest
from test_parent import terminal
from test_runtime import reply, service, task

from deepseek_agents.config import Project, Settings
from deepseek_agents.evidence import copy_bundle, matches, release_report, review
from deepseek_agents.scenario import IMAGES, command, load_plan
from deepseek_agents.security import Denied, atomic
from deepseek_agents.tools import Tools
from deepseek_agents.worktree import Workspace, git


async def register(root, kind):
    folder = root.parent / "fixture"
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        str(Path(__file__).parents[1] / "scripts/interaction_example.py"),
        kind,
        str(folder),
    )
    assert not await proc.wait()
    _, pin = await load_plan(folder, "HEAD", "cases.json", kind, ["app"])
    p = Project(
        path=folder,
        allowed_paths=["app"],
        allow_write=True,
        allow_tests=True,
        validator=kind,
        scenario="cases.json",
        scenario_sha256=pin,
        share_with_deepseek=True,
    )
    atomic(root / "projects/demo.json", p.model_dump_json().encode())
    if kind == "browser":
        path = Path(os.environ.get("DS_TEST_CORE", "/missing"))
        if not path.is_file():
            pytest.skip("supply pinned browser archive via DS_TEST_CORE")
        atomic(root / "playwright-core-1.66.1.tgz", path.read_bytes())
    return p


@pytest.mark.docker
@pytest.mark.parametrize(
    "kind,filename,old,new",
    [
        ("node-cli", "total.js", "a - b", "a + b"),
        ("python-cli", "total.py", "sum(values) + 1", "sum(values)"),
        ("browser", "app.js", "onclick=()=>{selection='';", "onclick=()=>{"),
    ],
)
async def test_repair_and_offline_integration(root, kind, filename, old, new):
    p = await register(root, kind)
    sequence = iter(
        [
            reply("run_tests"),
            reply("apply_patch", {"path": "app/" + filename, "old_text": old, "new_text": new}),
            reply("run_tests"),
            reply(),
        ]
    )

    async def post(body):
        raw = json.dumps(body)
        assert not any(
            x in raw
            for x in [
                "source_sha256",
                "run_id",
                "jpg_sha256",
                "ariaSnapshot",
                "cases.json",
                "Selected: River",
                "pencils",
            ]
        )
        return next(sequence)

    s = service(root, post)
    try:
        ids = s.spawn(
            [
                task(
                    mode="write",
                    allowed_paths=["app"],
                    write_paths=["app/" + filename],
                    run_tests=True,
                )
            ],
            "委派 DS",
        )
        for _ in range(8):
            r = await s.wait(ids[0], 12)
            if r["status"] in ("failed", "succeeded"):
                break
        assert r["status"] == "succeeded", r["errors"]
        assert [(x["exit_code"], x["phase"]) for x in r["tests"]] == [
            (1, "full"),
            (0, "focused"),
            (0, "full"),
        ]
        first, focus, last = r["tests"]
        assert focus["tests_run"] == len(first["failed_cases"])
        assert focus["source_sha256"] == last["source_sha256"] != first["source_sha256"]
        info = review(root, last["run_id"])
        assert info["patch_sha256"] == r["diff_sha256"]
        m = s.integrations
        pre = await m.inspect(ids, preview=True)
        assert pre["ok"]
        key = pre["preview_sha256"]
        await m.apply(key)
        res = await m.verify(key, 15)
        assert res["verified"] and res["checks"][0]["tests_run"] == (
            4 if kind == "browser" else 3
        ), res.get("error")
        assert res["checks"][0]["source_sha256"] == last["source_sha256"]
        assert not await git(p.path, "status", "--porcelain")
        if kind == "browser":
            assert {x["engine"] for x in info["cases"]} == {"chromium", "webkit"}
            jpg = root / "evidence" / last["run_id"] / "tablet_retry.jpg"
            jpg.write_bytes(b"untrusted")
            with pytest.raises(Denied, match="evidence changed"):
                review(root, last["run_id"])
        (root / "projects/demo.json").unlink()
        with pytest.raises(Denied):
            review(root, last["run_id"])
    finally:
        await s.close()


@pytest.mark.docker
async def test_repeat_stops_same_job(root):
    await register(root, "node-cli")
    calls = []

    async def post(body):
        calls.append(body)
        return reply("run_tests")

    s = service(root, post)
    try:
        j = s.spawn([task(allowed_paths=["app"], run_tests=True)], "委派 DS")[0]
        r = await terminal(s, j)
        assert (
            len(calls) == 2
            and r["status"] == "failed"
            and "repeated failure or repair limit" in r["errors"]
        )
    finally:
        await s.close()


async def test_locked_inputs_and_command(root, monkeypatch):
    p = await register(root, "node-cli")
    cfg = Settings.load(root)
    t = task(mode="write", allowed_paths=["app"], write_paths=["app/total.js"], run_tests=True)
    w = Workspace(root, "lock", p, t, cfg)
    await w.prepare()
    tools = Tools(w)
    with pytest.raises(Denied, match="reproduce"):
        await tools.call(
            "apply_patch", json.dumps({"path": "app/total.js", "old_text": "a", "new_text": "b"})
        )
    with pytest.raises(Denied):
        await w.read("cases.json")
    with pytest.raises(Denied):
        t.model_copy(update={"write_paths": ["cases.json"]}).authorize(p, cfg)
    with pytest.raises(Denied):
        await load_plan(p.path, "HEAD", "cases.json", "node-cli", ["app", "cases.json"])
    # Exercise both paths without depending on a local engine or starting a container.
    with monkeypatch.context() as probe:
        probe.setattr(os, "access", lambda path, mode: path == "/usr/local/bin/docker")
        probe.setattr(Path, "is_socket", lambda path: False)
        with pytest.raises(Denied, match="Docker socket unavailable"):
            command(w, "x", IMAGES["node-cli"], 30)
        probe.setattr(Path, "is_socket", lambda path: path == Path("/var/run/docker.sock"))
        args = command(w, "x", IMAGES["node-cli"], 30)
    assert args[args.index("--host") + 1] == "unix:///var/run/docker.sock"
    assert all(
        x in args
        for x in (
            "--read-only",
            "--network",
            "none",
            "--cap-drop",
            "ALL",
            "no-new-privileges",
            "65534:65534",
            "never",
        )
    )
    assert not {"--volume", "-v", "--privileged", "--mount"}.intersection(args)


@pytest.mark.parametrize(
    "change",
    [
        {"skipped": 1},
        {"tests_run": 0},
        {"finish": 200},
        {"start": 0},
        {"scheme": "Other"},
        {"devices": [{"platform": "iOS Simulator", "modelName": "iPhone"}]},
        {"targets": ["wrong"]},
    ],
)
def test_apple_stale_and_wrong_platform(change):
    grant = {"issued": 1, "target": "Tests", "scheme": "App", "destination": "ipad"}
    report = {
        "scheme": "App",
        "targets": ["Tests"],
        "devices": [{"platform": "iOS Simulator", "modelName": "iPad Pro"}],
        "tests_run": 1,
        "cases": ["testA"],
        "skipped": 0,
        "start": 2,
        "finish": 5,
    }
    assert matches(grant, report, 6)
    assert not matches(grant, report | change, 6)
    assert not matches(grant, report, 86402)


def test_release_channels_and_symlinks(tmp_path):
    records = tmp_path / "records.json"
    base = {"commit": "a" * 40, "build": "70"}
    records.write_text(
        json.dumps(
            [
                base | {"kind": "xcode_cloud", "status": "passed"},
                base | {"kind": "testflight", "status": "distributed", "group": "Pilot"},
                base | {"kind": "device", "build": "71", "status": "passed"},
            ]
        )
    )
    report = release_report(records, base["commit"], "70", "Beta")
    assert report["channels"]["device"] == report["channels"]["testflight"] == "unverified"
    assert report["channels"]["xcode_cloud"] == "passed" and not report["online_verified"]
    bundle = tmp_path / "App.xcresult"
    bundle.mkdir()
    (bundle / "Info.plist").symlink_to(records)
    with pytest.raises(Denied):
        copy_bundle(bundle, tmp_path / "unsafe")
