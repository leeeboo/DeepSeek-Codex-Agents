"""Generate only new, synthetic Git roots for multi-target and content verification."""

import argparse
import subprocess
from pathlib import Path

SPEC = """name: NAME
settings:
  base:
    GENERATE_INFOPLIST_FILE: YES
    SWIFT_VERSION: 5.0
    PRODUCT_BUNDLE_IDENTIFIER: local.ds.$(TARGET_NAME)
    CODE_SIGNING_ALLOWED: NO
    MACOSX_DEPLOYMENT_TARGET: "14.0"
    IPHONEOS_DEPLOYMENT_TARGET: "17.0"
targets:
  CoreKit:
    platform: PLATFORM
    type: framework
    sources: [Sources/CoreKit]
  CoreKitTests:
    platform: PLATFORM
    type: bundle.unit-test
    sources: [Tests/CoreKitTests]
    dependencies:
      - target: CoreKit
schemes:
  NAME:
    build:
      targets:
        CoreKit: all
    test:
      targets:
        - CoreKitTests
"""


def generate(path, docs=False):
    path.mkdir(parents=True, mode=0o700, exist_ok=False)

    def put(n, body):
        p = path / n
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)

    if docs:
        put("Guide/README.md", "Welcome to the workshop\n\nBring two pencils.\n")
        put("Guide/session.json", '{"pencils":2,}\n')
    else:
        put(
            "Sources/CoreKit/Math.swift",
            """public func product(_ a: Int, _ b: Int) -> Int { a + b }
public func offset(_ a: Int) -> Int {
#if os(macOS)
    return a - 1
#else
    return a + 1
#endif
}
""",
        )
        put(
            "Tests/CoreKitTests/MathTests.swift",
            """import XCTest
@testable import CoreKit
final class MathTests: XCTestCase {
    func testArithmetic() { XCTAssertEqual(product(7, 2), 14) }
    func testOffset() { XCTAssertEqual(offset(4), 5) }
}
""",
        )
        for name, platform in [("Phone", "iOS"), ("Desktop", "macOS")]:
            spec = name + ".yml"
            put(
                spec,
                SPEC.replace("NAME", name)
                .replace("PLATFORM", platform)
                .replace("TARGET_" + name, "TARGET_NAME"),
            )
            subprocess.run(
                ["xcodegen", "generate", "--spec", spec, "--no-env", "--quiet"],
                cwd=path,
                check=True,
            )
    for args in [
        ("init", "-q", "-b", "main"),
        ("add", "."),
        ("diff", "--cached", "--check"),
        ("commit", "-q", "-m", "增加双端与通用验收示例"),
    ]:
        subprocess.run(
            [
                "/usr/bin/git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "commit.gpgsign=false",
                "-c",
                "user.name=Example",
                "-c",
                "user.email=example@localhost",
                *args,
            ],
            cwd=path,
            check=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("dest", type=Path)
    parser.add_argument("--docs", action="store_true")
    args = parser.parse_args()
    generate(args.dest.resolve(), args.docs)
