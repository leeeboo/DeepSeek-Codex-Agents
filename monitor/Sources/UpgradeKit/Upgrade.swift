import Darwin
import Foundation

public enum Component: String, CaseIterable {
  case mcp, monitor, all
  public var name: String {
    switch self {
    case .mcp: L("MCP 服务", "MCP service")
    case .monitor: L("DS 监控", "DS Monitor")
    case .all: L("全部组件", "Both")
    }
  }
}

public struct Versions: Equatable {
  public static let data = FileManager.default.homeDirectoryForCurrentUser
    .appendingPathComponent("Library/Application Support/deepseek-codex-agents")
  public var mcp: String?
  public var monitor: String?

  public init(data: URL = data, app: URL = URL(fileURLWithPath: "/Applications/DS 监控.app")) {
    let file = app.appendingPathComponent("Contents/Info.plist")
    if let bytes = try? Data(contentsOf: file),
      let info = try? PropertyListSerialization.propertyList(from: bytes, format: nil)
        as? [String: Any],
      info["CFBundleIdentifier"] as? String == "local.codex.deepseek.monitor"
    {
      monitor = info["CFBundleShortVersionString"] as? String
    }
    func children(_ url: URL) -> [URL] {
      (try? FileManager.default.contentsOfDirectory(at: url, includingPropertiesForKeys: nil)) ?? []
    }
    let lib = data.appendingPathComponent("venv/lib")
    let entries = children(lib).filter { $0.lastPathComponent.hasPrefix("python3.") }
      .flatMap { children($0.appendingPathComponent("site-packages")) }
      .filter {
        $0.lastPathComponent.hasPrefix("deepseek_codex_agents-") && $0.pathExtension == "dist-info"
      }
    if entries.count == 1,
      let meta = try? String(
        contentsOf: entries[0].appendingPathComponent("METADATA"), encoding: .utf8),
      let line = meta.split(separator: "\n").first(where: { $0.hasPrefix("Version: ") })
    {
      mcp = String(line.dropFirst(9)).trimmingCharacters(in: .whitespacesAndNewlines)
    }
  }
}

public struct UpgradeReport: Decodable, Equatable {
  public struct Step: Decodable, Equatable, Identifiable {
    public let key, title, state, detail: String
    public let percent: Int
    public var id: String { key }
  }
  public struct Recovery: Decodable, Equatable {
    public let title, state: String
  }
  public let id, component: String
  public var state: String
  public let steps: [Step]
  public let rollbacks: [Recovery]
  public let warning: String?
  public let started, updated: TimeInterval
  public var busy: Bool { state == "running" || state == "rolling_back" }
  public var fraction: Double {
    let count = Double(steps.filter { $0.state == "passed" }.count)
    let part = Double(steps.first { $0.state == "running" }?.percent ?? 0) / 100
    return min(1, max(0, (count + part) / Double(max(steps.count, 1))))
  }
  public var summary: String {
    switch state {
    case "passed": L("升级完成", "Update complete")
    case "failed": L("升级失败", "Update failed")
    case "rolled_back": L("升级失败，已回滚", "Update failed · Rolled back")
    case "rolling_back": L("正在回滚", "Rolling back")
    case "rollback_failed": L("回滚未完成，请检查备份", "Rollback incomplete. Check backup.")
    case "running":
      steps.first { $0.state == "running" }.map { L($0.title, englishStep($0.key)) }
        ?? L("正在准备", "Preparing")
    default: L("升级中断，请检查安装状态", "Update interrupted. Check installation.")
    }
  }

  public static func read(data: URL = Versions.data) -> Self? {
    let file = data.appendingPathComponent("upgrade-status.json")
    let fd = open(file.path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
    guard fd >= 0 else { return nil }
    let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    defer { try? handle.close() }
    var st = stat()
    guard fstat(fd, &st) == 0, st.st_uid == getuid(), (st.st_mode & S_IFMT) == S_IFREG,
      st.st_nlink == 1, st.st_mode & 0o077 == 0, st.st_size <= 32768,
      let bytes = try? handle.read(upToCount: 32768),
      var report = try? JSONDecoder().decode(Self.self, from: bytes)
    else { return nil }
    // The writer holds an exclusive lock until the final status is published.
    if report.busy {
      let lock = open(
        data.appendingPathComponent(".upgrade-lock").path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
      defer { if lock >= 0 { close(lock) } }
      if lock < 0 || flock(lock, LOCK_SH | LOCK_NB) == 0 || errno != EWOULDBLOCK {
        report.state = "interrupted"
      }
    }
    return report
  }
}

public enum UpgradeSource {
  // Use only the checkout recorded by the signed local build. No paths from job data or URLs.
  public static func script(root: String) -> URL? {
    guard root.hasPrefix("/") else { return nil }
    let base = URL(fileURLWithPath: root, isDirectory: true)
    for name in [
      "", "scripts", "scripts/upgrade.sh", "scripts/upgrade.py", "scripts/monitor_upgrade.py",
      "scripts/manage.py", "scripts/upgrade_progress.py", "scripts/build_host.py",
      "scripts/keychain_host.c", "monitor", "monitor/build.sh",
    ] {
      // macOS 15 appends an extra trailing slash for an empty path component.
      // Inspect the root itself so lstat and canonicalization see the same path.
      let file = name.isEmpty ? base : base.appendingPathComponent(name)
      var st = stat()
      guard lstat(file.path, &st) == 0, st.st_uid == getuid(), st.st_mode & 0o022 == 0,
        st.st_mode & S_IFMT == (name.contains(".") ? S_IFREG : S_IFDIR),
        file.resolvingSymlinksInPath().path == file.path
      else { return nil }
    }
    let file = base.appendingPathComponent("scripts/upgrade.sh")
    return FileManager.default.isExecutableFile(atPath: file.path) ? file : nil
  }
}
