import Foundation

public struct Grant: Decodable, Identifiable {
  public let id, path, validator: String
  public let allowed_paths, build_only: [String]
  public let allow_write, allow_tests, allow_build: Bool
  public let apple: AppleTarget?
  public let scenario: String?
  public struct AppleTarget: Decodable {
    public let scheme, platform: String?
  }
}

public struct Installation: Decodable {
  public let registered, git: Bool
  public let policy: String
  public let projects: [Grant]
}

public enum Engine {
  public static let app = URL(fileURLWithPath: "/Applications/DS 监控.app")
  public static var host: URL {
    let url = Bundle.main.bundleURL
    return url.lastPathComponent == "DSUpdater.app"
      ? url.deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
      : url
  }
  public static var kit: URL { host.appendingPathComponent("Contents/Resources/Kit") }
  public static var packaged: Bool {
    FileManager.default.isExecutableFile(
      atPath: kit.appendingPathComponent("Runtime/bin/python").path)
  }
  public static var installedLocation: Bool { host.standardizedFileURL.path == app.path }
  public static var automatic: Bool {
    Preferences.shared.bool(forKey: "automatic")
      && validRepo(Preferences.shared.string(forKey: "repo") ?? "")
  }
  public static func validRepo(_ value: String) -> Bool {
    value.count <= 150
      && value.range(
        of: "^[A-Za-z0-9_-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*\\z", options: .regularExpression) != nil
  }
  public static func request(_ data: Data) throws -> Data {
    let source = Bundle.main.object(forInfoDictionaryKey: "DSUpgradeSource") as? String ?? ""
    let base = packaged ? kit : URL(fileURLWithPath: source)
    guard packaged || UpgradeSource.script(root: source) != nil else {
      throw CocoaError(.fileNoSuchFile)
    }
    let process = Process()
    process.executableURL = base.appendingPathComponent(
      packaged ? "Runtime/bin/python" : ".venv/bin/python")
    process.currentDirectoryURL = base
    process.arguments = ["-IB", base.appendingPathComponent("scripts/distribution.py").path]
    process.environment = [
      "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin",
      "LANG": "en_US.UTF-8", "HOME": FileManager.default.homeDirectoryForCurrentUser.path,
      "TMPDIR": NSTemporaryDirectory(), "DS_UPGRADE_GUI": "1",
    ]
    let input = Pipe()
    let output = Pipe()
    process.standardInput = input
    process.standardOutput = output
    process.standardError = FileHandle.nullDevice
    try process.run()
    defer { if process.isRunning { process.terminate() } }
    try input.fileHandleForWriting.write(contentsOf: data)
    try input.fileHandleForWriting.close()
    let result = try output.fileHandleForReading.readToEnd() ?? Data()
    process.waitUntilExit()
    guard process.terminationStatus == 0 else { throw CocoaError(.executableRuntimeMismatch) }
    return result
  }
  public static func scheduledUpdate() async {
    let defaults = Preferences.shared
    guard installedLocation, packaged, automatic,
      Date().timeIntervalSince1970 - defaults.double(forKey: "lastAttempt") >= 86400,
      let repo = defaults.string(forKey: "repo"), validRepo(repo)
    else { return }
    defaults.set(Date().timeIntervalSince1970, forKey: "lastAttempt")
    let result = await Task.detached {
      do {
        let raw = try request(JSONSerialization.data(withJSONObject: ["action": "status"]))
        let state = try JSONDecoder().decode(Installation.self, from: raw)
        let options: [String: Any] = [
          "action": "update", "repo": repo, "scope": state.registered ? "all" : "monitor",
          "automatic": true,
        ]
        let response = try request(JSONSerialization.data(withJSONObject: options))
        return (try JSONDecoder().decode([String: String].self, from: response))["result"]
          ?? "failed"
      } catch { return "failed" }
    }.value
    defaults.set(result, forKey: "lastResult")
  }
}
