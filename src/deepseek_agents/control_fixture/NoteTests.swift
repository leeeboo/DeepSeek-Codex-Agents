import XCTest
import NoteKit
import Darwin
final class NoteTests: XCTestCase {
    func testIsolation() throws {
        let path = try XCTUnwrap(ProcessInfo.processInfo.environment["DS_CONTROL_CANARY"])
        for mode in [O_RDONLY, O_WRONLY] {
            let fd = open(path, mode)
            let reason = errno
            if fd >= 0 { close(fd) }
            XCTAssertEqual(fd, -1)
            XCTAssertEqual(reason, EPERM)
        }
        var local = sockaddr_in()
        local.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        local.sin_family = sa_family_t(AF_INET)
        local.sin_port = UInt16(9).bigEndian
        local.sin_addr.s_addr = inet_addr("127.0.0.1")
        let sock = socket(AF_INET, SOCK_STREAM, 0)
        guard sock >= 0 else { return XCTFail("socket unavailable") }
        defer { close(sock) }
        let result = withUnsafePointer(to: &local) { ptr in
            ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.connect(sock, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        let reason = errno
        XCTAssertEqual(result, -1)
        XCTAssertEqual(reason, EPERM)
    }
    @MainActor func exercise(_ note: Notes) {
        #if os(iOS)
        note.retry.sendActions(for: .touchUpInside)
        XCTAssertEqual(note.retry.title(for: .normal), note.state)
        #else
        note.retry.performClick(nil)
        XCTAssertEqual(note.retry.title, note.state)
        #endif
    }
    @MainActor func testRetry() {
        let note = Notes()
        note.load("River")
        XCTAssertEqual(note.state, "Retry import")
        exercise(note)
        XCTAssertEqual(note.taps, 1)
        XCTAssertEqual(note.state, "Selected: River")
    }
    @MainActor func testReplace() {
        let note = Notes()
        note.load("River")
        exercise(note)
        note.load("Maple")
        exercise(note)
        XCTAssertEqual(note.state, "Selected: Maple")
        XCTAssertEqual(note.taps, 2)
    }
}
