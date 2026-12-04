import XCTest
import CoreGraphics
import CoreVideo
import LiveKit
@testable import ClassroomLens

private final class MeetingFrameProbe: NSObject, VideoRenderer, @unchecked Sendable {
    let isAdaptiveStreamEnabled = true
    let adaptiveStreamSize = CGSize(width: 640, height: 360)
    private let lock = NSLock()
    private var frames = 0
    private var minimum: UInt8 = 255
    private var maximum: UInt8 = 0
    var showsMovement: Bool { lock.withLock { frames >= 2 && Int(maximum)-Int(minimum)>40 } }
    func render(frame: VideoFrame) {
        guard !showsMovement, let pixels=frame.toCVPixelBuffer() else { return }
        CVPixelBufferLockBaseAddress(pixels,.readOnly)
        defer {CVPixelBufferUnlockBaseAddress(pixels,.readOnly)}
        let address=CVPixelBufferIsPlanar(pixels) ? CVPixelBufferGetBaseAddressOfPlane(pixels,0) : CVPixelBufferGetBaseAddress(pixels)
        guard let address else{return}
        let level=address.load(as:UInt8.self)
        lock.withLock { frames += 1;minimum=min(minimum,level);maximum=max(maximum,level) }
    }
}

final class MeetingMediaTests: XCTestCase {
    @MainActor func testNativePublisherAndListener() async throws {
        let env = ProcessInfo.processInfo.environment
        guard let address = env["SCREENLENS_TEST_MEETING_URL"],
              let credentialFile = env["SCREENLENS_TEST_MEETING_CREDENTIALS"] else {
            throw XCTSkip("Requires the isolated local meeting fixture.")
        }
        let data = try Data(contentsOf: URL(fileURLWithPath: credentialFile))
        let keys = try JSONDecoder().decode([String:String].self, from: data)
        let host = MeetingSession(), listener = MeetingSession()
        try await host.enter(address:address,name:"Native host",code:"",hostKey:try XCTUnwrap(keys["host"]),create:true)
        do {
            try await host.action("invite",["role":"listener"])
            try await listener.enter(address:address,name:"Native listener",code:host.invite,hostKey:"",create:false)
            let canvas = try XCTUnwrap(CGContext(data:nil,width:640,height:360,bitsPerComponent:8,bytesPerRow:0,
                                                 space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGImageAlphaInfo.noneSkipLast.rawValue))
            canvas.setFillColor(CGColor(gray:0.65,alpha:1))
            canvas.fill(CGRect(x:0,y:0,width:640,height:360))
            let frame = try XCTUnwrap(canvas.makeImage())
            canvas.setFillColor(CGColor(gray:0.15,alpha:1))
            canvas.fill(CGRect(x:0,y:0,width:640,height:360))
            let alternate=try XCTUnwrap(canvas.makeImage())
            var tick=0
            host.currentPicture = { _ in frame }
            let pump = Task { @MainActor in
                while !Task.isCancelled {
                    host.pump { slot in (tick/4 + slot).isMultiple(of:2) ? frame:alternate }
                    tick += 1
                    try? await Task.sleep(for:.milliseconds(41))
                }
            }
            defer { pump.cancel() }
            for slot in 1...9 { try await host.publish(slot:slot,enabled:true) }
            host.caption("Shared captions")
            for _ in 0..<100 where listener.videos.count != 9 || listener.liveCaption != "Shared captions" {
                try await Task.sleep(for:.milliseconds(100))
            }
            XCTAssertEqual(listener.liveCaption,"Shared captions")
            XCTAssertEqual(listener.videos.count,9)
            let probes=listener.videos.map { video in
                let rendered=MeetingFrameProbe()
                video.track.add(videoRenderer:rendered)
                return (video.track,rendered)
            }
            for _ in 0..<120 where probes.contains(where:{!$0.1.showsMovement}) {try await Task.sleep(for:.milliseconds(100))}
            for (track,probe) in probes {
                track.remove(videoRenderer:probe)
                XCTAssertTrue(probe.showsMovement, "Every slot must deliver changing decoded pixels")
            }
            for slot in 1...9 {try await host.publish(slot:slot,enabled:false)}
            try await listener.leave()
        } catch {
            try? await host.leave()
            throw error
        }
        try await host.leave()
    }
}
