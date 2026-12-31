import SwiftUI
import UpgradeKit

struct UpgradeView: View {
  @ObservedObject var model: UpgradeModel

  var body: some View {
    VStack(alignment: .leading, spacing: 16) {
      HStack {
        VStack(alignment: .leading, spacing: 4) {
          Text(L("版本与升级", "Updates")).font(.title.bold())
          Text(
            Engine.packaged
              ? L("选择签名 DMG，验证失败自动回滚", "Choose a signed DMG · Automatic rollback")
              : L("使用本机项目源码，验证失败自动回滚", "Local source · Automatic rollback on failure")
          ).foregroundStyle(.secondary)
        }
        Spacer()
        Button(L("全部升级", "Update both")) { model.start(.all) }
          .buttonStyle(.borderedProminent).controlSize(.large).disabled(model.busy)
      }
      VStack(spacing: 12) {
        component(.mcp, model.versions.mcp, "server.rack", .blue)
        Divider()
        component(.monitor, model.versions.monitor, "menubar.rectangle", .indigo)
      }.padding(16).surface()
      if Engine.packaged { UpdateSource(model: model) }
      if model.launching {
        HStack {
          ProgressView().controlSize(.small)
          Text(L("正在启动本机升级…", "Starting update…"))
        }
        Spacer()
      } else if let report = model.report {
        status(report)
      } else {
        VStack(spacing: 12) {
          Image(systemName: "checkmark.shield").font(.system(size: 34)).foregroundStyle(.secondary)
          Text(L("准备就绪", "Ready")).font(.headline)
          Text(
            L(
              "选择组件后会先运行测试，再备份并升级。\n更新监控时菜单栏图标会短暂消失，进度保留在这里。",
              "Checks run before backup and installation.\nProgress stays here while the menu bar app restarts."
            )
          )
          .multilineTextAlignment(.center).foregroundStyle(.secondary).lineSpacing(3)
        }.frame(maxWidth: .infinity, maxHeight: .infinity)
      }
      Divider()
      HStack {
        VStack(alignment: .leading, spacing: 4) {
          Text(Engine.packaged ? L("正式安装包", "Signed package") : L("本机源码", "Source")).font(
            .caption.weight(.medium)
          ).foregroundStyle(.secondary)
          Text(Engine.packaged ? "Developer ID · arm64" : model.source).lineLimit(1).truncationMode(
            .middle
          ).font(.caption).help(model.source)
        }
        Spacer()
        Button(L("查看备份", "Backups")) {
          NSWorkspace.shared.open(Versions.data.appendingPathComponent("backups"))
        }
      }
    }.padding(22).frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
  }

  func component(_ scope: Component, _ version: String?, _ icon: String, _ color: Color)
    -> some View
  {
    HStack(spacing: 12) {
      Image(systemName: icon).font(.system(size: 18, weight: .medium))
        .foregroundStyle(color).frame(width: 38, height: 38)
        .background(color.opacity(0.10), in: RoundedRectangle(cornerRadius: 10))
      VStack(alignment: .leading, spacing: 3) {
        Text(scope.name).font(.headline)
        Text(version.map { L("已安装  v", "Installed  v") + $0 } ?? L("未检测到已安装版本", "Not installed"))
          .font(.callout.monospacedDigit()).foregroundStyle(.secondary)
      }
      Spacer()
      Button(scope == .mcp ? L("升级 MCP", "Update MCP") : L("升级监控", "Update app")) {
        model.start(scope)
      }
      .controlSize(.large).disabled(model.busy || version == nil)
    }
  }

  func status(_ report: UpgradeReport) -> some View {
    VStack(alignment: .leading, spacing: 10) {
      HStack {
        Text(report.busy ? L("升级进度", "Progress") : L("最近一次升级", "Last update")).font(.headline)
        Spacer()
        Text(Component(rawValue: report.component)?.name ?? "")
        Text(
          Date(timeIntervalSince1970: report.started),
          format: .dateTime.month().day().hour().minute()
        )
        .monospacedDigit()
      }.foregroundStyle(.secondary)
      HStack {
        if report.busy { ProgressView().controlSize(.small) }
        Text(report.summary).font(.system(size: 15, weight: .semibold))
          .foregroundStyle(report.state == "passed" ? Color.green : report.busy ? .primary : .red)
        Spacer()
        Text(
          "\(report.steps.filter { $0.state == "passed" }.count) / \(report.steps.count) \(L("步","steps"))"
        )
        .monospacedDigit()
        if report.busy {
          TimelineView(.periodic(from: .now, by: 1)) { time in
            let seconds = max(0, Int(time.date.timeIntervalSince1970 - report.started))
            Text(String(format: "%d:%02d", seconds / 60, seconds % 60)).monospacedDigit()
          }
        }
      }
      ProgressView(value: report.fraction).tint(
        report.state == "passed" ? Color.green : .accentColor)
      if let warning = report.warning {
        Label(
          L(warning, "Check the installation and Keychain settings."), systemImage: "info.circle"
        ).font(.callout).foregroundStyle(.secondary)
      }
      ForEach(report.rollbacks, id: \.title) { item in
        HStack {
          marker(item.state)
          Text(
            L(item.title, item.title.contains("MCP") ? "MCP" : "Monitor")
              + (item.state == "passed"
                ? L("已恢复", " restored")
                : item.state == "failed" ? L("恢复失败", " restore failed") : L("正在恢复", " restoring"))
          )
          .fontWeight(.medium)
        }
      }
      ScrollViewReader { proxy in
        ScrollView {
          VStack(alignment: .leading, spacing: 0) {
            ForEach(report.steps) { step in
              HStack(spacing: 9) {
                marker(step.state).frame(width: 16)
                Text(L(step.title, englishStep(step.key))).foregroundStyle(
                  step.state == "pending" ? .secondary : .primary)
                Spacer(minLength: 4)
                if !step.detail.isEmpty {
                  Text(L(step.detail, step.percent > 0 ? "\(step.percent)%" : "")).font(.caption)
                    .foregroundStyle(.secondary)
                    .multilineTextAlignment(.trailing)
                }
              }.padding(.vertical, 6).id(step.key)
            }
          }.padding(.horizontal, 12).padding(.vertical, 6)
        }.surface()
          .onChange(
            of: report.steps.first { $0.state == "running" || $0.state == "failed" }?.key,
            initial: true
          ) { _, key in
            if let key { proxy.scrollTo(key, anchor: .center) }
          }
      }
    }
  }

  @ViewBuilder func marker(_ state: String) -> some View {
    switch state {
    case "passed": Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
    case "failed": Image(systemName: "xmark.circle.fill").foregroundStyle(.red)
    case "running": Image(systemName: "circle.inset.filled").foregroundStyle(Color.accentColor)
    default: Image(systemName: "circle").foregroundStyle(.tertiary)
    }
  }
}

extension View {
  func surface() -> some View {
    background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: 12))
      .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(Color.primary.opacity(0.09)))
  }
}
