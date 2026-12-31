import SwiftUI
import UpgradeKit

private let mint = Color(red: 0.05, green: 0.64, blue: 0.50)
private let ocean = Color(red: 0.20, green: 0.43, blue: 0.93)
private let amber = Color(red: 0.95, green: 0.54, blue: 0.09)
private let bg = Color(nsColor: .windowBackgroundColor)
private let card = Color(nsColor: .textBackgroundColor)

func money(_ value: Double, precise: Bool = false) -> String {
  if value == 0 { return "¥0" }
  if value < 0.000000001 { return "<¥0.000000001" }
  let digits = precise || value < 0.0001 ? 9 : 5
  return "¥"
    + String(format: "%.*f", digits, value).replacingOccurrences(
      of: "\\.?0+$", with: "", options: .regularExpression)
}
func duration(_ seconds: Double) -> String {
  if seconds > 0 && seconds < 1 { return L("不足 1 秒", "< 1s") }
  let n = Int(max(0, min(seconds, 315_360_000)))
  return n >= 3600
    ? L("\(n / 3600)时 \(n / 60 % 60)分", "\(n / 3600)h \(n / 60 % 60)m")
    : n >= 60 ? L("\(n / 60)分 \(n % 60)秒", "\(n / 60)m \(n % 60)s") : L("\(n)秒", "\(n)s")
}
private func clock(_ t: Double) -> String {
  let date = Date(timeIntervalSince1970: t)
  return date.formatted(
    .dateTime.month(.twoDigits).day(.twoDigits).hour(.twoDigits(amPM: .omitted)).minute(.twoDigits))
}
private func startClock(_ t: Double) -> String {
  Date(timeIntervalSince1970: t).formatted(
    .dateTime.month(.twoDigits).day(.twoDigits).hour(.twoDigits(amPM: .omitted)).minute(.twoDigits)
      .second(.twoDigits))
}

func timing(_ j: Job, now: Double) -> String {
  if let start = j.startedAt, let elapsed = j.elapsed(now) {
    return L(
      "开始 \(startClock(start))   ·   用时 \(duration(elapsed))",
      "Started \(startClock(start)) · Elapsed \(duration(elapsed))")
  }
  let pending = [
    "queued", "waiting_for_dependencies", "waiting_for_handoff", "cancelled", "skipped",
  ].contains(j.state)
  if englishUI {
    return (pending ? "Not started" : "Unknown start") + " · Created " + startClock(j.created)
  }
  return "\(pending ? "未开始" : "无开始记录")   ·   创建 \(startClock(j.created))"
}

private func glyph(_ j: Job, _ now: Double) -> (String, Color) {
  if j.issue { return ("exclamationmark.circle.fill", .red) }
  if j.billing { return ("yensign.circle.fill", j.unreadBilling ? amber : .secondary) }
  if j.stale(now) { return ("clock.badge.exclamationmark", amber) }
  if j.waiting { return ("bubble.left.and.bubble.right.fill", amber) }
  if j.working { return ("waveform", ocean) }
  if j.state == "succeeded" {
    return (j.integration == "passed" ? "checkmark.seal.fill" : "checkmark.circle.fill", mint)
  }
  return ("minus.circle", .secondary)
}

struct Dashboard: View {
  @ObservedObject var m: Monitor
  @State private var copied = ""
  @State private var versions = Versions()
  @State private var upgradeError = false
  @AppStorage(Preferences.language, store: Preferences.shared) var language = "system"
  private var s: Snapshot { m.snapshot }
  var body: some View {
    VStack(spacing: 0) {
      if let deletion = m.deletion {
        confirm(deletion)
      } else {
        header
        Divider()
        if let issue = m.issue {
          Label(
            issue.label + (m.checked == nil ? "" : L(" · 当前为旧数据", " · Stale data")),
            systemImage: "exclamationmark.triangle.fill"
          )
          .font(.caption.bold()).foregroundStyle(.orange).padding(9).frame(maxWidth: .infinity)
        }
        if m.showingSettings {
          preferences
        } else if let j = m.current {
          detail(j)
        } else if m.checked != nil {
          home.id(m.presentationID)
        } else {
          Spacer()
          ContentUnavailableView(
            m.issue == nil ? L("正在读取任务", "Loading jobs") : L("暂无可用数据", "No data available"),
            systemImage: "externaldrive")
          Button(L("打开安装向导", "Open setup"), action: openUpdates).buttonStyle(.borderedProminent)
          Spacer()
        }
        Divider()
        footer
      }
    }
    .id(language).font(.system(size: 13)).buttonStyle(.plain)
    .background(bg).clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
    .overlay(
      RoundedRectangle(cornerRadius: 18, style: .continuous).strokeBorder(.primary.opacity(0.12))
    )
    .onChange(of: m.selection) { _, _ in copied = "" }
    .alert(L("升级中心无法打开", "Could not open control center"), isPresented: $upgradeError) {
      Button(L("好", "OK")) {}
    } message: {
      Text(
        L(
          "请检查应用是否完整，或从项目目录运行 scripts/upgrade.sh monitor。",
          "Check your app installation and try again."))
    }
  }

  private func openUpdates() {
    let url = Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers/DSUpdater.app")
    NSWorkspace.shared.openApplication(at: url, configuration: .init()) { _, error in
      DispatchQueue.main.async {
        if error != nil { upgradeError = true } else { m.closePanel?() }
      }
    }
  }

  private func confirm(_ deletion: Monitor.Deletion) -> some View {
    VStack(spacing: 16) {
      Image(systemName: "trash").font(.system(size: 24)).foregroundStyle(.red)
      Text(
        deletion.single == nil
          ? L(
            "清空全部 \(deletion.keys.count) 条历史记录？",
            "Clear all \(deletion.keys.count) history entries?")
          : L("删除这条历史记录？", "Remove this entry?")
      )
      .font(.title3.bold())
      if let single = deletion.single {
        Text(single).lineLimit(2).truncationMode(.middle)
      } else {
        Text(L("包括当前搜索和筛选范围以外的已结束任务。", "Also removes finished jobs outside the current filter."))
      }
      Text(
        L(
          "仅从本机监控列表移除。进行中的任务、当前提醒、费用和审计记录都会保留。",
          "Only hides local history. Active jobs, alerts, costs and audit records are retained.")
      )
      .foregroundStyle(.secondary).lineSpacing(3)
      if m.issue != nil {
        Text(L("读取中断，暂时无法删除。", "Refresh interrupted. Removal unavailable.")).foregroundStyle(amber)
      }
      HStack(spacing: 12) {
        Button(L("取消", "Cancel")) { m.deletion = nil }.buttonStyle(.bordered)
        Button(
          deletion.single == nil ? L("确认清空", "Clear all") : L("确认删除", "Remove"), role: .destructive
        ) {
          m.confirmDeletion()
        }.buttonStyle(.borderedProminent).tint(.red).disabled(m.issue != nil)
      }.controlSize(.large)
    }.multilineTextAlignment(.center).padding(32)
      .frame(maxWidth: .infinity, maxHeight: .infinity)
  }

  private func tool(
    _ icon: String, _ help: String, active: Bool = false, action: @escaping () -> Void
  ) -> some View {
    Button(action: action) {
      Image(systemName: icon).font(.system(size: 13, weight: .medium))
        .foregroundStyle(active ? ocean : .secondary).frame(width: 26, height: 26)
        .contentShape(Rectangle())
    }.help(help).accessibilityLabel(help)
  }

  private var header: some View {
    HStack(spacing: 7) {
      if m.selection != nil || m.showingSettings {
        tool("chevron.left", L("返回", "Back")) {
          if m.showingSettings { m.showingSettings = false } else { m.selection = nil }
        }
      } else {
        Image(systemName: "waveform.path.ecg").font(.system(size: 16, weight: .semibold))
          .foregroundStyle(.white).frame(width: 28, height: 28)
          .background(
            LinearGradient(
              colors: [ocean, Color.indigo], startPoint: .topLeading, endPoint: .bottomTrailing),
            in: RoundedRectangle(cornerRadius: 8))
      }
      Text(
        m.showingSettings
          ? L("监控设置", "Preferences")
          : m.current == nil ? L("DS 监控", "DS Monitor") : L("任务详情", "Job details")
      ).font(
        .system(size: 15, weight: .semibold))
      Spacer()
      if !m.showingSettings {
        if let job = m.current, m.canDelete(job) {
          tool("trash", L("删除这条历史记录", "Remove history entry")) { m.requestDeletion(job) }
        }
        tool("arrow.clockwise", L("立即刷新", "Refresh")) { m.refresh() }
        tool(
          m.pinned ? "pin.fill" : "pin", m.pinned ? L("取消置顶", "Unpin") : L("固定在桌面", "Keep on top"),
          active: m.pinned
        ) {
          m.pinned.toggle()
          m.pinChanged?()
        }
        tool("arrow.up.circle", L("控制中心", "Control Center")) { openUpdates() }
        tool("gearshape", L("设置", "Settings")) {
          versions = Versions()
          m.showingSettings = true
        }
      }
      tool("xmark", L("收起监控", "Close")) { m.closePanel?() }
    }.padding(.horizontal, 15).frame(height: 53)
  }

  private var footer: some View {
    HStack(spacing: 6) {
      Circle().fill(m.issue == nil && m.checked != nil ? mint : amber).frame(width: 6, height: 6)
      Text(m.issue != nil ? L("读取中断", "Read failed") : L("本机只读", "Local only"))
      if let t = m.checked {
        Text("·  " + t.formatted(date: .omitted, time: .standard)).monospacedDigit()
      }
      Spacer()
      if m.showingSettings {
        Button(L("退出监控", "Quit")) { NSApp.terminate(nil) }.foregroundStyle(.red)
      } else {
        if !m.lastRemoval.isEmpty {
          Button(L("撤销删除", "Undo")) { m.undoDeletion() }.foregroundStyle(ocean)
        }
        if m.liveWarnings > 0 && m.issue == nil {
          Button(L("当前提醒 \(m.liveWarnings)  ›", "Alerts \(m.liveWarnings)  ›")) {
            m.selection = m.alerts.count == 1 && m.current == nil ? m.alerts[0].id : nil
            m.search = ""
            m.filter = .attention
          }.foregroundStyle(amber)
        } else {
          Text(L("每 3 秒更新", "Every 3s")).foregroundStyle(.secondary)
        }
      }
    }.font(.system(size: 11)).foregroundStyle(.secondary).padding(.horizontal, 17).frame(height: 36)
  }
  private var preferences: some View {
    ScrollView {
      VStack(alignment: .leading, spacing: 16) {
        GroupBox {
          VStack(spacing: 14) {
            Picker("语言 / Language", selection: $language) {
              Text(L("系统", "System")).tag("system")
              Text("简体中文").tag("zh")
              Text("English").tag("en")
            }
            Divider()
            Toggle(
              L("登录时启动", "Launch at login"),
              isOn: Binding(get: { m.launchAtLogin }, set: { _ in m.toggleLogin() }))
            Divider()
            Toggle(L("出现新提醒时播放提示音", "Play a sound for new alerts"), isOn: $m.sound)
          }.toggleStyle(.switch).padding(10)
        }
        if !m.loginMessage.isEmpty { Text(m.loginMessage).foregroundStyle(.orange) }
        Button(action: openUpdates) {
          HStack {
            Image(systemName: "arrow.up.circle.fill").font(.title2).foregroundStyle(ocean)
            VStack(alignment: .leading, spacing: 2) {
              Text(L("控制中心", "Control Center")).font(.headline)
              Text(
                "MCP " + (versions.mcp ?? "—") + L("  ·  监控 ", "  ·  Monitor ")
                  + (versions.monitor ?? "—")
              )
              .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
            }
            Spacer()
            Image(systemName: "chevron.right").foregroundStyle(.secondary)
          }.padding(12).background(card, in: RoundedRectangle(cornerRadius: 10))
        }
        Text(L("菜单栏怎么读", "Menu bar")).font(.headline)
        Text(
          L(
            "DS 后的数字是进行中的任务数。黄底黑字表示等待 GPT、未读待核账或接近日预算。深红底白字表示心跳超时、最近 30 分钟失败或中断、已达日预算或账本不可读。悬停查看详情。",
            "The number shows active jobs. Yellow means a pending GPT answer, unread billing or a budget warning. Red indicates a stale heartbeat, a recent failure or interruption, a spent budget or an unreadable ledger."
          ))
        Text(L("费用与隐私", "Cost & privacy")).font(.headline)
        Text(
          L(
            "按服务端 UTC 日期汇总本机账本，预估加预留达到日上限的 80% 时提醒。这里不包括账本以外的消费，也不等同于供应商账单。",
            "The local ledger uses UTC days. Estimates and reservations trigger an alert at 80% of the daily cap. Check the provider for actual charges."
          ))
        Text(
          L(
            "监控只读本机记录，不连接模型、不读取对话或补丁、不审批和恢复任务。最近检查时间只代表账本读取时间。",
            "Monitoring reads local status only. It never approves or resumes work or reads conversations and patches. The timestamp is the last ledger refresh."
          ))
        Text(
          L(
            "每 3 秒读取一次本机账本。窗口收起后继续监控，退出监控不影响任务。",
            "The menu bar checks every 3 seconds. Closing this window or quitting the app keeps jobs running."
          ))
      }.lineSpacing(3).frame(maxWidth: .infinity, alignment: .leading).padding(18)
    }.frame(maxHeight: .infinity)
  }
  private var budget: some View {
    VStack(alignment: .leading, spacing: 10) {
      HStack(spacing: 0) {
        metric(L("进行中", "Active"), String(s.running), s.running > 0 ? ocean : .primary)
        Divider().frame(height: 31)
        metric(
          L("等 GPT", "Waiting"), String(s.jobs.filter(\.waiting).count),
          s.jobs.contains(where: \.waiting) ? amber : .primary)
        Divider().frame(height: 31)
        metric(L("今日请求", "Requests"), String(s.requests), .primary)
      }
      Divider()
      HStack {
        Text(L("今日估算", "Today")).foregroundStyle(.secondary)
        Text(money(s.cost)).fontWeight(.semibold)
        Spacer()
        if s.reserved > 0 {
          Text(L("预留 ", "Held ") + money(s.reserved, precise: true)).foregroundStyle(amber)
        }
      }.monospacedDigit()
      if let cap = s.ceiling, let fraction = s.ratio {
        GeometryReader { g in
          ZStack(alignment: .leading) {
            Capsule().fill(.secondary.opacity(0.12))
            Capsule().fill(s.warning ? amber : ocean).frame(
              width: g.size.width * min(1, max(0, fraction)))
            Capsule().fill(s.warning ? .orange : mint).frame(
              width: g.size.width * min(1, max(0, s.cost / cap)))
          }
        }.frame(height: 5)
        HStack {
          Text(L("日上限 ", "Daily cap ") + money(cap) + " · UTC")
          Spacer()
          Text(
            s.warning
              ? L("预算提醒", "Budget alert")
              : L("含预留 ", "With holds ") + String(format: "%.1f%%", fraction * 100)
          )
          .foregroundStyle(s.warning ? amber : .secondary)
          Text(L("剩余 ", "Left ") + money(max(0, cap - s.cost - s.reserved)))
        }.font(.caption).foregroundStyle(.secondary)
      } else {
        Text(L("未读取到日上限 · UTC", "Daily cap unknown · UTC")).font(.caption).foregroundStyle(
          .secondary)
      }
    }.padding(.horizontal, 15).padding(.vertical, 13).background(
      card.opacity(0.85), in: RoundedRectangle(cornerRadius: 13)
    )
    .overlay(RoundedRectangle(cornerRadius: 13).stroke(.primary.opacity(0.06)))
    .padding(.horizontal, 14).padding(.top, 12)
  }
  private func metric(_ label: String, _ value: String, _ color: Color) -> some View {
    VStack(spacing: 3) {
      Text(value).font(.system(size: 21, weight: .semibold, design: .rounded)).monospacedDigit()
        .foregroundStyle(color)
      Text(label).font(.caption).foregroundStyle(.secondary)
    }.frame(maxWidth: .infinity)
  }
  private var home: some View {
    let jobs = m.visible
    return VStack(spacing: 0) {
      budget
      HStack(spacing: 6) {
        Image(systemName: "magnifyingglass").foregroundStyle(.secondary)
        TextField(L("搜索项目、模型、任务或工作流编号", "Search project, model, job or workflow"), text: $m.search)
          .textFieldStyle(.plain)
        if !m.search.isEmpty {
          tool("xmark.circle.fill", L("清空搜索", "Clear search")) { m.search = "" }
        }
      }.padding(.horizontal, 9).frame(height: 29).background(
        .primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 8)
      )
      .padding(.horizontal, 15).padding(.top, 11)
      HStack(spacing: 19) {
        ForEach(Monitor.Filter.allCases, id: \.self) { f in
          let count = f == .all ? m.listed.count : (f == .live ? s.running : m.flagged.count)
          Button {
            m.filter = f
          } label: {
            Text(f.label + " \(count)").fontWeight(m.filter == f ? .semibold : .regular)
              .foregroundStyle(m.filter == f ? ocean : .secondary).frame(height: 40)
              .overlay(alignment: .bottom) {
                if m.filter == f { Capsule().fill(ocean).frame(height: 2) }
              }
          }
        }
        Spacer()
        Button(L("清空历史", "Clear history")) { m.requestDeletion() }
          .foregroundStyle(.secondary).font(.callout)
          .disabled(m.history.isEmpty || m.issue != nil)
      }.padding(.horizontal, 18)
      Divider()
      if jobs.isEmpty {
        VStack(spacing: 10) {
          Image(systemName: "tray").font(.title).foregroundStyle(.secondary)
          Text(
            !m.search.isEmpty
              ? L("没有匹配的任务", "No matching jobs")
              : m.filter == .live
                ? L("当前没有运行中的任务", "No active jobs")
                : m.filter == .attention
                  ? L("暂无需要关注的任务", "No jobs need attention") : L("还没有任务记录", "No jobs yet")
          ).foregroundStyle(.secondary)
        }.frame(maxWidth: .infinity, maxHeight: .infinity)
      } else {
        ScrollView {
          LazyVStack(spacing: 0) {
            ForEach(jobs) { j in
              HStack(spacing: 0) {
                JobLine(job: j, now: m.time) { m.selection = j.id }
                if m.canDelete(j) {
                  tool(
                    "trash",
                    L(
                      "删除历史记录 \(j.project) · \(j.id.prefix(7))",
                      "Remove \(j.project) · \(j.id.prefix(7))")
                  ) {
                    m.requestDeletion(j)
                  }.padding(.trailing, 10)
                } else {
                  Image(systemName: "chevron.right").font(.caption2).foregroundStyle(.tertiary)
                    .frame(width: 26).padding(.trailing, 10)
                }
              }
              Divider().padding(.leading, 53)
            }
          }
        }.id(m.filter.rawValue + m.search).frame(maxHeight: .infinity)
      }
    }
  }
  private func pair(_ name: String, _ value: String, _ color: Color = .primary) -> some View {
    HStack(alignment: .firstTextBaseline) {
      Text(name).foregroundStyle(.secondary)
      Spacer()
      Text(value).foregroundStyle(color).monospacedDigit().multilineTextAlignment(.trailing)
        .textSelection(.enabled)
    }.padding(.vertical, 2)
  }
  @ViewBuilder private func detail(_ j: Job) -> some View {
    let style = glyph(j, m.time)
    ScrollView {
      VStack(alignment: .leading, spacing: 9) {
        HStack {
          Text(j.project).font(.system(size: 17, weight: .semibold)).textSelection(.enabled)
          Spacer()
          Text(j.status).fontWeight(.medium).foregroundStyle(style.1)
        }
        HStack {
          Text(j.id).font(.system(size: 11, design: .monospaced)).foregroundStyle(.secondary)
            .textSelection(.enabled)
          Spacer()
          Button(copied == j.id ? L("已复制", "Copied") : L("复制编号", "Copy ID")) {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(j.id, forType: .string)
            copied = j.id
          }.foregroundStyle(ocean)
        }
        if j.stale(m.time) {
          note(
            L(
              "超过 30 秒没有心跳。请在原对话确认执行进程，避免重复派单。",
              "No heartbeat for 30s. Check the original chat before starting another job."))
        }
        if j.waiting {
          note(
            L(
              "正在等待 GPT，请回原 Codex 对话处理。监控不会代为回复。",
              "Waiting for GPT. Return to the original chat to answer."))
        }
        if j.billing {
          note(
            L(
              "费用或模型回执待核对，暂缓集成。已读只取消该笔提醒，预留仍计入预算。",
              "Check model and billing before integrating. Marking as read keeps the reservation."))
          ForEach(j.reservations.filter(\.pending)) { r in
            HStack {
              Text(
                L(
                  "请求 #\(r.number) · 预留 \(money(r.amount, precise: true))",
                  "Request #\(r.number) · Held \(money(r.amount, precise: true))")
              ).monospacedDigit()
              Spacer()
              Button(r.isRead ? L("恢复提醒", "Restore alert") : L("标为已读", "Mark read")) {
                m.setRead(!r.isRead, for: r)
              }.foregroundStyle(ocean).disabled(m.issue != nil)
            }
          }
        }
        if j.issue {
          note(
            j.failure.isEmpty
              ? L("请在 Codex 核对任务和集成回执。", "Review job and integration receipts in Codex.")
              : j.failure)
        }
        Divider()
        pair(
          L("模型与轮次", "Model and rounds"),
          L(
            "\(j.model) · \(j.rounds) 轮 · \(j.edits) 次编辑",
            "\(j.model) · \(j.rounds) rounds · \(j.edits) edits"))
        pair(L("创建时间", "Created"), clock(j.created))
        if let start = j.startedAt, let elapsed = j.elapsed(m.time) {
          pair(L("开始时间", "Started"), startClock(start))
          pair(j.active ? L("已用时间", "Elapsed") : L("任务用时", "Duration"), duration(elapsed))
        } else {
          pair(L("开始时间", "Started"), L("无开始记录", "Unknown"))
        }
        if j.active, let left = j.remaining {
          pair(L("执行预算剩余", "Time left"), duration(Double(left)))
        }
        if !j.integration.isEmpty { pair(L("最近集成", "Last integration"), clock(j.integratedAt)) }
        if j.questions > 0 { pair(L("GPT 已答复", "GPT answers"), "\(j.answered) / \(j.questions)") }
        if !j.event.isEmpty { pair(L("最近事件", "Last event"), j.event + " · " + clock(j.eventAt)) }
        if !j.workflow.isEmpty {
          pair(L("工作流", "Workflow"), String(j.workflow.prefix(10)) + " · " + j.node)
        }
        if !j.checks.isEmpty {
          Divider()
          Text(L("编译、测试与最近集成", "Build, tests and integration")).font(.headline)
          ForEach(Array(j.checks.enumerated()), id: \.offset) { _, run in
            pair(run.label, run.result, run.code == 0 ? mint : run.rollback ? amber : .red)
          }
        }
        Divider()
        pair(
          L("估算用量", "Estimated usage"),
          L("\(j.requests) 次请求 · \(j.tokens) tokens", "\(j.requests) requests · \(j.tokens) tokens")
        )
        pair(L("回执标为已核验", "Verified receipts"), "\(j.verified) / \(j.requests)")
        pair(L("估算费用", "Estimate"), money(j.cost, precise: true))
        pair(
          L("尚在预留", "Reserved"), money(j.reserved, precise: true), j.reserved > 0 ? amber : .primary
        )
        if j.limit > 0 { pair(L("任务上限", "Job cap"), money(j.limit)) }
        if j.verified < j.requests {
          Text(
            L(
              "早期请求可能没有回执，未核验数不等于未结算数。",
              "Early requests may lack receipts. Unverified counts can include settled items.")
          ).font(.caption).foregroundStyle(.secondary)
        }
        if !j.events.isEmpty {
          Divider()
          Text(L("近期执行记录", "Recent activity")).font(.headline)
          ForEach(Array(j.events.enumerated()), id: \.offset) { _, event in
            pair(
              event.name,
              Date(timeIntervalSince1970: event.time).formatted(date: .omitted, time: .standard))
          }
        }
      }.padding(17)
    }.frame(maxHeight: .infinity)
  }
  private func note(_ message: String) -> some View {
    Text(message).font(.callout).lineSpacing(2).padding(9).frame(
      maxWidth: .infinity, alignment: .leading
    )
    .background(amber.opacity(0.13), in: RoundedRectangle(cornerRadius: 8))
  }
}

private struct JobLine: View {
  let job: Job, now: Double, action: () -> Void
  @State private var hover = false
  var body: some View {
    let j = job
    let style = glyph(j, now)
    let subtitle = j.active && !j.event.isEmpty ? j.event : String(j.id.prefix(7))
    return Button(action: action) {
      HStack(spacing: 10) {
        Image(systemName: style.0).font(.system(size: 17)).foregroundStyle(style.1).frame(width: 26)
        VStack(alignment: .leading, spacing: 4) {
          HStack {
            Text(j.project).fontWeight(.semibold).lineLimit(1).truncationMode(.middle)
            Spacer(minLength: 2)
            Text(j.stale(now) ? L("心跳超时", "Stale") : j.status).font(
              .system(size: 12, weight: .medium)
            )
            .foregroundStyle(style.1).fixedSize()
          }
          HStack {
            Text(
              L(
                "\(j.model) · \(subtitle) · \(j.rounds) 轮",
                "\(j.model) · \(subtitle) · \(j.rounds) rounds")
            ).lineLimit(1)
            Spacer(minLength: 2)
            Text(money(j.cost)).monospacedDigit().fixedSize()
          }.font(.system(size: 11)).foregroundStyle(.secondary)
          Text(timing(j, now: now)).font(.system(size: 12)).monospacedDigit()
            .lineLimit(1).minimumScaleFactor(0.85)
        }
      }.padding(.leading, 15).padding(.trailing, 9).frame(height: 73).contentShape(Rectangle())
        .background(
          hover ? ocean.opacity(0.09) : .clear)
    }.onHover { hover = $0 }
  }
}
