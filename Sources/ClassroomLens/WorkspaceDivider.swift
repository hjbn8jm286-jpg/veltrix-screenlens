import SwiftUI
import AppKit

/// Geometry changes invalidate this layout subtree rather than the recording toolbar and workspace root.
struct ResizablePaneSize<Content: View>: View {
    let saved: CGFloat
    let range: ClosedRange<CGFloat>
    let persist: (CGFloat) -> Void
    @ViewBuilder let content: (CGFloat, @escaping (CGFloat, Bool) -> Void) -> Content
    @State private var transient: CGFloat?
    var body: some View {
        content(min(range.upperBound,max(range.lowerBound,transient ?? saved))) { proposed, ended in
            let clamped=min(range.upperBound,max(range.lowerBound,proposed))
            var transaction=Transaction(animation:nil); transaction.disablesAnimations=true
            withTransaction(transaction) {
                if ended { if saved != clamped { persist(clamped) }; transient=nil }
                else if transient != clamped { transient=clamped }
            }
        }
    }
}

/// Drag coordinates stay in the window's coordinate space as the divider itself moves.
struct WorkspaceDivider: NSViewRepresentable {
    enum Direction { case width, height }
    let direction: Direction
    let value: CGFloat
    var apply: (CGFloat, Bool) -> Void

    func makeNSView(context: Context) -> Handle { Handle() }
    func updateNSView(_ handle: Handle, context: Context) {
        handle.direction = direction
        handle.value = value
        handle.apply = apply
        let label = L(direction == .width ? "拖动调整笔记宽度" : "拖动调整上下工作区高度")
        handle.toolTip = label
        handle.setAccessibilityLabel(label)
        handle.setAccessibilityValue(NSNumber(value: Double(value)))
    }

    final class Handle: NSView {
        var direction: Direction = .width
        var value: CGFloat = 0
        var apply: ((CGFloat, Bool) -> Void)?
        private var dragged = false
        private var queued: CGFloat?
        private var flushPending = false
        private var dragID: UInt = 0
        private var start: (point: NSPoint, value: CGFloat)?
        override init(frame: NSRect) {
            super.init(frame: frame)
            setAccessibilityElement(true)
            setAccessibilityRole(.splitter)
        }
        required init?(coder: NSCoder) { nil }
        override func resetCursorRects() {
            super.resetCursorRects()
            addCursorRect(bounds, cursor: direction == .width ? .resizeLeftRight : .resizeUpDown)
        }
        override func draw(_ dirtyRect: NSRect) {
            NSColor.separatorColor.setFill()
            let vertical = direction == .width
            NSBezierPath(rect: vertical ? NSRect(x: bounds.midX - 0.5, y: 0, width: 1, height: bounds.height)
                : NSRect(x: 0, y: bounds.midY - 0.5, width: bounds.width, height: 1)).fill()
            NSColor.secondaryLabelColor.setFill()
            let grip = vertical ? NSRect(x: bounds.midX - 1.5, y: bounds.midY - 10, width: 3, height: 20)
                : NSRect(x: bounds.midX - 10, y: bounds.midY - 1.5, width: 20, height: 3)
            NSBezierPath(roundedRect: grip, xRadius: 1.5, yRadius: 1.5).fill()
        }
        override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
        override func mouseDown(with event: NSEvent) { dragID &+= 1; queued=nil;flushPending=false;dragged = false; start = (event.locationInWindow, value) }
        override func mouseDragged(with event: NSEvent) { resize(event, ended: false);dragged=true }
        override func mouseUp(with event: NSEvent) { resize(event, ended: true); start = nil }
        private func resize(_ event: NSEvent, ended: Bool) {
            guard let start else { return }
            let point = event.locationInWindow
            let delta = direction == .width ? start.point.x - point.x : start.point.y - point.y
            guard dragged || delta != 0 else { return }
            let next=start.value+delta
            if ended || !dragged {
                if ended { dragID &+= 1; queued=nil; flushPending=false }
                apply?(next,ended)
            } else {
                queued=next
                guard !flushPending else{return}
                flushPending=true
                let id=dragID
                RunLoop.main.perform(inModes:[.common]) { [weak self] in
                    guard let self, dragID==id else{return}
                    flushPending=false
                    if let queued { self.queued=nil;apply?(queued,false) }
                }
            }
        }
        override func accessibilityPerformIncrement() -> Bool { apply?(value + 20, true); return true }
        override func accessibilityPerformDecrement() -> Bool { apply?(value - 20, true); return true }
    }
}
