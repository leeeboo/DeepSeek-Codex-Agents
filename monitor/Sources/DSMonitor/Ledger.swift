import Foundation
import SQLite3
import UpgradeKit

enum ReadIssue: String, Error {
  case missing = "未找到本机任务库，请检查 DS 全局安装"
  case inaccessible = "任务库不可读，正在重试"
  case invalid = "任务库结构不兼容，正在重试"
  var label: String {
    L(
      rawValue,
      self == .missing
        ? "No local ledger. Open setup."
        : self == .invalid ? "Incompatible data. Retrying…" : "Cannot read jobs. Retrying…")
  }
}

struct Run: Equatable {
  let label: String, code: Int, count: Int, failed: Int, rollback: Bool
  var result: String {
    let n = count > 0 ? L("\(count) 项", "\(count) checks") : ""
    if code == 0 {
      return count > 0 ? L("\(count)/\(count) 通过", "\(count)/\(count) passed") : L("通过", "Passed")
    }
    if rollback { return L("回归已撤回", "Regression reverted") }
    return failed > 0 ? L("\(failed) 项失败", "\(failed) failed") : L("\(n) 未通过", "\(n) failed")
  }
}

struct Reservation: Identifiable, Equatable {
  let job: String, number: Int, day: String, amount: Double, pending: Bool
  var isRead = false
  var id: String { "\(job):\(number):\(day):\(amount.bitPattern)" }
}

struct Job: Identifiable, Equatable {
  let id: String, project: String, state: String, model: String
  let created: Double, updated: Double, rounds: Int, edits: Int, questions: Int, answered: Int
  let limit: Double, remaining: Int?, workflow: String, node: String, failure: String
  let requests: Int, cost: Double, reserved: Double, tokens: Int, held: Int, verified: Int
  let integration: String, integratedAt: Double, event: String, eventAt: Double
  let startedAt: Double?, finishedAt: Double?
  struct Event: Equatable { let time: Double, name: String }
  var reservations: [Reservation] = []
  var checks: [Run] = []
  var events: [Event] = []
  var active: Bool {
    !["succeeded", "cancelled", "skipped", "failed", "interrupted"].contains(state)
  }
  var working: Bool { active || integration == "verifying" }
  // Re-running or re-verifying a task produces a new history entry.
  var historyKey: String {
    "\(id):\(state):\((finishedAt ?? updated).bitPattern):\(integration):\(integratedAt.bitPattern)"
  }

  func elapsed(_ now: Double) -> Double? {
    guard let start = startedAt else { return nil }
    return max(0, (active ? now : (finishedAt ?? updated)) - start)
  }

  var waiting: Bool { ["waiting_for_parent", "waiting_for_handoff"].contains(state) }
  var issue: Bool {
    ["failed", "interrupted"].contains(state) || ["interrupted", "failed"].contains(integration)
  }
  var billing: Bool { held > 0 || (!active && reserved > 0) }
  // A held or unknown receipt must never be silenced by a previous pending receipt.
  var unreadBilling: Bool {
    billing && (held > 0 || reservations.isEmpty || reservations.contains { !$0.isRead })
  }
  var recent: Double { max(updated, integratedAt) }
  func stale(_ now: Double) -> Bool {
    ["running", "waiting_for_parent", "resuming"].contains(state) && now - updated >= 30
  }
  func recentIssue(_ now: Double) -> Bool { issue && now - recent < 1800 }
  func critical(_ now: Double) -> Bool { stale(now) || recentIssue(now) }
  func needs(_ now: Double) -> Bool { waiting || issue || billing || stale(now) }
  func priority(_ now: Double) -> Int {
    if waiting || stale(now) { return 0 }
    if working { return 1 }
    return 2
  }
  var status: String {
    if active { return Self.names[state] ?? L("状态未知", "Unknown") }
    if billing {
      return unreadBilling ? L("待核账", "Check billing") : L("待核账 · 已读", "Billing · read")
    }
    if !integration.isEmpty {
      return [
        "verifying": L("集成中", "Integrating"), "passed": L("集成通过", "Integration passed"),
        "failed": L("集成失败", "Integration failed"), "interrupted": L("集成中断", "Interrupted"),
        "integrated": L("待复验", "Verify integration"), "rolled_back": L("已撤销集成", "Rolled back"),
      ][integration] ?? L("集成状态未知", "Unknown integration")
    }
    return Self.names[state] ?? L("状态未知", "Unknown")
  }
  static var names: [String: String] {
    [
      "queued": L("排队中", "Queued"), "running": L("运行中", "Running"),
      "resuming": L("继续中", "Resuming"), "cancelling": L("取消中", "Cancelling"),
      "waiting_for_parent": L("等 GPT 答复", "Waiting for GPT"),
      "waiting_for_handoff": L("等 GPT 交接", "Waiting for handoff"),
      "waiting_for_dependencies": L("等前置任务", "Dependencies"), "succeeded": L("任务完成", "Completed"),
      "failed": L("失败", "Failed"),
      "cancelled": L("已取消", "Cancelled"), "skipped": L("已跳过", "Skipped"),
      "interrupted": L("已中断", "Interrupted"),
    ]
  }
  static var events: [String: String] {
    [
      "request started": L("等待模型返回", "Waiting for model"),
      "request completed": L("收到模型回复", "Model replied"),
      "tool read_file": L("读取文件", "Read file"), "tool search_code": L("搜索代码", "Search code"),
      "tool list_files": L("查看目录", "List files"),
      "tool apply_patch": L("修改代码", "Edit code"), "tool run_tests": L("执行测试", "Run tests"),
      "tool run_build": L("执行编译", "Build"),
      "tool request_ui_test": L("交互测试已返回", "UI test returned"),
      "tool refused": L("工具请求被拒绝", "Tool denied"),
      "regression rolled back": L("新回归已撤回", "Regression reverted"),
      "clean verification started": L("全量验证", "Full checks"),
      "progress analysis": L("分析", "Analysis"), "progress implementation": L("开发", "Develop"),
      "progress build": L("编译", "Build"),
      "progress test": L("测试", "Test"), "progress verification": L("复验", "Verify"),
      "parent answered": L("GPT 已答复", "GPT answers"),
      "waiting for parent": L("等待 GPT", "Waiting for GPT"),
      "waiting for handoff": L("等待交接", "Waiting for handoff"),
      "interrupt requested": L("已请求暂停", "Pause requested"),
    ]
  }
  static var failures: [String: String] {
    [
      "job cost limit": L("任务预算不足", "Job budget exhausted"),
      "shared workflow cost limit": L("工作流预算不足", "Workflow budget exhausted"),
      "daily cost limit": L("今日预算不足", "Daily budget exhausted"),
      "unexpected provider model": L("响应模型异常", "Model mismatch"),
      "parent response timeout": L("等 GPT 回复超时", "GPT answer timed out"),
      "deadline exceeded": L("执行超时", "Timed out"),
      "repeated failure or repair limit": L("重复失败或达到修复上限", "Repair limit or repeated failure"),
      "invalid usage": L("用量异常", "Invalid usage"),
      "authorization changed": L("原授权已变更", "Authorization changed"),
      "last test run failed": L("测试未通过", "Tests failed"),
      "last build failed": L("编译未通过", "Build failed"),
      "clean verification failed": L("全量复验未通过", "Clean verification failed"),
    ]
  }
}

struct Snapshot: Equatable {
  var jobs: [Job] = []
  var date = ""
  var cost = 0.0, reserved = 0.0, ceiling: Double?
  var requests = 0
  var ratio: Double? { ceiling.map { (cost + reserved) / $0 } }
  var running: Int { jobs.filter(\.working).count }
  var warning: Bool { (ratio ?? 0) >= 0.8 }
  mutating func applyReadReceipts(_ read: Set<String>) {
    for i in jobs.indices where !jobs[i].reservations.isEmpty {
      for k in jobs[i].reservations.indices {
        let reservation = jobs[i].reservations[k]
        jobs[i].reservations[k].isRead = reservation.pending && read.contains(reservation.id)
      }
    }
  }

  func notices(_ now: Double) -> Set<String> {
    var keys = Set<String>()
    if warning { keys.insert(date + ((ratio ?? 0) >= 1 ? "-limit" : "-near")) }
    for j in jobs {
      if j.waiting { keys.insert("\(j.id)-\(j.state)-\(j.questions)") }
      if j.unreadBilling {
        if j.held > 0 || j.reservations.isEmpty { keys.insert("\(j.id)-bill-\(j.requests)") }
        for r in j.reservations where !r.isRead { keys.insert("reserve-\(r.id)") }
      }
      if j.stale(now) { keys.insert("\(j.id)-stale-\(j.updated)") }
      if j.issue { keys.insert("\(j.id)-\(j.status)-\(j.recent)") }
    }
    return keys
  }
}

// No Store initialization, migrations, recovery, MCP connection or credentials.
private final class Query {
  let p: OpaquePointer
  init(_ db: OpaquePointer, _ sql: String) throws {
    var statement: OpaquePointer?
    guard sqlite3_prepare_v2(db, sql, -1, &statement, nil) == SQLITE_OK,
      let statement
    else { throw ReadIssue.invalid }
    guard sqlite3_stmt_readonly(statement) != 0 else {
      sqlite3_finalize(statement)
      throw ReadIssue.invalid
    }
    p = statement
  }
  deinit { sqlite3_finalize(p) }
  func next() throws -> Bool {
    switch sqlite3_step(p) {
    case SQLITE_ROW: return true
    case SQLITE_DONE: return false
    default: throw ReadIssue.inaccessible
    }
  }
  func str(_ i: Int32) -> String {
    guard let v = sqlite3_column_text(p, i) else { return "" }
    return String(cString: v)
  }
  func num(_ i: Int32) -> Double { sqlite3_column_double(p, i) }
  func int(_ i: Int32) -> Int { Int(sqlite3_column_int64(p, i)) }
}

// One reader on one serial queue. data_version avoids scanning history while idle.
final class Ledger {
  let root: URL
  private var db: OpaquePointer?
  private var inode: UInt64?
  private var idleStamp: Date?
  private var walPath: String { root.appendingPathComponent("jobs.sqlite3-wal").path }
  private var hasWAL: Bool { FileManager.default.fileExists(atPath: walPath) }
  private var cache: Snapshot?
  private var revision = -1
  init(_ root: URL) { self.root = root }
  deinit { close() }
  private func close() {
    if let db { sqlite3_close_v2(db) }
    db = nil
    cache = nil
    inode = nil
    idleStamp = nil
  }
  private func privateItem(_ path: String, directory: Bool = false) -> Bool {
    var info = stat()
    guard lstat(path, &info) == 0, info.st_uid == getuid(),
      info.st_mode & 0o077 == 0
    else { return false }
    if directory { return info.st_mode & S_IFMT == S_IFDIR }
    return info.st_mode & S_IFMT == S_IFREG && info.st_nlink == 1
  }
  private func connect() throws -> OpaquePointer {
    let path = root.appendingPathComponent("jobs.sqlite3").path
    guard let attrs = try? FileManager.default.attributesOfItem(atPath: path),
      attrs[.type] as? FileAttributeType == .typeRegular,
      let id = (attrs[.systemFileNumber] as? NSNumber)?.uint64Value
    else { throw ReadIssue.missing }
    guard privateItem(root.path, directory: true), privateItem(path) else {
      throw ReadIssue.inaccessible
    }
    // Apple's read-only SQLite can refuse WAL databases after the last writer
    // removes the sidecars. Use an immutable view only for a quiescent file.
    let idle = !hasWAL
    let stamp = attrs[.modificationDate] as? Date
    if let db, inode == id, idle == (idleStamp != nil), !idle || idleStamp == stamp { return db }
    close()
    let file = idle ? URL(fileURLWithPath: path).absoluteString + "?immutable=1" : path
    if idle {
      guard let stamp else { throw ReadIssue.inaccessible }
      idleStamp = stamp
    }
    guard
      sqlite3_open_v2(
        file, &db, SQLITE_OPEN_READONLY | SQLITE_OPEN_FULLMUTEX | SQLITE_OPEN_URI, nil)
        == SQLITE_OK,
      let db, sqlite3_db_readonly(db, "main") == 1
    else { throw ReadIssue.inaccessible }
    sqlite3_busy_timeout(db, 500)
    guard
      sqlite3_exec(db, "PRAGMA query_only=ON; PRAGMA trusted_schema=OFF;", nil, nil, nil)
        == SQLITE_OK
    else { throw ReadIssue.inaccessible }
    inode = id
    return db
  }
  static func limit(_ body: String) -> Double? {
    for line in body.split(separator: "\n") {
      let text = line.prefix { $0 != "#" }.trimmingCharacters(in: .whitespacesAndNewlines)
      if text.hasPrefix("[") { break }
      let fields = text.split(separator: "=", maxSplits: 1).map {
        $0.trimmingCharacters(in: .whitespaces)
      }
      if fields.count == 2, fields[0] == "day_cny", let n = Double(fields[1]), n.isFinite, n > 0 {
        return n
      }
    }
    return nil
  }
  func read() throws -> Snapshot {
    for _ in 0..<2 {
      let result = try snapshot()
      if let stamp = idleStamp {
        let attrs = try? FileManager.default.attributesOfItem(
          atPath: root.appendingPathComponent("jobs.sqlite3").path)
        if hasWAL || attrs?[.modificationDate] as? Date != stamp
          || (attrs?[.systemFileNumber] as? NSNumber)?.uint64Value != inode
        {
          close()
          continue
        }
      }
      return result
    }
    throw ReadIssue.inaccessible
  }
  private func snapshot() throws -> Snapshot {
    do {
      let db = try connect()
      let ver = try Query(db, "PRAGMA data_version")
      guard try ver.next() else { throw ReadIssue.invalid }
      let version = ver.int(0)
      _ = try ver.next()
      let daily = try Query(db, "SELECT date('now')")
      guard try daily.next() else { throw ReadIssue.invalid }
      let day = daily.str(0)
      _ = try daily.next()
      let cfg = root.appendingPathComponent("config.toml")
      let cap =
        privateItem(cfg.path)
        ? (try? String(contentsOf: cfg, encoding: .utf8)).flatMap(Self.limit) : nil
      if var cached = cache, cached.date == day, version == revision {
        cached.ceiling = cap
        return cached
      }
      guard sqlite3_exec(db, "BEGIN", nil, nil, nil) == SQLITE_OK else {
        throw ReadIssue.inaccessible
      }
      defer { sqlite3_exec(db, "ROLLBACK", nil, nil, nil) }
      var s = Snapshot(date: day, ceiling: cap)
      let total = try Query(
        db, "SELECT sum(cost), sum(reserved), count(*) FROM requests WHERE day = date('now')")
      guard try total.next() else { throw ReadIssue.invalid }
      s.cost = total.num(0)
      s.reserved = total.num(1)
      s.requests = total.int(2)
      let rows = try Query(db, Self.sql)
      var index = [String: Int]()
      while try rows.next() {
        let model = rows.str(3)
        let service = rows.str(27)
        let prefix = service.isEmpty || service == "DeepSeek" ? "" : service + " · "
        let job = Job(
          id: rows.str(0), project: rows.str(1), state: rows.str(2),
          model: prefix
            + (["deepseek-flash": "Flash", "deepseek-v4-pro": "V4 Pro", "deepseek-chat": "Chat"][
              model] ?? model),
          created: rows.num(4), updated: rows.num(5), rounds: rows.int(6), edits: rows.int(7),
          questions: rows.int(8), answered: rows.int(9), limit: rows.num(10),
          remaining: sqlite3_column_type(rows.p, 11) == SQLITE_NULL ? nil : rows.int(11),
          workflow: rows.str(12), node: rows.str(13), failure: Job.failures[rows.str(14)] ?? "",
          requests: rows.int(15), cost: rows.num(16), reserved: rows.num(17), tokens: rows.int(18),
          held: rows.int(19), verified: rows.int(20), integration: rows.str(21),
          integratedAt: rows.num(22),
          event: Job.events[rows.str(23)] ?? Job.names[rows.str(23)] ?? "", eventAt: rows.num(24),
          startedAt: rows.num(25) > 0 ? rows.num(25) : nil,
          finishedAt: rows.num(26) > 0 ? rows.num(26) : nil)
        index[job.id] = s.jobs.count
        s.jobs.append(job)
      }
      let reservations = try Query(
        db,
        """
        SELECT job,n,day,reserved,json_extract(evidence,'$.state')='pending'
        FROM requests LEFT JOIN receipts USING(n) WHERE reserved>0 ORDER BY n
        """)
      while try reservations.next() {
        let job = reservations.str(0)
        guard let i = index[job], !s.jobs[i].active else { continue }
        s.jobs[i].reservations.append(
          Reservation(
            job: job, number: reservations.int(1), day: reservations.str(2),
            amount: reservations.num(3), pending: reservations.int(4) == 1))
      }
      let runs = try Query(db, Self.runs)
      while try runs.next() {
        guard let i = index[runs.str(0)] else { continue }
        let kind = runs.str(1)
        let label =
          [
            "supervised-ui": L("原生 UI", "Native UI"), "python-cli": "Python", "node-cli": "Node",
            "swiftpm": "Swift", "xcodebuild": "Xcode", "browser": L("浏览器", "Browser"),
          ][runs.str(2)] ?? ""
        let name =
          kind == "测试"
          ? (runs.str(3) == "focused" ? L("定向", "Focused") : L("全量", "Full"))
          : L(kind, ["编译": "Build", "复验": "Verify", "集成": "Integration"][kind] ?? kind)
        let entry = Run(
          label: name + (label.isEmpty ? "" : " · " + label),
          code: sqlite3_column_type(runs.p, 4) == SQLITE_NULL ? -1 : runs.int(4),
          count: runs.int(5), failed: runs.int(6), rollback: runs.int(7) == 1)
        s.jobs[i].checks.append(entry)
      }
      let events = try Query(
        db,
        """
        SELECT job,ts,event FROM (
          SELECT job,ts,event,n,row_number() OVER (PARTITION BY job ORDER BY n DESC) AS pos
          FROM logs
        ) WHERE pos <= 12 ORDER BY n DESC
        """)
      while try events.next() {
        guard let i = index[events.str(0)],
          let name = Job.events[events.str(2)] ?? Job.names[events.str(2)]
        else { continue }
        s.jobs[i].events.append(.init(time: events.num(1), name: name))
      }
      revision = version
      cache = s
      return s
    } catch {
      close()
      throw error
    }
  }

  static let latest = """
    SELECT *, row_number() OVER (PARTITION BY job ORDER BY updated DESC, key DESC) AS pos
    FROM integration_status
    """
  static let sql = """
    WITH charges AS (
      SELECT job,count(*) AS calls,sum(cost) AS spent,sum(reserved) AS frozen,sum(prompt+output) AS tokens,
        sum(json_extract(evidence,'$.state')='held') AS held,
        sum(json_extract(evidence,'$.state')='verified') AS complete
      FROM requests LEFT JOIN receipts USING(n) GROUP BY job
    ), integrations AS (\(latest))
    SELECT j.id,j.project,j.state,json_extract(data,'$.model'),j.created,j.updated,
      json_extract(data,'$.progress'),json_extract(data,'$.edit_count'),
      json_extract(data,'$.questions_asked'),json_extract(data,'$.questions_answered'),
      json_extract(data,'$.job_budget_cny'),json_extract(data,'$.remaining_seconds'),
      json_extract(data,'$.workflow_id'),json_extract(data,'$.node_id'),json_extract(data,'$.errors[0]'),
      calls,spent,frozen,tokens,held,complete,json_extract(i.summary,'$.status'),i.updated,l.event,l.ts,
      json_extract(data,'$.started_at'),json_extract(data,'$.finished_at'),json_extract(data,'$.provider_name')
    FROM jobs j LEFT JOIN charges c ON c.job=j.id
    LEFT JOIN integrations i ON i.job=j.id AND i.pos=1
    LEFT JOIN logs l ON l.n=(SELECT max(n) FROM logs WHERE job=j.id)
    ORDER BY j.created DESC,j.id
    """
  static let runs = """
    WITH integrations AS (\(latest)), runs(job,kind,seq,step,v) AS (
      SELECT j.id,'编译',1,x.key,x.value FROM jobs j,json_each(j.data,'$.builds') x
      UNION ALL SELECT j.id,'测试',2,x.key,x.value FROM jobs j,json_each(j.data,'$.tests') x
      UNION ALL SELECT j.id,'复验',3,x.key,x.value FROM jobs j,json_each(j.data,'$.clean_checks') x
      UNION ALL SELECT job,'集成',4,x.key,x.value FROM integrations i,json_each(i.summary,'$.checks') x WHERE i.pos=1
    )
    SELECT job,kind,json_extract(v,'$.runner'),json_extract(v,'$.phase'),
      json_extract(v,'$.exit_code'),json_extract(v,'$.tests_run'),json_array_length(v,'$.failed_cases'),
      json_extract(v,'$.rolled_back') FROM runs ORDER BY job,seq,step
    """
}
