"""Only fixed, locally compiled code for UI isolation probes. No app launch services."""

import asyncio
import re
import tempfile
from pathlib import Path

from .apple_process import BIN, BUILD, DEV, MAC_TEST, confined, prepare
from .apple_sim import GUARD, run_ios
from .security import require

ACTION = r"""
#import <TargetConditionals.h>
#import <Foundation/Foundation.h>
#if TARGET_OS_IOS
#import <UIKit/UIKit.h>
#else
#import <AppKit/AppKit.h>
#endif
@interface Counter: NSObject
@property int hits;
@end
@implementation Counter
-(void)tap:(id)sender { self.hits += 1; }
@end
int main(int argc,char **argv) {
    int check = guard_main(argc,argv);
    if (check) return check;
    @autoreleasepool {
        Counter *counter = [Counter new];
#if TARGET_OS_IOS
        UIButton *button = [[UIButton alloc] initWithFrame:CGRectMake(0,0,160,44)];
        [button addAction:[UIAction actionWithHandler:^(UIAction *action){
            [counter tap:nil];
        }] forControlEvents:UIControlEventTouchUpInside];
        [button sendActionsForControlEvents:UIControlEventTouchUpInside];
#else
        NSButton *button = [[NSButton alloc] initWithFrame:NSMakeRect(0,0,160,44)];
        button.target = counter;
        button.action = @selector(tap:);
        [button performClick:nil];
#endif
        if (counter.hits != 1) return 5;
    }
    puts("controls-ok");
    return 0;
}
"""


def control_source():
    return GUARD.replace("int main(", "int guard_main(") + ACTION


async def mac_probe(timeout):
    with tempfile.TemporaryDirectory(prefix="ds-control-", dir="/private/tmp") as tmp:
        base = Path(tmp)
        probe = base / "probe"
        prepare(probe)
        canary = base / "canary"
        canary.touch(mode=0o600)
        (probe / "check.m").write_text(control_source())
        code, _ = await confined(
            probe,
            BUILD,
            [
                BIN / "clang",
                "-fobjc-arc",
                "-fmodules",
                "-isysroot",
                DEV / "Platforms/MacOSX.platform/Developer/SDKs/MacOSX.sdk",
                "check.m",
                "-framework",
                "AppKit",
                "-framework",
                "Foundation",
                "-o",
                "check",
            ],
            timeout,
        )
        require(code == 0, "AppKit isolation probe could not compile")
        code, text = await confined(
            probe, MAC_TEST, [probe / "check", canary], timeout, params={"XCTEST": probe / "check"}
        )
        require(code == 0 and "controls-ok" in text, "isolated AppKit action failed")


async def bounded_probe(root, cfg, destination, example):
    from types import SimpleNamespace

    from .apple_cache import build_slot

    async with asyncio.timeout(58), build_slot(SimpleNamespace(root=root, cfg=cfg)):
        return await (run_example(destination) if example else probe(destination))


async def probe(destination):
    """No project access. Return success only after teardown of scratch and device set."""
    require(destination in ("macos", "iphone", "ipad"), "invalid native probe")
    result = {"destination": destination, "scope": "offscreen-control", "hosted_ui": False}
    async with asyncio.timeout(54):
        if destination == "macos":
            await mac_probe(45)
            result["action"] = "NSButton.performClick"
        else:
            with tempfile.TemporaryDirectory(prefix="ds-control-", dir="/private/tmp") as tmp:
                root = Path(tmp) / "probe"
                prepare(root)
                _, kind, runtime = await run_ios(root, None, 45, family=destination, controls=True)
                result.update(
                    action="UIButton.sendActions/UIAction", device_type=kind, runtime=runtime
                )
    return {
        **result,
        "outside_read_denied": True,
        "outside_write_denied": True,
        "loopback_denied": True,
        "callback_count": 1,
        "cleanup": True,
    }


def verify_cases(bundle, text, expected):
    """Reject skipped, missing or duplicated required tests, even for a zero exit status."""
    events = re.findall(
        r"(?m)^Test Case '-\[([\w.]+) (\w+)\]' (started|passed|failed|skipped)\b", text
    )
    for case in expected:
        klass, method = case.split("/")
        if [v for c, m, v in events if c == bundle + "." + klass and m == method] != [
            "started",
            "passed",
        ]:
            return False
    return bool(expected) and all(v not in ("skipped", "failed") for _, _, v in events)


def fixture_files(platform):
    require(platform in ("macOS", "iOS"), "unsupported sample platform")
    bundle = Path(__file__).with_name("control_fixture")
    return {
        dest: (bundle / name).read_bytes()
        for dest, name in {
            "App/Example.swift": "Example.swift",
            "NoteKit/Notes.swift": "Notes.swift",
            "NoteKitTests/NoteTests.swift": "NoteTests.swift",
            "Example.xcodeproj/project.pbxproj": platform + ".pbxproj",
            "Example.xcodeproj/xcshareddata/xcschemes/Example.xcscheme": "Example.xcscheme",
        }.items()
    }


async def run_example(destination):
    """Fixed bundled fixture only. Never run a caller-selected project or executable."""
    import hashlib

    from .apple import build_command, checked_child, execute_bundles
    from .config import AppleProfile

    require(destination in ("macos", "iphone", "ipad"), "invalid native probe")
    mac = destination == "macos"
    cases = ["NoteTests/testIsolation", "NoteTests/testRetry", "NoteTests/testReplace"]
    profile = AppleProfile(
        entry="Example.xcodeproj",
        platform="macos" if mac else "ios-simulator",
        scheme="Example",
        test_bundle="NoteKitTests",
        control_device=destination,
        control_cases=cases,
    )
    with tempfile.TemporaryDirectory(prefix="ds-sample-", dir="/private/tmp") as tmp:
        root = Path(tmp) / "job"
        prepare(root)
        h = hashlib.sha256()
        for name, data in sorted(fixture_files("macOS" if mac else "iOS").items()):
            path = root / "source" / name
            path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
            path.write_bytes(data)
            h.update(name.encode() + b"\0" + data + b"\0")
        rules, cwd, cmd = build_command(root, profile, True)
        async with asyncio.timeout(55):
            code, _ = await confined(root, rules, cmd, 48, cwd=cwd)
            require(code == 0, "isolated native sample build failed")
            executable = (
                "Debug/Example.app/Contents/MacOS/Example"
                if mac
                else "Debug-iphonesimulator/Example.app/Example"
            )
            checked_child(root, root / "dd/Build/Products" / executable, False)
            result = {
                "sample_sha256": h.hexdigest(),
                "app_compiled": True,
                "destination": destination,
            }
            status, _ = await execute_bundles(root, profile, None, [], 45, result)
            require(
                status == 0
                and result.get("controls_verified")
                and result["tests_run"] == len(cases),
                "native sample controls unverified",
            )
    return {
        **result,
        "cases": cases,
        "outside_read_denied": True,
        "outside_write_denied": True,
        "loopback_denied": True,
        "cleanup": True,
    }
