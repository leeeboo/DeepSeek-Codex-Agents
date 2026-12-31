"""Generate the same Swift source for SwiftPM, a Mac app and an iOS app with XCUITest."""

import argparse
import json
import subprocess
from pathlib import Path

STATE = """struct Selection {
    var selected = "Blue"
    var retries = 0
    mutating func advance() { selected = "Gold" }
    mutating func retry() {
        retries += 1
        selected = "Blue"
    }
}
"""
APP = """import SwiftUI

@main
struct CardsApp: App {
    var body: some Scene { WindowGroup("Cards") { CardsView() } }
}
final class Controller: ObservableObject {
    @Published var selection = Selection()
}
struct CardsView: View {
    @StateObject private var controller = Controller()
    var body: some View {
        VStack(spacing: 22) {
            Text(controller.selection.selected).font(.title)
                .frame(width: 240, height: 110)
                .background(Color.gray.opacity(0.2))
                .contentShape(Rectangle())
                .accessibilityIdentifier("card")
                .gesture(DragGesture(minimumDistance: 24).onEnded { event in
                    if event.translation.width < -45 { controller.selection.advance() }
                })
            Button("Retry") { controller.selection.retry() }.accessibilityIdentifier("retry")
            Text("Attempts: \\(controller.selection.retries)").accessibilityIdentifier("attempts")
        }
        .frame(minWidth: 310, minHeight: 290)
    }
}
"""
UI = """import XCTest

final class CardUITests: XCTestCase {
    @MainActor
    private func displays(_ element: XCUIElement, _ text: String) -> Bool {
        let match = NSPredicate(format: "label == %@ OR value == %@", text, text)
        let condition = XCTNSPredicateExpectation(predicate: match, object: element)
        return XCTWaiter.wait(for: [condition], timeout: 3) == .completed
    }

    @MainActor
    func testRetry() {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launch()
        let card = app.staticTexts["card"]
        XCTAssertTrue(card.waitForExistence(timeout: 8), "DS_STEP_1")
        XCTAssertTrue(displays(card, "Blue"), "DS_STEP_2")
        #if os(macOS)
        let start = card.coordinate(withNormalizedOffset: CGVector(dx: 0.8, dy: 0.5))
        start.click(forDuration: 0.3, thenDragTo: start.withOffset(CGVector(dx: -100, dy: 0)))
        #else
        card.swipeLeft()
        #endif
        XCTAssertTrue(displays(card, "Gold"), "DS_STEP_3")
        #if os(macOS)
        app.buttons["retry"].click()
        #else
        app.buttons["retry"].tap()
        #endif
        XCTAssertTrue(displays(app.staticTexts["attempts"], "Attempts: 1"), "DS_STEP_4")
        XCTAssertTrue(displays(card, "Gold"), "DS_STEP_5")
    }

    #if os(macOS)
    @MainActor
    func testWindow() {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launch()
        let window = app.windows.firstMatch
        XCTAssertTrue(window.waitForExistence(timeout: 6), "DS_STEP_1")
        let frame = window.frame
        let handle = window.coordinate(withNormalizedOffset: .zero)
            .withOffset(CGVector(dx: frame.width / 2, dy: 12))
        handle.click(forDuration: 0.35, thenDragTo: handle.withOffset(CGVector(dx: 60, dy: 32)))
        XCTAssertGreaterThan(abs(window.frame.minX - frame.minX), 20, "DS_STEP_2")
        app.typeKey("w", modifierFlags: .command)
        XCTAssertTrue(window.waitForNonExistence(timeout: 4), "DS_STEP_3")
    }
    #endif
}
"""
PACKAGE = """// swift-tools-version: 5.9
import PackageDescription
let package = Package(name: "Cards", targets: [
    .target(name: "Cards", path: "Shared"),
    .testTarget(name: "CardTests", dependencies: ["Cards"], path: "Checks")
])
"""
CHECKS = """import XCTest
@testable import Cards
final class SelectionTests: XCTestCase {
    func testRetryAfterAdvance() {
        var s = Selection()
        s.advance()
        s.retry()
        XCTAssertEqual(s.selected, "Gold")
        XCTAssertEqual(s.retries, 1)
    }
    func testInitial() {
        var s = Selection()
        XCTAssertEqual(s.selected, "Blue")
        s.retry()
        s.retry()
        XCTAssertEqual(s.selected, "Blue")
        XCTAssertEqual(s.retries, 2)
    }
}
"""


SEQUENCE = """
    @MainActor
    private func capture(_ app: XCUIApplication) {
        #if os(macOS)
        let shot = app.windows.firstMatch.screenshot()
        #else
        let shot = app.screenshot()
        #endif
        let attachment = XCTAttachment(data: shot.pngRepresentation, uniformTypeIdentifier: "public.png")
        attachment.name = "DS-Sequence"
        attachment.lifetime = .keepAlways
        add(attachment)
    }

    @MainActor
    private func retry(_ app: XCUIApplication) {
        #if os(macOS)
        app.buttons["retry"].click()
        #else
        app.buttons["retry"].tap()
        #endif
    }

    @MainActor
    func testRetry() {
        continueAfterFailure = false
        let app = XCUIApplication()
        app.launch()
        XCTAssertTrue(app.wait(for: .runningForeground, timeout: 10), "DS_STEP_1")
        let card = app.staticTexts["card"]
        let count = app.staticTexts["attempts"]
        XCTAssertTrue(card.waitForExistence(timeout: 10), "DS_STEP_2")
        XCTAssertTrue(displays(card, "Blue") && displays(count, "Attempts: 0"), "DS_STEP_3")
        retry(app)
        XCTAssertTrue(displays(count, "Attempts: 1") && displays(card, "Blue"), "DS_STEP_4")
        retry(app)
        let twice = displays(count, "Attempts: 2") && displays(card, "Blue")
        if !twice { capture(app) }
        XCTAssertTrue(twice, "DS_STEP_5")
        XCTAssertTrue(card.isHittable, "DS_STEP_6")
        let start = card.coordinate(withNormalizedOffset: CGVector(dx: 0.8, dy: 0.5))
        let end = card.coordinate(withNormalizedOffset: CGVector(dx: 0.2, dy: 0.5))
        #if os(macOS)
        start.click(forDuration: 0.3, thenDragTo: end)
        #else
        start.press(forDuration: 0.3, thenDragTo: end)
        #endif
        XCTAssertTrue(displays(card, "Gold") && displays(count, "Attempts: 2"), "DS_STEP_7")
        retry(app)
        let third = displays(count, "Attempts: 3") && displays(card, "Gold")
        capture(app)
        XCTAssertTrue(third, "DS_STEP_8")
    }
"""


def create(path, fixed=False, supervised=False, sequence=False):
    if sequence and not supervised:
        raise ValueError("--sequence requires --supervised")
    path.mkdir(mode=0o700, parents=True, exist_ok=False)
    files = {
        "Shared/Selection.swift": STATE
        if not fixed
        else STATE.replace('        selected = "Blue"\n', ""),
        "App/Cards.swift": APP,
        "UITests/CardUITests.swift": UI,
        "Package.swift": PACKAGE,
        "Checks/SelectionTests.swift": CHECKS,
    }
    plan = {"entry": "Shared/Selection.swift", "project": "Cards.xcodeproj", "cases": []}
    spec = {
        "name": "Cards",
        "options": {
            "bundleIdPrefix": "local.ds",
            "deploymentTarget": {"macOS": "15.0", "iOS": "18.0"},
        },
        "settings": {
            "GENERATE_INFOPLIST_FILE": "YES",
            "SWIFT_VERSION": "5.0",
            "INFOPLIST_KEY_UILaunchScreen_Generation": "YES",
            "INFOPLIST_KEY_UIApplicationSceneManifest_Generation": "YES",
        },
        "targets": {},
        "schemes": {},
    }
    for platform, scheme, destination in (("macOS", "Desk", "macos"), ("iOS", "Mobile", "iphone")):
        target = scheme + "UITests"
        spec["targets"][scheme] = {
            "type": "application",
            "platform": platform,
            "sources": ["App", "Shared"],
        }
        spec["targets"][target] = {
            "type": "bundle.ui-testing",
            "platform": platform,
            "sources": ["UITests"],
            "dependencies": [{"target": scheme}],
            "settings": {"TEST_TARGET_NAME": scheme},
        }
        spec["schemes"][scheme] = {
            "build": {"targets": {scheme: "all"}},
            "test": {"targets": [target], "gatherCoverageData": False},
        }
        for method in ["Window", "Retry"] if destination == "macos" else ["Retry"]:
            plan["cases"].append(
                {
                    "id": destination + "-" + method,
                    "destination": destination,
                    "scheme": scheme,
                    "test": target + "/CardUITests/test" + method,
                }
            )
    if supervised:
        files["UITests/CardUITests.swift"] = UI.replace(
            '        XCTAssertTrue(displays(card, "Gold"), "DS_STEP_5")',
            """        #if os(macOS)
        let shot = app.windows.firstMatch.screenshot()
        #else
        let shot = app.screenshot()
        #endif
        let attachment = XCTAttachment(data: shot.pngRepresentation, uniformTypeIdentifier: "public.png")
        attachment.name = "DS-Card"
        attachment.lifetime = .keepAlways
        add(attachment)
        XCTAssertTrue(displays(card, "Gold"), "DS_STEP_5")""",
        )
        if sequence:
            clean = STATE.replace('        selected = "Blue"\n', "")
            files["Shared/Selection.swift"] = (
                clean if fixed else clean.replace("retries += 1", "retries = 1")
            )
            start = UI.index("    @MainActor\n    func testRetry")
            end = UI.index("    #if os(macOS)\n    @MainActor\n    func testWindow")
            files["UITests/CardUITests.swift"] = UI[:start] + SEQUENCE + UI[end:]
            files["Checks/SelectionTests.swift"] = CHECKS.replace(
                "    func testInitial()",
                """    func testRepeatedRetries() {
        var s = Selection()
        s.retry()
        s.retry()
        XCTAssertEqual(s.retries, 2)
        XCTAssertEqual(s.selected, "Blue")
        s.advance()
        s.retry()
        XCTAssertEqual(s.retries, 3)
        XCTAssertEqual(s.selected, "Gold")
    }
    func testInitial()""",
            )
        spec["targets"]["Desk"]["settings"] = {
            "ENABLE_APP_SANDBOX": "YES",
            "CODE_SIGN_ENTITLEMENTS": "Desk.entitlements",
        }
        files["Desk.entitlements"] = """<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict><key>com.apple.security.app-sandbox</key><true/></dict></plist>
"""
    for name, body in {
        **files,
        "hosted.json": json.dumps(plan, indent=2),
        "project.json": json.dumps(spec, indent=2),
    }.items():
        dest = path / name
        dest.parent.mkdir(mode=0o700, exist_ok=True)
        dest.write_text(body)
    subprocess.run(["xcodegen", "generate", "--spec", "project.json"], cwd=path, check=True)
    for args in [
        ["init", "--template=", "-q", "-b", "main"],
        ["add", "."],
        ["commit", "-qm", "添加双平台手势和窗口测试样例"],
    ]:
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
            cwd=path,
            check=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    parser.add_argument("--fixed", action="store_true")
    parser.add_argument("--supervised", action="store_true")
    parser.add_argument("--sequence", action="store_true")
    args = parser.parse_args()
    create(args.path, args.fixed, args.supervised, args.sequence)
