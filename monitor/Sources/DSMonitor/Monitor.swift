import AppKit
import ServiceManagement
import SwiftUI
import UpgradeKit

private actor Reader {
  private let ledger: Ledger
  init(_ root: URL) { ledger = Ledger(root) }
  func load() throws -> Snapshot { try ledger.read() }
}

@MainActor
final class Monitor: ObservableObject {
  @Published var snapshot = Snapshot()
  @Published var issue: ReadIssue?
  @Published var checked: Date?
  @Published var pinned = false
  @Published var loginMessage = ""
  @Published var showingSettings = false
  @Published private(set) var presentationID = UUID()
  @Published var selection: String?
  @Published var filter = Filter.all
  @Published var search = ""
  struct Deletion {
    let keys: Set<String>
    let single: String?
  }
  @Published var deletion: Deletion?
  @Published private var removed: Set<String>
  @Published private(set) var lastRemoval = Set<String>()
  @Published var sound = UserDefaults.standard.bool(forKey: "sound") {
    didSet { UserDefaults.standard.set(sound, forKey: "sound") }
  }
  @Published var launchAtLogin = SMAppService.mainApp.status == .enabled
  var updated: (() -> Void)?
  var closePanel: (() -> Void)?
  var pinChanged: (() -> Void)?
  private let ledger: Reader
  private var inFlight = false
  private var notices: Set<String>?
  private var timer: Timer?
  private var lastChime = Date.distantPast
  var time: Double { (checked ?? Date()).timeIntervalSince1970 }
  var listed: [Job] { snapshot.jobs.filter { $0.working || !removed.contains($0.historyKey) } }
  var history: [Job] { listed.filter { !$0.working } }
  // Live alerts stay reachable even when their task was removed from history.
  var flagged: [Job] {
    snapshot.jobs.filter {
      $0.needs(time)
        && ($0.working || !removed.contains($0.historyKey) || $0.unreadBilling || $0.critical(time))
    }
  }
  var current: Job? { snapshot.jobs.first { $0.id == selection } }
  var alerts: [Job] {
    snapshot.jobs.filter {
      $0.waiting || $0.unreadBilling || $0.critical(time)
    }
  }
  var liveWarnings: Int { alerts.count }
  enum Filter: String, CaseIterable {
    case all = "全部"
    case live = "进行中"
    case attention = "需关注"
    var label: String { L(rawValue, self == .live ? "Active" : self == .all ? "All" : "Alerts") }
  }
  var visible: [Job] {
    let term = search.trimmingCharacters(in: .whitespacesAndNewlines)
    let rows = filter == .attention ? flagged : listed
    return rows.filter { j in
      (filter != .live || j.working)
        && (term.isEmpty
          || [j.project, j.id, j.model, j.workflow, j.node, j.status].joined(separator: " ")
            .localizedCaseInsensitiveContains(term))
    }.sorted { a, b in
      let p = a.priority(time)
      let q = b.priority(time)
      if p != q { return p < q }
      return a.recent > b.recent
    }
  }
  private let defaults: UserDefaults
  private let historyDefaultsKey = "removedHistoryEntries"
  private let readKey = "readPendingReservations"
  private var readReceipts: Set<String>

  init(root: URL, defaults: UserDefaults = .standard) {
    ledger = Reader(root)
    self.defaults = defaults
    removed = Set(defaults.stringArray(forKey: historyDefaultsKey) ?? [])
    readReceipts = Set(defaults.stringArray(forKey: readKey) ?? [])
  }

  func prepareForOpen() {
    deletion = nil
    showingSettings = false
    selection = nil
    search = ""
    filter = .all
    presentationID = UUID()
  }

  func canDelete(_ job: Job) -> Bool {
    issue == nil && !job.working && !removed.contains(job.historyKey)
  }

  func requestDeletion(_ job: Job? = nil) {
    guard issue == nil else { return }
    if let job {
      guard canDelete(job) else { return }
      deletion = Deletion(keys: [job.historyKey], single: "\(job.project) · \(job.id.prefix(7))")
    } else {
      let keys = Set(history.map(\.historyKey))
      if !keys.isEmpty { deletion = Deletion(keys: keys, single: nil) }
    }
  }

  func confirmDeletion() {
    guard let deletion, issue == nil else { return }
    self.deletion = nil
    // A refresh during confirmation must not remove resumed or newly completed work.
    let keys = deletion.keys.intersection(history.map(\.historyKey))
    guard !keys.isEmpty else { return }
    if let current, keys.contains(current.historyKey) { selection = nil }
    lastRemoval = keys
    removed.formUnion(keys)
    defaults.set(removed.sorted(), forKey: historyDefaultsKey)
  }

  func undoDeletion() {
    removed.subtract(lastRemoval)
    lastRemoval.removeAll()
    defaults.set(removed.sorted(), forKey: historyDefaultsKey)
  }

  func setRead(_ read: Bool, for reservation: Reservation) {
    guard issue == nil, reservation.pending,
      snapshot.jobs.first(where: { $0.id == reservation.job })?.reservations.contains(reservation)
        == true
    else { return }
    if read { readReceipts.insert(reservation.id) } else { readReceipts.remove(reservation.id) }
    defaults.set(readReceipts.sorted(), forKey: readKey)
    snapshot.applyReadReceipts(readReceipts)
    notices = snapshot.notices(time)
    updated?()
  }

  func start() {
    refresh()
    let timer = Timer(timeInterval: 3, repeats: true) { [weak self] _ in
      Task { @MainActor in self?.refresh() }
    }
    timer.tolerance = 0.35
    RunLoop.main.add(timer, forMode: .common)
    self.timer = timer
  }
  func refresh() {
    guard !inFlight else { return }
    inFlight = true
    Task { [weak self, ledger] in
      do {
        let data = try await ledger.load()
        self?.receive(.success(data))
      } catch { self?.receive(.failure(error)) }
    }
  }
  func receive(_ result: Result<Snapshot, Error>) {
    inFlight = false
    switch result {
    case .success(var fresh):
      fresh.applyReadReceipts(readReceipts)
      if snapshot != fresh { snapshot = fresh }
      if selection != nil && current == nil { selection = nil }
      if issue != nil { issue = nil }
      checked = Date()
    case .failure(let error):
      issue = error as? ReadIssue ?? .inaccessible
    }
    var new = snapshot.notices(time)
    if issue != nil { new.insert("unavailable") }
    if let notices, sound, !new.isSubset(of: notices), Date().timeIntervalSince(lastChime) > 8 {
      NSSound(named: "Glass")?.play()
      lastChime = Date()
    }
    notices = new
    updated?()
  }
  func toggleLogin() {
    let service = SMAppService.mainApp
    do {
      if service.status == .enabled {
        try service.unregister()
      } else if service.status == .requiresApproval {
        SMAppService.openSystemSettingsLoginItems()
      } else {
        try service.register()
      }
      loginMessage =
        service.status == .requiresApproval
        ? L("请在系统设置的登录项中允许启动", "Allow launch in System Settings → Login Items") : ""
    } catch { loginMessage = L("设置未生效，可在系统设置的登录项中添加此应用", "Check Login Items in System Settings") }
    launchAtLogin = service.status == .enabled
  }
}

final class KeyPanel: NSPanel {
  override var canBecomeKey: Bool { true }
  override func cancelOperation(_ sender: Any?) { close() }
}

@MainActor
final class Delegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
  private var item: NSStatusItem!
  private var lastGlyph: StatusGlyph?
  private var panel: KeyPanel!
  private var monitor: Monitor!
  private var watcher: Any?
  private var outsideClick: Any?
  func applicationDidFinishLaunching(_ notification: Notification) {
    if let id = Bundle.main.bundleIdentifier, !id.isEmpty,
      let other = NSRunningApplication.runningApplications(withBundleIdentifier: id)
        .first(where: { $0.processIdentifier != ProcessInfo.processInfo.processIdentifier })
    {
      if CommandLine.arguments.contains("--upgrade-check") { exit(30) }
      NSWorkspace.shared.openApplication(
        at: other.bundleURL ?? Bundle.main.bundleURL,
        configuration: NSWorkspace.OpenConfiguration())
      NSApp.terminate(nil)
      return
    }
    var root = FileManager.default.homeDirectoryForCurrentUser
      .appendingPathComponent("Library/Application Support/deepseek-codex-agents")
    #if DEBUG
      if let testRoot = ProcessInfo.processInfo.environment["MONITOR_TEST_HOME"] {
        root = URL(fileURLWithPath: testRoot)
      }
    #endif
    monitor = Monitor(root: root)
    item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    let button = item.button!
    button.target = self
    button.action = #selector(toggle)
    // The menu bar can fold its overflow area before mouse-up reaches the button.
    button.sendAction(on: [.leftMouseDown, .rightMouseDown])
    button.title = ""
    button.imagePosition = .imageOnly
    button.imageScaling = .scaleNone
    button.setAccessibilityLabel(L("DS 监控", "DS Monitor"))
    monitor.updated = { [weak self] in self?.renderStatus() }
    monitor.closePanel = { [weak self] in self?.dismiss() }
    monitor.pinChanged = { [weak self] in self?.updateDismissal() }
    panel = KeyPanel(
      contentRect: NSRect(x: 0, y: 0, width: 420, height: 570),
      styleMask: [.borderless, .fullSizeContentView, .nonactivatingPanel], backing: .buffered,
      defer: false)
    panel.title = L("DS 监控", "DS Monitor")
    panel.isReleasedWhenClosed = false
    panel.isOpaque = false
    panel.backgroundColor = .clear
    panel.hasShadow = true
    panel.level = .floating
    // The host of the menu bar can retain activation during a status-item action.
    // A focus transition or the overflow area folding is not an outside click.
    panel.hidesOnDeactivate = false
    panel.collectionBehavior = [.moveToActiveSpace, .fullScreenAuxiliary]
    panel.delegate = self
    let view = NSHostingView(rootView: Dashboard(m: monitor))
    view.sizingOptions = []
    panel.contentView = view
    renderStatus()
    monitor.start()
    watcher = NSWorkspace.shared.notificationCenter.addObserver(
      forName: NSWorkspace.didWakeNotification,
      object: nil, queue: .main
    ) { [weak self] _ in Task { @MainActor in self?.monitor.refresh() } }
    if CommandLine.arguments.contains("--upgrade-check") {
      Task { await self.checkUpgrade() }
      return
    }
    if Engine.packaged {
      if !Engine.installedLocation
        || !FileManager.default.fileExists(
          atPath: Versions.data.appendingPathComponent(".runtime").path)
      {
        NSWorkspace.shared.openApplication(
          at: Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers/DSUpdater.app"),
          configuration: .init())
      }
      Task { await Engine.scheduledUpdate() }
      Timer.scheduledTimer(withTimeInterval: 3600, repeats: true) { _ in
        Task { await Engine.scheduledUpdate() }
      }
    }
    #if DEBUG
      probe()
    #endif
  }
  // Exercise the installed status item without screen capture or synthetic system input.
  private func checkUpgrade() async {
    func waitFor(_ stage: String, _ condition: () -> Bool) async {
      for _ in 0..<50 {
        try? await Task.sleep(nanoseconds: 100_000_000)
        if condition() { return }
      }
      // Keep diagnostics free of task names, paths and account information.
      let state =
        "visible=\(panel.isVisible) space=\(panel.isOnActiveSpace) onscreen=\(panel.occlusionState.contains(.visible))"
      FileHandle.standardError.write(Data("DS_CHECK_TIMEOUT \(stage) \(state)\n".utf8))
      exit(31)
    }
    func visible() -> Bool {
      panel.isVisible && panel.isOnActiveSpace && panel.occlusionState.contains(.visible)
        && panel.contentView?.window === panel
    }
    await waitFor("ledger") { self.monitor.checked != nil || self.monitor.issue != nil }
    guard monitor.issue == nil, let checked = monitor.checked, let button = item.button,
      button.image != nil
    else { exit(32) }
    button.performClick(nil)
    await waitFor("open") { visible() }
    let first = monitor.visible.first?.id
    if let first {
      monitor.selection = first
      await waitFor("detail") { visible() && self.monitor.current?.id == first }
    }
    monitor.filter = .attention
    monitor.search = "upgrade-check"
    monitor.showingSettings = true
    await waitFor("settings") { visible() && self.monitor.showingSettings }
    button.performClick(nil)
    await waitFor("close") { !self.panel.isVisible && self.outsideClick == nil }
    button.performClick(nil)
    await waitFor("refresh") { visible() && (self.monitor.checked ?? .distantPast) > checked }
    guard monitor.issue == nil, !monitor.showingSettings, monitor.selection == nil,
      monitor.search.isEmpty, monitor.filter == .all, monitor.deletion == nil
    else { exit(33) }
    button.performClick(nil)
    await waitFor("dismiss") { !self.panel.isVisible && self.outsideClick == nil }
    print("DS_CHECK_OK login=\(monitor.launchAtLogin) detail=\(first != nil)")
    NSApp.terminate(nil)
  }
  func renderStatus() {
    guard let b = item.button else { return }
    let s = monitor.snapshot
    let now = monitor.time
    let glyph = StatusGlyph(s, now: now, offline: monitor.issue != nil)
    if glyph != lastGlyph {
      b.image = glyph.image()
      lastGlyph = glyph
    }
    if let issue = monitor.issue {
      b.toolTip = L("DS 监控　\(issue.label)", "DS Monitor · \(issue.label)")
    } else {
      let alerts = monitor.alerts
      var lines = [
        L(
          "DS 监控　\(glyph.running) 进行中　\(alerts.count) 条任务提醒",
          "DS Monitor · \(glyph.running) active · \(alerts.count) alerts")
      ]
      if alerts.contains(where: { $0.stale(now) }) { lines.append(L("心跳超时", "Stale")) }
      if alerts.contains(where: { $0.recentIssue(now) }) {
        lines.append(L("近期失败或中断", "Recent failure or interruption"))
      }
      if alerts.contains(where: { $0.waiting }) { lines.append(L("等待 GPT", "Waiting for GPT")) }
      if alerts.contains(where: { $0.unreadBilling }) {
        lines.append(L("费用待核账", "Pending billing"))
      }
      if s.warning {
        lines.append(
          (s.ratio ?? 0) >= 1
            ? L("已达日预算", "Daily budget reached") : L("已达日预算的 80%", "80% of daily budget"))
      }
      lines.append(
        L(
          "今日估算 \(money(s.cost))　预留 \(money(s.reserved, precise: true))",
          "Today \(money(s.cost)) · Held \(money(s.reserved, precise: true))"))
      b.toolTip = lines.joined(separator: "\n")
    }
    b.setAccessibilityValue(b.toolTip)
  }
  func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool
  {
    if panel != nil { show() }
    return false
  }
  @objc func toggle() {
    if panel.isVisible && panel.isOnActiveSpace && panel.occlusionState.contains(.visible) {
      dismiss()
    } else {
      show()
    }
  }
  func show() {
    monitor.prepareForOpen()
    monitor.refresh()
    monitor.launchAtLogin = SMAppService.mainApp.status == .enabled
    let anchor = item.button?.window
    guard let screen = anchor?.screen ?? NSScreen.main else { return }
    let area = screen.visibleFrame.insetBy(dx: 8, dy: 7)
    let w = min(420, area.width)
    let h = min(570, area.height)
    let center = anchor?.frame.midX ?? area.maxX
    let x = min(area.maxX - w, max(area.minX, center - w / 2))
    panel.setFrame(NSRect(x: x, y: area.maxY - h, width: w, height: h), display: true)
    if NSApp.isHidden { NSApp.unhideWithoutActivation() }
    panel.orderFrontRegardless()
    panel.makeKey()
    updateDismissal()
  }
  private func dismiss() {
    monitor.deletion = nil
    panel.orderOut(nil)
    stopDismissal()
  }
  func windowWillClose(_ notification: Notification) {
    monitor.deletion = nil
    stopDismissal()
  }
  private func stopDismissal() {
    if let outsideClick { NSEvent.removeMonitor(outsideClick) }
    outsideClick = nil
  }
  private func updateDismissal() {
    stopDismissal()
    guard panel.isVisible, !monitor.pinned else { return }
    // Scope this to outside button presses while the panel is up. No keyboard
    // events, event storage, accessibility permissions or input injection.
    outsideClick = NSEvent.addGlobalMonitorForEvents(
      matching: [.leftMouseDown, .rightMouseDown, .otherMouseDown]
    ) { [weak self] _ in
      guard let self, !self.monitor.pinned, self.panel.isVisible else { return }
      let point = NSEvent.mouseLocation
      // macOS may also deliver our status item click via MenuBarAgent.
      if let screen = NSScreen.screens.first(where: { $0.frame.contains(point) }),
        point.y >= screen.frame.maxY - NSStatusBar.system.thickness
      {
        return
      }
      if !self.panel.frame.contains(point) { self.dismiss() }
    }
  }
  #if DEBUG
    private func probe() {
      guard let folder = ProcessInfo.processInfo.environment["MONITOR_CAPTURE"] else { return }
      func later(_ t: Double, _ fn: @escaping @MainActor () -> Void) {
        DispatchQueue.main.asyncAfter(deadline: .now() + t) { fn() }
      }
      func save(_ key: String) {
        guard panel.isVisible, panel.isOnActiveSpace, panel.occlusionState.contains(.visible),
          panel.styleMask.contains(.nonactivatingPanel), !panel.hidesOnDeactivate,
          let view = panel.contentView,
          let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds)
        else { exit(21) }
        view.cacheDisplay(in: view.bounds, to: rep)
        try! rep.representation(using: .png, properties: [:])!.write(
          to: URL(fileURLWithPath: folder + "/" + key + ".png"))
        print(
          key, item.button!.title, monitor.snapshot.jobs.count, monitor.snapshot.cost,
          monitor.snapshot.reserved)
      }
      later(0.8) { self.item.button!.performClick(nil) }
      func verifyPinCycle() {
        guard self.outsideClick != nil else { exit(24) }
        self.monitor.pinned = true
        self.monitor.pinChanged?()
        guard self.outsideClick == nil else { exit(25) }
      }
      func unpin() {
        self.monitor.pinned = false
        self.monitor.pinChanged?()
        guard self.outsideClick != nil else { exit(26) }
      }
      // Keep unrelated desktop clicks from racing the long capture checks.
      later(1.2) { verifyPinCycle() }
      later(1.6) {
        save("list")
        self.monitor.filter = .attention
      }
      later(2.3) {
        save("attention")
        self.monitor.filter = .all
        self.monitor.selection =
          self.monitor.snapshot.jobs.first(where: { $0.checks.count > 4 })?.id
          ?? self.monitor.visible.first?.id
      }
      later(3.1) {
        save("detail")
        unpin()
        self.item.button!.performClick(nil)
      }
      later(3.6) {
        if self.panel.isVisible { exit(22) }
      }
      later(6.45) {
        print(
          "hidden", self.panel.isVisible, self.item.button!.title, self.monitor.snapshot.running)
      }
      later(6.7) { self.item.button!.performClick(nil) }
      later(7.3) {
        guard self.monitor.selection == nil else { exit(27) }
        save("reopened")
        verifyPinCycle()
      }
      // Cover a full refresh after reopening. isVisible alone may be true for
      // a window the system hides while another application remains active.
      later(11) {
        save("after-refresh")
        unpin()
        self.item.button!.performClick(nil)
      }
      later(11.5) {
        if self.panel.isVisible || self.outsideClick != nil { exit(23) }
        NSApp.terminate(nil)
      }
    }
  #endif
}
