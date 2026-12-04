import AppKit

/// Present the existing classroom on its current display without a Spaces transition.
@MainActor final class ClassroomFullScreen {
    static let shared = ClassroomFullScreen()
    private weak var window: NSWindow?
    private weak var previousResponder: NSResponder?
    private var previousFrame = NSRect.zero
    private var previousMask: NSWindow.StyleMask = []
    private var previousPresentation: NSApplication.PresentationOptions = []
    private var native = false
    private var closeObserver: NSObjectProtocol?

    private var escapeMonitor: Any?

    func manages(_ target: NSWindow) -> Bool { window === target }

    func enter(_ target: NSWindow, onEscape: @escaping () -> Void) {
        guard window == nil, let screen = target.screen else { return }
        window = target
        native = target.styleMask.contains(.fullScreen)
        escapeMonitor = NSEvent.addLocalMonitorForEvents(matching:.keyDown) { [weak target] event in
            guard let target, event.keyCode == 53, target.attachedSheet == nil,
                  event.window === target || (event.window == nil && NSApp.keyWindow === target),
                  (target.firstResponder as? NSTextView)?.hasMarkedText() != true else { return event }
            onEscape()
            return nil
        }
        closeObserver = NotificationCenter.default.addObserver(forName: NSWindow.willCloseNotification, object: target, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.exit() }
        }
        guard !native else { return }
        previousResponder = target.firstResponder
        previousFrame = target.frame
        previousMask = target.styleMask
        previousPresentation = NSApp.presentationOptions
        var presentation = previousPresentation
        if !presentation.contains(.hideDock) { presentation.insert(.autoHideDock) }
        if !presentation.contains(.hideMenuBar) { presentation.insert(.autoHideMenuBar) }
        NSApp.presentationOptions = presentation
        target.styleMask = [.borderless,.resizable]
        target.setFrame(screen.frame, display:true, animate:false)
        NSApp.activate()
        target.makeKeyAndOrderFront(nil)
        target.makeFirstResponder(target.contentView)
    }

    func exit() {
        guard let target = window else { return }
        window = nil
        if let escapeMonitor { NSEvent.removeMonitor(escapeMonitor); self.escapeMonitor=nil }
        if let closeObserver { NotificationCenter.default.removeObserver(closeObserver); self.closeObserver=nil }
        if native {
            native = false
            if target.styleMask.contains(.fullScreen) { target.toggleFullScreen(nil) }
            return
        }
        NSApp.presentationOptions = previousPresentation
        target.styleMask = previousMask
        target.setFrame(previousFrame, display:true, animate:false)
        if let previousResponder { target.makeFirstResponder(previousResponder) }
        previousResponder=nil
    }
}
