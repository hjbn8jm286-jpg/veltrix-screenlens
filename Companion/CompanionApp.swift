import SwiftUI
import Combine
import AVFoundation
import UIKit
import CoreImage
import ImageIO
import PencilKit
import Vision

@main struct ScreenLensCompanionApp: App {
    @AppStorage("classroom.language") private var language="zh-Hans"
    var body: some Scene { WindowGroup { CompanionView().environment(\.locale,Locale(identifier:language)) } }
}

final class PhoneCamera: NSObject, ObservableObject, AVCaptureVideoDataOutputSampleBufferDelegate {
    let session = AVCaptureSession()
    let link:NearbyLink
    let receiver:MobileTLSReceiver
    init(label:String=""){link=NearbyLink(label:label);receiver=MobileTLSReceiver(channel:label.isEmpty ? "画面1":label);super.init()}
    let direct = DirectCameraLink()
    let queue = DispatchQueue(label: "classroom.phone.camera",qos:.userInteractive)
    let context = CIContext()
    @Published var devices: [AVCaptureDevice] = []
    @Published var selected = ""
    @Published var receiving = true {didSet{updateSendState();link.requestCameraWhenConnected=receiving;if !receiving{localReceiver=false;requestLocalCamera()};let receive=receiving;queue.async{if receive{self.session.stopRunning()}else if !self.session.inputs.isEmpty && !self.session.isRunning{self.session.startRunning()}}}}
    @Published var frozen = false
    @Published var recognizedText = ""
    let frameStream = CurrentValueSubject<UIImage?, Never>(nil)
    var received: UIImage? {
        get { frameStream.value }
        set { if newValue?.size != received?.size { objectWillChange.send() }; frameStream.send(newValue) }
    }
    @Published var status = "请选择摄像头并开启画面共享"
    @Published var sharing = false {didSet{updateSendState()}}
    @Published var sharingRequested = false
    @Published var quarterTurns = 0
    @Published var landscape = false
    @Published var zoom=1.0
    @Published var maximumZoom=8.0
    @Published var realtimePriority=true
    private func zoomBase(_ device:AVCaptureDevice)->Double{[AVCaptureDevice.DeviceType.builtInTripleCamera,.builtInDualWideCamera].contains(device.deviceType) ? device.virtualDeviceSwitchOverVideoZoomFactors.first?.doubleValue ?? 1:1}
    func setZoom(_ value:Double){
        zoom=min(max(1,value),maximumZoom)
        let desired=zoom
        queue.async {guard let device=(self.session.inputs.first as? AVCaptureDeviceInput)?.device else{return};do{try device.lockForConfiguration();device.videoZoomFactor=min(device.maxAvailableVideoZoomFactor,max(device.minAvailableVideoZoomFactor,CGFloat(desired*self.zoomBase(device))));device.unlockForConfiguration()}catch{DispatchQueue.main.async{self.status=error.localizedDescription}}}
    }
    @Published var transmissionQuality = "高清1080p"
    private let sendStateLock=NSLock()
    private var canSend=false
    private func updateSendState(){sendStateLock.lock();let enabled=sharing && !receiving;if enabled != canSend { sendEpoch &+= 1 };canSend=enabled;sendStateLock.unlock()}
    private var sendEpoch: UInt64 = 0
    private func sharingEpoch() -> UInt64? {
        sendStateLock.lock(); defer { sendStateLock.unlock() }
        return canSend ? sendEpoch : nil
    }
    private struct OutgoingFrame {
        let pixels: CVPixelBuffer
        let time: CMTime
        let jpegQuality: Double
        let fps: Int
        let epoch: UInt64
        let expires: TimeInterval
    }
    private typealias Permit = (generation: UInt64, video: Bool)
    private let jpegColorSpace = CGColorSpaceCreateDeviceRGB()
    private lazy var nearbySender = makeSender(nearby:true)
    private lazy var directSender = makeSender(nearby:false)

    private func makeSender(nearby: Bool) -> ReadyFrameWorker<OutgoingFrame, Permit> {
        let encoder = LiveVideoEncoder()
        var lastGeneration: UInt64?
        var lastEpoch: UInt64?
        return ReadyFrameWorker(queue:DispatchQueue(label:nearby ? "classroom.encode.nearby":"classroom.encode.direct",qos:.userInteractive), permit:{ [weak self] in
            guard let self else { return nil }
            return nearby ? link.framePermit() : direct.framePermit()
        }) { [weak self] frame, permit in
            guard let self, sharingEpoch() == frame.epoch, ProcessInfo.processInfo.systemUptime <= frame.expires else { return }
            if permit.video {
                if lastGeneration != permit.generation || lastEpoch != frame.epoch {
                    encoder.reset(); lastGeneration=permit.generation; lastEpoch=frame.epoch
                }
                if let packet=encoder.encode(frame.pixels,time:frame.time,framesPerSecond:frame.fps) {
                    guard sharingEpoch() == frame.epoch else { return }
                    if nearby { if !link.sendVideo(packet,ticket:permit.generation) {encoder.reset()} }
                    else {direct.sendFrame(packet,videoTicket:permit.generation)}
                    return
                }
                if nearby {link.disableVideo(permit.generation)} else {direct.disableVideo(permit.generation)}
                // Re-read the generation after switching to the compatibility format.
                return
            }
            guard let jpeg=context.jpegRepresentation(of:CIImage(cvPixelBuffer:frame.pixels),colorSpace:jpegColorSpace,
                options:[kCGImageDestinationLossyCompressionQuality as CIImageRepresentationOption:frame.jpegQuality]),
                sharingEpoch() == frame.epoch else { return }
            if nearby {link.sendFrame(jpeg,generation:permit.generation)} else {direct.sendFrame(jpeg,generation:permit.generation)}
        }
    }
    private var jpegQuality=0.90
    private var frameInterval=1.0/24
    private var interfaceOrientation:UIInterfaceOrientation = .portrait
    weak var previewLayer:AVCaptureVideoPreviewLayer?
    func rotate90(){quarterTurns=(quarterTurns+1)%4;applyRotation()}
    func selectFacing(_ position:AVCaptureDevice.Position){
        guard let device=devices.first(where:{$0.position==position}) else{status="此设备没有可用的该方向摄像头";return}
        chooseDevice(device.uniqueID)
    }
    func chooseDevice(_ id: String) { selected = id; select(id) }
    func updateInterfaceOrientation(_ value:UIInterfaceOrientation){
        guard value != .unknown,value != interfaceOrientation else{return}
        interfaceOrientation=value;landscape=value.isLandscape;applyRotation()
    }
    func attachPreview(_ layer:AVCaptureVideoPreviewLayer){previewLayer=layer;applyRotation()}
    private func applyRotation(){
        // Follow the interface quadrant, not gravity/horizon leveling. Physical tilt remains in the image.
        let orientation:AVCaptureVideoOrientation
        switch interfaceOrientation {
        case .landscapeLeft:orientation = .landscapeLeft
        case .landscapeRight:orientation = .landscapeRight
        case .portraitUpsideDown:orientation = .portraitUpsideDown
        default:orientation = .portrait
        }
        let offset=CGFloat(quarterTurns*90)
        let mirrored=devices.first(where:{$0.uniqueID==selected})?.position == .front
        func apply(_ connection:AVCaptureConnection){
            if connection.isVideoOrientationSupported{connection.videoOrientation=orientation}
            let angle=(connection.videoRotationAngle+offset).truncatingRemainder(dividingBy:360)
            if connection.isVideoRotationAngleSupported(angle){connection.videoRotationAngle=angle}
            if connection.isVideoMirroringSupported{connection.automaticallyAdjustsVideoMirroring=false;connection.isVideoMirrored=mirrored}
        }
        if let connection=previewLayer?.connection{apply(connection)}
        queue.async{if let connection=self.session.outputs.first?.connection(with:.video){apply(connection)}}
    }
    private var lastTime = 0.0
    @Published var localReceiver=false
    var captionPort:CaptionAudioPort? {
        switch sourceKind {case "apple":return link.captionAudio;case "direct":return receiver.captionAudio;default:return nil}
    }
    private var sourceKind="" {didSet{if sourceKind != oldValue {objectWillChange.send()}}}
    private lazy var receivedFrames=LatestFrameWorker<(Data,String,CMTime)>(queue:DispatchQueue(label:"screenlens.mobile.decode",qos:.userInteractive)){[weak self] packet in
        let data=packet.0
        guard let self,let source=CGImageSourceCreateWithData(data as CFData,nil),let properties=CGImageSourceCopyPropertiesAtIndex(source,0,nil) as? [CFString:Any],let width=properties[kCGImagePropertyPixelWidth] as? Int,let height=properties[kCGImagePropertyPixelHeight] as? Int,width>0,height>0,width<=8192,height<=8192,width*height<=34_000_000,let cg=CGImageSourceCreateImageAtIndex(source,0,[kCGImageSourceShouldCacheImmediately:true] as CFDictionary) else{return}
        let orientation=CGImagePropertyOrientation(rawValue:(properties[kCGImagePropertyOrientation] as? UInt32) ?? 1) ?? .up
        let oriented=CIImage(cgImage:cg).oriented(orientation)
        let result=orientation == .up ? cg:self.context.createCGImage(oriented,from:oriented.extent)
        if let result{self.frameDelivery.submit((result,packet.1,packet.2))}
    }
    private var lastArrival = CMTime.invalid
    private lazy var frameDelivery=LatestFrameWorker<(CGImage,String,CMTime)>(queue:.main){[weak self] packet in
        guard let self,self.receiving,!self.frozen else{return}
        let kind=packet.1
        guard kind=="local" ? self.localReceiver:kind=="apple" ? !self.link.connected.isEmpty:self.receiver.connected else{return}
        guard self.sourceKind.isEmpty || self.sourceKind==kind else{return}
        guard !self.lastArrival.isValid || packet.2 >= self.lastArrival else { return }; self.lastArrival = packet.2
        self.sourceKind=kind
        let image=packet.0;self.received=UIImage(cgImage:image)
        let value="实时输入 \(image.width) × \(image.height)";if self.status != value{self.status=value}
    }
    private var meetingPausedLocal = false
    func yieldCameraToMeeting(_ paused: Bool) async {
        await withCheckedContinuation { done in
            queue.async {
                if paused && self.session.isRunning {
                    self.meetingPausedLocal=true
                    self.session.stopRunning()
                } else if !paused && self.meetingPausedLocal {
                    self.meetingPausedLocal=false
                    if !self.session.inputs.isEmpty { self.session.startRunning() }
                }
                done.resume()
            }
        }
    }
    func startLocalReceiver(){sourceKind="local";localReceiver=true;refresh();requestLocalCamera()}
    func useAppleReceiver(){localReceiver=false;sourceKind="apple";queue.async{self.session.stopRunning()};link.requestCamera()}
    func useDirectReceiver(){localReceiver=false;sourceKind="direct";queue.async{self.session.stopRunning()}}

    func refresh() {
        devices = AVCaptureDevice.DiscoverySession(deviceTypes: [.builtInTripleCamera,.builtInDualWideCamera,.builtInDualCamera,.builtInWideAngleCamera,.external], mediaType: .video, position: .unspecified).devices.sorted{deviceRank($0)<deviceRank($1)}
    }
    private func deviceRank(_ device:AVCaptureDevice)->Int{switch device.deviceType{case .builtInTripleCamera:return 0;case .builtInDualWideCamera:return 1;case .builtInDualCamera:return 2;case .builtInWideAngleCamera:return 3;default:return 4}}
    private var configured = false
    func stopWallReceiver() {
        link.stop()
        receiver.stop()
        localReceiver = false
        sourceKind = ""
        received = nil
        queue.async { if self.session.isRunning { self.session.stopRunning() } }
    }
    func start() {
        if configured { link.start(); return }
        configured = true
        link.onQualityRequest = { [weak self] level in self?.setQuality(level) }
        direct.onQualityRequest = { [weak self] level in self?.setQuality(level) }
        link.onFacingRequest = { [weak self] direction in self?.selectFacing(direction == "front" ? .front : .back) }
        direct.onFacingRequest = { [weak self] direction in self?.selectFacing(direction == "front" ? .front : .back) }
        link.onCameraRequest = { [weak self] in self?.sharingRequested = true }
        refresh()
        let nearby=nearbySender, wired=directSender
        link.onFrameReady={nearby.transportReady()}
        direct.onFrameReady={wired.transportReady()}
        let incoming=receivedFrames
        let delivery = frameDelivery
        link.onVideoFrame = LiveVideoDecoder.handler(label: "classroom.mobile.apple.presentation") { delivery.submit(($0,"apple",$1)) }
        receiver.onVideoFrame = LiveVideoDecoder.handler(label: "classroom.mobile.direct.presentation") { delivery.submit(($0,"direct",$1)) }
        link.start()
        link.requestCameraWhenConnected=receiving
        link.onFrame={incoming.submit(($0,"apple",CMClockGetTime(CMClockGetHostTimeClock())))}
        receiver.onFrame={incoming.submit(($0,"direct",CMClockGetTime(CMClockGetHostTimeClock())))}
        receiver.onDisconnect={[weak self] in guard let self,self.sourceKind=="direct" else{return};self.sourceKind="";if !self.frozen{self.received=nil};self.status="通用设备已断开"}
        link.onDisconnect={[weak self] in guard let self,self.link.connected.isEmpty,!self.localReceiver,self.sourceKind != "direct" else{return};self.sourceKind="";if !self.frozen{self.received=nil};self.status="设备已断开，请重新连接"}
        if !receiving{requestLocalCamera()}
    }
    private func requestLocalCamera(){
        AVCaptureDevice.requestAccess(for: .video) { granted in
            DispatchQueue.main.async {
                if granted, let device = self.devices.first(where: { $0.position == .back }) ?? self.devices.first { self.selected = device.uniqueID; self.select(device.uniqueID) }
                else { self.status = "请在设置中允许摄像头权限" }
            }
        }
    }
    func recognize(image source:UIImage? = nil) {
        guard let image = (source ?? received)?.cgImage else { return }
        queue.async {
            let request = VNRecognizeTextRequest(); request.recognitionLevel = .accurate; request.recognitionLanguages = ["zh-Hans", "en-US"]
            do { try VNImageRequestHandler(cgImage: image).perform([request]); let text = (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }.joined(separator: "\n"); DispatchQueue.main.async { self.recognizedText = text } }
            catch { DispatchQueue.main.async { self.status = error.localizedDescription } }
        }
    }
    func setQuality(_ level:Int){transmissionQuality=["流畅720p","高清1080p","细节4K"][min(2,max(0,level))];select(selected)}
    func select(_ id: String) {
        let quality=transmissionQuality
        let instant = realtimePriority
        let presets:[AVCaptureSession.Preset]=quality=="细节4K" ? [.hd4K3840x2160,.hd1920x1080,.hd1280x720]:quality=="高清1080p" ? [.hd1920x1080,.hd1280x720]:[.hd1280x720]
        queue.async {
            guard let device = AVCaptureDevice(uniqueID: id) else { return }
            do {
                let input = try AVCaptureDeviceInput(device: device)
                self.session.beginConfiguration()
                let old = self.session.inputs
                old.forEach { self.session.removeInput($0) }
                if self.session.canAddInput(input) { self.session.addInput(input) }
                else { old.forEach { if self.session.canAddInput($0) { self.session.addInput($0) } } }
                for preset in presets where self.session.canSetSessionPreset(preset){self.session.sessionPreset=preset;break}
                self.jpegQuality=quality=="细节4K" ? 0.95:quality=="高清1080p" ? 0.90:0.80
                self.frameInterval=instant ? 1.0/30:(quality=="细节4K" ? 1.0/15:quality=="高清1080p" ? 1.0/24:1.0/30)
                do{try device.lockForConfiguration();let base=self.zoomBase(device);let maxZoom=min(8,Double(device.maxAvailableVideoZoomFactor)/base);let value=min(maxZoom,self.zoom);device.videoZoomFactor=max(device.minAvailableVideoZoomFactor,CGFloat(value*base));if device.isFocusModeSupported(.continuousAutoFocus){device.focusMode = .continuousAutoFocus};if device.isExposureModeSupported(.continuousAutoExposure){device.exposureMode = .continuousAutoExposure};device.unlockForConfiguration();DispatchQueue.main.async{self.maximumZoom=maxZoom;self.zoom=value}}catch{}
                if self.session.outputs.isEmpty {
                    let output = AVCaptureVideoDataOutput(); output.alwaysDiscardsLateVideoFrames = true
                    output.setSampleBufferDelegate(self, queue: self.queue)
                    if self.session.canAddOutput(output) { self.session.addOutput(output) }
                }
                if let output = self.session.outputs.first as? AVCaptureVideoDataOutput {
                    let nv12 = kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
                    if output.availableVideoPixelFormatTypes.contains(nv12) {
                        output.videoSettings = [kCVPixelBufferPixelFormatTypeKey as String: nv12]
                    }
                    if let connection = output.connection(with: .video), connection.isVideoStabilizationSupported {
                        connection.preferredVideoStabilizationMode = .off
                    }
                }
                self.session.commitConfiguration()
                if let actual=(self.session.inputs.first as? AVCaptureDeviceInput)?.device, instant {
                    self.configureRealtimeCadence(actual)
                }
                DispatchQueue.main.async { self.applyRotation() }
                if !self.session.isRunning { self.session.startRunning() }
                DispatchQueue.main.async { self.status = device.localizedName+" · "+quality+"（以设备实际输出为准）" }
            } catch { DispatchQueue.main.async { self.status = error.localizedDescription } }
        }
    }
    // Presets may choose a 30 Hz format even on a 60 Hz camera. Negotiate after the
    // preset commits, preserving its dimensions, colour format and lens field of view.
    private func configureRealtimeCadence(_ device: AVCaptureDevice) {
        let original=device.activeFormat
        let size=CMVideoFormatDescriptionGetDimensions(original.formatDescription)
        let subtype=CMFormatDescriptionGetMediaSubType(original.formatDescription)
        func supports(_ format: AVCaptureDevice.Format, _ fps: Double) -> Bool {
            format.videoSupportedFrameRateRanges.contains { $0.minFrameRate <= fps && $0.maxFrameRate >= fps }
        }
        let chosen: AVCaptureDevice.Format
        if supports(original,60) { chosen=original }
        else {
            chosen=device.formats.first { format in
                let candidate=CMVideoFormatDescriptionGetDimensions(format.formatDescription)
                return candidate.width == size.width && candidate.height == size.height &&
                    CMFormatDescriptionGetMediaSubType(format.formatDescription) == subtype &&
                    abs(format.videoFieldOfView-original.videoFieldOfView)<0.5 &&
                    format.isVideoBinned == original.isVideoBinned && format.isVideoHDRSupported == original.isVideoHDRSupported &&
                    format.supportedColorSpaces.contains(device.activeColorSpace) && supports(format,60)
            } ?? original
        }
        guard let fps=[60,30].first(where:{supports(chosen,Double($0))}) else { return }
        session.beginConfiguration()
        defer {session.commitConfiguration()}
        do {
            try device.lockForConfiguration()
            defer {device.unlockForConfiguration()}
            if device.activeFormat !== chosen {
                let zoom=device.videoZoomFactor
                device.activeFormat=chosen
                device.videoZoomFactor=min(device.maxAvailableVideoZoomFactor,max(device.minAvailableVideoZoomFactor,zoom))
            }
            device.activeVideoMinFrameDuration=CMTime(value:1,timescale:Int32(fps))
            // Permit a longer exposure when ambient light is low.
            device.activeVideoMaxFrameDuration=CMTime(value:1,timescale:Int32(supports(chosen,30) ? 30 : fps))
            frameInterval=1/Double(fps)
        } catch { /* Preserve the preset's working capture rate when the device is busy. */ }
    }
    func captureOutput(_ output: AVCaptureOutput, didOutput sampleBuffer: CMSampleBuffer, from connection: AVCaptureConnection) {
        let time = CMTimeGetSeconds(CMSampleBufferGetPresentationTimeStamp(sampleBuffer))
        if localReceiver && receiving {
            guard !frozen,let buffer=CMSampleBufferGetImageBuffer(sampleBuffer),let cg=context.createCGImage(CIImage(cvPixelBuffer:buffer),from:CIImage(cvPixelBuffer:buffer).extent) else{return};frameDelivery.submit((cg,"local",CMClockGetTime(CMClockGetHostTimeClock())));return
        }
        guard let epoch = sharingEpoch(), time - lastTime >= frameInterval * 0.98 || time < lastTime,
              let buffer = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        lastTime = time
        let sample=OutgoingFrame(pixels:buffer,time:CMSampleBufferGetPresentationTimeStamp(sampleBuffer),jpegQuality:jpegQuality,
            fps:Int((1/frameInterval).rounded()),epoch:epoch,expires:ProcessInfo.processInfo.systemUptime + frameInterval*1.5)
        nearbySender.submit(sample)
        directSender.submit(sample)
    }
}

struct PhonePreview: UIViewRepresentable {
    let camera: PhoneCamera
    final class Surface: UIView {
        weak var camera:PhoneCamera?
        override class var layerClass:AnyClass{AVCaptureVideoPreviewLayer.self}
        override func layoutSubviews(){super.layoutSubviews();if let orientation=window?.windowScene?.interfaceOrientation{camera?.updateInterfaceOrientation(orientation)}}
    }
    func makeUIView(context: Context) -> Surface {
        let view = Surface(); view.camera=camera; let layer = view.layer as! AVCaptureVideoPreviewLayer
        layer.session = camera.session; camera.attachPreview(layer); layer.videoGravity = .resizeAspect
        return view
    }
    func updateUIView(_ view: Surface, context: Context) { if let orientation=view.window?.windowScene?.interfaceOrientation{camera.updateInterfaceOrientation(orientation)} }
}

/// The preview is always the first child of the same layout. Toggling the controls
/// resizes its existing AVCaptureVideoPreviewLayer while the camera keeps running.
struct SenderViewfinder<Controls: View>: View {
    let camera: PhoneCamera
    let fullscreen: Bool
    @ViewBuilder var controls: () -> Controls
    @State private var pinchStart: Double?

    var body: some View {
        GeometryReader { geometry in
            let landscape = camera.landscape
            let layout = landscape ? AnyLayout(HStackLayout(spacing: 12)) : AnyLayout(VStackLayout(spacing: 12))
            layout {
                PhonePreview(camera: camera)
                    .frame(maxWidth: .infinity, maxHeight: .infinity).clipped()
                    .simultaneousGesture(MagnificationGesture().onChanged { value in
                        if pinchStart == nil { pinchStart = camera.zoom }
                        camera.setZoom((pinchStart ?? camera.zoom) * Double(value))
                    }.onEnded { _ in pinchStart = nil })
                if !fullscreen {
                    ScrollView { controls() }
                        .frame(width: landscape ? min(300, geometry.size.width * 0.4) : nil,
                               height: landscape ? nil : 180)
                }
            }
        }
    }
}

struct CompanionView: View {
    @Environment(\.locale) private var interfaceLocale
    @Environment(\.scenePhase) private var scenePhase
    @StateObject private var senderMic=SenderCaptionMic()
    private var micControl: some View {
        VStack(alignment:.leading,spacing:3) {
            Toggle("共享字幕麦克风",isOn:Binding(get:{senderMic.allowed},set:senderMic.setAllowed)).disabled(!camera.sharing)
            if !senderMic.status.isEmpty {Text(L(senderMic.status)).font(.caption)}
        }
    }
    @StateObject private var meeting = MeetingSession()
    @State private var meetingOpen=false
    @StateObject var camera = PhoneCamera()
    @State private var canvas = PKCanvasView()
    @State private var ink = false
    @State private var penColor=Color.yellow
    @AppStorage("classroom.ocrIncludesInk") private var ocrIncludesInk=false
    @State private var scale = 1.0
    @State private var previewFullscreen=false
    @State private var receiverFullscreen=false
    private var immersive: Bool { camera.receiving ? receiverFullscreen : previewFullscreen }
    private var senderZoom:some View {
        HStack {Text(String(format:"%.2f×",camera.zoom)).monospacedDigit();Slider(value:Binding(get:{camera.zoom},set:{camera.setZoom($0)}),in:1...max(1.01,camera.maximumZoom));Button("重置"){camera.setZoom(1)}}
    }
    @State private var shareImage: UIImage?
    @State private var sharingImage = false
    private func annotated(_ image: UIImage) -> UIImage {
        let format = UIGraphicsImageRendererFormat(); format.scale = 1
        return UIGraphicsImageRenderer(size: image.size, format: format).image { _ in
            image.draw(in: CGRect(origin: .zero, size: image.size))
            guard canvas.bounds.width > 0, canvas.bounds.height > 0 else { return }
            canvas.drawing.image(from: canvas.bounds, scale: 1).draw(in: CGRect(origin: .zero, size: image.size))
        }
    }
    var body: some View {
        let _ = interfaceLocale
        
        NavigationStack {
            VStack {
                if !immersive { HStack { Picker("设备角色", selection: $camera.receiving) { Text("摄像头发射端").tag(false); Text("画面接收端").tag(true) }.pickerStyle(.segmented);Button { meetingOpen=true }label:{Image(systemName:"person.3").accessibilityLabel("远程课堂")} } }
                if camera.receiving {
                    MobileClassroomWorkspace(camera:camera, immersive:$receiverFullscreen)
                } else {
                    if !previewFullscreen {
                    Button("全屏相机"){previewFullscreen=true}
                    senderZoom
                    Toggle("即时优先（保持采集画质）",isOn:$camera.realtimePriority).onChange(of:camera.realtimePriority){_,_ in camera.select(camera.selected)}
                    }
                    SenderViewfinder(camera: camera, fullscreen: previewFullscreen) {
                        VStack(alignment: .leading, spacing: 12) {
                            HStack {
                                Button(L("旋转90°（\(camera.quarterTurns*90)°）")) { camera.rotate90() }
                                Picker("传输画质", selection: Binding(get: { camera.transmissionQuality }, set: {
                                    camera.transmissionQuality = $0; camera.select(camera.selected)
                                })) {
                                    Text("流畅720p").tag("流畅720p")
                                    Text("高清1080p").tag("高清1080p")
                                    Text("细节4K").tag("细节4K")
                                }
                            }
                            Picker("前置 / 后置 / USB 摄像头", selection: Binding(get: { camera.selected }, set: camera.chooseDevice)) {
                                ForEach(camera.devices, id: \.uniqueID) { device in
                                    Text(verbatim: device.localizedName).tag(device.uniqueID)
                                }
                            }
                            Toggle("共享摄像头画面", isOn: $camera.sharing)
                            micControl
                        }
                    }.frame(minHeight:180).overlay(alignment:.bottom) {
                        if previewFullscreen {
                            VStack { Button("退出全屏"){previewFullscreen=false}.keyboardShortcut(.escape,modifiers:[]); senderZoom; micControl }
                                .padding().background(.ultraThinMaterial).padding()
                        }
                    }

                }
                if !camera.receiving && !previewFullscreen {
                Button("刷新 USB / 内置摄像头") { camera.refresh() }
                NearbyControls(link: camera.link)
                DirectCameraControls(link:camera.direct)
                Text(L(camera.status)).font(.caption)
                Text("共享仅在开关开启且设备连接后发送。USB 输入取决于系统及硬件支持。").font(.caption).foregroundStyle(.secondary)
                }
            }.padding(immersive ? 0 : 16)
             .ignoresSafeArea(.container, edges: immersive ? .all : [])
             .navigationTitle("课堂扩屏").navigationBarTitleDisplayMode(.inline)
             .toolbar(immersive ? .hidden : .visible, for:.navigationBar)
        }.sheet(isPresented:$meetingOpen){MeetingPanel(meeting:meeting)}.statusBarHidden(immersive).persistentSystemOverlays(immersive ? .hidden : .automatic).task {meeting.prepareCamera = { flag in await camera.yieldCameraToMeeting(flag) };camera.start();senderMic.observe([camera.link.captionAudio,camera.direct.captionAudio]);senderMic.setSharing(camera.sharing && !camera.receiving)}
        .onChange(of:camera.sharing && !camera.receiving){_,sharing in senderMic.setSharing(sharing)}
        .onReceive(camera.link.$connected.combineLatest(camera.direct.$connected)){peers,direct in
            if peers.isEmpty && !direct && senderMic.allowed {senderMic.setAllowed(false)}
        }
        .onChange(of:scenePhase){_,phase in if phase == .background {senderMic.setAllowed(false)}}.onAppear{UIApplication.shared.isIdleTimerDisabled=true}.onDisappear{senderMic.setSharing(false);UIApplication.shared.isIdleTimerDisabled=false}
        .alert("允许共享摄像头？",isPresented:$camera.sharingRequested) {
            Button("开始共享") { camera.receiving = false; camera.sharing = true }
            Button("取消",role:.cancel) { }
        } message: { Text("已连接的设备请求接收画面，确认后开始发送。") }
        .onChange(of:camera.received?.size) { _, _ in canvas.drawing = PKDrawing() }
        .sheet(isPresented: $sharingImage) { if let shareImage { NativeShare(image: shareImage) } }
        .onReceive(NotificationCenter.default.publisher(for: AVCaptureDevice.wasConnectedNotification)) { _ in camera.refresh() }
        .onReceive(NotificationCenter.default.publisher(for: AVCaptureDevice.wasDisconnectedNotification)) { _ in camera.refresh() }
    }
}
struct NearbyControls: View {
    @Environment(\.locale) private var interfaceLocale
    @ObservedObject var link: NearbyLink
    var body: some View {
        let _ = interfaceLocale
        
        VStack {
            HStack { Button("发现附近设备") { link.start() }; Button("断开") { link.stop() } }
            Menu(L("选择设备（\(link.peers.count)）")) { ForEach(link.peers, id: \.self) { peer in Button(peer.displayName) { link.connect(peer) } } }
            Text(L(link.status)).font(.caption)
        }.alert("允许连接？", isPresented: Binding(get: { link.invitation != nil }, set: { if !$0 { link.answer(false) } })) {
            Button("允许") { link.answer(true) }; Button("拒绝", role: .cancel) { link.answer(false) }
        } message: { Text(link.invitation ?? "") }
    }
}
