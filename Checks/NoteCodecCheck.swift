import AppKit
import PDFKit

@main struct NoteCodecCheck {
    static func main() throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent("ScreenLens-NoteChecks-"+UUID().uuidString)
        try FileManager.default.createDirectory(at:folder,withIntermediateDirectories:true)
        let sample = "课堂笔记：循环系统\n中文与 English 123 <>&\n第二段内容"
        for ext in ["docx","doc","rtf","pdf","txt","json"] {
            let url = folder.appendingPathComponent("note."+ext)
            try NoteCodec.write(sample,to:url)
            let restored = try NoteCodec.read(url)
            guard restored.contains("循环系统"), restored.contains("English 123") else { throw NoteError(text:"往返失败："+ext) }
        }
        let long = Array(repeating:sample,count:100).joined(separator:"\n\n")
        let pdf = folder.appendingPathComponent("long.pdf"); try NoteCodec.write(long,to:pdf)
        guard let document = PDFDocument(url:pdf), document.pageCount > 1, document.string?.contains("循环系统") == true else { throw NoteError(text:"PDF分页失败") }
        for ext in ["xlsx","csv","tsv","jsonl","html","md"] { try NoteCodec.write(sample,to:folder.appendingPathComponent("note."+ext)) }
        let bitmap = NSBitmapImageRep(bitmapDataPlanes:nil,pixelsWide:1200,pixelsHigh:240,bitsPerSample:8,samplesPerPixel:4,hasAlpha:true,isPlanar:false,colorSpaceName:.deviceRGB,bytesPerRow:0,bitsPerPixel:0)!
        NSGraphicsContext.saveGraphicsState(); NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep:bitmap)
        NSColor.white.setFill(); NSRect(x:0,y:0,width:1200,height:240).fill()
        ("CLASSROOM TEST 123" as NSString).draw(at:NSPoint(x:30,y:80),withAttributes:[.font:NSFont.systemFont(ofSize:64),.foregroundColor:NSColor.black])
        NSGraphicsContext.restoreGraphicsState()
        let image = folder.appendingPathComponent("ocr.png"); try bitmap.representation(using:.png,properties:[:])!.write(to:image)
        let recognized = try NoteCodec.read(image)
        guard recognized.contains("TEST"), recognized.contains("123") else { throw NoteError(text:"图片OCR失败："+recognized) }
        print("PASS: DOCX/DOC/RTF/PDF/TXT/JSON round trips, multipage PDF, image OCR")
        print(folder.path)
    }
}
