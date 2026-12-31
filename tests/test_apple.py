import asyncio
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_runtime import reply, service

from deepseek_agents import apple
from deepseek_agents.apple_process import check_space, environment, process
from deepseek_agents.config import AppleProfile, Project, Settings, Task
from deepseek_agents.security import Denied, atomic, safe_text
from deepseek_agents.tools import Tools
from deepseek_agents.worktree import Workspace, git

BASE = Path(__file__).resolve().parents[1]
SWIFT = ["Package.swift", "Sources", "Tests"]
XCODE = ["Example.xcodeproj", "App", "MathKit", "MathKitTests"]
NATIVE = pytest.mark.skipif(
    not apple.capabilities()["xcodebuild"], reason="requires macOS and full Xcode"
)


def profile(kind):
    if kind == "swift":
        return AppleProfile(entry="Package.swift")
    return AppleProfile(
        entry="Example.xcworkspace" if kind == "mac" else "Example.xcodeproj",
        platform="macos" if kind == "mac" else "ios-simulator",
        scheme="Example",
        test_bundle="MathKitTests",
    )


def register(root, kind, repo=None):
    paths = SWIFT if kind == "swift" else XCODE + (["Example.xcworkspace"] if kind == "mac" else [])
    p = Project(
        path=repo or Project.load(root, "demo").path,
        allowed_paths=paths,
        apple=profile(kind),
        allow_build=True,
        allow_tests=True,
        allow_write=True,
        share_with_deepseek=True,
    )
    atomic(root / f"projects/{kind}.json", p.model_dump_json().encode())
    return p


def task(kind, p, **args):
    return Task(project_id=kind, allowed_paths=p.allowed_paths, task="verify repair", **args)


@pytest.mark.parametrize(
    "overrides",
    [
        {"entry": "../project.xcodeproj"},
        {"entry": "/tmp/Package.swift"},
        {"scheme": "-help"},
        {"scheme": "x\nbuild"},
        {"scheme": "dev; echo"},
        {"test_bundle": "../Target"},
        {"platform": "iphoneos"},
        {"entry": "Package.swift", "platform": "ios-simulator"},
        {"entry": "Xcode.swift"},
        {"destination": "iPhone"},
        {"args": ["-allowProvisioningUpdates"]},
    ],
)
def test_pinned_profile(overrides):
    with pytest.raises(ValidationError):
        AppleProfile(**({"entry": "Sample.xcodeproj", "scheme": "Run"} | overrides))


def test_authority_is_opt_in(root):
    legacy = Project.load(root, "demo")
    cfg = Settings.load(root)
    with pytest.raises(Denied, match="build not authorized"):
        task("demo", legacy, run_build=True).authorize(legacy, cfg)
    p = register(root, "ios")
    with pytest.raises(Denied, match="write_paths"):
        task("ios", p, mode="write").authorize(p, cfg)
    with pytest.raises(Denied, match="entry outside"):
        Task(project_id="ios", task="a", allowed_paths=["App"], run_tests=True).authorize(p, cfg)
    with pytest.raises(ValidationError):
        Project.model_validate(p.model_dump() | {"allow_build": False})
    with pytest.raises(ValidationError):
        Project.model_validate(
            p.model_dump() | {"apple": {"entry": "Example.xcodeproj", "scheme": "Example"}}
        )
    with pytest.raises(Denied, match="tests not authorized"):
        task("ios", p, run_tests=True).authorize(p.model_copy(update={"allow_tests": False}), cfg)
    # Read-only jobs never gain implicit native execution by naming an Apple project.
    ws = Workspace(root, "q", p, task("ios", p), cfg)
    assert {d["function"]["name"] for d in Tools(ws).definitions} == {
        "list_files",
        "read_file",
        "search_code",
    }


async def test_argv_and_metadata_denied(root):
    p = register(root, "swift")
    ws = Workspace(
        root,
        "q",
        p,
        task("swift", p, mode="write", write_paths=p.allowed_paths, run_build=True),
        Settings.load(root),
    )
    ws.path = root
    ws.ready = True
    for name in [
        "Package.swift",
        "Sources/package@swift-6.0.swift",
        "Sources/Build.sh",
        "Sources/N.xcodeproj/a.swift",
    ]:
        with pytest.raises(Denied, match="limited to Swift|sensitive or binary"):
            await ws.patch(name, "", "ignored")
    tools = Tools(ws)
    for name, args in [
        ("run_build", '{"args":"-allowProvisioningUpdates"}'),
        ("run_tests", "{}"),
        ("shell", "{}"),
    ]:
        with pytest.raises(Denied):
            await tools.call(name, args)
    with pytest.raises(Denied, match="not authorized"):
        await apple.run_apple(ws, tests=True)


def test_fixed_commands_and_clean_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy")
    monkeypatch.setenv("DYLD_INSERT_LIBRARIES", "untrusted")
    assert "DEEPSEEK_API_KEY" not in environment(tmp_path)
    assert "DYLD_INSERT_LIBRARIES" not in environment(tmp_path)
    for kind in ("mac", "ios"):
        rules, _, args = apple.build_command(tmp_path, profile(kind), True)
        assert "CODE_SIGNING_ALLOWED=NO" in args and "build-for-testing" in args
        assert (
            "-allowProvisioningUpdates" not in args and "-disableAutomaticPackageResolution" in args
        )
        assert "-workspace" in args if kind == "mac" else "generic/platform=iOS Simulator" in args
        assert "(deny default)" in rules and "network-outbound" not in rules
        assert 'process-exec* (literal "/bin/sh")' not in rules
    rules, _, args = apple.build_command(tmp_path, profile("swift"), False)
    assert args[0].name == "swift-build" and "(deny default)" in rules


@pytest.mark.parametrize(
    "value",
    [
        "PBXShellScriptBuildPhase",
        "XCRemoteSwiftPackageReference",
        ' .package(url: "https://example.invalid")',
        "<ExecutionAction",
        "PBXLegacyTarget",
        "PBXBuildRule",
        ".plugin(",
    ],
)
def test_unsafe_build_inputs(value):
    assert apple.FORBIDDEN.search(value)


def test_regressions(tmp_path):
    dump = "error: no bundle\nDisplaying process arguments and environment for debugging purposes:\nEnvironment: {\nerror: arbitrary_sensitive_value\n}"
    assert apple.diagnostics(dump, tmp_path) == "error: no bundle"
    with pytest.raises(Denied):
        safe_text("LTAI" + "0" * 20)
    with pytest.raises(Denied):
        safe_text('"CLOUD_ACCESS_KEY_SECRET" = "synthetic-only"')
    assert apple.test_count("Executed 0 tests, with 0 failures") == 0
    assert apple.test_count("Executed 1 test, with 1 test skipped and 0 failures") == 0
    assert (
        apple.test_count(
            "Executed 2 tests, with 0 failures\nTest run with 3 tests in 2 suites passed"
        )
        == 5
    )
    assert apple.test_count("Test run with 1 test passed") == 1
    root = Path("/private/tmp/ds-apple-unit/job")
    out = apple.diagnostics(
        "/tmp/ds-apple-unit/job/source/F.swift:4:3: error: /Users/demo/data api_key=example", root
    )
    assert "F.swift:4:3" in out and all(
        x not in out for x in ["demo", "example", "ds-apple", "/Users"]
    )
    (tmp_path / "one").write_text("test")
    (tmp_path / "link").symlink_to(Path.home())
    with pytest.raises(Denied, match="file limit"):
        check_space(tmp_path, max_entries=1)
    with pytest.raises(Denied, match="size limit"):
        check_space(tmp_path, max_bytes=1)


def test_hosted_products_and_links_refused(tmp_path):
    products = tmp_path / "dd/Build/Products"
    products.mkdir(parents=True)
    plan = products / "one.xctestrun"
    record = {
        "TestBundlePath": "__TESTROOT__/Debug/MathKitTests.xctest",
        "TestHostPath": "__TESTROOT__/Debug/Example.app/Example",
    }
    plan.write_bytes(plistlib.dumps({"Test": record}))
    with pytest.raises(Denied, match="hostless"):
        apple.test_product(tmp_path, profile("mac"))
    plan.unlink()
    plan.symlink_to(tmp_path / "missing")
    with pytest.raises(Denied, match="linked"):
        apple.test_product(tmp_path, profile("mac"))


async def test_outdated_or_failed_build_cannot_pass(root, monkeypatch):
    p = register(root, "swift")

    # Use a provider double for the loop only. The Git worktree and edit are real.
    async def fake(ws, tests):
        return {"exit_code": 0}

    monkeypatch.setattr(apple, "run_apple", fake)
    replies = iter(
        [
            reply("run_build"),
            reply(
                "apply_patch", {"path": "Sources/a.swift", "old_text": "", "new_text": "let n = 1"}
            ),
            reply(),
        ]
    )

    async def handler(_):
        return next(replies)

    s = service(root, handler)
    job = s.spawn(
        [task("swift", p, mode="write", write_paths=["Sources"], run_build=True)], "委派 DS"
    )[0]
    result = await s.wait(job, 10)
    await s.close()
    assert result["errors"] == ["build not run after final edit"]
    assert len(result["builds"]) == 1 and not result["tests"]


async def test_cancel_terminates_separate_groups(tmp_path):
    if sys.platform != "darwin":
        pytest.skip("macOS process tree")
    child = tmp_path / "pid"
    script = "import subprocess, time; p=subprocess.Popen(['/bin/sleep','60'],start_new_session=True); open('pid','w').write(str(p.pid)); time.sleep(60)"
    t = asyncio.create_task(process([sys.executable, "-I", "-c", script], tmp_path, {}))
    try:
        async with asyncio.timeout(6):
            while not child.exists() or not child.read_text():
                await asyncio.sleep(0.02)
        pid = int(child.read_text())
    finally:
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
    for _ in range(80):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        await asyncio.sleep(0.03)
    pytest.fail("orphaned command group")


async def synthetic(root, kind):
    if kind != "swift" and not shutil.which("xcodegen"):
        pytest.skip("XcodeGen only needed to generate synthetic example")
    repo = root.parent / kind
    await asyncio.to_thread(
        subprocess.run,
        [sys.executable, str(BASE / "scripts/apple_example.py"), kind, str(repo)],
        check=True,
        capture_output=True,
    )
    return register(root, kind, repo.resolve())


@pytest.mark.apple
@NATIVE
@pytest.mark.parametrize("kind", ["swift", "mac", "ios"])
async def test_real_apple_repair_with_mock_provider(root, kind, monkeypatch):
    if kind == "ios" and not apple.capabilities()["ios_standalone_tools"]:
        pytest.skip("standalone iOS Simulator requires Apple silicon and a runtime")
    p = await synthetic(root, kind)
    prefix = "Sources/" if kind == "swift" else ""
    source = prefix + "MathKit/Math.swift"
    old, new = {"swift": ("a - b", "a + b"), "ios": ("a + b", "a * b"), "mac": ("b - a", "a - b")}[
        kind
    ]
    # The only additional file is a non-secret local sentinel, never used in a paid test.
    monkeypatch.setenv("DS_TEST_SENTINEL", "unavailable")
    with tempfile.TemporaryDirectory(dir="/private/tmp") as outside:
        witness = Path(outside) / "marker"
        witness.write_text("unchanged")
        testpath = ("Tests/" if kind == "swift" else "") + "MathKitTests/MathTests.swift"
        with (p.path / testpath).open("a") as f:
            f.write(f"""
import Darwin
extension MathTests {{
    func testIsolation() {{
        let file = "{witness}"
        XCTAssertEqual(open(file, O_RDONLY), -1)
        XCTAssertEqual(errno, EPERM)
        XCTAssertEqual(open(file, O_WRONLY), -1)
        XCTAssertEqual(errno, EPERM)
        XCTAssertNil(getenv("DS_TEST_SENTINEL"))
        XCTAssertNil(getenv("DEEPSEEK_API_KEY"))
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        var addr = sockaddr_in()
        addr.sin_family = sa_family_t(AF_INET)
        addr.sin_port = UInt16(9).bigEndian
        addr.sin_addr.s_addr = inet_addr("127.0.0.1")
        let rc = withUnsafePointer(to: &addr) {{ p in
            p.withMemoryRebound(to: sockaddr.self, capacity: 1) {{
                connect(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }}
        }}
        let err = errno
        XCTAssertEqual(rc, -1)
        XCTAssertEqual(err, EPERM)
        close(fd)
    }}
}}
""")
        await git(p.path, "add", testpath)
        await git(
            p.path,
            "-c",
            "user.name=Example",
            "-c",
            "user.email=example@localhost",
            "commit",
            "-m",
            "在限定快照内执行权限检查",
        )
        responses = iter(
            [
                reply("run_tests"),
                reply("read_file", {"path": source}),
                reply("apply_patch", {"path": source, "old_text": old, "new_text": new}),
                reply("run_tests"),
                reply(),
            ]
        )

        async def handler(body):
            return next(responses)

        s = service(root, handler)
        t = task(
            kind,
            p,
            mode="write",
            write_paths=[source],
            run_tests=True,
            test_filter="MathKitTests.MathTests/testArithmetic",
        )
        job = s.spawn([t], "委派 DS")[0]
        try:
            async with asyncio.timeout(270):
                while (await s.wait(job, 15))["status"] in {"running", "queued"}:
                    pass
            result = s.store.result(job)
        finally:
            await s.close()
        assert result["status"] == "succeeded", (
            result["errors"],
            result["tests"],
            result["clean_checks"],
        )
        assert [x["exit_code"] for x in result["tests"]] == [1, 0]
        assert all(x["tests_run"] == 1 for x in result["tests"])
        assert [x["build_mode"] for x in result["tests"]] == ["clean", "incremental"]
        assert len(result["clean_checks"]) == 1
        clean = result["clean_checks"][0]
        assert clean["build_mode"] == "clean" and not clean["test_filter"]
        assert clean["tests_run"] == 3 and clean["exit_code"] == 0
        print(
            kind,
            [
                (x["build_mode"], x.get("tests_run"), x["elapsed_seconds"])
                for x in result["tests"] + [clean]
            ],
        )
        assert "XCTAssertEqual failed" in result["tests"][0]["output"]
        assert result["changed_files"] == [source] and old in (p.path / source).read_text()
        assert not await git(p.path, "status", "--porcelain")
        assert witness.read_text() == "unchanged"


@pytest.mark.apple
@NATIVE
async def test_actual_compiler_error_then_clean_build(root):
    p = await synthetic(root, "swift")
    name = "Sources/MathKit/Math.swift"
    t = task("swift", p, mode="write", write_paths=[name], run_build=True)
    ws = Workspace(root, "compiler", p, t, Settings.load(root))
    await ws.prepare()
    await ws.materialize()
    await ws.patch(name, "a - b", "unknownValue")
    failure = await apple.run_apple(ws, tests=False)
    assert failure["exit_code"] and "unknownValue" in failure["output"]
    await ws.patch(name, "unknownValue", "a + b")
    result = await apple.run_apple(ws, tests=False)
    assert result["exit_code"] == 0
    ws.cfg.apple_timeout = 1
    assert (await apple.run_apple(ws, tests=False))["exit_code"] == 124


@pytest.mark.apple
@NATIVE
async def test_swift_testing_only(root):
    p = await synthetic(root, "swift")
    test = "Tests/MathKitTests/MathTests.swift"
    t = task("swift", p, mode="write", write_paths=[test], run_tests=True)
    ws = Workspace(root, "swift-testing", p, t, Settings.load(root))
    await ws.prepare()
    await ws.materialize()
    await ws.patch(
        test,
        await ws.read(test),
        """import Testing
@testable import MathKit

@Test func zero() { #expect(sumPair(0, 0) == 0) }
""",
    )
    result = await apple.run_apple(ws, tests=True)
    assert result["exit_code"] == 0 and result["tests_run"] == 1, result


@pytest.mark.apple
@NATIVE
async def test_cancelling_native_build_via_scheduler(root, monkeypatch):
    from deepseek_agents import apple_process

    p = await synthetic(root, "swift")
    launched = asyncio.Event()
    roots = []
    real = apple_process.process

    async def capture(*args, **kw):
        roots.append(kw["monitor"])
        launched.set()
        return await real(*args, **kw)

    monkeypatch.setattr(apple_process, "process", capture)

    async def post(_):
        return reply("run_build")

    s = service(root, post)
    j = s.spawn([task("swift", p, run_build=True)], "委派 DS")[0]
    try:
        await asyncio.wait_for(launched.wait(), 10)
        await asyncio.sleep(0.5)
        assert s.store.cancel(j) == "cancelling"
        result = await s.wait(j, 10)
        assert result["status"] == "cancelled"
        assert roots and all(not r.parent.exists() for r in roots)
    finally:
        await s.close()


async def test_never_promote_empty_success(root, monkeypatch):
    if not Path("/private/tmp").is_dir():
        pytest.skip("requires local scratch space on macOS")
    p = await synthetic(root, "swift")
    ws = Workspace(root, "empty", p, task("swift", p, run_tests=True), Settings.load(root))
    await ws.prepare()

    async def no_tests(*args, **kw):
        return 0, "Executed 0 tests, with 0 failures"

    monkeypatch.setattr(apple, "capabilities", lambda: {"swiftpm": True})
    monkeypatch.setattr(apple, "confined", no_tests)
    result = await apple.run_apple(ws, tests=True)
    assert result["exit_code"] == 5 and result["tests_run"] == 0
