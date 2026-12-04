import AppKit
@main struct CameraIsolationCheck {
    @MainActor static func main() {
        let context=CGContext(data:nil,width:256,height:144,bitsPerComponent:8,bytesPerRow:0,space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGImageAlphaInfo.premultipliedLast.rawValue)!
        context.setFillColor(CGColor(red:0.1,green:0.4,blue:0.8,alpha:1));context.fill(CGRect(x:0,y:0,width:256,height:144))
        let image=NSImage(cgImage:context.makeImage()!,size:NSSize(width:256,height:144))
        let first=Camera(slot:1),second=Camera(slot:2);first.frame=image;second.frame=image
        precondition(first.android.listeningPort==49778 && second.android.listeningPort==49779)
        first.crop=CGRect(x:0.25,y:0,width:0.5,height:1)
        func dimensions(_ image:NSImage?)->CGSize{let cg=image!.cgImage(forProposedRect:nil,context:nil,hints:nil)!;return CGSize(width:cg.width,height:cg.height)}
        precondition(dimensions(first.outputFrame).width==128)
        precondition(dimensions(second.outputFrame).width==256)
        first.strokes=[InkStroke(points:[CGPoint(x:0.1,y:0.1),CGPoint(x:0.9,y:0.9)],color:.red,width:0.01)]
        first.sharpening=true
        precondition(second.strokes.isEmpty && !second.sharpening && second.crop==nil)
        precondition(dimensions(first.annotatedFrame).width==128)
        first.rotate90()
        precondition(dimensions(first.outputFrame).width==144 && dimensions(first.outputFrame).height==256)
        precondition(dimensions(second.outputFrame).width==256 && dimensions(second.outputFrame).height==144)
        print("PASS: per-camera crop, rotation, enhancement flags, annotation export, and receiver ports stay independent")
    }
}
