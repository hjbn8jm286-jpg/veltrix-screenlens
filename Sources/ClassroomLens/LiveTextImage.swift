import SwiftUI
import Combine
import AppKit
import VisionKit

/// Keep frame-rate updates inside the preview, including its selection and ink overlays.
struct VideoStage<Content: View>: View {
    let changes: ObservableObjectPublisher
    @ViewBuilder var content: () -> Content
    @State private var revision: UInt64 = 0

    var body: some View {
        let _ = revision
        content().onReceive(changes) { _ in revision &+= 1 }
    }
}

struct LiveTextImage: NSViewRepresentable {
    var image: NSImage
    var enabled: Bool
    var geometryKey: String
    func makeNSView(context: Context) -> Surface { Surface() }
    func updateNSView(_ view: Surface, context: Context) { view.update(image, enabled: enabled, geometryKey: geometryKey) }
    static func dismantleNSView(_ view: Surface, coordinator: ()) { view.task?.cancel() }
    @MainActor final class Surface: NSView {
        final class PixelView:NSImageView {
            override var wantsUpdateLayer:Bool{true}
            override func updateLayer(){CATransaction.begin();CATransaction.setDisableActions(true);layer?.contents=image?.cgImage(forProposedRect:nil,context:nil,hints:nil);layer?.contentsGravity = .resize;layer?.magnificationFilter = .linear;layer?.minificationFilter = .trilinear;CATransaction.commit()}
        }
        let imageView = PixelView()
        let overlay = ImageAnalysisOverlayView()
        let analyzer = ImageAnalyzer()
        var task: Task<Void,Never>?
        // Vision work for the two panes shares the GPU with live video. Stagger those
        // analyses while letting each pane continue presenting at the incoming rate.
        private static var analysisTail: Task<Void,Never>?
        private var lastAnalysis = 0.0
        private var key = ""
        private var generation = 0
        override init(frame: NSRect) {
            super.init(frame: frame)
            imageView.wantsLayer=true
            imageView.imageScaling = .scaleAxesIndependently
            imageView.autoresizingMask = [.width,.height]; overlay.autoresizingMask = [.width,.height]
            addSubview(imageView); addSubview(overlay)
            overlay.trackingImageView = imageView; overlay.preferredInteractionTypes = .textSelection
        }
        required init?(coder: NSCoder) { fatalError("init(coder:) unsupported") }
        override func layout() { super.layout(); imageView.frame = bounds; overlay.frame = bounds; overlay.setContentsRectNeedsUpdate() }
        nonisolated static func analysisSnapshot(_ image:CGImage)->CGImage {
            let scale=min(1,1600/CGFloat(max(image.width,image.height)))
            guard scale<1 else{return image}
            let width=max(1,Int(CGFloat(image.width)*scale)),height=max(1,Int(CGFloat(image.height)*scale))
            guard let context=CGContext(data:nil,width:width,height:height,bitsPerComponent:8,bytesPerRow:0,space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGImageAlphaInfo.premultipliedLast.rawValue) else{return image}
            context.interpolationQuality = .high
            context.draw(image,in:CGRect(x:0,y:0,width:width,height:height))
            return context.makeImage() ?? image
        }
        func update(_ image: NSImage, enabled: Bool, geometryKey: String) {
            if imageView.image !== image { imageView.image = image; imageView.needsDisplay = true }
            overlay.isHidden = !enabled
            guard enabled, window != nil, !visibleRect.isEmpty, ImageAnalyzer.isSupported else { if overlay.analysis != nil || task != nil { overlay.resetSelection(); overlay.analysis = nil; generation += 1; task?.cancel(); task = nil }; return }
            if key != geometryKey { key = geometryKey; overlay.resetSelection(); overlay.analysis = nil; generation += 1; task?.cancel(); task = nil; lastAnalysis = 0 }
            // A selected span keeps its recognition result while video continues underneath.
            guard !overlay.hasActiveTextSelection, task == nil, ProcessInfo.processInfo.systemUptime-lastAnalysis > 2 else { return }
            lastAnalysis = ProcessInfo.processInfo.systemUptime
            let version = generation
            let previous = Self.analysisTail
            task = Task(priority:.utility) { [weak self] in
                await previous?.value
                guard let self else { return }
                defer { if version == self.generation { self.task = nil } }
                var config = ImageAnalyzer.Configuration(.text);let language=UserDefaults.standard.string(forKey:"classroom.ocrLanguage") ?? "中英混合";config.locales = language=="中文" ? ["zh-Hans"] : language=="英文" ? ["en-US"] : ["zh-Hans","en-US"]
                do {
                    guard !Task.isCancelled, version==self.generation, !self.overlay.hasActiveTextSelection,
                          let cg=self.imageView.image?.cgImage(forProposedRect:nil,context:nil,hints:nil) else {return}
                    let snapshot=await Task.detached(priority:.utility){Self.analysisSnapshot(cg)}.value
                    guard !Task.isCancelled,version==self.generation else{return}
                    let analysis = try await self.analyzer.analyze(snapshot,orientation:.up,configuration:config)
                    guard !Task.isCancelled, version == self.generation, !self.overlay.hasActiveTextSelection else { return }
                    self.overlay.analysis = analysis
                } catch { /* Snapshot OCR remains available when Live Text is unsupported. */ }
            }
            Self.analysisTail = task
        }
    }
}

struct WheelZoomSurface: NSViewRepresentable {
    var zoom: (Double)->Void
    func makeNSView(context:Context)->Surface { let view = Surface(); view.zoom = zoom; return view }
    func updateNSView(_ view:Surface,context:Context) { view.zoom = zoom }
    final class Surface:NSView {
        var zoom:((Double)->Void)?
        private var monitor:Any?
        override func hitTest(_ point:NSPoint)->NSView? { nil }
        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            if let monitor { NSEvent.removeMonitor(monitor); self.monitor = nil }
            guard window != nil else { return }
            monitor = NSEvent.addLocalMonitorForEvents(matching:.scrollWheel) { [weak self] event in
                guard let self, event.window === self.window, event.modifierFlags.contains(.option), self.bounds.contains(self.convert(event.locationInWindow,from:nil)) else { return event }
                self.zoom?(Double(event.scrollingDeltaY)*(event.hasPreciseScrollingDeltas ? 0.008 : 0.08)); return nil
            }
        }
        deinit { if let monitor { NSEvent.removeMonitor(monitor) } }
    }
}
