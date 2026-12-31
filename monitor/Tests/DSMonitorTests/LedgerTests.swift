import AppKit
import SQLite3
import XCTest
import UpgradeKit

@testable import DSMonitor

final class LedgerTests: XCTestCase {
  var root: URL!
  var db: OpaquePointer!
  var ledger: Ledger!
  override func setUpWithError() throws {
    root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try FileManager.default.createDirectory(
      at: root, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
    let file = root.appendingPathComponent("jobs.sqlite3")
    XCTAssertEqual(sqlite3_open(file.path, &db), SQLITE_OK)
    try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: file.path)
    runSQL(
      """
      PRAGMA journal_mode=WAL;
      CREATE TABLE jobs(id TEXT PRIMARY KEY, project TEXT, state TEXT, created REAL, updated REAL, data TEXT);
      CREATE TABLE logs(n INTEGER PRIMARY KEY,job TEXT,ts REAL,event TEXT);
      CREATE TABLE integration_status(job TEXT,key TEXT,updated REAL,summary TEXT, PRIMARY KEY(job,key));
      CREATE TABLE requests(n INTEGER PRIMARY KEY,job TEXT,day TEXT,reserved REAL,cost REAL,prompt INTEGER,output INTEGER);
      CREATE TABLE receipts(n INTEGER PRIMARY KEY,evidence TEXT);
      INSERT INTO jobs VALUES('a','unit','running',1,10,'{"model":"deepseek-flash","summary":"SECRET","errors":["SECRET"],"progress":2}');
      INSERT INTO requests VALUES(1,'a',date('now'),0.05,0,0,0);
      INSERT INTO receipts VALUES(1,'{"state":"pending"}');
      """)
    ledger = Ledger(root)
  }
  override func tearDownWithError() throws {
    ledger = nil
    sqlite3_close(db)
    try FileManager.default.removeItem(at: root)
  }
  private func runSQL(_ sql: String) {
    XCTAssertEqual(
      sqlite3_exec(db, sql, nil, nil, nil), SQLITE_OK, String(cString: sqlite3_errmsg(db)))
  }
  func testCompactStatusTransitions() throws {
    func status(_ time: Double = 20, offline: Bool = false) throws -> StatusGlyph {
      StatusGlyph(try ledger.read(), now: time, offline: offline)
    }
    XCTAssertEqual(try status().digits, "1")
    XCTAssertEqual(try status().tone, .normal)
    XCTAssertEqual(try status(40).tone, .critical)
    XCTAssertEqual(try status(offline: true).tone, .critical)
    XCTAssertEqual(try status(offline: true).digits, "")
    runSQL("UPDATE jobs SET state='waiting_for_parent'")
    XCTAssertEqual(try status().tone, .warning)
    XCTAssertEqual(try status().digits, "1")
    XCTAssertEqual(try status(40).tone, .critical)
    runSQL("UPDATE jobs SET state='failed'")
    XCTAssertEqual(try status().digits, "")
    XCTAssertEqual(try status().tone, .critical)
    XCTAssertEqual(try status(1810).tone, .warning)  // Remaining reservation.
    runSQL("UPDATE requests SET reserved=0")
    XCTAssertEqual(try status(1810).tone, .normal)
    runSQL("UPDATE jobs SET state='succeeded'")
    XCTAssertEqual(try status().digits, "")
    XCTAssertEqual(try status().tone, .normal)
    var s = Snapshot(cost: 0.8, ceiling: 1)
    XCTAssertEqual(StatusGlyph(s, now: 20, offline: false).tone, .warning)
    s.reserved = 0.2
    XCTAssertEqual(StatusGlyph(s, now: 20, offline: false).tone, .critical)
  }

  func testCompactDSLabelAndTint() throws {
    let task = try ledger.read().jobs[0]
    for (count, label) in [(0, ""), (3, "3"), (12, "12"), (99, "99"), (100, "99+")] {
      for cost in [0.0, 0.8, 1.0] {
        let s = Snapshot(jobs: Array(repeating: task, count: count), cost: cost, ceiling: 1)
        let glyph = StatusGlyph(s, now: 20, offline: false)
        XCTAssertEqual(glyph.digits, label)
        XCTAssertEqual(glyph.label, count == 0 ? "DS" : "DS \(label)")
        XCTAssertEqual(glyph.running, count)
        let image = glyph.image()
        XCTAssertEqual(image.size.height, 18)
        let padding: CGFloat = cost == 0 ? 0 : 6
        XCTAssertLessThanOrEqual(image.size.width, (count == 0 ? 19 : 46) + padding)
        XCTAssertEqual(image.isTemplate, cost == 0)
        XCTAssertNotNil(image.tiffRepresentation)
      }
    }
  }

  func testAlertContrast() throws {
    func luminance(_ color: NSColor) throws -> CGFloat {
      func linear(_ c: CGFloat) -> CGFloat {
        c <= 0.04045 ? c / 12.92 : pow((c + 0.055) / 1.055, 2.4)
      }
      let rgb = try XCTUnwrap(color.usingColorSpace(.sRGB))
      return 0.2126 * linear(rgb.redComponent) + 0.7152 * linear(rgb.greenComponent)
        + 0.0722 * linear(rgb.blueComponent)
    }
    XCTAssertNil(StatusGlyph.Tone.normal.background)
    for tone in [StatusGlyph.Tone.warning, .critical] {
      let fill = try XCTUnwrap(tone.background)
      XCTAssertEqual(fill.alphaComponent, 1)
      XCTAssertEqual(tone.ink.alphaComponent, 1)
      let fg = try luminance(tone.ink)
      let bg = try luminance(fill)
      XCTAssertGreaterThanOrEqual((max(fg, bg) + 0.05) / (min(fg, bg) + 0.05), 7)
    }
  }

  @MainActor
  func testReopenReturnsHomeWithoutResettingLiveMonitor() throws {
    let suite = UUID().uuidString
    let prefs = try XCTUnwrap(UserDefaults(suiteName: suite))
    defer { prefs.removePersistentDomain(forName: suite) }
    runSQL("UPDATE jobs SET state='succeeded'")
    let data = try ledger.read()
    let m = Monitor(root: root, defaults: prefs)
    m.receive(.success(data))
    let job = try XCTUnwrap(m.visible.first)
    let original = m.presentationID
    m.pinned = true
    m.filter = .attention
    m.search = "unit"
    m.selection = job.id
    m.showingSettings = true
    m.receive(.success(data))
    XCTAssertEqual(m.presentationID, original)
    XCTAssertTrue(m.showingSettings)
    XCTAssertEqual(m.current?.id, job.id)
    XCTAssertEqual(m.filter, .attention)
    XCTAssertEqual(m.search, "unit")

    m.showingSettings = false
    m.requestDeletion(job)
    XCTAssertNotNil(m.deletion)
    m.prepareForOpen()
    XCTAssertNotEqual(m.presentationID, original)
    XCTAssertNil(m.deletion)
    XCTAssertNil(m.selection)
    XCTAssertEqual(m.filter, .all)
    XCTAssertTrue(m.search.isEmpty)
    XCTAssertEqual(m.visible.map(\.id), [job.id])
    XCTAssertTrue(m.pinned)
    XCTAssertEqual(m.snapshot, data)

    m.showingSettings = true
    m.prepareForOpen()
    XCTAssertFalse(m.showingSettings)
  }

  @MainActor
  func testReadOneReservationPersistsWithoutSettling() throws {
    let suite = UUID().uuidString
    let prefs = try XCTUnwrap(UserDefaults(suiteName: suite))
    defer { prefs.removePersistentDomain(forName: suite) }
    runSQL("UPDATE jobs SET state='succeeded'")
    let raw = try ledger.read()
    let item = try XCTUnwrap(raw.jobs.first?.reservations.first)
    let m = Monitor(root: root, defaults: prefs)
    m.receive(.success(raw))
    XCTAssertEqual(m.liveWarnings, 1)
    m.setRead(true, for: item)
    XCTAssertEqual(m.liveWarnings, 0)
    XCTAssertEqual(m.flagged.count, 1)
    XCTAssertTrue(m.snapshot.notices(m.time).isEmpty)
    XCTAssertEqual(m.snapshot.reserved, 0.05)
    XCTAssertEqual(m.snapshot.jobs[0].verified, 0)
    XCTAssertEqual(try ledger.read(), raw)
    let restarted = Monitor(root: root, defaults: prefs)
    restarted.receive(.success(raw))
    XCTAssertEqual(restarted.liveWarnings, 0)
    XCTAssertEqual(StatusGlyph(restarted.snapshot, now: 20, offline: false).tone, .normal)
    var lowBudget = raw
    lowBudget.ceiling = 0.05
    restarted.receive(.success(lowBudget))
    XCTAssertEqual(StatusGlyph(restarted.snapshot, now: 20, offline: false).tone, .critical)
    restarted.receive(.success(raw))
    restarted.setRead(false, for: restarted.snapshot.jobs[0].reservations[0])
    XCTAssertEqual(restarted.liveWarnings, 1)
    XCTAssertEqual(restarted.snapshot, raw)
  }

  func testNewBillingAndOtherAlertsAfterRead() throws {
    XCTAssertTrue(try ledger.read().jobs[0].reservations.isEmpty)
    runSQL("UPDATE jobs SET state='succeeded'")
    let first = try ledger.read().jobs[0].reservations[0]
    func refreshed() throws -> Snapshot {
      var s = try ledger.read()
      s.applyReadReceipts([first.id])
      return s
    }
    runSQL(
      """
      INSERT INTO requests VALUES(2,'a',date('now'),0.05,0,0,0);
      INSERT INTO receipts VALUES(2,'{"state":"pending"}');
      """)
    let next = try refreshed()
    XCTAssertEqual(next.jobs[0].reservations.map(\.isRead), [true, false])
    XCTAssertEqual(next.notices(20).count, 1)
    XCTAssertEqual(StatusGlyph(next, now: 20, offline: false).tone, .warning)
    runSQL("UPDATE requests SET reserved=0 WHERE n=2; UPDATE jobs SET state='failed'")
    XCTAssertEqual(StatusGlyph(try refreshed(), now: 20, offline: false).tone, .critical)
    runSQL("UPDATE jobs SET state='succeeded'; UPDATE requests SET reserved=0.04 WHERE n=1")
    XCTAssertTrue(try refreshed().jobs[0].unreadBilling)
    runSQL("UPDATE requests SET reserved=0.05 WHERE n=1")
    XCTAssertFalse(try refreshed().jobs[0].unreadBilling)
    runSQL("UPDATE receipts SET evidence='{\"state\":\"held\"}' WHERE n=1")
    XCTAssertTrue(try refreshed().jobs[0].unreadBilling)
    runSQL("DELETE FROM receipts WHERE n=1")
    XCTAssertTrue(try refreshed().jobs[0].unreadBilling)
    runSQL("UPDATE requests SET reserved=0")
    XCTAssertFalse(try refreshed().jobs[0].billing)
  }

  func testAgentStartAndElapsedExcludeQueueAndCleanup() throws {
    runSQL("UPDATE jobs SET state='queued'")
    let queued = try ledger.read().jobs[0]
    XCTAssertNil(queued.elapsed(80))
    XCTAssertTrue(timing(queued, now: 80).hasPrefix(L("未开始", "Not started")))
    runSQL("UPDATE jobs SET state='running',data=json_set(data,'$.started_at',10)")
    let running = try ledger.read().jobs[0]
    XCTAssertEqual(running.startedAt, 10)
    XCTAssertEqual(running.elapsed(85), 75)
    XCTAssertTrue(timing(running, now: 85).contains(L("用时 1分 15秒", "Elapsed 1m 15s")))
    XCTAssertEqual(running.elapsed(9), 0)
    runSQL("UPDATE jobs SET state='succeeded',updated=100,data=json_set(data,'$.finished_at',35)")
    let done = try ledger.read().jobs[0]
    XCTAssertEqual(done.elapsed(150), 25)
    runSQL("UPDATE jobs SET data=json_remove(data,'$.finished_at')")
    XCTAssertEqual(try ledger.read().jobs[0].elapsed(150), 90)
    runSQL("UPDATE jobs SET data='{}'")
    XCTAssertTrue(timing(try ledger.read().jobs[0], now: 150).contains(L("无开始记录", "Unknown start")))
    XCTAssertEqual(duration(0.3), L("不足 1 秒", "< 1s"))
  }

  @MainActor
  func testRemoveHistoryPersistUndoAndKeepLedger() throws {
    let suite = UUID().uuidString
    let prefs = try XCTUnwrap(UserDefaults(suiteName: suite))
    defer { prefs.removePersistentDomain(forName: suite) }
    let m = Monitor(root: root, defaults: prefs)
    runSQL(
      """
      UPDATE jobs SET state='succeeded';
      INSERT INTO jobs VALUES('b','beta','failed',2,20,'{}'),('c','work','running',3,30,'{}'),
        ('d','integration','succeeded',4,40,'{}'),('e','queue','queued',5,50,'{}');
      INSERT INTO integration_status VALUES('d','test',42,'{"status":"verifying"}');
      """)
    let raw = try ledger.read()
    m.receive(.success(raw))
    XCTAssertEqual(m.history.count, 2)
    for j in m.listed where j.working {
      m.requestDeletion(j)
      XCTAssertNil(m.deletion)
    }
    m.selection = "b"
    m.requestDeletion(try XCTUnwrap(m.current))
    XCTAssertEqual(m.listed.count, 5)
    m.deletion = nil
    m.confirmDeletion()
    XCTAssertEqual(m.listed.count, 5)
    m.requestDeletion(try XCTUnwrap(m.current))
    m.confirmDeletion()
    XCTAssertNil(m.selection)
    XCTAssertEqual(m.listed.count, 4)
    m.search = "not found"
    m.filter = .live
    m.requestDeletion()
    XCTAssertEqual(m.deletion?.keys.count, 1)
    m.confirmDeletion()
    XCTAssertEqual(Set(m.listed.map(\.id)), ["c", "d", "e"])
    XCTAssertTrue(m.flagged.contains { $0.id == "a" && $0.unreadBilling })
    XCTAssertEqual(m.snapshot, raw)
    XCTAssertEqual(try ledger.read(), raw)
    let restarted = Monitor(root: root, defaults: prefs)
    restarted.receive(.success(raw))
    XCTAssertEqual(restarted.listed, m.listed)
    m.undoDeletion()
    XCTAssertEqual(m.history.map(\.id), ["a"])
    XCTAssertEqual(m.snapshot.reserved, 0.05)
    m.receive(.failure(ReadIssue.inaccessible))
    m.requestDeletion()
    XCTAssertNil(m.deletion)
  }

  @MainActor
  func testClearProtectsNewResumedAndReverifiedTasks() throws {
    let suite = UUID().uuidString
    let prefs = try XCTUnwrap(UserDefaults(suiteName: suite))
    defer { prefs.removePersistentDomain(forName: suite) }
    let m = Monitor(root: root, defaults: prefs)
    runSQL(
      """
      UPDATE jobs SET state='interrupted';
      INSERT INTO jobs VALUES('b','beta','succeeded',2,20,'{}');
      """)
    m.receive(.success(try ledger.read()))
    m.requestDeletion()
    runSQL(
      """
      UPDATE jobs SET state='resuming',updated=11 WHERE id='a';
      INSERT INTO jobs VALUES('c','new','succeeded',3,30,'{}');
      """)
    m.receive(.success(try ledger.read()))
    m.confirmDeletion()
    XCTAssertEqual(Set(m.listed.map(\.id)), ["a", "c"])
    runSQL("INSERT INTO integration_status VALUES('b','test',42,'{\"status\":\"passed\"}')")
    m.receive(.success(try ledger.read()))
    XCTAssertEqual(m.listed.count, 3)
  }

  func testTransitions() throws {
    let first = try ledger.read()
    XCTAssertEqual(first.running, 1)
    XCTAssertFalse(first.jobs[0].billing)
    XCTAssertTrue(first.notices(39).isEmpty)
    XCTAssertEqual(first.notices(40).count, 1)
    runSQL("UPDATE jobs SET state='waiting_for_parent', updated=42")
    let waiting = try ledger.read()
    XCTAssertEqual(waiting.notices(43).count, 1)
    XCTAssertTrue(waiting.jobs[0].waiting)
    runSQL("UPDATE jobs SET state='waiting_for_handoff', updated=45")
    XCTAssertTrue(try ledger.read().jobs[0].waiting)
    runSQL("UPDATE jobs SET state='succeeded', updated=50")
    XCTAssertTrue(try ledger.read().jobs[0].billing)
    runSQL(
      """
      BEGIN;
      UPDATE requests SET cost=0.002,reserved=0,prompt=199,output=10;
      UPDATE receipts SET evidence='{"state":"verified"}';
      """)
    XCTAssertEqual(try ledger.read().cost, 0)
    runSQL("COMMIT")
    let end = try ledger.read()
    XCTAssertEqual(end.cost, 0.002)
    XCTAssertTrue(end.notices(52).isEmpty)
    XCTAssertEqual(end.jobs[0].tokens, 209)
    XCTAssertEqual(end.jobs[0].verified, 1)
    XCTAssertEqual(end, try ledger.read())
  }
  func testIntegrationAndIsolation() throws {
    runSQL(
      """
      UPDATE jobs SET state='succeeded',data=json_set(data,'$.tests',json('[{"exit_code":1,"rolled_back":true,"output":"SECRET"}]'));
      UPDATE requests SET reserved=0;
      INSERT INTO logs VALUES(1,'a',1,'tool apply_patch'),(2,'a',2,'SECRET');
      INSERT INTO integration_status VALUES('a','x',20,'{"status":"passed","checks":[]}'),('a','y',21,'{"status":"verifying","checks":[]}');
      """)
    let s = try ledger.read()
    XCTAssertEqual(s.running, 1)
    XCTAssertEqual(s.jobs[0].events.count, 1)
    XCTAssertFalse(String(describing: s).contains("SECRET"))
    XCTAssertTrue(s.jobs[0].checks[0].rollback)
    runSQL(
      "UPDATE integration_status SET summary='{\"status\":\"passed\",\"checks\":[{\"exit_code\":0,\"tests_run\":3}]}' WHERE key='y'"
    )
    let j = try ledger.read().jobs[0]
    XCTAssertEqual(j.status, L("集成通过", "Integration passed"))
    XCTAssertEqual(j.checks.last?.result, L("3/3 通过", "3/3 passed"))
    runSQL("UPDATE integration_status SET summary='{\"status\":\"failed\"}' WHERE key='y'")
    XCTAssertTrue(try ledger.read().jobs[0].issue)
  }
  func testUTCAndBudget() throws {
    runSQL("INSERT INTO requests VALUES(2,'a','1999-01-01',0,1,3,2)")
    let config = root.appendingPathComponent("config.toml")
    try "day_cny = 0.06 # ok\n[prices]".write(to: config, atomically: true, encoding: .utf8)
    try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: config.path)
    let s = try ledger.read()
    XCTAssertTrue(s.warning)
    XCTAssertEqual(s.cost, 0)
    XCTAssertEqual(s.requests, 1)
    XCTAssertEqual(s.jobs[0].cost, 1)
    XCTAssertEqual(s.reserved, 0.05)
    XCTAssertNil(Ledger.limit("[sub]\nday_cny=5"))
    XCTAssertNil(Ledger.limit("day_cny=nan"))
    try FileManager.default.removeItem(at: config)
    XCTAssertNil(try ledger.read().ratio)
    XCTAssertEqual(money(0.030084, precise: true), "¥0.030084")
  }
  func testNoWriteOrRecovery() throws {
    runSQL("UPDATE jobs SET state='interrupted'")
    let s = try ledger.read()
    XCTAssertTrue(s.jobs[0].issue)
    XCTAssertFalse(s.jobs[0].working)
    XCTAssertFalse(
      FileManager.default.fileExists(atPath: root.appendingPathComponent("owners").path))
    let missing = root.appendingPathComponent("empty")
    XCTAssertThrowsError(try Ledger(missing).read())
    XCTAssertFalse(FileManager.default.fileExists(atPath: missing.path))
    try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: root.path)
    XCTAssertThrowsError(try ledger.read())
    try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: root.path)
    XCTAssertEqual(try ledger.read(), s)
    var stmt: OpaquePointer?
    defer { sqlite3_finalize(stmt) }
    XCTAssertEqual(sqlite3_prepare_v2(db, "SELECT state FROM jobs", -1, &stmt, nil), SQLITE_OK)
    XCTAssertEqual(sqlite3_step(stmt), SQLITE_ROW)
    XCTAssertEqual(String(cString: sqlite3_column_text(stmt, 0)), "interrupted")
  }
  func testQuiescentDatabaseAndWriterRestart() throws {
    var persist: Int32 = 0
    XCTAssertEqual(sqlite3_file_control(db, "main", SQLITE_FCNTL_PERSIST_WAL, &persist), SQLITE_OK)
    XCTAssertEqual(sqlite3_close(db), SQLITE_OK)
    db = nil
    let file = root.appendingPathComponent("jobs.sqlite3").path
    XCTAssertFalse(FileManager.default.fileExists(atPath: file + "-wal"))
    XCTAssertEqual(try ledger.read().running, 1)
    XCTAssertFalse(FileManager.default.fileExists(atPath: file + "-wal"))
    XCTAssertEqual(sqlite3_open(file, &db), SQLITE_OK)
    runSQL("UPDATE jobs SET state='succeeded'")
    XCTAssertEqual(try ledger.read().running, 0)
    runSQL("UPDATE jobs SET state='waiting_for_parent'")
    XCTAssertTrue(try ledger.read().jobs[0].waiting)
  }

  func testFastParallelAndOldData() throws {
    runSQL(
      """
      WITH RECURSIVE ids(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM ids WHERE n<205)
      INSERT INTO jobs SELECT 'x'||n,'events','succeeded',n,n,'{}' FROM ids;
      UPDATE receipts SET evidence='{"state":"held"}';
      """)
    let s = try ledger.read()
    XCTAssertEqual(s.jobs.count, 206)
    XCTAssertEqual(s.running, 1)
    XCTAssertTrue(s.jobs.first(where: { $0.id == "a" })!.billing)
    XCTAssertEqual(s.jobs.filter { $0.needs(20) }.count, 1)
  }
}
