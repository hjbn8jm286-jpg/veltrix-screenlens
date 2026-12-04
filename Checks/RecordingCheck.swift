import AppKit
import AVFoundation

@main struct RecordingCheck {
    @MainActor static func main() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let url = folder.appendingPathComponent("fixture.mov")
        let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 640, pixelsHigh: 360, bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
        NSGraphicsContext.saveGraphicsState(); NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: bitmap)
        NSColor.blue.setFill(); NSRect(x: 0,y: 0,width:640,height:360).fill()
        NSColor.yellow.setFill(); NSRect(x:30,y:30,width:100,height:100).fill()
        NSGraphicsContext.restoreGraphicsState()
        let image = NSImage(size: NSSize(width:640,height:360)); image.addRepresentation(bitmap)
        let recorder = MediaRecorder(); recorder.startVideo(image, destination: url)
        precondition(recorder.recordingVideo, recorder.status)
        let conflict=MediaRecorder(slot:2);conflict.startVideo(image,destination:url)
        precondition(!conflict.recordingVideo && conflict.status.contains("另一画面"))
        for _ in 0..<10 { recorder.append(image); try await Task.sleep(for: .milliseconds(80)) }
        recorder.stopVideo()
        for _ in 0..<100 where recorder.finishingVideo { try await Task.sleep(for: .milliseconds(50)) }
        precondition(!recorder.finishingVideo && recorder.status == "录像已保存", recorder.status)
        let asset = AVURLAsset(url:url)
        let duration = try await asset.load(.duration)
        let tracks = try await asset.loadTracks(withMediaType: .video)
        precondition(tracks.count == 1)
        let size = try await tracks[0].load(.naturalSize)
        precondition(size.width == 640 && size.height == 360)
        precondition(CMTimeGetSeconds(duration) > 0.5)
        print("PASS: synthetic processed-frame recording, 640×360, valid duration and video track")
    }
}
