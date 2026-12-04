import SwiftUI
import Combine
import VideoToolbox
import AVFoundation
import Vision
import ImageIO
import AppKit
import Darwin
import CoreImage.CIFilterBuiltins

#if !SCREENLENS_CHECKS
@main struct ClassroomLensApp: App {
    @NSApplicationDelegateAdaptor(AppLifecycle.self) var lifecycle
    @AppStorage("classroom.language") private var appLanguage="zh-Hans"
    init() {
        // A closed media socket must return EPIPE to the transport so it can reconnect.
        // The default SIGPIPE disposition terminates the entire macOS app.
        signal(SIGPIPE, SIG_IGN)
    }
    var body: some Scene { Window(L("课堂扩屏"), id: "main") { DualClassroomView().environment(\.locale,Locale(identifier:appLanguage)) }.defaultSize(width: 1440, height: 810).commands { ClassroomCommands() } }
}

#endif

struct InkStroke {
    var points: [CGPoint]
    var color: NSColor
    var width: CGFloat
}

final class Camera: NSObject, ObservableObject, AVCaptureVideoDataOutputSampleBufferDelegate {
    let session = AVCaptureSession()
    let slot:Int
    let link:NearbyLink
    var captionPort: CaptionAudioPort? {remoteSource ? (remoteKind == "apple" ? link.captionAudio : android.captionAudio) : nil}
    let android:AndroidReceiver
    init(slot:Int=1, nearbyLabel:String?=nil){self.slot=slot;link=NearbyLink(label:nearbyLabel ?? "画面\(slot)");android=AndroidReceiver(port:UInt16(49777 + slot),label:"画面\(slot)");super.init()}
    @Published var remoteSource = false
    @Published var remoteKind = ""
    @Published var remoteName = "无线设备"
    private lazy var remoteFrames=LatestFrameWorker<(Data,Bool,CMTime)>(queue:DispatchQueue(label:"classroom.decode.\(slot)",qos:.userInteractive)){[weak self] packet in self?.decodeRemote(packet.0,apple:packet.1,hostTime:packet.2)}
    private lazy var remotePresentation=LatestFrameWorker<(CGImage,Bool,CMTime)>(queue:.main){[weak self] packet in self?.presentRemote(packet.0,apple:packet.1,hostTime:packet.2)}
    private func decodeRemote(_ data:Data,apple:Bool,hostTime:CMTime){
        guard let source=CGImageSourceCreateWithData(data as CFData,nil),let properties=CGImageSourceCopyPropertiesAtIndex(source,0,nil) as? [CFString:Any],let width=properties[kCGImagePropertyPixelWidth] as? Int,let height=properties[kCGImagePropertyPixelHeight] as? Int,width>0,height>0,width<=8192,height<=8192,width*height<=34_000_000,
              let raw=CGImageSourceCreateImageAtIndex(source,0,[kCGImageSourceShouldCacheImmediately:true] as CFDictionary) else{return}
        let orientation=CGImagePropertyOrientation(rawValue:(properties[kCGImagePropertyOrientation] as? UInt32) ?? 1) ?? .up
        if orientation == .up {remotePresentation.submit((raw,apple,hostTime));return}
        let oriented=CIImage(cgImage:raw).oriented(orientation)
        if let image=context.createCGImage(oriented,from:oriented.extent){remotePresentation.submit((image,apple,hostTime))}
    }
    @Published var realtimeStatus=""
    private var rateStart=ProcessInfo.processInfo.systemUptime
    private var rateCount=0
    private var deliveryTime=0.0
    private func presentRemote(_ image:CGImage,apple:Bool,hostTime:CMTime){
        guard apple ? !link.connected.isEmpty:android.connected else{return}
        let kind=apple ? "apple":"android"
        guard remoteKind.isEmpty || remoteKind==kind else{return}
        let name=apple ? link.connected.first?.displayName ?? "Apple设备":android.deviceName
        // A final legacy JPEG can still be decoding when the first video frame arrives.
        if remoteSource, remoteKind == kind, frameHostTime.isValid, hostTime < frameHostTime { return }
        if remoteKind != kind{remoteKind=kind}
        if remoteName != name{remoteName=name}
        if !remoteSource || frame?.size != NSSize(width:image.width,height:image.height){cancelDetection();crop=nil;corners=[];strokes=[];clearRepair()}
        if !remoteSource {
            allowLightForThisSession=false
            remoteSource=true
            queue.async {
                self.ignoreLocalFrames=true;self.captureAllowsLight=false
                if self.session.isRunning { self.session.stopRunning() }
            }
        }
        guard !frozen else{return}
        let now=ProcessInfo.processInfo.systemUptime
        rateCount += 1;deliveryTime += max(0,CMTimeSubtract(CMClockGetTime(CMClockGetHostTimeClock()),hostTime).seconds)
        if now-rateStart>=1 {
            realtimeStatus=String(format:"实收 %.1f 帧/秒 · 解码交付 %.0f 毫秒",Double(rateCount)/(now-rateStart),deliveryTime/Double(rateCount)*1000)
            rateStart=now;rateCount=0;deliveryTime=0
        }
        RealtimeActivity.shared.begin(slot)
        frameHostTime=hostTime
        frame=NSImage(cgImage:image,size:NSSize(width:image.width,height:image.height))
        let dimensions="无线输入 \(image.width) × \(image.height)"
        if resolution != dimensions{resolution=dimensions}
    }
    func receiveMeeting(name:String,image:CGImage?) {
        if let image {
            if remoteKind != "meeting" {
                remoteKind="meeting"; remoteSource=true; remoteName=name; frozen=false
                crop=nil; corners=[]; strokes=[]; clearRepair(); cancelDetection()
                queue.async { self.ignoreLocalFrames=true; if self.session.isRunning{self.session.stopRunning()} }
            }
            guard !frozen else{return}
            frameHostTime=CMClockGetTime(CMClockGetHostTimeClock())
            frame=NSImage(cgImage:image,size:NSSize(width:image.width,height:image.height))
            let size="\(image.width) × \(image.height)";if resolution != size{resolution=size}
        } else if remoteKind=="meeting" {
            remoteKind="";remoteSource=false;frame=nil;resolution="等待设备";resumeLocalFallback()
        }
    }
    deinit{RealtimeActivity.shared.end(slot)}
    private var nearbyConfigured = false
    func setupNearby() {
        guard !nearbyConfigured else { return }
        nearbyConfigured = true
        link.requestCameraWhenConnected = true
        android.discoverCameras()
        // Initialize both workers on the main thread before networking calls them concurrently.
        let frames=remoteFrames
        _ = remotePresentation
        let presentation = remotePresentation
        func videoHandler(apple: Bool) -> (Data) -> Bool {
            LiveVideoDecoder.handler(label: "classroom.video.display.\(slot).\(apple)") { image, arrival in
                presentation.submit((image, apple, arrival))
            }
        }
        link.onVideoFrame = videoHandler(apple: true)
        android.onVideoFrame = videoHandler(apple: false)
        link.onFrame = {frames.submit(($0,true,CMClockGetTime(CMClockGetHostTimeClock())))}
        android.onFrame = {frames.submit(($0,false,CMClockGetTime(CMClockGetHostTimeClock())))}
        android.onDisconnect = { [weak self] in guard let self, self.remoteKind == "android" else { return }; self.remoteSource = false; RealtimeActivity.shared.end(self.slot); self.resumeLocalFallback(); self.remoteKind = ""; self.crop = nil; self.corners = []; self.strokes = []; self.clearRepair(); if !self.frozen{self.frame=nil;self.resolution="等待设备"};self.message="安卓连接已断开，请重新连接发射端" }
        link.onDisconnect = { [weak self] in guard let self, self.remoteKind == "apple", self.link.connected.isEmpty else { return }; self.remoteKind = ""; self.remoteSource = false; RealtimeActivity.shared.end(self.slot); self.resumeLocalFallback(); self.crop = nil; self.corners = []; self.clearRepair(); self.strokes = []; if !self.frozen{self.frame=nil;self.resolution="等待设备"}; self.message = "无线连接已断开，请重新连接发射端" }
        link.start()
    }
    private let queue = DispatchQueue(label: "classroom.capture",qos:.userInteractive)
    private let context = CIContext()
    private var ignoreLocalFrames=false
    private var nextLightCheck = 0.0
    private static let edgeLightHint = "系统边缘补光已开启。请在屏幕补光菜单关闭系统效果，或允许本次补光。"
    private static let lightPauseKey = "classroom.camera.pausedForEdgeLight"
    private static let lightPauseHint = "为避免再次亮起光圈，已暂停自动打开相机。关闭系统边缘补光后，请在画面来源重新选择相机。"
    private func rememberUnexpectedLight() {
        UserDefaults.standard.set(true,forKey:Self.lightPauseKey)
    }
    private var allowLightForThisSession = false
    private var captureAllowsLight = false
    func allowSystemLight() {
        allowLightForThisSession = true
        if !remoteSource { selectDevice(selectedDevice.isEmpty ? AVCaptureDevice.default(for:.video)?.uniqueID ?? "" : selectedDevice) }
        AVCaptureDevice.showSystemUserInterface(.videoEffects)
    }
    func checkSystemLight() {
        allowLightForThisSession = false
        queue.async { self.captureAllowsLight=false }
        AVCaptureDevice.showSystemUserInterface(.videoEffects)
    }
    private var localFrozen=false
    // Capture callbacks arrive serially, so this worker is initialized on the capture queue.
    private lazy var localPresentation = LatestFrameWorker<(CGImage, CMTime, String)>(queue: .main) { [weak self] sample in
        guard let self, !frozen, !remoteSource, selectedDevice == sample.2 else { return }
        let (image, time, _) = sample
        RealtimeActivity.shared.begin(slot)
        frameHostTime = time
        frame = NSImage(cgImage: image, size: NSSize(width: image.width, height: image.height))
        let dimensions = "采集 \(image.width) × \(image.height)"
        if resolution != dimensions { resolution = dimensions }
        if message.hasPrefix("正在连接：") { message = "已收到摄像头画面" }
    }
    @Published var mirrored = false
    func setMirrored(_ value:Bool) {
        guard value != mirrored else{return}
        cancelDetection();clearRepair()
        strokes=strokes.map{stroke in var copy=stroke;copy.points=stroke.points.map{CGPoint(x:1-$0.x,y:$0.y)};return copy}
        mirrored=value
        message=value ? "已开启水平镜像":"已关闭水平镜像"
    }
    @Published var quarterTurns = 0
    func rotate90() { quarterTurns = (quarterTurns+1)%4; cancelDetection(); crop = nil; corners = []; strokes = []; clearRepair() }
    var frameHostTime=CMTime.invalid
    let previewChanges = ObservableObjectPublisher()
    private var frameNumber: UInt64 = 0
    var frame: NSImage? {
        didSet {
            frameNumber &+= 1
            // Controls depend on availability and dimensions. Only the stage depends on every pixel change.
            if oldValue?.size != frame?.size { objectWillChange.send() }
            previewChanges.send()
        }
    }
    @Published var frozen = false {didSet{let value=frozen;if value{RealtimeActivity.shared.end(slot)};queue.async{self.localFrozen=value}}}
    @Published var resolution = "等待画面"
    @Published var sharpness = 0.5
    @Published var captureQuality="细节4K"
    @Published var textClarity=false
    @Published var enlargement="2×"
    private let upscaler=FrameUpscaler()
    private var outputCache:(String,NSImage)?
    private let enhancementQueue=DispatchQueue(label:"classroom.upscale",qos:.userInitiated)
    private var enhancementInFlight=false
    private var lastEnhancementKey=""
    private var currentEnhancementGeometry=""
    private var enhancedGeometry=""
    private var enhancedImage:NSImage?
    private var enhancedKey = ""
    var enlargementStatus:String {if enlargement != "关闭" {return L("重建 ")+L(enlargement)+L(" · 放大、录制或导出时启用")};guard let image=enhancedGeometry==currentEnhancementGeometry ? enhancedImage:outputCache?.1 else{return "等待画面"};return "放大输出 \(Int(image.size.width)) × \(Int(image.size.height)) · \(L(upscaler.method))"}
    private func reconstructed(_ base:NSImage,key:String,geometry:String)->NSImage {
        currentEnhancementGeometry=geometry
        let factor=enlargement=="4×" ? 4:enlargement=="2×" ? 2:1
        guard factor>1 else{return base}
        if !enhancementInFlight,lastEnhancementKey != key,let cg=base.cgImage(forProposedRect:nil,context:nil,hints:nil) {
            enhancementInFlight=true;lastEnhancementKey=key;let frozen=self.frozen;let sourceFrame=frameNumber
            enhancementQueue.async {let result=self.upscaler.upscale(cg,scale:factor,frozen:frozen)
                DispatchQueue.main.async {self.enhancementInFlight=false;guard self.frameNumber==sourceFrame,self.currentEnhancementGeometry==geometry else{return};self.enhancedImage=NSImage(cgImage:result,size:NSSize(width:result.width,height:result.height));self.enhancedGeometry=geometry;self.enhancedKey=key;self.previewChanges.send()}
            }
        }
        return enhancedKey==key ? (enhancedImage ?? base):base
    }
    func changeQuality(){let level=["流畅720p","高清1080p","细节4K"].firstIndex(of:captureQuality) ?? 1;if remoteSource{if remoteKind=="apple"{link.requestQuality(level)}else{android.requestQuality(level)};message="已请求发射端切换画质，请以实际输入分辨率为准"}else{queue.async{guard let device=(self.session.inputs.first as? AVCaptureDeviceInput)?.device else{return};self.session.beginConfiguration();self.configureQuality(device);self.session.commitConfiguration()}}}
    @Published var layout = "原比例"
    @Published var customWidth = 16.0
    @Published var customHeight = 9.0
    @Published var autoFraming = false
    @Published var detecting = false
    private let visionQueue = DispatchQueue(label: "classroom.vision")
    private var geometryRevision = 0
    func cancelDetection() { autoFraming = false; geometryRevision += 1 }
    func autoFrame() {
        guard !detecting, let image = frame?.cgImage(forProposedRect: nil, context: nil, hints: nil) else { return }
        detecting = true
        let revision = geometryRevision
        visionQueue.async {
            do {
                let request = VNDetectRectanglesRequest()
                request.maximumObservations = 8; request.minimumConfidence = 0.65
                request.minimumSize = 0.15; request.minimumAspectRatio = 0.15
                request.quadratureTolerance = 35
                try VNImageRequestHandler(cgImage: image).perform([request])
                if let best = request.results?.max(by: { $0.boundingBox.width * $0.boundingBox.height * CGFloat($0.confidence) < $1.boundingBox.width * $1.boundingBox.height * CGFloat($1.confidence) }) {
                    let points = [best.topLeft, best.topRight, best.bottomRight, best.bottomLeft].map { CGPoint(x: $0.x, y: 1-$0.y) }
                    DispatchQueue.main.async {
                        self.detecting = false
                        guard revision == self.geometryRevision else { return }
                        let moved = self.corners.count != 4 || zip(self.corners, points).contains { hypot($0.x-$1.x, $0.y-$1.y) > 0.025 }
                        if moved { self.crop = nil; self.corners = points; self.clearRepair(); self.strokes = [] }
                        self.message = "已识别矩形区域并矫正；可手选四角修正"
                    }
                } else {
                    DispatchQueue.main.async { self.detecting = false; self.message = "未找到可靠的黑板或投影边界，保留现有取景；请手动框选" }
                }
            } catch { DispatchQueue.main.async { self.detecting = false; self.message = "自动取景失败：\(error.localizedDescription)" } }
        }
    }
    var layoutRatio: CGFloat? {
        switch layout {
        case "16:9": return 16/9
        case "4:3": return 4/3
        case "3:2": return 3/2
        case "1:1": return 1
        case "9:16": return 9/16
        case "自定义": return CGFloat(max(1, min(customWidth, 100)) / max(1, min(customHeight, 100)))
        default: return nil
        }
    }
    @Published var message = "正在请求摄像头权限"
    @Published var text = ""
    @Published var textResultID = UUID()
    @Published var recognizing = false
    @Published var devices: [AVCaptureDevice] = []
    @Published var selectedDevice = ""
    @Published var crop: CGRect?
    @Published var sharpening = false
    @Published var moireReduction = false
    @Published var moireStrength = 0.4
    @Published var strokes: [InkStroke] = []
    @Published var reference: CGImage?
    @Published var referenceDate: Date?
    @Published var repairRegion: CGRect?
    @Published var repairEnabled = false
    func rememberClearFrame() {
        let wasEnabled = repairEnabled
        repairEnabled = false
        reference = outputFrame?.cgImage(forProposedRect: nil, context: nil, hints: nil)
        referenceDate = reference == nil ? nil : Date()
        repairEnabled = wasEnabled
        message = reference == nil ? "尚无画面可记忆" : "已记住清晰画面；摄像头和取景需保持不变"
    }
    func clearRepair() { repairEnabled = false; repairRegion = nil; reference = nil; referenceDate = nil }
    @Published var corners: [CGPoint] = []
    var outputFrame:NSImage? {renderedFrame(reconstruct:true)}
    var mirrorsPreviewInView:Bool {mirrored && !repairEnabled}
    private var wallImageCache: (NSImage, CGImage)?
    var wallImage: CGImage? {
        guard let preview = previewFrame else { wallImageCache = nil; return nil }
        if let cached = wallImageCache, cached.0 === preview { return cached.1 }
        guard let pixels = preview.cgImage(forProposedRect: nil, context: nil, hints: nil) else { return nil }
        wallImageCache = (preview, pixels)
        return pixels
    }
    var previewFrame: NSImage? {
        if quarterTurns == 0, crop == nil, corners.isEmpty, !moireReduction, !sharpening, !textClarity, !repairEnabled, layoutRatio == nil {
            return frame // Mirroring the unprocessed preview is handled by its display layer.
        }
        return renderedFrame(reconstruct:false,applyMirror:!mirrorsPreviewInView)
    }
    private func renderedFrame(reconstruct:Bool,applyMirror:Bool=true)->NSImage? {
        guard let frame else { return nil }
        let renderMirror=mirrored && applyMirror
        let cacheKey="\(frameNumber)/\(renderMirror)/\(quarterTurns)/\(crop.debugDescription)/\(corners)/\(moireReduction)/\(moireStrength)/\(sharpening)/\(sharpness)/\(textClarity)/\(layout)/\(customWidth)/\(customHeight)/\(repairEnabled)/\(repairRegion.debugDescription)/\(referenceDate.debugDescription)/\(enlargement)/\(frozen)"
        let geometryKey=cacheKey.split(separator:"/",maxSplits:1).last.map(String.init)!+"/\(frame.size)"
        if let outputCache,outputCache.0==cacheKey{return reconstruct ? reconstructed(outputCache.1,key:cacheKey,geometry:geometryKey):outputCache.1}
        if !renderMirror,quarterTurns==0,crop==nil,corners.isEmpty,!moireReduction,!sharpening,!textClarity,!repairEnabled,layoutRatio==nil {
            outputCache=(cacheKey,frame);return reconstruct ? reconstructed(frame,key:cacheKey,geometry:geometryKey):frame
        }
        guard let cg = frame.cgImage(forProposedRect: nil, context: nil, hints: nil) else { return frame }
        let rotated = CIImage(cgImage: cg).oriented([CGImagePropertyOrientation.up,.right,.down,.left][quarterTurns])
        let source = rotated.transformed(by:CGAffineTransform(translationX:-rotated.extent.minX,y:-rotated.extent.minY))
        var result = source
        if corners.count == 4 {
            let filter = CIFilter.perspectiveCorrection()
            filter.inputImage = result
            let points = corners.map { CGPoint(x: $0.x * source.extent.width, y: (1 - $0.y) * source.extent.height) }
            filter.topLeft = points[0]; filter.topRight = points[1]
            filter.bottomRight = points[2]; filter.bottomLeft = points[3]
            result = filter.outputImage ?? result
        }
        if let crop {
            let bounds = result.extent
            let rect = CGRect(x: bounds.minX + crop.minX * bounds.width, y: bounds.minY + (1 - crop.maxY) * bounds.height, width: crop.width * bounds.width, height: crop.height * bounds.height).intersection(bounds)
            if rect.width > 1 && rect.height > 1 { result = result.cropped(to: rect) }
        }
        if moireReduction {
            let bounds = result.extent
            let smooth = CIFilter.noiseReduction()
            smooth.inputImage = result.clampedToExtent(); smooth.noiseLevel = Float(0.015 + moireStrength * 0.04); smooth.sharpness = 0
            let blur = CIFilter.gaussianBlur()
            blur.inputImage = smooth.outputImage ?? result; blur.radius = Float(0.4 + moireStrength * 1.6)
            let blend = CIFilter.dissolveTransition()
            blend.inputImage = result; blend.targetImage = blur.outputImage?.cropped(to: bounds); blend.time = Float(moireStrength)
            result = (blend.outputImage ?? result).cropped(to: bounds)
        }
        if textClarity {
            let clean=CIFilter.noiseReduction();clean.inputImage=result;clean.noiseLevel=0.012;clean.sharpness=0.15
            let detail=CIFilter.unsharpMask();detail.inputImage=clean.outputImage ?? result;detail.radius=1.0;detail.intensity=0.35
            result=(detail.outputImage ?? result).cropped(to:result.extent)
        }
        if sharpening {
            let filter = CIFilter.sharpenLuminance(); filter.inputImage = result; filter.sharpness = Float(sharpness)
            result = filter.outputImage ?? result
        }
        if renderMirror {
            let bounds=result.extent
            result=result.transformed(by:CGAffineTransform(a:-1,b:0,c:0,d:1,tx:bounds.minX+bounds.maxX,ty:0))
        }
        if repairEnabled, let reference, let region = repairRegion {
            let bounds = result.extent
            var historical = CIImage(cgImage: reference)
            historical = historical.transformed(by: CGAffineTransform(scaleX: bounds.width / historical.extent.width, y: bounds.height / historical.extent.height))
                .transformed(by: CGAffineTransform(translationX: bounds.minX, y: bounds.minY))
            let patch = CGRect(x: bounds.minX + region.minX * bounds.width, y: bounds.minY + (1-region.maxY) * bounds.height, width: region.width * bounds.width, height: region.height * bounds.height)
            result = historical.cropped(to: patch).composited(over: result).cropped(to: bounds)
        }
        if let ratio = layoutRatio {
            let bounds = result.extent
            let targetWidth = max(bounds.width, bounds.height * ratio)
            let targetHeight = max(bounds.height, bounds.width / ratio)
            // Preserve every source pixel; constrain padding for extreme custom ratios.
            let scale = min(1, 8192 / max(targetWidth, targetHeight))
            result = result.transformed(by: CGAffineTransform(translationX: -bounds.minX, y: -bounds.minY))
                .transformed(by: CGAffineTransform(scaleX: scale, y: scale))
                .transformed(by: CGAffineTransform(translationX: (targetWidth-bounds.width)*scale/2, y: (targetHeight-bounds.height)*scale/2))
            let canvas = CGRect(x: 0, y: 0, width: targetWidth*scale, height: targetHeight*scale)
            result = result.composited(over: CIImage(color: .black).cropped(to: canvas)).cropped(to: canvas)
        }
        guard let cg = context.createCGImage(result, from: result.extent) else { return frame }
        let output=NSImage(cgImage:cg,size:NSSize(width:cg.width,height:cg.height));outputCache=(cacheKey,output);return reconstruct ? reconstructed(output,key:cacheKey,geometry:geometryKey):output
    }
    var annotatedFrame: NSImage? {
        guard let base = outputFrame, (!strokes.isEmpty || repairEnabled) else { return outputFrame }
        guard let cg=base.cgImage(forProposedRect:nil,context:nil,hints:nil) else{return base}
        let size = NSSize(width: cg.width, height: cg.height)
        guard let pixels = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(size.width), pixelsHigh: Int(size.height), bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0), let graphics = NSGraphicsContext(bitmapImageRep: pixels) else { return base }
        NSGraphicsContext.saveGraphicsState(); NSGraphicsContext.current = graphics
        base.draw(in: NSRect(origin: .zero, size: size))
        for stroke in strokes {
            let path = NSBezierPath()
            for (i, point) in stroke.points.enumerated() {
                let p = CGPoint(x: point.x * size.width, y: (1 - point.y) * size.height)
                if i == 0 { path.move(to: p) } else { path.line(to: p) }
            }
            path.lineWidth = stroke.width * size.width
            path.lineCapStyle = .round; path.lineJoinStyle = .round
            stroke.color.setStroke(); path.stroke()
        }
        if repairEnabled {
            let font = NSFont.systemFont(ofSize: max(14, size.width * 0.018), weight: .semibold)
            let label = "历史画面补全 · " + (referenceDate?.formatted(date: .omitted, time: .standard) ?? "")
            NSColor.black.withAlphaComponent(0.75).setFill()
            NSRect(x: 0, y: 0, width: size.width, height: font.pointSize * 2).fill()
            (label as NSString).draw(at: NSPoint(x: 12, y: font.pointSize * 0.4), withAttributes: [.font: font, .foregroundColor: NSColor.white])
        }
        NSGraphicsContext.restoreGraphicsState()
        let result = NSImage(size: size); result.addRepresentation(pixels)
        return result
    }
    private func configureQuality(_ device: AVCaptureDevice) {
        let presets:[AVCaptureSession.Preset]=captureQuality=="细节4K" ? [.hd4K3840x2160,.hd1920x1080,.hd1280x720,.high]:captureQuality=="高清1080p" ? [.hd1920x1080,.hd1280x720,.high]:[.hd1280x720,.high]
        for preset in presets {
            if session.canSetSessionPreset(preset) { session.sessionPreset = preset; break }
        }
        do {
            try device.lockForConfiguration()
            if device.isFocusModeSupported(.continuousAutoFocus) { device.focusMode = .continuousAutoFocus }
            if device.isExposureModeSupported(.continuousAutoExposure) { device.exposureMode = .continuousAutoExposure }
            if device.isWhiteBalanceModeSupported(.continuousAutoWhiteBalance) { device.whiteBalanceMode = .continuousAutoWhiteBalance }
            device.unlockForConfiguration()
        } catch { DispatchQueue.main.async { self.message = "画面已连接，自动对焦设置失败：\(error.localizedDescription)" } }
    }
    func maySelectDevice(_ id: String) -> Bool {
        guard !id.isEmpty, let device = AVCaptureDevice(uniqueID:id) else { return false }
        if allowLightForThisSession || mayAutomaticallyUse(device) { return true }
        rememberUnexpectedLight()
        message = Camera.edgeLightHint
        return false
    }
    func selectDevice(_ id: String) {
        guard maySelectDevice(id) else { return }
        if !allowLightForThisSession, isLightCandidate(AVCaptureDevice(uniqueID:id)) {
            UserDefaults.standard.removeObject(forKey:Self.lightPauseKey)
        }
        selectedDevice=id
        let allow = allowLightForThisSession
        queue.async{self.ignoreLocalFrames=false;self.captureAllowsLight=allow}
        if !started { start(deviceID:id);return }
        queue.async {
            guard let device = AVCaptureDevice(uniqueID: id) else { DispatchQueue.main.async { self.message = "设备已不可用，请刷新摄像头列表" }; return }
            do {
                let input = try AVCaptureDeviceInput(device: device)
                self.session.beginConfiguration()
                let previous = self.session.inputs
                previous.forEach { self.session.removeInput($0) }
                let accepted = self.session.canAddInput(input)
                if accepted { self.session.addInput(input); self.configureQuality(device) }
                else { previous.forEach { if self.session.canAddInput($0) { self.session.addInput($0) } } }
                self.session.commitConfiguration()
                if !self.ignoreLocalFrames, !self.session.isRunning, let actual = self.session.inputs.first as? AVCaptureDeviceInput, self.captureAllowsLight || self.mayAutomaticallyUse(actual.device) { self.session.startRunning() }
                DispatchQueue.main.async {
                    self.crop = nil
                    if accepted { self.frame = nil; self.resolution = "等待设备视频帧"; self.message = "正在连接：" + device.localizedName }
                    else { self.selectedDevice = (previous.first as? AVCaptureDeviceInput)?.device.uniqueID ?? ""; self.message = "无法切换到此设备，已保留原摄像头" }
                }
            } catch { DispatchQueue.main.async { self.message = error.localizedDescription } }
        }
    }
    func refreshDevices(selectFallback:Bool=true) {
        devices = AVCaptureDevice.DiscoverySession(deviceTypes: [.builtInWideAngleCamera, .external, .continuityCamera], mediaType: .video, position: .unspecified).devices
        guard selectFallback else{return}
        if slot>1 && selectedDevice.isEmpty{return}
        guard !remoteSource, started, !selectedDevice.isEmpty,
              !devices.contains(where: { $0.uniqueID == selectedDevice }),
              let fallback = devices.first(where: { $0.deviceType == .builtInWideAngleCamera }) ?? devices.first else { return }
        guard canResumeAutomatically(fallback) else { selectedDevice="";return }
        selectDevice(fallback.uniqueID)
    }
    private func isLightCandidate(_ device: AVCaptureDevice?) -> Bool {
        guard let device else { return true }
        if #available(macOS 26.2, *), device.activeFormat.isEdgeLightSupported { return true }
        return device.deviceType == .builtInWideAngleCamera || device.position == .front
    }
    private func mayAutomaticallyUse(_ device: AVCaptureDevice?) -> Bool {
        if #available(macOS 26.2, *), AVCaptureDevice.isEdgeLightEnabled || AVCaptureDevice.isEdgeLightActive {
            return !isLightCandidate(device)
        }
        return true
    }
    private func canResumeAutomatically(_ device: AVCaptureDevice?) -> Bool {
        mayAutomaticallyUse(device) && !(isLightCandidate(device) && UserDefaults.standard.bool(forKey:Self.lightPauseKey))
    }
    private func resumeLocalFallback() {
        if !started {
            if slot == 1 { startAutomatically() }
            return
        }
        let allowed = canResumeAutomatically(AVCaptureDevice(uniqueID:selectedDevice))
        queue.async {
            self.captureAllowsLight=false
            self.ignoreLocalFrames = !allowed
            if allowed, !self.session.inputs.isEmpty, !self.session.isRunning { self.session.startRunning() }
        }
    }
    private var started = false
    func startAutomatically() {
        guard !remoteSource, !started else { return }
        refreshDevices(selectFallback:false)
        let preferred = AVCaptureDevice.default(for:.video)
        if let device = preferred, canResumeAutomatically(device) {
            start(deviceID:device.uniqueID)
        } else if let external = devices.first(where:{ $0.deviceType == .external && canResumeAutomatically($0) }) {
            start(deviceID:external.uniqueID)
        } else if preferred != nil {
            if !mayAutomaticallyUse(preferred) { rememberUnexpectedLight(); message=Camera.edgeLightHint }
            else { message=Camera.lightPauseHint }
        }
    }
    private func start(deviceID:String) {
        guard !started else { return }; started = true
        AVCaptureDevice.requestAccess(for: .video) { [weak self] granted in
            guard let self else { return }
            guard granted else { DispatchQueue.main.async { self.started=false;self.message = "请在系统设置中允许摄像头访问" }; return }
            self.queue.async {
                do {
                    guard let device = AVCaptureDevice(uniqueID:deviceID) else { throw CaptureError.noCamera }
                    guard self.captureAllowsLight || self.mayAutomaticallyUse(device) else {
                        self.rememberUnexpectedLight()
                        DispatchQueue.main.async { self.started=false; if !self.remoteSource {self.message=Camera.edgeLightHint} }
                        return
                    }
                    let discovered = AVCaptureDevice.DiscoverySession(deviceTypes: [.builtInWideAngleCamera, .external, .continuityCamera], mediaType: .video, position: .unspecified).devices
                    DispatchQueue.main.async { self.devices = discovered; self.selectedDevice = device.uniqueID }
                    let input = try AVCaptureDeviceInput(device: device)
                    self.session.beginConfiguration()
                    self.session.sessionPreset = .high
                    guard self.session.canAddInput(input) else { self.session.commitConfiguration(); throw CaptureError.noCamera }
                    self.session.addInput(input)
                    self.configureQuality(device)
                    let output = AVCaptureVideoDataOutput()
                    output.alwaysDiscardsLateVideoFrames = true
                    output.setSampleBufferDelegate(self, queue: self.queue)
                    guard self.session.canAddOutput(output) else { self.session.commitConfiguration(); throw CaptureError.noCamera }
                    self.session.addOutput(output)
                    self.session.commitConfiguration()
                    if !self.ignoreLocalFrames { self.session.startRunning() }
                    DispatchQueue.main.async { self.message = device.localizedName }
                } catch { DispatchQueue.main.async { self.started=false; self.message = "无法启动摄像头：\(error.localizedDescription)" } }
            }
        }
    }
    enum CaptureError: Error { case noCamera }
    func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer, from connection: AVCaptureConnection) {
        guard !ignoreLocalFrames,
              let device = connection.inputPorts.first?.input as? AVCaptureDeviceInput,
              let buffer = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        let now = ProcessInfo.processInfo.systemUptime
        if !captureAllowsLight && now >= nextLightCheck {
            nextLightCheck = now + 0.25
            if !mayAutomaticallyUse(device.device) {
                rememberUnexpectedLight()
                ignoreLocalFrames=true
                queue.async {
                    guard self.ignoreLocalFrames,!self.captureAllowsLight else{return}
                    if self.session.isRunning {self.session.stopRunning()}
                }
                DispatchQueue.main.async { if !self.remoteSource {self.message=Camera.edgeLightHint} }
                return
            }
        }
        guard !localFrozen else { return }
        let source = CIImage(cvPixelBuffer: buffer)
        guard let image = context.createCGImage(source, from: source.extent) else { return }
        localPresentation.submit((image, CMSampleBufferGetPresentationTimeStamp(sampleBuffer), device.device.uniqueID))
    }
    func openImage(_ url: URL) {
        let access = url.startAccessingSecurityScopedResource()
        defer { if access { url.stopAccessingSecurityScopedResource() } }
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil), let props = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString:Any], let width = props[kCGImagePropertyPixelWidth] as? Int, let height = props[kCGImagePropertyPixelHeight] as? Int, width > 0, height > 0, width <= 16384, height <= 16384, width*height <= 70_000_000, let cg = CGImageSourceCreateImageAtIndex(source, 0, nil) else { message = "无法打开此图片，或图片像素过大"; return }
        cancelDetection(); clearRepair(); strokes = []; corners = []; crop = nil; frozen = true
        frame = NSImage(cgImage: cg, size: NSSize(width: cg.width, height: cg.height))
        resolution = "图片 \(cg.width) × \(cg.height)"; message = url.lastPathComponent
    }
    func chooseImage() {
        let panel = NSOpenPanel(); panel.allowedContentTypes = [.png, .jpeg, .tiff, .heic]; panel.allowsMultipleSelection = false
        if panel.runModal() == .OK, let url = panel.url { openImage(url) }
    }
    func printImage() {
        guard let image = annotatedFrame else { return }
        let view = NSImageView(frame: NSRect(x: 0, y: 0, width: 720, height: 720 * image.size.height / max(1,image.size.width)))
        view.image = image; view.imageScaling = .scaleProportionallyUpOrDown
        let info = NSPrintInfo.shared.copy() as! NSPrintInfo
        info.horizontalPagination = .fit; info.verticalPagination = .fit
        NSPrintOperation(view: view, printInfo: info).run()
    }
    func save() {
        guard let data = annotatedFrame?.tiffRepresentation, let bitmap = NSBitmapImageRep(data: data), let png = bitmap.representation(using: .png, properties: [:]) else { return }
        let panel = NSSavePanel(); panel.allowedContentTypes = [.png]; panel.nameFieldStringValue = "课堂画面.png"
        if panel.runModal() == .OK, let url = panel.url { do { try png.write(to: url) } catch { message = error.localizedDescription } }
    }
    func shareToMedCore() {
        guard let image=annotatedFrame, let data=image.tiffRepresentation, let bitmap=NSBitmapImageRep(data:data), let png=bitmap.representation(using:.png,properties:[:]) else{return}
        guard let app=NSWorkspace.shared.urlForApplication(withBundleIdentifier:"app.medcore.mac") ?? ["/Applications/MedCore.app"].map({URL(fileURLWithPath:$0)}).first(where:{FileManager.default.fileExists(atPath:$0.path)}) else{message="请先安装 MedCore";return}
        do {
            let folder=FileManager.default.urls(for:.applicationSupportDirectory,in:.userDomainMask)[0].appendingPathComponent("ClassroomLens/SharedImages",isDirectory:true)
            try FileManager.default.createDirectory(at:folder,withIntermediateDirectories:true)
            let file=folder.appendingPathComponent("课堂画面-"+UUID().uuidString+".png")
            try png.write(to:file,options:.atomic)
            NSWorkspace.shared.open([file],withApplicationAt:app,configuration:.init()){_,error in DispatchQueue.main.async{self.message=error?.localizedDescription ?? "图片已发送至 MedCore 导入区，可识别并校对"}}
        } catch {message=error.localizedDescription}
    }
    func copyImage() { guard let frame = annotatedFrame else { return }; NSPasteboard.general.clearContents(); NSPasteboard.general.writeObjects([frame]) }
    func recognize(copyResult: Bool = false) {
        guard !recognizing else { return }
        guard let data = (UserDefaults.standard.bool(forKey:"classroom.ocrIncludesInk") ? annotatedFrame : outputFrame)?.tiffRepresentation, let bitmap = NSBitmapImageRep(data: data), let image = bitmap.cgImage else { return }
        recognizing = true
        let language=UserDefaults.standard.string(forKey:"classroom.ocrLanguage") ?? "中英混合"
        let languages=language=="中文" ? ["zh-Hans"] : language=="英文" ? ["en-US"] : ["zh-Hans","en-US"]
        let shouldCopy=copyResult || UserDefaults.standard.bool(forKey:"classroom.ocrCopyByDefault")
        message = "正在识别当前帧（实时画面继续）…"
        visionQueue.async {
            let request = VNRecognizeTextRequest()
            request.recognitionLevel = .accurate
            request.recognitionLanguages = languages
            request.usesLanguageCorrection = true
            do {
                try VNImageRequestHandler(cgImage: image).perform([request])
                let result = (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }.joined(separator: "\n")
                DispatchQueue.main.async {
                    self.recognizing = false; self.text = result
                    if !result.isEmpty { self.textResultID = UUID() }
                    if shouldCopy && !result.isEmpty { NSPasteboard.general.clearContents(); NSPasteboard.general.setString(result,forType:.string) }
                    self.message = result.isEmpty ? "未识别到文字" : (shouldCopy ? "当前帧文字已提取并复制" : "当前帧文字已加入课堂笔记")
                }
            } catch { DispatchQueue.main.async { self.recognizing = false; self.message = error.localizedDescription } }
        }
    }
}

struct ClassroomView: View {
    private let captions:LiveCaptions
    @Environment(\.locale) private var interfaceLocale
    @ObservedObject var camera:Camera
    @ObservedObject var notebook: Notebook
    var active=true
    var showsNotes=true
    var viewportWidth:CGFloat=640
    var viewportHeight:CGFloat=800
    @StateObject private var recorder:MediaRecorder
    @StateObject private var memory:SceneMemory
    init(camera:Camera,notebook:Notebook,captions:LiveCaptions,active:Bool=true,showsNotes:Bool=true,viewportWidth:CGFloat=640,viewportHeight:CGFloat=800,initialFocus:Bool=false){_focusMode=State(initialValue:initialFocus);self.captions=captions;self.viewportWidth=viewportWidth;self.viewportHeight=viewportHeight;self.notebook=notebook;self.camera=camera;self.active=active;self.showsNotes=showsNotes;_recorder=StateObject(wrappedValue:MediaRecorder(slot:camera.slot));_memory=StateObject(wrappedValue:SceneMemory(slot:camera.slot))}
    @State private var zoom = 1.0
    @State private var pinchStart: Double?
    @State private var liveText = true
    @State private var displayMode = "填满裁切"
    @State private var portraitMode = "自适应"
    @State private var canvasChoice = "跟随来源"
    private var canvasRatio: CGFloat {
        let source = DisplayGeometry.orientedSource(camera.frame?.size, turns: camera.quarterTurns)
        return DisplayGeometry.canvasRatio(source: source, choice: canvasChoice)
    }
    private var portraitCanvas: Bool { canvasRatio < 1 }
    private var canvasSize: CGSize {
        DisplayGeometry.canvasSize(ratio: canvasRatio, width: max(1, viewportWidth - 24), availableHeight: viewportHeight - 100)
    }
    private var activeDisplay: Binding<String> {
        Binding(get: { portraitCanvas ? portraitMode : displayMode }, set: { value in
            if portraitCanvas { portraitMode = value } else { displayMode = value }
            zoom = 1; pan = .zero
        })
    }
    private var captionControl:some View { CaptionControl(captions:captions,slot:camera.slot,port:camera.captionPort) }
    private var systemLightMenu: some View {
        Menu("屏幕补光…") {
            Button("系统视频效果…"){camera.checkSystemLight()}
            Button("允许本次本机相机补光"){camera.allowSystemLight()}
        }
    }
    private func toggleFullscreen() {
        if !focusMode {
            if !portraitCanvas { displayMode = "填满裁切" }
            zoom = 1; pan = .zero
        }
        focusMode.toggle()
        NotificationCenter.default.post(name: .classroomFocus, object: nil, userInfo: ["slot":camera.slot,"focus":focusMode])

    }
    @State private var focusMode = false
    @State private var showAdvanced = false
    @State private var toolTab="取景"
    @State private var pan = CGSize.zero
    @State private var panStart: CGSize?
    @State private var selecting = false
    @State private var selection: CGRect?
    @State private var perspective = false
    @State private var points: [CGPoint] = []
    @State private var annotating = false
    @State private var inkColor = Color.yellow
    @AppStorage("classroom.ocrIncludesInk") private var ocrIncludesInk = false
    @State private var inkWidth = 0.004
    @State private var drawing = false
    @State private var selectingRepair = false
    private var inkPalette: some View {
        HStack(spacing:8) {
            ForEach(Array([Color.yellow,.red,.orange,.green,.cyan,.blue,.purple,.pink,.white,.black].enumerated()),id:\.offset){ _,color in
                Button{inkColor=color}label:{Circle().fill(color).frame(width:19,height:19).overlay(Circle().stroke(.gray,lineWidth:1))}.buttonStyle(.plain).accessibilityLabel("画笔预设颜色")
            }
            ColorPicker("调色盘",selection:$inkColor,supportsOpacity:false).fixedSize()
        }
    }
    private var selectedInk: NSColor { NSColor(inkColor) }
    private var toolPanel:some View {
        VStack(alignment:.leading,spacing:14){
            HStack{Text("画面工具").font(.headline);Spacer();Button("完成"){showAdvanced=false}}
            Picker("工具分类",selection:$toolTab){ForEach(["设备","取景","画质","补全","场景"],id:\.self){Text(LocalizedStringKey($0))}}.pickerStyle(.segmented)
            ScrollView {
                VStack(alignment:.leading,spacing:16){
                    switch toolTab {
                    case "设备":
                        SourceMenu(camera:camera,link:camera.link)
                        HStack{Button("刷新摄像头"){camera.refreshDevices()};Button("前置摄像头"){if camera.remoteKind=="apple"{camera.link.requestFacing(true)}else{camera.android.requestFacing(true)}}.disabled(!camera.remoteSource);Button("后置摄像头"){if camera.remoteKind=="apple"{camera.link.requestFacing(false)}else{camera.android.requestFacing(false)}}.disabled(!camera.remoteSource)}
                        Divider();NearbyPanel(link:camera.link);Divider();AndroidControls(receiver:camera.android)
                    case "取景":
                        HStack{
                            Button(LocalizedStringKey(selecting ? "取消选区":"手动取景")){memory.automatic=false;camera.cancelDetection();camera.layout="原比例";selectingRepair=false;selecting.toggle();perspective=false;annotating=false;zoom=1;selection=nil;showAdvanced=false}
                            Button(camera.detecting ? L("正在识别…"):L("自动取景")){camera.quarterTurns=0;camera.autoFrame();showAdvanced=false}.disabled(camera.detecting || camera.frame==nil)
                            Button(LocalizedStringKey(perspective ? "取消四角":"四角矫正")){memory.automatic=false;camera.cancelDetection();camera.layout="原比例";selectingRepair=false;perspective.toggle();camera.quarterTurns=0;selecting=false;zoom=1;camera.crop=nil;camera.corners=[];points=[];showAdvanced=false}
                        }
                        Toggle("持续自动取景",isOn:$camera.autoFraming)
                        Picker("布局比例",selection:$camera.layout){ForEach(["原比例","16:9","4:3","3:2","1:1","9:16","自定义"],id:\.self){Text(LocalizedStringKey($0))}}
                        if camera.layout=="自定义" {HStack{TextField("宽",value:$camera.customWidth,format:.number);Text(":");TextField("高",value:$camera.customHeight,format:.number)}}
                        Text("比例采用留边完整保留内容；手动取景时切回原比例。自动取景识别矩形边界，请检查结果。").font(.caption).foregroundStyle(.secondary)
                        Button("恢复原始"){resetPicture()}
                    case "画质":
                        Picker("采集分辨率",selection:$camera.captureQuality){ForEach(["流畅720p","高清1080p","细节4K"],id:\.self){Text(LocalizedStringKey($0))}}.onChange(of:camera.captureQuality){_,_ in camera.changeQuality()}
                        Picker("放大重建",selection:$camera.enlargement){Text("关闭").tag("关闭");Text("2× 像素").tag("2×");Text("4× 像素").tag("4×")}
                        Text(L(camera.enlargementStatus)).font(.caption)
                        Toggle("文字清晰",isOn:$camera.textClarity)
                        Toggle("锐化",isOn:$camera.sharpening)
                        if camera.sharpening{HStack{Text("锐化强度");Slider(value:$camera.sharpness,in:0...1.5)}}
                        Toggle("摩尔纹抑制",isOn:$camera.moireReduction)
                        if camera.moireReduction{HStack{Text("抑制强度");Slider(value:$camera.moireStrength,in:0.05...1)}}
                        Text("GPU空间重建提高放大后的输出分辨率；实时最高4K，冻结最高8K。重建不能保证恢复原图缺失的小字。").font(.caption).foregroundStyle(.secondary)
                        Button("恢复原始"){resetPicture()}
                    case "补全":
                        Text("先记住无遮挡画面，再标定需要补全的区域。").font(.callout)
                        HStack{Button("保存无遮挡参考帧"){camera.cancelDetection();camera.rememberClearFrame()}.disabled(camera.frame==nil || camera.layout != "原比例")
                            Button(LocalizedStringKey(selectingRepair ? "取消遮挡框选":"框选遮挡区域")){selectingRepair.toggle();selecting=selectingRepair;perspective=false;annotating=false;zoom=1;selection=nil;showAdvanced=false}.disabled(camera.reference==nil)}
                        Toggle("用参考帧补全遮挡",isOn:$camera.repairEnabled).disabled(camera.reference==nil || camera.repairRegion==nil)
                        if let date=camera.referenceDate{Text(L("历史参考：")+date.formatted(date:.omitted,time:.standard)).font(.caption)}
                        Text("补全区域显示历史内容，并非当前实时内容；移动镜头或内容更新后请重新记忆。").font(.caption).foregroundStyle(.secondary)
                        Button("清除补全",action:camera.clearRepair)
                    default:SceneControls(memory:memory,camera:camera)
                    }
                }.frame(maxWidth:.infinity,alignment:.leading).padding(4)
            }
        }.padding(18).frame(width:620,height:toolTab=="设备" ? 540:toolTab=="画质" || toolTab=="场景" ? 420:320)
    }
    private func resetPicture(){memory.automatic=false;camera.cancelDetection();camera.layout="原比例";camera.clearRepair();camera.crop=nil;camera.sharpening=false;camera.textClarity=false;camera.enlargement="关闭";camera.moireReduction=false;zoom=1;selection=nil;selecting=false;perspective=false;camera.corners=[];camera.strokes=[]}
    var body: some View {
        let _ = interfaceLocale
        
        HStack(alignment:.top,spacing:0) {
            VStack(spacing: focusMode ? 0 : 10) {
                if !focusMode {
                    HStack(spacing:10){SourceMenu(camera:camera,link:camera.link);Spacer();
                        Menu("显示"){Picker("预览画幅",selection:$canvasChoice){ForEach(["跟随来源","竖屏 9:16","横屏 16:9"],id:\.self){Text(LocalizedStringKey($0))}};Picker("显示方式",selection:activeDisplay){ForEach(["自适应","填满裁切","拉伸铺满"],id:\.self){Text(LocalizedStringKey($0))}};Button("旋转90°"){camera.rotate90()};Toggle("水平镜像",isOn:Binding(get:{camera.mirrored},set:{camera.setMirrored($0)}))}.fixedSize()
                        Button {showAdvanced=true} label:{Label("画面工具",systemImage:"slider.horizontal.3")}.popover(isPresented:$showAdvanced){toolPanel}
                    }.controlSize(.small)
                }
                GeometryReader { proxy in
                    VideoStage(changes: camera.previewChanges) {
                    let stageImage = zoom > 1 ? camera.outputFrame : camera.previewFrame
                    ZStack {
                        Color.black
                        if let image = stageImage {
                            let displaySize = DisplayGeometry.size(image:image.size,viewport:proxy.size,mode: selecting || perspective ? "自适应" : activeDisplay.wrappedValue)
                            LiveTextImage(image: image, enabled: liveText && !annotating && !selecting && !perspective, geometryKey: "\(camera.mirrored)/\(camera.quarterTurns)/\(activeDisplay.wrappedValue)/\(camera.remoteSource)/\(camera.frozen)/\(camera.frame?.size ?? .zero)/\(camera.selectedDevice)/\(camera.crop.debugDescription)/\(camera.corners)/\(camera.layout)/\(camera.customWidth)/\(camera.customHeight)/\(zoom)").frame(width:displaySize.width,height:displaySize.height).scaleEffect(x:zoom<=1 && camera.mirrorsPreviewInView ? -1:1,y:1).scaleEffect(zoom).offset(pan).frame(width: proxy.size.width, height: proxy.size.height).clipped() }
                        else { Text(L(camera.message)).foregroundStyle(.white) }
                        if perspective, let frame = camera.frame {
                            let aspect = frame.size.width / max(frame.size.height, 1)
                            let width = min(proxy.size.width, proxy.size.height * aspect)
                            let height = width / aspect
                            Color.clear.contentShape(Rectangle()).frame(width: width, height: height)
                                .overlay { ForEach(Array(points.enumerated()), id: \.offset) { index, point in
                                    Text("\(index + 1)").font(.headline).padding(6).background(.yellow).foregroundStyle(.black).clipShape(Circle()).position(x: point.x * width, y: point.y * height)
                                } }
                                .gesture(SpatialTapGesture().onEnded { event in
                                    points.append(CGPoint(x: min(max(event.location.x / width, 0), 1), y: min(max(event.location.y / height, 0), 1)))
                                    if points.count == 4 {
                                        let crosses = (0..<4).map { i -> CGFloat in
                                            let a = points[i], b = points[(i+1)%4], c = points[(i+2)%4]
                                            return (b.x-a.x)*(c.y-b.y)-(b.y-a.y)*(c.x-b.x)
                                        }
                                        if crosses.allSatisfy({ $0 > 0.001 }) { camera.corners = points; perspective = false }
                                        else { camera.message = "四角无效，请按左上、右上、右下、左下重新点击" }
                                        points = []
                                    }
                                })
                        }
                        if let image = stageImage {
                            let displaySize = DisplayGeometry.size(image:image.size,viewport:proxy.size,mode: selecting || perspective ? "自适应" : activeDisplay.wrappedValue)
                            let width = displaySize.width
                            let height = displaySize.height
                            Canvas { context, size in
                                for stroke in camera.strokes {
                                    var path = Path()
                                    for (index, point) in stroke.points.enumerated() {
                                        let p = CGPoint(x: point.x * size.width, y: point.y * size.height)
                                        if index == 0 { path.move(to: p) } else { path.addLine(to: p) }
                                    }
                                    context.stroke(path, with: .color(Color(nsColor: stroke.color)), style: StrokeStyle(lineWidth: stroke.width * size.width, lineCap: .round, lineJoin: .round))
                                }
                            }.frame(width: width, height: height).scaleEffect(zoom).offset(pan)
                            .contentShape(Rectangle()).allowsHitTesting(annotating)
                            .gesture(DragGesture(minimumDistance: 0).onChanged { event in
                                if !drawing {
                                    camera.strokes.append(InkStroke(points: [], color: selectedInk, width: inkWidth)); drawing = true
                                }
                                camera.strokes[camera.strokes.count-1].points.append(CGPoint(x: min(max(event.location.x / width, 0), 1), y: min(max(event.location.y / height, 0), 1)))
                            }.onEnded { _ in drawing = false })
                        }
                        if selecting, let frame = stageImage {
                            let aspect = frame.size.width / max(frame.size.height, 1)
                            let width = min(proxy.size.width, proxy.size.height * aspect)
                            let height = width / aspect
                            Color.clear.contentShape(Rectangle()).frame(width: width, height: height)
                                .overlay { if let selection { Rectangle().stroke(.yellow, lineWidth: 2).frame(width: selection.width * width, height: selection.height * height).position(x: selection.midX * width, y: selection.midY * height) } }
                                .gesture(DragGesture(minimumDistance: 2).onChanged { value in
                                    let x1 = min(max(value.startLocation.x / width, 0), 1), y1 = min(max(value.startLocation.y / height, 0), 1)
                                    let x2 = min(max(value.location.x / width, 0), 1), y2 = min(max(value.location.y / height, 0), 1)
                                    selection = CGRect(x: min(x1,x2), y: min(y1,y2), width: abs(x2-x1), height: abs(y2-y1))
                                }.onEnded { _ in
                                    if let selection, selection.width > 0.02, selection.height > 0.02 { if selectingRepair { camera.repairRegion = selection; camera.repairEnabled = true; selectingRepair = false }
                                        else { let selection = camera.mirrored ? CGRect(x:1-selection.maxX,y:selection.minY,width:selection.width,height:selection.height):selection; let previous = camera.crop ?? CGRect(x: 0, y: 0, width: 1, height: 1); camera.crop = CGRect(x: previous.minX + selection.minX * previous.width, y: previous.minY + selection.minY * previous.height, width: selection.width * previous.width, height: selection.height * previous.height) }; selecting = false }
                                    selection = nil
                                })
                        }
                    }
                    }.frame(width:proxy.size.width,height:proxy.size.height).clipShape(RoundedRectangle(cornerRadius: focusMode ? 0:12))
                    .overlay(alignment:.bottom) {CaptionOverlay(captions:captions,slot:camera.slot).padding(.bottom,focusMode ? (annotating ? 128 : 75) : 12)}
                    .overlay(alignment:.topTrailing) {
                        Button(LocalizedStringKey(focusMode ? "退出全屏" : portraitCanvas && portraitMode == "自适应" ? "竖屏全屏显示" : "一键全屏填满"), action: toggleFullscreen).padding(10)
                    }
                    .background(WheelZoomSurface { delta in if !annotating && !selecting && !perspective { zoom = min(5,max(1,zoom+delta)) } })
                    .simultaneousGesture(DragGesture().onChanged { event in
                        guard !liveText && !annotating && !selecting && !perspective && zoom > 1 else { return }
                        if panStart == nil { panStart = pan }
                        let limitX = proxy.size.width*(zoom-1)/2, limitY = proxy.size.height*(zoom-1)/2
                        pan = CGSize(width:min(limitX,max(-limitX,(panStart?.width ?? 0)+event.translation.width)),height:min(limitY,max(-limitY,(panStart?.height ?? 0)+event.translation.height)))
                    }.onEnded { _ in panStart = nil })
                    .simultaneousGesture(MagnificationGesture().onChanged { value in
                        guard !annotating && !selecting && !perspective else { return }
                        if pinchStart == nil { pinchStart = zoom }
                        zoom = min(5,max(1,(pinchStart ?? zoom)*value))
                    }.onEnded { _ in pinchStart = nil })
                }.overlay(alignment:.bottomLeading){if focusMode {
                    VStack(alignment:.leading,spacing:8){
                        HStack{captionControl;Toggle("镜像",isOn:Binding(get:{camera.mirrored},set:{camera.setMirrored($0)})).toggleStyle(.button);systemLightMenu;Toggle("实时批注",isOn:$annotating).toggleStyle(.button).onChange(of:annotating){_,value in if value{memory.automatic=false;camera.cancelDetection();zoom=1;pan = .zero;selecting=false;perspective=false}};Button("撤销"){if !camera.strokes.isEmpty{camera.strokes.removeLast()}};Button("清除批注"){camera.strokes=[]};Menu("显示与文字"){Toggle("水平镜像",isOn:Binding(get:{camera.mirrored},set:{camera.setMirrored($0)}));Toggle("包含批注文字",isOn:$ocrIncludesInk);Button("提取并复制"){camera.recognize(copyResult:true)}}}
                        if annotating {inkPalette;Slider(value:$inkWidth,in:0.001...0.012).frame(width:180)}
                    }.padding(12).background(.ultraThinMaterial,in:RoundedRectangle(cornerRadius:12)).padding(16)
                }}.frame(width: focusMode ? nil : canvasSize.width, height: focusMode ? viewportHeight : canvasSize.height).frame(maxWidth:.infinity)
                if !focusMode {
                ScrollView(.horizontal,showsIndicators:false){HStack(spacing:12){
                    Button(LocalizedStringKey(camera.frozen ? "恢复实时":"冻结画面")){camera.cancelDetection();camera.frozen.toggle()}
                    Toggle("实时批注",isOn:$annotating).toggleStyle(.button).onChange(of:annotating){_,value in if value{memory.automatic=false;camera.cancelDetection();zoom=1;selecting=false;perspective=false}}
                    Toggle(isOn:Binding(get:{camera.mirrored},set:{camera.setMirrored($0)})){Label("镜像",systemImage:"arrow.left.and.right.righttriangle.left.righttriangle.right")}.toggleStyle(.button).help("水平镜像：再次点击恢复正常画面")
                    captionControl
                    systemLightMenu.help("在系统视频效果中手动开启或关闭边缘补光")
                    Menu("画面文字"){Button("提取当前帧文字"){camera.recognize()}.disabled(camera.frame==nil || camera.recognizing);Button("提取并复制"){camera.recognize(copyResult:true)}.disabled(camera.frame==nil || camera.recognizing);Divider();Toggle("包含批注文字",isOn:$ocrIncludesInk);Toggle("系统实况文本选择 ⌘C",isOn:$liveText)}
                    Menu("画面快照"){Button("保存图片",action:camera.save);Button("复制图片",action:camera.copyImage);Button("存为笔记批注快照"){notebook.addIllustration(camera.annotatedFrame)};Button("分享到 MedCore"){camera.shareToMedCore()}}.disabled(camera.frame==nil)
                    SystemShareButton(title:"分享图片"){camera.annotatedFrame.map{[$0 as Any]} ?? []}.frame(width:76,height:24);AirDropButton{camera.annotatedFrame.map{[$0 as Any]} ?? []}.disabled(camera.frame==nil)
                }.controlSize(.small)}.fixedSize(horizontal:false,vertical:true)
                if annotating {
                    ScrollView(.horizontal,showsIndicators:false){ HStack {
                        inkPalette
                        Text("线宽"); Slider(value: $inkWidth, in: 0.001...0.012).frame(width: 160)
                        Button("撤销"){if !camera.strokes.isEmpty{camera.strokes.removeLast()}}.disabled(camera.strokes.isEmpty)
                        Button("清除批注"){camera.strokes=[]}
                    } }.fixedSize(horizontal:false,vertical:true)
                }
                HStack {
                    Text("精细放大")
                    Button("−") { zoom = max(1,zoom-0.04) }.disabled(annotating)
                    Slider(value: Binding(get: { (zoom-1)*25 }, set: { zoom = 1+$0/25 }), in: 0...100, step: 0.1).disabled(annotating)
                    Button("＋") { zoom = min(5,zoom+0.04) }.disabled(annotating)
                    Text(String(format:"%.1f%% · %.2f×",(zoom-1)*25,zoom)).monospacedDigit()
                    Button("重置") { zoom = 1 }
                }
                HStack{Text(L(camera.resolution));if camera.remoteSource && !camera.frozen{Text(L(camera.realtimeStatus))};Spacer();Text(L(camera.enlargementStatus))}.font(.caption2).foregroundStyle(.secondary).help("双指缩放，0%为原始大小，100%为5倍放大。放大重建请到画面工具 → 画质调整。")
                if perspective { Text("依次点击：左上 → 右上 → 右下 → 左下").foregroundStyle(.yellow) }
                Text(L(camera.message)).font(.caption).foregroundStyle(.secondary)
                }
            }.padding(.horizontal, focusMode ? 0 : 12).padding(.vertical, focusMode ? 0 : 8).frame(minWidth: 320)
            
        }.task { displayMode=UserDefaults.standard.string(forKey:"classroom.defaultDisplay") ?? "填满裁切";liveText=UserDefaults.standard.object(forKey:"classroom.defaultLiveText") as? Bool ?? true;AppLifecycle.register(recorder); camera.setupNearby(); if camera.slot==1 { camera.startAutomatically() } else { camera.refreshDevices() } }
         .onOpenURL { url in
            guard active else { return }
            if url.isFileURL { camera.openImage(url); return }
            guard url.scheme == "classroomlens", url.host == "import-note",
                  let token = UUID(uuidString: url.lastPathComponent) else { return }
            let board = NSPasteboard(name: .init("MedCore.ClassroomLens." + token.uuidString))
            guard let text = board.string(forType: .string), !text.isEmpty else { return }
            notebook.append(text)
            board.releaseGlobally()
            notebook.importID = UUID()
            focusMode = false
            NotificationCenter.default.post(name: .classroomShowNotes, object: camera.slot)
        }
        .dropDestination(for: URL.self) { urls, _ in guard let url = urls.first else { return false }; camera.openImage(url); return true }
        .onReceive(NotificationCenter.default.publisher(for:.classroomFocus)){note in if note.userInfo?["slot"] as? Int==camera.slot,let focus=note.userInfo?["focus"] as? Bool{focusMode=focus}}
        .onReceive(NotificationCenter.default.publisher(for: .classroomAction)) { notification in
            guard active else{return}
            switch notification.object as? String {
            case "tools":showAdvanced=true
            case "tools-devices":toolTab="设备";showAdvanced=true
            case "tools-framing":toolTab="取景";showAdvanced=true
            case "tools-quality":toolTab="画质";showAdvanced=true
            case "tools-repair":toolTab="补全";showAdvanced=true
            case "tools-scenes":toolTab="场景";showAdvanced=true
            case "annotate":annotating.toggle()
            case "undoInk":if !camera.strokes.isEmpty{camera.strokes.removeLast()}
            case "clearInk":camera.strokes=[]
            case "rotate":camera.rotate90()
            case "resetPicture":resetPicture()
            case "display-fit":activeDisplay.wrappedValue="自适应"
            case "display-fill":activeDisplay.wrappedValue="填满裁切"
            case "display-stretch":activeDisplay.wrappedValue="拉伸铺满"
            case "manual":memory.automatic=false;camera.cancelDetection();camera.layout="原比例";selectingRepair=false;selecting.toggle();perspective=false;annotating=false;zoom=1;selection=nil
            case "perspective":memory.automatic=false;camera.cancelDetection();camera.layout="原比例";selectingRepair=false;perspective.toggle();camera.quarterTurns=0;selecting=false;zoom=1;camera.crop=nil;camera.corners=[];points=[]
            case "open": if NSApp.keyWindow?.firstResponder is EditableNotes.DropEditor { NotificationCenter.default.post(name:.classroomNoteAction,object:"import") } else { camera.chooseImage() }
            case "save": if NSApp.keyWindow?.firstResponder is EditableNotes.DropEditor { NotificationCenter.default.post(name:.classroomNoteAction,object:"save") } else { camera.save() }
            case "print": if let editor = NSApp.keyWindow?.firstResponder as? EditableNotes.DropEditor { NSPrintOperation(view:editor).run() } else { camera.printImage() }
            case "fullScreen":toggleFullscreen()
            case "freeze": camera.cancelDetection(); camera.frozen.toggle()
            case "auto": camera.quarterTurns = 0; camera.autoFrame()
            case "ocr": camera.recognize()
            case "ocrCopy": camera.recognize(copyResult:true)
            case "zoomIn": if !(NSApp.keyWindow?.firstResponder is NSTextView) { zoom = min(5,zoom+0.1) }
            case "zoomOut": if !(NSApp.keyWindow?.firstResponder is NSTextView) { zoom = max(1,zoom-0.1) }
            case "zoomReset": if !(NSApp.keyWindow?.firstResponder is NSTextView) { zoom = 1; pan = .zero }
            case "copy": camera.copyImage()
            default: break
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: AVCaptureDevice.wasConnectedNotification)) { _ in camera.refreshDevices() }
        .onReceive(NotificationCenter.default.publisher(for: AVCaptureDevice.wasDisconnectedNotification)) { _ in camera.refreshDevices() }
        .task {
            while !Task.isCancelled {
                try? await Task.sleep(for: .milliseconds(42))
                if recorder.recordingVideo { recorder.append(camera.annotatedFrame) }
            }
        }
        .task {
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(2))
                if camera.autoFraming && !camera.frozen { camera.autoFrame() }
                else { memory.check(camera) }
            }
        }
        .onChange(of: portraitCanvas) { _, _ in zoom = 1; pan = .zero }
        .onChange(of: displayMode) { _, _ in pan = .zero; zoom = 1 }
        .onChange(of: zoom) { _, value in if value == 1 { pan = .zero }; panStart = nil }
        .onChange(of: camera.layout) { _, _ in camera.strokes = []; camera.clearRepair() }
        .onChange(of: camera.customWidth) { _, _ in camera.strokes = []; camera.clearRepair() }
        .onChange(of: camera.customHeight) { _, _ in camera.strokes = []; camera.clearRepair() }
        .onChange(of: camera.crop) { _, _ in pan = .zero; camera.strokes = []; camera.clearRepair() }
        .onChange(of: camera.corners) { _, _ in pan = .zero; camera.strokes = []; camera.clearRepair() }
        .onChange(of: camera.moireReduction) { _, _ in camera.clearRepair() }
        .onChange(of: camera.moireStrength) { _, _ in camera.clearRepair() }
        .onChange(of: camera.sharpness) { _, _ in camera.clearRepair() }
        .onChange(of: camera.sharpening) { _, _ in camera.clearRepair() }
        .onChange(of: camera.selectedDevice) { _, _ in camera.cancelDetection(); camera.clearRepair(); camera.strokes = []; camera.corners = []; camera.frozen = false; annotating = false }

    }
}
