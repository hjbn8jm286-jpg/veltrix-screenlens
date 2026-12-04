import AppKit
import VisionKit

@main struct LiveTextCheck {
    @MainActor static func main() async throws {
        guard ImageAnalyzer.isSupported else { print("SKIP: system Live Text unavailable; snapshot OCR fallback retained"); return }
        let bitmap = NSBitmapImageRep(bitmapDataPlanes:nil,pixelsWide:1200,pixelsHigh:240,bitsPerSample:8,samplesPerPixel:4,hasAlpha:true,isPlanar:false,colorSpaceName:.deviceRGB,bytesPerRow:0,bitsPerPixel:0)!
        NSGraphicsContext.saveGraphicsState(); NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep:bitmap)
        NSColor.white.setFill(); NSRect(x:0,y:0,width:1200,height:240).fill()
        ("LIVE TEXT TEST 123" as NSString).draw(at:NSPoint(x:30,y:80),withAttributes:[.font:NSFont.systemFont(ofSize:64),.foregroundColor:NSColor.black])
        NSGraphicsContext.restoreGraphicsState()
        let analyzer = ImageAnalyzer()
        let result = try await analyzer.analyze(bitmap.cgImage!,orientation:.up,configuration:.init(.text))
        precondition(result.transcript.contains("TEST") && result.transcript.contains("123"))
        let overlay = ImageAnalysisOverlayView(); overlay.preferredInteractionTypes = .textSelection; overlay.analysis = result
        precondition(overlay.text.contains("TEST"))
        print("PASS: native VisionKit analysis and selectable overlay receive synthetic text")
    }
}
