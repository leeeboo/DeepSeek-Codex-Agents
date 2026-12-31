import AppKit

struct StatusGlyph: Equatable {
  enum Tone {
    case normal, warning, critical

    var ink: NSColor { self == .critical ? .white : .black }

    // Opaque fills keep alert text legible independent of wallpaper and menu bar tint.
    var background: NSColor? {
      switch self {
      case .normal: return nil
      case .warning: return NSColor(srgbRed: 1, green: 0.79, blue: 0.2, alpha: 1)
      case .critical: return NSColor(srgbRed: 0.66, green: 0.06, blue: 0.16, alpha: 1)
      }
    }
  }

  let running: Int
  let tone: Tone

  init(_ snapshot: Snapshot, now: Double, offline: Bool) {
    running = offline ? 0 : snapshot.running
    if offline || (snapshot.ratio ?? 0) >= 1 || snapshot.jobs.contains(where: { $0.critical(now) })
    {
      tone = .critical
    } else if snapshot.warning || snapshot.jobs.contains(where: { $0.waiting || $0.unreadBilling })
    {
      tone = .warning
    } else {
      tone = .normal
    }
  }

  var digits: String { running == 0 ? "" : running > 99 ? "99+" : String(running) }

  var label: String { running == 0 ? "DS" : "DS \(digits)" }

  func image() -> NSImage {
    let text = label as NSString
    let attributes: [NSAttributedString.Key: Any] = [
      .font: NSFont.monospacedDigitSystemFont(
        ofSize: 12, weight: tone == .normal ? .semibold : .bold),
      .foregroundColor: tone.ink,
    ]
    let bounds = text.size(withAttributes: attributes)
    let padding: CGFloat = tone == .normal ? 0 : 6
    let size = NSSize(width: max(18, ceil(bounds.width)) + padding, height: 18)
    let image = NSImage(size: size, flipped: false) { rect in
      if let fill = tone.background {
        let badge = NSBezierPath(roundedRect: rect, xRadius: 5, yRadius: 5)
        fill.setFill()
        badge.fill()
        tone.ink.withAlphaComponent(0.24).setStroke()
        badge.lineWidth = 1
        badge.stroke()
      }
      text.draw(
        at: NSPoint(x: rect.midX - bounds.width / 2, y: rect.midY - bounds.height / 2),
        withAttributes: attributes)
      return true
    }
    image.isTemplate = tone == .normal
    return image
  }
}
