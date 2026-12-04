import AppKit
import CoreText
import ImageIO
import UniformTypeIdentifiers

/// Bounded, paginated images; no giant bitmap for a long notebook.
enum NoteImageExporter {
    static func write(text:String,illustrations:[CGImage],folder:URL,format:String="png")throws->[URL] {
        guard ["png","jpg"].contains(format) else{throw NoteError(text:"不支持的图片格式")}
        let width=1400,height=1980,margin:CGFloat=90
        let attributed=NSAttributedString(string:text,attributes:[.font:NSFont.systemFont(ofSize:28),.foregroundColor:NSColor.black])
        let setter=CTFramesetterCreateWithAttributedString(attributed)
        var offset=0,page=0,illustrationIndex=0,files:[URL]=[]
        repeat {
            guard page<500 else{throw NoteError(text:"笔记超过500张图片，请分段导出")}
            guard let context=CGContext(data:nil,width:width,height:height,bitsPerComponent:8,bytesPerRow:0,space:CGColorSpaceCreateDeviceRGB(),bitmapInfo:CGImageAlphaInfo.premultipliedLast.rawValue) else{throw NoteError(text:"无法创建笔记图片")}
            context.setFillColor(CGColor(gray:1,alpha:1));context.fill(CGRect(x:0,y:0,width:width,height:height))
            var top=CGFloat(height)-margin
            if illustrationIndex<illustrations.count {
                let image=illustrations[illustrationIndex];let scale=min((CGFloat(width)-margin*2)/CGFloat(image.width),700/CGFloat(image.height));let w=CGFloat(image.width)*scale,h=CGFloat(image.height)*scale
                context.interpolationQuality = .high;context.draw(image,in:CGRect(x:(CGFloat(width)-w)/2,y:top-h,width:w,height:h));top-=h+40;illustrationIndex+=1
            }
            if offset<attributed.length {
                let rect=CGRect(x:margin,y:margin+40,width:CGFloat(width)-margin*2,height:top-margin-40)
                let frame=CTFramesetterCreateFrame(setter,CFRange(location:offset,length:0),CGPath(rect:rect,transform:nil),nil);CTFrameDraw(frame,context)
                let count=CTFrameGetVisibleStringRange(frame).length;guard count>0 else{throw NoteError(text:"笔记图片分页失败")};offset+=count
            }
            page+=1
            let footer=NSAttributedString(string:"课堂笔记 · \(page)",attributes:[.font:NSFont.systemFont(ofSize:20),.foregroundColor:NSColor.darkGray]);let line=CTLineCreateWithAttributedString(footer);context.textPosition=CGPoint(x:margin,y:45);CTLineDraw(line,context)
            guard let image=context.makeImage() else{throw NoteError(text:"无法生成笔记图片")}
            let url=folder.appendingPathComponent(String(format:"课堂笔记-%03d.%@",page,format))
            guard !FileManager.default.fileExists(atPath:url.path),let destination=CGImageDestinationCreateWithURL(url as CFURL,(format=="png" ? UTType.png:UTType.jpeg).identifier as CFString,1,nil) else{throw NoteError(text:"图片目标文件已存在或无法写入")}
            CGImageDestinationAddImage(destination,image,[kCGImageDestinationLossyCompressionQuality:0.96] as CFDictionary);guard CGImageDestinationFinalize(destination) else{throw NoteError(text:"图片保存失败")};files.append(url)
        }while offset<attributed.length || illustrationIndex<illustrations.count
        return files
    }
}
