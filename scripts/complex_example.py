"""Create small local-only integration examples, never register or send them."""

import argparse
import base64
import subprocess
from pathlib import Path

VENDOR = """// swift-tools-version: 6.0
import PackageDescription
let package = Package(name: "SeedKit",
    products: [.library(name: "SeedKit", targets: ["SeedKit"])],
    targets: [.target(name: "SeedKit")])
"""
SWIFT = """// swift-tools-version: 6.0
import PackageDescription
let package = Package(name: "LocalExample",
    platforms: [.macOS(.v14)],
    dependencies: [.package(path: "Vendor/SeedKit")],
    targets: [
        .target(name: "CoreKit", dependencies: [.product(name: "SeedKit", package: "SeedKit")]),
        .target(name: "FeatureKit", dependencies: ["CoreKit"], resources: [.copy("sample.json")]),
        .testTarget(name: "CoreKitTests", dependencies: ["CoreKit"]),
        .testTarget(name: "FeatureKitTests", dependencies: ["FeatureKit"])
    ])
"""
XCODE = """name: Example
settings:
  base:
    GENERATE_INFOPLIST_FILE: YES
    SWIFT_VERSION: 5.0
    PRODUCT_BUNDLE_IDENTIFIER: local.ds.$(TARGET_NAME)
    CODE_SIGNING_ALLOWED: NO
    MACOSX_DEPLOYMENT_TARGET: "14.0"
    IPHONEOS_DEPLOYMENT_TARGET: "17.0"
targets:
  SeedKit:
    platform: PLATFORM
    type: framework
    sources: [Vendor/SeedKit/Sources/SeedKit]
  CoreKit:
    platform: PLATFORM
    type: framework
    sources: [Sources/CoreKit]
    dependencies:
      - target: SeedKit
  FeatureKit:
    platform: PLATFORM
    type: framework
    sources: [Sources/FeatureKit]
    dependencies:
      - target: CoreKit
  Example:
    platform: PLATFORM
    type: application
    sources:
      - path: App
      - path: Images
        type: folder
    dependencies:
      - target: FeatureKit
      - target: CoreKit
  CoreKitTests:
    platform: PLATFORM
    type: bundle.unit-test
    sources: [Tests/CoreKitTests]
    dependencies:
      - target: CoreKit
  FeatureKitTests:
    platform: PLATFORM
    type: bundle.unit-test
    sources: [Tests/FeatureKitTests]
    dependencies:
      - target: FeatureKit
      - target: CoreKit
  HostedTests:
    platform: PLATFORM
    type: bundle.unit-test
    sources: [Tests/HostedTests]
    dependencies:
      - target: Example
schemes:
  Hosted:
    build:
      targets:
        Example: all
    test:
      targets:
        - HostedTests
  Example:
    build:
      targets:
        Example: all
        FeatureKit: all
        CoreKit: all
    test:
      targets:
        - CoreKitTests
        - FeatureKitTests
  Logic:
    build:
      targets:
        CoreKit: all
    test:
      targets:
        - CoreKitTests
"""


def generate(dest, kind):
    dest.mkdir(mode=0o700, parents=True, exist_ok=False)

    def put(name, content):
        p = dest / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content.encode() if isinstance(content, str) else content)

    def git(*args):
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
            cwd=dest,
            check=True,
        )

    fn, old, _want, expected = {
        "swift": ("sumPair", "a - b", "a + b", 9),
        "ios": ("product", "a + b", "a * b", 14),
        "mac": ("difference", "b - a", "a - b", 5),
    }[kind]
    put("Vendor/SeedKit/Package.swift", VENDOR)
    put(
        "Vendor/SeedKit/Sources/SeedKit/Seed.swift",
        "public func identity(_ value: Int) -> Int { value }\n",
    )
    put(
        "Sources/CoreKit/Math.swift",
        f"""import SeedKit
public func {fn}(_ a: Int, _ b: Int) -> Int {{ identity({old}) }}
""",
    )
    put(
        "Sources/FeatureKit/Label.swift",
        f"""import CoreKit
public func label() -> String {{ String({fn}(0, 0)) }}
""",
    )
    put("Sources/FeatureKit/sample.json", '{"sample":true}\n')
    put(
        "Tests/CoreKitTests/MathTests.swift",
        f"""import XCTest
@testable import CoreKit
final class MathTests: XCTestCase {{
    func testArithmetic() {{ XCTAssertEqual({fn}(7, 2), {expected}) }}
    func testZero() {{ XCTAssertEqual({fn}(0, 0), 0) }}
}}
""",
    )
    if kind == "swift":
        put("Package.swift", SWIFT)
        put(
            "Tests/FeatureKitTests/LabelTests.swift",
            """import Testing
import FeatureKit
@Test func labelIsZero() { #expect(label() == "0") }
""",
        )
    else:
        put(
            "Tests/HostedTests/AppTests.swift",
            """import XCTest
final class AppTests: XCTestCase {
    func testHost() { XCTAssertNotNil(Bundle.main.bundleIdentifier) }
}
""",
        )
        put(
            "Tests/FeatureKitTests/LabelTests.swift",
            """import XCTest
import FeatureKit
final class LabelTests: XCTestCase {
    func testLabel() { XCTAssertEqual(label(), "0") }
}
""",
        )
        bridge = (
            "import UIKit\nstruct Caption: UIViewRepresentable {\n    func makeUIView(context: Context) -> UILabel { UILabel() }\n    func updateUIView(_ view: UILabel, context: Context) { view.text = label() }\n}"
            if kind == "ios"
            else """import AppKit
struct Caption: NSViewRepresentable {
    func makeNSView(context: Context) -> NSTextField { NSTextField(labelWithString: label()) }
    func updateNSView(_ view: NSTextField, context: Context) { view.stringValue = label() }
}"""
        )
        put(
            "App/Example.swift",
            f"""import SwiftUI
import FeatureKit
{bridge}
@main struct Example: App {{
    var body: some Scene {{ WindowGroup {{ VStack {{ Image("Images/Mark"); Caption() }} }} }}
}}
""",
        )
        put("App/Assets.xcassets/Contents.json", '{"info":{"author":"xcode","version":1}}\n')
        put(
            "App/Assets.xcassets/Dot.imageset/Contents.json",
            '{"images":[{"idiom":"universal","scale":"1x","filename":"Dot.png"}],"info":{"author":"xcode","version":1}}\n',
        )
        put(
            "App/Assets.xcassets/Dot.imageset/Dot.png",
            base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
            ),
        )
        put("Images/Mark.png", (dest / "App/Assets.xcassets/Dot.imageset/Dot.png").read_bytes())
        put(
            "Example.xcworkspace/contents.xcworkspacedata",
            '<Workspace version="1.0"><FileRef location="group:Example.xcodeproj"/></Workspace>\n',
        )
        put("project.yml", XCODE.replace("PLATFORM", "iOS" if kind == "ios" else "macOS"))
        subprocess.run(["xcodegen", "generate", "--no-env", "--quiet"], cwd=dest, check=True)
    git("init", "-q", "-b", "main")
    git("add", "--", ".")
    git("diff", "--cached", "--check")
    git("commit", "-q", "-m", "增加多模块离线算术验收示例")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("kind", choices=["swift", "ios", "mac"])
    parser.add_argument("dest", type=Path)
    args = parser.parse_args()
    generate(args.dest.resolve(), args.kind)
