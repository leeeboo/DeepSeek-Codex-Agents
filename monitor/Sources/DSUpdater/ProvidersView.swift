import APIHealth
import SwiftUI
import UpgradeKit

private enum Editor: String, Identifiable {
  case add, settings, key, rates, grants
  var id: String { rawValue }
}

struct ProvidersView: View {
  @ObservedObject var model: UpgradeModel
  @State private var selection = ""
  @State private var editor: Editor?
  @State private var draft = APIProfile()
  @State private var ratesID = ""
  @State private var ids: [String] = []
  @State private var note = ""
  @State private var problem = false
  @State private var removing = false
  @State private var activating = false
  private var items: [APIProfile] { model.providers?.registry.profiles ?? [] }
  private var current: String { model.providers?.registry.active ?? "" }
  private var selected: APIProfile? { items.first { $0.id == selection } }
  private var available: [String: String] { model.providers?.available ?? [:] }
  private func show(_ text: String, failed: Bool = false) {
    note = text
    problem = failed
  }

  private func request(_ action: String, _ p: APIProfile? = nil) {
    guard !model.checking else { return }
    var data: [String: Any] = [
      "action": action, "revision": model.providers?.revision ?? "", "id": p?.id ?? "",
      "confirm": true,
    ]
    if action == "save_provider", let p {
      guard let encoded = try? JSONEncoder().encode(p),
        let obj = try? JSONSerialization.jsonObject(with: encoded)
      else { return }
      data["profile"] = obj
    }
    guard let bytes = try? JSONSerialization.data(withJSONObject: data) else { return }
    model.checking = true
    Task {
      defer { model.checking = false }
      do {
        let result = try await Task.detached { try Engine.request(bytes) }.value
        let state = try JSONDecoder().decode(ProviderState.self, from: result)
        model.providers = state
        let target =
          action == "delete_provider" ? state.registry.active : (p?.id ?? state.registry.active)
        if selection != target { ids = [] }
        selection = target
        if action == "delete_provider", let p {
          do { if !p.keyless { try MonitorKey.remove(for: p) } } catch {
            show(
              L(
                "配置已删除，钥匙串清理失败，请在钥匙串访问中检查。",
                "Profile removed. Check Keychain Access for the remaining key."), failed: true)
            return
          }
        }
        show(
          action == "providers" ? "" : L("已保存 · MCP 下一批任务生效", "Saved · Applies to the next batch"))
      } catch {
        show(
          L(
            "未能应用设置。请检查 MCP 安装、任务是否空闲、地址和名称，再刷新重试。",
            "Check MCP installation, idle status, URL and name, then refresh."), failed: true)
      }
    }
  }

  private func fetch(_ p: APIProfile) {
    model.checking = true
    ids = []
    show(L("正在获取模型…", "Fetching models…"))
    Task {
      let (report, models) = await Probe.discover(p)
      ids = models
      model.checking = false
      show(
        report.outcome == .available
          ? L(
            "连接成功 · \(ids.count) 个模型，点击「配置模型」定价。",
            "Connected · \(ids.count) models. Configure pricing below.") : report.text,
        failed: report.outcome != .available)
    }
  }

  private func edit(_ kind: Editor, _ p: APIProfile, _ id: String = "") {
    draft = p
    draft.grants = draft.grants.filter { available[$0.key] == $0.value }
    ratesID = id
    editor = kind
  }

  var body: some View {
    ScrollView {
      VStack(alignment: .leading, spacing: 16) {
        HStack {
          Text(L("服务商与模型", "Providers & models")).font(.title2.bold())
          Spacer()
          if model.checking { ProgressView().controlSize(.small) }
          Button {
            request("providers")
          } label: {
            Image(systemName: "arrow.clockwise")
          }.help(L("刷新", "Refresh"))
          Button {
            edit(.add, APIProfile())
          } label: {
            Label(L("新增服务商", "Add provider"), systemImage: "plus")
          }.disabled(model.providers == nil)
        }
        if !note.isEmpty {
          Text(note).font(.callout).foregroundStyle(problem ? Color.orange : Color.secondary)
        }
        if let p = selected {
          overview(p)
          rates(p)
          if !p.official {
            HStack {
              Label(L("允许发送的项目", "Approved projects"), systemImage: "lock.shield")
              Spacer()
              Text("\(p.grants.filter{available[$0.key]==$0.value}.count)").foregroundStyle(
                .secondary)
              Button(L("管理授权", "Manage access")) { edit(.grants, p) }
            }.padding(14).surface()
          }
          Text(
            L(
              "切换只影响新任务，不会发起委派。项目、权限和总预算限制仍然生效。价格按服务商返回的用量估算。",
              "Switching never delegates a task. Project permissions and shared limits still apply. Costs use reported usage."
            )
          ).font(.callout).foregroundStyle(.secondary)
        } else if !model.checking {
          Text(L("请先安装 MCP 服务。", "Install MCP first."))
        }
      }.padding(20).disabled(model.busy)
    }
    .task { request("providers") }
    .sheet(item: $editor) { kind in
      switch kind {
      case .key:
        KeyEditor(profile: draft) { text in
          ids = []
          show(text)
        }
      case .add, .settings:
        ServiceForm(profile: draft, adding: kind == .add) { request("save_provider", $0) }
      case .rates: PriceForm(profile: draft, id: ratesID, ids: ids) { request("save_provider", $0) }
      case .grants:
        ServiceGrants(profile: draft, available: available, projects: model.install?.projects ?? [])
        { request("save_provider", $0) }
      }
    }
    .alert(L("切换服务商？", "Switch provider?"), isPresented: $activating) {
      Button(L("切换", "Switch")) { request("activate_provider", draft) }
      Button(L("取消", "Cancel"), role: .cancel) {}
    } message: {
      Text(
        "\(draft.name) · \(draft.model)\n\(draft.base)\n"
          + L("新委派的任务仅可发送已授权的项目内容。", "Only approved projects can be sent on new delegations."))
    }
    .alert(L("删除服务商和对应密钥？", "Delete provider and its key?"), isPresented: $removing) {
      Button(L("删除", "Delete"), role: .destructive) { request("delete_provider", draft) }
      Button(L("取消", "Cancel"), role: .cancel) {}
    } message: {
      Text(draft.name + " · " + draft.base)
    }
  }

  private func overview(_ p: APIProfile) -> some View {
    VStack(alignment: .leading, spacing: 12) {
      HStack {
        Picker("", selection: $selection) {
          ForEach(items) { row in
            Text(row.name + (row.id == current ? L(" · 使用中", " · Active") : "")).tag(row.id)
          }
        }.labelsHidden().frame(maxWidth: 260).onChange(of: selection) { _, _ in
          ids = []
          show("")
        }
        Spacer()
        if p.id == current {
          Label(L("使用中", "Active"), systemImage: "checkmark.circle.fill").foregroundStyle(.green)
        } else {
          Button(L("设为当前", "Activate")) {
            draft = p
            activating = true
          }.buttonStyle(.borderedProminent).disabled(p.model.isEmpty)
        }
      }
      Text(p.base).font(.system(.callout, design: .monospaced)).textSelection(.enabled)
      HStack {
        if !p.keyless {
          Button(L("管理密钥", "Manage key")) { edit(.key, p) }
        } else {
          Label(L("本机免密", "Local · no key"), systemImage: "desktopcomputer")
        }
        Button(L("获取模型", "Fetch models")) { fetch(p) }.help(
          L("请求此地址下的 /models，不调用生成接口。", "Only requests /models at this address."))
        Spacer()
        if !p.official {
          Button(L("编辑", "Edit")) { edit(.settings, p) }
          Button(role: .destructive) {
            draft = p
            removing = true
          } label: {
            Image(systemName: "trash")
          }.disabled(p.id == current).help(L("先切换至其他服务商再删除", "Switch away before deleting"))
        }
      }
    }.padding(15).surface()
  }

  private func rates(_ p: APIProfile) -> some View {
    VStack(alignment: .leading, spacing: 10) {
      HStack {
        Text(L("计费与默认模型", "Pricing & default model")).font(.headline)
        Spacer()
        Button(L("配置模型", "Add model")) { edit(.rates, p) }
      }
      Text(
        L("每百万 Token 人民币 · 缓存命中 / 普通输入 / 输出", "CNY per million tokens · Cached / Input / Output")
      ).font(.caption).foregroundStyle(.secondary)
      if p.prices.isEmpty {
        Text(
          L("先获取模型或手动填写模型 ID 和价格，再切换。", "Fetch or enter a model and its rates before switching.")
        ).foregroundStyle(.secondary)
      }
      ForEach(p.prices.keys.sorted(), id: \.self) { id in
        Divider()
        HStack {
          VStack(alignment: .leading, spacing: 3) {
            Text(id).font(.body.weight(.medium)).textSelection(.enabled)
            Text(p.prices[id, default: []].map { String($0) }.joined(separator: "  /  ")).font(
              .caption.monospacedDigit()
            ).foregroundStyle(.secondary)
          }
          Spacer()
          if p.model == id {
            Text(L("默认", "Default")).foregroundStyle(.tint)
          } else {
            Button(L("设为默认", "Make default")) {
              var updated = p
              updated.model = id
              request("save_provider", updated)
            }
          }
          Button(L("定价", "Rates")) { edit(.rates, p, id) }
        }
      }
    }.padding(15).surface()
  }
}

private struct ServiceForm: View {
  @Environment(\.dismiss) var dismiss
  @State var profile: APIProfile
  let adding: Bool
  let save: (APIProfile) -> Void
  var body: some View {
    VStack(alignment: .leading, spacing: 14) {
      Text(adding ? L("新增服务商", "Add provider") : L("编辑服务商", "Edit provider")).font(.title2.bold())
      if adding {
        HStack {
          Button("OpenAI") {
            profile.name = "OpenAI"
            profile.base = "https://api.openai.com/v1"
            profile.keyless = false
          }
          Button("Ollama") {
            profile.name = "Ollama"
            profile.base = "http://127.0.0.1:11434/v1"
            profile.keyless = true
          }
          Button("LM Studio") {
            profile.name = "LM Studio"
            profile.base = "http://127.0.0.1:1234/v1"
            profile.keyless = true
          }
        }
      }
      TextField(L("名称", "Name"), text: $profile.name)
      TextField("API Base URL  ·  https://example.com/v1", text: $profile.base).disabled(!adding)
      Text(
        L(
          "填写基础地址，保留 /v1 等前缀。远程仅支持 HTTPS。更换地址请新建服务商，以隔离密钥与项目授权。",
          "Include any /v1 prefix. Use HTTPS remotely. Create a new profile to change destination without moving keys or grants."
        )
      ).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
      if profile.local {
        Toggle(L("本机无需密钥", "Local server needs no key"), isOn: $profile.keyless).disabled(!adding)
      }
      Toggle(
        L("手动指定模型，任务跳过 /models 预检", "Manual model IDs · skip /models on dispatch"),
        isOn: $profile.manual)
      HStack {
        Spacer()
        Button(L("取消", "Cancel")) { dismiss() }.keyboardShortcut(.cancelAction)
        Button(L("保存", "Save")) {
          if !profile.local { profile.keyless = false }
          save(profile)
          dismiss()
        }.keyboardShortcut(.defaultAction).disabled(profile.name.isEmpty || profile.base.isEmpty)
      }
    }.padding(24).frame(width: 460).textFieldStyle(.roundedBorder)
  }
}

private struct PriceForm: View {
  @Environment(\.dismiss) var dismiss
  let profile: APIProfile
  let id: String
  let ids: [String]
  let save: (APIProfile) -> Void
  @State private var name = ""
  @State private var cached = ""
  @State private var input = ""
  @State private var output = ""
  @State private var aliases = ""
  @State private var primary = false
  @State private var deleting = false
  private var values: [Double]? {
    let rates = [cached, input, output].compactMap { Double($0) }
    guard rates.count == 3, rates.allSatisfy({ $0.isFinite && $0 >= 0 && $0 <= 1e9 }),
      profile.local || rates.contains(where: { $0 > 0 })
    else { return nil }
    return rates
  }
  var body: some View {
    VStack(alignment: .leading, spacing: 14) {
      Text(L("模型与价格", "Model pricing")).font(.title2.bold())
      if id.isEmpty && !ids.isEmpty {
        Picker(L("可用模型", "Available models"), selection: $name) {
          Text(L("手动填写", "Manual entry")).tag("")
          ForEach(ids.filter { profile.prices[$0] == nil }, id: \.self) { Text($0).tag($0) }
        }
      }
      TextField(L("模型 ID", "Model ID"), text: $name).disabled(!id.isEmpty)
      Text(
        L(
          "人民币 / 百万 Token。无缓存优惠时，命中价填普通输入价。本机免费模型可全部填 0。",
          "CNY per million tokens. Use the input rate if there is no cache discount. Free local models can use zero."
        )
      ).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
      Grid(alignment: .leading, verticalSpacing: 9) {
        GridRow {
          Text(L("缓存命中", "Cached"))
          TextField("0", text: $cached)
        }
        GridRow {
          Text(L("普通输入", "Input"))
          TextField("0", text: $input)
        }
        GridRow {
          Text(L("输出", "Output"))
          TextField("0", text: $output)
        }
      }
      TextField(
        L("可选 · 响应中的确切模型 ID，多个用逗号分隔", "Optional exact returned model IDs, comma-separated"),
        text: $aliases)
      Text(
        L(
          "仅添加已核实的版本别名。其他返回名称将暂停结算。",
          "Only add verified aliases. Other model names hold settlement.")
      ).font(.caption).foregroundStyle(.secondary)
      Toggle(L("设为默认模型", "Use as default"), isOn: $primary).disabled(
        profile.model.isEmpty || profile.model == name && !id.isEmpty)
      HStack {
        if !id.isEmpty && profile.model != id {
          Button(L("移除模型", "Remove model"), role: .destructive) { deleting = true }
        }
        Spacer()
        Button(L("取消", "Cancel")) { dismiss() }.keyboardShortcut(.cancelAction)
        Button(L("保存", "Save")) {
          guard let values else { return }
          var p = profile
          p.prices[name] = values
          p.aliases = p.aliases.filter { $0.value != name }
          for alias in aliases.split(separator: ",") {
            p.aliases[alias.trimmingCharacters(in: .whitespaces)] = name
          }
          if primary || profile.model.isEmpty { p.model = name }
          save(p)
          dismiss()
        }.keyboardShortcut(.defaultAction).disabled(
          values == nil || name.isEmpty || (id.isEmpty && profile.prices[name] != nil))
      }
    }.padding(24).frame(width: 450).textFieldStyle(.roundedBorder)
      .onAppear {
        name = id.isEmpty ? ids.first(where: { profile.prices[$0] == nil }) ?? "" : id
        aliases = profile.aliases.filter { $0.value == id }.keys.sorted().joined(separator: ", ")
        primary = profile.model.isEmpty || profile.model == name
        if let rates = profile.prices[id] ?? (profile.local ? [0, 0, 0] : nil) {
          cached = String(rates[0])
          input = String(rates[1])
          output = String(rates[2])
        }
      }
      .alert(L("移除模型？", "Remove model?"), isPresented: $deleting) {
        Button(L("移除", "Remove"), role: .destructive) {
          var p = profile
          p.prices.removeValue(forKey: id)
          p.aliases = p.aliases.filter { $0.value != id }
          save(p)
          dismiss()
        }
        Button(L("取消", "Cancel"), role: .cancel) {}
      }
  }
}

private struct ServiceGrants: View {
  @Environment(\.dismiss) var dismiss
  @State var profile: APIProfile
  let available: [String: String]
  let projects: [Grant]
  let save: (APIProfile) -> Void
  var body: some View {
    VStack(alignment: .leading, spacing: 12) {
      Text(L("允许发送给 ", "Allow sharing with ") + profile.name).font(.title2.bold())
      Text(profile.base).font(.caption.monospaced())
      Text(
        L(
          "仅限勾选项目已登记的文件和必要诊断，仍须在 Codex 中明确委派。重新登记后需重新授权。",
          "Only registered files and necessary diagnostics. Explicit delegation is still required. Re-registration invalidates access."
        )
      ).fixedSize(horizontal: false, vertical: true)
      ScrollView {
        VStack(alignment: .leading, spacing: 10) {
          ForEach(available.keys.sorted(), id: \.self) { id in
            Toggle(
              isOn: Binding(
                get: { profile.grants[id] != nil },
                set: { profile.grants[id] = $0 ? available[id] : nil })
            ) {
              VStack(alignment: .leading) {
                Text(id)
                if let grant = projects.first(where: { $0.id == id }) {
                  Text(grant.path + " · " + grant.allowed_paths.joined(separator: ", ")).font(
                    .caption
                  ).foregroundStyle(.secondary)
                }
              }
            }
          }
        }.frame(maxWidth: .infinity, alignment: .leading)
      }.frame(height: 240)
      HStack {
        Spacer()
        Button(L("取消", "Cancel")) { dismiss() }.keyboardShortcut(.cancelAction)
        Button(L("确认授权范围", "Confirm access")) {
          save(profile)
          dismiss()
        }.buttonStyle(.borderedProminent)
      }
    }.padding(24).frame(width: 480)
  }
}
