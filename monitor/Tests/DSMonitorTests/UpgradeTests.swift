import Foundation
import UpgradeKit
import XCTest

final class UpgradeTests: XCTestCase {
  private func fixture(in parent: URL = FileManager.default.temporaryDirectory) throws -> URL {
    let root = parent.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(
      at: root, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
    addTeardownBlock { try FileManager.default.removeItem(at: root) }
    return root.resolvingSymlinksInPath()
  }

  func testInstalledVersionsAreReadFromDisk() throws {
    let root = try fixture()
    let app = root.appendingPathComponent("Installed.app")
    XCTAssertNil(Versions(data: root, app: app).monitor)
    let info = app.appendingPathComponent("Contents/Info.plist")
    let metadata = root.appendingPathComponent(
      "venv/lib/python3.12/site-packages/deepseek_codex_agents-9.9.dist-info/METADATA")
    for path in [info, metadata] {
      try FileManager.default.createDirectory(
        at: path.deletingLastPathComponent(), withIntermediateDirectories: true)
    }
    let plist = [
      "CFBundleIdentifier": "local.codex.deepseek.monitor", "CFBundleShortVersionString": "2.3.4",
    ]
    try PropertyListSerialization.data(fromPropertyList: plist, format: .binary, options: 0).write(
      to: info)
    try Data("Name: deepseek-codex-agents\nVersion: 3.2.1\n".utf8).write(to: metadata)
    let versions = Versions(data: root, app: app)
    XCTAssertEqual(versions.mcp, "3.2.1")
    XCTAssertEqual(versions.monitor, "2.3.4")
  }

  func testProgressAndInterruption() throws {
    let root = try fixture()
    let lock = open(root.appendingPathComponent(".upgrade-lock").path, O_CREAT | O_RDWR, 0o600)
    defer { close(lock) }
    XCTAssertEqual(flock(lock, LOCK_EX | LOCK_NB), 0)
    let file = root.appendingPathComponent("upgrade-status.json")
    let running = """
      {"id":"sample","component":"all","started":1,"updated":2,"state":"running","steps":[
        {"key":"a","title":"预检","state":"passed","percent":0,"detail":""},
        {"key":"b","title":"测试","state":"running","percent":50,"detail":"离线测试 50%"}
      ],"rollbacks":[]}
      """
    try Data(running.utf8).write(to: file)
    XCTAssertEqual(chmod(file.path, 0o600), 0)
    let report = try XCTUnwrap(UpgradeReport.read(data: root))
    XCTAssertTrue(report.busy)
    XCTAssertEqual(report.fraction, 0.75)
    XCTAssertEqual(report.summary, L("测试", "b"))
    flock(lock, LOCK_UN)
    XCTAssertEqual(UpgradeReport.read(data: root)?.state, "interrupted")
    XCTAssertEqual(chmod(file.path, 0o644), 0)
    XCTAssertNil(UpgradeReport.read(data: root))
    try FileManager.default.removeItem(at: file)
    try FileManager.default.createSymbolicLink(
      at: file, withDestinationURL: root.appendingPathComponent(".upgrade-lock"))
    XCTAssertNil(UpgradeReport.read(data: root))
  }

  func testRollbackIsNotSuccess() throws {
    for state in ["rolled_back", "rollback_failed"] {
      let json = """
        {"id":"t","component":"all","started":0,"updated":1,"steps":[],"state":"\(state)",
         "rollbacks":[{"title":"MCP","state":"passed"},{"title":"监控","state":"failed"}]}
        """
      let report = try JSONDecoder().decode(UpgradeReport.self, from: Data(json.utf8))
      XCTAssertFalse(report.busy)
      XCTAssertEqual(report.rollbacks.count, 2)
      XCTAssertTrue(report.summary.lowercased().contains(L("回滚", "roll")))
      XCTAssertNotEqual(report.summary, L("升级完成", "Update complete"))
    }
  }

  func testRejectWritableOrLinkedUpgradeEntry() throws {
    // Test a real checkout path. On macOS the temporary folder may use the /var alias.
    let package = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
      .deletingLastPathComponent().deletingLastPathComponent()
    let root = try fixture(in: package.appendingPathComponent(".build"))
    for dir in ["scripts", "monitor"] {
      try FileManager.default.createDirectory(
        at: root.appendingPathComponent(dir), withIntermediateDirectories: true,
        attributes: [.posixPermissions: 0o700])
    }
    let files = [
      "scripts/upgrade.sh", "scripts/upgrade.py", "scripts/monitor_upgrade.py", "scripts/manage.py",
      "scripts/upgrade_progress.py", "scripts/build_host.py", "scripts/keychain_host.c", "monitor/build.sh",
    ]
    for name in files {
      let f = root.appendingPathComponent(name)
      try Data("#!/bin/sh\nexit 0\n".utf8).write(to: f)
      XCTAssertEqual(chmod(f.path, 0o700), 0)
    }
    let entry = root.appendingPathComponent("scripts/upgrade.sh")
    XCTAssertTrue(FileManager.default.isExecutableFile(atPath: entry.path))
    XCTAssertEqual(UpgradeSource.script(root: root.path)?.path, entry.path)
    let alias = root.appendingPathComponent("alias")
    try FileManager.default.createSymbolicLink(at: alias, withDestinationURL: root)
    XCTAssertNil(UpgradeSource.script(root: alias.path))
    XCTAssertEqual(chmod(root.path, 0o777), 0)
    XCTAssertNil(UpgradeSource.script(root: root.path))
    XCTAssertEqual(chmod(root.path, 0o700), 0)
    XCTAssertEqual(UpgradeSource.script(root: root.path)?.path, entry.path)
    XCTAssertEqual(chmod(entry.path, 0o777), 0)
    XCTAssertNil(UpgradeSource.script(root: root.path))
    try FileManager.default.removeItem(at: entry)
    try FileManager.default.createSymbolicLink(
      at: entry, withDestinationURL: root.appendingPathComponent("monitor/build.sh"))
    XCTAssertNil(UpgradeSource.script(root: root.path))
  }
}

extension UpgradeTests {
  func testOnlyPublicRepositoryIdentifiers() {
    XCTAssertTrue(Engine.validRepo("sample/agents.macos"))
    for bad in ["", "https://example.org", "../escape", "org/repo\n", "org/name?token", "a/b/c"] {
      XCTAssertFalse(Engine.validRepo(bad))
    }
    XCTAssertEqual(englishStep("doctor"), "Verify Codex tools")
  }

  func testControlCenterDecodesLimitedGrant() throws {
    let json = """
      {"registered":true,"git":true,"policy":"read-only","projects":[
        {"id":"fixture","path":"demo","validator":"python","allowed_paths":["sample.txt"],
         "allow_write":false,"allow_tests":false,"allow_build":false,"build_only":[]}
      ]}
      """
    let status = try JSONDecoder().decode(Installation.self, from: Data(json.utf8))
    XCTAssertEqual(status.policy, "read-only")
    XCTAssertEqual(status.projects.first?.allow_write, false)
    XCTAssertEqual(status.projects.first?.allowed_paths, ["sample.txt"])
  }
}
