import XCTest
import Combine
import QuartzCore
import CoreGraphics
#if os(macOS)
@testable import ClassroomLens
#else
@testable import ScreenLensCompanion
#endif

final class ScreenWallTests: XCTestCase {
    func testFourToNineAndLiveRerouting() {
        var wall = ScreenWallRouting()
        XCTAssertEqual(wall.sources, [1, 2, 3, 4])
        for id in 5...9 { XCTAssertEqual(wall.add(), id) }
        XCTAssertNil(wall.add())
        wall.route(9, to: 4)
        wall.route(4, to: 2)
        XCTAssertEqual(wall.origin(of: 9), 2)
        wall.route(2, to: 9)
        XCTAssertEqual(wall.origin(of: 2), 2)
        wall.route(4, to: 4)
        XCTAssertEqual(wall.origin(of: 9), 4)
        wall.route(0, to: 20)
        XCTAssertEqual(wall.sources.count, 9)
    }

    @MainActor func testNineLayersSeeNewestFrameAndDetachAfterReroute() throws {
        func frame(white: CGFloat) throws -> CGImage {
            let ctx = try XCTUnwrap(CGContext(data: nil, width: 1920, height: 1080, bitsPerComponent: 8,
                                              bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                                              bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue))
            ctx.setFillColor(gray: white, alpha: 1)
            ctx.fill(CGRect(x: 0, y: 0, width: 1920, height: 1080))
            return try XCTUnwrap(ctx.makeImage())
        }
        let a = try frame(white: 0), b = try frame(white: 1)
        let feeds = (1...9).map { _ in PassthroughSubject<CGImage?, Never>() }
        let layers = (1...9).map { _ in CALayer() }
        let subscriptions = (1...9).map { _ in WallPixels.Coordinator() }
        defer { withExtendedLifetime(subscriptions) {} }
        func attach(_ tile: Int, to source: Int) {
            let feed = feeds[source]
            subscriptions[tile].update(layers[tile], view: WallPixels(owner: ObjectIdentifier(feed),
                      image: { nil }, changes: feed.eraseToAnyPublisher()))
        }
        for slot in layers.indices {
            attach(slot, to: slot)
            feeds[slot].send(slot.isMultiple(of: 2) ? a : b)
        }
        for slot in layers.indices {
            XCTAssertTrue(layers[slot].contents as AnyObject? === (slot.isMultiple(of: 2) ? a : b))
            attach(slot, to: 0)
        }
        for n in 0..<60 { feeds[0].send(n.isMultiple(of: 2) ? a : b) }
        for slot in layers.indices.dropFirst() { feeds[slot].send(a) }
        for slot in layers.indices { XCTAssertTrue(layers[slot].contents as AnyObject? === b, "View \(slot+1)") }
        feeds[0].send(nil)
        XCTAssertTrue(layers.allSatisfy { $0.contents == nil })
    }
}
