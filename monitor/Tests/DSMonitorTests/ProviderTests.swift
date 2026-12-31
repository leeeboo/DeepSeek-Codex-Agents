import Security
import XCTest

@testable import APIHealth

final class ProviderTests: XCTestCase {
  func testKeyAccountsIncludeDestinationAndIdentity() throws {
    var profile = APIProfile()
    profile.id = String(repeating: "a", count: 32)
    profile.base = "https://relay.invalid/v1"
    let account = try profile.account()
    XCTAssertEqual(account, "74a92279d38e1ade6a7e53e7dbfcfa3c8d91095309ddb43f077aad0e3af521bc")
    XCTAssertEqual(MonitorKey.query(for: account)[kSecAttrAccount as String] as? String, account)
    profile.base = "https://another.invalid/v1"
    XCTAssertNotEqual(try profile.account(), account)
    profile.id = "deepseek"
    XCTAssertThrowsError(try profile.account())
    profile.base = "https://api.deepseek.com"
    XCTAssertEqual(try profile.account(), "api")
  }

  func testLocalCatalogPreservesPathAndOmitsKey() async throws {
    var local = APIProfile()
    local.base = "http://127.0.0.1:11434/v1"
    local.keyless = true
    let (report, ids) = await Probe.catalog(
      local,
      load: { _ in
        XCTFail()
        return Data()
      }
    ) { request in
      XCTAssertEqual(request.url?.absoluteString, "http://127.0.0.1:11434/v1/models")
      XCTAssertNil(request.value(forHTTPHeaderField: "Authorization"))
      return (
        200,
        Data(#"{"data":[{"id":"org/model:7b"},{"id":"bad value"},{"id":"org/model:7b"}]}"#.utf8)
      )
    }
    XCTAssertEqual(report.outcome, .available)
    XCTAssertEqual(ids, ["org/model:7b"])
  }

  func testRemoteCatalogBoundToAccount() async {
    var profile = APIProfile()
    profile.base = "https://relay.invalid/prefix/v1"
    let (report, ids) = await Probe.catalog(
      profile,
      load: { account in
        XCTAssertEqual(account, try? profile.account())
        return Data("fixture".utf8)
      }
    ) { request in
      XCTAssertEqual(request.url?.path, "/prefix/v1/models")
      XCTAssertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer fixture")
      return (302, Data())
    }
    XCTAssertEqual(report.outcome, .malformed)
    XCTAssertTrue(ids.isEmpty)
    profile.keyless = true
    let result = await Probe.catalog(
      profile,
      load: { _ in
        XCTFail()
        return Data()
      }
    ) { _ in
      XCTFail()
      return (200, Data())
    }
    XCTAssertEqual(result.0.outcome, .invalid)
  }
}
