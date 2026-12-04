import SwiftUI

struct ScreenWallRouting: Equatable {
    static let maximum = 9
    static let gridMode = "多画面"
    private(set) var sources = [1, 2, 3, 4]
    var slots: ClosedRange<Int> { 1...sources.count }
    var canAdd: Bool { sources.count < Self.maximum }

    @discardableResult mutating func add() -> Int? {
        guard canAdd else { return nil }
        let slot = sources.count + 1
        sources.append(slot)
        return slot
    }

    func origin(of slot: Int) -> Int {
        var current = slot
        while sources[current - 1] != current { current = sources[current - 1] }
        return current
    }

    func canRoute(_ slot: Int, to source: Int) -> Bool {
        guard slots.contains(slot), slots.contains(source) else { return false }
        if slot == source { return true }
        var current = source
        while current != slot {
            let next = sources[current - 1]
            if next == current { return true }
            current = next
        }
        return false
    }

    mutating func route(_ slot: Int, to source: Int) {
        guard canRoute(slot, to: source) else { return }
        sources[slot - 1] = source
    }

    static func single(_ mode: String) -> Int? {
        guard mode.hasPrefix("画面") else { return nil }
        return Int(mode.dropFirst(2))
    }
}

struct ScreenWallControls: View {
    @Binding var wall: ScreenWallRouting
    @Binding var mode: String

    var body: some View {
        HStack(spacing: 8) {
            Picker("画面布局", selection: $mode) {
                Text("多画面").tag(ScreenWallRouting.gridMode)
                ForEach(["上下双画面", "左右双画面"], id: \.self) { Text(LocalizedStringKey($0)).tag($0) }
                ForEach(wall.slots, id: \.self) { slot in
                    Text(L("画面\(slot)")).tag("画面\(slot)")
                }
            }.labelsHidden().pickerStyle(.menu).fixedSize()
            Button {
                if wall.add() != nil { mode = ScreenWallRouting.gridMode }
            } label: { Label("添加画面", systemImage: "plus") }
            .disabled(!wall.canAdd)
            .help("最多九个画面")
        }
    }
}

struct ScreenSourcePicker: View {
    @Binding var wall: ScreenWallRouting
    let slot: Int
    var connect: (() -> Void)? = nil
    var body: some View {
        Menu {
            if let connect { Button("连接独立设备…") { wall.route(slot, to: slot); connect() }; Divider() }
            Picker("画面来源", selection: Binding(
                get: { wall.sources[slot - 1] }, set: { wall.route(slot, to: $0) }
            )) {
                Text("独立设备").tag(slot)
                ForEach(wall.slots.filter { $0 != slot && wall.canRoute(slot, to: $0) }, id: \.self) { other in
                    Text(String(format: L("同步画面 %d"), other)).tag(other)
                }
            }
        } label: {
            Image(systemName: wall.sources[slot - 1] == slot ? "video" : "link")
        }
        .fixedSize()
        .accessibilityLabel(String(format: L("画面 %d 的来源"), slot))
        .help("连接独立设备，或同步另一个画面")
    }
}

/// Grid tiles update their backing layers directly. A shared frame can be presented
/// in multiple tiles without decoding or rendering their SwiftUI controls again.
import Combine
import QuartzCore

#if os(macOS)
typealias WallRepresentable = NSViewRepresentable
#else
typealias WallRepresentable = UIViewRepresentable
#endif

struct WallPixels: WallRepresentable {
    let owner: ObjectIdentifier
    let image: () -> CGImage?
    let changes: AnyPublisher<CGImage?, Never>

    final class Coordinator {
        var owner: ObjectIdentifier?
        var subscription: AnyCancellable?
        func update(_ layer: CALayer, view: WallPixels) {
            func show(_ image: CGImage?) {
                CATransaction.begin()
                CATransaction.setDisableActions(true)
                layer.contentsGravity = .resizeAspect
                layer.contents = image
                CATransaction.commit()
            }
            if owner != view.owner {
                subscription?.cancel()
                owner = view.owner
                subscription = view.changes.sink(receiveValue: show)
            }
            show(view.image())
        }
    }

    func makeCoordinator() -> Coordinator { Coordinator() }
    #if os(macOS)
    func makeNSView(context: Context) -> NSView {
        let view = NSView()
        view.wantsLayer = true
        view.layer = CALayer()
        return view
    }
    func updateNSView(_ view: NSView, context: Context) {
        if let layer = view.layer { context.coordinator.update(layer, view: self) }
    }
    #else
    func makeUIView(context: Context) -> UIView {
        let view = UIView()
        view.isUserInteractionEnabled = false
        return view
    }
    func updateUIView(_ view: UIView, context: Context) { context.coordinator.update(view.layer, view: self) }
    #endif
}
