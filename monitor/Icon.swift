// Local build utility. Draw the same signal motif used in the window header.
import AppKit

let output = URL(fileURLWithPath: CommandLine.arguments[1])
for size in [16, 32, 128, 256, 512] {
  for scale in [1, 2] {
    let edge = size * scale
    let bitmap = NSBitmapImageRep(
      bitmapDataPlanes: nil, pixelsWide: edge, pixelsHigh: edge,
      bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
      colorSpaceName: .deviceRGB,
      bytesPerRow: 0, bitsPerPixel: 0)!
    let ctx = NSGraphicsContext(bitmapImageRep: bitmap)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = ctx
    ctx.cgContext.scaleBy(x: CGFloat(edge) / 1024, y: CGFloat(edge) / 1024)
    let box = NSBezierPath(
      roundedRect: NSRect(x: 96, y: 96, width: 832, height: 832), xRadius: 196, yRadius: 196)
    let colors = NSGradient(
      starting: NSColor(red: 0.15, green: 0.60, blue: 1, alpha: 1),
      ending: NSColor(red: 0.26, green: 0.18, blue: 0.80, alpha: 1))!
    colors.draw(in: box, angle: -65)
    NSColor.white.setStroke()
    let path = NSBezierPath()
    path.lineCapStyle = .round
    path.lineJoinStyle = .round
    path.lineWidth = 62
    path.move(to: NSPoint(x: 223, y: 500))
    for (x, y) in [(330, 500), (411, 727), (540, 310), (632, 605), (693, 500), (799, 500)] {
      path.line(to: NSPoint(x: x, y: y))
    }
    path.stroke()
    NSGraphicsContext.restoreGraphicsState()
    let name = "icon_\(size)x\(size)" + (scale == 2 ? "@2x" : "") + ".png"
    try bitmap.representation(using: .png, properties: [:])!.write(
      to: output.appendingPathComponent(name))
  }
}
