import AppKit
import SwiftUI

/// Only the most recently opened or answered card handles Return in its window.
struct QuestionReturnKey: NSViewRepresentable {
    var enabled: Bool
    var interaction: Int
    var action: () -> Bool

    func makeNSView(context: Context) -> Surface { Surface() }

    func updateNSView(_ view: Surface, context: Context) {
        view.action = action
        let interacted = view.interaction != interaction
        let activated = enabled && (!view.enabled || interacted)
        view.enabled = enabled
        view.interaction = interaction
        if !enabled { view.releaseKeys() }
        else if activated { view.claimKeys(afterInteraction: interacted) }
    }

    final class Surface: NSView {
        private static let owners = NSMapTable<NSWindow, Surface>.weakToWeakObjects()
        var enabled = false
        var interaction = 0
        var action: (() -> Bool)?
        private var monitor: Any?

        override var acceptsFirstResponder: Bool { true }
        override var canBecomeKeyView: Bool { false }

        override func hitTest(_ point: NSPoint) -> NSView? { nil }

        func releaseKeys() {
            if let window, Self.owners.object(forKey: window) === self {
                Self.owners.removeObject(forKey: window)
            }
            if let monitor { NSEvent.removeMonitor(monitor); self.monitor = nil }
        }

        func claimKeys(afterInteraction: Bool = false) {
            guard let window else { return }
            // macOS may leave a field editor active after a checkbox click when keyboard
            // navigation is off. Transfer Return to the card only after an explicit action.
            let editing = (window.firstResponder as? NSTextView)?.isEditable == true ||
                (window.firstResponder as? NSTextField)?.isEditable == true
            if afterInteraction && editing {
                window.makeFirstResponder(self)
            }
            Self.owners.object(forKey: window)?.releaseKeys()
            Self.owners.setObject(self, forKey: window)
            monitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
                guard let self, let window = self.window, !self.isHiddenOrHasHiddenAncestor,
                      event.window === window, NSApp.keyWindow === window,
                      window.attachedSheet == nil, NSApp.modalWindow == nil,
                      [36, 76].contains(Int(event.keyCode)),
                      event.modifierFlags.intersection([.command, .option, .control, .shift]).isEmpty
                else { return event }
                if let editor = window.firstResponder as? NSTextView, editor.isEditable { return event }
                if let field = window.firstResponder as? NSTextField, field.isEditable { return event }
                if window.firstResponder is ShortcutCaptureField { return event }
                if event.isARepeat { return nil }
                return self.action?() == true ? nil : event
            }
        }

        override func viewWillMove(toWindow newWindow: NSWindow?) {
            releaseKeys()
            super.viewWillMove(toWindow: newWindow)
        }

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            if enabled { claimKeys() }
        }

        deinit { if let monitor { NSEvent.removeMonitor(monitor) } }
    }
}
