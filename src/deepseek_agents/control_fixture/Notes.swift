#if os(iOS)
import UIKit
#else
import AppKit
#endif

@MainActor public final class Notes: NSObject {
    public private(set) var selection = ""
    public private(set) var state = "Empty"
    public private(set) var taps = 0
    #if os(iOS)
    public let retry = UIButton(type: .system)
    #else
    public let retry = NSButton(frame: NSRect(x: 0, y: 0, width: 180, height: 44))
    #endif
    public override init() {
        super.init()
        #if os(iOS)
        retry.setTitle("Retry", for: .normal)
        retry.addAction(UIAction { [weak self] _ in self?.recover() }, for: .touchUpInside)
        #else
        retry.title = "Retry"
        retry.target = self
        retry.action = #selector(recover)
        #endif
    }
    public func load(_ value: String) {
        selection = value
        state = "Retry import"
    }
    @objc public func recover() {
        taps += 1
        state = "Selected: " + selection
        #if os(iOS)
        retry.setTitle(state, for: .normal)
        #else
        retry.title = state
        #endif
    }
}
