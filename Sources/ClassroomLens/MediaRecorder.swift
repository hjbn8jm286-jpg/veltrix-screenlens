import AppKit
import AVFoundation
import SwiftUI

final class MediaRecorder: NSObject, ObservableObject, AVAudioRecorderDelegate {
    let slot:Int
    init(slot:Int=1){self.slot=slot;super.init()}
    private static var reserved:Set<URL>=[]
    private var videoURL:URL?
    @Published var recordingVideo = false
    @Published var recordingAudio = false
    @Published var finishingVideo = false
    @Published var status = "视频录制包含当前处理画面与批注；录音单独保存"
    private var writer: AVAssetWriter?
    private var input: AVAssetWriterInput?
    private var adaptor: AVAssetWriterInputPixelBufferAdaptor?
    private var startTime = 0.0
    private var size = CGSize.zero
    private var audio: AVAudioRecorder?
    func startVideo(_ image: NSImage?, destination: URL? = nil) {
        guard !recordingVideo, !finishingVideo, let cg = image?.cgImage(forProposedRect: nil, context: nil, hints: nil) else { return }
        let url: URL
        if let destination { url = destination }
        else {
            let panel = NSSavePanel(); panel.allowedContentTypes = [.quickTimeMovie]; panel.nameFieldStringValue = "课堂录像-画面\(slot).mov"
            guard panel.runModal() == .OK, let selected = panel.url else { return }; url = selected
        }
        guard !Self.reserved.contains(url.standardizedFileURL) else{status="此文件正在另一画面录制，请选择不同文件名";return}
        do {
            // A save panel replacement is explicit; writer requires a nonexistent output.
            if FileManager.default.fileExists(atPath: url.path) { try FileManager.default.removeItem(at: url) }
            let scale = min(1, 3840 / Double(max(cg.width,cg.height)))
            let width = max(2, Int(Double(cg.width)*scale)/2*2), height = max(2, Int(Double(cg.height)*scale)/2*2)
            size = CGSize(width: width, height: height)
            let writer = try AVAssetWriter(outputURL: url, fileType: .mov)
            let input = AVAssetWriterInput(mediaType: .video, outputSettings: [AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: width, AVVideoHeightKey: height, AVVideoCompressionPropertiesKey: [AVVideoAverageBitRateKey: max(8_000_000, width*height*5)]])
            input.expectsMediaDataInRealTime = true
            let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32ARGB, kCVPixelBufferWidthKey as String: width, kCVPixelBufferHeightKey as String: height, kCVPixelBufferCGImageCompatibilityKey as String: true, kCVPixelBufferCGBitmapContextCompatibilityKey as String: true])
            guard writer.canAdd(input) else { throw RecorderError.configuration }
            writer.add(input)
            guard writer.startWriting() else { throw writer.error ?? RecorderError.configuration }
            writer.startSession(atSourceTime: .zero)
            self.writer = writer; self.input = input; self.adaptor = adaptor; self.videoURL=url.standardizedFileURL;Self.reserved.insert(url.standardizedFileURL)
            startTime = ProcessInfo.processInfo.systemUptime; recordingVideo = true; status = "正在录制处理后的画面（无音轨，可同时单独录音）"
        } catch { status = error.localizedDescription }
    }
    enum RecorderError: Error { case configuration }
    func append(_ image: NSImage?) {
        guard recordingVideo, let writer, writer.status == .writing, let input, input.isReadyForMoreMediaData, let adaptor, let pool = adaptor.pixelBufferPool, let cg = image?.cgImage(forProposedRect: nil, context: nil, hints: nil) else { return }
        var buffer: CVPixelBuffer?
        guard CVPixelBufferPoolCreatePixelBuffer(nil, pool, &buffer) == kCVReturnSuccess, let buffer else { return }
        CVPixelBufferLockBaseAddress(buffer, []); defer { CVPixelBufferUnlockBaseAddress(buffer, []) }
        guard let context = CGContext(data: CVPixelBufferGetBaseAddress(buffer), width: Int(size.width), height: Int(size.height), bitsPerComponent: 8, bytesPerRow: CVPixelBufferGetBytesPerRow(buffer), space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipFirst.rawValue) else { return }
        context.setFillColor(CGColor(gray: 0, alpha: 1)); context.fill(CGRect(origin: .zero, size: size))
        let scale = min(size.width / CGFloat(cg.width), size.height / CGFloat(cg.height))
        let w = CGFloat(cg.width)*scale, h = CGFloat(cg.height)*scale
        context.interpolationQuality = .high
        context.draw(cg, in: CGRect(x: (size.width-w)/2, y: (size.height-h)/2, width: w, height: h))
        if !adaptor.append(buffer, withPresentationTime: CMTime(seconds: ProcessInfo.processInfo.systemUptime-startTime, preferredTimescale: 600)) { status = writer.error?.localizedDescription ?? "录像写入失败"; stopVideo() }
    }
    func stopVideo() {
        guard recordingVideo, let writer else { return }
        recordingVideo = false
        guard writer.status == .writing else { status = writer.error?.localizedDescription ?? "录像写入失败"; if let url=videoURL{Self.reserved.remove(url)};self.videoURL=nil; self.writer = nil; self.input = nil; self.adaptor = nil; return }
        finishingVideo = true; input?.markAsFinished()
        status = "正在完成录像文件…"
        writer.finishWriting { DispatchQueue.main.async { self.status = writer.status == .completed ? "录像已保存" : writer.error?.localizedDescription ?? "录像保存失败"; self.writer = nil; self.input = nil; self.adaptor = nil; if let url=self.videoURL{Self.reserved.remove(url)};self.videoURL=nil;self.finishingVideo = false } }
    }
    func startAudio() {
        AVCaptureDevice.requestAccess(for: .audio) { granted in DispatchQueue.main.async {
            guard granted else { self.status = "请在系统设置允许麦克风录音"; return }
            let panel = NSSavePanel(); panel.allowedContentTypes = [.mpeg4Audio]; panel.nameFieldStringValue = "课堂录音-画面\(self.slot).m4a"
            guard panel.runModal() == .OK, let url = panel.url else { return }
            guard !Self.reserved.contains(url.standardizedFileURL) else{self.status="此文件正在另一画面录制，请选择不同文件名";return}
            do {
                let recorder = try AVAudioRecorder(url: url, settings: [AVFormatIDKey: kAudioFormatMPEG4AAC, AVSampleRateKey: 48000, AVNumberOfChannelsKey: 1, AVEncoderAudioQualityKey: AVAudioQuality.high.rawValue])
                recorder.delegate = self
                guard recorder.record() else { throw RecorderError.configuration }
                Self.reserved.insert(url.standardizedFileURL);self.audio = recorder; self.recordingAudio = true; self.status = "正在录音：系统默认麦克风采集环境及说话声"
            } catch { self.status = error.localizedDescription }
        } }
    }
    func stopAudio() { if let url=audio?.url{Self.reserved.remove(url.standardizedFileURL)};audio?.stop(); audio = nil; recordingAudio = false; status = "录音已保存" }
    func audioRecorderEncodeErrorDidOccur(_ recorder: AVAudioRecorder, error: Error?) { Self.reserved.remove(recorder.url.standardizedFileURL); recordingAudio = false; status = error?.localizedDescription ?? "录音编码失败" }
}
struct RecordingControls: View {
    @Environment(\.locale) private var interfaceLocale
    @ObservedObject var recorder: MediaRecorder
    var image: () -> NSImage?
    var body: some View {
        let _ = interfaceLocale
        
        VStack(alignment: .leading) {
            HStack {
                Button(LocalizedStringKey(recorder.recordingVideo ? "停止录像" : "录制当前画面")) { if recorder.recordingVideo { recorder.stopVideo() } else { recorder.startVideo(image()) } }.disabled(recorder.finishingVideo)
                Button(LocalizedStringKey(recorder.recordingAudio ? "停止录音" : "麦克风录音")) { if recorder.recordingAudio { recorder.stopAudio() } else { recorder.startAudio() } }
                if recorder.recordingVideo || recorder.recordingAudio { Image(systemName: "record.circle.fill").foregroundStyle(.red); Text("正在录制") }
            }
            Text(L(recorder.status)).font(.caption).foregroundStyle(.secondary)
        }
    }
}
