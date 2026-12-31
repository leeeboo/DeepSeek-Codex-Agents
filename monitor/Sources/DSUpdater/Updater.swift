import APIHealth
import AppKit
import SwiftUI
import UniformTypeIdentifiers
import UpgradeKit

@main
struct Updater {
  @MainActor static func main() {
    let app = NSApplication.shared
    let delegate = UpdaterDelegate()
    app.setActivationPolicy(.regular)
    app.delegate = delegate
    withExtendedLifetime(delegate) { app.run() }
  }
}

@MainActor
final class UpdaterDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
  let model = UpgradeModel()
  var window: NSWindow!

  func applicationDidFinishLaunching(_ notification: Notification) {
    let height = min(828, max(578, (NSScreen.main?.visibleFrame.height ?? 760) - 58))
    window = NSWindow(
      contentRect: NSRect(x: 0, y: 0, width: 620, height: height),
      styleMask: [.titled, .closable, .miniaturizable, .resizable],
      backing: .buffered, defer: false)
    window.title = L("DS 控制中心", "DS Control Center")
    window.contentMinSize = NSSize(width: 570, height: 578)
    window.isReleasedWhenClosed = false
    window.delegate = self
    window.contentView = NSHostingView(rootView: ControlCenter(model: model))
    window.center()
    present()
  }

  func present() {
    model.refresh()
    model.operate(["action": "status"])
    NSApp.activate(ignoringOtherApps: true)
    window.makeKeyAndOrderFront(nil)
  }

  func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool
  {
    present()
    return false
  }

  func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
    if model.working || model.process != nil {
      window.orderOut(nil)
      return .terminateCancel
    }
    return .terminateNow
  }

  func windowShouldClose(_ sender: NSWindow) -> Bool {
    if model.working || model.process != nil {
      sender.orderOut(nil)
      return false
    }
    return true
  }
  func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
}

@MainActor
final class UpgradeModel: ObservableObject {
  @Published var install: Installation?
  @Published var working = false
  @Published var notice: String?
  @Published var versions = Versions()
  @Published var report = UpgradeReport.read()
  @Published var launching = false
  @Published var error: String?
  @Published var process: Process?
  let source = Bundle.main.object(forInfoDictionaryKey: "DSUpgradeSource") as? String ?? ""
  @Published private var reopening = false
  @Published var health = HealthHistory.read()
  @Published var checking = false
  var busy: Bool { working || checking || reopening || process != nil || report?.busy == true }
  private var initialID: String?
  private var timer: Timer?
  private var lastVersionRead = Date.distantPast

  init() {
    timer = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { [weak self] _ in
      Task { @MainActor in self?.refresh() }
    }
  }

  func refresh() {
    let current = UpgradeReport.read()
    if current != report || Date().timeIntervalSince(lastVersionRead) > 5 {
      let next = Versions()
      if versions != next { versions = next }
      lastVersionRead = Date()
    }
    if let current, current != report {
      report = current
      if current.id != initialID { launching = false }
    }
  }

  // Replacing the bundle invalidates the old process’s accessibility identity.
  // Hand off the persisted result only after the child has finished and released its lock.
  private func reopenInstalledWindow() {
    let configuration = NSWorkspace.OpenConfiguration()
    configuration.createsNewApplicationInstance = true
    configuration.activates = NSApp.isActive
    reopening = true
    NSWorkspace.shared.openApplication(at: Bundle.main.bundleURL, configuration: configuration) {
      [weak self] app, _ in
      Task { @MainActor in
        if let app, app.processIdentifier != ProcessInfo.processInfo.processIdentifier {
          NSApp.terminate(nil)
        } else {
          self?.reopening = false
          self?.error = L(
            "请关闭并重新打开升级中心以使用新版本。", "Reopen the control center to use the new version.")
        }
      }
    }
  }

  func checkAPI() {
    refresh()
    guard !busy else { return }
    checking = true
    Task {
      let result = await Probe.check()
      health = result
      HealthHistory.write(result)
      checking = false
    }
  }

  func operate(_ options: [String: Any]) {
    guard !busy, let bytes = try? JSONSerialization.data(withJSONObject: options) else { return }
    let action = options["action"] as? String
    notice = nil
    error = nil
    working = true
    Task {
      defer { working = false }
      do {
        let data = try await Task.detached { try Engine.request(bytes) }.value
        if action == "demo" {
          notice = L(
            "离线演示通过 · 2 项集成 · 1 次问答 · ¥0", "Offline demo passed · 2 patches · 1 question · ¥0")
        } else if action == "update" {
          let result = try JSONDecoder().decode([String: String].self, from: data)
          refresh()
          let changed = result["result"] == "updated"
          notice = changed ? L("安装验证完成", "Update verified") : L("已是最新版本", "Up to date")
          if changed && options["scope"] as? String != "mcp" { reopenInstalledWindow() }
        } else {
          install = try JSONDecoder().decode(Installation.self, from: data)
          versions = Versions()
          if action != "status" {
            notice =
              action == "install"
              ? L("已安装并通过握手。请新建 Codex 对话。", "Installed and verified. Open a fresh Codex chat.")
              : L("设置已生效", "Changes saved")
          }
        }
      } catch {
        self.error =
          action == "update"
          ? L(
            "无法更新。检查来源、签名、版本及活动任务。",
            "Update blocked. Check source, signature, versions and active jobs.")
          : L(
            "操作未完成。检查 Git、路径、配置冲突与活动任务。",
            "Operation failed. Check Git, paths, existing grants and active jobs.")
      }
      if !NSApp.windows.contains(where: { $0.isVisible || $0.isMiniaturized }) {
        working = false
        NSApp.terminate(nil)
      }
    }
  }

  func start(_ scope: Component) {
    if Engine.packaged {
      let picker = NSOpenPanel()
      picker.allowedContentTypes = [.diskImage]
      picker.message = L("选择已签名的 DS 安装映像", "Choose a signed DS disk image")
      if picker.runModal() == .OK, let url = picker.url {
        operate(["action": "update", "image": url.path, "scope": scope.rawValue])
      }
      return
    }
    refresh()
    guard !busy else { return }
    guard let script = UpgradeSource.script(root: source) else {
      error = L(
        "无法验证本机项目目录。请检查路径和权限，项目移动后请从新目录升级监控。",
        "Cannot verify the source folder. Rebuild from the new location if moved.")
      return
    }
    let child = Process()
    child.executableURL = script
    child.currentDirectoryURL = script.deletingLastPathComponent().deletingLastPathComponent()
    child.arguments = [scope.rawValue]
    child.environment = [
      "HOME": FileManager.default.homeDirectoryForCurrentUser.path,
      "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin",
      "LANG": "en_US.UTF-8", "TMPDIR": NSTemporaryDirectory(), "DS_UPGRADE_GUI": "1",
    ]
    child.standardInput = FileHandle.nullDevice
    child.standardOutput = FileHandle.nullDevice
    child.standardError = FileHandle.nullDevice
    child.terminationHandler = { [weak self] task in
      Task { @MainActor in
        guard let self else { return }
        self.process = nil
        self.launching = false
        self.refresh()
        if self.report?.id == self.initialID || self.report == nil {
          self.error = L(
            "未能启动升级。请检查本机工具链、安装目录及是否已有升级在运行。",
            "Check the toolchain, installation and other running updates.")
        } else if task.terminationStatus != 0 && self.report?.state == "passed" {
          self.error = L("升级进程异常退出，请检查安装状态。", "Update exited unexpectedly. Check installation.")
        }
        if NSApp.windows.allSatisfy({ !$0.isVisible && !$0.isMiniaturized }) {
          NSApp.terminate(nil)
        } else if scope != .mcp, self.error == nil, self.report?.state == "passed",
          NSApp.windows.contains(where: { $0.isVisible && !$0.isMiniaturized })
        {
          self.reopenInstalledWindow()
        }
      }
    }
    initialID = report?.id
    error = nil
    launching = true
    process = child
    do { try child.run() } catch {
      self.process = nil
      launching = false
      self.error = L("升级脚本启动失败，请检查执行权限。", "Check update script permissions.")
    }
  }
}
