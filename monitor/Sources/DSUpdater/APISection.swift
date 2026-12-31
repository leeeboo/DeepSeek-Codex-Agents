import APIHealth
import SwiftUI
import UpgradeKit

// Cache only typed, non-secret results. No request, response, token, model ID, or raw error.
enum HealthHistory {
  private static let key = "lastModelListProbe"
  static func read() -> HealthReport? {
    guard let data = UserDefaults.standard.data(forKey: key) else { return nil }
    return try? JSONDecoder().decode(HealthReport.self, from: data)
  }
  static func write(_ report: HealthReport) {
    UserDefaults.standard.set(try? JSONEncoder().encode(report), forKey: key)
  }
  static func clear() {
    UserDefaults.standard.removeObject(forKey: key)
  }
}

struct APISection: View {
  @ObservedObject var model: UpgradeModel
  @State private var editing = false
  @State private var message: String?

  var body: some View {
    VStack(alignment: .leading, spacing: 7) {
      HStack {
        Label("DeepSeek API", systemImage: "lock.shield").font(.headline)
        Text(L("与 MCP 共享", "Shared with MCP")).font(.caption).foregroundStyle(.secondary)
        Spacer()
        Button(L("管理密钥", "Manage key")) { editing = true }.buttonStyle(.link)
        Button(L("验证 API", "Verify API")) {
          message = nil
          model.checkAPI()
        }
        .help(
          L(
            "使用共享钥匙串凭据，仅向 api.deepseek.com 请求模型列表。",
            "Fetch the model list from api.deepseek.com using the shared key."))
      }.disabled(model.busy)
      if model.checking {
        HStack {
          ProgressView().controlSize(.small)
          Text(L("正在验证官方模型列表接口…", "Checking the model list…"))
        }
      } else if let report = model.health {
        HStack(spacing: 6) {
          Image(
            systemName: report.outcome == .available
              ? "checkmark.circle.fill" : "exclamationmark.circle.fill"
          )
          .foregroundStyle(report.outcome == .available ? Color.green : .orange)
          Text(report.text)
          Spacer()
          Text(
            L(
              "上次 · \(report.checked.formatted(.dateTime.month().day().hour().minute().second()))",
              "Last · \(report.checked.formatted(.dateTime.month().day().hour().minute().second()))"
            )
          )
          .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
        }.help(
          L(
            "上次手动验证结果。仅查询模型列表，不验证余额或生成能力。", "Only tests model discovery, not balance or generation."
          ))
      } else {
        Text(
          message
            ?? L("仅手动查询官方模型列表，不创建任务或生成内容。", "Manual model list check only. No tasks or generation.")
        )
        .foregroundStyle(.secondary)
      }
    }.font(.callout).padding(.horizontal, 16).padding(.vertical, 12).surface()
      .sheet(isPresented: $editing) {
        KeyEditor { notice in
          HealthHistory.clear()
          model.health = nil
          message = notice
        }
      }
  }
}

private struct KeyEditor: View {
  @Environment(\.dismiss) private var dismiss
  @State private var draft = ""
  @State private var saving = false
  @State private var deleting = false
  @State private var error: String?
  let changed: (String) -> Void

  var body: some View {
    VStack(alignment: .leading, spacing: 14) {
      Label(L("MCP 与监控共享密钥", "Shared DeepSeek key"), systemImage: "key.fill").font(.title2.bold())
      Text(
        L(
          "只保存在本机钥匙串。保存后，监控和 MCP 从下一次请求开始使用新密钥。保存不会联网，也不会委派任务。",
          "Stored in your local Keychain. Both components read changes on their next request. Saving is offline and does not delegate work."
        )
      )
      .fixedSize(horizontal: false, vertical: true).foregroundStyle(.secondary)
      SecureField(L("输入新的 DeepSeek API 密钥", "New DeepSeek API key"), text: $draft)
        .textFieldStyle(.roundedBorder)
      if let error { Text(error).foregroundStyle(.red) }
      HStack {
        Button(L("删除密钥", "Remove key"), role: .destructive) { deleting = true }
          .alert(L("删除MCP 与监控共享密钥？", "Remove the shared key?"), isPresented: $deleting) {
            Button(L("删除", "Remove"), role: .destructive) { apply(delete: true) }
            Button(L("取消", "Cancel"), role: .cancel) {}
          } message: {
            Text(
              L(
                "监控和 MCP 将无法发起新请求，直到重新保存密钥。不会注销官方密钥。",
                "New requests will stop until a key is saved. The provider key stays valid."))
          }
        Spacer()
        Button(L("取消", "Cancel")) {
          draft = ""
          dismiss()
        }.keyboardShortcut(.cancelAction)
        Button(L("存入钥匙串", "Save to Keychain")) { apply(delete: false) }
          .keyboardShortcut(.defaultAction).disabled(draft.isEmpty)
      }
    }.padding(24).frame(width: 420).disabled(saving)
      .interactiveDismissDisabled(saving)
  }

  private func apply(delete: Bool) {
    guard !saving else { return }
    saving = true
    let bytes = delete ? Data() : Data(draft.utf8)
    draft = ""
    Task {
      let result = await Task.detached {
        do {
          if delete { try MonitorKey.remove() } else { try MonitorKey.save(bytes) }
          return nil as String?
        } catch MonitorKey.Failure.invalid {
          return L("请检查密钥格式，不能包含空格或换行。", "Check the format. Spaces and newlines are not allowed.")
        } catch {
          return L("无法修改钥匙串，请检查解锁状态和访问权限。", "Cannot change the key. Check Keychain permissions.")
        }
      }.value
      saving = false
      if let result {
        error = result
        return
      }
      changed(
        delete
          ? L("已移除共享密钥，监控和 MCP 均已停用此凭据。", "Key removed for both components.")
          : L("已更新共享密钥，点「验证 API」检查连接。", "Saved. Use Verify API to test access."))
      dismiss()
    }
  }
}
