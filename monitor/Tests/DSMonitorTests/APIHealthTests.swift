import Security
import XCTest

@testable import APIHealth

final class APIHealthTests: XCTestCase {
  private let fixture = Data("fake-token-for-tests".utf8)

  func testSharedLocalKeychainItem() {
    let query = MonitorKey.query
    XCTAssertEqual(
      query[kSecAttrService as String] as? String, "local.codex.deepseek.monitor.health")
    XCTAssertEqual(query[kSecAttrAccount as String] as? String, "api")
    XCTAssertEqual(query[kSecAttrSynchronizable as String] as? Bool, false)
    XCTAssertNil(query[kSecValueData as String])
  }

  func testMissingDeniedAndInvalidNeverSend() async {
    for (failure, outcome) in [
      (MonitorKey.Failure.missing, HealthReport.Outcome.missing), (.unavailable, .locked),
    ] {
      let result = await Probe.check(load: { throw failure }) { _ in
        XCTFail("No fallback after Keychain failure")
        return (200, Data())
      }
      XCTAssertEqual(result.outcome, outcome)
    }
    for bad in [
      "", "bad key 12345", "fake-test\r\nX-Key: fake", String(repeating: "x", count: 513),
    ] {
      let result = await Probe.check(load: { Data(bad.utf8) }) { _ in
        XCTFail("Invalid credential sent")
        return (200, Data())
      }
      XCTAssertEqual(result.outcome, .invalid)
    }
  }

  func testSingleFixedRequestOnlyPersistsSafeResult() async throws {
    var calls = 0
    let result = await Probe.check(load: { fixture }) { request in
      calls += 1
      XCTAssertEqual(request.url?.absoluteString, "https://api.deepseek.com/models")
      XCTAssertEqual(request.httpMethod, "GET")
      XCTAssertNil(request.httpBody)
      XCTAssertEqual(
        request.value(forHTTPHeaderField: "Authorization"), "Bearer fake-token-for-tests")
      return (
        200,
        Data(
          #"{"object":"list","data":[{"id":"private-id"},{"id":"test"}],"secret":"private-detail"}"#
            .utf8)
      )
    }
    XCTAssertEqual(calls, 1)
    XCTAssertEqual(result.outcome, .available)
    XCTAssertEqual(result.count, 2)
    let encoded = try JSONEncoder().encode(result)
    let fields = try XCTUnwrap(JSONSerialization.jsonObject(with: encoded) as? [String: Any])
    XCTAssertEqual(Set(fields.keys), ["outcome", "checked", "count"])
    XCTAssertEqual(try JSONDecoder().decode(HealthReport.self, from: encoded), result)
    for privateText in ["private-id", "fake-token", "private-detail"] {
      XCTAssertFalse((String(decoding: encoded, as: UTF8.self) + result.text).contains(privateText))
    }
  }

  func testNoRetryOrFailureBodyExposure() async {
    for (code, outcome) in [
      (401, HealthReport.Outcome.denied), (403, .denied), (429, .rateLimited),
      (503, .unavailable), (302, .malformed), (200, .malformed),
    ] {
      var calls = 0
      let result = await Probe.check(load: { fixture }) { _ in
        calls += 1
        return (code, Data("private-response".utf8))
      }
      XCTAssertEqual(calls, 1)
      XCTAssertEqual(result.outcome, outcome)
      XCTAssertFalse(result.text.contains("private-response"))
    }
    let expired = await Probe.check(load: { fixture }) { _ in throw URLError(.timedOut) }
    XCTAssertEqual(expired.outcome, .timeout)
    let disconnected = await Probe.check(load: { fixture }) { _ in
      throw URLError(.notConnectedToInternet)
    }
    XCTAssertEqual(disconnected.outcome, .network)
  }

  func testMalformedCatalogNeverLooksHealthy() async {
    for body in [
      #"{"object":"list","data":[]}"#, #"{"object":"list","data":[{"id":""}]}"#,
      #"{"object":"wrong","data":[{"id":"example"}]}"#,
      #"{"object":"list","data":[{"id":"example"}]}"# + String(repeating: " ", count: Probe.limit),
    ] {
      let result = await Probe.check(load: { fixture }) { _ in (200, Data(body.utf8)) }
      XCTAssertEqual(result.outcome, .malformed)
    }
  }

  func testNoRedirectOrStorage() throws {
    let config = Probe.configuration()
    XCTAssertNil(config.urlCache)
    XCTAssertNil(config.urlCredentialStorage)
    XCTAssertNil(config.httpCookieStorage)
    XCTAssertFalse(config.httpShouldSetCookies)
    let session = URLSession(configuration: config)
    defer { session.invalidateAndCancel() }
    let url = try XCTUnwrap(URL(string: "https://api.deepseek.com/models"))
    let response = try XCTUnwrap(
      HTTPURLResponse(url: url, statusCode: 307, httpVersion: nil, headerFields: nil))
    let request = URLRequest(url: try XCTUnwrap(URL(string: "https://example.invalid/")))
    let task = session.dataTask(with: url)
    let rejected = expectation(description: "redirect declined")
    ProbeDelegate().urlSession(
      session, task: task, willPerformHTTPRedirection: response, newRequest: request
    ) { next in
      XCTAssertNil(next)
      rejected.fulfill()
    }
    wait(for: [rejected], timeout: 1)
  }
}
