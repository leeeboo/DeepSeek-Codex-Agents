import Foundation
import UpgradeKit

public struct HealthReport: Codable, Equatable, Sendable {
  public enum Outcome: String, Codable, Sendable {
    case available, missing, invalid, locked, denied, rateLimited, unavailable, malformed, timeout,
      network
  }
  public let outcome: Outcome
  public let count: Int
  public let checked: Date

  init(_ outcome: Outcome, count: Int = 0) {
    self.outcome = outcome
    self.count = count
    checked = Date()
  }

  public var text: String {
    switch outcome {
    case .available: L("鉴权通过 · 可见 \(count) 个模型", "Connected · \(count) models")
    case .missing: L("未配置共享密钥，请点「管理密钥」", "Open Manage key to save a shared key")
    case .invalid: L("密钥格式无效，请重新保存", "Invalid key format. Save it again.")
    case .locked: L("钥匙串不可用或未授权访问", "Keychain unavailable or access denied")
    case .denied: L("鉴权被拒绝，请检查密钥及权限", "Authentication rejected. Check key and access.")
    case .rateLimited: L("请求受限，请稍后手动重试", "Rate limited. Retry later.")
    case .unavailable: L("服务暂不可用，请稍后再试", "Service unavailable. Try later.")
    case .malformed: L("响应异常，未能验证模型列表", "Unexpected model list response")
    case .timeout: L("请求超时，请检查网络", "Timed out. Check your network.")
    case .network: L("无法安全连接，请检查网络", "Could not establish a secure connection")
    }
  }
}

final class ProbeDelegate: NSObject, URLSessionTaskDelegate {
  func urlSession(
    _ session: URLSession, task: URLSessionTask,
    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
    completionHandler: @escaping (URLRequest?) -> Void
  ) {
    completionHandler(nil)
  }
}

public enum Probe {
  private static let endpoint = URL(string: "https://api.deepseek.com/models")!
  static let limit = 256 * 1024
  private struct Catalog: Decodable {
    struct Model: Decodable { let id: String }
    let object: String
    let data: [Model]
  }

  static func configuration() -> URLSessionConfiguration {
    let config = URLSessionConfiguration.ephemeral
    config.urlCache = nil
    config.urlCredentialStorage = nil
    config.httpCookieStorage = nil
    config.httpShouldSetCookies = false
    config.requestCachePolicy = .reloadIgnoringLocalCacheData
    config.timeoutIntervalForRequest = 10
    config.timeoutIntervalForResource = 15
    return config
  }

  private static func send(_ request: URLRequest) async throws -> (Int, Data) {
    let session = URLSession(
      configuration: configuration(), delegate: ProbeDelegate(), delegateQueue: nil)
    defer { session.invalidateAndCancel() }
    let (bytes, response) = try await session.bytes(for: request)
    guard let http = response as? HTTPURLResponse, http.url == request.url else {
      throw URLError(.badServerResponse)
    }
    guard http.statusCode == 200 else { return (http.statusCode, Data()) }
    var data = Data()
    for try await byte in bytes {
      guard data.count < limit else { return (200, Data()) }
      data.append(byte)
    }
    return (200, data)
  }

  public static func discover(_ profile: APIProfile) async -> (HealthReport, [String]) {
    await catalog(profile, load: MonitorKey.load(account:), send: send)
  }

  static func catalog(
    _ profile: APIProfile, load: (String) throws -> Data,
    send: (URLRequest) async throws -> (Int, Data)
  ) async -> (HealthReport, [String]) {
    struct ListResponse: Decodable { let data: [Catalog.Model] }
    do {
      let account = try profile.account()
      guard let url = URL(string: profile.base + "/models") else {
        throw MonitorKey.Failure.invalid
      }
      var request = URLRequest(url: url)
      request.setValue("application/json", forHTTPHeaderField: "Accept")
      if !profile.keyless {
        let key = try load(account)
        try MonitorKey.validate(key, official: profile.official)
        request.setValue(
          "Bearer " + String(decoding: key, as: UTF8.self), forHTTPHeaderField: "Authorization")
      }
      let (status, body) = try await send(request)
      switch status {
      case 200:
        guard body.count <= limit,
          let result = try? JSONDecoder().decode(ListResponse.self, from: body)
        else { return (HealthReport(.malformed), []) }
        let ids = Set(
          result.data.map(\.id).filter {
            $0.range(of: #"^[a-zA-Z0-9][a-zA-Z0-9._:/+@-]{0,159}\z"#, options: .regularExpression)
              != nil
              && !$0.hasPrefix("sk-")
          }
        ).sorted()
        return (HealthReport(ids.isEmpty ? .malformed : .available, count: ids.count), ids)
      case 401, 403: return (HealthReport(.denied), [])
      case 429: return (HealthReport(.rateLimited), [])
      case 500...599: return (HealthReport(.unavailable), [])
      default: return (HealthReport(.malformed), [])
      }
    } catch MonitorKey.Failure.missing { return (HealthReport(.missing), []) } catch MonitorKey
      .Failure.invalid
    { return (HealthReport(.invalid), []) } catch is MonitorKey.Failure {
      return (HealthReport(.locked), [])
    } catch URLError.timedOut { return (HealthReport(.timeout), []) } catch {
      return (HealthReport(.network), [])
    }
  }

  public static func check() async -> HealthReport {
    await check(load: MonitorKey.load, send: send)
  }

  static func check(
    load: () throws -> Data,
    send: (URLRequest) async throws -> (Int, Data)
  ) async -> HealthReport {
    do {
      let key = try load()
      try MonitorKey.validate(key)
      var request = URLRequest(url: endpoint)
      request.httpMethod = "GET"
      request.setValue("application/json", forHTTPHeaderField: "Accept")
      request.setValue(
        "Bearer " + String(decoding: key, as: UTF8.self), forHTTPHeaderField: "Authorization")
      let (code, body) = try await send(request)
      switch code {
      case 200:
        guard body.count <= limit, let result = try? JSONDecoder().decode(Catalog.self, from: body),
          result.object == "list", !result.data.isEmpty,
          result.data.allSatisfy({ !$0.id.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty })
        else { return HealthReport(.malformed) }
        return HealthReport(.available, count: result.data.count)
      case 401, 403: return HealthReport(.denied)
      case 429: return HealthReport(.rateLimited)
      case 500...599: return HealthReport(.unavailable)
      default: return HealthReport(.malformed)
      }
    } catch MonitorKey.Failure.missing {
      return HealthReport(.missing)
    } catch MonitorKey.Failure.invalid {
      return HealthReport(.invalid)
    } catch is MonitorKey.Failure {
      return HealthReport(.locked)
    } catch URLError.timedOut {
      return HealthReport(.timeout)
    } catch {
      return HealthReport(.network)
    }
  }
}
