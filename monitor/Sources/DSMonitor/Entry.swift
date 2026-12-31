import AppKit
import ServiceManagement

@main
struct Entry {
  @MainActor static func main() {
    if CommandLine.arguments.dropFirst().elementsEqual(["--login-status"]) {
      print(SMAppService.mainApp.status == .enabled ? "login=true" : "login=false")
      return
    }
    let application = NSApplication.shared
    let delegate = Delegate()
    application.setActivationPolicy(.accessory)
    application.delegate = delegate
    withExtendedLifetime(delegate) { application.run() }
  }
}
