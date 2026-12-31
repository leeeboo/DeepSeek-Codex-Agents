import SwiftUI
import NoteKit
#if os(iOS)
struct Editor: UIViewRepresentable {
    let notes: Notes
    func makeUIView(context: Context) -> UIButton { notes.retry }
    func updateUIView(_ view: UIButton, context: Context) {}
}
#else
struct Editor: NSViewRepresentable {
    let notes: Notes
    func makeNSView(context: Context) -> NSButton { notes.retry }
    func updateNSView(_ view: NSButton, context: Context) {}
}
#endif
@main struct Example: App {
    let notes = Notes()
    init() { notes.load("River") }
    var body: some Scene { WindowGroup { Editor(notes: notes).frame(width: 200, height: 60) } }
}
