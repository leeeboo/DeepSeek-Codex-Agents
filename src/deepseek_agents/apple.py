"""Compile disposable, scoped snapshots. No model-supplied command or destination."""

import asyncio
import platform
import plistlib
import re
import tempfile
import time
from contextlib import nullcontext
from pathlib import Path

from .apple_cache import BuildCache, build_slot
from .apple_process import (
    BIN,
    BUILD,
    DEV,
    MAC_TEST,
    PACKAGE,
    XCTEST,
    capabilities,
    confined,
)
from .apple_resources import copy_resources, package_tree, validate_catalogs
from .apple_sim import run_ios
from .config import Project
from .security import Denied, checked, redact, require, safe_text, within

FORBIDDEN = re.compile(
    r"PBXShellScriptBuildPhase|PBXBuildRule|PBXLegacyTarget|XCRemoteSwiftPackageReference|"
    r"<\s*(?:ExecutionAction|PreActions|PostActions)\b|"
    r"\.(?:plugin|macro|binaryTarget)\s*\(|\.package\s*\(\s*(?:url|id)\s*:",
    re.IGNORECASE,
)
CONFIGS = {".xcconfig", ".xcscheme", ".pbxproj", ".xcworkspacedata", ".xctestplan"}
SOURCES = CONFIGS | {
    ".swift",
    ".h",
    ".hpp",
    ".m",
    ".mm",
    ".c",
    ".cpp",
    ".modulemap",
    ".plist",
    ".strings",
    ".stringsdict",
    ".json",
    ".xcstrings",
    ".storyboard",
    ".xib",
    ".metal",
    ".xcprivacy",
    ".xml",
    ".intentdefinition",
    ".entitlements",
    ".txt",
    ".resolved",
}


async def snapshot(ws, source, profile):
    from .preflight import local_inputs

    ws = await local_inputs(ws)
    for path, tree in profile.cached_packages.items():
        require(
            within(path, ws.task.allowed_paths)
            and path + "/Package.swift" in ws.files
            and await package_tree(ws.repo, ws.base, path) == tree,
            "offline package tree changed or missing",
        )
    names = [n for n in ws.files if Path(n).suffix.lower() in SOURCES]
    require(profile.manifest in names, "registered build entry missing from snapshot")
    require(sum(ws.files[n][1] for n in names) <= 16 * 1024**2, "Apple snapshot exceeds 16 MiB")
    shared = False
    for i, name in enumerate(names):
        if i % 16 == 0:
            await asyncio.sleep(0)
        dest = checked(source, name, ws.task.allowed_paths)
        require(not dest.exists(), "ambiguous Apple snapshot paths")
        text = await ws.read(name)
        if dest.suffix.lower() in CONFIGS or dest.name.lower().startswith(("package.", "package@")):
            require(not FORBIDDEN.search(text), "unsupported build action or package")
        if name.endswith("/xcshareddata/xcschemes/" + (profile.scheme or "") + ".xcscheme"):
            shared = True
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        dest.write_bytes(text.encode())
    require(profile.swiftpm or shared, "shared scheme missing from snapshot")
    if profile.validate_catalogs_only:
        excluded = {Path(p).name for p in profile.asset_catalogs}
        for name in names:
            for path in Path(name).parents:
                if path.name in excluded:
                    require(
                        path.as_posix() in profile.asset_catalogs, "ambiguous catalog exclusion"
                    )
    return await copy_resources(ws, source, profile)


def build_command(root, profile, tests):
    entry = root / "source" / profile.entry
    if profile.swiftpm:
        # SwiftPM's inner sandbox cannot nest. The mandatory external deny-by-default
        # profile covers the manifest, compiler and test processes as one process tree.
        return (
            PACKAGE,
            entry.parent,
            [
                BIN / ("swift-test" if tests else "swift-build"),
                "--build-system",
                "native",
                "--disable-sandbox",
                "--jobs",
                "2",
                "--scratch-path",
                root / "build",
                "--disable-automatic-resolution",
                "--disable-dependency-cache",
                "--disable-build-manifest-caching",
            ],
        )
    dest = (
        "generic/platform=iOS Simulator"
        if profile.platform == "ios-simulator"
        else ("platform=macOS,arch=" + platform.machine())
    )
    # Workspace type detection requires LaunchServices' read-only type map.
    rules = BUILD
    if entry.suffix == ".xcworkspace":
        rules += '(allow mach-lookup (global-name "com.apple.lsd.mapdb"))'
    return (
        rules,
        entry.parent,
        [
            DEV / "usr/bin/xcodebuild",
            "-project" if entry.suffix == ".xcodeproj" else "-workspace",
            entry,
            "-scheme",
            profile.scheme,
            "-configuration",
            "Debug",
            "-destination",
            dest,
            "-derivedDataPath",
            root / "dd",
            "-skipPackageUpdates",
            "-disableAutomaticPackageResolution",
            "-disablePackageRepositoryCache",
            "-jobs",
            "2",
            "-quiet",
            "build-for-testing" if tests or profile.compile_tests else "build",
            *(
                [
                    "EXCLUDED_SOURCE_FILE_NAMES=$(inherited) "
                    + " ".join(Path(x).name for x in profile.asset_catalogs),
                    "ASSETCATALOG_COMPILER_APPICON_NAME=",
                ]
                if profile.validate_catalogs_only
                else []
            ),
            # Standalone macOS XCTest lacks the IDE's dynamic framework search path.
            # Add only this build's Debug product directory to test builds.
            *(
                [f"LD_RUNPATH_SEARCH_PATHS=$(inherited) {root}/dd/Build/Products/Debug"]
                if tests and profile.platform == "macos"
                else []
            ),
            "CODE_SIGNING_ALLOWED=NO",
            "CODE_SIGNING_REQUIRED=NO",
            "CODE_SIGN_IDENTITY=",
            "DEVELOPMENT_TEAM=",
            "COMPILER_INDEX_STORE_ENABLE=NO",
            "REGISTER_WITH_LAUNCH_SERVICES=NO",
        ],
    )


def checked_child(root, path, directory):
    """Never follow links in build output from the unsandboxed supervisor."""
    item = root
    for piece in path.relative_to(root).parts:
        item /= piece
        require(not item.is_symlink(), "linked build product refused")
    require(path.is_dir() if directory else path.is_file(), "expected build product unavailable")
    return path


def test_product(root, profile, name=None):
    products = checked_child(root, root / "dd/Build/Products", True)
    plans = list(products.glob("*.xctestrun"))
    require(len(plans) == 1, "expected one test plan generated by Xcode")
    plan = checked_child(root, plans[0], False)
    require(plan.stat().st_size <= 2**20 and plan.stat().st_nlink == 1, "invalid test metadata")
    try:
        data = plistlib.loads(plan.read_bytes())
    except (ValueError, plistlib.InvalidFileException):
        raise Denied("invalid test metadata") from None
    ios = profile.platform == "ios-simulator"
    folder = "Debug-iphonesimulator" if ios else "Debug"
    relative = f"{folder}/{name or profile.test_bundle}.xctest"
    host = "iPhoneSimulator" if ios else "MacOSX"
    targets = list(data.values())
    for config in data.get("TestConfigurations", []):
        targets.extend(config.get("TestTargets", []))
    require(
        any(
            isinstance(t, dict)
            and t.get("TestBundlePath") == "__TESTROOT__/" + relative
            and t.get("TestHostPath")
            == f"__PLATFORMS__/{host}.platform/Developer/Library/Xcode/Agents/xctest"
            and not t.get("IsUITestBundle")
            and not t.get("IsAppHostedTestBundle")
            for t in targets
        ),
        "registered hostless XCTest bundle not found in test plan",
    )
    declared = {
        t["TestBundlePath"] for t in targets if isinstance(t, dict) and "TestBundlePath" in t
    }
    require(
        declared == {f"__TESTROOT__/{folder}/{n}.xctest" for n in profile.bundles},
        "test plan differs from the registered hostless bundles",
    )
    return checked_child(root, products / relative, True)


def test_count(text):
    counts = re.findall(
        r"Executed (\d+) tests?, (?:with (\d+) tests? skipped and )?(?:with )?\d+ failures?", text
    )
    xctest = max((int(n) - int(skipped or 0) for n, skipped in counts), default=0)
    swift = re.findall(r"Test run with (\d+) tests?(?: in \d+ suites?)? (?:passed|failed)", text)
    return xctest + (int(swift[-1]) if swift else 0)


def diagnostics(text, root):
    # Suppress the toolchain's host details, noisy simulator service warnings, and paths.
    text = re.split(
        r"(?im)^\s*(?:Displaying process arguments and environment|Environment:\s*\{)",
        text,
        maxsplit=1,
    )[0]
    for prefix in (str(root), str(root).removeprefix("/private")):
        text = text.replace(prefix + "/source/", "").replace(prefix, "<build>")
    text = text.replace(str(DEV), "<Xcode>").replace("\x00", "")
    lines = []
    for line in text.splitlines():
        if "CoreSimulatorService" in line or "Error Domain=" in line:
            continue
        if re.search(
            r"(?:^|\s)(?:fatal )?error:|:\d+:\d+: (?:note|warning):|Test Case |Executed \d+ test|"
            r"Test run with |[✘✗]|recorded an issue|Expectation failed|XCTAssert|BUILD FAILED|"
            r"Operation not permitted|No tests found|sandbox-exec:|Fatal error|Signal [0-9]+|"
            r"EXC_BAD_|Terminated due to signal|crashed|Library not loaded:|^\s*\d+\s+.*\.swift:\d+",
            line,
            re.IGNORECASE,
        ):
            entry = line.strip()[:600]
            if entry not in lines:
                lines.append(entry)
    output = "\n".join(lines[:8] + (["…"] + lines[-6:] if len(lines) > 14 else lines[8:]))
    output = re.sub(
        r"(?:/private)?/var/(?:folders|run|tmp)/\S+|/(?:Users|home)/\S+|/tmp/\S+", "<local>", output
    )
    return safe_text(redact(output))[:6500]


async def execute_bundles(root, profile, selected, test_args, limit, result):
    # Verify all targets before the first test, even for a narrow retry.
    from .native import mac_probe, verify_cases

    names = profile.bundles
    device = profile.control_device
    if device:
        require(not selected, "all pinned control tests required")
    for name in names:
        test_product(root, profile, name)
    if selected and len(names) > 1:
        target = selected.partition(".")[0]
        require(target in names, "use Bundle.Class/test for multiple test bundles")
        names = [target]
    result.update(bundles=[], tests_run=0)
    outcome = 0
    logs = []
    for name in names:
        bundle = test_product(root, profile, name)
        start = time.monotonic()
        if profile.platform == "ios-simulator":
            options = {"family": device, "controls": True} if device else {}
            code, text, result["runtime"] = await run_ios(root, bundle, limit, test_args, **options)
        else:
            with (
                tempfile.TemporaryDirectory(dir=root.parent) if device else nullcontext() as scratch
            ):
                env = {}
                if device:
                    await mac_probe(limit)
                    canary = Path(scratch) / "canary"
                    canary.touch(mode=0o600)
                    env["DS_CONTROL_CANARY"] = str(canary)
                code, text = await confined(
                    root,
                    MAC_TEST,
                    [XCTEST, *test_args, bundle],
                    limit,
                    params={"XCTEST": XCTEST},
                    extra_env=env,
                )
        count = test_count(text)
        if device:
            ok = verify_cases(name, text, profile.control_cases) and count >= len(
                profile.control_cases
            )
            result.update(
                control_device=device,
                scope="offscreen-control",
                hosted_ui=False,
                isolation_probe=True,
                required_controls=len(profile.control_cases),
                controls_verified=ok and code == 0,
            )
            if not ok:
                code = code or 5
                text += "\nerror: missing, skipped or failed native control test"
        if not code and not count:
            code = 5
            text += "\nerror: no executed tests detected"
        result["bundles"].append(
            {
                "name": name,
                "tests_run": count,
                "exit_code": code,
                "elapsed_seconds": round(time.monotonic() - start, 3),
            }
        )
        result["tests_run"] += count
        outcome = outcome or code
        logs.append(text)
    return outcome, "\n".join(logs)


async def run_apple(ws, *, tests, clean=False):
    task, project = ws.task, ws.project
    task.authorize(project, ws.cfg)
    profile = project.apple
    require(
        profile and project.allow_build and (task.run_tests if tests else task.run_build),
        "native action not authorized",
    )
    profile = profile.select(task.scheme)
    require(Project.load(ws.root, task.project_id) == project, "authorization changed")
    tool = "swiftpm" if profile.swiftpm else "xcodebuild"
    require(capabilities()[tool], "Apple build tools or sandbox unavailable")
    limit, start = ws.cfg.apple_timeout, time.monotonic()
    result = {"runner": tool, "platform": profile.platform, "phase": "build", "exit_code": 1}
    if profile.scheme:
        result["scheme"] = profile.scheme
    owned = None if clean else getattr(ws, "build_cache", None)
    cache = owned or BuildCache()
    selected = task.test_filter if tests and not clean else None
    result["test_filter"] = selected
    try:
        async with asyncio.timeout(ws.cfg.deadline), build_slot(ws) as queued:
            result["queue_seconds"] = queued
            require(Project.load(ws.root, task.project_id) == project, "authorization changed")
            async with asyncio.timeout(limit):
                with cache.directory() as (root, warm):
                    result["build_mode"] = "incremental" if warm else "clean"
                    source = root / "source"
                    source.mkdir(mode=0o700)
                    png_count = await snapshot(ws, source, profile)
                    if profile.cached_packages:
                        result["pinned_packages"] = profile.cached_packages
                    if profile.asset_catalogs or profile.png_resources:
                        result.update(png_resources=png_count)
                    if profile.validate_catalogs_only:
                        await validate_catalogs(root, profile, limit)
                        result["catalogs_checked_not_compiled"] = profile.asset_catalogs
                    if profile.compile_tests:
                        result["build_for_testing_only"] = True
                    cache.timestamps(source)
                    rules, cwd, cmd = build_command(root, profile, tests)
                    if selected and profile.swiftpm:
                        cmd.extend(["--filter", re.escape(selected)])
                    test_args = ["-XCTest", selected] if selected else []
                    build_start = time.monotonic()
                    code, text = await confined(root, rules, cmd, limit, cwd=cwd)
                    result["build_seconds"] = round(time.monotonic() - build_start, 3)
                    result["warnings"] = len(re.findall(r":\d+:\d+: warning:", text))
                    if tests and not profile.swiftpm and code == 0:
                        result.update(phase="test", test_bundle=profile.test_bundle)
                        test_start = time.monotonic()
                        code, test_log = await execute_bundles(
                            root, profile, selected, test_args, limit, result
                        )
                        result["test_seconds"] = round(time.monotonic() - test_start, 3)
                        text = text + "\n" + test_log
                    if tests and profile.swiftpm:
                        result["tests_run"] = test_count(text)
                        if result["tests_run"] or code == 0:
                            result["phase"] = "test"
                        if code == 0 and not result["tests_run"]:
                            code = 5
                            text += "\nerror: no executed tests detected"
                    import uuid

                    from .security import atomic, private_dir

                    log_id = uuid.uuid4().hex
                    atomic(private_dir(ws.root / "build-logs") / (log_id + ".txt"), text.encode())
                    result["local_log_id"] = log_id
                    output = diagnostics(text, root)
                    result.update(
                        exit_code=code,
                        output=output
                        or (
                            "Build succeeded"
                            if code == 0
                            else "Apple command failed without safe diagnostics"
                        ),
                    )
    except TimeoutError:
        result.update(exit_code=124, output="Apple runner timed out")
    except Denied as e:
        result.update(exit_code=126, output=str(e))
    except (OSError, ValueError, KeyError, TypeError):
        result.update(exit_code=126, output="Apple tool, metadata or isolation unavailable")
    finally:
        if not owned or result["exit_code"] in (124, 126):
            cache.close()
    result["elapsed_seconds"] = round(time.monotonic() - start, 2)
    return result
