"""Multi-module projects; registered commands only. No external transport."""

import base64
import hashlib
import shutil
import subprocess
import sys

import pytest
from pydantic import ValidationError
from test_apple import BASE, NATIVE, task
from test_runtime import reply, service

from deepseek_agents import apple
from deepseek_agents.apple_resources import check_png, references
from deepseek_agents.config import AppleProfile, Project, Settings, Task
from deepseek_agents.security import Denied, atomic
from deepseek_agents.worktree import Workspace, git


def config(**changes):
    return AppleProfile(
        **(
            {
                "entry": "Example.xcworkspace",
                "scheme": "Example",
                "test_bundle": "CoreKitTests",
                "additional_test_bundles": ["FeatureKitTests"],
                "additional_schemes": {"Logic": ["CoreKitTests"]},
                "asset_catalogs": ["App/Assets.xcassets"],
                "validate_catalogs_only": True,
                "png_resources": ["Images/Mark.png"],
            }
            | changes
        )
    )


@pytest.mark.parametrize(
    "options",
    [
        {"additional_test_bundles": ["CoreKitTests"]},
        {"additional_schemes": {"Example": []}},
        {"additional_schemes": {"-help": ["A"]}},
        {"additional_schemes": {"One": ["A.xctest"]}},
        {"additional_schemes": {"One": ["A", "A"]}},
        {"additional_schemes": {"One": ["../X"]}},
        {"additional_schemes": {"One": ["A"] * 9}},
        {"asset_catalogs": ["App/*.xcassets"]},
        {"asset_catalogs": ["App/Assets.png"]},
        {"asset_catalogs": []},
        {"png_resources": [".env"]},
        {"png_resources": ["Images/Key.pem"]},
        {"png_resources": ["App/Assets.xcassets/Mark.png"]},
    ],
)
def test_invalid_profiles(options):
    with pytest.raises(ValidationError):
        config(**options)


def test_legacy_grant_and_new_options(root):
    p = Project(
        path=root.parent / "git",
        allowed_paths=["Example.xcodeproj"],
        allow_build=True,
        apple=AppleProfile(entry="Example.xcodeproj", scheme="One"),
        share_with_deepseek=True,
    )
    path = root / "projects/native.json"
    old = p.model_dump_json(
        exclude={
            "ui_deadline": True,
            "validator": True,
            "scenario": True,
            "scenario_sha256": True,
            "verification_group": True,
            "build_only": True,
            "apple": set(AppleProfile.model_fields)
            - {"entry", "platform", "scheme", "test_bundle"},
        }
    )
    atomic(path, old.encode())
    s = path.stat()
    legacy = f"{p.repository_key}:{s.st_ino}:{s.st_mtime_ns}:" + old
    assert p.grant_id(root, "native") == hashlib.sha256(legacy.encode()).hexdigest()
    cfg = Settings.load(root)
    with pytest.raises(Denied, match="unregistered"):
        task("native", p, run_build=True, scheme="Two").authorize(p, cfg)
    with pytest.raises(Denied, match="scheme requires"):
        task("native", p, scheme="One").authorize(p, cfg)
    with pytest.raises(ValidationError, match="outside project"):
        Project.model_validate(p.model_dump() | {"apple": config(entry="Example.xcodeproj")})
    with pytest.raises(ValidationError, match="compile-only"):
        Project.model_validate(
            p.model_dump()
            | {
                "apple": AppleProfile(
                    entry="Example.xcodeproj",
                    scheme="Hosted",
                    test_bundle="HostedTests",
                    compile_tests=True,
                ),
                "allow_tests": True,
            }
        )


def test_profile_selection_and_output(tmp_path):
    a = config()
    assert a.select("Logic").bundles == ["CoreKitTests"]
    assert a.select(None).bundles == ["CoreKitTests", "FeatureKitTests"]
    with pytest.raises(Denied):
        a.select("Other")
    rules, _, cmd = apple.build_command(tmp_path, a, True)
    assert "(deny default)" in rules and "network-outbound" not in rules
    assert "build-for-testing" in cmd and "test" not in cmd
    assert "EXCLUDED_SOURCE_FILE_NAMES=$(inherited) Assets.xcassets" in cmd
    assert "EXCLUDED_SOURCE_FILE_NAMES" not in str(
        apple.build_command(tmp_path, config(validate_catalogs_only=False), True)[2]
    )
    out = apple.diagnostics(
        "Fatal error: invalid index\nSignal 4\nLibrary not loaded: @rpath/SeedKit\n", tmp_path
    )
    assert "Signal 4" in out and "SeedKit" in out


def test_png_integrity_and_catalog():
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    )
    check_png(png)
    for invalid in (b"", png[:-1], png + b"extra", png[:20] + b"\xff" + png[21:]):
        with pytest.raises(Denied):
            check_png(invalid)
    for name in ("../x.png", "a.jpg", "subdir/a.png", "a.pem", 42):
        with pytest.raises(Denied):
            list(references({"images": [{"filename": name}]}))


async def test_zero_tests_in_one_bundle_is_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(apple, "test_product", lambda *a: tmp_path)
    replies = iter(["Executed 2 tests, with 0 failures", "Executed 0 tests, with 0 failures"])

    async def run(*a, **kw):
        return 0, next(replies)

    monkeypatch.setattr(apple, "confined", run)
    result = {}
    code, _ = await apple.execute_bundles(tmp_path, config(), None, [], 30, result)
    assert code == 5 and result["tests_run"] == 2
    assert [b["exit_code"] for b in result["bundles"]] == [0, 5]
    with pytest.raises(Denied, match="Bundle.Class"):
        await apple.execute_bundles(tmp_path, config(), "Bogus", [], 30, {})


def create(root, kind):
    if kind != "swift" and not shutil.which("xcodegen"):
        pytest.skip("requires XcodeGen")
    dest = root.parent / kind
    subprocess.run(
        [sys.executable, str(BASE / "scripts/complex_example.py"), kind, str(dest)],
        capture_output=True,
        check=True,
    )
    paths = ["Sources", "Tests", "Vendor"]
    if kind == "swift":
        paths += ["Package.swift"]
        profile = AppleProfile(entry="Package.swift")
    else:
        paths += ["App", "Images", "Example.xcworkspace", "Example.xcodeproj"]
        profile = config(platform="macos" if kind == "mac" else "ios-simulator")
    tree = (
        subprocess.check_output(["/usr/bin/git", "rev-parse", "HEAD:Vendor/SeedKit"], cwd=dest)
        .decode()
        .strip()
    )
    profile.cached_packages = {"Vendor/SeedKit": tree}
    p = Project(
        path=dest.resolve(),
        allowed_paths=paths,
        allow_write=True,
        allow_tests=True,
        allow_build=True,
        apple=profile,
        share_with_deepseek=True,
    )
    atomic(root / f"projects/{kind}.json", p.model_dump_json().encode())
    return p


async def test_binary_never_in_file_tools_or_export(root):
    p = create(root, "mac")
    cfg = Settings.load(root)
    t = task("mac", p, run_tests=True)
    ws = Workspace(root, "sample", p, t, cfg)
    await ws.prepare()
    assert not any(name.lower().endswith(".png") for name in ws.files)
    for name in ["Images/Mark.png", "App/Assets.xcassets/Dot.imageset/Dot.png"]:
        with pytest.raises(Denied):
            await ws.read(name)
    dest = root.parent / "snapshot"
    dest.mkdir()
    await ws.export(dest)
    assert not list(dest.rglob("*.png"))
    with pytest.raises(Denied, match="resource outside task"):
        Task(
            task="test",
            project_id="mac",
            run_tests=True,
            allowed_paths=["Example.xcworkspace", "App"],
        ).authorize(p, cfg)
    t.allowed_paths = ["Example.xcworkspace", "App"]
    with pytest.raises(Denied, match="unapproved build"):
        await apple.copy_resources(ws, dest, p.apple)


@pytest.mark.apple
@NATIVE
@pytest.mark.parametrize("kind", ["mac", "ios", "swift"])
async def test_real_complex_repair(root, kind):
    if kind == "ios" and not apple.capabilities()["ios_standalone_tools"]:
        pytest.skip("requires ARM simulator runtime")
    p = create(root, kind)
    source = "Sources/CoreKit/Math.swift"
    old, new = {"mac": ("b - a", "a - b"), "ios": ("a + b", "a * b"), "swift": ("a - b", "a + b")}[
        kind
    ]
    responses = iter(
        [
            reply("run_tests"),
            reply("apply_patch", {"path": source, "old_text": old, "new_text": new}),
            reply("run_tests"),
            reply(),
        ]
    )

    async def post(body):
        return next(responses)

    s = service(root, post)
    try:
        t = task(
            kind,
            p,
            mode="write",
            write_paths=[source],
            run_tests=True,
            test_filter="CoreKitTests.MathTests/testArithmetic",
        )
        j = s.spawn([t], "委派 DS")[0]
        while (await s.wait(j, 15))["status"] in ("queued", "running"):
            pass
        r = s.store.result(j)
        assert r["status"] == "succeeded", (r["errors"], r["tests"], r["clean_checks"])
        assert r["changed_files"] == [source]
        assert all(
            x["pinned_packages"] == p.apple.cached_packages for x in r["tests"] + r["clean_checks"]
        )
        assert [x["exit_code"] for x in r["tests"]] == [1, 0]
        assert [x["tests_run"] for x in r["tests"]] == [1, 1]
        assert "XCTAssertEqual failed" in r["tests"][0]["output"]
        (clean,) = r["clean_checks"]
        assert (clean["build_mode"], clean["tests_run"], clean["exit_code"]) == ("clean", 3, 0)
        if kind != "swift":
            assert clean["png_resources"] == 2 and clean["catalogs_checked_not_compiled"]
            assert [b["tests_run"] for b in clean["bundles"]] == [2, 1]
            assert all(b["exit_code"] == 0 for b in clean["bundles"])
        else:
            assert "Test run with 1 test" in clean["output"]
        assert old in (p.path / source).read_text() and not await git(
            p.path, "status", "--porcelain"
        )
        print(
            kind,
            "focused failure, repair, clean",
            [(x["tests_run"], x["elapsed_seconds"]) for x in r["tests"] + [clean]],
        )
    finally:
        await s.close()


@pytest.mark.apple
@NATIVE
@pytest.mark.parametrize("kind", ["mac", "ios"])
async def test_alternate_scheme_and_compile_hosted_only(root, kind):
    p = create(root, kind)
    cfg = Settings.load(root)
    t = task(kind, p, scheme="Logic", run_tests=True)
    ws = Workspace(root, "logic", p, t, cfg)
    await ws.prepare()
    result = await apple.run_apple(ws, tests=True)
    assert (
        result["scheme"] == "Logic" and result["exit_code"] == 1 and result.get("tests_run") == 2
    ), result
    hosted = config(
        scheme="Hosted",
        test_bundle=None,
        additional_test_bundles=[],
        additional_schemes={},
        compile_tests=True,
        platform=p.apple.platform,
    )
    p = Project.model_validate(p.model_dump() | {"apple": hosted, "allow_tests": False})
    atomic(root / f"projects/{kind}.json", p.model_dump_json().encode())
    ws = Workspace(root, "hosted", p, task(kind, p, run_build=True), cfg)
    await ws.prepare()
    result = await apple.run_apple(ws, tests=False)
    assert result.get("build_for_testing_only") and result["exit_code"] == 0, result
    assert "tests_run" not in result and result["phase"] == "build"
    with pytest.raises(Denied):
        await apple.run_apple(ws, tests=True)


async def test_cache_authority_and_tree_changes(root):
    p = create(root, "swift")
    cfg = Settings.load(root)
    for path in ("Vendor", "Vendor/SeedKit", "Vendor/SeedKit/Sources/SeedKit/Seed.swift"):
        with pytest.raises(Denied, match="cached packages are read-only"):
            task("swift", p, mode="write", write_paths=[path]).authorize(p, cfg)
    with pytest.raises(Denied, match="resource outside task"):
        Task(
            task="compile",
            project_id="swift",
            run_build=True,
            allowed_paths=["Sources", "Package.swift"],
        ).authorize(p, cfg)
    ws = Workspace(root, "q", p, task("swift", p, run_build=True), cfg)
    await ws.prepare()
    assert (
        await apple.package_tree(p.path, ws.base, "Vendor/SeedKit")
        == p.apple.cached_packages["Vendor/SeedKit"]
    )
    with pytest.raises(Denied):
        await apple.package_tree(p.path, ws.base, "Vendor/SeedKit/Package.swift")
    file = p.path / "Vendor/SeedKit/Sources/SeedKit/Seed.swift"
    file.write_text(file.read_text() + "// newer\n")
    await git(p.path, "add", "Vendor")
    await git(
        p.path,
        "-c",
        "user.name=Example",
        "-c",
        "user.email=test@localhost",
        "commit",
        "-m",
        "更新示例依赖",
    )
    with pytest.raises(Denied, match="tree changed"):
        await ws.prepare()
    with pytest.raises(Denied, match="tree changed"):
        await apple.snapshot(ws, root.parent / "other", p.apple)
