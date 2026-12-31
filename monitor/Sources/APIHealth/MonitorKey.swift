import Foundation
import Security
import UpgradeKit

// Shared with the installed MCP Keychain host. No environment, file, or shared clipboard fallback.
public enum MonitorKey {
  public enum Failure: Error {
    case missing, invalid, unavailable
  }

  static var query: [String: Any] {
    [
      kSecClass as String: kSecClassGenericPassword,
      kSecAttrService as String: "local.codex.deepseek.monitor.health",
      kSecAttrAccount as String: "api",
      kSecAttrSynchronizable as String: false,
    ]
  }

  static func validate(_ data: Data) throws {
    guard (10...512).contains(data.count),
      data.allSatisfy({
        (65...90).contains($0) || (97...122).contains($0)
          || (48...57).contains($0) || "._~+/=-".utf8.contains($0)
      })
    else { throw Failure.invalid }
  }

  static func load() throws -> Data {
    var request = query
    request[kSecReturnData as String] = true
    request[kSecMatchLimit as String] = kSecMatchLimitOne
    var item: CFTypeRef?
    let status = SecItemCopyMatching(request as CFDictionary, &item)
    if status == errSecItemNotFound { throw Failure.missing }
    guard status == errSecSuccess, let data = item as? Data else { throw Failure.unavailable }
    return data
  }

  public static func save(_ data: Data) throws {
    try validate(data)
    var request = query
    request[kSecValueData as String] = data
    request[kSecAttrLabel as String] = L("DeepSeek · MCP 与 DS 监控", "DeepSeek · MCP and DS Monitor")
    let status = SecItemAdd(request as CFDictionary, nil)
    if status == errSecSuccess { return }
    guard status == errSecDuplicateItem else { throw Failure.unavailable }
    let change = [kSecValueData as String: data]
    guard SecItemUpdate(query as CFDictionary, change as CFDictionary) == errSecSuccess
    else { throw Failure.unavailable }
  }

  public static func remove() throws {
    let status = SecItemDelete(query as CFDictionary)
    guard status == errSecSuccess || status == errSecItemNotFound else { throw Failure.unavailable }
  }
}
