import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_runtime import finish, reply, service, task

from deepseek_agents import hosted, tart, ui_guest
from deepseek_agents.config import Project, Settings
from deepseek_agents.evidence import review
from deepseek_agents.scenario import inspect_plan, load_plan
from deepseek_agents.security import Denied, atomic
from deepseek_agents.worktree import Workspace, git


def isolation(dest):
    return {
        "destination": dest,
        "xcode": "Xcode 27.3",
        "simulator": None if dest == "macos" else "A" * 36,
        "virtual_mac": True,
        "private_console": True,
        "no_route": True,
        "no_shares": True,
    }


def fixture(dest, tests, broken=False, body=b""):
    probe = isolation(dest)
    device = (
        {"platform": "macOS"}
        if dest == "macos"
        else {
            "deviceId": probe["simulator"],
            "platform": "iOS Simulator",
            "deviceName": "iPhone 17",
        }
    )
    children = []
    failures = 0
    for test in tests:
        bundle, identifier = test.split("/", 1)
        fail = broken and test.endswith("Retry")
        node = {
            "nodeType": "Test Case",
            "nodeIdentifier": identifier + "()",
            "result": "Failed" if fail else "Passed",
        }
        if fail:
            failures += 1
            node["children"] = [{"nodeType": "Failure Message", "name": "private text DS_STEP_5"}]
        children.append(node)
    return {
        "probe": probe,
        "request": hashlib.sha256(body).hexdigest(),
        "exit": 65 if failures else 0,
        "summary": {
            "devicesAndConfigurations": [{"device": device}],
            "failedTests": failures,
            "skippedTests": 0,
            "expectedFailures": 0,
            "totalTestCount": len(tests),
            "passedTests": len(tests) - failures,
            "result": "Failed" if failures else "Passed",
        },
        "tests": {
            "devices": [device],
            "testNodes": [{"nodeType": "UI test bundle", "name": bundle, "children": children}],
        },
    }


@pytest.mark.parametrize(
    "fault",
    [
        "duplicate",
        "empty",
        "skip",
        "wrongDevice",
        "unexpected",
        "unit",
        "summary",
        "command",
        "unmarked",
        "differentRequest",
    ],
)
def test_rejects_partial_or_unrelated_results(fault):
    case = hosted.Case(id="click", destination="iphone", scheme="Desk", test="UI/A/testRetry")
    r = fixture("iphone", [case.test], True)
    bundle = r["tests"]["testNodes"][0]
    children = bundle["children"]
    request = r["request"]
    if fault == "duplicate":
        children *= 2
    elif fault == "empty":
        children.clear()
    elif fault == "skip":
        children[0]["result"] = "Skipped"
    elif fault == "wrongDevice":
        r["tests"]["devices"][0]["deviceId"] = "B" * 36
    elif fault == "unexpected":
        children[0]["nodeIdentifier"] = "A/testOther()"
    elif fault == "unit":
        bundle["nodeType"] = "Unit test bundle"
    elif fault == "summary":
        r["summary"]["failedTests"] = 0
    elif fault == "command":
        r["exit"] = 0
    elif fault == "unmarked":
        children[0]["children"][0]["name"] = "Automation unavailable"
    else:
        request = "0" * 64
    with pytest.raises(Denied):
        hosted.parse(r, [case], isolation("iphone"), request)


@pytest.mark.parametrize(
    "key", ["no_route", "no_shares", "private_console", "virtual_mac", "simulator"]
)
def test_probe_conditions(key):
    probe = isolation("macos")
    probe[key] = False
    with pytest.raises(Denied):
        hosted.check_probe(probe, "macos")


def test_guest_command_is_fixed(tmp_path):
    spec = {"project": "Sample.xcworkspace", "scheme": "Mobile", "tests": ["UI/A/testTap"]}
    cmd = ui_guest.command(spec, "B" * 36, tmp_path / "run.xcresult")
    assert "-only-testing:UI/A/testTap" in cmd and "-workspace" in cmd
    assert "platform=iOS Simulator,id=" + "B" * 36 in cmd
    assert "-allowProvisioningUpdates" not in cmd and "test" == cmd[-1]
    assert "platform=macOS,arch=arm64" in ui_guest.command(spec, None, tmp_path / "run.xcresult")


async def register(root):
    if not shutil.which("xcodegen"):
        pytest.skip("requires XcodeGen for the sample")
    app = root.parent / "Cards"
    await asyncio.to_thread(
        subprocess.run,
        [sys.executable, str(Path(__file__).parents[1] / "scripts/hosted_example.py"), str(app)],
        check=True,
    )
    local = ["App", "UITests", "Cards.xcodeproj"]
    _, pin = await load_plan(app, "HEAD", "hosted.json", "xcuitest", ["Shared"], local)
    p = Project(
        path=app,
        allowed_paths=["Shared"],
        build_only=local,
        validator="xcuitest",
        scenario="hosted.json",
        scenario_sha256=pin,
        allow_tests=True,
        allow_build=True,
        allow_write=True,
        share_with_deepseek=True,
    )
    atomic(root / "projects/demo.json", p.model_dump_json().encode())
    return p


def work():
    return task(
        allowed_paths=["Shared"],
        write_paths=["Shared/Selection.swift"],
        mode="write",
        run_tests=True,
    )


async def test_no_host_or_model_fallback(root):
    await register(root)

    async def post(_):
        pytest.fail("no paid call allowed")

    r = await finish(service(root, post), work())
    assert r["status"] == "failed" and "baseline" in str(r["errors"])
    assert not r["usage"]["requests"]
    info = await hosted.probe_vm(root, "iphone")
    assert not info["isolation_probe"] and not info["host_fallback"] and not info["executed"]


async def test_pinned_tests(root):
    p = await register(root)
    cfg = Settings.load(root)
    for data in ({"run_build": True}, {"write_paths": ["Shared"]}, {"allowed_paths": ["UITests"]}):
        with pytest.raises(Denied):
            work().model_copy(update=data).authorize(p, cfg)
    ws = Workspace(root, "id", p, work(), cfg)
    path = p.path / "UITests/CardUITests.swift"
    path.write_text("changed")
    await git(p.path, "add", "UITests")
    await git(
        p.path, "-c", "user.name=Demo", "-c", "user.email=demo@localhost", "commit", "-m", "changed"
    )
    await ws.prepare()
    with pytest.raises(Denied, match="scenario changed"):
        await inspect_plan(ws)


async def test_simulated_vm_lifecycle_and_repair(root, monkeypatch):
    p = await register(root)
    used = []
    removed = []

    @asynccontextmanager
    async def clone(_root, pin):
        assert pin == "f" * 64
        used.append(len(used))
        try:
            yield used[-1]
        finally:
            removed.append(used[-1])

    async def guest(base, name, dest, body=None):
        assert base == root / "hosted"
        if not body:
            return isolation(dest)
        d = json.loads(body)
        assert "UITests/CardUITests.swift" in d["files"] and "hosted.json" not in d["files"]
        broken = '        selected = "Blue"' in d["files"]["Shared/Selection.swift"]
        return fixture(dest, d["tests"], broken, body)

    monkeypatch.setattr(tart, "checked_pin", lambda _: "f" * 64)
    monkeypatch.setattr(tart, "clone", clone)
    monkeypatch.setattr(tart, "guest", guest)
    seq = iter(
        [
            reply("run_tests"),
            reply(
                "apply_patch",
                {
                    "path": "Shared/Selection.swift",
                    "old_text": '        selected = "Blue"\n',
                    "new_text": "",
                },
            ),
            reply("run_tests"),
            reply(),
        ]
    )

    async def post(body):
        assert not any(
            w in json.dumps(body)
            for w in (
                "private text",
                "UITests",
                "Cards.xcodeproj",
                "xcresult",
                "DS_STEP_",
                "hosted.json",
            )
        )
        return next(seq)

    s = service(root, post)
    try:
        ids = s.spawn([work()], "委派 DS")
        job = await s.wait(ids[0], 15)
        assert job["status"] == "succeeded", job["errors"]
        assert [(t["exit_code"], t["phase"], t["tests_run"]) for t in job["tests"]] == [
            (1, "full", 3),
            (0, "focused", 2),
            (0, "full", 3),
        ]
        key = (await s.integrations.inspect(ids, preview=True))["preview_sha256"]
        await s.integrations.apply(key)
        result = await s.integrations.verify(key, 15)
        assert result["verified"] and result["checks"][0]["tests_run"] == 3, result.get("error")
        assert not await git(p.path, "status", "--porcelain")
        assert used == removed and len(used) == 8
        run = result["checks"][0]["run_id"]
        assert review(root, run)["image"] == "tart:" + "f" * 64
        next((root / "evidence" / run).glob("*.xcresult.json")).write_text("altered")
        with pytest.raises(Denied, match="evidence changed"):
            review(root, run)
    finally:
        await s.close()


async def test_tart_cancel_disposes_only_claimed_clone(root, monkeypatch):
    calls = []
    vm = SimpleNamespace(returncode=None)

    async def call(base, *args, **kw):
        calls.append(args)
        if args[0] == "clone":
            (base / "store/vms" / args[-1]).mkdir(parents=True)
        if args[0] == "delete":
            (base / "store/vms" / args[-1]).rmdir()
        return 0, b"501\n"

    async def start(base, *args, fds):
        assert args[0] == "run" and set(tart.FLAGS) <= set(args)
        assert f"--net-fd={fds[0]}" in args and os.fstat(fds[0])
        assert not any(x.startswith(("--dir", "--net-bridged", "--vnc")) for x in args)
        assert "DEEPSEEK_API_KEY" not in tart.environment(base)
        return vm

    async def kill(p):
        assert p is vm
        p.returncode = -9

    monkeypatch.setattr(tart, "checked_pin", lambda root: "abc")
    monkeypatch.setattr(tart, "verify_binary", lambda base: None)
    monkeypatch.setattr(tart, "start", start)
    monkeypatch.setattr(tart, "call", call)
    monkeypatch.setattr(tart, "terminate", kill)
    with pytest.raises(asyncio.CancelledError):
        async with tart.clone(root, "abc") as name:
            raise asyncio.CancelledError
    assert vm.returncode == -9 and name.startswith("ds-ui-")
    assert calls[0] == ("clone", "ds-golden", name) and calls[-1] == ("delete", name)


@pytest.mark.apple
@pytest.mark.parametrize(("scheme", "platform"), [("Desk", "macos"), ("Mobile", "ios-simulator")])
async def test_real_ui_products_compile_only(root, scheme, platform):
    from deepseek_agents import apple
    from deepseek_agents.apple_cache import BuildCache
    from deepseek_agents.config import AppleProfile

    if not apple.capabilities()["xcodebuild"]:
        pytest.skip("requires Xcode")
    p = await register(root)
    profile = AppleProfile(
        entry="Cards.xcodeproj", scheme=scheme, platform=platform, compile_tests=True
    )
    compile_only = Project(
        path=p.path,
        allowed_paths=p.allowed_paths,
        build_only=p.build_only,
        apple=profile,
        allow_build=True,
        share_with_deepseek=True,
    )
    atomic(root / "projects/demo.json", compile_only.model_dump_json().encode())
    t = task(allowed_paths=["Shared"], run_build=True)
    cfg = Settings.load(root)
    t.authorize(compile_only, cfg)
    ws = Workspace(root, "compiler", compile_only, t, cfg)
    await ws.prepare()
    cache = ws.build_cache = BuildCache()
    try:
        result = await apple.run_apple(ws, tests=False)
        assert result["exit_code"] == 0 and result["build_for_testing_only"], result.get("output")
        products = Path(cache.scratch.name) / "job/dd/Build/Products"
        for target in [
            scheme + ".app",
            scheme + "UITests.xctest",
            scheme + "UITests-Runner.app",
            "*.xctestrun",
        ]:
            assert list(products.rglob(target)), target
    finally:
        cache.close()


def test_guest_guard_rejects_host_before_xcode(monkeypatch):
    calls = []

    def model(*cmd):
        calls.append(cmd)
        return "MacBookPro"

    monkeypatch.setattr(ui_guest, "query", model)
    with pytest.raises(SystemExit) as exc:
        ui_guest.guard("macos")
    assert exc.value.code == 77 and calls == [("/usr/sbin/sysctl", "-n", "hw.model")]


def test_baseline_drift_and_links(tmp_path):
    machine = tmp_path / "store/vms" / tart.GOLD
    machine.mkdir(parents=True)
    tool = tmp_path / tart.BIN
    tool.parent.mkdir(parents=True)
    for n in [tool, machine / "config.json", machine / "nvram.bin", machine / "disk.img"]:
        n.write_bytes(b"fixture")
        n.chmod(0o600)
    pin = tart.fingerprint(tmp_path)
    (machine / "disk.img").write_bytes(b"changed disk")
    assert tart.fingerprint(tmp_path) != pin
    (machine / "state.vzvmsave").touch()
    with pytest.raises(Denied):
        tart.fingerprint(tmp_path)
    (machine / "state.vzvmsave").unlink()
    tool.unlink()
    tool.symlink_to(machine / "config.json")
    with pytest.raises(Denied):
        tart.fingerprint(tmp_path)


async def test_bounded_transport_without_tart(tmp_path):
    tool = tmp_path / tart.BIN
    tool.parent.mkdir(parents=True)
    # Keep the oversized producer alive so the transport must enforce the limit
    # and terminate it, independently of how quickly the OS reaps a short command.
    tool.write_text(
        """#!/bin/sh
case $1 in
 echo) exec /bin/cat ;;
 large) /usr/bin/head -c 4194305 /dev/zero; exec /bin/sleep 10 ;;
 wait) exec /bin/sleep 10 ;;
esac
"""
    )
    tool.chmod(0o700)
    assert await tart.call(tmp_path, "echo", body=b"input" * 40000) == (0, b"input" * 40000)
    with pytest.raises(Denied, match="too large"):
        await tart.call(tmp_path, "large", timeout=5)
    with pytest.raises(TimeoutError):
        await tart.call(tmp_path, "wait", timeout=0.1)
