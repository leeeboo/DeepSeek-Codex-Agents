import CryptoKit
import Foundation

public struct APIProfile: Codable, Identifiable, Equatable, Sendable {
  public var id: String = UUID().uuidString.lowercased().replacingOccurrences(of: "-", with: "")
  public var name = ""
  public var base = ""
  public var keyless = false
  public var manual = false
  public var model = ""
  public var prices: [String: [Double]] = [:]
  public var aliases: [String: String] = [:]
  public var grants: [String: String] = [:]
  public var date = ""
  public init() {}
  public var official: Bool { id == "deepseek" }
  public var local: Bool {
    guard let host = URL(string: base)?.host else { return false }
    return host == "localhost" || host == "[::1]" || host == "::1"
      || host.range(of: #"^127(\.[0-9]{1,3}){3}$"#, options: .regularExpression) != nil
  }
  // The control center only uses URLs canonicalized by the shared registry.
  public func account() throws -> String {
    if official {
      guard base == "https://api.deepseek.com", !keyless else { throw MonitorKey.Failure.invalid }
      return "api"
    }
    guard id.range(of: #"^[0-9a-f]{32}$"#, options: .regularExpression) != nil,
      let url = URL(string: base), url.absoluteString == base, url.host != nil,
      url.user == nil, url.password == nil, url.query == nil, url.fragment == nil,
      url.scheme == "https" || (local && url.scheme == "http"), !keyless || local
    else { throw MonitorKey.Failure.invalid }
    return SHA256.hash(data: Data((id + "\n" + base).utf8)).map { String(format: "%02x", $0) }
      .joined()
  }
}

public struct ProviderState: Decodable, Sendable {
  public struct Registry: Decodable, Sendable {
    public let active: String
    public let profiles: [APIProfile]
  }
  public let registry: Registry
  public let revision: String
  public let available: [String: String]
}
