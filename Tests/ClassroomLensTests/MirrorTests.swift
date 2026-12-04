import XCTest
import AppKit
@testable import ClassroomLens

final class MirrorTests:XCTestCase {
    func testMirrorChangesPixelsAndKeepsInkAligned()throws {
        let context=CGContext(data:nil,width:20,height:10,bitsPerComponent:8,bytesPerRow:0,space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGImageAlphaInfo.premultipliedLast.rawValue)!
        context.setFillColor(CGColor(red:1,green:0,blue:0,alpha:1));context.fill(CGRect(x:0,y:0,width:10,height:10))
        context.setFillColor(CGColor(red:0,green:0,blue:1,alpha:1));context.fill(CGRect(x:10,y:0,width:10,height:10))
        let camera=Camera();camera.enlargement="关闭"
        camera.frame=NSImage(cgImage:context.makeImage()!,size:NSSize(width:20,height:10))
        camera.strokes=[InkStroke(points:[CGPoint(x:0.2,y:0.3)],color:.yellow,width:0.01)]
        camera.setMirrored(true)
        // Fitted preview mirrors in the display layer; exports still contain mirrored pixels.
        XCTAssertTrue(camera.mirrorsPreviewInView)
        let preview=NSBitmapImageRep(cgImage:try XCTUnwrap(camera.previewFrame?.cgImage(forProposedRect:nil,context:nil,hints:nil)))
        XCTAssertGreaterThan(try XCTUnwrap(preview.colorAt(x:2,y:5)?.usingColorSpace(.deviceRGB)).redComponent,0.9)
        let image=try XCTUnwrap(camera.outputFrame?.cgImage(forProposedRect:nil,context:nil,hints:nil))
        let flipped=NSBitmapImageRep(cgImage:image)
        let left=try XCTUnwrap(flipped.colorAt(x:2,y:5)?.usingColorSpace(.deviceRGB))
        XCTAssertGreaterThan(left.blueComponent,0.9);XCTAssertLessThan(left.redComponent,0.1)
        XCTAssertEqual(camera.strokes[0].points[0].x,0.8,accuracy:0.0001)
        camera.setMirrored(false)
        XCTAssertEqual(camera.strokes[0].points[0].x,0.2,accuracy:0.0001)
        let restored=NSBitmapImageRep(cgImage:try XCTUnwrap(camera.outputFrame?.cgImage(forProposedRect:nil,context:nil,hints:nil)))
        XCTAssertGreaterThan(try XCTUnwrap(restored.colorAt(x:2,y:5)?.usingColorSpace(.deviceRGB)).redComponent,0.9)
    }
}
