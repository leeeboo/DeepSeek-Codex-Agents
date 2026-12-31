"""Create only synthetic, failing examples, never register them or call a provider."""

import argparse
import subprocess
from pathlib import Path

PROJECT = """name: Example
settings:
  base:
    GENERATE_INFOPLIST_FILE: YES
    SWIFT_VERSION: 5.0
    PRODUCT_BUNDLE_IDENTIFIER: local.ds.$(TARGET_NAME)
    CODE_SIGNING_ALLOWED: NO
    MACOSX_DEPLOYMENT_TARGET: "14.0"
    IPHONEOS_DEPLOYMENT_TARGET: "17.0"
targets:
  MathKit:
    type: framework
    platform: PLATFORM
    sources: [MathKit]
  MathKitTests:
    type: bundle.unit-test
    platform: PLATFORM
    sources: [MathKitTests]
    dependencies:
      - target: MathKit
  Example:
    type: application
    platform: PLATFORM
    sources: [App]
    dependencies:
      - target: MathKit
schemes:
  Example:
    build:
      targets:
        Example: all
        MathKit: all
    test:
      targets:
        - MathKitTests
"""
PACKAGE = """// swift-tools-version: 6.0
import PackageDescription
let package = Package(name: "MathKit", targets: [
    .target(name: "MathKit"),
    .testTarget(name: "MathKitTests", dependencies: ["MathKit"])
])
"""


def generate(dest, kind, compiler_error=False):
    dest.mkdir(parents=True, mode=0o700, exist_ok=False)
    function, expression, expected = {
        "swift": ("sumPair", "a - b", 9),
        "ios": ("multiply", "a + b", 14),
        "mac": ("subtract", "b - a", 5),
    }[kind]
    if compiler_error:
        expression = f"String({expression})"
    swift = kind == "swift"

    def put(path, text):
        target = dest / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    put(
        ("Sources/" if swift else "") + "MathKit/Math.swift",
        f"public func {function}(_ a: Int, _ b: Int) -> Int {{ {expression} }}\n",
    )
    put(
        ("Tests/" if swift else "") + "MathKitTests/MathTests.swift",
        f"""import XCTest
@testable import MathKit
final class MathTests: XCTestCase {{
    func testArithmetic() {{ XCTAssertEqual({function}(7, 2), {expected}) }}
    func testZero() {{ XCTAssertEqual({function}(0, 0), 0) }}
}}
""",
    )
    if swift:
        put("Package.swift", PACKAGE)
    else:
        put(
            "App/Example.swift",
            f"""import SwiftUI
import MathKit
@main struct Example: App {{
    var body: some Scene {{ WindowGroup {{ Text(String({function}(7, 2))) }} }}
}}
""",
        )
        put(
            "project.yml",
            PROJECT.replace(
                "platform: PLATFORM", "platform: " + ("iOS" if kind == "ios" else "macOS")
            ),
        )
        subprocess.run(["xcodegen", "generate", "--no-env", "--quiet"], check=True, cwd=dest)
        put(
            "Example.xcworkspace/contents.xcworkspacedata",
            '<Workspace version="1.0"><FileRef location="group:Example.xcodeproj"/></Workspace>\n',
        )

    def git(*args):
        subprocess.run(
            [
                "/usr/bin/git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "user.name=Example",
                "-c",
                "user.email=example@localhost",
                "-c",
                "commit.gpgsign=false",
                *args,
            ],
            check=True,
            cwd=dest,
        )

    git("init", "-q", "-b", "main")
    git("add", "--", ".")
    git("diff", "--cached", "--check")
    git("commit", "-q", "-m", "添加故意失败的 Swift 算术测试样例")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("kind", choices=["swift", "mac", "ios"])
    parser.add_argument("path", type=Path)
    parser.add_argument("--compiler-error", action="store_true")
    args = parser.parse_args()
    generate(args.path.resolve(), args.kind, args.compiler_error)
