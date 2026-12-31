import SwiftUI
import UpgradeKit

struct Permissions: View {
  @ObservedObject var model: UpgradeModel
  @State private var adding = false
  @State private var removing: Grant?
  @State private var policy: String?
  var body: some View {
    VStack(alignment: .leading, spacing: 14) {
      Text(L("委派保护", "Delegation safeguards")).font(.title2.bold())
      Picker(
        "", selection: Binding(get: { model.install?.policy ?? "standard" }, set: { policy = $0 })
      ) {
        Text(L("标准", "Standard")).tag("standard")
        Text(L("严格确认", "Confirm each batch")).tag("strict")
        Text(L("只读", "Read only")).tag("read-only")
      }.labelsHidden().pickerStyle(.segmented)
      Text(
        L(
          "所有模式都要求明确委派。严格模式逐批确认启动和恢复。只读模式还禁止写入、编译、测试与集成。",
          "All modes require explicit delegation. Strict mode also confirms every batch and resume. Read only blocks writing, building, testing and integration."
        )
      ).font(.callout).foregroundStyle(.secondary)
      HStack {
        Text(L("已授权项目", "Project grants")).font(.headline)
        Spacer()
        Button {
          model.operate(["action": "status"])
        } label: {
          Image(systemName: "arrow.clockwise")
        }
        Button(L("添加项目", "Add project"), systemImage: "plus") { adding = true }.buttonStyle(
          .borderedProminent
        ).disabled(model.install?.registered != true)
      }
      if let grants = model.install?.projects, !grants.isEmpty {
        ScrollView {
          LazyVStack(alignment: .leading, spacing: 12) {
            ForEach(grants) { g in
              VStack(alignment: .leading, spacing: 7) {
                HStack {
                  Text(g.id).fontWeight(.semibold)
                  Spacer()
                  Text(g.validator).font(.caption.monospaced())
                  Button(L("撤销", "Revoke"), role: .destructive) { removing = g }.buttonStyle(.link)
                }
                Text(g.path).font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
                Text(
                  [
                    g.allow_write ? L("读写", "Read/write") : L("只读", "Read only"),
                    g.allow_build ? L("编译", "Build") : "", g.allow_tests ? L("测试", "Test") : "",
                    g.apple?.platform ?? "", g.apple?.scheme ?? "",
                  ].filter { !$0.isEmpty }.joined(separator: " · ")
                ).foregroundStyle(.blue)
                Text(L("可外发  ", "Shareable  ") + g.allowed_paths.joined(separator: ", ")).font(
                  .callout
                ).textSelection(.enabled)
                if !g.build_only.isEmpty {
                  Text(L("仅本机  ", "Local only  ") + g.build_only.joined(separator: ", ")).font(
                    .caption)
                }
                if let scenario = g.scenario {
                  Text(L("固定场景  ", "Pinned scenario  ") + scenario).font(.caption)
                }
              }.padding(14).surface()
            }
          }
        }
      } else {
        ContentUnavailableView(
          L("尚未授权项目", "No project grants"), systemImage: "folder.badge.gearshape")
      }
    }.padding(22).disabled(model.busy || model.install == nil)
      .sheet(isPresented: $adding) { GrantForm(model: model) }
      .alert(
        L("撤销项目授权？", "Revoke project access?"),
        isPresented: Binding(get: { removing != nil }, set: { if !$0 { removing = nil } }),
        presenting: removing
      ) { g in
        Button(L("撤销", "Revoke"), role: .destructive) {
          model.operate(["action": "revoke", "id": g.id])
        }
        Button(L("取消", "Cancel"), role: .cancel) {}
      } message: { g in
        Text(
          g.id + " · "
            + L(
              "保留历史与工作区。修改范围需撤销后重新授权。",
              "History and worktrees stay intact. Re-register to change scope."))
      }
      .alert(
        L("更改委派保护？", "Change delegation safeguards?"),
        isPresented: Binding(get: { policy != nil }, set: { if !$0 { policy = nil } }),
        presenting: policy
      ) { p in
        Button(L("确认", "Confirm")) { model.operate(["action": "policy", "mode": p]) }
        Button(L("取消", "Cancel"), role: .cancel) {}
      } message: { p in
        Text(
          p + " · "
            + L(
              "仅影响新任务和恢复。不会扩大项目授权。", "Applies to new jobs and resumes. Does not expand any grant."))
      }
  }
}

private struct GrantForm: View {
  @ObservedObject var model: UpgradeModel
  @Environment(\.dismiss) var dismiss
  @State var path = ""
  @State var id = ""
  @State var paths = ""
  @State var entry = ""
  @State var scheme = ""
  @State var bundle = ""
  @State var platform = "macos"
  @State var write = false
  @State var tests = false
  @State var build = false
  @State var consent = false
  @State var apple = false
  var scope: [String] {
    paths.components(separatedBy: .newlines).map { $0.trimmingCharacters(in: .whitespaces) }.filter
    { !$0.isEmpty }
  }
  var body: some View {
    VStack(alignment: .leading, spacing: 14) {
      Text(L("授权新项目 · L1", "New L1 project grant")).font(.title2.bold())
      HStack {
        Button(L("选择 Git 根目录", "Select Git root")) {
          let panel = NSOpenPanel()
          panel.canChooseFiles = false
          panel.canChooseDirectories = true
          if panel.runModal() == .OK, let url = panel.url {
            path = url.path
            id = url.lastPathComponent
            paths = ""
            consent = false
          }
        }
        Text(path).font(.caption).lineLimit(2)
      }
      TextField(
        L("项目编号（英文、数字、短横线或下划线）", "Project ID · letters, numbers, hyphens or underscores"), text: $id
      )
      Text(L("允许外发的文件或目录，每行一个相对路径", "Shareable paths relative to the root, one per line")).font(
        .headline)
      TextEditor(text: $paths).font(.body.monospaced()).frame(height: 70).border(.quaternary)
      HStack {
        Toggle(L("独立工作区写入", "Worktree edits"), isOn: $write)
        Toggle(L("运行测试", "Run tests"), isOn: $tests)
        Toggle("Swift / Xcode", isOn: $apple)
      }
      if apple {
        TextField("Package.swift / App.xcodeproj / App.xcworkspace", text: $entry)
        HStack {
          Picker("", selection: $platform) {
            Text("macOS").tag("macos")
            Text("iOS Simulator").tag("ios-simulator")
          }.labelsHidden()
          Toggle(L("允许编译（必选）", "Allow build (required)"), isOn: $build)
        }
        if !entry.hasSuffix("Package.swift") {
          HStack {
            TextField("Scheme", text: $scheme)
            TextField("Tests.xctest", text: $bundle)
          }
        }
      }
      Text(
        L(
          "默认只读。测试可能产生诊断。L2/L3、复杂多 Scheme 和固定场景仅可按专用流程单独登记。",
          "Read only by default. Tests can produce diagnostics. L2/L3, multiple schemes and pinned scenarios require separate registration."
        )
      ).font(.caption).foregroundStyle(.secondary)
      Toggle(
        L(
          "我允许将上述范围的代码和必要诊断发送给 DeepSeek",
          "I allow sending code in this scope and necessary diagnostics to DeepSeek"),
        isOn: $consent)
      HStack {
        Spacer()
        Button(L("取消", "Cancel")) { dismiss() }
        Button(L("确认登记", "Register")) {
          let swift = entry.hasSuffix("Package.swift")
          model.operate([
            "action": "register", "id": id, "path": path, "paths": scope, "write": write,
            "tests": tests, "build": apple && build, "apple": apple ? entry : "",
            "scheme": swift ? "" : scheme, "bundle": swift ? "" : bundle, "platform": platform,
            "consent": consent,
          ])
          dismiss()
        }.buttonStyle(.borderedProminent).disabled(
          !consent || path.isEmpty || scope.isEmpty || id.isEmpty
            || (apple
              && (!build || entry.isEmpty
                || (entry.hasSuffix("Package.swift") ? platform != "macos" : scheme.isEmpty)))
        )
      }
    }.padding(24).frame(width: 510).textFieldStyle(.roundedBorder)
      .onChange(of: [
        path, id, paths, entry, scheme, bundle, platform, String(write), String(tests),
        String(build), String(apple),
      ]) { _, _ in consent = false }
  }
}
