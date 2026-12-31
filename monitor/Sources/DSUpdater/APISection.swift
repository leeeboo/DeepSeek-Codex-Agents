import APIHealth
import SwiftUI
import UpgradeKit

struct KeyEditor: View {
  let profile: APIProfile
  @Environment(\.dismiss) private var dismiss
  @State private var draft = ""
  @State private var saving = false
  @State private var deleting = false
  @State private var error: String?
  let changed: (String) -> Void

  var body: some View {
    VStack(alignment: .leading, spacing: 14) {
      Label(profile.name, systemImage: "key.fill").font(.title2.bold())
      Text(
        L(
          "只保存在本机钥匙串。保存后，监控和 MCP 从下一次请求开始使用新密钥。保存不会联网，也不会委派任务。",
          "Stored in your local Keychain. Both components read changes on their next request. Saving is offline and does not delegate work."
        )
      )
      .fixedSize(horizontal: false, vertical: true).foregroundStyle(.secondary)
      Text(profile.base).font(.caption.monospaced())
      SecureField(L("输入新的 API 密钥", "New API key"), text: $draft)
        .textFieldStyle(.roundedBorder)
      if let error { Text(error).foregroundStyle(.red) }
      HStack {
        Button(L("删除密钥", "Remove key"), role: .destructive) { deleting = true }
          .alert(L("删除此服务商的共享密钥？", "Remove the shared key?"), isPresented: $deleting) {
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
          if delete {
            try MonitorKey.remove(for: profile)
          } else {
            try MonitorKey.save(bytes, for: profile)
          }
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
          : L("已更新共享密钥，点「获取模型」检查连接。", "Saved. Use Fetch models to test access."))
      dismiss()
    }
  }
}
