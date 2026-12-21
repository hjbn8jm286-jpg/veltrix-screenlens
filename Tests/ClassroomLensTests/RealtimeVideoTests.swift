import AppKit
import XCTest
import CoreMedia
import VideoToolbox
import CoreImage
import Combine
@testable import ClassroomLens

final class RealtimeVideoTests: XCTestCase {
    func testPairedLANChannelRejectsWrongKeyAndDetectsConnectionLoss() throws {
        let queue=DispatchQueue(label:"test.secure-video")
        let receiver=NearbyVideoChannel(queue:queue), sender=NearbyVideoChannel(queue:queue), other=NearbyVideoChannel(queue:queue)
        let rejected=expectation(description:"Unpaired client cannot use the listener")
        let ack=expectation(description:"Peer decoded payload before acknowledgement")
        let lost=expectation(description:"Notify transport to resume nearby delivery")
        let frame=Data(repeating:0xa5,count:250_000)
        queue.async {
            receiver.onOffer={offer in
                struct WrongKey: Encodable { let service:UUID; let key:Data }
                let data=try! JSONEncoder().encode(WrongKey(service:offer.service,key:Data(repeating:0,count:32)))
                other.onReady={ XCTFail("Wrong key was accepted") }
                other.onLost={ rejected.fulfill(); sender.connect(offer) }
                other.connect(try! JSONDecoder().decode(NearbyVideoChannel.Offer.self,from:data))
            }
            receiver.decode={ data in XCTAssertEqual(data,frame);return data == frame }
            sender.onReady={ XCTAssertTrue(sender.send(frame)) }
            sender.onAck={ valid in XCTAssertTrue(valid);ack.fulfill();receiver.stop() }
            sender.onLost={ lost.fulfill() }
            receiver.offer()
        }
        defer { queue.sync { receiver.stop();sender.stop();other.stop();receiver.onOffer=nil; sender.onReady=nil; sender.onAck=nil; other.onLost=nil } }
        wait(for:[rejected,ack,lost],timeout:12,enforceOrder:true)
    }

    @MainActor func testTwoPhysicalAppleSendersToMac() async throws {
        guard let run=ProcessInfo.processInfo.environment["LENS_PAIR_TEST"] else { throw XCTSkip("Requires two physical senders") }
        let cameras=[Camera(slot:1,nearbyLabel:run+"-m1"),Camera(slot:2,nearbyLabel:run+"-m2")]
        let suffixes=["-phone","-pad"]
        let live=ProcessInfo.processInfo.environment["LENS_LIVE_CAPTURE"] == "1"
        var deliveries=[[Double](),[Double]()]
        var arrivals=[[Double](),[Double]()]
        var sizes=[CGSize.zero,CGSize.zero]
        var subscriptions=Set<AnyCancellable>()
        for (slot,camera) in cameras.enumerated() {
            camera.setupNearby()
            camera.link.requestCameraWhenConnected=false
            camera.previewChanges.sink {
                if let size=camera.frame?.size,(live || size == CGSize(width:1080,height:1920)),camera.frameHostTime.isValid {
                    sizes[slot]=size
                    arrivals[slot].append(ProcessInfo.processInfo.systemUptime)
                    deliveries[slot].append(CMTimeSubtract(CMClockGetTime(CMClockGetHostTimeClock()), camera.frameHostTime).seconds*1000)
                }
            }.store(in:&subscriptions)
        }
        defer { for camera in cameras {camera.link.stop()} }
        let deadline=ContinuousClock.now + .seconds(50)
        while ContinuousClock.now < deadline && !cameras.enumerated().allSatisfy({ $1.link.invitation?.hasSuffix(run+suffixes[$0]) == true }) {
            try await Task.sleep(for:.milliseconds(30))
        }
        guard cameras.enumerated().allSatisfy({ $1.link.invitation?.hasSuffix(run+suffixes[$0]) == true }) else { XCTFail("Expected both test invitations");return }
        for camera in cameras {camera.link.answer(true)}
        if ProcessInfo.processInfo.environment["LENS_CAPTION_ROUTE"] == "1" {
            for (index,camera) in cameras.enumerated() {
                let received=expectation(description:"Isolated microphone on view "+String(index+1))
                received.assertForOverFulfill=false
                let expected=Data(repeating:index==0 ? 0x15 : 0x2a,count:640)
                let other=cameras[1-index].link.captionAudio
                let port=camera.link.captionAudio
                let subscription=port.listen {pcm in
                    XCTAssertEqual(Data(pcm.prefix(640)),expected)
                    received.fulfill()
                }
                XCTAssertFalse(other.requested)
                await fulfillment(of:[received],timeout:12)
                port.cancel(subscription)
            }
        }
        let until=ContinuousClock.now + .seconds(35)
        while ContinuousClock.now < until {
            if deliveries.allSatisfy({ !$0.isEmpty }) && cameras.allSatisfy({ $0.link.connected.isEmpty }) { break }
            try await Task.sleep(for:.milliseconds(25))
        }
        for (slot,values) in deliveries.enumerated() {
            XCTAssertGreaterThanOrEqual(values.count,70)
            if live, arrivals[slot].count>1 {
                let times=arrivals[slot]
                let gaps=zip(times.dropFirst(),times).map{($0-$1)*1000}.sorted()
                print("PHYSICAL Mac live slot \(slot+1) size=\(sizes[slot]) fps=\(Double(times.count-1)/(times.last!-times.first!)) inter-frame p95=\(gaps[Int(Double(gaps.count)*0.95)]) ms")
            }
            let sorted=values.sorted()
            if !sorted.isEmpty {print("PHYSICAL Mac slot \(slot+1) count=\(values.count) receive to preview p50=\(sorted[sorted.count/2]) p95=\(sorted[Int(Double(sorted.count)*0.95)]) ms")}
        }
    }

    func testHardwareCodecRoundTripAndOrientationChange() throws {
        let encoder = LiveVideoEncoder()
        let decoder = LiveVideoDecoder()
        let ci = CIContext()
        let space = CGColorSpaceCreateDeviceRGB()
        var jpegBytes = 0, videoBytes = 0
        var times: [Double] = []
        for (width, height) in [(1920, 1080), (1080, 1920)] {
            for i in 0..<15 {
                var allocated: CVPixelBuffer?
                let attributes = [kCVPixelBufferIOSurfacePropertiesKey as String: [:]] as CFDictionary
                XCTAssertEqual(CVPixelBufferCreate(nil, width, height, kCVPixelFormatType_32BGRA, attributes, &allocated), kCVReturnSuccess)
                let pixels = try XCTUnwrap(allocated)
                let bounds = CGRect(x: 0, y: 0, width: width, height: height)
                let lines = CIFilter(name: "CICheckerboardGenerator", parameters: ["inputWidth": 24])!.outputImage!.cropped(to: bounds)
                let mark = CGRect(x: 100 + i * 10, y: 100, width: 128, height: 128)
                let slide = CIImage(color: .white).cropped(to: mark).composited(over: lines)
                ci.render(slide, to: pixels, bounds: bounds, colorSpace: space)
                let jpeg = try XCTUnwrap(ci.jpegRepresentation(of: CIImage(cvPixelBuffer: pixels), colorSpace: space,
                    options: [kCGImageDestinationLossyCompressionQuality as CIImageRepresentationOption: 0.90]))
                let start = ProcessInfo.processInfo.systemUptime
                let packet = try XCTUnwrap(encoder.encode(pixels, time: CMTime(value: Int64(i), timescale: 30)))
                let picture = try XCTUnwrap(decoder.decode(packet))
                times.append((ProcessInfo.processInfo.systemUptime - start) * 1000)
                var displayImage: CGImage?
                XCTAssertEqual(VTCreateCGImageFromCVPixelBuffer(picture, options: nil, imageOut: &displayImage), noErr)
                XCTAssertEqual(displayImage?.width, width)
                XCTAssertEqual(CVPixelBufferGetWidth(picture), width)
                XCTAssertEqual(CVPixelBufferGetHeight(picture), height)
                var sample = [UInt8](repeating: 0, count: 4)
                ci.render(CIImage(cvPixelBuffer: picture), toBitmap: &sample, rowBytes: 4,
                    bounds: CGRect(x: mark.midX, y: mark.midY, width: 1, height: 1), format: .RGBA8, colorSpace: space)
                XCTAssertGreaterThan(sample[0], 225)
                jpegBytes += jpeg.count
                videoBytes += packet.count
            }
        }
        XCTAssertLessThan(videoBytes, jpegBytes)
        print("1080p synthetic moving marker, 30 frames: H264=\(videoBytes) JPEG=\(jpegBytes) bytes; median local encode+decode=\(times.sorted()[times.count / 2]) ms")
    }

    func testPortraitCanvasFollowsInputAndFitsTheAvailableHeight() {
        for input in [CGSize(width: 1080, height: 1920), CGSize(width: 1536, height: 2048)] {
            for width: CGFloat in [320, 1040] {
                let source = DisplayGeometry.orientedSource(input, turns: 0)
                let ratio = DisplayGeometry.canvasRatio(source: source, choice: "跟随来源")
                let canvas = DisplayGeometry.canvasSize(ratio: ratio, width: width, availableHeight: 620)
                XCTAssertLessThanOrEqual(canvas.height, 620)
                XCTAssertLessThanOrEqual(canvas.width, width)
                XCTAssertEqual(canvas.width / canvas.height, input.width / input.height, accuracy: 0.0001)
                let full = DisplayGeometry.size(image: input, viewport: CGSize(width: 1920, height: 1080), mode: "自适应")
                XCTAssertEqual(full.height, 1080, accuracy: 0.0001)
                XCTAssertEqual(full.width / full.height, input.width / input.height, accuracy: 0.0001)
                let rotated = DisplayGeometry.orientedSource(input, turns: 1)
                XCTAssertEqual(DisplayGeometry.canvasRatio(source: rotated, choice: "跟随来源"), 16.0/9)
                XCTAssertEqual(DisplayGeometry.canvasRatio(source: rotated, choice: "竖屏 9:16"), 9.0/16)
            }
        }
    }

    func testInvalidVideoReturnsNoFrame() {
        let decoder = LiveVideoDecoder()
        for packet in [Data(), Data("SLV1".utf8) + Data(repeating: 255, count: 100), Data(repeating: 0, count: 256)] {
            XCTAssertNil(decoder.decode(packet))
        }
    }

    @MainActor func testOnlyStageRefreshesForAnotherFrameOfSameSize() {
        let camera = Camera()
        var workspace = 0, stage = 0
        let workspaceChanges = camera.objectWillChange.sink { workspace += 1 }
        let stageChanges = camera.previewChanges.sink { stage += 1 }
        withExtendedLifetime((workspaceChanges, stageChanges)) {
            camera.frame = NSImage(size: NSSize(width: 32, height: 18))
            camera.frame = NSImage(size: NSSize(width: 32, height: 18))
            camera.frame = nil
            XCTAssertEqual(workspace, 2)
            XCTAssertEqual(stage, 3)
        }
    }
}
