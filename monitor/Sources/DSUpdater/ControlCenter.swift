import SwiftUI
import UpgradeKit

struct ControlCenter: View {
  @ObservedObject var model: UpgradeModel
  @AppStorage(Preferences.language, store: Preferences.shared) var language = "system"
  @State private var page = 0
  var body: some View {
    VStack(spacing: 0) {
      HStack(spacing: 14) {
        Picker("", selection: $page) {
          Text(L("开始", "Setup")).tag(0)
          Text(L("服务商", "Providers")).tag(3)
          Text(L("项目与权限", "Permissions")).tag(1)
          Text(L("版本与升级", "Updates")).tag(2)
        }.labelsHidden().pickerStyle(.segmented).disabled(
          Engine.packaged && !Engine.installedLocation)
        Picker("Language", selection: $language) {
          Text(L("跟随系统", "System")).tag("system")
          Text("简体中文").tag("zh")
          Text("English").tag("en")
        }.labelsHidden().frame(width: 112)
      }.padding(18)
      Divider()
      if model.working || model.notice != nil || model.error != nil {
        HStack {
          if model.working {
            ProgressView().controlSize(.small)
            Text(L("正在处理…", "Working…"))
          } else if let error = model.error {
            Label(error, systemImage: "exclamationmark.triangle").foregroundStyle(.orange)
          } else if let notice = model.notice {
            Label(notice, systemImage: "checkmark.circle").foregroundStyle(.green)
          }
          Spacer()
          if !model.working {
            Button {
              model.notice = nil
              model.error = nil
            } label: {
              Image(systemName: "xmark")
            }.buttonStyle(.plain)
          }
        }.font(.callout).padding(.horizontal, 20).padding(.top, 10)
      }
      Group {
        switch page {
        case 0: Setup(model: model, page: $page)
        case 1: Permissions(model: model)
        case 3: ProvidersView(model: model)
        default: UpgradeView(model: model)
        }
      }.id(language)
    }
    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
    .onChange(of: language) { _, _ in
      model.error = nil
      model.notice = nil
      NSApp.windows.first?.title = L("DS 控制中心", "DS Control Center")
    }
  }
}

private struct Setup: View {
  @ObservedObject var model: UpgradeModel
  @Binding var page: Int
  @State var uninstall = false
  var ready: Bool { model.install?.registered == true }
  var body: some View {
    ScrollView {
      VStack(alignment: .leading, spacing: 18) {
        HStack(spacing: 14) {
          Image(nsImage: NSApp.applicationIconImage).resizable().frame(width: 60, height: 60)
          VStack(alignment: .leading, spacing: 4) {
            Text(L("DS 控制中心", "DS Control Center")).font(.title.bold())
            Text(L("GPT 主控 · 明确委派 · 默认 L1", "GPT supervises · Explicit delegation · L1 by default"))
              .foregroundStyle(.secondary)
          }
        }
        VStack(alignment: .leading, spacing: 12) {
          Label(L("1   安装 Codex 服务", "1   Set up Codex"), systemImage: "server.rack").font(
            .headline)
          Text(
            L(
              "保留 Codex 登录和主模型。备份后仅合并 MCP、Skill 和委派规则。安装完成后新开对话。",
              "Keeps your Codex sign-in and model. Backs up and merges MCP, skill and delegation rules. Open a new chat after installation."
            )
          ).foregroundStyle(.secondary)
          if Engine.packaged && !Engine.installedLocation {
            Label(
              L(
                "先把 DS 监控拖入「应用程序」，退出并从那里重新打开。",
                "Drag DS 监控 to Applications, quit and open it from there."), systemImage: "folder"
            ).foregroundStyle(.orange)
          } else if model.install?.git == false {
            Button(L("安装 Apple 命令行工具（含 Git）", "Install Apple command line tools for Git")) {
              let p = Process()
              p.executableURL = URL(fileURLWithPath: "/usr/bin/xcode-select")
              p.arguments = ["--install"]
              try? p.run()
            }
          } else {
            HStack {
              if ready {
                Label("MCP  v" + (model.versions.mcp ?? "—"), systemImage: "checkmark.circle.fill")
                  .foregroundStyle(.green)
                Spacer()
                Button(L("卸载服务", "Uninstall MCP"), role: .destructive) { uninstall = true }
              } else {
                Button(L("安装 MCP 服务", "Install MCP")) { model.operate(["action": "install"]) }
                  .buttonStyle(.borderedProminent).disabled(model.install == nil)
                Spacer()
              }
              Button(L("离线演示", "Offline demo")) { model.operate(["action": "demo"]) }
              Button {
                model.operate(["action": "status"])
              } label: {
                Image(systemName: "arrow.clockwise")
              }
            }
          }
        }.frame(maxWidth: .infinity, alignment: .leading).padding(16).surface()
        Text(L("2   配置凭据", "2   Credentials")).font(.headline)
        HStack {
          Label(
            model.providers?.registry.profiles.first(where: {
              $0.id == model.providers?.registry.active
            })?.name ?? L("服务商与模型", "Providers & models"), systemImage: "lock.shield")
          Spacer()
          Button(L("管理服务商与密钥", "Manage providers & keys")) { page = 3 }
        }.padding(16).surface().disabled(Engine.packaged && !Engine.installedLocation)
        VStack(alignment: .leading, spacing: 10) {
          Label(
            L("3   选择允许外发的文件", "3   Choose what can be shared"), systemImage: "folder.badge.plus"
          ).font(.headline)
          Text(
            L(
              "仅在 Codex 中明确委派 DS 后才会调用模型。登记项目不会自动委派。按所选服务商计费。",
              "Registration never starts a task. Explicitly delegate to DS in Codex to use the selected provider."
            )
          ).foregroundStyle(.secondary)
          Button(L("管理项目与权限", "Manage permissions")) { page = 1 }.disabled(
            !ready || (Engine.packaged && !Engine.installedLocation))
        }.frame(maxWidth: .infinity, alignment: .leading).padding(16).surface()
      }.padding(22).disabled(model.busy)
    }
    .alert(L("移除 Codex 中的服务？", "Remove the MCP registration?"), isPresented: $uninstall) {
      Button(L("取消", "Cancel"), role: .cancel) {}
      Button(L("卸载", "Uninstall"), role: .destructive) { model.operate(["action": "uninstall"]) }
    } message: {
      Text(
        L(
          "移除托管配置、规则与 Skill。保留运行时、密钥、项目授权和历史记录。",
          "Removes managed config, rules and skill. Keeps the runtime, credentials, grants and ledger."
        ))
    }
  }
}

struct UpdateSource: View {
  @ObservedObject var model: UpgradeModel
  @AppStorage("repo", store: Preferences.shared) var repo = ""
  @AppStorage("automatic", store: Preferences.shared) var auto = false
  @AppStorage("lastResult", store: Preferences.shared) var result = ""
  @AppStorage("lastAttempt", store: Preferences.shared) var last = 0.0
  var body: some View {
    VStack(alignment: .leading, spacing: 8) {
      HStack {
        TextField("GitHub Releases · owner/repo", text: $repo).textFieldStyle(.roundedBorder)
          .onChange(of: repo) { _, _ in
            auto = false
            last = 0
            result = ""
          }
        Button(L("检查并更新", "Check & install")) {
          model.operate([
            "action": "update", "scope": model.install?.registered == true ? "all" : "monitor",
            "repo": repo, "automatic": true,
          ])
        }.disabled(!Engine.validRepo(repo))
      }
      Toggle(L("每天自动检查并安装新版本", "Automatically check and install daily"), isOn: $auto).disabled(
        !Engine.validRepo(repo))
      Text(
        L(
          "可选。仅接收同一开发者签名且已公证的版本。上方按钮可从本地 DMG 安装。",
          "Optional. Only notarized builds from the same signer. Buttons above use a local DMG.")
      ).font(.caption).foregroundStyle(.secondary)
      if last > 0 {
        Text(
          L("上次检查", "Last check") + " · " + Date(timeIntervalSince1970: last).formatted() + " · "
            + L(["failed": "失败", "current": "已最新", "updated": "已升级"][result] ?? "查看记录", result)
        ).font(.caption)
      }
    }.padding(12).surface().disabled(model.busy)
  }
}
